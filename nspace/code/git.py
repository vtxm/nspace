"""Async git helpers used by the code index. Every call is a short subprocess; no shell."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

ZERO = "0" * 40


class GitError(RuntimeError):
    pass


async def git(cwd: str | Path, *args: str, input: bytes | None = None, check: bool = True, timeout: float = 120) -> bytes:
    # A short git run goes through subprocess.run in a worker thread, not asyncio's subprocesses: on Windows a task
    # cancelled while asyncio starts a process can wait for it forever (the service would never stop). Cancelling
    # this await returns at once; the thread finishes the short run by itself, and the timeout kills a stuck one.
    import subprocess

    def run():
        return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=str(cwd), input=input,
                              stdin=None if input is not None else subprocess.DEVNULL,
                              capture_output=True, timeout=timeout)
    try:
        proc = await asyncio.to_thread(run)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out") from None
    except FileNotFoundError:
        raise GitError("git is not installed (or not on PATH)") from None
    out, err = proc.stdout, proc.stderr
    if check and proc.returncode:
        raise GitError(explain(err.decode("utf-8", "replace").strip(), f"git {' '.join(args[:3])}"))
    return out


def explain(stderr: str, what: str = "git") -> str:
    """git's message, shortened, with the fix for the common case of a folder git does not trust."""
    m = re.search(r"dubious ownership in repository at '([^']+)'", stderr)
    if m:
        return (f"git does not trust {m.group(1)}: the folder belongs to another Windows user (e.g. a disk from "
                f"another system). Fix, once: git config --global --add safe.directory {m.group(1)}")
    return f"{what}: {stderr}"


@dataclass
class WorktreeInfo:
    root: str            # top level of the worktree (normalized)
    git_dir: str
    common_dir: str      # shared by all worktrees of the repository
    object_format: str = "sha1"
    plain: bool = False  # a folder without git: indexed from the files on disk, no baseline, no deltas


def plain_info(path: str | Path) -> WorktreeInfo:
    """A folder that is not (or cannot be used as) a git worktree: its own index, every file read from disk."""
    root = norm(path)
    return WorktreeInfo(root, "", root, "sha1", plain=True)


def norm(p: str | Path) -> str:
    """A key for comparing paths (lower case on Windows). Not for paths inside a worktree: use rel_path for those."""
    return os.path.normcase(os.path.realpath(str(p)))


def rel_path(root: str, path: str | Path) -> str | None:
    """`path` relative to the worktree `root` (a norm() key), '/'-separated, in the file's real letter case (what git
    and the index store: on Windows norm() would turn src/Base.java into src/base.java). None: outside the root."""
    real = os.path.realpath(str(path))
    n = os.path.normcase(real)
    if n == root:
        return "."
    if not n.startswith(root + os.sep):
        return None
    return real[len(root) + 1:].replace("\\", "/")


