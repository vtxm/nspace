"""A program as facts: classes, methods and their call sites with where each argument comes from (origins).

Language plugins produce the facts (analysis_java: WALA over the bytecode); everything above them (semantics, graphs,
the window) does not depend on the language. Names are JVM-like: a class "org/x/A", a method "org/x/A.run(I)V".
See nspace/plugins/analysis_java/Extract.java for the record format and the origin codes.
"""
from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Call:
    pc: int
    line: int
    target: str           # declared target "cls.name(desc)"
    kind: str             # static | virtual | interface | special
    args: list            # origins: [receiver,] arguments (a list = one of several)

    @property
    def cls(self) -> str:
        return self.target.split(".", 1)[0] if "(" not in self.target.split(".", 1)[0] else ""

    def arg(self, i: int, static: bool | None = None):
        """Declared argument i (0-based, without the receiver)."""
        st = self.kind == "static" if static is None else static
        j = i if st else i + 1
        return self.args[j] if 0 <= j < len(self.args) else "?"

    @property
    def receiver(self):
        return None if self.kind == "static" or not self.args else self.args[0]


@dataclass
class Method:
    id: str
    cls: str
    name: str
    desc: str
    lines: tuple[int, int] | None
    flags: set
    ann: list
    ret: list
    calls: list[Call]

    @property
    def static(self) -> bool:
        return "static" in self.flags

    @property
    def abstract(self) -> bool:
        return "abstract" in self.flags or "native" in self.flags

    def call_at(self, pc: int) -> Call | None:
        for c in self.calls:
            if c.pc == pc:
                return c
        return None


@dataclass
class Klass:
    name: str
    sup: str | None
    ifs: list[str]
    src: str | None
    flags: set
    ann: list
    methods: dict[str, str] = field(default_factory=dict)      # "name(desc)" -> method id

    @property
    def interface(self) -> bool:
        return "interface" in self.flags


DESC_ARG = re.compile(r"\[*(?:L[^;]+;|[ZBCSIJFDV])")


def params_of(desc: str) -> list[str]:
    """'(ILjava/lang/String;[J)V' -> ['I', 'java/lang/String', '[J']"""
    inside = desc[1:desc.index(")")]
    out = []
    for m in DESC_ARG.finditer(inside):
        t = m.group(0)
        out.append(t[1:-1] if t.startswith("L") else t)
    return out


def return_of(desc: str) -> str:
    r = desc[desc.index(")") + 1:]
    return r[1:-1] if r.startswith("L") else r


def split_target(target: str) -> tuple[str, str, str]:
    """'org/x/A.run(I)V' -> ('org/x/A', 'run', '(I)V')"""
    i = target.index("(")
    head, desc = target[:i], target[i:]
    cls, name = head.rsplit(".", 1)
    return cls, name, desc


