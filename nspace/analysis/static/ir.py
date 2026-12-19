"""The code the engine reads: SSA methods of a program in a language-neutral form (Java: Extract.java "mode": "ir").

A method has numbered SSA values (params first), constants, and basic blocks of instructions. Instructions are
dicts as the extractor writes them: {"o": op, "d": def, "u": [uses], "ln": line, ...}. Calls name their declared
target "pkg/Cls.name(desc)"; the receiver of an instance call is u[0].
"""
from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Klass:
    name: str
    sup: str | None
    ifs: list[str]
    flags: set[str]
    lib: bool = False
    src: str | None = None
    methods: dict[str, str] = field(default_factory=dict)        # name+desc -> method id


@dataclass
class Block:
    n: int
    succ: list[int]
    exc: list[int]
    ins: list[dict]


@dataclass
class Method:
    id: str
    cls: str
    name: str
    desc: str
    flags: set[str]
    ptypes: list[str]            # parameter types, the receiver first for an instance method
    pvals: list[int]             # SSA values of the parameters (same order)
    lines: tuple[int, int] | None
    consts: dict[int, tuple]     # value -> (kind, value): s string, i integer, b boolean, n null, f float
    blocks: dict[int, Block]

    @property
    def static(self) -> bool:
        return "static" in self.flags

    @property
    def has_code(self) -> bool:
        return bool(self.blocks)

    def declared(self, i: int) -> int | None:
        """The SSA value of declared parameter i (from 0, without the receiver; -1: the receiver)."""
        k = i + (0 if self.static else 1)
        if i == -1 and self.static:
            return None
        return self.pvals[k] if 0 <= k < len(self.pvals) else None

    def declared_type(self, i: int) -> str | None:
        k = i + (0 if self.static else 1)
        return self.ptypes[k] if 0 <= k < len(self.ptypes) else None

    def nparams(self) -> int:
        return len(self.ptypes) - (0 if self.static else 1)


def head(sig: str) -> str:
    """'pkg/A.m(desc)' -> 'pkg/A.m'."""
    i = sig.find("(")
    return sig if i < 0 else sig[:i]


def split(sig: str) -> tuple[str, str, str]:
    """'pkg/A.m(desc)' -> ('pkg/A', 'm', '(desc)')."""
    h = head(sig)
    cls, _, name = h.rpartition(".")
    return cls, name, sig[len(h):]


def short(name: str) -> str:
    """'pkg/sub/A$B' -> 'A$B'."""
    return name.rsplit("/", 1)[-1]


def label(sig: str) -> str:
    """'pkg/A.m(desc)' -> 'A.m'."""
    cls, name, _ = split(sig)
    return f"{short(cls)}.{name}"


def param_types(desc: str) -> list[str]:
    """The declared parameter types of a JVM descriptor: class names ('pkg/A'), arrays ('[I', '[Lpkg/A;'), primitives ('I')."""
    out, i = [], 1
    while i < len(desc) and desc[i] != ")":
        j = i
        while desc[j] == "[":
            j += 1
        if desc[j] == "L":
            j = desc.index(";", j)
        t = desc[i:j + 1]
        out.append(t[1:-1] if t.startswith("L") else t)
        i = j + 1
    return out


def nargs(desc: str) -> int:
    """The number of declared parameters of a JVM descriptor."""
    i, n = 1, 0
    while i < len(desc) and desc[i] != ")":
        while desc[i] == "[":
            i += 1
        if desc[i] == "L":
            i = desc.index(";", i)
        i += 1
        n += 1
    return n


