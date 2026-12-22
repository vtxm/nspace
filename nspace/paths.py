"""Where nspace keeps things on the user's machine: the OS conventions, nothing inside projects.

| what                                  | Windows                     | macOS                                   | Linux                         |
|---------------------------------------|-----------------------------|-----------------------------------------|-------------------------------|
| config (config.toml, user plugins)    | %APPDATA%\\nspace            | ~/Library/Application Support/nspace    | $XDG_CONFIG_HOME/nspace       |
| data (database, plugin files, threads,| %LOCALAPPDATA%\\nspace       | ~/Library/Application Support/nspace    | $XDG_DATA_HOME/nspace         |
|   installed language servers)         |                             |                                         |   (~/.local/share/nspace)     |
| logs                                  | %LOCALAPPDATA%\\nspace\\Logs  | ~/Library/Logs/nspace                   | $XDG_STATE_HOME/nspace/logs   |
| cache (code index, LSP workspaces)    | %LOCALAPPDATA%\\nspace\\Cache | ~/Library/Caches/nspace                 | $XDG_CACHE_HOME/nspace        |

`NSPACE_HOME` puts everything under one folder instead (portable setups, tests): config/, data/, logs/, cache/.
The cache can be deleted at any time; data cannot.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP = "nspace"
LEGACY = Path.home() / ".nspace"


def _env(name: str, default: Path) -> Path:
    v = os.environ.get(name)
    return Path(v) if v else default


def _home() -> Path | None:
    v = os.environ.get("NSPACE_HOME")
    return Path(os.path.expanduser(v)) if v else None


def config_dir() -> Path:
    if h := _home():
        return h / "config"
    if os.name == "nt":
        return _env("APPDATA", Path.home() / "AppData" / "Roaming") / APP
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    return _env("XDG_CONFIG_HOME", Path.home() / ".config") / APP


def data_dir() -> Path:
    if h := _home():
        return h / "data"
    if os.name == "nt":
        return _env("LOCALAPPDATA", Path.home() / "AppData" / "Local") / APP
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    return _env("XDG_DATA_HOME", Path.home() / ".local" / "share") / APP


def log_dir() -> Path:
    if h := _home():
        return h / "logs"
    if os.name == "nt":
        return data_dir() / "Logs"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / APP
    return _env("XDG_STATE_HOME", Path.home() / ".local" / "state") / APP / "logs"


def cache_dir() -> Path:
    if h := _home():
        return h / "cache"
    if os.name == "nt":
        return data_dir() / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / APP
    return _env("XDG_CACHE_HOME", Path.home() / ".cache") / APP


def migrate_legacy(log=print) -> list[str]:
    """Move what an earlier version kept in ~/.nspace to the places above (once; never overwrites)."""
    if not LEGACY.is_dir() or _home():
        return []
    moves = [(LEGACY / "config.toml", config_dir() / "config.toml"),
             (LEGACY / "plugins", config_dir() / "plugins"),
             (LEGACY / "nspace.db", data_dir() / "nspace.db"),
             (LEGACY / "nspace.db-wal", data_dir() / "nspace.db-wal"),
             (LEGACY / "nspace.db-shm", data_dir() / "nspace.db-shm"),
             (LEGACY / "files", data_dir() / "files"),
             (LEGACY / "lsp", data_dir() / "lsp"),
             (LEGACY / "code" / "workspaces.json", data_dir() / "code" / "workspaces.json")]
    for p in LEGACY.glob("instance-*.id"):
        moves.append((p, data_dir() / p.name))
    done = []
    for src, dst in moves:
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            done.append(f"{src} -> {dst}")
    if done:
        log("nspace: moved from ~/.nspace:\n  " + "\n  ".join(done) +
            "\n  (logs, caches and the transcript scan state are rebuilt; ~/.nspace can be deleted)")
    return done


_TOOLS: dict[str, str | None] = {}


def tool(name: str) -> str | None:
    """A program's full path, also when this process's PATH does not have it yet: a package manager (winget, scoop)
    puts its folder on the user's PATH in the registry, and a process started before that (the desktop, a shortcut)
    keeps the old PATH until the next login - the program is installed but `which` does not find it. Remembered
    once found; a miss is looked up again (it may be installed meanwhile)."""
    if p := _TOOLS.get(name):
        return p
    p = shutil.which(name) or _tool_elsewhere(name)
    if p:
        _TOOLS[name] = p
    return p


def _tool_elsewhere(name: str) -> str | None:
    if os.name != "nt":
        for d in (Path.home() / ".cargo" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
            if (d / name).is_file():
                return str(d / name)
        return None
    dirs: list[str] = []
    try:
        import winreg
        for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(root, key) as k:
                    dirs += os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).split(";")
            except OSError:
                pass
    except ImportError:
        pass
    local = _env("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    dirs += [str(local / "Microsoft" / "WinGet" / "Links"), str(Path.home() / "scoop" / "shims"),
             os.path.expandvars(r"%ProgramData%\chocolatey\bin"), str(Path.home() / ".cargo" / "bin")]
    for d in dirs:
        if d.strip() and (p := shutil.which(name, path=d.strip())):
            return p
    pk = local / "Microsoft" / "WinGet" / "Packages"         # winget's portable packages, when Links is not there
    if pk.is_dir():
        for p in sorted(pk.glob(f"*/*/{name}.exe")) + sorted(pk.glob(f"*/{name}.exe")):
            return str(p)
    return None
