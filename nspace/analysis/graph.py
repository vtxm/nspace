"""Execution graphs: from a method, what runs next and how - calls, async tasks, continuations of futures,
messages to their handlers, replies - deterministically from the facts and the semantics rules.

Nodes are methods (lambdas included); each node and edge has an anchor in the code (path, line), so a graph can
be drawn over the code, walked in the editor and discussed with the agent. Edge kinds:

    call          a direct call (class hierarchy: every implementation an interface call may reach)
    async         the callback runs later on another thread (Executor.execute, supplyAsync, ...)
    continuation  the callback runs when a future completes (thenApply, whenComplete, ...): the edge goes from
                  what completes the future (the async task, the handler that replies, the previous stage)
    message       a message is sent to the handlers of its type
    register      a handler is registered for a message type (or group)
    callback      a lambda / object is passed to a call that has no rule (it may run now or later)
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable

from nspace.analysis.facts import Call, Method, Program, method_label, params_of, return_of, simple_name, split_target
from nspace.analysis.semantics import Rule, Semantics

EDGE_KINDS = ("call", "async", "continuation", "message", "register", "callback")
FUTURE_TYPES = ("java/util/concurrent/CompletableFuture", "java/util/concurrent/CompletionStage", "java/util/concurrent/Future")


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str
    site: str            # the method where it happens (the call site)
    line: int
    label: str = ""
    rule: str = ""

    def to_json(self) -> dict:
        return {"src": self.src, "dst": self.dst, "kind": self.kind, "site": self.site, "line": self.line,
                "label": self.label, "rule": self.rule}


class GraphBuilder:
    def __init__(self, program: Program, sem: Semantics, locate: Callable[[str], str | None] | None = None):
        self.p = program
        self.sem = sem
        self.locate = locate or (lambda rel: rel)
        self._out: dict[str, list[Edge]] = {}
        self._handlers: list[tuple[Rule, str, str]] | None = None       # (rule, interface method sig owner, sig)
        self._registered: list[tuple[Rule, str, str, str, int]] | None = None   # (rule, key type, handler, site, line)
        self._attached: dict[str, list[tuple[str, Call, str, Rule]]] | None = None   # field -> continuations
        self._completers: dict[str, list[tuple[str, int, Rule]]] | None = None       # field -> (method, line)
        self._rev: dict[str, list[Edge]] | None = None
        self._paths: dict[str, str | None] = {}
        self._foreign: dict[str, list[Edge]] = {}

    # ------------------------------------------------------------------ nodes
    def path_of(self, cls: str) -> str | None:
        rel = self.p.source_rel(cls)
        if rel not in self._paths:
            self._paths[rel] = self.locate(rel) if rel else None
        return self._paths[rel]

    def node(self, mid: str) -> dict:
        m = self.p.methods.get(mid)
        if m is None:
            cls, name, _ = split_target(mid)
            return {"id": mid, "label": method_label(mid), "cls": cls, "kind": "external", "path": None, "line": None}
        kind = "lambda" if m.name.startswith("lambda$") else "ctor" if m.name == "<init>" else "method"
        n = {"id": mid, "label": method_label(mid), "cls": m.cls, "kind": kind, "path": self.path_of(m.cls),
             "line": m.lines[0] if m.lines else None, "end_line": m.lines[1] if m.lines else None}
        if m.abstract:
            n["abstract"] = True
        return n

    # ------------------------------------------------------------------ edges out of a method
    def out_edges(self, mid: str) -> list[Edge]:
        got = self._out.get(mid)
        if got is not None:
            return got
        m = self.p.methods.get(mid)
        out: list[Edge] = []
        if m is not None:
            for c in m.calls:
                out.extend(self._call_edges(m, c))
        seen, uniq = set(), []
        for e in out:
            k = (e.src, e.dst, e.kind, e.line)
            if k not in seen:
                seen.add(k)
                uniq.append(e)
        self._out[mid] = uniq
        for e in uniq:      # set up here, starts elsewhere (a continuation runs after what completes the future)
            if e.src != mid:
                self._foreign.setdefault(e.src, []).append(e)
        return uniq

    def causal_out(self, mid: str) -> list[Edge]:
        """Edges that start at mid: its own, and those other code set up to run after it (seen so far)."""
        return [e for e in self.out_edges(mid) if e.src == mid] + self._foreign.get(mid, [])

    def _call_edges(self, m: Method, c: Call) -> list[Edge]:
        rules = self.sem.for_call(c.target)
        name = c.target.split("(", 1)[0].rsplit(".", 1)[-1]
        out: list[Edge] = []
        for r in rules:
            if r.kind == "async":
                for cb, how in self._callback_args(m, c, r.callback):
                    out.append(Edge(m.id, cb, "async", m.id, c.line, r.label or name, r.id))
            elif r.kind == "continuation":
                cbs = self._callback_args(m, c, r.callback)
                srcs = self.future_sources(m, c.receiver, 3) if c.receiver is not None else [(m.id, "")]
                for cb, how in cbs:
                    for src, via in srcs:
                        out.append(Edge(src, cb, "continuation", m.id, c.line, r.label or name + (f" ({via})" if via else ""), r.id))
            elif r.kind == "complete":
                for f in self._fields(c.receiver):
                    for site, cc, cb, rr in self.attached().get(f, ()):
                        out.append(Edge(m.id, cb, "continuation", m.id, c.line,
                                        f"{name} {simple_name(f.rsplit('.', 1)[0])}.{f.rsplit('.', 1)[1]}", r.id))
            elif r.kind == "send":
                types = self.p.type_of(m, c.arg(r.message)) if r.message is not None else []
                for h, label in self.handlers_for(types or ["?"]):
                    out.append(Edge(m.id, h, "message", m.id, c.line, label, r.id))
            elif r.kind == "register":
                key = c.arg(r.key) if r.key is not None else None
                ktxt = simple_name(key[2:]) if isinstance(key, str) and key.startswith("K:") else ""
                for cb, how in self.p.callbacks(c.arg(r.handler)) if r.handler is not None else []:
                    out.append(Edge(m.id, cb, "register", m.id, c.line, f"handles {ktxt}".strip(), r.id))
        if rules:
            return out
        for t in self.p.resolve(c.target, c.kind):
            if self._trivial(t):
                continue
            out.append(Edge(m.id, t, "call", m.id, c.line, name))
        # a lambda or an object passed to a call without a rule: it may run now (forEach) or later (a listener)
        start = 0 if c.kind == "static" else 1
        for a in c.args[start:]:
            for cb, how in self.p.callbacks(a):
                out.append(Edge(m.id, cb, "callback", m.id, c.line, f"→ {name}"))
        return out

    def _trivial(self, mid: str) -> bool:
        """Constructors and accessors that call nothing of the app: noise in a graph of execution."""
        m = self.p.methods.get(mid)
        if m is None:
            return True
        if any(self.p.resolve(c.target, c.kind) for c in m.calls if not c.target.startswith("java/lang/Object.<init>")):
            return False
        if m.name == "<init>":
            return True
        return bool(m.lines and m.lines[1] - m.lines[0] <= 1 and m.name.startswith(("get", "is", "set", "has")))

    def _callback_args(self, m: Method, c: Call, which) -> list[tuple[str, str]]:
        if which is None or which == "any":
            start = 0 if c.kind == "static" else 1
            out = []
            for a in c.args[start:]:
                out.extend(self.p.callbacks(a))
            return out
        return self.p.callbacks(c.arg(int(which)))

    @staticmethod
    def _fields(origin) -> list[str]:
        return [o[2:] for o in (origin if isinstance(origin, list) else [origin]) if isinstance(o, str) and o.startswith("F:")]

    # ------------------------------------------------------------------ futures: what completes them
    def future_sources(self, m: Method, origin, depth: int) -> list[tuple[str, str]]:
        """[(method, how)]: the code whose end completes the future `origin` (a value in m)."""
        out: list[tuple[str, str]] = []
        for o in origin if isinstance(origin, list) else [origin]:
            if not isinstance(o, str):
                continue
            if o.startswith("C:") and depth > 0:
                c = m.call_at(int(o[2:]))
                if c is None:
                    continue
                rules = self.sem.for_call(c.target)
                found = False
                for r in rules:
                    if r.kind == "continuation":
                        # the stage completes after its callback; thenCompose-like: after the future it returns
                        for cb, _ in self._callback_args(m, c, r.callback):
                            found = True
                            cbm = self.p.methods.get(cb)
                            if cbm and return_of(cbm.desc) in FUTURE_TYPES and cbm.ret:
                                out.extend(self.future_sources(cbm, cbm.ret, depth - 1) or [(cb, "")])
                            else:
                                out.append((cb, ""))
                    elif r.kind == "async":
                        for cb, _ in self._callback_args(m, c, r.callback):
                            found = True
                            out.append((cb, "async"))
                    elif r.kind == "send" and r.reply:
                        types = self.p.type_of(m, c.arg(r.message)) if r.message is not None else []
                        for h, label in self.handlers_for(types or ["?"]):
                            found = True
                            out.append((h, f"reply to {label}"))
                if found:
                    continue
                if not rules:
                    for t in self.p.resolve(c.target, c.kind):
                        tm = self.p.methods.get(t)
                        if tm and tm.ret and return_of(tm.desc) in FUTURE_TYPES:
                            got = self.future_sources(tm, tm.ret, depth - 1)
                            out.extend(got or [(t, "")])
                            found = True
                if not found:
                    out.append((m.id, ""))
            elif o.startswith("F:"):
                comp = self.completers().get(o[2:], [])
                out.extend((site, f"completes {simple_name(o[2:].rsplit('.', 1)[0])}.{o[2:].rsplit('.', 1)[1]}")
                           for site, line, r in comp)
                if not comp:
                    out.append((m.id, ""))
            else:
                out.append((m.id, ""))
        seen, uniq = set(), []
        for x in out:
            if x not in seen:
                seen.add(x)
                uniq.append(x)
        return uniq

    def _scan(self) -> None:
        """Futures kept in fields: which code attaches continuations to them, which code completes them."""
        self._attached, self._completers = {}, {}
        for m in self.p.methods.values():
            for c in m.calls:
                for r in self.sem.for_call(c.target):
                    if r.kind == "continuation":
                        for f in self._fields(c.receiver):
                            for cb, _ in self._callback_args(m, c, r.callback):
                                self._attached.setdefault(f, []).append((m.id, c, cb, r))
                    elif r.kind == "complete":
                        for f in self._fields(c.receiver):
                            self._completers.setdefault(f, []).append((m.id, c.line, r))

    def attached(self) -> dict:
        if self._attached is None:
            self._scan()
        return self._attached

    def completers(self) -> dict:
        if self._completers is None:
            self._scan()
        return self._completers

    # ------------------------------------------------------------------ messages
    def registered(self) -> list[tuple[Rule, str, str, str, int]]:
        if self._registered is None:
            self._registered = []
            rules = self.sem.of_kind("register")
            if rules:
                for m in self.p.methods.values():
                    for c in m.calls:
                        for r in self.sem.for_call(c.target):
                            if r.kind != "register" or r.handler is None:
                                continue
                            key = c.arg(r.key) if r.key is not None else None
                            k = key[2:] if isinstance(key, str) and key.startswith("K:") else ""
                            for cb, _ in self.p.callbacks(c.arg(r.handler)):
                                self._registered.append((r, k, cb, m.id, c.line))
        return self._registered

    def handler_methods(self) -> list[tuple[Rule, str]]:
        """(rule, implementation) for handler rules: every app implementation of the matching (interface) methods."""
        if self._handlers is None:
            self._handlers = []
            rules = self.sem.of_kind("handler")
            if rules:
                for m in list(self.p.methods.values()):
                    for r in rules:
                        if r.matches(f"{m.cls}.{m.name}"):
                            for impl in self.p.resolve(m.id, "interface" if m.abstract else "virtual", limit=500):
                                self._handlers.append((r, impl))
        return self._handlers

    def _key_matches(self, r: Rule, msg: str, key: str) -> bool:
        if not key or msg == "?":
            return True
        km = r.key_match or "assignable"
        if km == "assignable":
            return self.p.is_a(msg, key)
        if km == "package":
            return msg.rsplit("/", 1)[0] == key.rsplit("/", 1)[0]
        if km.startswith("fn:"):
            fn = self.sem.functions.get(km[3:])
            if fn is None:
                return True
            try:
                return bool(fn(self.p, msg, key))
            except Exception:  # noqa: BLE001
                return False
        return True

    def handlers_for(self, types: list[str]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for t in types:
            label = simple_name(t) if t != "?" else "message"
            got = [(h, label) for r, k, h, site, line in self.registered() if self._key_matches(r, t, k)]
            if not got:
                for r, impl in self.handler_methods():
                    im = self.p.methods.get(impl)
                    ps = params_of(im.desc) if im else []
                    i = r.message or 0
                    if t == "?" or i >= len(ps) or self.p.is_a(t, ps[i]) or ps[i] == "java/lang/Object":
                        got.append((impl, label))
            out.extend(got)
        seen, uniq = set(), []
        for x in out:
            if x not in seen:
                seen.add(x)
                uniq.append(x)
        return uniq

    # ------------------------------------------------------------------ graphs
    def slice(self, root: str, depth: int = 3, kinds: list[str] | None = None, max_nodes: int = 120,
              direction: str = "out") -> dict:
        kinds_set = set(kinds or EDGE_KINDS)
        dist = {root: 0}
        edges: list[Edge] = []
        seen_e = set()
        truncated = False
        q = deque([root])
        while q:
            mid = q.popleft()
            d = dist[mid]
            if d >= depth:
                continue
            for e in (self.out_edges(mid) if direction == "out" else self.in_edges(mid)):
                if e.kind not in kinds_set:
                    continue
                k = (e.src, e.dst, e.kind, e.site, e.line)
                if k in seen_e:
                    continue
                ends = [e.src, e.dst]
                if any(n not in dist for n in ends) and len(dist) >= max_nodes:
                    truncated = True
                    continue
                seen_e.add(k)
                edges.append(e)
                for n in ends:
                    if n not in dist:
                        dist[n] = d + 1
                        q.append(n)
        return self._graph(dist, edges, root=root, truncated=truncated)

    def in_edges(self, mid: str) -> list[Edge]:
        if self._rev is None:
            rev: dict[str, list[Edge]] = {}
            for m in list(self.p.methods):
                for e in self.out_edges(m):
                    rev.setdefault(e.dst, []).append(e)
            self._rev = rev
        return self._rev.get(mid, [])

    def paths(self, src: str, dst: str, depth: int = 10, kinds: list[str] | None = None, max_visit: int = 50000) -> dict:
        """The shortest execution paths from src to dst (all of the shortest length)."""
        kinds_set = set(kinds or EDGE_KINDS)
        dist = {src: 0}
        parents: dict[str, list[Edge]] = {}
        q = deque([src])
        found = None
        while q:
            mid = q.popleft()
            if found is not None and dist[mid] >= found:
                break
            if dist[mid] >= depth or len(dist) > max_visit:
                continue
            self.out_edges(mid)
            for e in self.causal_out(mid):
                if e.kind not in kinds_set:
                    continue
                n = e.dst
                if n not in dist:
                    dist[n] = dist[mid] + 1
                    parents[n] = [e]
                    q.append(n)
                    if n == dst:
                        found = dist[n]
                elif dist[n] == dist[mid] + 1:
                    parents[n].append(e)
        if dst not in dist:
            return {**self._graph({src: 0}, [], root=src), "found": False, "visited": len(dist)}
        nodes, edges, todo = {dst: dist[dst]}, [], [dst]
        while todo:
            n = todo.pop()
            for e in parents.get(n, ()):
                edges.append(e)
                if e.src not in nodes:
                    nodes[e.src] = dist[e.src]
                    todo.append(e.src)
        return {**self._graph(nodes, edges, root=src), "found": True, "length": dist[dst], "target": dst}

    def _graph(self, dist: dict[str, int], edges: list[Edge], root: str, truncated: bool = False) -> dict:
        nodes = []
        for mid, d in dist.items():
            n = self.node(mid)
            n["depth"] = d
            nodes.append(n)
        es = []
        for e in edges:
            j = e.to_json()
            sm = self.p.methods.get(e.site)
            j["path"] = self.path_of(sm.cls) if sm else None
            es.append(j)
        return {"root": root, "nodes": nodes, "edges": es, "truncated": truncated}
