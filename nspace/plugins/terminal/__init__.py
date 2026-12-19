"""Terminal: the backend of the Terminal panel (ui.js). A command runs in a shell of its own (PowerShell on Windows,
bash elsewhere) in the panel's folder; its output is streamed to the window that ran it, line by line; `cd` carries
over to the next command (each command reports the folder it ended in). No TTY: interactive programs that need one
(editors, pagers) are not for it - ordinary builds, git, tests, scripts are.

rpc: run {term, cmd, cwd} -> {id}; input {id, text} (a line typed while it runs, to its stdin); kill {id};
the window gets `out` {id, text, err} and `exit` {id, code, cwd}.
The agent can use it too: plugin_call('terminal', 'run', {...}).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import uuid

NAME = "terminal"
DESCRIPTION = "a terminal panel: commands in the project's folder, output streamed into the window"
MODES = ("full", "collector")
MARK = "\x1fNSPACE-CWD\x1f"


def shell_args(cmd: str, cwd: str) -> list[str]:
    """The shell line that runs `cmd` in `cwd` and prints the folder it ends in after MARK."""
    if os.name == "nt":
        exe = shutil.which("pwsh") or "powershell"
        q = cwd.replace("'", "''")
        script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'; "
                  f"Set-Location -LiteralPath '{q}'; {cmd}\n"
                  f"$c = if ($?) {{ 0 }} else {{ if ($LASTEXITCODE) {{ $LASTEXITCODE }} else {{ 1 }} }}; "
                  f"[Console]::Out.Write(\"`n{MARK}\" + (Get-Location).Path + \"`n\"); exit $c")
        return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
    sh = shutil.which("bash") or "/bin/sh"
    q = cwd.replace("'", "'\\''")
    return [sh, "-c", f"cd '{q}' && {{ {cmd}\n}}; c=$?; printf '\\n{MARK}%s\\n' \"$PWD\"; exit $c"]


def setup(ctx):
    procs: dict[str, asyncio.subprocess.Process] = {}

    async def pump(pid: str, stream, err: bool, frontend, state: dict):
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            text = chunk.decode("utf-8", "replace").replace("\r\n", "\n")
            if not err and MARK in text:                  # the folder it ended in, not output
                text, _, rest = text.partition(MARK)
                state["cwd"] = rest.split("\n", 1)[0].strip() or state["cwd"]
                text = text[:-1] if text.endswith("\n") else text
            if text:
                await ctx.ui.emit("out", {"id": pid, "text": text, "err": err}, frontend=frontend)

    @ctx.rpc("run")
    async def run(args, call):
        cmd = (args.get("cmd") or "").strip()
        cwd = os.path.realpath(args.get("cwd") or os.getcwd())
        if not cmd:
            return {"id": None}
        if not os.path.isdir(cwd):
            raise ValueError(f"no folder {cwd}")
        pid = uuid.uuid4().hex[:10]
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        p = await asyncio.create_subprocess_exec(*shell_args(cmd, cwd), cwd=cwd, stdin=asyncio.subprocess.PIPE,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                 env={**os.environ, "TERM": "dumb", "NO_COLOR": "1"}, **kw)
        procs[pid] = p
        frontend = call.frontend_id
        state = {"cwd": cwd}

        async def wait():
            try:
                await asyncio.gather(pump(pid, p.stdout, False, frontend, state), pump(pid, p.stderr, True, frontend, state))
                code = await p.wait()
            finally:
                procs.pop(pid, None)
            await ctx.ui.emit("exit", {"id": pid, "code": code, "cwd": state["cwd"]}, frontend=frontend)
        asyncio.get_running_loop().create_task(wait())
        return {"id": pid, "cwd": cwd}

    @ctx.rpc("input")
    async def input_(args, call):
        """A line the user typed while the command runs (a code it asks for, an answer): to its stdin."""
        p = procs.get(args.get("id") or "")
        if not p or p.stdin is None or p.stdin.is_closing():
            return {"sent": False}
        p.stdin.write(((args.get("text") or "") + "\n").encode("utf-8"))
        await p.stdin.drain()
        return {"sent": True}

    @ctx.rpc("kill")
    async def kill(args, call):
        p = procs.get(args.get("id") or "")
        if not p:
            return {"killed": False}
        if os.name == "nt":                               # the shell and what it started
            await ctx.run(["taskkill", "/T", "/F", "/PID", str(p.pid)])
        else:
            import signal
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        return {"killed": True}

    @ctx.rpc("running")
    async def running(args, call):
        return {"ids": list(procs)}

    def unload():
        for p in list(procs.values()):
            try:
                p.kill()
            except ProcessLookupError:
                pass
    ctx.on_unload(unload)
