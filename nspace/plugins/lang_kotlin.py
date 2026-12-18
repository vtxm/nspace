"""Kotlin: tree-sitter symbols for the shared index and the JetBrains Kotlin LSP for semantic navigation.

The server is found in this order: [plugins.lang_kotlin] command; `kotlin-lsp` on PATH; the vimconf installation
(${XDG_DATA_HOME:-~/.local/share}/vimconf/kotlin-current/bin/intellij-server); <nspace data>/lsp/kotlin
(scripts/setup_lsp.py). Maven projects need Maven or the project's Maven Wrapper for the import.
"""
from __future__ import annotations

import os
import shutil

from nspace.code.languages import LanguageSpec, ServerLaunch
from nspace.plugins.lang_java import data_homes, find_jdk

NAME = "lang_kotlin"
DESCRIPTION = "Kotlin: tree-sitter + JetBrains Kotlin LSP"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "server": True, "command": [], "java_home": ""}


def find_server(cfg: dict) -> list[str] | None:
    if cfg.get("server") is False:          # syntax and index only
        return None
    if cfg.get("command"):
        return list(cfg["command"])
    p = shutil.which("kotlin-lsp")
    if p:
        return [p, "--stdio"]
    names = ("intellij-server.exe", "intellij-server.bat", "intellij-server.cmd", "kotlin-lsp.cmd") if os.name == "nt" \
        else ("intellij-server", "kotlin-lsp.sh")
    for home in data_homes():
        for d in (home / "kotlin-current" / "bin", home / "kotlin" / "bin"):
            for n in names:
                if (d / n).exists():
                    return [str(d / n), "--stdio"]
    return None


def setup(ctx):
    cfg = ctx.config

    def launch(root: str, data_dir: str) -> ServerLaunch | None:
        cmd = find_server(cfg)
        if not cmd:
            ctx.log.info("Kotlin LSP not found: Kotlin navigation uses the index (scripts/setup_lsp.py installs it)")
            return None
        env = {}
        jdk = find_jdk(cfg)
        if jdk:
            env = {"JAVA_HOME": jdk}
        return ServerLaunch(cmd, env=env)

    ctx.service.languages.register(LanguageSpec("kotlin", (".kt", ".kts"), "kotlin", ("tree_sitter_kotlin", "language"),
                                                launch, title="JetBrains Kotlin LSP"), ctx.name)
    ctx.on_unload(lambda: ctx.service.languages.unregister_owner(ctx.name))