class Program:
    def __init__(self):
        self.classes: dict[str, Klass] = {}
        self.methods: dict[str, Method] = {}
        self.info: dict = {}
        self._subs: dict[str, set[str]] | None = None
        self._resolved: dict[tuple[str, str], list[str]] = {}

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, path: str | Path) -> "Program":
        p = cls()
        opener = gzip.open if str(path).endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                o = json.loads(line)
                t = o.get("t")
                if t == "class":
                    p.classes[o["n"]] = Klass(o["n"], o.get("sup"), o.get("ifs") or [], o.get("src"), set(o.get("flags") or ()),
                                              o.get("ann") or [])
                elif t == "method":
                    calls = [Call(c[0], c[1], c[2], c[3], c[4] if len(c) > 4 else []) for c in o.get("calls") or ()]
                    m = Method(o["id"], o["c"], o["n"], o["d"], tuple(o["l"]) if o.get("l") else None, set(o.get("flags") or ()),
                               o.get("ann") or [], o.get("ret") or [], calls)
                    p.methods[m.id] = m
                elif t == "done":
                    p.info = o
        for m in p.methods.values():
            k = p.classes.get(m.cls)
            if k is not None:
                k.methods[m.name + m.desc] = m.id
        return p

    # ------------------------------------------------------------------ hierarchy
    def supers(self, cls: str) -> list[str]:
        """The class, its superclasses and all its interfaces (known names, app classes expanded)."""
        out, todo, seen = [], [cls], set()
        while todo:
            c = todo.pop(0)
            if c in seen:
                continue
            seen.add(c)
            out.append(c)
            k = self.classes.get(c)
            if k:
                if k.sup:
                    todo.append(k.sup)
                todo.extend(k.ifs)
        return out

    def is_a(self, cls: str, other: str) -> bool:
        return other == "java/lang/Object" or other in self.supers(cls)

    def subtypes(self, cls: str) -> set[str]:
        """All app classes that extend or implement `cls` (transitively), `cls` included."""
        if self._subs is None:
            self._subs = {}
            for k in self.classes.values():
                for s in [k.sup, *k.ifs]:
                    if s:
                        self._subs.setdefault(s, set()).add(k.name)
        out, todo = set(), [cls]
        while todo:
            c = todo.pop()
            if c in out:
                continue
            out.add(c)
            todo.extend(self._subs.get(c, ()))
        return out

    def find_impl(self, cls: str, sig: str) -> str | None:
        """The method `sig` ("name(desc)") that an instance of `cls` runs: declared in it or inherited."""
        c = cls
        seen = set()
        while c and c not in seen:
            seen.add(c)
            k = self.classes.get(c)
            if not k:
                return None
            mid = k.methods.get(sig)
            if mid and not self.methods[mid].abstract:
                return mid
            c = k.sup
        # a default method of an interface
        for s in self.supers(cls):
            k = self.classes.get(s)
            if k and k.interface:
                mid = k.methods.get(sig)
                if mid and not self.methods[mid].abstract:
                    return mid
        return None

    def resolve(self, target: str, kind: str, limit: int = 40) -> list[str]:
        """App methods a call may run (class hierarchy analysis): static/special -> the one method;
        virtual/interface -> the implementations in every app subtype of the declared class."""
        key = (target, kind)
        if key in self._resolved:
            return self._resolved[key]
        cls, name, desc = split_target(target)
        sig = name + desc
        out: list[str] = []
        if kind in ("static", "special") or name == "<init>":
            m = self.find_impl(cls, sig)
            if m:
                out = [m]
            elif target in self.methods:
                out = [target]
        else:
            seen = set()
            for sub in sorted(self.subtypes(cls)):
                k = self.classes.get(sub)
                if not k or k.interface or "abstract" in k.flags and sub != cls:
                    continue
                m = self.find_impl(sub, sig)
                if m and m not in seen:
                    seen.add(m)
                    out.append(m)
                    if len(out) >= limit:
                        break
        self._resolved[key] = out
        return out

    def functional_impl(self, cls: str) -> list[str]:
        """The non-abstract instance methods of an anonymous/inner class passed as a callback (its own, not Object's)."""
        k = self.classes.get(cls)
        if not k:
            return []
        return [mid for sig, mid in k.methods.items()
                if not sig.startswith("<") and not self.methods[mid].static and not self.methods[mid].abstract
                and "bridge" not in self.methods[mid].flags and "synthetic" not in self.methods[mid].flags]

    # ------------------------------------------------------------------ origins
    def callbacks(self, origin, limit: int = 8) -> list[tuple[str, str]]:
        """What code a value passed as a callback runs: [(method id, how)] for a lambda / method reference, an
        anonymous or inner class instance."""
        out = []
        for o in origin if isinstance(origin, list) else [origin]:
            if not isinstance(o, str):
                continue
            if o.startswith("L:"):
                impl = o[2:].split("|", 1)[0]
                if impl in self.methods:
                    out.append((impl, "lambda"))
            elif o.startswith("N:"):
                for mid in self.functional_impl(o[2:])[:limit]:
                    out.append((mid, "object"))
        return out

    def type_of(self, m: Method, origin) -> list[str]:
        """Static types a value may have (as precise as the origin tells)."""
        out = []
        for o in origin if isinstance(origin, list) else [origin]:
            if not isinstance(o, str):
                continue
            if o[:2] in ("N:", "T:"):
                out.append(o[2:])
            elif o.startswith("C:"):
                c = m.call_at(int(o[2:]))
                if c:
                    r = return_of(c.target[c.target.index("("):])
                    out.append(r)
            elif o.startswith("P:"):
                i = int(o[2:])
                ps = params_of(m.desc)
                if not m.static:
                    i -= 1
                if i < 0:
                    out.append(m.cls)
                elif i < len(ps):
                    out.append(ps[i])
            elif o.startswith("K:"):
                out.append("java/lang/Class")
        return out

    # ------------------------------------------------------------------ source
    def outer(self, cls: str) -> str:
        return cls.split("$", 1)[0]

    def source_rel(self, cls: str) -> str | None:
        """'org/x/A$B' with SourceFile 'A.java' -> 'org/x/A.java' (a path suffix to look for in the repository)."""
        k = self.classes.get(cls) or self.classes.get(self.outer(cls))
        src = k.src if k and k.src else None
        pkg = cls.rsplit("/", 1)[0] if "/" in cls else ""
        if not src:
            src = self.outer(cls).rsplit("/", 1)[-1] + ".java"
        return f"{pkg}/{src}" if pkg else src


def simple_name(cls: str) -> str:
    return cls.rsplit("/", 1)[-1].replace("$", ".")


def method_label(mid: str) -> str:
    cls, name, desc = split_target(mid)
    c = simple_name(cls)
    m = re.match(r"lambda\$(.+)\$(\d+)$", name)
    if m:
        return f"{c}.{m.group(1)} λ{m.group(2)}"
    if name == "<init>":
        return f"new {c}"
    if name == "<clinit>":
        return f"{c} static init"
    return f"{c}.{name}"
