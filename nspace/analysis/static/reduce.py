"""From the causal graph to the reduced graph over the vertices of a protocol (static.md, section 5).

derive(removed) - the events that may happen from the roots when the removed ones never do (an OR node needs a
cause, an AND node all of them). On it:
  P -> Q (must): no instance of Q can be derived without P;
  P ~> Q (may): some instance of Q cannot be derived without P.
Both are transitively reduced. The order is the one of a run without failures (failure nodes removed); a vertex
only failures reach keeps the order of the full graph.

Preconditions: per vertex a formula over earlier vertices and guards (a BDD fixpoint), written as clauses in CNF:
an instance happens only if each clause has a vertex that happened before it or a guard that holds.
"""
from __future__ import annotations

import fnmatch
from collections import defaultdict, deque

from nspace.analysis.static.graph import Graph


def derive(g: Graph, roots: list[int], removed: set[int] | frozenset = frozenset()) -> set[int]:
    effects = _effects(g)
    need = [len(c) if g.kind[i] == "and" else 1 for i, c in enumerate(g.causes)]
    got = [0] * len(g.keys)
    out: set[int] = set()
    q = deque(r for r in roots if r not in removed)
    for r in q:
        out.add(r)
    while q:
        x = q.popleft()
        for y in effects[x]:
            if y in out or y in removed:
                continue
            got[y] += 1
            if got[y] >= need[y]:
                out.add(y)
                q.append(y)
    return out


_eff_cache: dict = {}


def _effects(g: Graph) -> list[list[int]]:
    key = id(g), len(g.keys), sum(len(c) for c in g.causes)
    r = _eff_cache.get(key)
    if r is None:
        r = [[] for _ in g.keys]
        for i, cs in enumerate(g.causes):
            for c in set(cs):
                r[c].append(i)
        _eff_cache.clear()
        _eff_cache[key] = r
    return r


# ---------------------------------------------------------------------------------------------- BDD
class BDD:
    """Reduced ordered BDDs: node 0 is FALSE, 1 is TRUE; a node is (var, low, high)."""

    def __init__(self, limit: int = 200000):
        self.nodes = [(-1, 0, 0), (-1, 1, 1)]
        self.unique: dict[tuple, int] = {}
        self.memo: dict[tuple, int] = {}
        self.limit = limit

    def var(self, v: int) -> int:
        return self.mk(v, 0, 1)

    def mk(self, v, lo, hi):
        if lo == hi:
            return lo
        k = (v, lo, hi)
        n = self.unique.get(k)
        if n is None:
            if len(self.nodes) > self.limit:
                raise OverflowError("bdd")
            n = self.unique[k] = len(self.nodes)
            self.nodes.append(k)
        return n

    def ite(self, f, g, h):
        if f == 1:
            return g
        if f == 0:
            return h
        if g == h:
            return g
        if g == 1 and h == 0:
            return f
        k = (f, g, h)
        r = self.memo.get(k)
        if r is not None:
            return r
        v = min(self.nodes[x][0] for x in (f, g, h) if x > 1)

        def cof(x, b):
            if x <= 1 or self.nodes[x][0] != v:
                return x
            return self.nodes[x][2] if b else self.nodes[x][1]
        r = self.mk(v, self.ite(cof(f, 0), cof(g, 0), cof(h, 0)), self.ite(cof(f, 1), cof(g, 1), cof(h, 1)))
        self.memo[k] = r
        return r

    def AND(self, a, b):
        return self.ite(a, b, 0)

    def OR(self, a, b):
        return self.ite(a, 1, b)

    def NOT(self, a):
        return self.ite(a, 0, 1)

    def exists(self, f, vs: set[int]):
        """f with the variables vs quantified away (the formula over the rest)."""
        memo = {}

        def go(x):
            if x <= 1:
                return x
            if x in memo:
                return memo[x]
            v, lo, hi = self.nodes[x]
            a, b = go(lo), go(hi)
            r = self.OR(a, b) if v in vs else self.mk(v, a, b)
            memo[x] = r
            return r
        return go(f)

    def cnf(self, f, max_clauses: int = 64) -> list[list[tuple[int, bool]]] | None:
        """Clauses of f: each path to FALSE gives a clause (the negation of the path); subsumed clauses dropped."""
        out: list[frozenset] = []

        def go(x, path):
            if len(out) > max_clauses * 4:
                return
            if x == 1:
                return
            if x == 0:
                out.append(frozenset((v, not b) for v, b in path))
                return
            v, lo, hi = self.nodes[x]
            go(lo, path + [(v, False)])
            go(hi, path + [(v, True)])
        go(f, [])
        if len(out) > max_clauses * 4:
            return None
        out = _simplify(set(out))
        res: list[frozenset] = []
        for c in out:
            if not any(r <= c for r in res):
                res.append(c)
        return [sorted(c) for c in res[:max_clauses]]