async def worktree_info(path: str | Path) -> WorktreeInfo:
    d = Path(path)
    if d.is_file():
        d = d.parent
    out = (await git(d, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir")).decode()
    top, gdir, common = out.strip().splitlines()[:3]
    fmt = (await git(d, "rev-parse", "--show-object-format", check=False)).decode().strip() or "sha1"
    return WorktreeInfo(norm(top), norm(gdir), norm(common), fmt)


async def worktree_list(cwd: str) -> list[dict]:
    try:
        out = (await git(cwd, "worktree", "list", "--porcelain", "-z")).decode("utf-8", "replace")
        sep = "\0"
    except GitError:                       # git < 2.36: no -z
        out = (await git(cwd, "worktree", "list", "--porcelain")).decode("utf-8", "replace")
        sep = "\n"
    items, cur = [], {}
    for field in out.split(sep):
        if not field:
            if cur:
                items.append(cur)
                cur = {}
            continue
        k, _, v = field.partition(" ")
        if k == "worktree":
            cur["path"] = norm(v)
        else:
            cur[k] = v or True
    if cur:
        items.append(cur)
    return items


async def rev(cwd: str, ref: str) -> str | None:
    out = await git(cwd, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
    return out.decode().strip() or None


async def current_branch(cwd: str) -> str | None:
    out = await git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return out.decode().strip() or None


async def baseline_ref(cwd: str, configured: str | None = None) -> str | None:
    """The branch every worktree is compared with: configured > origin/HEAD > main > master (local, then remote)."""
    if configured:
        return configured if await rev(cwd, configured) else None
    out = (await git(cwd, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False)).decode().strip()
    cands = []
    if out:
        name = out.rsplit("/", 1)[-1]
        cands += [name, out.replace("refs/remotes/", "")]
    cands += ["main", "master", "origin/main", "origin/master"]
    for c in cands:
        if await rev(cwd, c):
            return c
    return None


async def ls_tree(cwd: str, commit: str) -> dict[str, str]:
    """path -> blob id of every regular file (no symlinks, no submodules)."""
    out = await git(cwd, "ls-tree", "-r", "-z", "--full-tree", commit, timeout=300)
    files = {}
    for rec in out.split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        mode, typ, oid = meta.split(b" ")
        if typ == b"blob" and mode in (b"100644", b"100755"):
            files[path.decode("utf-8", "replace")] = oid.decode()
    return files


async def diff_tree(cwd: str, a: str, b: str) -> dict[str, str | None]:
    """path -> new blob id (None: deleted) between two commits."""
    if a == b:
        return {}
    out = await git(cwd, "diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", a, b, timeout=300)
    parts = out.split(b"\0")
    res: dict[str, str | None] = {}
    i = 0
    while i < len(parts) - 1:
        meta = parts[i]
        if not meta.startswith(b":"):
            i += 1
            continue
        path = parts[i + 1].decode("utf-8", "replace")
        _, new_mode, _, new_oid, status = meta[1:].split(b" ")
        if status.startswith(b"D") or new_oid.decode() == ZERO:
            res[path] = None
        elif new_mode in (b"100644", b"100755"):
            res[path] = new_oid.decode()
        else:
            res[path] = None       # became a symlink / submodule: not indexed
        i += 2
    return res


async def status(cwd: str, paths: list[str] | None = None) -> dict[str, str]:
    """Paths that differ in the working tree from HEAD: path -> 'modified' | 'deleted' | 'untracked'."""
    args = ["status", "--porcelain=v2", "-z", "--untracked-files=all", "--no-renames", "--ignore-submodules=all"]
    if paths:
        args += ["--", *paths]
    out = await git(cwd, *args, timeout=300)
    res = {}
    for rec in out.split(b"\0"):
        if not rec:
            continue
        s = rec.decode("utf-8", "replace")
        if s.startswith("? "):
            res[s[2:]] = "untracked"
        elif s.startswith(("1 ", "u ")):
            fields = s.split(" ", 8 if s[0] == "1" else 10)
            xy, path = fields[1], fields[-1]
            res[path] = "deleted" if "D" in xy else "modified"
        elif s.startswith("2 "):      # a rename despite --no-renames (old git): take the new path
            res[s.split(" ", 9)[-1]] = "modified"
    return res


def blob_id(data: bytes, fmt: str = "sha1") -> str:
    """The git blob id of these bytes (what `git hash-object` gives without filters)."""
    h = hashlib.sha256() if fmt == "sha256" else hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


class CatFile:
    """One long-running `git cat-file --batch` per repository: blob contents by id, streamed."""

    def __init__(self, cwd: str):
        self.cwd = cwd
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()

    async def _start(self):
        self.proc = await asyncio.create_subprocess_exec("git", "cat-file", "--batch", cwd=self.cwd,
                                                         stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                         stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024)

    async def read(self, oids: list[str], max_size: int) -> dict[str, bytes | None]:
        """oid -> content (None: missing or larger than max_size)."""
        async with self.lock:
            if self.proc is None or self.proc.returncode is not None:
                await self._start()
            p = self.proc
            out: dict[str, bytes | None] = {}
            p.stdin.write("".join(o + "\n" for o in oids).encode())
            await p.stdin.drain()
            for oid in oids:
                header = (await p.stdout.readline()).decode().split()
                if len(header) < 3 or header[1] == "missing":
                    out[oid] = None
                    continue
                size = int(header[2])
                data = await p.stdout.readexactly(size + 1)
                out[oid] = data[:-1] if size <= max_size else None
            return out

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 3)
            except asyncio.TimeoutError:
                self.proc.kill()
