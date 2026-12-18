"""Python: tree-sitter symbols for the shared index and Pyright for semantic navigation (definition, usages,
implementations, hover, completion, diagnostics).

The server is found in this order: [plugins.lang_python] command; `basedpyright-langserver` or `pyright-langserver`
on PATH (`npm install -g pyright`, or `pip install basedpyright`); `pylsp` (python-lsp-server).
The interpreter Pyright resolves imports with: [plugins.lang_python] python, else the project's virtualenv
(.venv, venv, env: Scripts/python.exe or bin/python), else the one nspace runs on.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from nspace.code.languages import LanguageSpec, ServerLaunch

NAME = "lang_python"
DESCRIPTION = "Python: tree-sitter + Pyright"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "server": True, "command": [], "python": ""}

SERVERS = (("basedpyright-langserver", ["--stdio"]), ("pyright-langserver", ["--stdio"]), ("pylsp", []))


def find_server(cfg: dict) -> list[str] | None:
    if cfg.get("server") is False:              # syntax and index only
        return None
    if cfg.get("command"):
        return list(cfg["command"])
    for name, args in SERVERS:
        p = shutil.which(name)
        if p:
            return [p, *args]
    return None


def find_python(root: str, cfg: dict) -> str:
    if cfg.get("python"):
        return cfg["python"]
    exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    for d in (".venv", "venv", "env", ".env"):
        p = Path(root, d, *exe)
        if p.is_file():
            return str(p)
    return sys.executable


def setup(ctx):
    cfg = ctx.config

    def launch(root: str, data_dir: str) -> ServerLaunch | None:
        cmd = find_server(cfg)
        if not cmd:
            ctx.log.info("no Python language server: Python navigation uses the index (npm install -g pyright)")
            return None
        python = find_python(root, cfg)
        analysis = {"autoSearchPaths": True, "useLibraryCodeForTypes": True, "diagnosticMode": "openFilesOnly"}
        settings = {"python": {"pythonPath": python, "analysis": analysis},
                    "basedpyright": {"analysis": {**analysis, "typeCheckingMode": "standard"}}}
        return ServerLaunch(cmd, settings=settings)

    ctx.service.languages.register(LanguageSpec("python", (".py", ".pyi"), "python", ("tree_sitter_python", "language"),
                                                launch, title="Pyright"), ctx.name)
    ctx.on_unload(lambda: ctx.service.languages.unregister_owner(ctx.name))
