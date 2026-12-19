"""Claude Code sessions started from nspace: each turn is `claude -p` in the project's folder, the first with
`--session-id <uuid>`, the next ones with `--resume <id>`. Nothing waits in a terminal: the chat in the IDE is the
session's window.

- The prompt goes on stdin; a skill is invoked as `/name args` (Claude Code expands it in -p as in its own prompt).
- Permissions: nobody can answer a prompt, so the session gets a mode (`--permission-mode`): acceptEdits (edits
  without asking, commands only from the user's allow list), auto, plan or bypassPermissions; nspace's own tools
  are allowed (`--allowedTools mcp__nspace`).
- Messages sent while a turn runs reach it through the hooks (after its next tool call, or its Stop goes on);
  what is left when the process ends starts the next turn.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("nspace.agent.headless")

MODES = {
    "acceptEdits": "edits files without asking; commands only from your allow list",
    "auto": "Claude Code decides what is safe to run",
    "plan": "reads and plans, changes nothing",
    "bypassPermissions": "anything, without asking",
}
DEFAULT_MODE = "acceptEdits"


def config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def transcript_of(cwd: str, sid: str) -> Path:
    """Where Claude Code writes the session's transcript (its project folder: E:\\projects\\x -> E--projects-x)."""
    return config_dir() / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd.rstrip("\\/")) / f"{sid}.jsonl"


# ---------------------------------------------------------------------------------------------- skills
def _front(text: str) -> dict:
    """The YAML front matter of a SKILL.md: its flat `key: value` lines (name, description)."""
    m = re.match(r"\ufeff?---\s*\n(.*?)\n---", text, re.S)
    out: dict = {}
    for line in (m.group(1) if m else "").splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() and not k.startswith((" ", "\t")):
            out[k.strip()] = v.strip().strip("'\"")
    return out


def skills(root: str | None) -> list[dict]:
    """The skills a session in `root` can run: the project's (.claude/skills) and the user's (~/.claude/skills).
    A project skill hides a user one of the same name."""
    out: dict[str, dict] = {}
    places = [("user", config_dir() / "skills")]
    if root:
        places.append(("project", Path(root) / ".claude" / "skills"))
    for where, d in places:
        for f in sorted(d.glob("*/SKILL.md")) if d.is_dir() else []:
            try:
                fm = _front(f.read_text(encoding="utf-8", errors="replace")[:8000])
            except OSError:
                continue
            name = fm.get("name") or f.parent.name
            out[name] = {"name": name, "description": fm.get("description", ""), "where": where}
    return sorted(out.values(), key=lambda x: x["name"])


SKILL_RE = re.compile(r"^/([A-Za-z0-9][\w:.-]*)(?:\s+([\s\S]*))?$")


def as_instruction(text: str, known: set[str]) -> str:
    """`/skill args` for a session that gets the text inside an nspace message (not as its own prompt, where Claude
    Code would expand it): an instruction to run the skill."""
    m = SKILL_RE.match(text.strip())
    if not m or m.group(1) not in known:
        return text
    args = (m.group(2) or "").strip()
    return f"Run the skill {m.group(1)} (the Skill tool)" + (f" with: {args}" if args else ".")


# ---------------------------------------------------------------------------------------------- the runner
# one line of stream-json is one event: a whole tool result or a long answer (a summary) goes over asyncio's 64 KiB
LINE_LIMIT = 64 * 1024 * 1024

class Runner:
    """The turns of the sessions nspace started, one process per session at a time."""

    def __init__(self, exe: Callable[[], str | list[str] | None], on_exit: Callable[[str, dict], Awaitable[None]] | None = None,
                 timeout: float = 3600):
        self.exe = exe
        self.on_exit = on_exit
        self.timeout = timeout
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.tasks: set[asyncio.Task] = set()

    def running(self, sid: str) -> bool:
        return sid in self.procs

    def args(self, sid: str, *, new: bool, mode: str, name: str | None = None) -> list[str]:
        exe = self.exe()
        if not exe:
            raise FileNotFoundError("Claude Code (claude) is not found: install it or set [agent] claude_bin")
        a = [*([exe] if isinstance(exe, str) else exe), "-p", "--output-format", "stream-json", "--verbose",
             "--permission-mode", mode if mode in MODES else DEFAULT_MODE, "--allowedTools", "mcp__nspace"]
        a += ["--session-id", sid] if new else ["--resume", sid]
        if new and name:
            a += ["--name", name]
        return a

    async def turn(self, sid: str, cwd: str, text: str, *, new: bool, mode: str, name: str | None = None) -> None:
        """Start a turn (in the background); its end calls on_exit(sid, result)."""
        if sid in self.procs:
            raise RuntimeError(f"session {sid} is already running a turn")
        args = self.args(sid, new=new, mode=mode, name=name)
        kw: dict = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    limit=LINE_LIMIT, **kw)
        self.procs[sid] = proc
        t = asyncio.create_task(self._wait(sid, proc, text))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    async def _wait(self, sid: str, proc, text: str) -> None:
        t0 = time.time()
        res: dict = {}
        try:
            proc.stdin.write(text.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            last = None

            async def read():
                nonlocal last
                async for line in proc.stdout:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("type") == "result":
                        last = e
            err_task = asyncio.create_task(proc.stderr.read())
            await asyncio.wait_for(read(), self.timeout)
            await proc.wait()
            err = (await err_task).decode("utf-8", "replace")
            res = {"exit": proc.returncode, "seconds": round(time.time() - t0, 1)}
            if last:
                res.update(is_error=last.get("is_error"), result=str(last.get("result") or "")[-2000:],
                           cost_usd=last.get("total_cost_usd"))
            if proc.returncode and err:
                res["error"] = err[-2000:]
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            res = {"exit": -1, "error": f"the turn took over {self.timeout:.0f} s: stopped"}
        except Exception as e:  # noqa: BLE001
            res = {"exit": -1, "error": f"{type(e).__name__}: {e}"}
        finally:
            self.procs.pop(sid, None)
        if self.on_exit:
            try:
                await self.on_exit(sid, res)
            except Exception:  # noqa: BLE001
                log.exception("after the turn of %s", sid)

    async def stop(self, sid: str) -> bool:
        proc = self.procs.get(sid)
        if not proc:
            return False
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except asyncio.TimeoutError:
            proc.kill()
        return True

    async def close(self) -> None:
        for sid in list(self.procs):
            await self.stop(sid)


def new_id() -> str:
    return str(uuid.uuid4())
