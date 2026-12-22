"""Claude Code specifics: transcripts, deep links, hooks, and the pipe channel (`claude -p --resume`)."""
from __future__ import annotations

import asyncio
import json
import re
import logging
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from glob import escape as glob_escape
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


def scan_transcripts(projects_dir: str | Path, seen: dict[str, list] | None = None,
                     only: str | None = None) -> tuple[list[dict], dict[str, list]]:
    """Parse transcripts that changed since `seen` ({path: [size, mtime]}). Returns (infos, new seen).
    `only`: the folder of one project (its name under projects_dir)."""
    seen = dict(seen or {})
    out = []
    root = Path(projects_dir)
    if not root.is_dir():
        return out, seen
    for p in root.glob(f"{glob_escape(only)}/*.jsonl" if only else "*/*.jsonl"):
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
`{listen} --once` as a background Bash command (run_in_background; not Monitor, which expires every 30 minutes):
it waits for the next message with no time limit and exits with it, which wakes you; read its output file, handle
the messages, start it again the same way. Do it silently: no word to the user about the listener."""

# the session's own channel is known (agent/ccmsg.py): messages come in by themselves, as the user's own - nothing to run
SESSION_CONTEXT_DIRECT = """nspace is connected to this session.
Your nspace session id: {sid}. Pass it as `session` to nspace MCP tools (or call `session_bind` once).
Messages from nspace (code review threads, voice, buttons, what the user writes in the nspace IDE) arrive by
themselves as messages in this conversation, "[nspace message #N ...]" blocks: answer each the way its header asks
(reply_with=reply_threads / speak / inbox_ack); one with no reply_with is the user's own message, written in the IDE.
Do NOT start `nspace listen`: this session needs no listener (nspace writes into it directly)."""


def _note_channel(service, sid: str, payload: dict, local: bool) -> bool:
    """The session's own inbound channel (Claude Code's, agent/ccmsg.py), when its hook runs on this machine: kept in
    memory, the token never stored. True when the session can be written to directly."""
    from nspace.agent import ccmsg
    m = payload.get("messaging") or {}
    chans = getattr(service, "cc_channels", None)
    if chans is None:
        return False
    if local and ccmsg.valid(m.get("socket")) and m.get("token"):
        chans[sid] = {"socket": m["socket"], "token": m["token"]}
    return sid in chans


async def handle_hook(service, payload: dict, host: str | None = None, local: bool = True) -> dict:
    """Claude Code hook (SessionStart, UserPromptSubmit, PostToolUse, Stop, SessionEnd). Returns the hook's JSON output.
    PostToolUse: a message sent while the agent works (from the IDE's chat) reaches it after its next tool call, not
    at the end of its turn."""
    ev = payload.get("hook_event_name") or payload.get("event") or ""
    sid = payload.get("session_id")
    if not sid:
        return {}
    sessions = service.sessions
    reg = dict(cwd=payload.get("cwd"), transcript=payload.get("transcript_path"), host=host)
    direct = _note_channel(service, sid, payload, local)
    if ev == "SessionStart":
        await sessions.register(sid, status="active", data={"source": payload.get("source"),
                                                             "model": payload.get("model")}, **reg)
        listen = f"python -m nspace listen --session {sid}"
        ctx = (SESSION_CONTEXT_DIRECT if direct else SESSION_CONTEXT).format(sid=sid, listen=listen)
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
    if ev == "PostToolUse":
        pending = await sessions.take(sid, "hook")
        if pending:
            await sessions.register(sid, status="active", **reg)
            return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                           "additionalContext": "New messages from nspace (sent while you work):\n"
                                                                + format_inbox(pending)}}
        return {}
    if ev == "Stop":
        pending = await sessions.take(sid, "hook")
        if pending:
            await sessions.register(sid, status="active", **reg)
            return {"decision": "block", "reason": "New messages from nspace:\n" + format_inbox(pending)}
        await sessions.register(sid, status="idle", **reg)
        return {}
    if ev == "SessionEnd":
        getattr(service, "cc_channels", {}).pop(sid, None)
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


# ---------------------------------------------------------------------------------------------- a session as a chat
def project_dir_name(root: str) -> str:
    """The folder of a project's transcripts under ~/.claude/projects (E:\\projects\\x -> E--projects-x)."""
    import re
    return re.sub(r"[^A-Za-z0-9]", "-", root.rstrip("\\/"))


def _short_input(inp) -> str:
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "file_path", "path", "pattern", "query", "url", "description", "prompt"):
        if inp.get(k):
            v = str(inp[k]).replace("\n", " ")
            return v[:160] + ("…" if len(v) > 160 else "")
    return ""


