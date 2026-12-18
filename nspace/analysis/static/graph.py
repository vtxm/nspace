"""The causal graph of the static scenario engine (static.md, section 4): an edge a -> b means "a may cause b".

Nodes are events: a method context runs (mc), a future completes normally (ok) or fails (fail), a callback runs
(cb), a key point or a protocol call happens (kp), a branch condition holds (g), a message of a type is sent (sent),
handled (handle), a command is proposed (proposed) and applied (apply), an assumption holds (assume). OR nodes need
any cause, AND nodes all of them.

Inside a method the cause of an instruction is the latest ordering point that dominates it (a sync or handle point,
a send or a proposal once its call returns, the return of a direct call whose callee passes a point on every path),
then one guard node per branch condition it depends on, outermost first.
"""
from __future__ import annotations

from collections import defaultdict

from nspace.analysis.static.engine import Engine, Mc, Obj
from nspace.analysis.static.ir import head, label, short

ORDERING_KINDS = ("sync", "handle", "send", "request", "propose")


class Graph:
    def __init__(self):
        self.ids: dict[tuple, int] = {}
        self.keys: list[tuple] = []
        self.kind: list[str] = []           # or / and
        self.causes: list[list[int]] = []
        self.meta: list[dict] = []

    def n(self, key: tuple, kind: str = "or", **meta) -> int:
        i = self.ids.get(key)
        if i is None:
            i = self.ids[key] = len(self.keys)
            self.keys.append(key)
            self.kind.append(kind)
            self.causes.append([])
            self.meta.append(meta)
        elif meta:
            self.meta[i].update(meta)
        return i

    def cause(self, effect: int, cause: int | None):
        if cause is not None and cause not in self.causes[effect] and cause != effect:
            self.causes[effect].append(cause)

    def AND(self, key: tuple, causes: list[int | None], **meta) -> int | None:
        cs = [c for c in dict.fromkeys(causes) if c is not None]
        if not cs:
            return None
        if len(cs) == 1:
            return cs[0]
        i = self.n(("and",) + key, "and", **meta)
        for c in cs:
            self.cause(i, c)
        return i

    def OR(self, key: tuple, causes: list[int | None], **meta) -> int | None:
        cs = [c for c in dict.fromkeys(causes) if c is not None]
        if not cs:
            return None
        if len(cs) == 1:
            return cs[0]
        i = self.n(("or",) + key, "or", **meta)
        for c in cs:
            self.cause(i, c)
        return i

    def size(self) -> tuple[int, int]:
        return len(self.keys), sum(len(c) for c in self.causes)


