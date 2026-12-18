"""MCP server over Streamable HTTP (JSON responses), endpoint POST /mcp.

Implements what agents need: initialize, ping, tools/list, tools/call (+ notifications). One MCP session per
agent connection (`Mcp-Session-Id` header). An MCP session is bound to an agent session with the tool
`session_bind` (the SessionStart hook tells the agent its id); tools that need a session take an optional
`session` argument and fall back to the bound one.

Pending inbox messages of the bound session are appended to every tool result ("piggyback"): even without a
push channel the agent sees new messages at its next tool call.

`nspace mcp-stdio` bridges stdio clients to this endpoint.
"""
from __future__ import annotations

import json
import logging
import time
import traceback
import uuid
from typing import Any

from nspace import __version__
from nspace.agent.sessions import format_inbox
from nspace.plugin import ToolCall

log = logging.getLogger("nspace.mcp")
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = """nspace: the engineer's workspace service (tickets, PRs, CI, people, agent sessions, code threads, voice).
Read the resource-free tool `nspace_help` for how to work with it. Key points:
- your session id comes from the SessionStart hook; call session_bind(session) once or pass `session`;
- messages from nspace arrive as "[nspace message #N kind=... reply_with=...]" blocks: reply with the named tool;
- code review batches: answer each thread with reply_threads(batch_id, replies);
- voice messages (kind=voice): answer briefly, plain text without formatting, via speak(text);
- extend nspace with a plugin: plugin_scaffold(name) then plugin_reload(name)."""


class McpServer:
    def __init__(self, service):
        self.s = service
        self.sessions: dict[str, dict] = {}      # mcp session id -> {"session_id": agent session, "created": ts}

    async def _tool_event(self, topic: str, session_id: str | None, app_id: str | None, data: dict) -> None:
        if not session_id:
            return
        try:
            await self.s.bus.emit(topic, {**data, "session": session_id, "app_id": app_id}, source="mcp",
                                  session_id=session_id, persist=False)
        except Exception:  # noqa: BLE001
            log.exception("tool event")

    def _bound(self, mcp_sid: str | None) -> str | None:
        return (self.sessions.get(mcp_sid or "") or {}).get("session_id")

    def bind_agent(self, mcp_sid: str, session_id: str | None, app_id: str | None) -> None:
        """The stdio bridge knows its agent session from Claude Code's environment (CLAUDE_CODE_SESSION_ID,
        CLAUDE_CODE_HOST_SESSION_ID): bound from the start, no session_bind call, no hook."""
        x = self.sessions.setdefault(mcp_sid, {"created": time.time()})
        if session_id:
            x["session_id"] = session_id
        if app_id:
            x["app_id"] = app_id

    def bind(self, mcp_sid: str | None, session_id: str) -> None:
        if mcp_sid:
            self.sessions.setdefault(mcp_sid, {"created": time.time()})["session_id"] = session_id

    async def handle(self, body: Any, mcp_sid: str | None) -> tuple[Any, str | None]:
        """Returns (response body or None for notifications only, new mcp session id or None)."""
        if isinstance(body, list):
            out = []
            new_sid = None
            for msg in body:
                r, sid = await self._one(msg, mcp_sid)
                new_sid = new_sid or sid
                if r is not None:
                    out.append(r)
            return (out or None), new_sid
        return await self._one(body, mcp_sid)

    async def _one(self, msg: dict, mcp_sid: str | None) -> tuple[dict | None, str | None]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _err(None, -32600, "invalid request"), None
        mid = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if mid is None:          # notification
            return None, None
        try:
            if method == "initialize":
                sid = uuid.uuid4().hex
                self.sessions[sid] = {"created": time.time(), "client": params.get("clientInfo")}
                want = params.get("protocolVersion")
                return _ok(mid, {
                    "protocolVersion": want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "nspace", "version": __version__},
                    "instructions": INSTRUCTIONS,
                }), sid
            if method == "ping":
                return _ok(mid, {}), None
            if method == "tools/list":
                return _ok(mid, {"tools": await self.s.tool_list()}), None
            if method == "tools/call":
                return _ok(mid, await self.call(params.get("name", ""), params.get("arguments") or {}, mcp_sid)), None
            if method in ("resources/list", "prompts/list"):
                return _ok(mid, {method.split("/")[0]: []}), None
            return _err(mid, -32601, f"method not found: {method}"), None
        except Exception as e:  # noqa: BLE001
            log.exception("mcp %s", method)
            return _err(mid, -32603, f"{type(e).__name__}: {e}"), None

    async def call(self, name: str, args: dict, mcp_sid: str | None) -> dict:
        # who calls: the session this connection is bound to. `session` in the arguments is the session the tool is
        # about (session_info of another session, ...); it stands for the caller only on a connection that is not bound
        # (an old client that names itself in every call). Messages ride along only to the caller's own session: a
        # look at another session must not take its messages ("проверка чужой сессии забирает её сообщения").
        own = self._bound(mcp_sid)
        session_id = own
        if not own and args.get("session"):
            sess = await self.s.resolve_session(args["session"])
            session_id = sess["id"] if sess else args["session"]
        call = ToolCall(session_id=session_id, mcp_session=mcp_sid, service=self.s)
        t0 = time.perf_counter()
        tid = f"{mcp_sid or ''}:{time.monotonic_ns()}"
        app_id = (self.sessions.get(mcp_sid or "") or {}).get("app_id")
        await self._tool_event("agent.tool.started", session_id, app_id, {"call": tid, "name": name, "args": _brief(args)})
        try:
            result = await self.s.tool_call(name, args, call)
            is_error = False
        except Exception as e:  # noqa: BLE001
            log.warning("tool %s failed: %s\n%s", name, e, traceback.format_exc())
            result = f"error: {type(e).__name__}: {e}"
            is_error = True
        await self._tool_event("agent.tool.done", session_id, app_id,
                               {"call": tid, "name": name, "ms": round((time.perf_counter() - t0) * 1000),
                                "error": result[:300] if is_error and isinstance(result, str) else None,
                                "job": result.get("job") if isinstance(result, dict) else None})
        if name == "session_bind" and not is_error and isinstance(result, dict) and result.get("id"):
            self.bind(mcp_sid, result["id"])
            session_id = result["id"]
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=1, default=str)
        content = [{"type": "text", "text": text}]
        # piggyback pending messages for the bound session (not for the inbox tools themselves)
        if session_id and (own or name == "session_bind") and name not in ("inbox_read", "inbox_peek") \
                and self.s.config.mode == "full":
            try:
                pending = await self.s.sessions.take(session_id, "mcp",
                                                     app_id=(self.sessions.get(mcp_sid or "") or {}).get("app_id"))
                if pending:
                    content.append({"type": "text", "text": "New messages from nspace:\n" + format_inbox(pending)})
            except Exception:  # noqa: BLE001
                log.exception("piggyback")
        log.info("tool %s %.0f ms%s", name, (time.perf_counter() - t0) * 1000, " (error)" if is_error else "")
        return {"content": content, "isError": is_error}


def _brief(args: dict) -> str:
    """A tool call's arguments in one short line (no long values: a scenario, a file's text)."""
    parts = []
    for k, v in (args or {}).items():
        if isinstance(v, (dict, list)):
            v = "{…}" if isinstance(v, dict) else f"[{len(v)}]"
        v = str(v).replace("\n", " ")
        parts.append(f"{k}={v[:40] + '…' if len(v) > 40 else v}")
    s = ", ".join(parts)
    return s[:160]


def _ok(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}
