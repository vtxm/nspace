"""The points-to analysis of the static scenario engine: which futures, functions, messages and containers flow
where, in which method contexts; it records the facts the causal graph (graph.py) is built from.

Abstract objects: futures (fut), functions (fn: lambdas and objects of functional / handler classes), payloads
(pay: messages and commands), containers and arrays (box), class literals (cls) and string constants (str). Other
objects are not tracked: calls on them are bound by the class hierarchy (up to max_targets implementations).

Contexts (a method in a context is an Mc):
  pay   a method whose parameter gets a payload runs once per payload type; the context goes on along its calls
  via   a payload made while a message is handled remembers that message (sends of different handlings stay apart)
  fn    a method that takes a function runs once per function object (up to max_ctx_depth of them)
  in    a lambda body runs in the context of the method context that made it
  at    a helper (a small method taking or returning a future or a function, or one passing a key point name it got
        as a parameter) runs once per call site, up to max_ctx_depth
  fail  the body of a callback on any completion runs twice: failure parameter null (false) and not null (true)
Dead code per context: branches decided by constants, null checks of known values, the gate calls of key points,
instanceof / casts of the context's payload, the failure parameter.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from nspace.analysis.static.ir import Method, Program, head, nargs, param_types, split

DEFAULT_LIMITS = {"max_targets": 8, "max_ctx_depth": 3, "max_helper_size": 60, "seeding_rounds": 8, "guard_walk": 4,
                  "fixpoint": 60, "bdd_nodes": 200000, "max_mcs": 60000}
SAM_NAMES = ("run", "call", "apply", "accept", "get", "test", "compare", "handle", "onMessage", "onReceived", "execute",
             "invoke", "notify", "onEvent", "process")


@dataclass(frozen=True)
class Obj:
    kind: str           # fut fn pay box cls str
    ty: str             # class (pay, fn class, cls literal), lambda interface, string value
    site: tuple         # (mc, ix) of the allocation, or a label
    impl: str = ""      # fn: the lambda's method (empty: an object of class ty)
    via: str = ""       # pay: the message being handled where it was made


@dataclass
class Mc:
    id: int
    method: Method
    ctx: tuple          # sorted ((key, value), ...)
    live: dict = field(default_factory=dict)     # block -> [instruction indexes alive]
    defs: dict = field(default_factory=dict)     # value -> (block, index)
    known: dict = field(default_factory=dict)    # value -> constant known in this context
    entry_kind: str = ""                         # handler / apply / root / periodic / listener ("" : called)

    def get(self, k, d=None):
        for kk, v in self.ctx:
            if kk == k:
                return v
        return d


class Rules:
    """A resolved semantics set compiled for matching call targets."""

    def __init__(self, sem: dict):
        self.sem = sem
        self._desc_cache: dict = {}
        an = sem.get("analyze") or {}
        self.limits = {**DEFAULT_LIMITS, **{k: v for k, v in an.items() if k in DEFAULT_LIMITS}}
        c = lambda pats: re.compile("|".join(f"(?:{p})" for p in pats)) if pats else None  # noqa: E731
        self.ignore = c(an.get("ignore", []))
        self.opaque = c(an.get("opaque", []))
        self.functional = c(an.get("functional", []))
        fut = sem.get("futures") or {}
        self.future_types = c(fut.get("types", []))
        self.msg_types = c((sem.get("messages") or {}).get("types", []))
        self.cmd_types = c((sem.get("commands") or {}).get("types", []))
        g = sem.get("guards") or {}
        self.guards = {"attributes": g.get("attributes", True), "state": g.get("state", True),
                       "compare": c(g.get("compare", [])), "calls": c(g.get("calls", []))}
        self.call_rules: list[tuple[re.Pattern, str, dict]] = []
        for s in sem.get("sites", []):
            self.call_rules.append((re.compile(s["call"]), "site", s))
        for a in sem.get("assumptions", []):
            if a.get("call"):
                self.call_rules.append((re.compile(a["call"]), "assume", a))
        for h in (sem.get("messages") or {}).get("handlers", []):
            if h.get("register"):
                self.call_rules.append((re.compile(h["register"]), "register", h))
        for o in fut.get("ops", []):
            self.call_rules.append((re.compile(o["call"]), "future", o))
        for t in sem.get("tasks", []):
            self.call_rules.append((re.compile(t["call"]), "task", t))
        for t in sem.get("listeners", []):
            self.call_rules.append((re.compile(t["call"]), "listener", t))
        for t in sem.get("containers", []):
            self.call_rules.append((re.compile(t["call"]), "container", t))
        self.gates = c([s["gate"] for s in sem.get("sites", []) if s.get("gate")])
        self.handler_methods = [(re.compile(h["method"]), h) for h in (sem.get("messages") or {}).get("handlers", []) if h.get("method")]
        self.apply_methods = [(re.compile(a["method"]), a) for a in (sem.get("commands") or {}).get("apply", [])]
        self.completed_fields = [(re.compile(a["field"]), a) for a in sem.get("assumptions", []) if a["kind"] == "completed"]
        self._cache: dict[str, tuple] = {}

    ARG_KEYS = ("fn", "other", "array", "value", "payload", "supplier", "type", "handler", "task", "listener", "command",
                "receiver", "failure_param", "on")

    def for_desc(self, rule: dict | None, target: str) -> dict | None:
        """The rule with its arguments given by type ({"type": pattern}) turned into indexes of this overload; None:
        this overload has no such parameter."""
        if not rule or not any(isinstance(rule.get(k), dict) for k in self.ARG_KEYS) and not \
                isinstance((rule.get("name") or {}).get("arg"), dict):
            return rule
        key = (id(rule), target)
        if key in self._desc_cache:
            return self._desc_cache[key]
        pts = param_types(split(target)[2])

        def idx(spec):
            pat = re.compile(spec["type"])
            return next((i for i, t in enumerate(pts) if pat.fullmatch(t)), None)
        out = dict(rule)
        for k in self.ARG_KEYS:
            if isinstance(rule.get(k), dict):
                out[k] = idx(rule[k])
                if out[k] is None:
                    out = None
                    break
        if out is not None and isinstance((rule.get("name") or {}).get("arg"), dict):
            i = idx(rule["name"]["arg"])
            out = None if i is None else {**out, "name": {**rule["name"], "arg": i}}
        self._desc_cache[key] = out
        return out

    def of_call(self, target: str):
        h = head(target)
        r = self._cache.get(h)
        if r is None:
            r = None
            if self.ignore and self.ignore.fullmatch(h):
                r = ("ignore", None)
            else:
                for pat, kind, rule in self.call_rules:
                    if pat.fullmatch(h):
                        r = (kind, rule)
                        break
            self._cache[h] = r
        return r


class Engine:
    def __init__(self, prog: Program, sem: dict, log=lambda s: None):
        self.p = prog
        self.r = Rules(sem)
        self._rule_cache: dict = {}
        self._assumed_seen: set = set()
        self.L = self.r.limits
        self.log = log
        # pointer nodes
        self.nid: dict[tuple, int] = {}
        self.nkey: list[tuple] = []
        self.pts: list[set] = []
        self.succ: list[list] = []          # (target node, filter fn | None)
        self.listeners: list[list] = []
        self.work: list[tuple[int, Obj]] = []
        # contexts
        self.mcs: list[Mc] = []
        self.mc_of: dict[tuple, int] = {}
        self.queue: list[int] = []
        self.bound: set[tuple] = set()
        self.pending: dict[tuple, tuple] = {}         # calls waiting for a payload / function argument
        # facts for the graph
        self.facts: list[tuple] = []
        self.incomplete: list[dict] = []
        self._inc_seen: set = set()
        self.objs_fut_opaque: list[tuple] = []
        self.handlers: list[tuple] = []        # (rule, fn node | None, type node | None, mc, ix)
        self.handler_mcs: dict[str, set[int]] = defaultdict(set)    # payload type -> handler entry Mcs
        self.apply_mcs: dict[str, set[int]] = defaultdict(set)
        self.sent_types: set[str] = set()
        self.proposed_types: set[str] = set()
        self.used_assumptions: set[str] = set()
        self._functional_cache: dict[str, bool] = {}
        self._payload_cache: dict[str, bool] = {}
        self._mm_cache: dict[str, list] = {}
        self.reg_handlers: list[tuple] = []         # (fn obj, key type | None, rule, mc id, ix)
        self._payload_classes = self._payload_types()
        self._helpers = self._find_helpers()

    # ------------------------------------------------------------------ reporting
    def report(self, kind: str, what: str, where: str = "", **kw):
        k = (kind, what, where)
        if k in self._inc_seen:
            return
        self._inc_seen.add(k)
        self.incomplete.append({"kind": kind, "what": what, "where": where, **kw})

    # ------------------------------------------------------------------ pointer graph
    def node(self, key: tuple) -> int:
        n = self.nid.get(key)
        if n is None:
            n = self.nid[key] = len(self.nkey)
            self.nkey.append(key)
            self.pts.append(set())
            self.succ.append([])
            self.listeners.append([])
        return n

    def v(self, mc: Mc, val: int) -> int:
        return self.node(("v", mc.id, val))

    def add(self, n: int, o: Obj):
        if o not in self.pts[n]:
            self.pts[n].add(o)
            self.work.append((n, o))

    def edge(self, a: int, b: int, flt=None):
        e = (b, flt)
        if e in self.succ[a]:
            return
        self.succ[a].append(e)
        for o in list(self.pts[a]):
            if flt is None or flt(o):
                self.add(b, o)

    def listen(self, n: int, fn):
        self.listeners[n].append(fn)
        for o in list(self.pts[n]):
            fn(o)

    def solve(self):
        while self.work or self.queue:
            while self.work:
                n, o = self.work.pop()
                for b, flt in self.succ[n]:
                    if flt is None or flt(o):
                        self.add(b, o)
                for fn in list(self.listeners[n]):
                    fn(o)
            if self.queue:
                self.analyze(self.mcs[self.queue.pop()])

    # ------------------------------------------------------------------ classification of types
    def _payload_types(self) -> set[str]:
        """Classes whose objects are payloads: messages.types / commands.types, and the subtypes of the declared
        payload parameter of every send, request, propose site and proposing assumption."""
        roots = []
        for s in self.r.sem.get("sites", []):
            if s.get("payload") is not None:
                roots.append(("site", s["call"], s["payload"]))
        for a in self.r.sem.get("assumptions", []):
            if a["kind"] == "proposing" and a.get("command") is not None:
                roots.append(("site", a["call"], a["command"]))
        declared = set()
        pats = [(re.compile(c), i) for _, c, i in roots]
        r = self.r
        if pats:
            for m in self.p.methods.values():
                for b in m.blocks.values():
                    for ins in b.ins:
                        if ins["o"] != "call":
                            continue
                        h = head(ins["t"])
                        for pat, i in pats:
                            if pat.fullmatch(h):
                                if isinstance(i, dict):
                                    i = (r.for_desc({"payload": i}, ins["t"]) or {}).get("payload")
                                    if i is None:
                                        continue
                                t = _param_type(ins["t"], i)
                                if t and t != "java/lang/Object":
                                    declared.add(t)
        self._payload_decl = declared
        out = set()
        for name, k in self.p.classes.items():
            if (self.r.msg_types and self.r.msg_types.fullmatch(name)) or (self.r.cmd_types and self.r.cmd_types.fullmatch(name)):
                out.add(name)
            elif any(self.p.is_sub(name, d) for d in declared):
                out.add(name)
        return out

    def is_payload(self, ty: str) -> bool:
        return ty in self._payload_classes

    def is_future_type(self, ty: str) -> bool:
        return bool(self.r.future_types and (self.r.future_types.fullmatch(ty) or
                                             any(self.r.future_types.fullmatch(s) for s in self.p.supers(ty)[1:])))

    def is_functional(self, ty: str) -> bool:
        """An interface whose objects are functions: from the set's 'functional', or one abstract method; also
        the handler interfaces of messages.handlers methods."""
        r = self._functional_cache.get(ty)
        if r is None:
            k = self.p.classes.get(ty)
            r = bool(self.r.functional and self.r.functional.fullmatch(ty))
            if not r and k and "interface" in k.flags:
                r = len(self.p.abstract_methods(ty)) == 1
            self._functional_cache[ty] = r
        return r

    def functional_class(self, cls: str) -> bool:
        return any(self.is_functional(s) for s in self.p.supers(cls)[1:])

    def _find_helpers(self) -> set[str]:
        """Methods run once per call site: they pass a key point name they get as a parameter (transitively), or
        they are small and take or return a future or a function."""
        out = set()
        site_pats = [(re.compile(s["call"]), s["name"]["arg"]) for s in self.r.sem.get("sites", [])
                     if isinstance(s.get("name"), dict) and s["name"].get("arg") is not None]
        if site_pats:
            changed = True
            while changed:
                changed = False
                for m in self.p.methods.values():
                    if m.id in out or not m.has_code:
                        continue
                    params = set(m.pvals)
                    for b in m.blocks.values():
                        for ins in b.ins:
                            if ins["o"] != "call":
                                continue
                            h = head(ins["t"])
                            args = _args(ins)
                            hit = any(p.fullmatch(h) and 0 <= a < len(args) and args[a] in params for p, a in site_pats)
                            if not hit and ins["t"] in out:
                                hit = any(u in params for u in ins["u"])
                            if hit:
                                out.add(m.id)
                                changed = True
                                break
                        if m.id in out:
                            break
        lim = self.L["max_helper_size"]
        for m in self.p.methods.values():
            if not m.has_code or m.id in out:
                continue
            size = sum(len(b.ins) for b in m.blocks.values())
            if size > lim:
                continue
            types = list(m.ptypes[(0 if m.static else 1):]) + [_ret_type(m.desc)]
            if any(t and (self.is_future_type(t) or self.is_functional(t)) for t in types):
                out.add(m.id)
        return out

    # ------------------------------------------------------------------ method contexts
    def mc(self, method: Method, ctx: tuple, entry_kind: str = "") -> Mc:
        key = (method.id, ctx)
        i = self.mc_of.get(key)
        if i is None:
            if len(self.mcs) >= self.L["max_mcs"]:
                self.report("limit", "max_mcs: too many method contexts, the rest merged into the shared one", method.id)
                return self.mc(method, (), entry_kind) if ctx else None
            i = self.mc_of[key] = len(self.mcs)
            m = Mc(i, method, ctx, entry_kind=entry_kind)
            self.mcs.append(m)
            self.queue.append(i)
        m = self.mcs[i]
        if entry_kind and not m.entry_kind:
            m.entry_kind = entry_kind
        return m

    def ctx_with(self, ctx: tuple, **kw) -> tuple:
        d = dict(ctx)
        for k, v in kw.items():
            if v is None:
                d.pop(k, None)
            else:
                d[k] = v
        return tuple(sorted(d.items(), key=lambda kv: kv[0]))

    def depth(self, ctx: tuple) -> int:
        """How many call-site and function contexts are nested in this one."""
        d = dict(ctx)
        n = 1 if d.get("fn") is not None else 0
        at = d.get("at")
        if at is not None:
            n += 1 + self.depth(self.mcs[at[0]].ctx)
        return n

    # ------------------------------------------------------------------ one method context
    def analyze(self, mc: Mc):
        m = mc.method
        if not m.has_code:
            return
        for bn, b in m.blocks.items():
            for i, ins in enumerate(b.ins):
                if ins.get("d") is not None:
                    mc.defs[ins["d"]] = (bn, i)
        self._known(mc)
        self._liveness(mc)
        for v, (k, val) in m.consts.items():
            if k == "s":
                self.add(self.v(mc, v), Obj("str", val, ("const",)))
        for bn in sorted(mc.live):
            b = m.blocks[bn]
            for i in mc.live[bn]:
                self.instr(mc, bn, i, b.ins[i])

    def _known(self, mc: Mc):
        m = mc.method
        k = mc.known
        for v, (kind, val) in m.consts.items():
            if kind in ("i", "b"):
                k[v] = int(val)
            elif kind == "n":
                k[v] = None
        fail = mc.get("fail")
        if fail is not None:
            fv = m.declared(fail[0])
            if fv is not None:
                k[fv] = "nonnull" if fail[1] else None
        pay = mc.get("pay")
        for b in m.blocks.values():
            for ins in b.ins:
                o = ins["o"]
                if o == "new" or o == "newarr" or o == "lambda":
                    k[ins["d"]] = "nonnull"
                elif o == "call" and self.r.gates and self.r.gates.fullmatch(head(ins["t"])) and ins.get("d") is not None:
                    k[ins["d"]] = 1
                elif o == "inst" and pay and self._is_payload_value(mc, ins["u"][0]):
                    k[ins["d"]] = 1 if self.p.is_sub(pay, ins["ty"]) else 0

    def _is_payload_value(self, mc: Mc, v: int) -> bool:
        """The value is the payload parameter of a payload context (or a cast of it)."""
        m = mc.method
        pay_param = mc.get("payparam")
        if pay_param is None:
            return False
        seen = 0
        while seen < 5:
            if v == m.declared(pay_param):
                return True
            d = mc.defs.get(v)
            if not d:
                return False
            ins = m.blocks[d[0]].ins[d[1]]
            if ins["o"] != "cast":
                return False
            v = ins["u"][0]
            seen += 1
        return False

    def _decide(self, mc: Mc, ins: dict):
        """True / False when the branch is decided in this context, else None."""
        a, b = (ins["u"] + [None, None])[:2]
        ka = mc.known.get(a, "?") if a in mc.known else "?"
        kb = mc.known.get(b, "?") if b in mc.known else "?"
        op = ins.get("op", "")
        if ka == "?" or kb == "?":
            return None
        if "nonnull" in (ka, kb):
            if (ka is None or kb is None) and op in ("eq", "ne"):
                return op == "ne"
            return None
        if ka is None or kb is None:
            if op in ("eq", "ne"):
                return (ka is None and kb is None) == (op == "eq")
            return None
        try:
            return {"eq": ka == kb, "ne": ka != kb, "lt": ka < kb, "ge": ka >= kb, "gt": ka > kb, "le": ka <= kb}.get(op)
        except TypeError:
            return None

    def _liveness(self, mc: Mc):
        m = mc.method
        pay = mc.get("pay")
        entry = min(m.blocks)
        todo, seen = [entry], set()
        while todo:
            bn = todo.pop()
            if bn in seen or bn not in m.blocks:
                continue
            seen.add(bn)
            b = m.blocks[bn]
            alive, dead_after = [], False
            for i, ins in enumerate(b.ins):
                alive.append(i)
                if ins["o"] == "cast" and pay and self._is_payload_value(mc, ins["u"][0]) and not self.p.is_sub(pay, ins["ty"]) \
                        and ins["ty"] in self.p.classes:
                    dead_after = True          # the cast always fails for this payload
                    break
            mc.live[bn] = alive
            todo.extend(b.exc)
            if dead_after:
                continue
            last = b.ins[-1] if b.ins else None
            if last and last["o"] == "if" and "t" in last:
                d = self._decide(mc, last)
                if d is True:
                    todo.append(last["t"])
                    continue
                if d is False and "f" in last:
                    todo.append(last["f"])
                    continue
            todo.extend(b.succ)

    # ------------------------------------------------------------------ instructions
    def instr(self, mc: Mc, bn: int, i: int, ins: dict):
        o = ins["o"]
        V = lambda val: self.v(mc, val)  # noqa: E731
        ix = (bn, i)
        if o == "new":
            ty = ins["ty"]
            if self.is_future_type(ty):
                self.add(V(ins["d"]), Obj("fut", ty, (mc.id, ix)))
            elif self.is_payload(ty):
                self.add(V(ins["d"]), Obj("pay", ty, (mc.id, ix), via=mc.get("pay") or ""))
            elif self.functional_class(ty):
                self.add(V(ins["d"]), Obj("fn", ty, (mc.id, ix)))
        elif o == "newarr":
            self.add(V(ins["d"]), Obj("box", ins["ty"], (mc.id, ix)))
        elif o == "lambda":
            self.add(V(ins["d"]), Obj("fn", ins["iface"], (mc.id, ix), impl=ins["impl"]))
        elif o == "cls":
            self.add(V(ins["d"]), Obj("cls", ins["ty"], ("cls",)))
        elif o == "phi":
            for u in ins["u"]:
                if u > 0:
                    self.edge(V(u), V(ins["d"]))
        elif o == "cast":
            ty = ins["ty"]
            self.edge(V(ins["u"][0]), V(ins["d"]),
                      lambda ob, ty=ty: ob.kind != "pay" or self.p.is_sub(ob.ty, ty) or ty not in self.p.classes)
        elif o == "get":
            f = self.node(("f", ins["f"]))
            self.edge(f, V(ins["d"]))
            for pat, a in self.r.completed_fields:
                if pat.fullmatch(ins["f"]):
                    self.used_assumptions.add(a["id"])
                    ft = ins.get("ft", "?")
                    if self.is_future_type(ft):
                        ob = Obj("fut", ft, ("assumed", a["id"], ins["f"]))
                        self.add(f, ob)
                    else:          # a collection of futures (a map of them): the futures in it are complete
                        ob = Obj("fut", "java/util/concurrent/CompletableFuture", ("assumed", a["id"], ins["f"]))
                        self.listen(f, lambda bx, ob=ob: bx.kind == "box" and self.add(self.node(("c", bx)), ob))
                    if ("assumed", a["id"], ob) not in self._assumed_seen:
                        self._assumed_seen.add(("assumed", a["id"], ob))
                        self.facts.append(("assumed", a["id"], ob))
        elif o == "put":
            self.edge(V(ins["u"][-1]), self.node(("f", ins["f"])))
        elif o == "aload":
            d = V(ins["d"])
            self.listen(V(ins["u"][0]), lambda ob, d=d: ob.kind == "box" and self.edge(self.node(("c", ob)), d))
        elif o == "astore":
            val = V(ins["u"][2])
            self.listen(V(ins["u"][0]), lambda ob, val=val: ob.kind == "box" and self.edge(val, self.node(("c", ob))))
        elif o == "ret" and ins["u"]:
            self.edge(V(ins["u"][0]), self.node(("r", mc.id)))
        elif o == "call":
            self.call(mc, ix, ins)

    # ------------------------------------------------------------------ calls
    def rule_of(self, t: str):
        """The rule of a call target; a target without code takes the rule of the same method of its supertypes
        (a library subclass of Thread, of CompletableFuture), the nearest first."""
        if t in self._rule_cache:
            return self._rule_cache[t]
        r = self.r.of_call(t)
        if r is None and not (t in self.p.methods and self.p.methods[t].has_code):
            cls, name, desc = split(t)
            for sup in self.p.supers(cls)[1:]:
                r = self.r.of_call(f"{sup}.{name}{desc}")
                if r is not None:
                    r = (r[0], r[1]) if r[0] == "ignore" else (r[0], {**r[1], "inherited": t})
                    break
        self._rule_cache[t] = r
        return r

    def call(self, mc: Mc, ix: tuple, ins: dict):
        t = ins["t"]
        if mc.get("init") and split(t)[1] != "<init>":
            # a constructor run for the values of the fields: the objects it makes, nothing it calls
            self.opaque_call(mc, ix, ins, _args(ins), self.v(mc, ins["d"]) if ins.get("d") else None, quiet=True)
            return
        cls_rule = self.rule_of(t)
        args = _args(ins)
        recv = ins["u"][0] if ins["k"] != "static" and ins["u"] else None
        V = lambda val: self.v(mc, val) if val is not None and val > 0 else None  # noqa: E731
        res = V(ins.get("d")) if ins.get("d") is not None else None
        arg = lambda i: V(recv) if i == -1 else (V(args[i]) if 0 <= i < len(args) else None)  # noqa: E731
        if cls_rule:
            kind, rule = cls_rule
            if kind == "ignore":
                return
            rule = self.r.for_desc(rule, t)
            if rule is None:          # an argument given by its type that this overload has not
                self.plain_call(mc, ix, ins, recv, args, res)
                return
            if kind == "site":
                self.site(mc, ix, ins, rule, arg, res)
                return
            if kind == "future":
                self.future_op(mc, ix, ins, rule, arg, res, V(recv) if recv else None)
                return
            if kind in ("task", "listener"):
                fn = arg(rule["task" if kind == "task" else "listener"])
                if fn is not None:
                    periodic = kind == "listener" or rule.get("periodic", False)
                    self.listen(fn, lambda ob, rule=rule: ob.kind == "fn" and self.facts.append(
                        ("task", mc.id, ix, ob, self.invoke(mc, ix, ob, [], None, "listener" if kind == "listener" else
                                                            ("periodic" if periodic else "task")), kind, periodic, rule["id"])))
                return
            if kind == "container":
                self.container(mc, ix, ins, rule, args, recv, res)
                return
            if kind == "assume":
                self.used_assumptions.add(rule["id"])
                if rule["kind"] == "completing" and res is not None:
                    ob = Obj("fut", _ret_type(t) or "?", (mc.id, ix))
                    self.add(res, ob)
                    self.facts.append(("completing", mc.id, ix, ob, rule["id"]))
                elif rule["kind"] == "proposing":
                    self.site(mc, ix, ins, {"id": rule["id"], "kind": "propose", "call": rule["call"], "payload": rule["command"],
                                            "assumption": True}, arg, res)
                return
            if kind == "register":
                fn = arg(rule["handler"])
                tyn = arg(rule["type"]) if rule.get("type") is not None else None
                self.handlers.append((rule, fn, tyn, mc.id, ix))
                if fn is not None:
                    self.listen(fn, lambda ob, rule=rule, tyn=tyn: ob.kind == "fn" and self._handler_fn(ob, rule, tyn, mc, ix))
                return
        self.plain_call(mc, ix, ins, recv, args, res)

    def plain_call(self, mc: Mc, ix: tuple, ins: dict, recv, args, res):
        t = ins["t"]
        cls, name, desc = split(t)
        targets: list[str] = []
        if ins["k"] in ("static", "special"):
            mid = t if t in self.p.methods and self.p.methods[t].has_code else self.p.lookup(cls, name + desc)
            if mid and self.p.methods[mid].has_code:
                targets = [mid]
        else:
            functional = self.is_functional(cls)
            if recv is not None:     # a call on a function object: dispatched by what reaches the receiver
                rv = self.v(mc, recv)
                self.listen(rv, lambda ob: ob.kind == "fn" and self.invoke(
                    mc, ix, ob, [self.v(mc, a) if a > 0 else None for a in args], self.v(mc, ins["d"]) if ins.get("d") else None,
                    "call", name + desc))
            if not functional:
                targets = self.p.implementations(t)
                if len(targets) > self.L["max_targets"]:
                    self.report("imprecise", f"{len(targets)} implementations of {t}: more than max_targets, not followed",
                                mc.method.id)
                    targets = []
        targets = [x for x in targets if not (self.r.opaque and self.r.opaque.fullmatch(head(x)))]
        if not targets:
            self.opaque_call(mc, ix, ins, args, res)
            return
        for mid in targets:
            self.bind(mc, ix, ins, self.p.methods[mid], recv, args, res)

    def opaque_call(self, mc: Mc, ix: tuple, ins: dict, args, res, quiet: bool = False):
        """A call into code that is not analyzed: its function arguments are taken as called at once; a future it
        returns completes only if an assumption says so."""
        for a in args if not quiet else ():
            if a > 0:
                av = self.v(mc, a)
                self.listen(av, lambda ob: ob.kind == "fn" and self.invoke(mc, ix, ob, [], None, "opaque"))
        rt = _ret_type(ins["t"])
        if res is not None and rt and self.is_payload(rt) and rt not in self._payload_decl:
            # a message or command made by code not analyzed (a builder, a factory): one of the type it returns
            self.add(res, Obj("pay", rt, (mc.id, ix), via=mc.get("pay") or ""))
        if res is not None and rt and self.is_future_type(rt):
            ob = Obj("fut", rt, (mc.id, ix))
            self.add(res, ob)
            if not quiet:
                self.facts.append(("opaque_future", mc.id, ix, ob, ins["t"]))

    def bind(self, mc: Mc, ix: tuple, ins: dict, callee: Method, recv, args, res):
        """A call to analyzed code: the callee's context, then the arguments in and the result out. A parameter
        that may get a payload or a function splits the callee by what comes."""
        base = self.ctx_with((), pay=mc.get("pay"), via=mc.get("via"), payparam=None,
                             init=mc.get("init") if callee.name == "<init>" else None)
        if mc.get("pay") is not None:
            base = self.ctx_with(base, payparam=self._payparam(callee, mc.get("pay")))
        if callee.id in self._helpers:
            if self.depth(mc.ctx) < self.L["max_ctx_depth"]:
                base = self.ctx_with(base, at=(mc.id, ix))
            else:
                self.report("limit", f"max_ctx_depth: helper {callee.id} shares its context", mc.method.id)
        vals = ([recv] if not callee.static and recv is not None else []) + list(args)
        split_i = None
        for i, val in enumerate(args):
            pt = callee.declared_type(i)
            if pt and (self._could_be_payload(pt) or self.is_functional(pt)) and val > 0:
                split_i = i
                break
        if split_i is None:
            self._bind_ctx(mc, ix, callee, base, vals, res, None)
            return
        av = self.v(mc, args[split_i])
        pt = callee.declared_type(split_i)
        key = (mc.id, ix, callee.id)
        self.pending[key] = (mc, ix, callee, base, vals, res)

        def on(ob, split_i=split_i, pt=pt):
            if ob.kind == "pay" and self._could_be_payload(pt):
                ctx = self.ctx_with(base, pay=ob.ty, payparam=split_i, via=ob.via or None)
                self.pending.pop(key, None)
                self._bind_ctx(mc, ix, callee, ctx, vals, res, (split_i, lambda o, t=ob.ty, v=ob.via: o.kind != "pay" or (o.ty == t and o.via == v)))
            elif ob.kind == "fn" and self.is_functional(pt):
                if self.depth(base) < self.L["max_ctx_depth"]:
                    ctx = self.ctx_with(base, fn=(split_i, ob))
                    flt = (split_i, lambda o, ob=ob: o.kind != "fn" or o == ob)
                else:
                    self.report("limit", f"max_ctx_depth: {callee.id} shares its context for functions", mc.method.id)
                    ctx, flt = base, None
                self.pending.pop(key, None)
                self._bind_ctx(mc, ix, callee, ctx, vals, res, flt)
        self.listen(av, on)

    def _payparam(self, callee: Method, pay: str):
        for i in range(callee.nparams()):
            t = callee.declared_type(i)
            if t and self.p.is_sub(pay, t) and t != "java/lang/Object":
                return i
        return None

    def _could_be_payload(self, t: str) -> bool:
        if t in ("java/lang/Object",) or t.startswith("["):
            return False
        r = self._payload_cache.get(t)
        if r is None:
            r = self._payload_cache[t] = any(self.p.is_sub(pc, t) for pc in self._payload_classes)
        return r

    def _bind_ctx(self, mc: Mc, ix: tuple, callee: Method, ctx: tuple, vals, res, flt):
        cm = self.mc(callee, ctx)
        if cm is None:
            return
        key = (mc.id, ix, cm.id)
        if key in self.bound:
            return
        self.bound.add(key)
        off = 0 if callee.static else 1
        for k, val in enumerate(vals):
            if val is None or val <= 0 or k >= len(callee.pvals):
                continue
            f = None
            if flt is not None and k - off == flt[0]:
                f = flt[1]
            self.edge(self.v(mc, val), self.v(cm, callee.pvals[k]), f)
        if res is not None:
            self.edge(self.node(("r", cm.id)), res)
        self.facts.append(("call", mc.id, ix, cm.id))

    def flush_pending(self):
        """Calls whose payload or function argument got nothing: bound without splitting."""
        more = False
        for key, (mc, ix, callee, base, vals, res) in list(self.pending.items()):
            self.pending.pop(key, None)
            self._bind_ctx(mc, ix, callee, base, vals, res, None)
            more = True
        return more

    # ------------------------------------------------------------------ functions
    def fn_method(self, ob: Obj, name_desc: str | None = None) -> Method | None:
        if ob.impl:
            return self.p.methods.get(ob.impl)
        cls = ob.ty
        if name_desc:
            mid = self.p.lookup(cls, name_desc)
            if mid and self.p.methods[mid].has_code:
                return self.p.methods[mid]
        for s in self.p.supers(cls)[1:]:
            if self.is_functional(s):
                for am in self.p.abstract_methods(s):
                    a = self.p.methods[am]
                    mid = self.p.lookup(cls, a.name + a.desc)
                    if mid and self.p.methods[mid].has_code:
                        return self.p.methods[mid]
        k = self.p.classes.get(cls)
        if k:
            for nd, mid in sorted(k.methods.items()):
                m = self.p.methods[mid]
                if m.name in SAM_NAMES and m.has_code and not m.static and "bridge" not in m.flags:
                    return m
        return None

    def invoke(self, mc: Mc, ix: tuple, ob: Obj, args: list, res, why: str, name_desc: str | None = None, extra_ctx=None,
               payparam=None):
        """A function object called with argument nodes: its body's context (a lambda: in the context of its maker),
        captured values and arguments in, the result out. Returns the body's Mc (or None)."""
        m = self.fn_method(ob, name_desc)
        if m is None or not m.has_code:
            if why not in ("opaque",):
                self.report("unresolved", f"a function of {ob.ty} with no code to run", mc.method.id if mc else "")
            return None
        maker = self.mcs[ob.site[0]] if isinstance(ob.site[0], int) else None
        if ob.impl and maker is not None:
            ctx = self.ctx_with(maker.ctx, at=None, fn=None, fail=None, init=None, payparam=maker.get("payparam"))
            ctx = self.ctx_with(ctx, **{"in": maker.id})
        else:
            ctx = self.ctx_with((), pay=mc.get("pay") if mc else None, via=mc.get("via") if mc else None)
        if extra_ctx:
            ctx = self.ctx_with(ctx, **extra_ctx)
        if payparam is not None:
            ctx = self.ctx_with(ctx, payparam=payparam)
        body = self.mc(m, ctx)
        if body is None:
            return None
        key = ("inv", mc.id if mc else -1, ix, ob, body.id)
        if key in self.bound:
            return body
        self.bound.add(key)
        params = list(body.method.pvals)
        ncap = 0
        if ob.impl and maker is not None:
            mk = maker.method.blocks[ob.site[1][0]].ins[ob.site[1][1]]
            caps = mk["u"]
            ncap = len(caps)
            for k, cv in enumerate(caps):
                if k < len(params) and cv > 0:
                    self.edge(self.v(maker, cv), self.v(body, params[k]))
        rest = params[ncap:] if ob.impl else params[(0 if m.static else 1):]
        for k, a in enumerate(args):
            if a is not None and k < len(rest):
                self.edge(a, self.v(body, rest[k]))
        if res is not None:
            self.edge(self.node(("r", body.id)), res)
        self.facts.append(("fn", mc.id if mc else -1, ix, ob, body.id, why))
        return body

    def _handler_fn(self, ob: Obj, rule: dict, tyn, mc: Mc, ix: tuple):
        """A registered handler: it runs for each message type its key admits, once a message of the type is sent."""
        keys: list[str] = []
        if tyn is not None:
            self.listen(tyn, lambda k, ob=ob: k.kind == "cls" and self._handler_key(ob, k.ty, rule, mc, ix))
        else:
            self._handler_key(ob, None, rule, mc, ix)
        return keys

    def _handler_key(self, ob: Obj, key: str | None, rule: dict, mc: Mc, ix: tuple):
        self.reg_handlers.append((ob, key, rule, mc.id, ix))
        for t in list(self.sent_types):
            self._seed_handler(ob, key, rule, mc, ix, t)

    def _seed_handler(self, ob, key, rule, mc, ix, t):
        if key is not None and not (self.p.is_sub(t, key) or rule.get("match") == "package" and
                                    t.rpartition("/")[0] == key.rpartition("/")[0]):
            return
        m = self.fn_method(ob)
        if m is None:
            return
        pp = None
        for i in range(m.nparams()):
            pt = m.declared_type(i)
            if pt and self.p.is_sub(t, pt) and pt != "java/lang/Object":
                pp = i
        if pp is None and key is None:
            return
        if pp is None:
            pp = m.nparams() - 1 if not ob.impl else None
        body = self.invoke(mc, ix, ob, [], None, "handler", extra_ctx={"pay": t, "via": None}, payparam=pp)
        if body is None:
            return
        body.entry_kind = "handler"
        if body.id not in self.handler_mcs[t]:
            self.handler_mcs[t].add(body.id)
            self._feed_payload(body, pp, t, ob)

    def _feed_payload(self, body: Mc, pp, t: str, ob: Obj | None = None):
        if pp is None:
            return
        m = body.method
        v = m.declared(pp)
        if ob is not None and ob.impl:
            # a lambda: the declared parameter counts the captured values first
            pass
        if v is not None:
            self.edge(self.node(("sent", t)), self.v(body, v), lambda o, t=t: o.kind == "pay" and o.ty == t)

    def message_sent(self, t: str):
        if t in self.sent_types:
            return
        self.sent_types.add(t)
        for ob, key, rule, mcid, ix in list(self.reg_handlers):
            self._seed_handler(ob, key, rule, self.mcs[mcid], ix, t)
        for pat, h0 in self.r.handler_methods:
            for mid in self._methods_matching(pat):
                m = self.p.methods[mid]
                h = self.r.for_desc(h0, mid)
                if h is None:
                    continue
                pt = m.declared_type(h["payload"])
                if pt and self.p.is_sub(t, pt):
                    body = self.mc(m, self.ctx_with((), pay=t, payparam=h["payload"]), "handler")
                    if body and body.id not in self.handler_mcs[t]:
                        self.handler_mcs[t].add(body.id)
                        self._feed_payload(body, h["payload"], t)

    def command_proposed(self, c: str):
        if c in self.proposed_types:
            return
        self.proposed_types.add(c)
        for pat, a0 in self.r.apply_methods:
            for mid in self._methods_matching(pat):
                m = self.p.methods[mid]
                a = self.r.for_desc(a0, mid)
                if a is None:
                    continue
                pt = m.declared_type(a["command"])
                if pt and self.p.is_sub(c, pt):
                    body = self.mc(m, self.ctx_with((), pay=c, payparam=a["command"]), "apply")
                    if body and body.id not in self.apply_mcs[c]:
                        self.apply_mcs[c].add(body.id)
                        self.edge(self.node(("proposed", c)), self.v(body, m.declared(a["command"])),
                                  lambda o, c=c: o.kind == "pay" and o.ty == c)

    def _methods_matching(self, pat: re.Pattern) -> list[str]:
        r = self._mm_cache.get(pat.pattern)
        if r is None:
            r = self._mm_cache[pat.pattern] = sorted(mid for mid, m in self.p.methods.items()
                                                      if m.has_code and pat.fullmatch(head(mid)))
        return r

    # ------------------------------------------------------------------ key points and protocol calls
    def site(self, mc: Mc, ix: tuple, ins: dict, rule: dict, arg, res):
        kind = rule["kind"]
        names: int | None = None
        nm = rule.get("name") or {}
        if nm.get("arg") is not None:
            names = arg(nm["arg"])
        payload = arg(rule["payload"]) if rule.get("payload") is not None else None
        fut = None
        if kind == "meta":
            fut = res if rule.get("future") == -2 else arg(rule["future"])
        result = None
        if (kind in ("request", "propose") or rule.get("completes")) and res is not None:
            result = Obj("fut", _ret_type(ins["t"]) or "?", (mc.id, ix))
            self.add(res, result)
        self.facts.append(("site", mc.id, ix, rule, names, payload, fut, result))
        if payload is not None and kind in ("send", "request"):
            self.listen(payload, lambda ob: ob.kind == "pay" and (self.add(self.node(("sent", ob.ty)), ob), self.message_sent(ob.ty)))
        if payload is not None and kind == "propose":
            self.listen(payload, lambda ob: ob.kind == "pay" and (self.add(self.node(("proposed", ob.ty)), ob), self.command_proposed(ob.ty)))
        if kind == "reply" and payload is not None and mc.get("pay"):
            # the response of the requests of the message being handled: what the requester's future gets
            self.edge(payload, self.node(("reply", mc.get("pay"))))
        if result is not None and kind == "request" and payload is not None:
            self.listen(payload, lambda ob: ob.kind == "pay" and self.edge(self.node(("reply", ob.ty)), self.node(("fv", result))))
        if rule.get("supplier") is not None:
            sv = arg(rule["supplier"])
            if sv is not None:
                self.listen(sv, lambda ob: ob.kind == "fn" and self.invoke(mc, ix, ob, [], None, "supplier"))

    # ------------------------------------------------------------------ futures
    def future_op(self, mc: Mc, ix: tuple, ins: dict, rule: dict, arg, res, recv):
        op = rule["op"]
        if op in ("join", "none"):
            if op == "join" and res is not None and recv is not None:
                self.listen(recv, lambda ob: ob.kind == "fut" and self.edge(self.node(("fv", ob)), res))
            return
        if op == "same":
            if res is not None and recv is not None:
                self.edge(recv, res)
            return
        result = None
        if res is not None and op not in ("complete", "fail", "timeout"):
            result = Obj("fut", _ret_type(ins["t"]) or "?", (mc.id, ix))
            self.add(res, result)
        if op in ("complete", "fail", "timeout"):
            self.facts.append(("complete", mc.id, ix, recv, op, ins["t"]))
            if op == "complete" and rule.get("value") is not None and recv is not None:
                val = arg(rule["value"])
                if val is not None:
                    self.listen(recv, lambda ob, val=val: ob.kind == "fut" and self.edge(val, self.node(("fv", ob))))
            if op == "timeout" and res is not None and recv is not None:
                self.edge(recv, res)
            return
        if op in ("completed", "failed"):
            self.facts.append(("completed", mc.id, ix, result, op))
            if op == "completed" and result is not None:
                val = arg(0)
                if val is not None:
                    self.edge(val, self.node(("fv", result)))
            return
        if op in ("all", "any"):
            arr = arg(rule["array"]) if rule.get("array") is not None else None
            elems = self.node(("elems", mc.id, ix))
            if arr is not None:
                self.listen(arr, lambda ob: (ob.kind == "box" and self.edge(self.node(("c", ob)), elems),
                                             ob.kind == "fut" and self.add(elems, ob)))
            self.facts.append((op, mc.id, ix, elems, result))
            return
        if op == "async":
            fn = arg(rule["fn"])
            if fn is not None:
                tgt = result
                if ins["t"].split("(")[0].endswith("completeAsync"):
                    tgt = None
                rnode = self.node(("fv", result)) if result is not None else None
                periodic = rule.get("periodic", False)

                def on(ob):
                    if ob.kind != "fn":
                        return
                    body = self.invoke(mc, ix, ob, [], rnode, "periodic" if periodic else "async")
                    self.facts.append(("async", mc.id, ix, ob, body.id if body else None, tgt, periodic, recv))
                self.listen(fn, on)
            return
        # callback, either
        fn = arg(rule["fn"])
        other = arg(rule["other"]) if rule.get("other") is not None else None
        on_ = rule.get("on", "normal") if op == "callback" else "normal"
        rk = rule.get("result", "value") if op == "callback" else "value"
        fp = rule.get("failure_param")
        cb = ("cb", mc.id, ix)
        self.facts.append(("callback", mc.id, ix, recv, other, result, on_, rk, op))
        if fn is None:
            return
        fv_in = self.node(("cbin", mc.id, ix))
        if recv is not None:
            self.listen(recv, lambda ob: ob.kind == "fut" and self.edge(self.node(("fv", ob)), fv_in))
        rnode = self.node(("cbret", mc.id, ix))
        if result is not None:
            if rk == "value":
                self.edge(rnode, self.node(("fv", result)))
            elif rk == "same" and recv is not None:
                self.listen(recv, lambda ob: ob.kind == "fut" and self.edge(self.node(("fv", ob)), self.node(("fv", result))))
            elif rk == "compose":
                self.listen(rnode, lambda ob: ob.kind == "fut" and self.edge(self.node(("fv", ob)), self.node(("fv", result))))
        variants = [None] if (on_ != "any" or fp is None) else [False, True]

        def on_fn(ob):
            if ob.kind != "fn":
                return
            for fl in variants:
                extra = {"fail": (fp, fl)} if fl is not None else None
                args = [fv_in] if on_ != "failure" else [None]
                body = self.invoke(mc, ix, ob, args, rnode, "callback", extra_ctx=extra)
                if body is not None:
                    self.facts.append(("cbbody", mc.id, ix, body.id, fl))
        self.listen(fn, on_fn)
        _ = cb

    # ------------------------------------------------------------------ containers
    def container(self, mc: Mc, ix: tuple, ins: dict, rule: dict, args, recv, res):
        op = rule["op"]
        V = lambda val: self.v(mc, val)  # noqa: E731
        sel = rule.get("args")
        picked = [args[i] for i in sel if 0 <= i < len(args)] if sel else args
        if op == "new":
            ob = Obj("box", split(ins["t"])[0], (mc.id, ix))
            tgt = V(recv) if head(ins["t"]).endswith("<init>") and recv else (res if res is not None else None)
            if tgt is None:
                tgt = res
            if tgt is not None:
                self.add(tgt, ob)
            c = self.node(("c", ob))
            for a in picked:
                if a > 0:
                    self.edge(V(a), c, lambda o: o.kind != "box")
                    self.listen(V(a), lambda o, c=c: o.kind == "box" and self.edge(self.node(("c", o)), c))
            return
        if recv is None and op != "view":
            return
        if op == "put":
            for a in picked:
                if a > 0:
                    self.listen(V(recv), lambda ob, a=a: ob.kind == "box" and self.edge(V(a), self.node(("c", ob))))
        elif op == "copy":
            for a in picked:
                if a > 0:
                    self.listen(V(recv), lambda ob, a=a: ob.kind == "box" and self.listen(
                        V(a), lambda src, ob=ob: src.kind == "box" and self.edge(self.node(("c", src)), self.node(("c", ob)))))
        elif op == "get":
            if res is not None:
                self.listen(V(recv), lambda ob: ob.kind == "box" and self.edge(self.node(("c", ob)), res))
                for i in sel or []:            # values the result may be instead of an element (a default)
                    if 0 <= i < len(args) and args[i] > 0:
                        self.edge(V(args[i]), res)
            if ins["t"].split("(")[0].endswith(("computeIfAbsent", "compute", "computeIfPresent", "merge")):
                for a in args:
                    if a > 0:
                        self.listen(V(a), lambda ob: ob.kind == "fn" and self.invoke(mc, ix, ob, [], res, "opaque"))
        elif op == "view":
            src = V(sel[0] if sel else recv) if (sel and sel[0] < len(args) and args[sel[0]] > 0) or (not sel and recv) else None
            if sel and sel[0] < len(args):
                src = V(args[sel[0]])
            if src is not None and res is not None:
                self.edge(src, res)
        elif op == "each":
            fn = V(args[rule["fn"]]) if rule.get("fn") is not None and rule["fn"] < len(args) and args[rule["fn"]] > 0 else None
            if fn is not None:
                elems = self.node(("each", mc.id, ix))
                self.listen(V(recv), lambda ob: ob.kind == "box" and self.edge(self.node(("c", ob)), elems))
                self.listen(fn, lambda ob: ob.kind == "fn" and self.invoke(mc, ix, ob, [elems], res, "opaque"))

    # ------------------------------------------------------------------ the whole run
    def run(self, roots: list[Method]):
        # an object is made before its methods run: the constructors of the roots' classes fill the fields they read
        classes = {m.cls for m in roots if not m.static}
        ctors = [m for m in self.p.methods.values() if m.cls in classes and m.name == "<init>" and m.has_code]
        for m in [*ctors, *roots]:
            if m.has_code:
                self.mc(m, (), "root")
        # the objects of the analyzed code exist: their constructors give the fields their values (what other code
        # reads from them), they cause nothing themselves
        if self.L.get("constructors", True):
            for m in self.p.methods.values():
                if m.name == "<init>" and m.has_code and m.cls in self.p.classes and not self.p.classes[m.cls].lib \
                        and (m.id, ()) not in self.mc_of:
                    self.mc(m, (("init", 1),), "init")
        rounds = 0
        while True:
            self.solve()
            rounds += 1
            if not self.flush_pending():
                break
            if rounds > 50:
                self.report("limit", "pending calls did not settle in 50 rounds")
                break
        self.log(f"points-to: {len(self.mcs)} method contexts, {len(self.nkey)} nodes, {len(self.facts)} facts")


def _args(ins: dict) -> list[int]:
    """The declared arguments of a call (without the receiver)."""
    return ins["u"][1:] if ins["k"] != "static" else list(ins["u"])


def _ret_type(sig: str) -> str | None:
    i = sig.rfind(")")
    r = sig[i + 1:] if i >= 0 else ""
    if r.startswith("L") and r.endswith(";"):
        return r[1:-1]
    return None


def _param_type(sig: str, i: int) -> str | None:
    desc = sig[sig.find("("):]
    j, n = 1, 0
    while j < len(desc) and desc[j] != ")":
        start = j
        while desc[j] == "[":
            j += 1
        if desc[j] == "L":
            e = desc.index(";", j)
            t = desc[j + 1:e] if start == j else None
            j = e + 1
        else:
            t = None
            j += 1
        if n == i:
            return t
        n += 1
    return None


__all__ = ["Engine", "Obj", "Mc", "Rules", "nargs"]