_NSPACE_MSG = re.compile(r"\[nspace message #(\d+) kind=(\w+)[^\]]*\](?:\\n|\n)(.*?)(?=\[nspace message #\d+ |</event>|</channel>|$)", re.S)


def nspace_messages(text: str, ts, listened: bool = False, prompt: bool = False) -> list[dict]:
    """The user's messages from nspace (the IDE's chat, voice) in what woke the agent: a Monitor event of
    `nspace listen` (a task notification; its lines have \\n for newlines), a channel event, or (`listened`) the output
    of `nspace listen --once` the agent read (a tool result: one message a line, maybe with Read's line numbers)."""
    # prompt: the prompt itself is nspace's message (a session nspace runs, `claude -p`)
    if "[nspace message #" not in text or not (prompt or listened or "<task-notification" in text or "<channel" in text):
        return []
    if listened:
        text = re.sub(r"(?m)^\s*\d+\t", "", text)          # Read's line numbers
    out = []
    for m in _NSPACE_MSG.finditer(text):
        body = m.group(3).strip()
        if "<task-notification" in text or listened:
            body = body.replace("\\n", "\n")
        if m.group(2) == "voice":                 # the user's words only: the first line, without the instruction
            said = re.search(r"(?m)^(?:Пользователь сказал|The user said):[ \t]*(.*)$", body)   # first now, last before
            body = said.group(1).strip() if said else body
        if body:
            out.append({"role": "user", "text": body, "ts": ts, "via": "nspace", "kind": m.group(2), "inbox_id": int(m.group(1))})
    return out


STATIC_RE = re.compile(r"(?:^|__)(static_(?:analyze|show|annotate|set_put))$")


def _tool_result(p: dict):
    """The result of a static analysis call (parsed JSON when it is JSON); other tool results are not kept."""
    c = p.get("content")
    text = c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
    if '"stats"' not in text and '"job"' not in text and '"written"' not in text and '"annotated"' not in text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text[:4000]


def viz_of(p: dict) -> dict | None:
    """The visualization of a tool call: viz_add {scenario: {id, title}} or viz_open {id} -> {id, title, made}."""
    name, inp = str(p.get("name", "")), p.get("input") or {}
    if not isinstance(inp, dict):
        return None
    if name.endswith("viz_add") and isinstance(inp.get("scenario"), dict) and inp["scenario"].get("id"):
        sc = inp["scenario"]
        return {"id": str(sc["id"]), "title": str(sc.get("title") or ""), "text": f"visualization {sc['id']}", "made": True}
    if name.endswith("viz_open") and inp.get("id"):
        return {"id": str(inp["id"]), "title": "", "text": f"visualization {inp['id']}", "made": False}
    return None


def visualizations_of(path: str | Path) -> list[dict]:
    """Every visualization a transcript's agent made or showed (viz_add, viz_open), the latest first: {id, title, ts}."""
    seen: dict[str, dict] = {}
    try:
        with open(path, "rb") as f:
            for raw in f:
                if b"viz_add" not in raw and b"viz_open" not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                for m in chat_of(e):
                    if m["role"] == "viz":
                        x = seen.pop(m["id"], {})
                        seen[m["id"]] = {"id": m["id"], "title": m["title"] or x.get("title", ""), "ts": m["ts"]}
    except OSError:
        return []
    return list(reversed(seen.values()))


def _queued_text(a: dict) -> str:
    """A queued message's text: a string, or (newer Claude Code) a list of parts - its text parts, a picture as
    [image]."""
    p = a.get("prompt")
    if isinstance(p, str):
        return p
    if isinstance(p, list):
        return "\n".join(x.get("text") or "" if x.get("type") == "text" else "[image]" if x.get("type") == "image" else ""
                         for x in p if isinstance(x, dict)).strip()
    return ""


