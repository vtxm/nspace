"""Shared, incremental code index of one repository (all its worktrees), in its own SQLite database.

Model
- Content-addressed: a blob (git object id of a file's bytes) is parsed once: its text goes to a trigram FTS table
  (substring search), its symbols to `symbols`. Every worktree reuses what is already indexed.
- Baseline: the snapshot of the main branch (`main`/`master`, `origin/HEAD`, or `[code] baseline`): path -> blob,
  read with `git ls-tree` (no file reads). When the branch moves, the new snapshot is built from the old one plus
  `git diff-tree`, written under the new commit, then switched to in one short transaction.
- Delta of a worktree: paths whose content differs from the baseline: the commits of its HEAD (`git diff-tree
  <base> HEAD`) overridden by uncommitted and untracked files (`git status`, content hashed here). A worktree on
  an old commit has a big delta; other worktrees are not affected.
- Invalidation is exact because content never changes under an id: only the path -> blob mapping changes. A file
  edit replaces one delta row; a baseline move rewrites the snapshot and recomputes every delta.
- Garbage: worktrees that no longer exist lose their delta; blobs nobody references are deleted (`gc`).

Concurrency: syncs of one repository are serialized (asyncio lock); every write is a short transaction; the
parsing runs in worker processes; queries are reads in worker threads.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

from nspace.code import camel
from typing import Callable

from nspace.code import git as G, refs as R
from nspace.code.treesitter import hierarchy as ts_hierarchy, usage_kind
from nspace.db import Database
from nspace.db.migrate import migrate

log = logging.getLogger("nspace.code.index")
MAX_FILE = 2 * 1024 * 1024
LIMIT = 1500
SCAN_BATCH = 64
# folders that are never indexed nor watched (build output, caches, tools' state)
SKIP_DIRS = (".git", "node_modules", "build", "target", ".gradle", ".idea", "out", ".nspace", "__pycache__", ".venv",
             "venv", ".mypy_cache", ".pytest_cache", ".tox", ".svn", ".hg")
PLAIN_MAX_FILES = 200_000


def scan_folder(root: str, max_files: int = PLAIN_MAX_FILES) -> tuple[list[str], bool]:
    """Every regular file under `root` (relative, '/'-separated), skipping SKIP_DIRS. True when cut at max_files."""
    out: list[str] = []
    stack = [""]
    while stack:
        rel = stack.pop()
        try:
            it = os.scandir(os.path.join(root, rel) if rel else root)
        except OSError:
            continue
        with it:
            for e in it:
                r = f"{rel}/{e.name}" if rel else e.name
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir():
                        if e.name not in SKIP_DIRS:
                            stack.append(r)
                    elif e.is_file():
                        out.append(r)
                        if len(out) >= max_files:
                            return out, True
                except OSError:
                    continue
    return out, False


def _upper_glob(pattern: str) -> str | None:
    """GLOB (case kept) of the pattern's capitals in order: '*R*M*' for RMana."""
    ups = [ch for ch, _ in camel.parse(pattern) if ch.isupper() and ch not in "*?[]"]
    return "*" + "*".join(ups) + "*" if ups else None


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _glob(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


def _utf16(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def _decode(data: bytes) -> tuple[str, str | None]:
    """(state, text)"""
    if len(data) > MAX_FILE:
        return "large", None
    if b"\0" in data[:8192]:
        return "binary", None
    return "text", data.decode("utf-8", "replace").replace("\r\n", "\n")


class RepoIndex:
    def __init__(self, common_dir: str, db_path: Path, parse: Callable, on_event: Callable, baseline: str | None = None):
        self.common_dir = common_dir
        self.db = Database(db_path)
        self.parse = parse                      # async (items) -> [(oid, symbols, error)]
        self.on_event = on_event                # async (topic, data)
        self.baseline_cfg = baseline
        self.lock = asyncio.Lock()              # serializes syncs of this repository
        self.cat: G.CatFile | None = None
        self.fresh: dict[str, bytes] = {}       # content of working-tree files hashed during a sync, until indexed
        self.overlays: dict[tuple[int, str], tuple[str, list[dict]]] = {}
        self.overlay_refs: dict[tuple[int, str], dict | None] = {}     # an unsaved buffer's references
        self._ref_views: dict[int, tuple] = {}  # wt -> (signature, qnames, oid -> path)
        self.object_format = "sha1"
        self._index_task: asyncio.Task | None = None
        self._index_again = False
        self.indexed_total = 0
        self._ref_cache: tuple[str | None, float] | None = None
        self.plain = False                      # a folder without git: no baseline, files read from disk
        self.max_files = PLAIN_MAX_FILES
        self.roots: set[str] = set()            # worktree roots: where a blob not in git is read from
        self._stat: dict[tuple[str, str], tuple[int, int, str]] = {}   # (root, path) -> (size, mtime_ns, oid)

    async def open(self) -> None:
        await asyncio.to_thread(migrate, self.db, "nspace.code.patches")

    async def check_parsers(self, signature: str) -> None:
        """Symbols depend on the grammars that were installed when a blob was parsed. When that set changes (e.g.
        tree-sitter installed after the first indexing), the parsed blobs are dropped and parsed again (their text
        stays; content comes back from git or the disk)."""
        if await self.meta("parsers") == signature:
            return

        def w(c):
            n = c.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
            c.execute("DELETE FROM symbols")
            c.execute("DELETE FROM blobs")
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('parsers', ?)", (signature,))
            return n
        n = await self.db.awrite(w)
        if n:
            log.info("%s: parsers changed, %d files will be parsed again", self.common_dir, n)

    async def check_text_parsers(self) -> None:
        """Languages read without a grammar (TLA+): when their rules change, only their files are parsed again."""
        import importlib

        from nspace.code.treesitter import TEXT_PARSERS
        sig = ",".join(f"{e}={getattr(importlib.import_module(m), 'VERSION', '')}" for e, m in sorted(TEXT_PARSERS.items()))
        if await self.meta("text_parsers") == sig:
            return

        def w(c):
            for ext in TEXT_PARSERS:
                like = f"%{ext}"
                c.execute("DELETE FROM symbols WHERE oid IN (SELECT oid FROM blobs WHERE path_hint LIKE ?)", (like,))
                c.execute("DELETE FROM blobs WHERE path_hint LIKE ?", (like,))
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('text_parsers', ?)", (sig,))
        await self.db.awrite(w)

    async def close(self) -> None:
        if self._index_task:
            self._index_task.cancel()
        if self.cat:
            await self.cat.close()
        self.db.close()

    # ------------------------------------------------------------------ meta
    def _meta(self, c, key: str) -> str | None:
        r = c.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    async def meta(self, key: str) -> str | None:
        return await self.db.aread(lambda c: self._meta(c, key))

    # ------------------------------------------------------------------ worktrees
    async def add_worktree(self, info: G.WorktreeInfo) -> int:
        self.object_format = info.object_format
        self.plain = info.plain
        self.roots.add(info.root)
        if self.cat is None and not info.plain:
            self.cat = G.CatFile(info.root)
        now = time.time()

        def w(c):
            c.execute("INSERT INTO worktrees (path, git_dir, opened_at, last_used) VALUES (?,?,?,?)"
                      " ON CONFLICT(path) DO UPDATE SET git_dir = excluded.git_dir, last_used = excluded.last_used",
                      (info.root, info.git_dir, now, now))
            return c.execute("SELECT id FROM worktrees WHERE path = ?", (info.root,)).fetchone()[0]
        return await self.db.awrite(w)

    async def worktrees(self) -> list[dict]:
        return await self.db.aquery("SELECT * FROM worktrees ORDER BY id")

    async def worktree(self, wt: int) -> dict | None:
        return await self.db.aone("SELECT * FROM worktrees WHERE id = ?", (wt,))

    # ------------------------------------------------------------------ baseline
    async def sync_base(self, cwd: str) -> bool:
        """Follow the baseline branch. Returns True when the snapshot changed (every delta must be recomputed)."""
        now = time.time()
        if self._ref_cache and now - self._ref_cache[1] < 60:
            ref = self._ref_cache[0]
        else:
            ref = await G.baseline_ref(cwd, self.baseline_cfg)
            self._ref_cache = (ref, now)
        commit = await G.rev(cwd, ref) if ref else None
        old = await self.meta("base_commit")
        if commit is None:
            commit = "none"
        if commit == old:
            return False
        if commit == "none":
            files: dict[str, str] = {}
        elif old and old != "none":
            changes = await G.diff_tree(cwd, old, commit)
            await self.db.awrite(lambda c: c.execute(
                "INSERT OR IGNORE INTO base_files (commit_id, path, oid) SELECT ?, path, oid FROM base_files WHERE commit_id = ?",
                (commit, old)))
            await self._apply_base_changes(commit, changes)
            files = None  # type: ignore
        else:
            files = await G.ls_tree(cwd, commit)
        if files is not None:
            items = list(files.items())
            for i in range(0, len(items), 5000):
                part = items[i:i + 5000]
                await self.db.awrite(lambda c, part=part: c.executemany(
                    "INSERT OR REPLACE INTO base_files (commit_id, path, oid) VALUES (?,?,?)", [(commit, p, o) for p, o in part]))

        def switch(c):
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('base_commit', ?)", (commit,))
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('base_ref', ?)", (ref or "",))
        await self.db.awrite(switch)
        # the old snapshot goes in chunks
        if old:
            while await self.db.awrite(lambda c: c.execute(
                    "DELETE FROM base_files WHERE rowid IN (SELECT rowid FROM base_files WHERE commit_id = ? LIMIT 5000)",
                    (old,)).rowcount):
                pass
        log.info("%s: baseline %s -> %s (%s)", self.common_dir, (old or "-")[:10], commit[:10], ref)
        await self.on_event("code.baseline.changed", {"repo": self.common_dir, "ref": ref, "commit": commit, "old": old})
        return True

    async def _apply_base_changes(self, commit: str, changes: dict[str, str | None]) -> None:
        items = list(changes.items())
        for i in range(0, len(items), 2000):
            part = items[i:i + 2000]

            def w(c, part=part):
                for p, o in part:
                    if o is None:
                        c.execute("DELETE FROM base_files WHERE commit_id = ? AND path = ?", (commit, p))
                    else:
                        c.execute("INSERT OR REPLACE INTO base_files (commit_id, path, oid) VALUES (?,?,?)", (commit, p, o))
            await self.db.awrite(w)

    # ------------------------------------------------------------------ worktree delta
    async def _hash_files(self, root: str, paths: list[str]) -> dict[str, str | None]:
        def run():
            out = {}
            for p in paths:
                f = Path(root) / p
                try:
                    if not f.is_file() or f.is_symlink():
                        out[p] = None
                        self._stat.pop((root, p), None)
                        continue
                    st = f.stat()
                    known = self._stat.get((root, p))
                    if known and known[0] == st.st_size and known[1] == st.st_mtime_ns:
                        out[p] = known[2]              # unchanged since the last look: not read again
                        continue
                    if st.st_size > MAX_FILE:
                        data = b"\0large:" + str(st.st_mtime_ns).encode()   # not indexed: a unique id is enough
                    else:
                        data = f.read_bytes()
                except OSError:
                    out[p] = None
                    continue
                oid = G.blob_id(data, self.object_format)
                out[p] = oid
                self._stat[(root, p)] = (st.st_size, st.st_mtime_ns, oid)
                if len(self.fresh) < 5000:
                    self.fresh[oid] = data
            return out
        return await asyncio.to_thread(run)

    async def sync_worktree(self, wt: int, paths: list[str] | None = None, force: bool = False) -> dict:
        """Recompute the worktree's delta (all paths, or only `paths`). Returns {changed: [...], head, ...}."""
        async with self.lock:
            row = await self.worktree(wt)
            if not row:
                raise KeyError(f"no worktree {wt}")
            root = row["path"]
            if self.plain:                      # no git: every file is "untracked", the delta is the whole folder
                base_changed, base, head, branch = False, "none", None, None
                if paths is None:
                    files, cut = await asyncio.to_thread(scan_folder, root, self.max_files)
                    if cut:
                        log.warning("%s: more than %d files, the rest is not indexed", root, self.max_files)
                    st = dict.fromkeys(files, "untracked")
                else:
                    st = {p: "untracked" if os.path.isfile(os.path.join(root, p)) else "deleted" for p in paths}
            else:
                base_changed = await self.sync_base(root) if paths is None else False
                base = await self.meta("base_commit") or "none"
                head = await G.rev(root, "HEAD")
                branch = await G.current_branch(root)
                st = await G.status(root, paths)
            sig = await asyncio.to_thread(_status_sig, root, st)
            if paths is None and not force and not base_changed and row["head"] == head and row["base_commit"] == base \
                    and row["status_sig"] == sig:
                self.schedule_indexing()        # nothing changed, but an earlier run may have stopped half-way
                return {"worktree": wt, "root": root, "head": head, "branch": branch, "base": base, "changed": [],
                        "base_changed": False, "delta": None, "unchanged": True}
            if head and base != "none":
                committed = await G.diff_tree(root, base, head) if paths is None else \
                    await self._diff_paths(root, base, head, paths)
            elif head:
                committed = {p: o for p, o in (await G.ls_tree(root, head)).items() if paths is None or p in paths}
            else:
                committed = {}
            dirty_paths = list(st)
            hashed = await self._hash_files(root, dirty_paths)
            delta: dict[str, tuple[str | None, str]] = {p: (o, "commit") for p, o in committed.items()}
            for p in dirty_paths:
                delta[p] = (None if st[p] == "deleted" else hashed.get(p), "untracked" if st[p] == "untracked" else "dirty")
            if paths is not None:
                for p in paths:
                    delta.setdefault(p, (None, "_same") if p not in committed else delta[p])

            def w(c):
                base_oids = {}
                keys = list(delta)
                for i in range(0, len(keys), 500):
                    part = keys[i:i + 500]
                    for p, o in c.execute(f"SELECT path, oid FROM base_files WHERE commit_id = ? AND path IN ({','.join('?' * len(part))})",
                                          (base, *part)):
                        base_oids[p] = o
                if paths is None:
                    old = {p: o for p, o in c.execute("SELECT path, oid FROM delta WHERE worktree_id = ?", (wt,))}
                    c.execute("DELETE FROM delta WHERE worktree_id = ?", (wt,))
                else:
                    old = {}
                    for i in range(0, len(paths), 500):
                        part = paths[i:i + 500]
                        old.update({p: o for p, o in c.execute(
                            f"SELECT path, oid FROM delta WHERE worktree_id = ? AND path IN ({','.join('?' * len(part))})", (wt, *part))})
                        c.execute(f"DELETE FROM delta WHERE worktree_id = ? AND path IN ({','.join('?' * len(part))})", (wt, *part))
                rows = []
                for p, (o, src) in delta.items():
                    if src == "_same":
                        continue                       # clean and equal to HEAD == base for this path
                    if o == base_oids.get(p) or (o is None and p not in base_oids):
                        continue                       # same as the baseline: no delta
                    rows.append((wt, p, o, src))
                c.executemany("INSERT INTO delta (worktree_id, path, oid, source) VALUES (?,?,?,?)", rows)
                new = {r[1]: r[2] for r in rows}
                c.execute("UPDATE worktrees SET head = ?, branch = ?, base_commit = ?, status_sig = ?, synced_at = ?,"
                          " last_used = ? WHERE id = ?", (head, branch, base, sig if paths is None else None,
                                                          time.time(), time.time(), wt))
                changed = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p)
                                 and (paths is None or p in paths))
                return changed, len(new) if paths is None else None
            changed, size = await self.db.awrite(w)
        result = {"worktree": wt, "root": root, "head": head, "branch": branch, "base": base, "changed": changed,
                  "base_changed": base_changed, "delta": size}
        if changed or base_changed:
            await self.on_event("code.worktree.synced", {k: v for k, v in result.items() if k != "changed"} |
                                {"changed": changed[:200], "nchanged": len(changed)})
        self.schedule_indexing()
        return result

    async def _diff_paths(self, root: str, base: str, head: str, paths: list[str]) -> dict[str, str | None]:
        if base == head:
            return {}
        out = await G.git(root, "diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", base, head, "--", *paths)
        res: dict[str, str | None] = {}
        parts = out.split(b"\0")
        for i in range(0, len(parts) - 1, 2):
            meta = parts[i]
            if not meta.startswith(b":"):
                continue
            f = meta[1:].split(b" ")
            res[parts[i + 1].decode()] = None if f[4].startswith(b"D") else f[3].decode()
        return res

    async def remove_worktree(self, wt: int) -> None:
        await self.db.aexecute("DELETE FROM worktrees WHERE id = ?", (wt,))
        self.overlays = {k: v for k, v in self.overlays.items() if k[0] != wt}

    # ------------------------------------------------------------------ indexing blobs
    def schedule_indexing(self) -> None:
        if self._index_task and not self._index_task.done():
            self._index_again = True
            return
        self._index_task = asyncio.create_task(self._index_loop(), name=f"index:{self.common_dir}")

    async def wait_indexed(self, timeout: float = 60) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if (self._index_task is None or self._index_task.done()) and not self._index_again:
                return True
            await asyncio.sleep(0.05)
        return False

    def _missing(self, c, limit: int) -> list[tuple[str, str]]:
        base = self._meta(c, "base_commit") or "none"
        # deltas first: they are what the user works on now
        rows = c.execute("SELECT d.oid, MIN(d.path) FROM delta d LEFT JOIN blobs b ON b.oid = d.oid"
                         " WHERE d.oid IS NOT NULL AND b.oid IS NULL GROUP BY d.oid LIMIT ?", (limit,)).fetchall()
        if len(rows) < limit:
            rows += c.execute("SELECT f.oid, MIN(f.path) FROM base_files f LEFT JOIN blobs b ON b.oid = f.oid"
                              " WHERE f.commit_id = ? AND b.oid IS NULL GROUP BY f.oid LIMIT ?",
                              (base, limit - len(rows))).fetchall()
        return [(r[0], r[1]) for r in rows]

    async def _index_loop(self) -> None:
        try:
            while True:
                self._index_again = False
                todo = await self.db.aread(lambda c: self._missing(c, 400))
                if not todo:
                    if self._index_again:
                        continue
                    await self._refs_backfill()
                    if self._index_again:
                        continue
                    await self.on_event("code.index.idle", {"repo": self.common_dir, "indexed": self.indexed_total})
                    return
                for i in range(0, len(todo), SCAN_BATCH):
                    await self._index_batch(todo[i:i + SCAN_BATCH])
                await self.on_event("code.index.progress", {"repo": self.common_dir, "indexed": self.indexed_total})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("indexing %s", self.common_dir)

    async def _index_batch(self, batch: list[tuple[str, str]]) -> None:
        contents: dict[str, bytes | None] = {}
        need = []
        for oid, path in batch:
            if oid in self.fresh:
                contents[oid] = self.fresh.pop(oid)
            else:
                need.append(oid)
        if need and self.cat:
            contents.update(await self.cat.read(need, MAX_FILE))
        lost = [(oid, path) for oid, path in batch if contents.get(oid) is None]
        if lost:                                # not in git (untracked, a plain folder): read it from the worktrees
            contents.update(await asyncio.to_thread(self._from_disk, lost))
        rows, texts, items = [], [], []
        now = time.time()
        for oid, path in batch:
            data = contents.get(oid)
            if data is None:
                rows.append((oid, path, None, "missing", 0, None, now))
                continue
            if data.startswith(b"\0large:"):
                rows.append((oid, path, None, "large", 0, None, now))
                continue
            state, text = _decode(data)
            rows.append((oid, path, len(data), state, 0, None, now))
            if text is not None:
                texts.append((oid, text))
                items.append((oid, path, text))
        parsed, ref_out = {}, {}
        for oid, syms, err, *more in (await self.parse(items) if items else []):
            parsed[oid] = (syms, err)
            ref_out[oid] = more[0] if more else None
        sym_rows = []
        final = []
        rf, rq, rr = [], [], []
        for oid, path, text in items:
            if R.module_for(path):
                a, b, c_ = R.rows(oid, path, ref_out.get(oid))
                rf += a
                rq += b
                rr += c_
        for r in rows:
            oid = r[0]
            syms, err = parsed.get(oid, ([], None))
            syms = syms or []
            final.append((r[0], r[1], r[2], "error" if err else r[3], len(syms), err, r[6]))
            for s in syms:
                sym_rows.append((oid, s["name"], s.get("qualified"), s["kind"], s["line"], s["col"], s.get("begin"),
                                 s.get("end"), s.get("depth", 0), s.get("owner", ""), s.get("container", ""),
                                 json.dumps(s.get("bases") or []), json.dumps(s.get("types") or [])))

        def w(c):
            c.executemany("INSERT OR IGNORE INTO blobs (oid, path_hint, size, state, nsymbols, error, indexed_at) VALUES (?,?,?,?,?,?,?)", final)
            c.executemany("INSERT OR IGNORE INTO blob_text (oid, text) VALUES (?,?)", texts)
            c.executemany("INSERT INTO symbols (oid, name, qualified, kind, line, col, begin_line, end_line, depth, owner,"
                          " container, bases, types) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", sym_rows)
            if rf:
                R.write(c, rf, rq, rr)
        await self.db.awrite(w)
        self.indexed_total += len(batch)

    # ------------------------------------------------------------------ references of files parsed before
    async def check_refs(self) -> None:
        """A language's reader of references changed (its VERSION): its rows go, its files are read again."""
        for lang, ver in R.versions().items():
            def w(c, lang=lang, ver=ver):
                old = [r[0] for r in c.execute("SELECT oid FROM facts WHERE lang = ? AND version != ?", (lang, ver))]
                for i in range(0, len(old), 500):
                    part = old[i:i + 500]
                    for t in ("facts", "qnames", "refs"):
                        c.execute(f"DELETE FROM {t} WHERE oid IN ({','.join('?' * len(part))})", part)
                return len(old)
            n = await self.db.awrite(w)
            if n:
                log.info("%s: %d %s files: references read again", self.common_dir, n, lang)

    def _refs_missing(self, c, limit: int) -> list[tuple[str, str, str]]:
        """Files parsed (their text kept) whose references are not read yet: those of the views first."""
        likes = " OR ".join("b.path_hint LIKE ?" for _ in R.LANGS)
        args = [f"%{e}" for e in R.LANGS]
        return [(r[0], r[1], r[2]) for r in c.execute(
            "SELECT b.oid, b.path_hint, t.text FROM blobs b JOIN blob_text t ON t.oid = b.oid"
            " LEFT JOIN facts f ON f.oid = b.oid WHERE f.oid IS NULL AND (" + likes + ") LIMIT ?", (*args, limit))]

    async def _refs_backfill(self) -> None:
        while True:
            todo = await self.db.aread(lambda c: self._refs_missing(c, 512))
            if not todo:
                return
            parts = [todo[i:i + 32] for i in range(0, len(todo), 32)]      # all the workers at once
            done = await asyncio.gather(*(self.parse(part) for part in parts))
            out = {oid: (more[0] if more else None) for res in done for oid, _s, _e, *more in res}
            rf, rq, rr = [], [], []
            for oid, path, _t in todo:
                a, b, c_ = R.rows(oid, path, out.get(oid))
                rf += a
                rq += b
                rr += c_
            await self.db.awrite(lambda c, rf=rf, rq=rq, rr=rr: R.write(c, rf, rq, rr))
            await self.on_event("code.index.progress", {"repo": self.common_dir, "indexed": self.indexed_total})

    def _from_disk(self, items: list[tuple[str, str]]) -> dict[str, bytes]:
        out = {}
        for oid, path in items:
            for root in self.roots:
                f = os.path.join(root, path)
                try:
                    if os.path.getsize(f) > MAX_FILE:
                        continue
                    with open(f, "rb") as fh:
                        data = fh.read()
                except OSError:
                    continue
                if G.blob_id(data, self.object_format) == oid:
                    out[oid] = data
                    break
        return out

    # ------------------------------------------------------------------ garbage
    async def gc(self, live_worktrees: set[str] | None = None, grace: float = 3600) -> dict:
        removed_wt = 0
        for row in await self.worktrees():
            gone = not os.path.isdir(row["path"]) or (live_worktrees is not None and row["path"] not in live_worktrees)
            if gone:
                await self.remove_worktree(row["id"])
                removed_wt += 1
        cutoff = time.time() - grace
        total = 0
        while True:
            def w(c):
                base = self._meta(c, "base_commit") or "none"
                oids = [r[0] for r in c.execute(
                    "SELECT b.oid FROM blobs b WHERE b.indexed_at < ?"
                    " AND NOT EXISTS (SELECT 1 FROM base_files f WHERE f.oid = b.oid AND f.commit_id = ?)"
                    " AND NOT EXISTS (SELECT 1 FROM delta d WHERE d.oid = b.oid) LIMIT 300", (cutoff, base))]
                for o in oids:
                    for t in ("facts", "qnames", "refs"):
                        c.execute(f"DELETE FROM {t} WHERE oid = ?", (o,))
                    c.execute("DELETE FROM symbols WHERE oid = ?", (o,))
                    c.execute("DELETE FROM blob_text WHERE oid = ?", (o,))
                    c.execute("DELETE FROM blobs WHERE oid = ?", (o,))
                return len(oids)
            n = await self.db.awrite(w)
            total += n
            if n < 300:
                break
        return {"worktrees": removed_wt, "blobs": total}

    # ------------------------------------------------------------------ views and readiness
    @staticmethod
    def view_cte() -> str:
        """`view(path, oid)`: the files of worktree :wt (parameters: wt, base, wt)."""
        return ("WITH view(path, oid) AS ("
                " SELECT path, oid FROM delta WHERE worktree_id = ? AND oid IS NOT NULL"
                " UNION ALL"
                " SELECT f.path, f.oid FROM base_files f WHERE f.commit_id = ?"
                " AND NOT EXISTS (SELECT 1 FROM delta d WHERE d.worktree_id = ? AND d.path = f.path)) ")

    def _vargs(self, c, wt: int) -> tuple:
        return (wt, self._meta(c, "base_commit") or "none", wt)

    async def status(self, wt: int) -> dict:
        def q(c):
            va = self._vargs(c, wt)
            total = c.execute(self.view_cte() + "SELECT COUNT(*) FROM view", va).fetchone()[0]
            pending = c.execute(self.view_cte() + "SELECT COUNT(*) FROM view v LEFT JOIN blobs b ON b.oid = v.oid"
                                " WHERE b.oid IS NULL", va).fetchone()[0]
            delta = c.execute("SELECT COUNT(*) FROM delta WHERE worktree_id = ?", (wt,)).fetchone()[0]
            blobs = c.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
            synced = c.execute("SELECT synced_at FROM worktrees WHERE id = ?", (wt,)).fetchone()
            ready = pending == 0 and bool(synced and synced[0])
            return {"files": total, "pending": pending, "ready": ready, "delta": delta, "blobs": blobs,
                    "base_commit": self._meta(c, "base_commit"), "base_ref": self._meta(c, "base_ref")}
        return await self.db.aread(q)

    # ------------------------------------------------------------------ overlays (unsaved editor buffers)
    def set_overlay(self, wt: int, path: str, text: str | None, symbols: list[dict] | None = None,
                    refs: dict | None = None) -> None:
        if text is None:
            self.overlays.pop((wt, path), None)
            self.overlay_refs.pop((wt, path), None)
        else:
            self.overlays[(wt, path)] = (text.replace("\r\n", "\n"), symbols or [])
            self.overlay_refs[(wt, path)] = refs

    def _overlays(self, wt: int) -> dict[str, tuple[str, list[dict]]]:
        return {p: v for (w, p), v in self.overlays.items() if w == wt}

    # ------------------------------------------------------------------ queries (reads, in worker threads)
    async def files(self, wt: int, needle: str, limit: int = LIMIT) -> list[dict]:
        """Go to File: the file name matched as IDEA does (CamelHumps, camel.py); `dir/Name` narrows by folder."""
        def q(c):
            sql = self.view_cte() + "SELECT path FROM view WHERE path LIKE ? ESCAPE '\\'"
            args = [*self._vargs(c, wt), camel.like_pattern(needle.replace("/", ""))]
            g = _upper_glob(needle)
            if g:
                sql += " AND path GLOB ?"
                args.append(g)
            scored = []
            for (path,) in c.execute(sql + " LIMIT 200000", args):
                r = camel.path_rank(needle, path)
                if r is not None:
                    scored.append((r, path))
            scored.sort()
            return [{"path": p, "line": 1, "col": 1} for _, p in scored[:limit]]
        return await self.db.aread(q)

    def _sym_row(self, r) -> dict:
        d = dict(r)
        d["begin"], d["end"] = d.pop("begin_line"), d.pop("end_line")
        d["bases"] = json.loads(d["bases"] or "[]")
        d["types"] = json.loads(d["types"] or "[]")
        d.pop("oid", None)
        return d

    async def symbols(self, wt: int, needle: str, kinds: tuple[str, ...] | None = None, exact: bool = False,
                      limit: int = LIMIT) -> list[dict]:
        n = needle

        def q(c):
            cond = "s.name = ?" if exact else "s.name LIKE ? ESCAPE '\\'"
            arg = n if exact else camel.like_pattern(n)
            sql = self.view_cte() + "SELECT v.path, s.* FROM symbols s JOIN view v ON v.oid = s.oid WHERE " + cond
            args = [*self._vargs(c, wt), arg]
            g = None if exact else _upper_glob(n)
            if g:                                  # the pattern's capitals, in order, as they are: most names drop here
                sql += " AND s.name GLOB ?"
                args.append(g)
            if kinds:
                sql += f" AND s.kind IN ({','.join('?' * len(kinds))})"
                args += list(kinds)
            if exact:
                return [self._sym_row(r) for r in c.execute(sql + " LIMIT ?", (*args, limit * 4))][:limit]
            scored = []
            for r in c.execute(sql + " LIMIT 200000", args):
                k = camel.rank(n, r["name"])
                if k is not None:
                    scored.append((k, r["path"], r))
            scored.sort(key=lambda x: (x[0], x[1]))
            return [self._sym_row(r) for _, _, r in scored[:limit]]
        rows = await self.db.aread(q)
        for path, (_, syms) in self._overlays(wt).items():
            rows = [r for r in rows if r["path"] != path]
            rows += [dict(s, path=path) for s in syms if (s["name"] == n if exact else camel.match(n, s["name"]) is not None)
                     and (not kinds or s["kind"] in kinds)]
        if not exact:
            rows = camel.filter_names(n, rows, key=lambda r: r["name"], limit=limit)
        return rows

    async def file_symbols(self, wt: int, path: str) -> list[dict] | None:
        ov = self.overlays.get((wt, path))
        if ov:
            return [dict(s, path=path) for s in ov[1]]

        def q(c):
            r = c.execute(self.view_cte() + "SELECT oid FROM view WHERE path = ?", (*self._vargs(c, wt), path)).fetchone()
            if not r:
                return None
            if not c.execute("SELECT 1 FROM blobs WHERE oid = ?", (r[0],)).fetchone():
                return None                     # not indexed yet
            return [dict(self._sym_row(x), path=path) for x in
                    c.execute("SELECT * FROM symbols WHERE oid = ? ORDER BY line, col", (r[0],))]
        return await self.db.aread(q)

    async def file_oid(self, wt: int, path: str) -> str | None:
        r = await self.db.aread(lambda c: c.execute(self.view_cte() + "SELECT oid FROM view WHERE path = ?",
                                                    (*self._vargs(c, wt), path)).fetchone())
        return r[0] if r else None

    async def text(self, wt: int, query: str, case_sensitive: bool = False, word: bool = False,
                   limit: int = LIMIT, mask: str | None = None) -> tuple[list[dict], bool]:
        """Substring (or whole word) search over the worktree's files (`mask`: Find in Files' file mask). Returns
        (rows, limited)."""
        if not query:
            return [], False
        from nspace.code.search import file_mask
        ok = file_mask(mask)
        flags = 0 if case_sensitive else re.I
        pat = re.compile((r"(?<![\w$])" + re.escape(query) + r"(?![\w$])") if word else re.escape(query), flags)
        overlays = self._overlays(wt)

        def q(c):
            va = self._vargs(c, wt)
            if len(query) >= 3:
                # from the full-text index's matches to their paths in the worktree, then their texts - not every file
                # of the worktree checked against the matches (a big repository: 1.2 s -> 90 ms)
                cond = "text GLOB ?" if case_sensitive else "text LIKE ? ESCAPE '\\'"
                arg = f"*{_glob(query)}*" if case_sensitive else f"%{_q(query)}%"
                hits = sorted((r[0], r[1]) for r in c.execute(
                    "WITH hit(oid) AS MATERIALIZED (SELECT t.oid FROM blob_text t WHERE t.id IN"
                    " (SELECT rowid FROM blob_fts WHERE " + cond + "))"
                    " SELECT d.path, d.oid FROM delta d JOIN hit h ON h.oid = d.oid WHERE d.worktree_id = ?"
                    " UNION ALL"
                    " SELECT f.path, f.oid FROM base_files f JOIN hit h ON h.oid = f.oid WHERE f.commit_id = ?"
                    " AND NOT EXISTS (SELECT 1 FROM delta x WHERE x.worktree_id = ? AND x.path = f.path)", (arg, *va)))

                def texts():
                    for i in range(0, len(hits), 200):
                        part = hits[i:i + 200]
                        want = sorted({o for _, o in part})
                        got = {r[0]: r[1] for r in c.execute(
                            f"SELECT oid, text FROM blob_text WHERE oid IN ({','.join('?' * len(want))})", want)}
                        for path, oid in part:
                            if oid in got:
                                yield path, got[oid], oid
                cur = texts()
            else:
                cur = c.execute(self.view_cte() + "SELECT v.path, t.text, t.oid FROM view v JOIN blob_text t ON t.oid = v.oid"
                                " ORDER BY v.path", va)
            out = []
            for path, text, oid in cur:
                if path in overlays or (ok and not ok(path)):
                    continue
                if _scan(path, text, pat, out, limit):
                    return out, True
            return out, False
        rows, limited = await self.db.aread(q)
        for path, (text, _) in sorted(overlays.items()):
            if limited:
                break
            if ok and not ok(path):
                continue
            limited = _scan(path, text, pat, rows, limit)
        return rows, limited

    async def usages(self, wt: int, name: str, limit: int = LIMIT) -> tuple[list[dict], bool]:
        rows, limited = await self.text(wt, name, case_sensitive=True, word=True, limit=limit)
        return await self.classify(wt, rows, name), limited

    async def classify(self, wt: int, rows: list[dict], name: str | None = None) -> list[dict]:
        """Usage categories and containing symbols for locations (from the index or from LSP references)."""
        by_path: dict[str, list[dict]] = {}
        for r in rows:
            by_path.setdefault(r["path"], []).append(r)
        for path, items in by_path.items():
            syms = await self.file_symbols(wt, path) or []
            decl = {(s["line"], s["col"]) for s in syms}
            scopes = [s for s in syms if s["kind"] in ("type", "method")]
            for r in items:
                line = r.get("text_full") or r.get("text", "")
                word = name or r.get("name") or ""
                start = max(0, r["col"] - 1)
                r["container"] = next((s["qualified"] for s in reversed(scopes) if s["begin"] <= r["line"] <= s["end"]), "")
                r["category"] = "Declaration" if (r["line"], r["col"]) in decl else usage_kind(line, start, start + len(word))
                r.pop("text_full", None)
        return rows

    # ------------------------------------------------------------------ references (nspace.code.refs)
    def _ref_view(self, c, wt: int):
        """The files of worktree wt with a reader of references: (path -> oid, oid -> path, qname -> [(oid, idx)],
        pending: how many are not read yet) - rebuilt when the worktree's files or the index change."""
        va = self._vargs(c, wt)
        sig = (va[1], *c.execute("SELECT COUNT(*), MAX(rowid), TOTAL(LENGTH(oid)) FROM delta WHERE worktree_id = ?", (wt,)).fetchone(),
               c.execute("SELECT MAX(rowid) FROM facts").fetchone()[0])
        hit = self._ref_views.get(wt)
        if hit and hit[0] == sig:
            return hit[1]
        likes = " OR ".join("path LIKE ?" for _ in R.LANGS)
        by_path = {p: o for p, o in c.execute(self.view_cte() + f"SELECT path, oid FROM view WHERE {likes}",
                                              (*va, *[f"%{e}" for e in R.LANGS]))}
        by_oid = {o: p for p, o in by_path.items()}
        read = set()
        oids = list(by_oid)
        for i in range(0, len(oids), 900):
            part = oids[i:i + 900]
            read.update(r[0] for r in c.execute(f"SELECT oid FROM facts WHERE oid IN ({','.join('?' * len(part))})", part))
        qn: dict[str, list] = {}
        for name, oid, idx in c.execute("SELECT qname, oid, idx FROM qnames"):
            if oid in by_oid:
                qn.setdefault(name, []).append((oid, idx))
        view = (by_path, by_oid, qn, len(by_oid) - len(read))
        self._ref_views[wt] = (sig, view)
        return view

    async def ref_usages(self, wt: int, path: str, line: int, col: int, word: str, limit: int = LIMIT) -> dict | None:
        """Find Usages from our index of references: the declaration at (line, col) or the one the name there refers
        to, and every reference to it in the worktree's code - resolved, no text matches. None: not for this file's
        language, the index not ready, or a declaration not of the project (a library's: the language server)."""
        mod = R.module_for(path)
        if mod is None:
            return None
        overlays = {p: (self.overlays[(w, p)][0], self.overlay_refs.get((w, p)))
                    for (w, p) in self.overlays if w == wt and R.module_for(p)}

        def q(c):
            by_path, by_oid, qn, pending = self._ref_view(c, wt)
            if pending:
                return None
            ov_oid = {p: "ov:" + p for p, (_, r) in overlays.items() if r is not None}
            ov_facts = {ov_oid[p]: {"ctx": r["ctx"], "types": r["types"], "d": r.get("d", [])} for p, (_, r) in overlays.items() if r is not None}
            types = qn
            if ov_oid:                                  # an unsaved buffer's types instead of the file's
                gone = {by_path.get(p) for p in ov_oid}
                types = {k: [x for x in v if x[0] not in gone] for k, v in qn.items()}
                for p, o in ov_oid.items():
                    for name, i in mod.qnames(overlays[p][1]):
                        types.setdefault(name, []).insert(0, (o, i))

            def load(oids):
                out = {o: ov_facts[o] for o in oids if o in ov_facts}
                rest = [o for o in oids if o not in ov_facts]
                for i in range(0, len(rest), 900):
                    part = rest[i:i + 900]
                    for o, data in c.execute(f"SELECT oid, data FROM facts WHERE oid IN ({','.join('?' * len(part))})", part):
                        out[o] = json.loads(data)
                return out
            res = mod.Resolver(types, load)
            oid = ov_oid.get(path) or by_path.get(path)
            if oid is None:
                return None

            def refs_named(o, name):
                if o.startswith("ov:"):
                    return overlays[o[3:]][1]["refs"].get(name, [])
                r = c.execute("SELECT refs FROM refs WHERE oid = ? AND name = ?", (o, name)).fetchone()
                return json.loads(r[0]) if r else []
            decl = mod.declaration_at(res.f(oid), line, col, word)
            if decl:
                target = (decl[0], (oid, decl[1]), decl[2])
            else:
                ref = next((r for r in refs_named(oid, word) if r[0] == line and r[1] <= col <= r[1] + len(word)), None)
                if ref is None:
                    return None
                got = res.target_of(oid, ref, word)
                if not (isinstance(got, tuple) and len(got) == 3) or (got[0] != "t" and not got[2]):
                    return None
                target = (got[0], got[1], got[2][0] if got[2] else None)
            kind, ttype, tentry = target
            tt = res.f(ttype[0])["types"][ttype[1]]
            name = tt["k"].rsplit(".", 1)[-1] if kind in ("t", "c") else word
            cands = []
            for o, data in c.execute("SELECT oid, refs FROM refs WHERE name = ?", (name,)):
                if o in by_oid and by_oid[o] not in ov_oid:
                    cands.append((o, json.loads(data)))
            for p, o in ov_oid.items():
                cands.append((o, overlays[p][1]["refs"].get(name, [])))
            res.need([o for o, _ in cands])
            found = []
            for o, rs in cands:
                for r in rs:
                    cat = mod.match(res, target, o, name, r)
                    if cat:
                        found.append((o, r, cat))
            # the declaration itself
            dl, dc = (tt["line"], tt["col"]) if kind == "t" else (tentry[-2], tentry[-1])
            rows = [(ttype[0], [dl, dc], "Declaration")] + [(o, r, cat) for o, r, cat in found]
            texts = {}
            need = list({o for o, _, _ in rows if not o.startswith("ov:")})
            for i in range(0, len(need), 900):
                part = need[i:i + 900]
                for o, text in c.execute(f"SELECT oid, text FROM blob_text WHERE oid IN ({','.join('?' * len(part))})", part):
                    texts[o] = text.split("\n")
            for p, o in ov_oid.items():
                texts[o] = overlays[p][0].split("\n")
            out = []
            nm = name if kind != "c" or True else name
            for o, r, cat in rows:
                lines = texts.get(o) or []
                text = lines[r[0] - 1] if 0 < r[0] <= len(lines) else ""
                p = o[3:] if o.startswith("ov:") else by_oid.get(o, "")
                out.append({"path": p, "line": r[0], "col": r[1], "end_col": r[1] + len(nm), "text": text.strip(),
                            "category": cat})
            out.sort(key=lambda x: (x["category"] != "Declaration", x["path"], x["line"], x["col"]))
            shown = out[:limit]
            # the type or method each one is in (the tree groups by it): the files' symbols, one query
            p2o = {o[3:] if o.startswith("ov:") else by_oid.get(o, ""): o for o, _, _ in rows}
            scopes: dict[str, list] = {}
            need = list({p2o[x["path"]] for x in shown if not p2o.get(x["path"], "ov:").startswith("ov:")})
            for i in range(0, len(need), 900):
                part = need[i:i + 900]
                for o, q_, b, e in c.execute(f"SELECT oid, qualified, begin_line, end_line FROM symbols WHERE oid IN"
                                             f" ({','.join('?' * len(part))}) AND kind IN ('type', 'method')", part):
                    scopes.setdefault(o, []).append((b, e, q_))
            for p in ov_oid:
                scopes["ov:" + p] = [(x["begin"], x["end"], x["qualified"]) for x in self.overlays[(wt, p)][1]
                                     if x["kind"] in ("type", "method")]
            for x in shown:
                inside = [sc for sc in scopes.get(p2o.get(x["path"], ""), ()) if sc[0] <= x["line"] <= sc[1]]
                x["container"] = max(inside, key=lambda sc: sc[0])[2] if inside else ""
            return {"rows": shown, "limited": len(out) > limit, "total": len(out), "name": name, "kind": kind}
        return await self.db.aread(q)

    async def hierarchy(self, wt: int, kind: str, path: str, line: int, word: str) -> list[dict]:
        local = await self.file_symbols(wt, path) or []

        def q(c):
            va = self._vargs(c, wt)
            types = [self._sym_row(r) | {"path": r["path"]} for r in c.execute(
                self.view_cte() + "SELECT v.path, s.* FROM symbols s JOIN view v ON v.oid = s.oid WHERE s.kind = 'type'", va)]
            return types
        types = await self.db.aread(q)
        target_names = {word} | {s["name"] for s in local if s["kind"] == "method" and s["begin"] <= line <= s["end"]}
        methods = []
        for n in target_names:
            methods += [m for m in await self.symbols(wt, n, ("method",), exact=True)]
        return ts_hierarchy(types, methods, [dict(s, path=path) for s in local], kind, line, word)


def _status_sig(root: str, st: dict[str, str]) -> str:
    """Changes of the working tree: the status plus size and mtime of every changed file (an edit of a file that was
    already modified does not change the status)."""
    h = hashlib.sha1()
    for p in sorted(st):
        try:
            f = os.stat(os.path.join(root, p))
            h.update(f"{p}\0{st[p]}\0{f.st_size}\0{f.st_mtime_ns}\n".encode())
        except OSError:
            h.update(f"{p}\0gone\n".encode())
    return h.hexdigest()


def _scan(path: str, text: str, pat: re.Pattern, out: list, limit: int) -> bool:
    """Append matches of `pat` in `text`; True when the limit was reached."""
    if not pat.search(text):
        return False
    for number, line in enumerate(text.split("\n"), 1):
        for m in pat.finditer(line):
            out.append({"path": path, "line": number, "col": _utf16(line[:m.start()]) + 1,
                        "end_col": _utf16(line[:m.end()]) + 1, "text": line.strip(), "text_full": line})
            if len(out) >= limit:
                return True
    return False
