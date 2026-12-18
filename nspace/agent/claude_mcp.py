"""Register the nspace MCP server (the stdio bridge `python -m nspace mcp-stdio`) with Claude Code for one project,
privately: Claude Code's local scope (~/.claude.json -> projects -> <folder> -> mcpServers; not in the repository).
Done when a project is connected to Claude in the IDE (the Agents panel): a new machine needs no other setup - no
hooks; the session is told by Claude Code's environment, messages go through the server (a channel, or with the
results of its tools).

With the `claude` CLI (on PATH, or the one the desktop app keeps) `claude mcp add --scope local`, which keeps the
file consistent with a running Claude Code; else the file is edited (a backup first).
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "nspace"
ROOT = Path(__file__).resolve().parents[2]


def server_entry() -> dict:
    """How Claude Code starts the bridge: this Python, the package on its path."""
    return {"type": "stdio", "command": sys.executable.replace("pythonw.exe", "python.exe"),
            "args": ["-m", "nspace", "mcp-stdio"], "env": {"PYTHONPATH": str(ROOT)}}


def claude_cli() -> str | None:
    exe = shutil.which("claude")
    if exe:
        return exe
    pats = []
    if os.name == "nt":
        la = os.environ.get("LOCALAPPDATA", "")
        pats = [os.path.join(la, "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"),
                os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")]
    else:
        pats = [os.path.expanduser("~/.local/bin/claude"), os.path.expanduser("~/.claude/local/claude"),
                os.path.expanduser("~/Library/Application Support/Claude/claude-code/*/*/claude")]
    found = [p for pat in pats for p in glob.glob(pat) if os.path.isfile(p)]
    return max(found, key=os.path.getmtime) if found else None


def _key(root: str) -> str:
    return str(Path(root).resolve()).replace("\\", "/")


def _config_path() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"


def registered(root: str) -> bool:
    try:
        d = json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return NAME in (((d.get("projects") or {}).get(_key(root)) or {}).get("mcpServers") or {})


def register(root: str) -> dict:
    """{ok, via, detail}. Idempotent."""
    entry = server_entry()
    exe = claude_cli()
    if exe:
        try:
            subprocess.run([exe, "mcp", "remove", "--scope", "local", NAME], cwd=root, capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            r = subprocess.run([exe, "mcp", "add-json", "--scope", "local", NAME, json.dumps(entry)], cwd=root,
                               capture_output=True, text=True, timeout=60,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0 and registered(root):
                return {"ok": True, "via": "claude mcp add-json --scope local", "detail": r.stdout.strip()}
        except (OSError, subprocess.SubprocessError):
            pass
    return _edit(root, lambda servers: servers.__setitem__(NAME, entry), "registered")


def unregister(root: str) -> dict:
    exe = claude_cli()
    if exe:
        try:
            subprocess.run([exe, "mcp", "remove", "--scope", "local", NAME], cwd=root, capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if not registered(root):
                return {"ok": True, "via": "claude mcp remove"}
        except (OSError, subprocess.SubprocessError):
            pass
    return _edit(root, lambda servers: servers.pop(NAME, None), "removed")


def _edit(root: str, change, what: str) -> dict:
    p = _config_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError as e:
        return {"ok": False, "via": "file", "detail": f"{p} is not JSON: {e}"}
    proj = d.setdefault("projects", {}).setdefault(_key(root), {})
    change(proj.setdefault("mcpServers", {}))
    if p.exists():
        shutil.copyfile(p, p.with_suffix(".json.nspace-bak"))
    tmp = p.with_suffix(".json.nspace-tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return {"ok": True, "via": "file", "detail": f"{what} in {p}"}