class Program:
    def __init__(self):
        self.classes: dict[str, Klass] = {}
        self.methods: dict[str, Method] = {}
        self._subs: dict[str, set[str]] | None = None
        self._supers: dict[str, list[str]] = {}
        self._impl: dict[tuple, list[str]] = {}

    @classmethod
    def load(cls, path: str | Path) -> "Program":
        p = cls()
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                t = r.get("t")
                if t == "class":
                    p.classes[r["n"]] = Klass(r["n"], r.get("sup"), r.get("ifs", []), set(r.get("flags", [])),
                                              bool(r.get("lib")), r.get("src"))
                elif t == "body":
                    blocks = {b["n"]: Block(b["n"], b.get("s", []), b.get("x", []), [i for i in b.get("i", []) if "o" in i]) for b in r.get("b", [])}
                    m = Method(r["id"], r["c"], r["n"], r["d"], set(r.get("flags", [])), r.get("pt", []), r.get("pv", []),
                               tuple(r["l"]) if r.get("l") else None,
                               {int(k): tuple(v) for k, v in r.get("k", {}).items()}, blocks)
                    p.methods[m.id] = m
                    if m.cls in p.classes:
                        p.classes[m.cls].methods[m.name + m.desc] = m.id
        for m in p.methods.values():
            k = p.classes.get(m.cls)
            if k is not None:
                k.methods[m.name + m.desc] = m.id
        return p

    # ------------------------------------------------------------------ hierarchy
    def supers(self, name: str) -> list[str]:
        """The class, its superclasses and all its interfaces (known ones), nearest first."""
        r = self._supers.get(name)
        if r is None:
            r, seen, todo = [], set(), [name]
            while todo:
                c = todo.pop(0)
                if c in seen:
                    continue
                seen.add(c)
                r.append(c)
                k = self.classes.get(c)
                if k:
                    if k.sup:
                        todo.append(k.sup)
                    todo.extend(k.ifs)
            self._supers[name] = r
        return r

    def is_sub(self, name: str, of: str) -> bool:
        return of == "java/lang/Object" or of in self.supers(name)

    def subs(self, name: str) -> set[str]:
        """Every known class that is `name` or extends / implements it."""
        if self._subs is None:
            self._subs = {}
            for c in self.classes:
                for s in self.supers(c):
                    self._subs.setdefault(s, set()).add(c)
        return self._subs.get(name, {name})

    def lookup(self, cls: str, name_desc: str) -> str | None:
        """The method a call of name_desc on an object of class cls runs (the nearest definition with code, else
        an abstract or library declaration)."""
        c = cls
        seen = set()
        while c and c not in seen:
            seen.add(c)
            k = self.classes.get(c)
            if k is None:
                return None
            mid = k.methods.get(name_desc)
            if mid and not ({"abstract"} & self.methods[mid].flags):
                return mid
            c = k.sup
        for s in self.supers(cls)[1:]:             # a default method of an interface
            k = self.classes.get(s)
            mid = k.methods.get(name_desc) if k else None
            if mid and self.methods[mid].has_code:
                return mid
        return None

    def implementations(self, target: str) -> list[str]:
        """Methods with code that a virtual call of `target` may run (class hierarchy analysis)."""
        cls, name, desc = split(target)
        key = (cls, name + desc)
        r = self._impl.get(key)
        if r is None:
            out = set()
            for sub in self.subs(cls):
                k = self.classes.get(sub)
                if k is None or "interface" in k.flags or "abstract" in k.flags:
                    continue
                mid = self.lookup(sub, name + desc)
                if mid and self.methods[mid].has_code:
                    out.add(mid)
            r = self._impl[key] = sorted(out)
        return r

    def abstract_methods(self, iface: str) -> list[str]:
        """The abstract methods an interface (with its super-interfaces) declares: one means a functional interface."""
        out = {}
        for s in self.supers(iface):
            k = self.classes.get(s)
            if not k or "interface" not in k.flags:
                continue
            for nd, mid in k.methods.items():
                if "abstract" in self.methods[mid].flags and nd not in out and not nd.startswith(("equals(", "hashCode(", "toString(")):
                    out[nd] = mid
        return list(out.values())

    def source_of(self, cls: str) -> str:
        """'pkg/A$B' -> 'pkg/A.java' (the file name from the class, else from the outer class name)."""
        outer = cls.split("$", 1)[0]
        k = self.classes.get(cls) or self.classes.get(outer)
        pkg = outer.rsplit("/", 1)[0] + "/" if "/" in outer else ""
        if k and k.src:
            return pkg + k.src
        return outer + ".java"
