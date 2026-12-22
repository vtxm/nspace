"""nspace: a workspace service for an engineer working with many AI agent sessions."""
__version__ = "0.1.0"


def build_id() -> str:
    """A fingerprint of the code on disk (names, sizes, times of the package's files): a running service whose
    build differs from the IDE's is old code (the IDE restarts it)."""
    global _BUILD
    if _BUILD is None:
        import hashlib
        import os
        root = os.path.dirname(os.path.abspath(__file__))
        h = hashlib.sha1()
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in ("__pycache__", "node_modules", "dist", "static"))
            for f in sorted(files):
                if f.endswith(".py"):
                    st = os.stat(os.path.join(d, f))
                    h.update(f"{os.path.relpath(os.path.join(d, f), root)}:{st.st_size}:{st.st_mtime_ns}".encode())
        _BUILD = h.hexdigest()[:12]
    return _BUILD


def _git_version() -> dict:
    """The commit of the code (when it runs from a git checkout): {commit, date, dirty}; {} otherwise."""
    import os
    import subprocess
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.exists(os.path.join(repo, ".git")):
        return {}
    flags = 0x08000000 if os.name == "nt" else 0                         # CREATE_NO_WINDOW: no console flashes
    try:
        out = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%h|%cd", "--date=format:%Y-%m-%d %H:%M"],
                             capture_output=True, text=True, timeout=10, creationflags=flags).stdout.strip()
        dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain", "--untracked-files=no", "--", "nspace"],
                               capture_output=True, text=True, timeout=10, creationflags=flags).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return {}
    if "|" not in out:
        return {}
    commit, date = out.split("|", 1)
    return {"commit": commit, "date": date, "dirty": bool(dirty)}


def version_info() -> dict:
    """What code this process runs: the version, the commit and its date (as it was when the process started), local
    changes, the build fingerprint."""
    _VER_THREAD.join(15)
    return {"version": __version__, **_VER, "build": build_id()}


def version_text(v: dict | None = None) -> str:
    """"0.1.0 · ea79847 of 2026-12-21 19:30 (+ local changes)"."""
    v = v or version_info()
    s = v.get("version", "?")
    if v.get("commit"):
        s += f" · {v['commit']} of {v.get('date', '?')}" + (" + local changes" if v.get("dirty") else "")
    return s


def _load_version() -> None:
    _VER.update(_git_version())


_BUILD: str | None = None
_VER: dict = {}
build_id()      # now, at the start: computed later it would fingerprint code edited after this process loaded its own
# the commit as it is now, at the start (later the checkout may have moved on while this process runs the old code);
# in a thread: the start does not wait for git
import threading as _threading  # noqa: E402

_VER_THREAD = _threading.Thread(target=_load_version, name="nspace-version", daemon=True)
_VER_THREAD.start()