def chat_of(e: dict) -> list[dict]:
    """The chat messages of one transcript entry: user / assistant text, the agent's tool calls (one line each)."""
    t = e.get("type")
    if t == "attachment":                         # a message the user sent while the agent was working
        a = e.get("attachment") or {}
        if a.get("type") == "queued_command" and _queued_text(a).strip():
            txt = _queued_text(a).strip()
            # a background task's notification queued while the agent worked (its `nspace listen` ended): not the
            # user's words; a message from nspace in it is
            if txt.startswith("<"):
                return nspace_messages(txt, _ts(e.get("timestamp")))
            # a message from nspace written into Claude Code's own channel while the agent worked (direct delivery):
            # queued as the user's - the user's words, with its number (the chat puts it in its place, not below)
            if txt.startswith("[nspace message #"):
                return nspace_messages(txt, _ts(e.get("timestamp")), prompt=True)
            return [{"role": "user", "text": txt, "ts": _ts(e.get("timestamp"))}]
        if a.get("type") == "hook_additional_context":
            # messages from nspace a hook gave the agent while it worked (PostToolUse: "New messages from nspace"):
            # the user's words, with their numbers - the chat puts them in their place, not below everything
            parts = a.get("content")
            txt = "\n".join(x for x in parts if isinstance(x, str)) if isinstance(parts, list) else str(parts or "")
            if "[nspace message #" in txt:
                return nspace_messages(txt, _ts(e.get("timestamp")), prompt=True)
        return []
    if e.get("isCompactSummary"):                 # the summary the agent wrote for itself: not the user's words
        return [{"role": "note", "text": "context compacted", "ts": _ts(e.get("timestamp"))}]
    if t not in ("user", "assistant") or e.get("isMeta"):
        return []
    msg = e.get("message") or {}
    content = msg.get("content")
    ts = _ts(e.get("timestamp"))
    out = []
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            txt = (p.get("text") or "").strip()
            if t == "user" and txt.startswith("<"):    # system reminders, command wrappers - and nspace's messages
                out.extend(nspace_messages(txt, ts))
                continue
            if t == "user" and txt.startswith("[nspace message #"):   # the prompt of a session nspace runs: the
                out.extend(nspace_messages(txt, ts, prompt=True))      # user's words, not nspace's instruction
                continue
            if not txt:
                continue
            out.append({"role": t, "text": txt, "ts": ts})
        elif p.get("type") == "image" and t == "user":
            if out and out[-1]["role"] == "user":
                out[-1]["text"] += "\n[image]"
            else:
                out.append({"role": "user", "text": "[image]", "ts": ts})
        elif p.get("type") == "tool_use" and t == "assistant" and str(p.get("name", "")).endswith("__speak") \
                and isinstance((p.get("input") or {}).get("text"), str):
            # what the agent said aloud is its answer: the chat shows it as the agent's message
            out.append({"role": "assistant", "kind": "speak", "text": p["input"]["text"], "ts": ts})
        elif p.get("type") == "tool_use" and t == "assistant" and STATIC_RE.search(str(p.get("name", ""))):
            # a call of the static analysis: a card in the chat (what went in; its result comes with tool_result)
            out.append({"role": "static", "tool": STATIC_RE.search(p["name"]).group(1), "call": p.get("id"),
                        "args": p.get("input") if isinstance(p.get("input"), dict) else {}, "ts": ts})
        elif p.get("type") == "tool_result" and t == "user" and p.get("tool_use_id") and "[nspace message #" in str(p.get("content")):
            # the agent read what `nspace listen --once` printed: the user's messages from the IDE
            c = p.get("content")
            out.extend(nspace_messages(c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [] if isinstance(x, dict)),
                                       ts, listened=True))
        elif p.get("type") == "tool_result" and t == "user" and p.get("tool_use_id"):
            res = _tool_result(p)
            if res is not None:
                out.append({"role": "result", "call": p["tool_use_id"], "result": res, "error": bool(p.get("is_error")), "ts": ts})
        elif p.get("type") == "tool_use" and t == "assistant" and str(p.get("name", "")).endswith("editor_show") \
                and isinstance((p.get("input") or {}).get("steps"), list):
            # an answer by showing: the chat lists its steps, each with a button that shows its place again
            keep = ("say", "file", "line", "end_line", "col", "end_col", "text", "symbol", "select", "viz")
            steps = [{k: x[k] for k in keep if k in x} for x in p["input"]["steps"] if isinstance(x, dict)]
            out.append({"role": "walk", "call": p.get("id"), "steps": steps, "ts": ts})
        elif p.get("type") == "tool_use" and t == "assistant" and viz_of(p):
            # a visualization the agent made or showed: a link in the chat that opens it
            out.append({"role": "viz", **viz_of(p), "ts": ts})
        elif p.get("type") == "tool_use" and t == "assistant":
            out.append({"role": "tool", "text": f"{p.get('name')}  {_short_input(p.get('input'))}".rstrip(), "ts": ts})
    merged: list[dict] = []                         # one user message of one entry: its text and its pictures together
    for m in out:
        # (messages from nspace stay apart: each is one the user sent)
        if merged and m["role"] == "user" and merged[-1]["role"] == "user" and not (m.get("inbox_id") or merged[-1].get("inbox_id")):
            merged[-1]["text"] = f"{merged[-1]['text']}\n{m['text']}"
        else:
            merged.append(m)
    return merged


