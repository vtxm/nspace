"""Semantics: what certain calls mean for the order of execution, beyond "a call runs the callee now".

A rule matches call sites by the declared target ("cls.name", a regular expression over "org/x/A.name", desc not
included) or methods (handlers) and says what happens there:

    async         the callback argument runs later, on another thread       {"call", "callback": i | "any"}
    continuation  the callback runs when the receiver future completes      {"call", "callback": i | "any"}
                  (the call returns a new future that completes after it)
    complete      completes the receiver future: its continuations run       {"call"}
    send          a message goes to the handlers of its type                 {"call", "message": i, "reply": bool}
                  (reply: the call returns a future completed by the handler's response)
    handler       methods that receive messages: the implementations of      {"method", "message": i}
                  this (interface) method
    register      registers a handler (lambda, object) for a key             {"call", "handler": i, "key": i}
                  (a class literal: a message type or a group)
    entry         methods to start graphs from (listed by exec_entries)      {"method"}

Argument indexes count declared parameters from 0, without the receiver. "key_match" of a register rule says how
a message type matches a key: "assignable" (the message type is the key or a subtype; the default), "package"
(same package), or "fn:<name>" (a function registered by a plugin: AnalysisService.function(name)).

Packs are named rule sets: built-in ones come from language plugins ("java.concurrent"); a project enables packs
and adds its own rules (exec_semantics_set). Every edge of a graph names the rule that made it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

KINDS = ("async", "continuation", "complete", "send", "handler", "register", "entry")


@dataclass
class Rule:
    id: str
    kind: str
    call: str = ""                   # regex over "cls.name" of the declared target
    method: str = ""                 # regex over "cls.name" of a method (handler, entry)
    callback: int | str | None = None
    message: int | None = None
    reply: bool = False
    handler: int | None = None
    key: int | None = None
    key_match: str = "assignable"
    label: str = ""
    note: str = ""
    pack: str = ""
    _re: re.Pattern | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"rule {self.id}: kind must be one of {', '.join(KINDS)}")
        pat = self.call or self.method
        if not pat:
            raise ValueError(f"rule {self.id}: needs 'call' or 'method'")
        try:
            self._re = re.compile(pat)
        except re.error as e:
            raise ValueError(f"rule {self.id}: bad pattern {pat!r}: {e}")

    def matches(self, cls_name: str) -> bool:
        return bool(self._re.fullmatch(cls_name))

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_") and v not in (None, "", False)
                and not (k == "key_match" and v == "assignable")}

    @classmethod
    def from_json(cls, d: dict, pack: str = "") -> "Rule":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__ and not k.startswith("_")}
        known.setdefault("pack", pack)
        return cls(**known)


class Semantics:
    """The rules in force for one project: enabled packs + its own rules."""

    def __init__(self, rules: list[Rule], functions: dict[str, Callable] | None = None):
        self.rules = rules
        self.functions = functions or {}
        self._by_kind: dict[str, list[Rule]] = {}
        for r in rules:
            self._by_kind.setdefault(r.kind, []).append(r)
        self._cache: dict[str, list[Rule]] = {}

    def of_kind(self, kind: str) -> list[Rule]:
        return self._by_kind.get(kind, [])

    def for_call(self, target: str) -> list[Rule]:
        """Call rules matching a declared target 'cls.name(desc)'."""
        head = target[:target.index("(")] if "(" in target else target
        r = self._cache.get(head)
        if r is None:
            r = [x for x in self.rules if x.call and x.matches(head)]
            self._cache[head] = r
        return r


class RuleStore:
    """Built-in packs (from plugins) and per-project rule files."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.packs: dict[str, dict] = {}        # name -> {"description", "rules": [Rule], "default": bool}

    def add_pack(self, name: str, rules: list[dict], description: str = "", default: bool = True) -> None:
        self.packs[name] = {"description": description, "default": default,
                            "rules": [Rule.from_json(r, pack=name) for r in rules]}

    def remove_pack(self, name: str) -> None:
        self.packs.pop(name, None)

    def file(self, root: str) -> Path:
        import hashlib
        key = hashlib.sha1(root.lower().encode()).hexdigest()[:12]
        return self.data_dir / key / "semantics.json"

    def project_files(self, root: str) -> list[Path]:
        """The project's own rules: .nspace/semantics.json in the repository (shared), then the user's file."""
        return [Path(root) / ".nspace" / "semantics.json", self.file(root)]

    def read(self, root: str) -> dict:
        """{"packs": [...] | None, "rules": [...], "functions": {...}} merged from the project files."""
        out: dict = {"packs": None, "rules": [], "sources": []}
        for f in self.project_files(root):
            if not f.is_file():
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise ValueError(f"{f}: {e}")
            out["sources"].append(str(f))
            if d.get("packs") is not None:
                out["packs"] = list(d["packs"])
            ids = {r["id"] for r in d.get("rules", [])}
            out["rules"] = [r for r in out["rules"] if r["id"] not in ids] + list(d.get("rules", []))
        return out

    def write(self, root: str, packs: list[str] | None, rules: list[dict]) -> Path:
        for r in rules:
            Rule.from_json(r)                      # validate before writing
        f = self.file(root)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"root": root, "packs": packs, "rules": rules}, indent=2, ensure_ascii=False), encoding="utf-8")
        return f

    def semantics(self, root: str, functions: dict | None = None) -> Semantics:
        d = self.read(root)
        names = d["packs"] if d["packs"] is not None else [n for n, p in self.packs.items() if p["default"]]
        rules: list[Rule] = []
        for n in names:
            if n in self.packs:
                rules.extend(self.packs[n]["rules"])
        own = [Rule.from_json(r, pack="project") for r in d["rules"]]
        ids = {r.id for r in own}
        rules = [r for r in rules if r.id not in ids] + own
        return Semantics(rules, functions)

    def describe(self, root: str) -> dict:
        d = self.read(root)
        enabled = d["packs"] if d["packs"] is not None else [n for n, p in self.packs.items() if p["default"]]
        return {"packs": {n: {"description": p["description"], "enabled": n in enabled,
                              "rules": [r.to_json() for r in p["rules"]]} for n, p in self.packs.items()},
                "rules": d["rules"], "files": [str(f) for f in self.project_files(root)], "writes_to": str(self.file(root)),
                "sources": d["sources"]}
