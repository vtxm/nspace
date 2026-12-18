"""The analysis service: language analyzers (registered by plugins) produce facts for a project; the service keeps
them, applies the project's semantics, and answers graph queries with code anchors.

    analyzers   language -> Analyzer: discover(root) -> inputs | None, extract(root, inputs, out, log) -> facts path
    rules       built-in packs + per-project rules (nspace.analysis.semantics)
    functions   name -> fn(program, message_type, key) for "key_match": "fn:<name>" (plugins register them)

Facts live in <cache>/analysis/<project>/<language>.facts.jsonl.gz and are rebuilt on request (exec_build) or when
missing; the graph builder is cached until the facts or the rules change.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from nspace.analysis.facts import Program, method_label
from nspace.analysis.graph import GraphBuilder
from nspace.analysis.semantics import RuleStore

log = logging.getLogger("nspace.analysis")

SKIP = {".git", "build", "target", "out", "node_modules", ".gradle", ".idea", "bin", "dist", "__pycache__", ".venv"}


@dataclass
class Analyzer:
    language: str
    discover: Callable[[str], dict | None]                        # root -> what to analyze (or None: nothing here)
    extract: Callable[..., Awaitable[str]]                        # (root, inputs, out_path, log) -> facts path
    owner: str = ""
    description: str = ""
    # the whole code for the static scenario engine: (root, {"modules": [...]}, out_path, progress) -> {"ir", "app", ...}
    extract_ir: Callable[..., Awaitable[dict]] | None = None


@dataclass
class ProjectState:
    root: str
    facts: dict[str, Path] = field(default_factory=dict)          # language -> facts file
    program: Program | None = None
    program_mtime: float = 0
    builder: GraphBuilder | None = None
    builder_key: tuple = ()
    files: dict[str, list[str]] | None = None                     # file name -> repo-relative paths
    building: asyncio.Task | None = None
    last: dict = field(default_factory=dict)


def project_key(root: str) -> str:
    return hashlib.sha1(os.path.normcase(os.path.realpath(root)).encode()).hexdigest()[:12]


class AnalysisService:
    def __init__(self, service, cache_dir: Path, data_dir: Path):
        self.service = service
        self.cache_dir = cache_dir
        self.analyzers: dict[str, Analyzer] = {}
        self.rules = RuleStore(data_dir)
        self.functions: dict[str, Callable] = {}
        self.projects: dict[str, ProjectState] = {}

    # ------------------------------------------------------------------ extension points
    def register(self, analyzer: Analyzer) -> None:
        self.analyzers[analyzer.language] = analyzer

    def unregister_owner(self, owner: str) -> None:
        for k in [k for k, a in self.analyzers.items() if a.owner == owner]:
            del self.analyzers[k]

    def function(self, name: str, fn: Callable | None = None):
        """A matcher for rules ("key_match": "fn:<name>"): fn(program, message_type, key) -> bool."""
        def deco(f):
            self.functions[name] = f
            for st in self.projects.values():
                st.builder = None
            return f
        return deco(fn) if fn else deco

    # ------------------------------------------------------------------ projects
    def state(self, root: str) -> ProjectState:
        root = os.path.realpath(root)
        st = self.projects.get(project_key(root))
        if st is None:
            st = ProjectState(root)
            d = self.cache_dir / project_key(root)
            for f in d.glob("*.facts.jsonl.gz") if d.is_dir() else []:
                st.facts[f.name.split(".", 1)[0]] = f
            self.projects[project_key(root)] = st
        return st

    def status(self, root: str) -> dict:
        st = self.state(root)
        langs = {}
        for lang, a in self.analyzers.items():
            try:
                inputs = a.discover(st.root)
            except Exception as e:  # noqa: BLE001
                inputs = {"error": str(e)}
            f = st.facts.get(lang)
            langs[lang] = {"inputs": _short(inputs), "facts": str(f) if f and f.exists() else None,
                           "built": round(f.stat().st_mtime) if f and f.exists() else None}
        p = st.program
        return {"root": st.root, "languages": langs, "building": bool(st.building and not st.building.done()),
                "last": st.last, "loaded": {"classes": len(p.classes), "methods": len(p.methods), **p.info} if p else None}

    async def build(self, root: str, progress: Callable[[str], Any] | None = None) -> dict:
        """Extract facts for every language that has something in the project (one build at a time per project)."""
        st = self.state(root)
        if st.building and not st.building.done():
            return await asyncio.shield(st.building)
        st.building = asyncio.ensure_future(self._build(st, progress))
        return await asyncio.shield(st.building)

    async def _build(self, st: ProjectState, progress) -> dict:
        t0 = time.time()
        out_dir = self.cache_dir / project_key(st.root)
        out_dir.mkdir(parents=True, exist_ok=True)
        done, errors = {}, {}
        for lang, a in list(self.analyzers.items()):
            inputs = a.discover(st.root)
            if not inputs:
                continue
            try:
                path = await a.extract(st.root, inputs, out_dir / f"{lang}.facts.jsonl.gz", progress or (lambda s: None))
                st.facts[lang] = Path(path)
                done[lang] = str(path)
            except Exception as e:  # noqa: BLE001
                log.exception("analysis %s of %s", lang, st.root)
                errors[lang] = f"{type(e).__name__}: {e}"
        st.program = None
        st.builder = None
        st.last = {"at": round(time.time()), "seconds": round(time.time() - t0, 1), "facts": done, "errors": errors}
        if not done and not errors:
            st.last["note"] = "nothing to analyze: no compiled classes found (build the project first)"
        return st.last

    def _program(self, st: ProjectState) -> Program:
        files = [f for f in st.facts.values() if f.exists()]
        if not files:
            raise LookupError(f"no facts for {st.root}: run exec_build (the project must be compiled)")
        mtime = max(f.stat().st_mtime for f in files)
        if st.program is None or mtime != st.program_mtime:
            prog = Program()
            for f in files:
                part = Program.load(f)
                prog.classes.update(part.classes)
                prog.methods.update(part.methods)
                prog.info.update(part.info)
            st.program, st.program_mtime, st.builder = prog, mtime, None
        return st.program

    async def builder(self, root: str) -> GraphBuilder:
        st = self.state(root)
        if not st.facts or not any(f.exists() for f in st.facts.values()):
            await self.build(root)
        prog = await asyncio.to_thread(self._program, st)
        files = self.rules.project_files(st.root)
        key = (st.program_mtime, tuple(f.stat().st_mtime if f.exists() else 0 for f in files), tuple(sorted(self.functions)),
               tuple(sorted(self.rules.packs)))
        if st.builder is None or st.builder_key != key:
            sem = self.rules.semantics(st.root, self.functions)
            st.builder = GraphBuilder(prog, sem, lambda rel: self.locate(st, rel))
            st.builder_key = key
        return st.builder

    # ------------------------------------------------------------------ code anchors
    def _files(self, st: ProjectState) -> dict[str, list[str]]:
        if st.files is None:
            files: dict[str, list[str]] = {}
            root = st.root
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in SKIP and not d.startswith(".")]
                for fn in fns:
                    if fn.endswith((".java", ".kt", ".kts", ".scala", ".groovy")):
                        rel = os.path.relpath(os.path.join(dp, fn), root).replace("\\", "/")
                        files.setdefault(fn, []).append(rel)
            st.files = files
        return st.files

    def locate(self, st: ProjectState, rel: str) -> str | None:
        """'org/x/A.java' -> 'modules/core/src/main/java/org/x/A.java' (repository-relative), main sources first."""
        name = rel.rsplit("/", 1)[-1]
        cands = [p for p in self._files(st).get(name, []) if p.endswith("/" + rel) or p == rel]
        if not cands:
            return None
        cands.sort(key=lambda p: ("/test" in p or "/integrationTest" in p or "/testFixtures" in p, len(p)))
        return cands[0]

    async def method_at(self, root: str, file: str, line: int) -> dict | None:
        """The method (or lambda) at a place in the code: the innermost whose lines contain `line`."""
        b = await self.builder(root)
        st = self.state(root)
        rel = os.path.relpath(os.path.realpath(file), st.root).replace("\\", "/") if os.path.isabs(file) else file.replace("\\", "/")
        best, best_span = None, 1 << 30
        near, near_d = None, 1 << 30
        for m in b.p.methods.values():
            if not m.lines:
                continue
            path = b.path_of(m.cls)
            if path is None or path.lower() != rel.lower():
                continue
            a, z = m.lines
            if a <= line <= z and z - a < best_span:
                best, best_span = m, z - a
            d = a - line
            if 0 <= d <= 3 and d < near_d and not m.name.startswith("lambda$"):
                near, near_d = m, d          # on the signature line: the method's first statement is just below
        m = best or near
        return b.node(m.id) if m else None

    async def resolve_method(self, root: str, ref: dict | str) -> str:
        """A method id from {method} | {file, line} | 'Class.method' (a simple name finds the first match)."""
        if isinstance(ref, dict) and ref.get("method"):
            ref = ref["method"]
        if isinstance(ref, dict):
            n = await self.method_at(root, ref["file"], int(ref["line"]))
            if not n:
                raise LookupError(f"no compiled method at {ref['file']}:{ref['line']} (rebuild the project and exec_build?)")
            return n["id"]
        b = await self.builder(root)
        if ref in b.p.methods:
            return ref
        cands = self.find_methods(b, ref, 5)
        if not cands:
            raise LookupError(f"no method {ref}")
        return cands[0]["id"]

    def find_methods(self, b: GraphBuilder, query: str, limit: int = 30) -> list[dict]:
        q = query.replace("#", ".").lower()
        out = []
        for mid in b.p.methods:
            label = method_label(mid).lower()
            if q == label or label.endswith(q) or q in mid.lower():
                out.append((0 if label.endswith(q) else 1, len(mid), mid))
        out.sort()
        return [b.node(mid) for _, _, mid in out[:limit]]

    # ------------------------------------------------------------------ queries
    async def graph(self, root: str, start: dict | str, depth: int = 3, kinds: list[str] | None = None,
                    max_nodes: int = 120, direction: str = "out") -> dict:
        b = await self.builder(root)
        mid = await self.resolve_method(root, start)
        g = await asyncio.to_thread(b.slice, mid, depth, kinds, max_nodes, direction)
        g["direction"] = direction
        return g

    async def paths(self, root: str, src: dict | str, dst: dict | str, depth: int = 10, kinds: list[str] | None = None) -> dict:
        b = await self.builder(root)
        a = await self.resolve_method(root, src)
        z = await self.resolve_method(root, dst)
        return await asyncio.to_thread(b.paths, a, z, depth, kinds)


def _short(v):
    if isinstance(v, dict):
        return {k: (f"{len(x)} items" if isinstance(x, list) and len(x) > 5 else x) for k, x in v.items()}
    return v


def get(service) -> AnalysisService:
    """The service's analysis (created on first use by whichever plugin comes first)."""
    a = getattr(service, "analysis", None)
    if a is None:
        a = AnalysisService(service, service.config.cache_dir / "analysis", service.config.data_dir / "analysis")
        service.analysis = a
    return a
