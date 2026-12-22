"""Fallback search on the files on disk while the index is incomplete: ripgrep, else git grep."""
from __future__ import annotations

import asyncio
import json

from nspace import paths
from nspace.code import camel

EXCLUDES = ["!.git", "!node_modules", "!.gradle", "!build", "!target", "!.venv", "!out", "!.idea", "!.nspace"]


def _utf16(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


async def _lines(args: list[str], cwd: str, limit: int, parse) -> tuple[list[dict], bool]:
    # rg / git grep in a worker thread (asyncio subprocesses can hang a cancelled task on Windows); a search the
    # user typed past is cancelled often: the flag makes the thread kill the process at once
    import subprocess
    import threading
    stop = threading.Event()

    def run():
        rows: list[dict] = []
        limited = False
        try:
            proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        except OSError:
            return rows, limited
        try:
            for raw in proc.stdout:
                if stop.is_set():
                    break
                parse(raw.decode("utf-8", "replace").rstrip("\r\n"), rows)
                if len(rows) >= limit:
                    limited = True
                    del rows[limit:]
                    break
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()
        return rows, limited
    try:
        return await asyncio.to_thread(run)
    except asyncio.CancelledError:
        stop.set()
        raise


def file_mask(mask: str | None):
    """Find in Files' file mask, as IDEA's: globs split by commas (`*.java, *.kt`), `!` excludes (`!*Test.java`). A glob
    without `/` is the file name's, one with `/` the path's (`src/**`). A predicate on a relative path, or None: all."""
    import fnmatch
    parts = [x.strip() for x in (mask or "").split(",") if x.strip()]
    if not parts:
        return None
    inc = [x for x in parts if not x.startswith("!")]
    exc = [x[1:].strip() for x in parts if x.startswith("!")]

    def hit(g, path):
        g = g.replace("\\", "/")
        if "/" in g:
            return fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, "*/" + g.lstrip("/"))
        return fnmatch.fnmatch(path.rsplit("/", 1)[-1], g)
    return lambda path: (not inc or any(hit(g, path) for g in inc)) and not any(hit(g, path) for g in exc)


async def text(root: str, query: str, case_sensitive: bool = False, word: bool = False,
               limit: int = 1500, mask: str | None = None) -> tuple[list[dict], bool, str]:
    """(rows, limited, tool)"""
    ok = file_mask(mask)
    if rg := paths.tool("rg"):
        args = [rg, "--json", "--hidden", "--fixed-strings", "--no-messages"]
        for g in EXCLUDES:
            args += ["-g", g]
        for g in [x.strip() for x in (mask or "").split(",") if x.strip()]:
            args += ["-g", g]
        args.append("--case-sensitive" if case_sensitive or word else "--ignore-case")
        if word:
            args.append("--word-regexp")
        args += ["--", query, "."]

        def parse(line, rows):
            if not line:
                return
            ev = json.loads(line)
            if ev.get("type") != "match":
                return
            d = ev["data"]
            path = (d.get("path") or {}).get("text", "").replace("\\", "/").removeprefix("./")
            if ok and not ok(path):
                return
            full = (d.get("lines") or {}).get("text", "").rstrip("\n")
            b = full.encode("utf-8")
            for m in d.get("submatches", []):
                start = b[:m["start"]].decode("utf-8", "replace")
                end = b[:m["end"]].decode("utf-8", "replace")
                rows.append({"path": path, "line": d["line_number"], "col": _utf16(start) + 1, "end_col": _utf16(end) + 1,
                             "text": full.strip(), "text_full": full})
        rows, limited = await _lines(args, root, limit, parse)
        return rows, limited, "rg"
    args = ["git", "grep", "-n", "--column", "-I", "--untracked", "-F"]
    if not case_sensitive and not word:
        args.append("-i")
    if word:
        args.append("-w")
    args += ["-e", query]

    def parse_git(line, rows):
        parts = line.split(":", 3)
        if len(parts) == 4 and parts[1].isdigit() and (not ok or ok(parts[0])):
            full = parts[3]
            rows.append({"path": parts[0], "line": int(parts[1]), "col": int(parts[2]), "text": full.strip(),
                         "text_full": full})
    rows, limited = await _lines(args, root, limit, parse_git)
    return rows, limited, "git grep"


async def files(root: str, needle: str, limit: int = 1500) -> tuple[list[dict], bool, str]:
    if rg := paths.tool("rg"):
        args = [rg, "--files", "--hidden", "--no-messages"]
        for g in EXCLUDES:
            args += ["-g", g]
        tool = "rg"
    else:
        args = ["git", "ls-files", "--cached", "--others", "--exclude-standard"]
        tool = "git ls-files"

    def parse(line, rows):
        p = line.replace("\\", "/").removeprefix("./")
        k = camel.path_rank(needle, p)              # as IDEA: CamelHumps on the file name (camel.py)
        if k is not None:
            rows.append({"path": p, "line": 1, "col": 1, "_k": k})
    rows, limited = await _lines(args, root, limit, parse)
    rows.sort(key=lambda r: r.pop("_k"))
    return rows, limited, tool
