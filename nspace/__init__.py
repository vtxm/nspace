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


_BUILD: str | None = None
build_id()      # now, at the start: computed later it would fingerprint code edited after this process loaded its own