class Builder:
    def __init__(self, eng: Engine):
        self.e = eng
        self.p = eng.p
        self.g = Graph()
        self.points: dict[tuple, int] = {}               # (mc, ix) -> the ordering point node at that instruction
        self.dom: dict[int, dict] = {}                   # mc -> {idom, preds, order}
        self.guards: dict[str, dict] = {}                # guard literal -> {label, method, line}
        self.vertices: dict[str, dict] = {}              # vertex id -> {kind, type, name, instances: [(node, anchor)]}
        self.site_nodes: dict[tuple, int] = {}           # (mc, ix) -> the site's key point node
        self.sites: list[tuple] = []
        self.calls_of: dict[tuple, list[int]] = defaultdict(list)
        self.passes: dict[int, bool] = {}
        self.roots: list[int] = []
        self._cb_nodes: dict = {}
        self._cb_bodies: dict = {}
        self._requests: list = []
        self._handle_sites: list = []

    # ------------------------------------------------------------------ helpers
    def mc_node(self, mc_id: int) -> int:
        mc = self.e.mcs[mc_id]
        return self.g.n(("mc", mc_id), method=mc.method.id, ctx=_ctx_text(self.e, mc))

    def ok(self, ob: Obj) -> int:
        return self.g.n(("ok", ob), what=f"{short(ob.ty)} completes", site=_site(self.e, ob))

    def fail(self, ob: Obj) -> int:
        return self.g.n(("fail", ob), failure=True, what=f"{short(ob.ty)} fails", site=_site(self.e, ob))

    def pts(self, node_id: int | None) -> set:
        return self.e.pts[node_id] if node_id is not None else set()

    def ins(self, mc: Mc, ix: tuple) -> dict:
        return mc.method.blocks[ix[0]].ins[ix[1]]

    def anchor(self, mc_id: int, ix: tuple | None) -> dict:
        mc = self.e.mcs[mc_id]
        m = mc.method
        line = None
        if ix is not None:
            line = self.ins(mc, ix).get("ln")
        if line is None and m.lines:
            line = m.lines[0]
        return {"method": m.id, "class": m.cls, "file": self.p.source_of(m.cls), "line": line,
                "context": _ctx_text(self.e, mc)}

    def vertex(self, vid: str, kind: str, node: int | None, anchor: dict | None, **meta):
        if node is None:
            return
        v = self.vertices.setdefault(vid, {"id": vid, "kind": kind, "instances": [], **meta})
        if all(x[0] != node for x in v["instances"]):
            v["instances"].append((node, anchor))

    # ------------------------------------------------------------------ dominators, ordering points, guards
    def cfg(self, mc: Mc) -> dict:
        d = self.dom.get(mc.id)
        if d is not None:
            return d
        m = mc.method
        live = set(mc.live)
        succ = {b: [s for s in m.blocks[b].succ + m.blocks[b].exc if s in live] for b in live}
        preds = defaultdict(list)
        for b, ss in succ.items():
            for s in ss:
                preds[s].append(b)
        entry = min(m.blocks)
        order, seen = [], set()

        def dfs(b):
            stack = [(b, iter(succ.get(b, [])))]
            seen.add(b)
            while stack:
                x, it = stack[-1]
                nxt = next(it, None)
                if nxt is None:
                    order.append(x)
                    stack.pop()
                elif nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, iter(succ.get(nxt, []))))
        if entry in live:
            dfs(entry)
        rpo = list(reversed(order))
        num = {b: i for i, b in enumerate(rpo)}
        idom = {entry: entry}
        changed = True
        while changed:
            changed = False
            for b in rpo[1:]:
                ps = [p for p in preds[b] if p in idom]
                if not ps:
                    continue
                new = ps[0]
                for p in ps[1:]:
                    a, c = p, new
                    while a != c:
                        while num[a] > num[c]:
                            a = idom[a]
                        while num[c] > num[a]:
                            c = idom[c]
                    new = a
                if idom.get(b) != new:
                    idom[b] = new
                    changed = True
        d = self.dom[mc.id] = {"idom": idom, "preds": preds, "succ": succ, "entry": entry}
        return d

    def dominates(self, d: dict, a: int, b: int) -> bool:
        idom = d["idom"]
        while True:
            if a == b:
                return True
            if b not in idom or idom[b] == b:
                return False
            b = idom[b]

    def guard_of(self, mc: Mc, bn: int, branch: dict, taken: bool) -> str | None:
        """The guard literal of a branch condition when it means something to a protocol (else None)."""
        G = self.e.r.guards
        m = mc.method
        why = None
        lab = None
        for u in branch["u"]:
            dd = mc.defs.get(u)
            if not dd:
                continue
            di = m.blocks[dd[0]].ins[dd[1]]
            if di["o"] == "get" and not di.get("s"):
                ref = di["u"][0] if di["u"] else None
                rp = self.e.pts[self.e.nid[("v", mc.id, ref)]] if ref and ("v", mc.id, ref) in self.e.nid else set()
                if G["attributes"] and any(o.kind == "pay" for o in rp):
                    why, lab = "attribute", label(di["f"])
                elif G["state"] and not m.static and ref == m.pvals[0] and di.get("ft") in ("Z", "I", "J", "?") or \
                        (G["state"] and not m.static and ref == m.pvals[0] and di.get("ft", "").startswith("java/util/concurrent/atomic")):
                    why, lab = "state", label(di["f"])
                if why:
                    break
                continue
            if di["o"] != "call":
                continue
            t = di["t"]
            h = head(t)
            recv = di["u"][0] if di["k"] != "static" and di["u"] else None
            rp = self.e.pts[self.e.nid[("v", mc.id, recv)]] if recv and ("v", mc.id, recv) in self.e.nid else set()
            if G["calls"] and G["calls"].fullmatch(h):
                why = "call"
            elif G["attributes"] and any(o.kind == "pay" for o in rp):
                why = "attribute"
            elif G["compare"] and (G["compare"].fullmatch(h.rsplit(".", 1)[0]) or
                                   any(G["compare"].fullmatch(s) for s in self.p.supers(h.rsplit(".", 1)[0]))):
                why = "compare"
            elif G["state"] and recv:
                rd = mc.defs.get(recv)
                if rd:
                    ri = m.blocks[rd[0]].ins[rd[1]]
                    if ri["o"] == "get" and not ri.get("s") and ri["f"].rsplit(".", 1)[0] == m.cls \
                            and ri.get("ft", "").split("/")[0] not in ("java", "javax", "") and ri.get("ft", "") in self.p.classes \
                            and not self.e.is_future_type(ri.get("ft", "")):
                        why = "state"
            if why:
                lab = label(t) + "()"
                break
        if not why:
            return None
        op = branch.get("op", "")
        zero = any(mc.known.get(u) == 0 and u in m.consts for u in branch["u"])
        if zero:          # if (call()) ...: the result compared with 0
            holds = taken if op == "ne" else not taken
        else:             # two values compared: a == b holds
            holds = taken if op == "eq" else not taken
            lab = lab + (" == …" if op in ("eq", "ne") else f" {op} …")
        lit = f"{lab}@{label(m.id)}:{branch.get('ln', '?')}"
        self.guards.setdefault(lit, {"id": lit, "label": lab, "kind": why, "method": m.id, "file": self.p.source_of(m.cls),
                                     "line": branch.get("ln")})
        return ("" if holds else "!") + lit

    def src(self, mc: Mc, ix: tuple) -> int:
        """The cause of the instruction at ix: the latest ordering point that dominates it, then its guards."""
        d = self.cfg(mc)
        bn, i = ix
        point = None
        for j in range(i - 1, -1, -1):
            if (mc.id, (bn, j)) in self.points:
                point = self.points[(mc.id, (bn, j))]
                pblock = bn
                break
        b = bn
        if point is None:
            idom = d["idom"]
            while b in idom and idom[b] != b and point is None:
                b = idom[b]
                for j in sorted(mc.live.get(b, []), reverse=True):
                    if (mc.id, (b, j)) in self.points:
                        point = self.points[(mc.id, (b, j))]
                        break
            pblock = b if point is not None else d["entry"]
        node = point if point is not None else self.mc_node(mc.id)
        # guards between the point and the instruction: branch edges (x -> s) where s dominates the instruction's block
        gs = []
        x = bn
        idom = d["idom"]
        limit = self.e.L["guard_walk"]
        while x in idom and idom[x] != x and x != pblock:
            px = idom[x]
            br = mc.method.blocks[px].ins[-1] if mc.method.blocks[px].ins else None
            if br and br["o"] == "if" and "t" in br and len(d["succ"].get(px, [])) > 1:
                for s in d["succ"][px]:
                    if self.dominates(d, s, bn) and len(d["preds"][s]) == 1:
                        lit = self.guard_of(mc, px, br, s == br["t"])
                        if lit:
                            gs.append((px, lit))
                        break
            x = px
        for px, lit in reversed(gs[-limit:] if limit else []):
            gnode = self.g.n(("g", mc.id, px, lit, node), "and", guard=lit)
            self.g.cause(gnode, node)
            node = gnode
        return node

    # ------------------------------------------------------------------ build
    def build(self):
        e, g = self.e, self.g
        # sites first: their key point nodes are ordering points
        for f in e.facts:
            if f[0] == "site":
                _, mcid, ix, rule, names, payload, fut, result = f
                self.sites.append(f)
                nm = rule.get("name") or {}
                text = nm.get("text")
                node = g.n(("kp", mcid, ix), kind=rule["kind"], rule=rule["id"], text=text)
                self.site_nodes[(mcid, ix)] = node
                if rule["kind"] in ORDERING_KINDS:
                    self.points[(mcid, ix)] = node
            elif f[0] == "call":
                self.calls_of[(f[1], f[2])].append(f[3])
        self._passes()
        for (mcid, ix), callees in self.calls_of.items():
            if (mcid, ix) in self.points:
                continue
            mc = e.mcs[mcid]
            ins = self.ins(mc, ix)
            if ins.get("k") in ("static", "special") and len(callees) == 1 and self.passes.get(callees[0]):
                self.points[(mcid, ix)] = g.n(("after", mcid, ix), "and", what="after the call")
        # the after-call points need their causes: the call's source and the callee's return
        for (mcid, ix), node in list(self.points.items()):
            if self.g.keys[node][0] == "after":
                cm = self.calls_of[(mcid, ix)][0]
                g.cause(node, self.src(e.mcs[mcid], ix))
                g.cause(node, self.ret(cm))
        for f in e.facts:
            getattr(self, "f_" + f[0])(*f[1:])
        self._messages()
        self._roots()

    def ret(self, mc_id: int) -> int:
        """The method context returns: any of its return instructions."""
        r = self.g.n(("ret", mc_id), what="returns")
        if not self.g.causes[r]:
            mc = self.e.mcs[mc_id]
            for bn, idx in mc.live.items():
                for i in idx:
                    if mc.method.blocks[bn].ins[i]["o"] == "ret":
                        self.g.cause(r, self.src(mc, (bn, i)))
            if not self.g.causes[r]:
                self.g.cause(r, self.mc_node(mc_id))
        return r

    def _passes(self):
        """Method contexts that pass an ordering point on every path to their return (a fixpoint over callees)."""
        e = self.e
        changed = True
        rounds = 0
        while changed and rounds < 20:
            changed = False
            rounds += 1
            for mc in e.mcs:
                if self.passes.get(mc.id) or not mc.live:
                    continue
                d = self.cfg(mc)

                def is_point(bn, i, mc=mc):
                    if (mc.id, (bn, i)) in self.points and self.g.keys[self.points[(mc.id, (bn, i))]][0] == "kp":
                        return True
                    cs = self.calls_of.get((mc.id, (bn, i)))
                    ins = mc.method.blocks[bn].ins[i]
                    return bool(cs) and ins.get("k") in ("static", "special") and len(cs) == 1 and self.passes.get(cs[0], False)
                todo, seen, escapes = [d["entry"]], set(), False
                while todo and not escapes:
                    bn = todo.pop()
                    if bn in seen:
                        continue
                    seen.add(bn)
                    stop = False
                    for i in mc.live.get(bn, []):
                        if is_point(bn, i):
                            stop = True
                            break
                        if mc.method.blocks[bn].ins[i]["o"] == "ret":
                            escapes = True
                            break
                    if not stop and not escapes:
                        todo.extend(mc.method.blocks[bn].succ)
                if not escapes and seen:
                    self.passes[mc.id] = True
                    changed = True

    # ------------------------------------------------------------------ facts
    def f_call(self, mcid, ix, callee):
        e, g = self.e, self.g
        caller, cm = e.mcs[mcid], e.mcs[callee]
        src = self.src(caller, ix)
        pay = cm.get("pay")
        if pay and caller.get("pay") != pay and cm.entry_kind not in ("handler", "apply"):
            src = g.AND(("callpay", mcid, ix, callee), [src, g.n(("sentany", pay), what=f"{short(pay)} is sent")])
        g.cause(self.mc_node(callee), src)

    def f_fn(self, mcid, ix, ob: Obj, body, why):
        e, g = self.e, self.g
        if why in ("handler", "listener", "periodic", "callback", "task", "async"):
            return                       # their trigger is set by their own facts
        created = None
        if isinstance(ob.site[0], int):
            created = self.src(e.mcs[ob.site[0]], ob.site[1])
        called = self.src(e.mcs[mcid], ix) if mcid >= 0 else None
        g.cause(self.mc_node(body), g.AND(("fn", mcid, ix, body, ob), [created, called]))

    def _created(self, ob: Obj):
        return self.src(self.e.mcs[ob.site[0]], ob.site[1]) if isinstance(ob.site[0], int) else None

    def f_task(self, mcid, ix, ob, body, kind, periodic, rule_id):
        if body is None:
            return
        g = self.g
        if periodic:
            r = g.n(("root", kind, body.id), what=f"{'listener' if kind == 'listener' else 'periodic task'} {label(body.method.id)}")
            self.roots.append(r)
            g.cause(self.mc_node(body.id), r)
            body.entry_kind = "periodic"
        else:
            g.cause(self.mc_node(body.id), g.AND(("task", mcid, ix, body.id, ob), [self._created(ob), self.src(self.e.mcs[mcid], ix)]))

    def f_assumed(self, aid, ob):
        r = self.g.n(("assume", aid), what=f"assumption {aid}")
        self.roots.append(r)
        self.g.cause(self.ok(ob), r)

    def f_completing(self, mcid, ix, ob, aid):
        s = self.src(self.e.mcs[mcid], ix)
        self.g.cause(self.ok(ob), s)
        self.g.cause(self.fail(ob), s)

    def f_opaque_future(self, mcid, ix, ob, target):
        self.e.report("opaque_future", f"the future of {label(target)} comes from code that is not analyzed: it never "
                      "completes unless an assumption (completing) says so", self.e.mcs[mcid].method.id,
                      line=self.ins(self.e.mcs[mcid], ix).get("ln"), call=target)

    def f_complete(self, mcid, ix, recv, op, target):
        mc = self.e.mcs[mcid]
        s = self.src(mc, ix)
        for ob in self.pts(recv):
            if ob.kind != "fut":
                continue
            if op == "complete":
                self.g.cause(self.ok(ob), s)
            elif op == "fail":
                self.g.cause(self.fail(ob), s)
            else:          # a timeout: any time after the call
                self.g.cause(self.fail(ob), s)
                if "complete" in head(target).rsplit(".", 1)[-1]:
                    self.g.cause(self.ok(ob), s)

    def f_completed(self, mcid, ix, ob, op):
        if ob is None:
            return
        s = self.src(self.e.mcs[mcid], ix)
        self.g.cause(self.ok(ob) if op == "completed" else self.fail(ob), s)

    def _all_any(self, which, mcid, ix, elems, result):
        if result is None:
            return
        fs = [o for o in self.e.pts[elems] if o.kind == "fut"]
        if not fs:
            self.g.cause(self.ok(result), self.src(self.e.mcs[mcid], ix))
            return
        if which == "all":
            self.g.cause(self.ok(result), self.g.AND(("all", mcid, ix), [self.ok(o) for o in fs]))
        else:
            for o in fs:
                self.g.cause(self.ok(result), self.ok(o))
        for o in fs:
            self.g.cause(self.fail(result), self.fail(o))

    def f_all(self, mcid, ix, elems, result):
        self._all_any("all", mcid, ix, elems, result)

    def f_any(self, mcid, ix, elems, result):
        self._all_any("any", mcid, ix, elems, result)

    def f_async(self, mcid, ix, ob, body, result, periodic, recv):
        g = self.g
        if body is None:
            return
        if periodic:
            r = g.n(("root", "periodic", body), what=f"periodic task {label(self.e.mcs[body].method.id)}")
            self.roots.append(r)
            g.cause(self.mc_node(body), r)
        else:
            g.cause(self.mc_node(body), g.AND(("async", mcid, ix, body), [self._created(ob), self.src(self.e.mcs[mcid], ix)]))
        targets = [result] if result is not None else [o for o in self.pts(recv) if o.kind == "fut"]
        for r in targets:
            g.cause(self.ok(r), self.ret(body))
            g.cause(self.fail(r), self.mc_node(body))

    def f_callback(self, mcid, ix, recv, other, result, on, rk, op):
        g, e = self.g, self.e
        mc = e.mcs[mcid]
        fs = [o for o in self.pts(recv) if o.kind == "fut"]
        if op == "either":
            fs += [o for o in self.pts(other) if o.kind == "fut"]
        waits = []
        for o in fs:
            if on in ("normal", "any"):
                waits.append(self.ok(o))
            if on in ("failure", "any"):
                waits.append(self.fail(o))
        awaited = g.OR(("await", mcid, ix), waits, what="the future completes")
        parts = [self.src(mc, ix), awaited]
        if other is not None and op == "callback":
            parts.append(g.OR(("other", mcid, ix), [self.ok(o) for o in self.pts(other) if o.kind == "fut"]))
        if awaited is None:
            return              # nothing it waits for ever completes
        cb = g.n(("cb", mcid, ix), "and", what=f"callback {label(self.ins(mc, ix)['t'])}")
        for c in parts:
            g.cause(cb, c)
        self._cb_nodes[(mcid, ix)] = cb
        if result is None:
            return
        if rk == "value":
            g.cause(self.ok(result), self._cb_ret(mcid, ix, cb))
            g.cause(self.fail(result), cb)
        elif rk == "same":
            for o in fs:
                g.cause(self.ok(result), g.AND(("same", mcid, ix, o), [cb, self.ok(o)]))
                g.cause(self.fail(result), g.AND(("samef", mcid, ix, o), [cb, self.fail(o)]))
            g.cause(self.fail(result), cb)
        elif rk == "compose":
            ret = self.e.nid.get(("cbret", mcid, ix))
            for o in (x for x in self.pts(ret) if x.kind == "fut"):
                g.cause(self.ok(result), g.AND(("comp", mcid, ix, o), [self._cb_ret(mcid, ix, cb), self.ok(o)]))
                g.cause(self.fail(result), g.AND(("compf", mcid, ix, o), [cb, self.fail(o)]))
            g.cause(self.fail(result), cb)
        # what the callback does not wait for passes over it
        for o in fs:
            if on == "normal":
                g.cause(self.fail(result), self.fail(o))
            elif on == "failure":
                g.cause(self.ok(result), self.ok(o))

    def _cb_ret(self, mcid, ix, cb):
        bodies = self._cb_bodies.get((mcid, ix), [])
        if not bodies:
            return cb
        return self.g.OR(("cbr", mcid, ix), [self.g.AND(("cbrun", mcid, ix, b), [cb, self.ret(b)]) for b in bodies])

    def f_cbbody(self, mcid, ix, body, fl):
        self._cb_bodies.setdefault((mcid, ix), []).append(body)
        cb = self.g.ids.get(("cb", mcid, ix))
        if cb is None:
            # the callback node comes with its fact; facts are in order: a body fact may come first
            cb = self.g.n(("cb", mcid, ix), "and")
        self.g.cause(self.mc_node(body), cb)

    def f_site(self, mcid, ix, rule, names, payload, fut, result):
        e, g = self.e, self.g
        mc = e.mcs[mcid]
        kind = rule["kind"]
        node = self.site_nodes[(mcid, ix)]
        s = self.src(mc, ix)
        anchor = self.anchor(mcid, ix)
        nm = rule.get("name") or {}
        point_names = [o.ty for o in self.pts(names) if o.kind == "str"] if names is not None else []
        if nm.get("text"):
            point_names = [nm["text"]]
        if kind == "meta":
            fs = [o for o in self.pts(fut) if o.kind == "fut"]
            g.cause(node, s)
            w = g.OR(("meta", mcid, ix), [self.ok(o) for o in fs])
            if w is None:
                e.report("never", f"the meta point at {label(mc.method.id)} follows no future that completes", mc.method.id,
                         line=anchor["line"])
                return
            node2 = g.n(("kpm", mcid, ix), "and", kind="meta", rule=rule["id"])
            g.cause(node2, s)
            g.cause(node2, w)
            node = node2
        elif kind == "handle":
            g.cause(node, s)
        else:
            g.cause(node, s)
        types = sorted({o.ty for o in self.pts(payload) if o.kind == "pay"}) if payload is not None else []
        for nmx in point_names:
            self.vertex(f"kp:{nmx}", "keypoint", node, anchor, name=nmx, site=rule["id"])
        if kind in ("send", "request"):
            for t in types:
                for via in sorted({o.via for o in self.pts(payload) if o.kind == "pay" and o.ty == t}):
                    sent = g.n(("sent", t, via), what=f"{short(t)} is sent" + (f" while {short(via)} is handled" if via else ""))
                    g.cause(sent, node)
                    g.cause(g.n(("sentany", t), what=f"{short(t)} is sent"), sent)
                self.vertex(f"{kind}:{short(t)}", kind, node, anchor, type=t)
            if kind == "request" and result is not None:
                resp = []
                for t in types:
                    rep = g.n(("replyin", t), what=f"a reply to {short(t)}")
                    r = g.n(("resp", mcid, ix, t), "and", what=f"the response to {short(t)}")
                    g.cause(r, node)
                    g.cause(r, rep)
                    resp.append(r)
                    self.vertex(f"response:{short(t)}", "response", r, anchor, type=t)
                    self._requests.append((t, rep))
                for r in resp:
                    g.cause(self.ok(result), r)
                g.cause(self.fail(result), node)
        if result is not None and kind not in ("request", "propose"):     # "completes": its future follows the point
            g.cause(self.ok(result), node)
            g.cause(self.fail(result), node)
        if kind == "propose":
            for t in types:
                prop = g.n(("proposed", t), what=f"{short(t)} is proposed")
                g.cause(prop, node)
                self.vertex(f"propose:{short(t)}", "propose", node, anchor, type=t)
                ap = g.n(("apply", t), what=f"{short(t)} is applied")
                g.cause(ap, prop)
                if result is not None:
                    g.cause(self.ok(result), g.AND(("presult", mcid, ix, t), [node, ap]))
            if result is not None:
                g.cause(self.fail(result), node)
        elif kind == "reply":
            for t in types:            # a reply is a message too: whatever its type reaches runs after it
                g.cause(g.n(("sentany", t), what=f"{short(t)} is sent"), node)
            pay = mc.get("pay")
            if pay:
                g.cause(g.n(("replyin", pay), what=f"a reply to {short(pay)}"), node)
                self.vertex(f"reply:{short(pay)}", "reply", node, anchor, type=pay, **({"message": types[0]} if len(types) == 1 else {}))
        elif kind == "handle":
            pay = mc.get("pay")
            if pay:
                self._handle_sites.append((pay, mcid, ix, node, anchor))

    @staticmethod
    def _acts(mc) -> bool:
        """Some code of the context does something past its checks: a call, a write, an object made."""
        bl = mc.method.blocks
        return any(bl[bn].ins[i]["o"] in ("call", "put", "astore", "new", "newarr", "lambda", "throw")
                   for bn, alive in mc.live.items() if bn in bl for i in alive)

    def _messages(self):
        """Handlers run when a message of their type is sent; the handling of a message is split per the context
        it was sent in (via); requests without a reply point are answered when their handler runs."""
        e, g = self.e, self.g
        sent_vias = defaultdict(set)
        for k in g.keys:
            if k[0] == "sent":
                sent_vias[k[1]].add(k[2])
        for t, mcs in e.handler_mcs.items():
            any_sent = g.n(("sentany", t), what=f"{short(t)} is sent")
            has_site = any(p == t for p, *_ in self._handle_sites)
            for hid in sorted(mcs):
                if not self._acts(e.mcs[hid]):
                    continue        # a handler of the message's group that turns this type away (an instanceof check)
                hn = self.mc_node(hid)
                vias = sorted(sent_vias.get(t, []))
                if has_site or not vias:
                    g.cause(hn, any_sent)
                    continue
                for via in vias:      # the handler runs because the message is handled: what it does follows the step
                    h = g.n(("handle", t, via, hid), what=f"{short(t)} is handled")
                    g.cause(h, g.n(("sent", t, via)))
                    g.cause(hn, h)
                    self.vertex(f"handle:{short(t)}", "handle", h, self.anchor(hid, None), type=t)
                    g.cause(g.n(("handled", t), what=f"{short(t)} is handled"), h)
        for t, mcid, ix, node, anchor in self._handle_sites:
            for via in sorted(sent_vias.get(t, [])):
                h = g.n(("handle", t, via, mcid, ix), "and", what=f"{short(t)} is handled")
                g.cause(h, node)
                g.cause(h, g.n(("sent", t, via)))
                self.vertex(f"handle:{short(t)}", "handle", h, anchor, type=t)
                g.cause(g.n(("handled", t), what=f"{short(t)} is handled"), h)
        for t, rep in self._requests:
            if not g.causes[rep]:
                hd = g.ids.get(("handled", t))
                if hd is not None:
                    g.cause(rep, hd)
                else:
                    e.report("never", f"a request {short(t)} gets no response: no handler and no reply point for it", t)
        for c, mcs in e.apply_mcs.items():
            ap = g.n(("apply", c), what=f"{short(c)} is applied")
            for aid in sorted(mcs):
                g.cause(self.mc_node(aid), ap)
                self.vertex(f"apply:{short(c)}", "apply", ap, self.anchor(aid, None), type=c)

    def _roots(self):
        """Method contexts nothing causes and that no message or command enters are roots; so are periodic tasks,
        listeners and assumptions."""
        g = self.g
        caused = {mc.method.id for mc in self.e.mcs if g.causes[self.mc_node(mc.id)] and not mc.get("init")}
        for mc in self.e.mcs:
            n = self.mc_node(mc.id)
            if g.causes[n] or mc.entry_kind in ("handler", "apply", "init") or mc.ctx or mc.method.id in caused:
                continue        # a method called in some context is not called from outside in another
            r = g.n(("root", "mc", mc.id), what=f"{label(mc.method.id)} is called from outside")
            g.cause(n, r)
            self.roots.append(r)


def _site(e: Engine, ob: Obj) -> str:
    if isinstance(ob.site[0], int):
        mc = e.mcs[ob.site[0]]
        ln = mc.method.blocks[ob.site[1][0]].ins[ob.site[1][1]].get("ln")
        return f"{label(mc.method.id)}:{ln}"
    return str(ob.site[-1])


def _ctx_text(e: Engine, mc: Mc) -> str:
    parts = []
    for k, v in mc.ctx:
        if k == "pay":
            parts.append(f"payload {short(v)}")
        elif k == "via":
            parts.append(f"while {short(v)} is handled")
        elif k == "fn":
            parts.append(f"function {short(v[1].impl and label(v[1].impl) or v[1].ty)}")
        elif k == "at":
            parts.append(f"called at {label(e.mcs[v[0]].method.id)}")
        elif k == "in":
            parts.append(f"made in {label(e.mcs[v].method.id)}")
        elif k == "fail":
            parts.append("failed" if v[1] else "completed normally")
    return ", ".join(parts)