def read_chat(path: str | Path, offset: int | None = None, tail_bytes: int = 4 << 20, limit: int = 500) -> dict:
    """The chat of a transcript from byte `offset` (None: its last `tail_bytes`): {messages, offset} - `offset` is
    where the next call goes on (only whole lines are read, a line being written is left for the next call)."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError:
        return {"messages": [], "offset": offset or 0, "missing": True}
    start = max(0, size - tail_bytes) if offset is None else min(offset, size)
    msgs: list[dict] = []
    with open(path, "rb") as f:
        f.seek(start)
        data = f.read(size - start)
    if offset is None and start > 0:                      # from the middle of a line: drop it
        nl = data.find(b"\n")
        data, start = (data[nl + 1:], start + nl + 1) if nl >= 0 else (b"", size)
    end = data.rfind(b"\n")
    whole, nxt = (data[:end + 1], start + end + 1) if end >= 0 else (b"", start)
    for line in whole.decode("utf-8", "replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msgs.extend(chat_of(e))
    return {"messages": msgs[-limit:], "offset": nxt}


_progress_cache: dict[str, tuple] = {}


def _is_prompt(e: dict) -> bool:
    """A user's message that starts a turn (not a tool result, not a system or nspace wrapper)."""
    if e.get("type") == "attachment":
        a = e.get("attachment") or {}
        p = _queued_text(a)
        return a.get("type") == "queued_command" and bool(p.strip()) and (not p.lstrip().startswith("<") or "[nspace message" in p)
    if e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary"):
        return False
    c = (e.get("message") or {}).get("content")
    # wrapped text (system reminders, commands) is not the user's, unless it carries a message from nspace
    said = lambda t: bool(t.strip()) and (not t.lstrip().startswith("<") or "[nspace message" in t)  # noqa: E731
    if isinstance(c, str):
        return said(c)
    parts = [x for x in c or [] if isinstance(x, dict)]
    if any(x.get("type") == "tool_result" for x in parts):
        return False
    return any(x.get("type") == "image" or (x.get("type") == "text" and said(x.get("text") or "")) for x in parts)


def _wakes(e: dict) -> bool:
    """An entry that gives the agent something to do: a user-role entry that is not a tool's result (a task
    notification, a channel event), not Claude Code's own meta lines."""
    if e.get("type") == "attachment":
        return (e.get("attachment") or {}).get("type") == "queued_command"
    if e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary"):
        return False
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return bool(c.strip()) and not c.lstrip().startswith("<system-reminder>")
    parts = [x for x in c or [] if isinstance(x, dict)]
    return bool(parts) and not any(x.get("type") == "tool_result" for x in parts) \
        and not all(x.get("type") == "text" and (x.get("text") or "").lstrip().startswith("<system-reminder>") for x in parts)


def tool_label(name: str, inp) -> tuple[str, str]:
    """A tool call as the progress line shows it: (what, detail)."""
    inp = inp if isinstance(inp, dict) else {}
    if name == "Skill":
        return f"skill {inp.get('skill') or '?'}", str(inp.get("args") or "")[:120]
    if name in ("Agent", "Task"):
        return "subagent", str(inp.get("description") or inp.get("subagent_type") or "")[:120]
    m = re.match(r"mcp__(.+?)__(.+)$", name)
    if m:
        server, tool = m.groups()
        return (tool if server.startswith("nspace") else f"{tool} ({server})"), _short_input(inp)
    return name, str(inp.get("description") or "") or _short_input(inp)


