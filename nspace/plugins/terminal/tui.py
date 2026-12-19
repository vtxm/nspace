"""The terminal in the terminal IDE: the user's shell in this same terminal, in the project's folder (the IDE
suspends; exit returns to it). Ctrl+Q, T (not in the switcher)."""
from __future__ import annotations

import os
import shutil


def activate(tui):
    async def show(**a):
        if os.name == "nt":
            ps = shutil.which("pwsh") or shutil.which("powershell")
            shell = [ps, "-NoLogo"] if ps else [os.environ.get("COMSPEC", "cmd.exe")]
        else:
            shell = [os.environ.get("SHELL") or "/bin/sh"]
        cwd = tui.project()
        await tui.run_external(shell, cwd=cwd, env={"NSPACE_IDE_SHELL": "1"}, banner=f"nspace: a shell in {cwd}. exit returns to the IDE.")
    tui.commands.register("terminal.show", title="Terminal", keys="Ctrl+Q, T", run=show)