# ---------------------------------------------------------------------------------------------- reduction
class Reduced:
    def __init__(self, g: Graph, roots: list[int], vertices: dict[str, dict], protocol: dict | None, limits: dict,
                 guards: dict[str, dict]):
        self.g = g
        self.roots = roots
        self.guards = guards
        self.L = limits
        self.vertices = {k: v for k, v in vertices.items() if _in_protocol(v, protocol)}
        self.fail_nodes = {i for i, m in enumerate(g.meta) if m.get("failure")}
        self.full = derive(g, roots)
        self.nofail = derive(g, roots, self.fail_nodes)
        self.must: set[tuple[str, str]] = set()
        self.may: set[tuple[str, str]] = set()
        self.never: set[str] = set()
        self.only_failures: set[str] = set()
        self.pre: dict[str, list] = {}
        self.notes: list[dict] = []

    def inst(self, vid: str) -> list[int]:
        return [n for n, _ in self.vertices[vid]["instances"]]

    def compute(self):
        vids = sorted(self.vertices)
        live = {}
        for v in vids:
            ins = self.inst(v)
            if not any(i in self.full for i in ins):
                self.never.add(v)
                continue
            if any(i in self.nofail for i in ins):
                live[v] = "nofail"
            else:
                live[v] = "full"
                self.only_failures.add(v)
        for p in vids:
            if p in self.never:
                continue
            pi = set(self.inst(p))
            d_nf = derive(self.g, self.roots, self.fail_nodes | pi)
            d_full = derive(self.g, self.roots, pi) if self.only_failures else None
            for q in live:
                if q == p:
                    continue
                base = self.nofail if live[q] == "nofail" else self.full
                dd = d_nf if live[q] == "nofail" else d_full
                qs = [i for i in self.inst(q) if i in base]
                if not qs:
                    continue
                lost = [i for i in qs if i not in dd]
                if not lost:
                    continue
                if len(lost) == len(qs):
                    self.must.add((p, q))
                else:
                    self.may.add((p, q))
        self.must = _reduce(self.must)
        self.may = _reduce(self.may | self.must) - self.must
        self._preconditions()

    # ------------------------------------------------------------------ preconditions
    def _preconditions(self):
        bdd = BDD(self.L.get("bdd_nodes", 200000))
        var_of: dict[str, int] = {}

        def var(name):
            if name not in var_of:
                var_of[name] = len(var_of)
            return bdd.var(var_of[name])
        inst_of = {}
        for v in self.vertices:
            for n in self.inst(v):
                inst_of.setdefault(n, []).append(v)
        use_guards = True
        try:
            f = self._fixpoint(bdd, var, inst_of, use_guards)
        except OverflowError:
            self.notes.append({"kind": "limit", "what": "bdd_nodes: preconditions computed without guards"})
            bdd = BDD(self.L.get("bdd_nodes", 200000) * 2)
            var_of.clear()
            try:
                f = self._fixpoint(bdd, var, inst_of, False)
            except OverflowError:
                self.notes.append({"kind": "limit", "what": "bdd_nodes: no preconditions"})
                return
        names = {i: n for n, i in var_of.items()}
        for v in self.vertices:
            if v in self.never:
                self.pre[v] = [["never"]]
                continue
            acc = 0
            for n in self.inst(v):
                acc = bdd.OR(acc, f.get(("pre", n), 1))
            own = {var_of[v]} if v in var_of else set()
            if own:
                acc = bdd.exists(acc, own)     # a clause an earlier instance of the vertex satisfies is a loop
            cl = bdd.cnf(acc)
            if cl is None:
                self.pre[v] = []
                self.notes.append({"kind": "limit", "what": f"the precondition of {v} is too large: shown as true"})
                continue
            self.pre[v] = [[("" if pos else "!") + names[x] for x, pos in c] for c in cl]

    def _fixpoint(self, bdd: BDD, var, inst_of, use_guards: bool) -> dict:
        g = self.g
        effects = _effects(g)
        val: dict = {}
        roots = set(self.roots)
        order = list(range(len(g.keys)))
        for i in roots:
            val[i] = 1

        def node_val(i):
            return val.get(i, 0)

        def compute(i):
            if i in roots:
                return 1
            cs = g.causes[i]
            if not cs:
                return 0
            if g.kind[i] == "and":
                r = 1
                for c in cs:
                    r = bdd.AND(r, node_val(c))
                    if r == 0:
                        break
            else:
                r = 0
                for c in cs:
                    r = bdd.OR(r, node_val(c))
            gl = g.meta[i].get("guard")
            if gl and use_guards:
                neg = gl.startswith("!")
                gv = var(gl.lstrip("!"))
                r = bdd.AND(r, bdd.NOT(gv) if neg else gv)
            return r
        pre: dict = {}
        q = deque(order)
        inq = set(order)
        steps = 0
        limit = self.L.get("fixpoint", 60) * len(order)
        while q:
            i = q.popleft()
            inq.discard(i)
            steps += 1
            if steps > limit:
                self.notes.append({"kind": "limit", "what": "fixpoint: the preconditions did not settle, left as true"})
                return {}
            r = compute(i)
            if i in inst_of:
                # the precondition of an instance: what its causes need; for later events the instance is a literal
                pre[("pre", i)] = r
                lit = 0
                for v in inst_of[i]:
                    lit = bdd.OR(lit, var(v))
                r = lit if r != 0 else 0
            if val.get(i, 0) != r:
                val[i] = r
                for y in effects[i]:
                    if y not in inq:
                        q.append(y)
                        inq.add(y)
        return pre

    # ------------------------------------------------------------------ a run
    def run(self, start: list[str] | None = None, target: list[str] | None = None) -> list[str]:
        """One order of the vertices in a run without failures that follows the must and may edges, ties broken by
        the place in the code; restricted to what lies between the start and target vertices when given."""
        vs = [v for v in self.vertices if v not in self.never and v not in self.only_failures]
        succ, pred = defaultdict(set), defaultdict(set)
        for a, b in self.must | self.may:
            if a in vs and b in vs:
                succ[a].add(b)
                pred[b].add(a)
        keep = set(vs)
        if start:
            s = {v for v in vs if any(fnmatch.fnmatchcase(v, p) for p in start)}
            keep &= _closure(s, succ) | s
        if target:
            t = {v for v in vs if any(fnmatch.fnmatchcase(v, p) for p in target)}
            keep &= _closure(t, pred) | t
        pos = {v: _pos(self.vertices[v]) for v in keep}
        indeg = {v: len(pred[v] & keep) for v in keep}
        out = []
        ready = sorted([v for v in keep if indeg[v] == 0], key=lambda v: pos[v])
        while ready:
            v = ready.pop(0)
            out.append(v)
            for w in sorted(succ[v] & keep):
                indeg[w] -= 1
                if indeg[w] == 0:
                    ready.append(w)
            ready.sort(key=lambda v: pos[v])
        rest = sorted(keep - set(out), key=lambda v: pos[v])      # on a cycle: by the code's order
        return out + rest


