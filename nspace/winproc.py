"""Windows: programs that nspace starts (git, rg, language servers, claude) never open a console window.

The IDE window (pythonw) and the background service have no console of their own; Windows then gives every console
program they start a new console window, which flashes on screen and takes the keyboard focus (letters typed into the
editor get lost). CREATE_NO_WINDOW on every start, unless the caller chose its own flags.
"""
from __future__ import annotations

import os
import subprocess

CREATE_NO_WINDOW = 0x08000000
_done = False


def hide_console_windows() -> None:
    global _done
    if os.name != "nt" or _done:
        return
    _done = True
    orig = subprocess.Popen.__init__

    def init(self, *args, **kw):
        if len(args) < 13 and not kw.get("creationflags"):     # creationflags is the 13th positional parameter
            kw["creationflags"] = CREATE_NO_WINDOW
        orig(self, *args, **kw)
    subprocess.Popen.__init__ = init     # asyncio's subprocesses on Windows go through subprocess.Popen too
    # multiprocessing (the code index's worker processes) starts python.exe itself, past subprocess: from the
    # service, which has no console, each worker opened an empty terminal window. pythonw.exe has none to open.
    import sys
    from pathlib import Path
    w = Path(sys.executable).with_name("pythonw.exe")
    if w.is_file():
        import multiprocessing
        multiprocessing.set_executable(str(w))