def turn_progress(path: str | Path, tail_bytes: int = 2 << 20) -> dict:
    """What the agent does in its current turn, from its transcript: when the turn started, the skills it used, the
    tool calls running now (no result yet) and how many are done. Cached until the file changes."""
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return {}
    key = str(path)
    hit = _progress_cache.get(key)
    if hit and hit[0] == (st.st_size, st.st_mtime_ns):
        return hit[1]
    with open(path, "rb") as f:
        start = max(0, st.st_size - tail_bytes)
        f.seek(start)
        data = f.read()
    if start:
        data = data[data.find(b"\n") + 1:]
    started = last = None
    skills: list[str] = []
    calls: dict[str, dict] = {}
    ended = False
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        ts = _ts(e.get("timestamp"))
        # a turn starts with the user's prompt, or, after the last turn ended, with whatever woke the agent (the
        # notification of its `nspace listen` that a message from the IDE came, a background task's end)
        if _is_prompt(e) or (ended and _wakes(e)):
            started, skills, calls, ended = ts, [], {}, False
        if started is None:
            continue
        last = ts or last
        msg = e.get("message") or {}
        parts = msg.get("content") if isinstance(msg.get("content"), list) else []
        if e.get("type") == "assistant":
            uses = [p for p in parts if isinstance(p, dict) and p.get("type") == "tool_use"]
            for p in uses:
                what, detail = tool_label(str(p.get("name") or ""), p.get("input"))
                calls[p.get("id") or str(len(calls))] = {"name": what, "detail": detail, "ts": ts, "state": "running"}
                if p.get("name") == "Skill" and isinstance(p.get("input"), dict) and p["input"].get("skill"):
                    if p["input"]["skill"] not in skills:
                        skills.append(p["input"]["skill"])
            ended = not uses and msg.get("stop_reason") in ("end_turn", "stop_sequence")
        elif e.get("type") == "user":
            for p in parts:
                if isinstance(p, dict) and p.get("type") == "tool_result" and p.get("tool_use_id") in calls:
                    c = calls[p["tool_use_id"]]
                    c.update(state="failed" if p.get("is_error") else "done", ended=ts)
    done = [c for c in calls.values() if c["state"] != "running"]
    out = {"started": started, "last": last, "ended": ended, "skills": skills,
           "running": [c for c in calls.values() if c["state"] == "running"][-6:],
           "done": len(done), "failed": sum(1 for c in done if c["state"] == "failed"), "recent": done[-3:]}
    if started is None:
        out = {}
    _progress_cache[key] = ((st.st_size, st.st_mtime_ns), out)
    while len(_progress_cache) > 64:
        _progress_cache.pop(next(iter(_progress_cache)))
    return out


def subagents_of(transcript: str | Path) -> list[dict]:
    """The child sessions of a session: its subagents' transcripts (<session id>/subagents/*.jsonl beside it)."""
    p = Path(transcript)
    d = p.with_suffix("") / "subagents"
    out = []
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
        info = parse_transcript(f, max_lines=4000) or {}
        title = info.get("first_prompt") or f.stem
        out.append({"id": f.stem, "title": title, "transcript": str(f), "last_seen": info.get("last_seen"),
                    "messages": info.get("messages", 0)})
    return out


def app_sessions_dirs() -> list[Path]:
    """Where the Claude desktop app keeps its sessions (title, archived, scheduled) - Windows and macOS."""
    out = []
    for base in (os.environ.get("LOCALAPPDATA"), str(Path.home() / "Library" / "Application Support")):
        if base:
            for d in Path(base).glob("Claude-Data/*/claude-code-sessions"):
                out.append(d)
    return out


def _parent_of(x: dict, by_app: dict[str, str]) -> str | None:
    """The session that started this one (the app's start_session, a fork): another session's app id anywhere in its
    record - the app's field for it is not documented and may sit in a nested object (it was looked for only at the
    top level, by a guessed name: the child sessions stayed at the top of the list). A field named as a parent wins."""
    import re
    own = x.get("sessionId")
    hits: list[tuple[bool, str]] = []

    def walk(v, key=""):
        if isinstance(v, str):
            if v != own and v in by_app:
                hits.append((bool(re.search(r"parent|spawn|startedby|started_by|origin|from|fork", key, re.I)), v))
        elif isinstance(v, dict):
            for k, w in v.items():
                walk(w, k)
        elif isinstance(v, list):
            for w in v:
                walk(w, key)
    for k, v in x.items():
        if k != "sessionId":
            walk(v, k)
    if not hits:
        return None
    hits.sort(key=lambda h: not h[0])
    return by_app[hits[0][1]]


def app_sessions(dirs: list[Path] | None = None) -> dict[str, dict]:
    """The desktop app's view of its sessions, by Claude Code session id: {app_id, title, archived, scheduled, parent}."""
    import re
    rows: dict[str, dict] = {}
    by_app: dict[str, str] = {}
    raw = []
    for d in (dirs if dirs is not None else app_sessions_dirs()):
        for f in d.glob("**/*.json"):
            try:
                x = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(x, dict) or not x.get("cliSessionId"):
                continue
            raw.append(x)
            by_app[x.get("sessionId") or ""] = x["cliSessionId"]
    for x in raw:
        scheduled = any(v for k, v in x.items() if re.search(r"schedul", k, re.I) and k != "scheduledTasks"
                        and v not in (None, False, "", [], {}))
        parent = _parent_of(x, by_app)
        rows[x["cliSessionId"]] = {"app_id": x.get("sessionId"), "title": x.get("title"), "archived": bool(x.get("isArchived")),
                                   "scheduled": scheduled, "parent": parent, "cwd": x.get("cwd"),
                                   "last_activity": (x.get("lastActivityAt") or 0) / 1000 or None}
    return rows
