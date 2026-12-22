"""Code navigation and search for frontends and agents.

Every query names a worktree (`workspace`: its root, or any `file` inside it) and a kind:

  text        substring search (case_sensitive optional)        index (trigram FTS) | rg / git grep while indexing
  files       file name search                                   index | rg --files
  classes     types by name, then files when no type matches     index
  symbols     any declaration by name                            index
  definition  declaration of the symbol at file:line:col          LSP | index (same-named declarations)
  implementation  implementations / overriding methods           LSP | index (declared bases)
  usages      references, grouped by category / file / container LSP + index categories | index word search | rg
  hierarchy   supertypes and subtypes                            LSP type hierarchy | index (declared bases)
  parent      supertypes (or the overridden method)              LSP | index
  structure   declarations of a file, nested                     LSP document symbols | index
  previous / next  the declaration before / after the line       structure
  calls       incoming and outgoing calls                         LSP only

The answer says where it came from: `source` = lsp | index | rg | git grep; `ready` = the index covers the whole
worktree. Positions: `line` 1-based, `col` 1-based in UTF-16 code units (like LSP and VS Code).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import inspect
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from nspace.code import git as G
from nspace.code import refs as REFS, search as S
from nspace.code import treesitter as T
from nspace.code.index import LIMIT, SKIP_DIRS, RepoIndex
from nspace.code.languages import LanguageSpec, Registry
from nspace.code.lsp import LspClient, LspError, LspPool, path_to_uri, uri_to_path

log = logging.getLogger("nspace.code")
IDENT = re.compile(r"[\w$]+")
LSP_SYMBOL_KIND = {5: "type", 10: "type", 11: "type", 23: "type", 26: "type", 6: "method", 9: "method", 12: "method",
                   7: "field", 8: "field", 13: "field", 14: "field", 22: "field", 2: "module", 3: "module", 4: "module"}
KINDS = ("text", "files", "classes", "symbols", "definition", "implementation", "usages", "hierarchy", "parent",
         "structure", "previous", "next", "calls")


class Workspace:
    def __init__(self, info: G.WorktreeInfo, repo: RepoIndex, wt: int):
        self.info = info
        self.root = info.root
        self.repo = repo
        self.wt = wt
        self.syncing: asyncio.Task | None = None
        self.watcher: asyncio.Task | None = None
        self.stop_watch = threading.Event()     # the watcher thread checks it: cancelling the task alone waits for a change
        self.last_sync = 0.0

    @property
    def is_main(self) -> bool:
        return self.info.plain or self.info.git_dir == self.info.common_dir


class CodeService:
    def __init__(self, service, config: dict):
        self.s = service
        self.cfg = config
        self.languages: Registry = service.languages
        self.repos: dict[str, RepoIndex] = {}
        self.workspaces: dict[str, Workspace] = {}
        from nspace.config import expand
        self.dir = service.config.data_dir / "code"               # state: which worktrees are open
        self.dir.mkdir(parents=True, exist_ok=True)
        # the indexes and language-server workspaces are caches: the OS cache folder, never inside a project
        self.cache = expand(config["index_dir"]) if config.get("index_dir") else service.config.cache_dir / "code"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._not_repo: dict[str, tuple[float, str]] = {}   # folder -> (when, why): files outside git
        self.pool = LspPool(int(config.get("lsp_max_per_language", 2)), float(config.get("lsp_idle_minutes", 30)),
                            on_status=self._lsp_status)
        # another provider for a language (Settings -> Languages): its running servers stop, the next request starts
        # the chosen one
        self.languages.on_change = lambda name: asyncio.ensure_future(self._stop_language(name))
        workers = int(config.get("parse_workers", max(1, min(4, (os.cpu_count() or 2) - 1))))
        self.executor: concurrent.futures.Executor = (
            concurrent.futures.ProcessPoolExecutor(max_workers=workers) if workers > 0
            else concurrent.futures.ThreadPoolExecutor(max_workers=1))
        self._open_lock = asyncio.Lock()
        # diagnostics from a checker that is not a language server (a plugin: TLA+'s SANY): path -> source -> items
        self.extra_diags: dict[str, dict[str, list]] = {}
        # called with the files the frontends saved (changed(files)): a plugin checks its own (fn(paths), may be async)
        self.on_changed: list = []
        self._syncs: set[asyncio.Task] = set()   # every running sync (whole worktree or some paths): close() waits for them
        self._closed = False
        self._dirs: dict[str, str | None] = {}

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        for root in self._saved():
            try:
                await self.open(root, sync=False)
            except Exception as e:  # noqa: BLE001
                log.info("workspace %s not reopened: %s", root, e)
        for ws in list(self.workspaces.values()):
            self._kick(ws)

    async def close(self) -> None:
        # syncs are short (a few git runs): they finish rather than being cancelled. Cancelling one while asyncio
        # starts a git process can leave it waiting for that process forever (Windows proactor); only what is
        # still running after 3 s is cancelled.
        self._closed = True                     # no new syncs from now on (watcher events, polls, saves)
        watchers = []
        for ws in self.workspaces.values():
            ws.stop_watch.set()
            if ws.watcher and not ws.watcher.done():
                ws.watcher.cancel()
                watchers.append(ws.watcher)
        syncs = [t for t in self._syncs if not t.done()]
        if syncs:
            _, late = await asyncio.wait(syncs, timeout=3)
            for t in late:
                t.cancel()
        if watchers:
            await asyncio.wait(watchers, timeout=2)
        await self.pool.close()
        for r in self.repos.values():
            await r.close()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def _saved(self) -> list[str]:
        try:
            return json.loads((self.dir / "workspaces.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _save(self) -> None:
        tmp = self.dir / "workspaces.json.tmp"
        tmp.write_text(json.dumps(sorted(self.workspaces)), encoding="utf-8")
        tmp.replace(self.dir / "workspaces.json")

    async def _event(self, topic: str, data: dict) -> None:
        await self.s.bus.emit(topic, data, source="code", persist=not topic.endswith(".progress"))

    async def _lsp_status(self, name: str, state: str) -> None:
        await self.s.bus.emit("code.lsp.status", {"server": name, "state": state}, source="code", persist=state != "indexing")

    async def _stop_language(self, name: str) -> None:
        for key, e in list(self.pool.entries.items()):
            if e.language == name:
                self.pool.entries.pop(key, None)
                await e.client.stop()

    def register_language(self, spec: LanguageSpec, owner: str = "") -> None:
        self.languages.register(spec, owner)

    def _parser_signature(self) -> str:
        """Which grammars can actually be loaded now (a missing tree-sitter module means no symbols)."""
        import importlib.util
        mods = sorted({g[0] for g in self.languages.grammars().values()})
        return ",".join(m for m in mods if importlib.util.find_spec(m)) + f"|ts={bool(importlib.util.find_spec('tree_sitter'))}"

    async def _parse(self, items):
        grammars = self.languages.grammars()
        return await asyncio.get_running_loop().run_in_executor(self.executor, T.parse_with, grammars, items)

    # ------------------------------------------------------------------ workspaces
    async def open(self, path: str, sync: bool = True, plain: bool = True) -> dict:
        """Register a worktree (git) or a plain folder. A git worktree gets the shared baseline index plus its own
        delta; a folder without git (or one git refuses, e.g. another Windows user's disk) is indexed from disk.
        `plain=False`: only git (a file opened on the fly must not turn its parent folder into a project)."""
        try:
            info = await G.worktree_info(path)
        except G.GitError as e:
            d = Path(path)
            if not plain or not d.is_dir():
                raise
            if "safe.directory" in str(e):
                log.warning("%s", e)
            info = G.plain_info(d)
        async with self._open_lock:
            ws = self.workspaces.get(info.root)
            if ws is None:
                repo = self.repos.get(info.common_dir)
                if repo is None:
                    name = Path(info.common_dir).parent.name if Path(info.common_dir).name == ".git" else Path(info.common_dir).name
                    h = hashlib.sha1(info.common_dir.encode()).hexdigest()[:10]
                    safe = re.sub(r"[^\w.-]", "_", name)
                    repo = RepoIndex(info.common_dir, self.cache / f"{safe}-{h}.db", self._parse,
                                     self._event, self.cfg.get("baseline") or None)
                    await repo.open()
                    await repo.check_parsers(self._parser_signature())
                    await repo.check_text_parsers()
                    await repo.check_refs()
                    self.repos[info.common_dir] = repo
                wt = await repo.add_worktree(info)
                ws = self.workspaces[info.root] = Workspace(info, repo, wt)
                self._save()
                await self._event("code.workspace.opened", {"root": ws.root, "repo": info.common_dir})
                if self.cfg.get("all_worktrees", True) and not info.plain:
                    for item in await G.worktree_list(info.root):
                        p = item.get("path")
                        if p and p not in self.workspaces and os.path.isdir(p) and not item.get("bare"):
                            winfo = await G.worktree_info(p)
                            wwt = await repo.add_worktree(winfo)
                            self.workspaces[winfo.root] = Workspace(winfo, repo, wwt)
                            if sync:
                                self._kick(self.workspaces[winfo.root])
                    self._save()
        if sync:
            self._kick(ws)
        return {"root": ws.root, "repo": ws.info.common_dir, "main": ws.is_main}

    async def close_workspace(self, root: str) -> None:
        ws = self.workspaces.pop(G.norm(root), None)
        if ws and getattr(ws, "watcher", None):
            ws.stop_watch.set()
            ws.watcher.cancel()
        if ws:
            await self.pool.stop_root(ws.root)
            self._save()

    def _kick(self, ws: Workspace, paths: list[str] | None = None) -> asyncio.Task:
        if self._closed:
            async def closed():
                return {"error": "the code service is stopping"}
            return asyncio.create_task(closed())
        self.watch(ws)
        async def run():
            try:
                res = await ws.repo.sync_worktree(ws.wt, paths)
                ws.last_sync = time.time()
                if res.get("changed"):
                    await self._notify_lsp(ws, res["changed"])
                if res.get("base_changed"):          # the baseline moved: every worktree's delta is relative to it
                    for other in list(self.workspaces.values()):
                        if other is not ws and other.repo is ws.repo:
                            self._kick(other)
                return res
            except Exception as e:  # noqa: BLE001
                log.warning("sync %s: %s", ws.root, e)
                return {"error": str(e)}
        if paths is None and ws.syncing and not ws.syncing.done():
            return ws.syncing
        t = asyncio.create_task(run(), name=f"sync:{ws.root}")
        self._syncs.add(t)
        t.add_done_callback(self._syncs.discard)
        if paths is None:
            ws.syncing = t
        return t

    async def _notify_lsp(self, ws: Workspace, changed: list[str]) -> None:
        if not self.pool.entries:
            return
        changes = [(os.path.join(ws.root, p), 2 if os.path.exists(os.path.join(ws.root, p)) else 3) for p in changed]
        for e in list(self.pool.entries.values()):
            if e.root == ws.root:
                spec = self.languages.languages.get(e.language)
                mine = [c for c in changes if spec and c[0].lower().endswith(spec.extensions)
                        or c[0].endswith(("pom.xml", ".gradle", ".gradle.kts", "settings.gradle", "gradle.properties"))]
                try:
                    await e.client.files_changed(mine)
                except Exception:  # noqa: BLE001
                    pass

    async def workspace_for(self, ref: str | None) -> Workspace:
        if not ref:
            if len(self.workspaces) == 1:
                return next(iter(self.workspaces.values()))
            raise ValueError("workspace or file is required")
        n = G.norm(ref)
        ws = self.workspaces.get(n)
        if ws:
            return ws
        best = None
        for root, w in self.workspaces.items():
            if n.startswith(root + os.sep) and (best is None or len(root) > len(best.root)):
                best = w
        if best:
            return best
        d = n if os.path.isdir(n) else os.path.dirname(n)
        miss = self._not_repo.get(d)
        if miss and time.time() - miss[0] < 120:   # asked git a moment ago: not a repository (no git per key press)
            raise ValueError(miss[1])
        try:
            await self.open(ref, plain=False)      # an unknown repository: open it on the fly
        except Exception as e:  # noqa: BLE001
            why = str(e) if "safe.directory" in str(e) else f"not in a git repository: {ref} ({e})"
            self._not_repo[d] = (time.time(), why)
            raise ValueError(self._not_repo[d][1]) from None
        return await self.workspace_for(ref)

    def rel(self, ws: Workspace, file: str) -> str:
        p = file if os.path.isabs(file) else os.path.join(ws.root, file)
        r = G.rel_path(ws.root, p)
        return r if r is not None else os.path.relpath(G.norm(p), ws.root).replace("\\", "/")

    def abs(self, ws: Workspace, rel: str) -> str:
        return os.path.join(ws.root, rel.replace("/", os.sep))

    # ------------------------------------------------------------------ editor state
    async def overlay(self, file: str, text: str | None) -> None:
        ws = await self.workspace_for(file)
        rel = self.rel(ws, file)
        parsed = (await self._parse([("overlay", rel, text)]))[0] if text is not None else None
        syms = parsed[1] if parsed else None
        ws.repo.set_overlay(ws.wt, rel, text, syms, parsed[3] if parsed and len(parsed) > 3 else None)
        # a running language server gets the unsaved text at once, so its diagnostics follow the typing
        spec = self.languages.for_path(rel)
        e = self.pool.entries.get((spec.name, ws.root)) if spec else None
        if e and e.client.alive:
            body = text if text is not None else await self.file_text(ws, rel)
            if body is not None:
                try:
                    await e.client.sync_document(self.abs(ws, rel), body)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------ completion, hover, diagnostics
    async def _diagnostics_in(self, uri: str, items: list) -> None:
        path = uri_to_path(uri)
        if path:
            extra = [d for x in self.extra_diags.get(_dkey(path), {}).values() for d in x]
            await self.s.bus.emit("code.diagnostics", {"path": path, "items": [_diag(d) for d in items] + extra},
                                  source="code", persist=False)

    async def diagnostics(self, file: str) -> list[dict]:
        uri = path_to_uri(file)
        extra = [d for items in self.extra_diags.get(_dkey(file), {}).values() for d in items]
        for e in self.pool.entries.values():
            if uri in e.client.diagnostics:
                return [_diag(d) for d in e.client.diagnostics[uri]] + extra
        return extra

    async def publish_diagnostics(self, file: str, source: str, items: list[dict]) -> None:
        """A plugin's checker (not a language server) reports a file's problems: items as the editors take them
        ({line, col, end_line, end_col, severity, message, source}, 1-based). They replace that source's earlier ones;
        the editors get the file's whole list at once (code.diagnostics)."""
        self.extra_diags.setdefault(_dkey(file), {})[source] = list(items)
        path = uri_to_path(path_to_uri(file)) or file
        await self.s.bus.emit("code.diagnostics", {"path": path, "items": await self.diagnostics(file)},
                              source="code", persist=False)

    async def complete(self, p: dict) -> dict:
        """Completion at file:line:col (1-based, UTF-16): the language server, else names from the index."""
        ws = await self.workspace_for(p["file"])
        rel = self.rel(ws, p["file"])
        line, col = int(p["line"]), int(p["col"])
        text = await self.file_text(ws, rel) or ""
        lines = text.split("\n")
        cur = lines[line - 1] if 0 < line <= len(lines) else ""
        ci = _char_index(cur, col - 1)
        m = re.search(r"[\w$]*$", cur[:ci])
        prefix = m.group(0) if m else ""
        spec = self.languages.for_path(rel)
        if spec and p.get("lsp", True):
            cl = await self.client(ws, spec, float(self.cfg.get("lsp_wait", 3)) if p.get("explicit") else 0.3)
            if cl and cl.supports("completionProvider"):
                try:
                    uri = await cl.sync_document(self.abs(ws, rel), text)
                    res = await cl.request("textDocument/completion", {
                        "textDocument": {"uri": uri}, "position": {"line": line - 1, "character": col - 1},
                        "context": {"triggerKind": 1 if p.get("explicit") or not p.get("trigger") else 2,
                                    **({"triggerCharacter": p["trigger"]} if p.get("trigger") else {})}},
                        float(self.cfg.get("completion_timeout", 3)))
                    items = res.get("items", []) if isinstance(res, dict) else (res or [])
                    return {"source": "lsp", "prefix": prefix, "incomplete": isinstance(res, dict) and res.get("isIncomplete", False),
                            "items": [_completion(it, line) for it in items[:300]]}
                except LspError as e:
                    log.info("completion: %s", e)
        if not prefix:
            return {"source": "index", "prefix": "", "items": []}
        rows = await ws.repo.symbols(ws.wt, prefix, limit=400)
        seen, items = set(), []
        for r in rows:
            if not r["name"].startswith(prefix) or r["name"] in seen or r["name"] == prefix:
                continue
            seen.add(r["name"])
            items.append({"label": r["name"], "kind": {"type": "class", "method": "method", "field": "property"}.get(r["kind"], "text"),
                          "detail": r.get("container") or r["path"]})
        return {"source": "index", "prefix": prefix, "items": items[:100]}

    async def hover(self, p: dict) -> dict:
        """Documentation of the symbol at file:line:col: the language server, else its declaration line."""
        ws = await self.workspace_for(p["file"])
        rel = self.rel(ws, p["file"])
        line, col = int(p["line"]), int(p["col"])
        spec = self.languages.for_path(rel)
        if spec:
            cl = await self.client(ws, spec, 0.5)
            if cl and cl.supports("hoverProvider"):
                text = await self.file_text(ws, rel) or ""
                try:
                    uri = await cl.sync_document(self.abs(ws, rel), text)
                    res = await cl.request("textDocument/hover", {"textDocument": {"uri": uri},
                                                                  "position": {"line": line - 1, "character": col - 1}}, 5)
                    md = _hover_text((res or {}).get("contents"))
                    if md:
                        return {"source": "lsp", "markdown": md}
                except LspError:
                    pass
        word = await self.word_at(ws, rel, line, col)
        if not word:
            return {"source": "index", "markdown": ""}
        rows = await ws.repo.symbols(ws.wt, word, exact=True, limit=5)
        out = []
        for r in rows:
            t = await self.file_text(ws, r["path"]) or ""
            decl = t.split("\n")[r["line"] - 1].strip() if 0 < r["line"] <= t.count("\n") + 1 else ""
            out.append(f"`{decl}`  \n{r.get('container') or ''} — {r['path']}:{r['line']}")
        return {"source": "index", "markdown": "\n\n".join(out)}

    async def highlight(self, p: dict) -> dict:
        """The occurrences of the symbol at file:line:col in its file, for the editor to light: the language server's
        (that symbol only - a local of another method with the same name is another symbol; writes told apart), else
        the name's whole words in the method it is declared in (a name declared in the method, or not declared in the
        file at all, as a local is: that method; declared outside it: the whole file). `text`: the editor's text, when it
        is not saved. Rows: [line, col, end line, end col, kind] (1-based; kind "w" a write, "r" a read, "" unknown)."""
        ws = await self.workspace_for(p["file"])
        rel = self.rel(ws, p["file"])
        line, col = int(p["line"]), int(p["col"])
        text = p.get("text")
        if text is None:
            text = await self.file_text(ws, rel) or ""
        lines = text.split("\n")
        if not 0 < line <= len(lines):
            return {"source": "none", "word": "", "rows": []}
        s = lines[line - 1]
        i = min(_char_index(s, col - 1), len(s))
        word = next((m.group(0) for m in IDENT.finditer(s) if m.start() <= i <= m.end()), "")
        if not word or word[0].isdigit():
            return {"source": "none", "word": "", "rows": []}
        spec = self.languages.for_path(rel)
        if spec and p.get("lsp", True):
            cl = await self.client(ws, spec, 0)                  # a server not started yet: the parse below meanwhile
            if cl and cl.supports("documentHighlightProvider"):
                try:
                    uri = await cl.sync_document(self.abs(ws, rel), text)
                    res = await cl.request("textDocument/documentHighlight", {
                        "textDocument": {"uri": uri}, "position": {"line": line - 1, "character": col - 1}}, 3)
                    if res:
                        kinds = {2: "r", 3: "w"}
                        rows = [[h["range"]["start"]["line"] + 1, h["range"]["start"]["character"] + 1,
                                 h["range"]["end"]["line"] + 1, h["range"]["end"]["character"] + 1,
                                 kinds.get(h.get("kind"), "")] for h in res]
                        return {"source": "lsp", "word": word, "rows": sorted(rows)}
                except LspError as e:
                    log.info("%s highlight: %s", cl.name, e)
        lo, hi = 1, len(lines)
        try:
            syms = (await self._parse([("tmp", rel, text)]))[0][1] or []
        except Exception:  # noqa: BLE001 - no grammar: the whole file
            syms = []
        around = [x for x in syms if x.get("kind") == "method" and x.get("begin", 0) <= line <= x.get("end", 0)]
        decls = [x for x in syms if x.get("name") == word]
        for m in sorted(around, key=lambda x: x["end"] - x["begin"]):      # the innermost the name is declared in
            if decls and all(m["begin"] <= x["line"] <= m["end"] for x in decls):
                lo, hi = m["begin"], m["end"]
                break
        else:
            if around and not decls:                                       # a local (not in the index): its method
                m = max(around, key=lambda x: x["begin"])
                lo, hi = m["begin"], m["end"]
        rx = re.compile(rf"(?<![\w$]){re.escape(word)}(?![\w$])")
        rows = []
        for n in range(lo, hi + 1):
            for m in rx.finditer(lines[n - 1]):
                rows.append([n, m.start() + 1, n, m.end() + 1, ""])
                if len(rows) >= 5000:
                    break
        return {"source": "scope" if (lo, hi) != (1, len(lines)) else "text", "word": word, "rows": rows}

    async def changed(self, files: list[str] | None = None, workspace: str | None = None) -> list[dict]:
        out = []
        for fn in list(self.on_changed) if files else []:
            try:
                r = fn(list(files))
                if inspect.isawaitable(r):
                    asyncio.get_running_loop().create_task(r)
            except Exception:  # noqa: BLE001
                log.exception("a changed-files hook failed")
        if files:
            groups: dict[str, list[str]] = {}
            for f in files:
                ws = await self.workspace_for(f)
                groups.setdefault(ws.root, []).append(self.rel(ws, f))
            for root, rels in groups.items():
                out.append(await self._kick(self.workspaces[root], rels))
        else:
            ws = await self.workspace_for(workspace)
            out.append(await self._kick(ws))
        return out

    async def poll(self) -> float:
        """Pick up commits, checkouts, baseline moves and edits made outside the frontends.
        Returns how long it took (the poll loop waits several times that long before the next round)."""
        t0 = time.perf_counter()
        await asyncio.gather(*(self._kick(ws) for ws in list(self.workspaces.values()) if os.path.isdir(ws.root)))
        return time.perf_counter() - t0

    # ------------------------------------------------------------------ file watching (optional: pip install watchfiles)
    def watching(self) -> bool:
        try:
            import watchfiles  # noqa: F401
            return bool(self.cfg.get("watch", True))
        except ImportError:
            return False

    def watch(self, ws: Workspace) -> None:
        if not self.watching() or getattr(ws, "watcher", None):
            return
        ws.watcher = asyncio.create_task(self._watch(ws), name=f"watch:{ws.root}")

    async def _watch(self, ws: Workspace) -> None:
        from watchfiles import awatch
        git_dir = ws.info.git_dir             # empty for a plain folder: only its files are watched
        skip = tuple(f"/{d}/" for d in SKIP_DIRS)

        gd = os.path.normcase(git_dir).replace("\\", "/") if git_dir else None

        def keep(change, path: str) -> bool:
            p = os.path.normcase(path).replace("\\", "/")
            if gd and p.startswith(gd):
                return p.endswith(("/HEAD", "/index", "/ORIG_HEAD")) or "/refs/heads/" in p or "/packed-refs" in p
            return not any(x in p + "/" for x in skip)
        try:
            dirs = [ws.root] + ([git_dir] if git_dir and not G.norm(git_dir).startswith(ws.root + os.sep) else [])
            async for changes in awatch(*dirs, watch_filter=keep, debounce=300, step=100, recursive=True,
                                        stop_event=ws.stop_watch, rust_timeout=1000):
                if ws.root not in self.workspaces:
                    return
                paths = {p for _, p in changes}
                if git_dir and any(G.norm(p).startswith(git_dir) for p in paths):
                    self._kick(ws)                       # a commit, a checkout, a staged change
                    continue
                rels = sorted({r for p in paths if (r := G.rel_path(ws.root, p)) and r != "."})
                self._kick(ws, rels)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("watching %s stopped: %s; polling only", ws.root, e)

    async def gc(self) -> dict:
        out = {}
        for common, repo in self.repos.items():
            roots = [w for w in self.workspaces.values() if w.repo is repo]
            live = None
            if roots and os.path.isdir(roots[0].root) and not roots[0].info.plain:
                try:
                    live = {i["path"] for i in await G.worktree_list(roots[0].root)}
                except G.GitError:
                    live = None
            for w in roots:
                if not os.path.isdir(w.root) or (live is not None and w.root not in live):
                    await self.close_workspace(w.root)
            out[common] = await repo.gc(live, grace=float(self.cfg.get("gc_grace_hours", 6)) * 3600)
        out["lsp_stopped"] = await self.pool.reap()
        return out

    async def status(self, workspace: str | None = None) -> dict:
        targets = [await self.workspace_for(workspace)] if workspace else list(self.workspaces.values())
        wss = []
        for ws in targets:
            st = await ws.repo.status(ws.wt)
            row = await ws.repo.worktree(ws.wt) or {}
            wss.append({"root": ws.root, "main": ws.is_main, "branch": row.get("branch"), "head": row.get("head"),
                        "synced_at": row.get("synced_at"), **st})
        return {"workspaces": wss, "lsp": self.pool.info(),
                "index_dir": str(self.cache), "languages": [{"name": l.name, "extensions": l.extensions, "tree_sitter": bool(l.tree_sitter),
                               "lsp": l.server is not None, "owner": l.owner} for l in self.languages.languages.values()],
                "providers": self.languages.info()}

    # ------------------------------------------------------------------ text of files
    async def file_text(self, ws: Workspace, rel: str) -> str | None:
        ov = ws.repo.overlays.get((ws.wt, rel))
        if ov:
            return ov[0]
        try:
            return await asyncio.to_thread(lambda: Path(self.abs(ws, rel)).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n"))
        except OSError:
            return None

    async def word_at(self, ws: Workspace, rel: str, line: int, col: int) -> str:
        text = await self.file_text(ws, rel) or ""
        lines = text.split("\n")
        if not 0 < line <= len(lines):
            return ""
        s = lines[line - 1]
        i = min(_char_index(s, col - 1), len(s))
        for m in IDENT.finditer(s):
            if m.start() <= i <= m.end():
                return m.group(0)
        return ""

    # ------------------------------------------------------------------ LSP
    def _lsp_allowed(self, ws: Workspace) -> bool:
        if not self.cfg.get("lsp", True):
            return False
        return self.cfg.get("lsp_worktrees", "all") == "all" or ws.is_main

    async def client(self, ws: Workspace, spec: LanguageSpec, wait: float) -> LspClient | None:
        if not spec.server or not self._lsp_allowed(ws):
            return None

        def factory():
            launch = spec.server(ws.root, str(self.cache / "lsp-data"))
            if launch is None:
                return None
            return LspClient(f"{spec.name}@{Path(ws.root).name}", launch.command, ws.root, spec.language_id,
                             env=launch.env, init_options=launch.init_options, settings=launch.settings,
                             cwd=launch.cwd, on_status=self._lsp_status, on_diagnostics=self._diagnostics_in)
        return await self.pool.get(spec.name, ws.root, factory, wait)

    def _row_from_location(self, ws: Workspace, loc: dict) -> dict | None:
        uri = loc.get("targetUri") or loc.get("uri")
        rng = loc.get("targetSelectionRange") or loc.get("selectionRange") or loc.get("targetRange") or loc.get("range")
        if not uri or not rng:
            return None
        p = uri_to_path(uri)
        row = {"line": rng["start"]["line"] + 1, "col": rng["start"]["character"] + 1}
        if p is None:
            row.update(path=None, uri=uri)
        else:
            r = G.rel_path(ws.root, p)
            row["path"] = r if r is not None else p
            row["external"] = r is None
        return row

    async def _fill_text(self, ws: Workspace, rows: list[dict]) -> None:
        cache: dict[str, list[str]] = {}
        for r in rows:
            p = r.get("path")
            if not p:
                continue
            if p not in cache:
                t = await self.file_text(ws, p) if not r.get("external") else None
                if t is None and r.get("external"):
                    try:
                        t = await asyncio.to_thread(lambda p=p: Path(p).read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        t = ""
                cache[p] = (t or "").split("\n")
            lines = cache[p]
            if 0 < r["line"] <= len(lines):
                r["text_full"] = lines[r["line"] - 1]
                r["text"] = r["text_full"].strip()

    async def _lsp_query(self, ws: Workspace, kind: str, rel: str, line: int, col: int, spec: LanguageSpec,
                         wait: float, lap=lambda name: None) -> list[dict] | None:
        cl = await self.client(ws, spec, wait)
        lap("lsp_client")
        if cl is None:
            return None
        text = await self.file_text(ws, rel)
        lap("file_text")
        if text is None:
            return None
        timeout = float(self.cfg.get("lsp_timeout", 20))
        try:
            uri = await cl.sync_document(self.abs(ws, rel), text)
            lap("lsp_sync")
            pos = {"textDocument": {"uri": uri}, "position": {"line": line - 1, "character": col - 1}}
            if kind == "definition" and cl.supports("definitionProvider"):
                res = await cl.request("textDocument/definition", pos, timeout)
                lap("lsp_request")
                return self._locations(ws, res)
            if kind == "implementation" and cl.supports("implementationProvider"):
                return self._locations(ws, await cl.request("textDocument/implementation", pos, timeout))
            if kind == "usages" and cl.supports("referencesProvider"):
                res = await cl.request("textDocument/references", {**pos, "context": {"includeDeclaration": True}}, timeout)
                return self._locations(ws, res)
            if kind == "structure" and cl.supports("documentSymbolProvider"):
                res = await cl.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}, timeout)
                return self._doc_symbols(ws, rel, res or [])
            if kind in ("hierarchy", "parent") and cl.supports("typeHierarchyProvider"):
                return await self._type_hierarchy(ws, cl, pos, kind, timeout)
            if kind == "calls" and cl.supports("callHierarchyProvider"):
                return await self._call_hierarchy(ws, cl, pos, timeout)
        except LspError as e:
            log.info("%s %s: %s", cl.name, kind, e)
            return None
        return None

    def _locations(self, ws: Workspace, res: Any) -> list[dict]:
        if not res:
            return []
        items = res if isinstance(res, list) else [res]
        rows, seen = [], set()
        for it in items:
            r = self._row_from_location(ws, it)
            if r and (key := (r.get("path"), r.get("uri"), r["line"], r["col"])) not in seen:
                seen.add(key)
                rows.append(r)
        return rows

    async def _add_modifiers(self, ws: Workspace, rel: str, rows: list[dict]) -> None:
        """A language server's outline has no modifiers: they come from the file's own parse (the same names on the same
        lines), for the visibility marks of File Structure."""
        try:
            text = await self.file_text(ws, rel) or ""
            syms = (await self._parse([("tmp", rel, text)]))[0][1] or []
        except Exception:  # noqa: BLE001 - no grammar: no marks
            return
        by = {(x["line"], x["name"]): x for x in syms}
        for r in rows:
            x = by.get((r.get("line"), r.get("name")))
            if x and "vis" in x:
                r["mods"], r["vis"], r["sub"] = x.get("mods", []), x["vis"], x.get("sub")

    def _doc_symbols(self, ws: Workspace, rel: str, items: list) -> list[dict]:
        rows: list[dict] = []

        def walk(nodes, depth, container):
            for n in nodes:
                if "location" in n:                  # SymbolInformation (flat)
                    r = self._row_from_location(ws, n["location"]) or {}
                    begin = end = r.get("line", 1)
                else:
                    sel = n.get("selectionRange") or n["range"]
                    r = {"path": rel, "line": sel["start"]["line"] + 1, "col": sel["start"]["character"] + 1}
                    begin, end = n["range"]["start"]["line"] + 1, n["range"]["end"]["line"] + 1
                kind = LSP_SYMBOL_KIND.get(n.get("kind"), "other")
                qualified = f"{container}.{n['name']}" if container else n["name"]
                rows.append({**r, "name": n["name"], "kind": kind, "depth": depth, "begin": begin, "end": end,
                             "container": container or n.get("containerName", ""), "qualified": qualified,
                             "detail": n.get("detail")})
                walk(n.get("children") or [], depth + 1, qualified if kind in ("type", "method") else container)
        walk(items, 0, "")
        rows.sort(key=lambda r: (r["line"], r["col"]))
        return rows

    async def _type_hierarchy(self, ws, cl, pos, kind, timeout) -> list[dict] | None:
        items = await cl.request("textDocument/prepareTypeHierarchy", pos, timeout)
        if not items:
            return None
        rows, seen = [], set()
        directions = [("typeHierarchy/supertypes", "Parents")] + ([("typeHierarchy/subtypes", "Children")] if kind == "hierarchy" else [])
        for method, direction in directions:
            frontier = [(it, 0) for it in items]
            while frontier and len(rows) < 300:
                it, depth = frontier.pop(0)
                for child in await cl.request(method, {"item": it}, timeout) or []:
                    key = (direction, child.get("uri"), json.dumps(child.get("selectionRange")))
                    if key in seen:
                        continue
                    seen.add(key)
                    r = self._row_from_location(ws, child)
                    if r:
                        rows.append({**r, "name": child["name"], "kind": LSP_SYMBOL_KIND.get(child.get("kind"), "type"),
                                     "direction": direction, "depth": depth, "detail": child.get("detail")})
                    if depth < 6:
                        frontier.append((child, depth + 1))
        return rows

    async def _call_hierarchy(self, ws, cl, pos, timeout) -> list[dict] | None:
        items = await cl.request("textDocument/prepareCallHierarchy", pos, timeout)
        if not items:
            return None
        rows = []
        for it in items:
            for method, direction, key in (("callHierarchy/incomingCalls", "Incoming", "from"),
                                           ("callHierarchy/outgoingCalls", "Outgoing", "to")):
                for call in await cl.request(method, {"item": it}, timeout) or []:
                    target = call.get(key) or {}
                    r = self._row_from_location(ws, target)
                    if r:
                        rows.append({**r, "name": target.get("name"), "direction": direction, "depth": 0,
                                     "kind": LSP_SYMBOL_KIND.get(target.get("kind"), "method")})
        return rows

    # ------------------------------------------------------------------ the query
    async def query(self, p: dict) -> dict:
        kind = p.get("kind")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        t0 = time.perf_counter()
        tm: dict[str, float] = {}
        last = [t0]

        def lap(name: str) -> None:              # where a query spends its time: out["timing"], ms per stage
            now = time.perf_counter()
            tm[name] = round(tm.get(name, 0) + (now - last[0]) * 1000, 1)
            last[0] = now
        ws = await self.workspace_for(p.get("workspace") or p.get("file"))
        if not ws.last_sync and ws.syncing:
            try:
                await asyncio.wait_for(asyncio.shield(ws.syncing), float(self.cfg.get("first_sync_wait", 2)))
            except asyncio.TimeoutError:
                pass
        lap("workspace")
        rel = self.rel(ws, p["file"]) if p.get("file") else None
        line, col = int(p.get("line") or 1), int(p.get("col") or 1)
        limit = min(int(p.get("limit") or LIMIT), LIMIT)
        query = p.get("query") or ""
        if not query and rel and kind in ("definition", "implementation", "usages", "hierarchy", "parent", "symbols", "classes"):
            query = await self.word_at(ws, rel, line, col)
        lap("word")
        st = await ws.repo.status(ws.wt)
        lap("status")
        out: dict[str, Any] = {"kind": kind, "workspace": ws.root, "query": query, "ready": st["ready"],
                               "pending": st["pending"], "limited": False}
        rows: list[dict] | None = None
        spec = self.languages.for_path(rel) if rel else None

        # 0. the members of a given text (a side of a diff: the file at HEAD, at a commit), not of the file on disk
        if kind in ("structure", "previous", "next") and p.get("text") is not None and rel:
            rows = [dict(s, path=rel) for s in (await self._parse([("tmp", rel, p["text"])]))[0][1] or []]
            out["source"] = "parse"

        # 0b. Ctrl+B on a declaration: the declaration itself (the IDE shows its usages), from the file's symbols - no
        # language server (a big project's may be starting, or busy for seconds)
        if rows is None and kind == "definition" and rel and query:
            decl = await self._declaration_at(ws, rel, line, col, query)
            if decl:
                rows, out["source"] = [decl], "index"
                lap("declaration")
        # 0d. Find Usages from our index of references (a language with a reader of them): resolved through imports,
        # types and their bases - code only, no text matches, no language server to wait for
        if rows is None and kind == "usages" and rel and query and p.get("lsp", True) is not False and REFS.module_for(rel):
            r = await ws.repo.ref_usages(ws.wt, rel, line, col, query, limit)
            lap("refs")
            if r is not None:
                rows, out["source"], out["limited"] = r["rows"], "refs", r["limited"]

        # 0c. the usages of a private member: in its own file only - the index's text of that file, not a search of
        # the whole project by the language server (JDT LS: 9 s for a private field of a big project)
        if rows is None and kind == "usages" and rel and query and p.get("lsp", True) is not False:
            local = await self._private_usages(ws, rel, line, col, query)
            if local is not None:
                rows, out["source"] = local, "index"
                lap("private")

        # 1. the language server
        if rows is None and rel and spec and kind in ("definition", "implementation", "usages", "hierarchy", "parent", "structure",
                                     "previous", "next", "calls") and p.get("lsp", True):
            lkind = "structure" if kind in ("previous", "next") else kind
            if lkind == "parent" and await self._is_method_at(ws, rel, line, query):
                lkind = None                     # overridden methods: the index follows bases and matches signatures
            if lkind:
                rows = await self._lsp_query(ws, lkind, rel, line, col, spec, float(self.cfg.get("lsp_wait", 3)), lap)
                if rows:
                    out["source"] = "lsp"
                    if lkind == "structure":
                        await self._add_modifiers(ws, rel, rows)
                    await self._fill_text(ws, rows)
                    lap("fill_text")
                    if kind == "usages":
                        inside = [r for r in rows if r.get("path") and not r.get("external")]
                        await ws.repo.classify(ws.wt, inside, query)
                        for r in rows:
                            r.setdefault("category", "References")
                            r.setdefault("container", "")
                else:
                    rows = None
        if rows is None and kind == "calls":
            out.update(rows=[], source="none", error="call hierarchy needs a language server with call hierarchy")
            return self._finish(out, t0)

        # 2. the index, 3. rg while the index is incomplete
        if rows is None:
            ok = S.file_mask(p.get("mask")) if kind in ("files", "classes", "symbols") else None
            # Go to Class / File with a file mask (Ctrl+N's, as Find in Files'): more asked for, those in it kept
            rows, src, limited = await self._index_query(ws, kind, rel, line, query, p, limit * 20 if ok else limit, st["ready"])
            if ok:
                kept = [r for r in rows if ok(r.get("path") or "")]
                rows, limited = kept[:limit], len(kept) > limit or (limited and len(kept) == limit)
            out["source"], out["limited"] = src, limited
            lap("index")

        if kind in ("previous", "next"):
            el = [r for r in rows if r.get("kind") in ("type", "method", "heading")]
            el = [r for r in el if (r["line"] < line if kind == "previous" else r["line"] > line)]
            rows = ([el[-1]] if kind == "previous" else [el[0]]) if el else []
        for r in rows:
            r.pop("text_full", None)
            if r.get("path") and not r.get("external") and not os.path.isabs(r["path"]):
                r["abs_path"] = self.abs(ws, r["path"])
        out["rows"] = rows[:limit]
        out["limited"] = out["limited"] or len(rows) > limit
        if kind == "usages" and p.get("group", True):
            out["groups"] = group_usages(out["rows"])
        lap("rest")
        out["timing"] = tm
        return self._finish(out, t0)

    def _finish(self, out: dict, t0: float) -> dict:
        out["ms"] = round((time.perf_counter() - t0) * 1000)
        if out["ms"] > 300:
            log.info("slow query %s %s: %s ms %s", out.get("kind"), out.get("query"), out["ms"], out.get("timing"))
        return out

    async def _symbols_of(self, ws: Workspace, rel: str) -> list[dict]:
        syms = await ws.repo.file_symbols(ws.wt, rel)
        if syms is None:
            text = await self.file_text(ws, rel)
            syms = (await self._parse([("tmp", rel, text or "")]))[0][1] or []
        return syms

    async def _declaration_at(self, ws: Workspace, rel: str, line: int, col: int, word: str) -> dict | None:
        """The symbol declared at (line, col) - the caret on a declaration's name - as a definition row."""
        for s in await self._symbols_of(ws, rel):
            if s.get("name") == word and s.get("line") == line and s.get("col", 0) <= col <= s.get("col", 0) + len(word):
                return dict(s, path=rel)
        return None

    async def _private_usages(self, ws: Workspace, rel: str, line: int, col: int, word: str) -> list[dict] | None:
        """The usages of a private member the caret names (its declaration, or an unqualified use inside the type that
        declares it): every whole-word occurrence in the file, classified. None: not such a member - ask the server."""
        syms = await self._symbols_of(ws, rel)
        named = [s for s in syms if s.get("name") == word]
        priv = [s for s in named if s.get("vis") == "private" and s.get("kind") in ("field", "method", "type")]
        if not priv or len(priv) != len(named):           # an overload or a namesake that others see: the server
            return None
        text = await self.file_text(ws, rel)
        if text is None:
            return None
        lines = text.split("\n")
        cur = lines[line - 1] if 0 < line <= len(lines) else ""
        before = cur[:max(0, col - 1)]
        m = re.search(r"([\w$]*)\s*\.\s*[\w$]*$", before)
        if m and m.group(1) not in ("this", ""):           # other.name: maybe another type's member
            return None
        types = {s["name"]: s for s in syms if s.get("kind") == "type"}
        inside = any((t := types.get(s.get("owner") or "")) is None or t["begin"] <= line <= t["end"] for s in priv)
        if not inside:
            return None
        from nspace.code.index import _scan
        pat = re.compile(r"(?<![\w$])" + re.escape(word) + r"(?![\w$])")
        out: list[dict] = []
        _scan(rel, text, pat, out, LIMIT)
        return await ws.repo.classify(ws.wt, out, word)

    async def _is_method_at(self, ws: Workspace, rel: str, line: int, word: str) -> bool:
        syms = await ws.repo.file_symbols(ws.wt, rel)
        if syms is None:
            text = await self.file_text(ws, rel)
            syms = (await self._parse([("tmp", rel, text or "")]))[0][1] or []
        return any(s["kind"] == "method" and s["name"] == word and s["begin"] <= line <= s["end"] for s in syms)

    async def _index_query(self, ws, kind, rel, line, query, p, limit, ready) -> tuple[list[dict], str, bool]:
        repo, wt = ws.repo, ws.wt
        if kind == "text":
            if ready or p.get("index_only"):
                rows, lim = await repo.text(wt, query, bool(p.get("case_sensitive")), limit=limit, mask=p.get("mask"))
                return rows, "index", lim
            rows, lim, tool = await S.text(ws.root, query, bool(p.get("case_sensitive")), limit=limit, mask=p.get("mask"))
            return rows, tool, lim
        if kind == "files":
            if ready:
                return await repo.files(wt, query, limit), "index", False
            rows, lim, tool = await S.files(ws.root, query, limit)
            return rows, tool, lim
        if kind == "classes":
            rows = await repo.symbols(wt, query, ("type",), limit=limit)
            if rows:
                return rows, "index", False
            if ready:
                return await repo.files(wt, query, limit), "index", False
            rows, lim, tool = await S.files(ws.root, query, limit)
            return rows, tool, lim
        if kind == "symbols":
            return await repo.symbols(wt, query, limit=limit), "index", False
        if kind == "definition":
            rows = await repo.symbols(wt, query, exact=True, limit=limit)
            rows.sort(key=lambda r: (r["path"] != rel, r["path"].rsplit("/", 1)[0] != (rel or "").rsplit("/", 1)[0],
                                     r["kind"] != "type"))
            return rows, "index", False
        if kind == "usages":
            if ready:
                rows, lim = await repo.usages(wt, query, limit)
                return rows, "index", lim
            rows, lim, tool = await S.text(ws.root, query, word=True, limit=limit)
            return await repo.classify(wt, rows, query), tool, lim
        if kind in ("hierarchy", "parent", "implementation"):
            return await repo.hierarchy(wt, kind, rel or "", line, query), "index", False
        if kind in ("structure", "previous", "next"):
            syms = await repo.file_symbols(wt, rel) if rel else []
            if syms is None or (kind == "structure" and syms and "vis" not in syms[0]):   # not indexed yet / an old index: parse
                text = await self.file_text(ws, rel) or ""
                syms = [dict(s, path=rel) for s in (await self._parse([("tmp", rel, text)]))[0][1] or []]
            return syms, "index", False
        return [], "none", False


_TEST_DIR = re.compile(r"(?:^|/)(?:tests?|testing|__tests__|spec|specs|testdata|test-?fixtures|"
                       r"src/(?:test|it|integration-?test|testFixtures|jmh)\w*)(?:/|$)", re.I)
_TEST_FILE = re.compile(r"(?:^|/)(?:test_[^/]*\.py|conftest\.py|[^/]*_test\.(?:py|go)|"
                        r"[^/]*(?:Tests?|TestCase|IT|ITCase|Spec)\.(?:java|kt|scala|groovy|cs)|Test[A-Z][^/]*\.(?:java|kt)|"
                        r"[^/]*\.(?:test|spec)\.[jt]sx?)$")


def is_test_path(path: str) -> bool:
    """A test file, by its folder (src/test, tests, __tests__, testFixtures...) or name (FooTest.java, FooIT.java,
    test_foo.py, foo_test.go, foo.spec.ts...): Find Usages' Production / Tests filter."""
    p = (path or "").replace("\\", "/")
    if re.search(r"(?:^|/)src/main/", p):          # a production source root: its TestUtils is production code
        return False
    return bool(_TEST_DIR.search(p) or _TEST_FILE.search(p))


def group_usages(rows: list[dict]) -> list[dict]:
    """category -> file -> container -> locations (the Find Usages tree)."""
    order = ["Declaration", "Calls", "Method references", "Calls through a base type",
             "Calls of overriding methods", "Writes",
             "Reads and other references", "Type references", "New instances", "References", "Imports and packages",
             "Not resolved (the receiver's type is not known)", "Comments"]
    tree: dict[str, dict[str, dict[str, list]]] = {}
    for r in rows:
        tree.setdefault(r.get("category") or "References", {}).setdefault(r.get("path") or r.get("uri") or "?", {}) \
            .setdefault(r.get("container") or "", []).append(r)
    out = []
    for cat in sorted(tree, key=lambda c: (order.index(c) if c in order else len(order), c)):
        files = []
        for path in sorted(tree[cat]):
            files.append({"path": path, "test": is_test_path(path),
                          "containers": [{"container": c, "rows": rs} for c, rs in sorted(tree[cat][path].items())]})
        out.append({"category": cat, "count": sum(len(rs) for f in tree[cat].values() for rs in f.values()), "files": files})
    return out


_KIND = {1: "text", 2: "method", 3: "function", 4: "method", 5: "property", 6: "variable", 7: "class", 8: "interface",
         9: "namespace", 10: "property", 11: "variable", 12: "constant", 13: "enum", 14: "keyword", 15: "text",
         17: "text", 18: "text", 20: "constant", 21: "constant", 22: "class", 23: "keyword", 25: "type"}


def _completion(it: dict, line: int) -> dict:
    """An LSP completion item -> what an editor needs (positions 1-based, UTF-16)."""
    out = {"label": it.get("label", ""), "kind": _KIND.get(it.get("kind"), "text"),
           "detail": it.get("detail") or (it.get("labelDetails") or {}).get("description") or "",
           "sort": it.get("sortText"), "filter": it.get("filterText")}
    doc = it.get("documentation")
    if doc:
        out["doc"] = doc.get("value", "") if isinstance(doc, dict) else str(doc)
    te = it.get("textEdit")
    if te:
        rng = te.get("range") or te.get("replace") or te.get("insert")
        out["insert"] = te.get("newText", out["label"])
        if rng and rng["start"]["line"] == line - 1 and rng["end"]["line"] == line - 1:
            out["from_col"], out["to_col"] = rng["start"]["character"] + 1, rng["end"]["character"] + 1
    else:
        out["insert"] = it.get("insertText") or out["label"]
    extra = it.get("additionalTextEdits") or []
    if extra:          # e.g. an import added at the top of the file
        out["edits"] = [{"line": e["range"]["start"]["line"] + 1, "col": e["range"]["start"]["character"] + 1,
                         "end_line": e["range"]["end"]["line"] + 1, "end_col": e["range"]["end"]["character"] + 1,
                         "text": e.get("newText", "")} for e in extra]
    if it.get("command"):
        out["command"] = it["command"]
    return out


def _hover_text(c) -> str:
    if not c:
        return ""
    if isinstance(c, str):
        return c
    if isinstance(c, dict):
        v = c.get("value", "")
        return f"```{c['language']}\n{v}\n```" if c.get("language") else v
    if isinstance(c, list):
        return "\n\n".join(_hover_text(x) for x in c if x)
    return str(c)


def _dkey(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _diag(d: dict) -> dict:
    r = d.get("range") or {}
    s, e = r.get("start", {}), r.get("end", {})
    return {"line": s.get("line", 0) + 1, "col": s.get("character", 0) + 1, "end_line": e.get("line", 0) + 1,
            "end_col": e.get("character", 0) + 1, "severity": {1: "error", 2: "warning", 3: "info", 4: "hint"}.get(d.get("severity"), "error"),
            "message": d.get("message", ""), "source": d.get("source") or "", "code": d.get("code")}


def _char_index(s: str, utf16: int) -> int:
    n = 0
    for i, ch in enumerate(s):
        if n >= utf16:
            return i
        n += 2 if ord(ch) > 0xFFFF else 1
    return len(s)