def _pos(v: dict):
    a = (v["instances"][0][1] or {}) if v["instances"] else {}
    return (a.get("file") or "", a.get("line") or 0, v["id"])


def _closure(s: set, succ) -> set:
    out, todo = set(), list(s)
    while todo:
        x = todo.pop()
        for y in succ[x]:
            if y not in out:
                out.add(y)
                todo.append(y)
    return out


def _reduce(edges: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Transitive reduction: drop a -> c when a -> b -> ... -> c."""
    succ = defaultdict(set)
    for a, b in edges:
        succ[a].add(b)
    out = set()
    for a, b in edges:
        others = succ[a] - {b}
        reach = _closure(others, succ) | others
        if b not in reach or a == b:
            out.add((a, b))
    return out


def _in_protocol(v: dict, protocol: dict | None) -> bool:
    if not protocol:
        return True
    kind = v["kind"]
    if kind == "keypoint":
        pats = protocol.get("keypoints", [])
        return any(fnmatch.fnmatchcase(v.get("name", ""), p) for p in pats)
    t = v.get("type", "")
    names = (t, t.rsplit("/", 1)[-1])
    if kind in ("propose", "apply"):
        pats = protocol.get("commands", [])
    else:
        pats = protocol.get("messages", [])
    return any(fnmatch.fnmatchcase(n, p) for p in pats for n in names)


def _simplify(clauses: set[frozenset]) -> list[frozenset]:
    """Unit propagation and subsumption: (a) and (!a or b) give (a) and (b)."""
    cs = set(clauses)
    changed = True
    while changed:
        changed = False
        units = {next(iter(c)) for c in cs if len(c) == 1}
        new = set()
        for c in cs:
            if len(c) > 1:
                if any(u in c for u in units):
                    changed = True
                    continue                      # satisfied by a unit
                d = frozenset(l for l in c if (l[0], not l[1]) not in units)
                if d != c:
                    changed = True
                new.add(d)
            else:
                new.add(c)
        cs = new
    return sorted(cs, key=lambda c: (len(c), sorted(c)))
