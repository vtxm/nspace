"""Java: tree-sitter symbols for the shared index and Eclipse JDT LS for semantic navigation.

The server is found in this order: [plugins.lang_java] command; `jdtls` on PATH; the vimconf installation
(${XDG_DATA_HOME:-~/.local/share}/vimconf/jdtls); <nspace data>/lsp/jdtls (scripts/setup_lsp.py installs it).
JDT LS needs Java 21+: [plugins.lang_java] java_home, else a JDK next to it (vimconf jdk-25, nspace lsp/jdk), else
JAVA_HOME / PATH. Every worktree gets its own JDT workspace under <nspace cache>/code/lsp-data/jdtls/.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path

from nspace.code.languages import LanguageSpec, ServerLaunch

NAME = "lang_java"
DESCRIPTION = "Java: tree-sitter + Eclipse JDT LS"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "server": True, "command": [], "java_home": "", "settings": {}}


def data_homes() -> list[Path]:
    from nspace import paths
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return [Path(xdg) / "vimconf", paths.data_dir() / "lsp"]


def find_jdk(cfg: dict) -> str | None:
    if cfg.get("java_home"):
        return os.path.expanduser(cfg["java_home"])
    for home in data_homes():
        for name in ("jdk-25", "jdk"):
            d = home / name
            if (d / "bin" / ("java.exe" if os.name == "nt" else "java")).exists():
                return str(d)
    return None


def find_jdtls(cfg: dict) -> list[str] | None:
    if cfg.get("server") is False:          # syntax and index only
        return None
    if cfg.get("command"):
        return list(cfg["command"])
    for exe in ("jdtls",):
        p = shutil.which(exe)
        if p:
            return [p]
    for home in data_homes():
        d = home / "jdtls"
        if next((d / "plugins").glob("org.eclipse.equinox.launcher_*.jar"), None):
            return ["<java>", str(d)]          # started with java directly (see java_command): no wrapper script
        if (d / "bin" / "jdtls").exists():
            return [str(d / "bin" / "jdtls")]
    return None


def java_command(jdtls_home: str, jdk: str | None) -> list[str]:
    """What bin/jdtls(.py) runs, without the Python wrapper (one process less; pythonw has no console to give it)."""
    home = Path(jdtls_home)
    launcher = sorted((home / "plugins").glob("org.eclipse.equinox.launcher_*.jar"))[-1]
    system = {"nt": "win"}.get(os.name, "mac" if sys.platform == "darwin" else "linux")
    import platform
    if platform.machine().lower() in ("arm64", "aarch64"):
        system += "_arm"
    java = str(Path(jdk) / "bin" / ("java.exe" if os.name == "nt" else "java")) if jdk else (shutil.which("java") or "java")
    return [java, "-Declipse.application=org.eclipse.jdt.ls.core.id1", "-Dosgi.bundles.defaultStartLevel=4",
            "-Declipse.product=org.eclipse.jdt.ls.core.product", "-Dosgi.checkConfiguration=true",
            f"-Dosgi.sharedConfiguration.area={home / ('config_' + system)}", "-Dosgi.sharedConfiguration.area.readOnly=true",
            "-Dosgi.configuration.cascaded=true", "-Xms256m", "-XX:+UseParallelGC",
            "--add-modules=ALL-SYSTEM", "--add-opens", "java.base/java.util=ALL-UNNAMED",
            "--add-opens", "java.base/java.lang=ALL-UNNAMED", "-jar", str(launcher)]


def setup(ctx):
    cfg = ctx.config

    def launch(root: str, data_dir: str) -> ServerLaunch | None:
        cmd = find_jdtls(cfg)
        if not cmd:
            ctx.log.info("jdtls not found: Java navigation uses the index (scripts/setup_lsp.py installs it)")
            return None
        # "2": the workspaces of before kept their import with the Eclipse files in the project; a new one imports again
        ws = Path(data_dir) / "jdtls" / ("2-" + hashlib.sha1(root.encode()).hexdigest()[:12])
        ws.mkdir(parents=True, exist_ok=True)
        env = {}
        jdk = find_jdk(cfg)
        if jdk:
            env = {"JAVA_HOME": jdk, "PATH": os.path.join(jdk, "bin") + os.pathsep + os.environ.get("PATH", "")}
        # nothing of jdtls in the user's project: the Eclipse files (.project, .classpath, .settings, .factorypath)
        # stay in its own workspace, and no build into bin/ (navigation does not need class files) - they made every
        # module of the project untracked ("все каталоги красные")
        settings = {"java": {"import": {"gradle": {"enabled": True}, "maven": {"enabled": True},
                                        "generatesMetadataFilesAtProjectRoot": False},
                             "autobuild": {"enabled": False},
                             "references": {"includeDecompiledSources": False}, **cfg.get("settings", {})}}
        if cmd[0] == "<java>":
            cmd = java_command(cmd[1], jdk)
        return ServerLaunch(cmd + ["-data", str(ws)], env=env, settings=settings,
                            init_options={"settings": settings, "extendedClientCapabilities": {"classFileContentsSupport": False}})

    ctx.service.languages.register(LanguageSpec("java", (".java",), "java", ("tree_sitter_java", "language"), launch,
                                                title="Eclipse JDT LS"), ctx.name)
    ctx.on_unload(lambda: ctx.service.languages.unregister_owner(ctx.name))
