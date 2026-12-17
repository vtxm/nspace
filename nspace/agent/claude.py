"""Claude Code specifics: transcripts, deep links, hooks, and the pipe channel (`claude -p --resume`)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from nspace.agent.sessions import format_inbox

log = logging.getLogger("nspace.agent.claude")


# ---------------------------------------------------------------------------------------------- transcripts
def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def parse_transcript(path: str | Path, max_lines: int = 200000) -> dict | None:
    """Summary of one Claude Code transcript (~/.claude/projects/<project>/<session id>.jsonl).

    Title: the last custom title (/rename or a skill) > the last AI-generated summary > the first user prompt.
    """
    path = Path(path)
    info: dict = {"id": path.stem, "transcript": str(path), "title": None, "custom_title": None, "summary": None,
                  "first_prompt": None, "cwd": None, "branch": None, "started_at": None, "last_seen": None,
                  "messages": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "model": None}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= max_lines:
                    break
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                t = e.get("type")
                if t == "custom-title" and e.get("customTitle"):
                    info["custom_title"] = e["customTitle"]
                elif t == "summary" and e.get("summary"):
                    info["summary"] = e["summary"]
                elif t == "ai-title" and e.get("title"):
                    info["summary"] = info["summary"] or e["title"]
                if e.get("sessionId") and not info.get("_sid"):
                    info["_sid"] = e["sessionId"]
                if e.get("cwd"):
                    info["cwd"] = e["cwd"]
                if e.get("gitBranch"):
                    info["branch"] = e["gitBranch"]
                ts = _ts(e.get("timestamp"))
                if ts:
                    info["started_at"] = info["started_at"] or ts
                    info["last_seen"] = ts
                if t in ("user", "assistant"):
                    info["messages"] += 1
                    msg = e.get("message") or {}
                    if t == "user" and not info["first_prompt"] and not e.get("isMeta"):
                        txt = _text_of(msg.get("content")).strip()
                        if txt and not txt.startswith("<"):
                            info["first_prompt"] = txt[:200]
                    if t == "assistant":
                        u = msg.get("usage") or {}
                        info["input_tokens"] += int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                        info["output_tokens"] += int(u.get("output_tokens") or 0)
                        info["cache_read_tokens"] += int(u.get("cache_read_input_tokens") or 0)
                        info["model"] = msg.get("model") or info["model"]
    except OSError:
        return None
    if info.get("_sid"):
        info["id"] = info.pop("_sid")
    else:
        info.pop("_sid", None)
    info["title"] = info["custom_title"] or info["summary"] or info["first_prompt"]
    if not info["last_seen"]:
        try:
            info["last_seen"] = path.stat().st_mtime
        except OSError:
            pass
    return info


def scan_transcripts(projects_dir: str | Path, seen: dict[str, list] | None = None) -> tuple[list[dict], dict[str, list]]:
    """Parse transcripts that changed since `seen` ({path: [size, mtime]}). Returns (infos, new seen)."""
    seen = dict(seen or {})
    out = []
    root = Path(projects_dir)
    if not root.is_dir():
        return out, seen
    for p in root.glob("*/*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        key = str(p)
        sig = [st.st_size, st.st_mtime]
        if seen.get(key) == sig:
            continue
        info = parse_transcript(p)
        if info:
            out.append(info)
        seen[key] = sig
    return out, seen


# ---------------------------------------------------------------------------------------------- deep links
def new_session_url(template: str, prompt: str = "", folder: str = "") -> str:
    q = quote(prompt[:5000], safe="")
    f = quote(folder, safe="")
    url = template.replace("{q}", q).replace("{folder}", f)
    # drop empty parameters
    base, _, query = url.partition("?")
    parts = [p for p in query.split("&") if p and not p.endswith("=")]
    return base + ("?" + "&".join(parts) if parts else "")


def open_url(url: str) -> bool:
    """Open a URL with the OS handler (only meaningful where the service runs on the user's machine)."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(url)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", url])
        else:
            import subprocess
            if not shutil.which("xdg-open"):
                return False
            subprocess.Popen(["xdg-open", url])
        return True
    except OSError as e:
        log.warning("cannot open %s: %s", url, e)
        return False


# ---------------------------------------------------------------------------------------------- hooks
SESSION_CONTEXT = """nspace is connected to this session.
Your nspace session id: {sid}. Pass it as `session` to nspace MCP tools (or call `session_bind` once).
Messages from nspace (code review threads, voice, buttons) arrive as "[nspace message #N ...]" blocks. Answer each
the way its header asks (reply_with=reply_threads / speak / inbox_ack). For a live push channel run
`{listen}` with the Monitor tool (one line per message)."""


async def handle_hook(service, payload: dict, host: str | None = None) -> dict:
    """Claude Code hook (SessionStart, UserPromptSubmit, Stop, SessionEnd). Returns the hook's JSON output."""
    ev = payload.get("hook_event_name") or payload.get("event") or ""
    sid = payload.get("session_id")
    if not sid:
        return {}
    sessions = service.sessions
    reg = dict(cwd=payload.get("cwd"), transcript=payload.get("transcript_path"), host=host)
    if ev == "SessionStart":
        await sessions.register(sid, status="active", data={"source": payload.get("source"),
                                                             "model": payload.get("model")}, **reg)
        listen = f"python -m nspace listen --session {sid}"
        ctx = SESSION_CONTEXT.format(sid=sid, listen=listen)
        pending = await sessions.take(sid, "hook")
        if pending:
            ctx += "\n\nPending messages:\n" + format_inbox(pending)
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}
    if ev == "UserPromptSubmit":
        await sessions.register(sid, status="active", **reg)
        pending = await sessions.take(sid, "hook")
        if pending:
            return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                           "additionalContext": "Messages from nspace:\n" + format_inbox(pending)}}
        return {}
    if ev == "Stop":
        pending = await sessions.take(sid, "hook")
        if pending:
            await sessions.register(sid, status="active", **reg)
            return {"decision": "block", "reason": "New messages from nspace:\n" + format_inbox(pending)}
        await sessions.register(sid, status="idle", **reg)
        return {}
    if ev == "SessionEnd":
        await sessions.register(sid, status="ended", **reg)
        return {}
    await sessions.register(sid, status="active", **reg)
    return {}


# ---------------------------------------------------------------------------------------------- pipe channel
async def run_pipe(claude_bin: str, session_id: str, cwd: str | None, text: str, timeout: float = 900) -> dict:
    """Deliver `text` into a session with `claude -p --resume <id>` (the message goes on stdin).
    The session's own project directory is required: Claude Code finds sessions per project."""
    exe = shutil.which(claude_bin) or claude_bin
    args = [exe, "-p", "--resume", session_id, "--output-format", "json"]
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(*args, cwd=cwd if cwd and os.path.isdir(cwd) else None,
                                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(text.encode("utf-8")), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"claude -p --resume timed out after {timeout}s")
    res: dict = {"exit": proc.returncode, "seconds": round(time.time() - t0, 1)}
    s = out.decode("utf-8", "replace")
    try:
        j = json.loads(s)
        res.update(result=j.get("result"), cost_usd=j.get("total_cost_usd"), is_error=j.get("is_error"))
    except ValueError:
        res["result"] = s[-4000:]
    if proc.returncode:
        res["stderr"] = err.decode("utf-8", "replace")[-4000:]
    return res
