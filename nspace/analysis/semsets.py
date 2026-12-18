"""Semantics sets: what calls and methods of a project mean for its execution, for the static analysis of scenarios
(nspace.analysis.static). Language-neutral: names are patterns over the analyzer's method signatures
("org/x/A.name(desc)" for Java; a pattern is matched against "org/x/A.name", the descriptor left out).

A project may have several named sets (one per protocol, per subsystem, an experiment): a set is one JSON file

    <repo>/.nspace/semantics/<name>.json                        shared with the team (committed)
    <nspace data>/analysis/<project>/semantics/<name>.json      the user's own (wins over the shared one)

and may extend packs (built-in sets of language plugins, e.g. "java.concurrent") and other sets of the project.
The format is SCHEMA below ("schema": "nspace.semantics/1"); a set is validated before it is written and before
an analysis reads it. resolve() merges a set with what it extends into the rules the engine reads.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

VERSION = "nspace.semantics/1"

_PAT = {"type": "string", "description": "a regular expression over 'pkg/Class.method' (Java: slashes; no descriptor)"}
_ID = {"type": "string", "pattern": r"^[A-Za-z0-9_.:-]+$"}
_ARG = {"anyOf": [{"type": "integer", "minimum": -1},
                  {"type": "object", "required": ["type"], "additionalProperties": False,
                   "properties": {"type": {"type": "string", "description": "a pattern over the parameter's declared type"}}}],
        "description": "a declared parameter: its index from 0 (-1: the receiver), or {\"type\": pattern} - the first "
                       "parameter of a matching declared type (one rule for every overload)"}
_LIST = lambda item: {"type": "array", "items": item}  # noqa: E731

FUTURE_OPS = ("complete", "fail", "completed", "failed", "timeout", "callback", "either", "all", "any", "async",
              "join", "same", "none")
SITE_KINDS = ("sync", "meta", "send", "request", "handle", "reply", "propose")

SCHEMA: dict = {
    "$id": VERSION,
    "type": "object",
    "required": ["schema", "name"],
    "additionalProperties": False,
    "properties": {
        "schema": {"const": VERSION},
        "name": _ID,
        "description": {"type": "string"},
        "language": {"type": "string", "description": "the analyzer it is for (java); empty: any"},
        "extends": _LIST({"type": "string", "description": "a pack (java.concurrent) or another set of the project"}),
        "analyze": {
            "type": "object", "additionalProperties": False,
            "description": "what the engine reads",
            "properties": {
                "opaque": _LIST(_PAT | {"description": "code not analyzed (a trusted layer, a library): calls into it are opaque"}),
                "ignore": _LIST(_PAT | {"description": "calls that mean nothing for the order (logging, formatting)"}),
                "functional": _LIST(_PAT | {"description": "interfaces whose objects are functions (Runnable...)"}),
                "max_targets": {"type": "integer", "minimum": 1},
                "max_ctx_depth": {"type": "integer", "minimum": 0},
                "seeding_rounds": {"type": "integer", "minimum": 1},
                "guard_walk": {"type": "integer", "minimum": 0},
                "fixpoint": {"type": "integer", "minimum": 1},
                "bdd_nodes": {"type": "integer", "minimum": 100},
            },
        },
        "futures": {
            "type": "object", "additionalProperties": False,
            "description": "the model of futures (promises): which types are futures, what their calls do",
            "properties": {
                "types": _LIST(_PAT),
                "ops": _LIST({
                    "type": "object", "required": ["id", "call", "op"], "additionalProperties": False,
                    "properties": {
                        "id": _ID, "call": _PAT, "note": {"type": "string"},
                        "op": {"enum": list(FUTURE_OPS)},
                        "fn": _ARG | {"description": "the function argument (callback, async task)"},
                        "on": {"enum": ["normal", "failure", "any"], "description": "callback: the completion it waits for"},
                        "result": {"enum": ["value", "compose", "same", "none"],
                                   "description": "callback: its run completes the result (value), the result follows "
                                                  "the future it returns (compose), passes the receiver's completion on "
                                                  "after it (same), no result (none)"},
                        "other": _ARG | {"description": "callback, either: the other future it also waits for"},
                        "array": _ARG | {"description": "all, any: the argument holding the futures (default: all arguments)"},
                        "value": _ARG | {"description": "complete: the value"},
                        "failure_param": {"type": "integer", "minimum": 0,
                                          "description": "callback on any: the function's parameter that is the failure "
                                                         "(null on a normal completion): two bodies are analyzed"},
                        "periodic": {"type": "boolean", "description": "async: runs again and again (a root)"},
                        "receiver": {"type": "boolean", "description": "timeout: completes the receiver (default true)"},
                    },
                }),
            },
        },
        "tasks": _LIST({
            "type": "object", "required": ["id", "call", "task"], "additionalProperties": False,
            "description": "a function run later, elsewhere (an executor, a thread, a timer); periodic: a root",
            "properties": {"id": _ID, "call": _PAT, "task": _ARG, "periodic": {"type": "boolean"}, "note": {"type": "string"}},
        }),
        "listeners": _LIST({
            "type": "object", "required": ["id", "call", "listener"], "additionalProperties": False,
            "description": "a function registered on an event source the analysis does not model: may run any time (a root)",
            "properties": {"id": _ID, "call": _PAT, "listener": _ARG, "note": {"type": "string"}},
        }),
        "containers": _LIST({
            "type": "object", "required": ["id", "call", "op"], "additionalProperties": False,
            "description": "collections: what flows in and out of them",
            "properties": {
                "id": _ID, "call": _PAT,
                "op": {"enum": ["new", "put", "get", "view", "each", "copy"],
                       "description": "new: the result is a container; put: arguments go in; get: the result is an "
                                      "element (or one of \"args\": a default); view: the result is the same container; each: the function argument "
                                      "is called with the elements; copy: the argument's elements go in"},
                "args": _LIST(_ARG), "fn": _ARG,
            },
        }),
        "sites": _LIST({
            "type": "object", "required": ["id", "kind", "call"], "additionalProperties": False,
            "description": "key points and protocol calls: where the scenario's steps come from",
            "properties": {
                "id": _ID, "note": {"type": "string"},
                "kind": {"enum": list(SITE_KINDS),
                         "description": "sync: passed where the code calls it; meta: happens when the future argument "
                                        "completes; send: a one-way message; request: a message whose response is a "
                                        "point too; handle: a message is handled here; reply: the result of a request "
                                        "is ready; propose: a command is proposed (its result is a point too)"},
                "call": _PAT,
                "name": {"type": "object", "additionalProperties": False,
                         "description": "the key point's name: a constant string argument or a fixed text; none: the "
                                        "point is named by its message or command type",
                         "properties": {"arg": _ARG, "text": {"type": "string"}}},
                "payload": _ARG | {"description": "send, request, propose, handle, reply: the message or command"},
                "future": {"type": "integer", "minimum": -2, "description": "meta: the future it follows (-2: the call's result)"},
                "supplier": _ARG | {"description": "a function argument called after the point"},
                "completes": {"type": "boolean", "description": "sync, send, reply, meta, handle: the call returns a future "
                                                               "that completes after the point (normally or with a failure)"},
                "gate": _PAT | {"description": "a call that says the point is enabled: taken as true"},
            },
        }),
        "messages": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "types": _LIST(_PAT | {"description": "classes that are messages (also: what reaches a send's payload)"}),
                "handlers": _LIST({
                    "type": "object", "required": ["id"], "additionalProperties": False,
                    "description": "how messages reach their handlers: a registration call (register + handler + type) "
                                   "or handler methods (method + payload)",
                    "properties": {
                        "id": _ID, "register": _PAT, "handler": _ARG,
                        "type": _ARG | {"description": "the argument naming the message type (a class literal); none: "
                                                       "the handler's parameter type decides"},
                        "match": {"enum": ["type", "package"],
                                  "description": "how a message type matches the class literal: type (the class or a "
                                                 "subtype, default) or package (a message group: the same package)"},
                        "method": _PAT, "payload": {"type": "integer", "minimum": 0}, "note": {"type": "string"},
                    },
                }),
            },
        },
        "commands": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "types": _LIST(_PAT),
                "apply": _LIST({
                    "type": "object", "required": ["id", "method", "command"], "additionalProperties": False,
                    "description": "methods that apply a command of their parameter's type",
                    "properties": {"id": _ID, "method": _PAT, "command": {"type": "integer", "minimum": 0},
                                   "note": {"type": "string"}},
                }),
            },
        },
        "assumptions": _LIST({
            "type": "object", "required": ["id", "kind", "reason"], "additionalProperties": False,
            "description": "facts about trusted (not analyzed) code taken instead of its analysis",
            "properties": {
                "id": _ID, "reason": {"type": "string"},
                "kind": {"enum": ["completing", "proposing", "completed"],
                         "description": "completing: the future these calls return completes after the call; "
                                        "proposing: the call proposes its argument as a command, its future is the "
                                        "result; completed: the futures in these fields are already complete"},
                "call": _PAT, "field": _PAT, "command": _ARG,
            },
        }),
        "guards": {
            "type": "object", "additionalProperties": False,
            "description": "which branch conditions mean something to a protocol (others are not shown)",
            "properties": {
                "attributes": {"type": "boolean", "description": "a call on a message or a command (default true)"},
                "compare": _LIST(_PAT | {"description": "classes whose comparisons are guards (cluster nodes, terms)"}),
                "state": {"type": "boolean", "description": "a call on an object held in a field of the class (default true)"},
                "calls": _LIST(_PAT | {"description": "calls whose result is a guard"}),
            },
        },
        "protocols": _LIST({
            "type": "object", "required": ["name"], "additionalProperties": False,
            "description": "the vertices of a scenario: globs over key point names, message and command types",
            "properties": {"name": _ID, "description": {"type": "string"}, "keypoints": _LIST({"type": "string"}),
                           "messages": _LIST({"type": "string"}), "commands": _LIST({"type": "string"})},
        }),
    },
}


# ---------------------------------------------------------------------------------------------- validation
def validate(doc, schema: dict = SCHEMA, where: str = "") -> list[str]:
    """Errors of a document against the (subset of) JSON Schema used here: type, const, enum, required,
    properties, additionalProperties false, items, pattern, minimum."""
    errs: list[str] = []
    w = where or "set"
    if "anyOf" in schema:
        if any(not validate(doc, sub, w) for sub in schema["anyOf"]):
            return []
        return [f"{w}: must be an argument index or {{\"type\": pattern}}"]
    if "const" in schema and doc != schema["const"]:
        return [f"{w}: must be {schema['const']!r}"]
    if "enum" in schema and doc not in schema["enum"]:
        return [f"{w}: must be one of {', '.join(map(str, schema['enum']))}"]
    t = schema.get("type")
    ok = {"object": dict, "array": list, "string": str, "boolean": bool}.get(t)
    if t == "integer" and (not isinstance(doc, int) or isinstance(doc, bool)):
        return [f"{w}: must be an integer"]
    if ok and not isinstance(doc, ok):
        return [f"{w}: must be {'an' if t[0] in 'ao' else 'a'} {t}"]
    if t == "integer" and "minimum" in schema and doc < schema["minimum"]:
        errs.append(f"{w}: must be ≥ {schema['minimum']}")
    if t == "string" and "pattern" in schema and not re.search(schema["pattern"], doc):
        errs.append(f"{w}: {doc!r} does not match {schema['pattern']}")
    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in doc:
                errs.append(f"{w}: \"{k}\" is required")
        for k, v in doc.items():
            if k in props:
                errs += validate(v, props[k], f"{w}.{k}")
            elif schema.get("additionalProperties") is False:
                errs.append(f"{w}: unknown field \"{k}\" (allowed: {', '.join(props)})")
    if t == "array":
        for i, v in enumerate(doc):
            errs += validate(v, schema.get("items", {}), f"{w}[{i}]")
    return errs


def check(doc: dict) -> list[str]:
    """Schema errors plus what the schema cannot say: patterns compile, ids are unique, each rule names what it needs."""
    errs = validate(doc)
    if errs:
        return errs
    ids: set[str] = set()

    def pat(where, p):
        try:
            re.compile(p)
        except re.error as e:
            errs.append(f"{where}: bad pattern {p!r}: {e}")

    def walk(x, where):
        if isinstance(x, dict):
            if "id" in x and isinstance(x["id"], str) and where.count("[") and not where.endswith("protocols"):
                if x["id"] in ids:
                    errs.append(f"{where}: id {x['id']!r} is used twice")
                ids.add(x["id"])
            for k, v in x.items():
                if k in ("call", "method", "register", "field", "gate") and isinstance(v, str):
                    pat(f"{where}.{k}", v)
                walk(v, f"{where}.{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                if isinstance(v, str) and where.split(".")[-1] in ("opaque", "ignore", "functional", "types", "compare", "calls"):
                    pat(f"{where}[{i}]", v)
                walk(v, f"{where}[{i}]")
    walk(doc, "set")
    for i, h in enumerate((doc.get("messages") or {}).get("handlers", [])):
        if not (h.get("register") and h.get("handler") is not None) and not (h.get("method") and h.get("payload") is not None):
            errs.append(f"set.messages.handlers[{i}]: needs \"register\" + \"handler\", or \"method\" + \"payload\"")
    for i, s in enumerate(doc.get("sites", [])):
        if s["kind"] in ("send", "request", "propose") and s.get("payload") is None:
            errs.append(f"set.sites[{i}]: a {s['kind']} site needs \"payload\"")
        if s["kind"] == "meta" and s.get("future") is None:
            errs.append(f"set.sites[{i}]: a meta site needs \"future\"")
    for i, a in enumerate(doc.get("assumptions", [])):
        need = "field" if a["kind"] == "completed" else "call"
        if not a.get(need):
            errs.append(f"set.assumptions[{i}]: a {a['kind']} assumption needs \"{need}\"")
        if a["kind"] == "proposing" and a.get("command") is None:
            errs.append(f"set.assumptions[{i}]: a proposing assumption needs \"command\"")
    for i, o in enumerate((doc.get("futures") or {}).get("ops", [])):
        if o["op"] in ("callback", "async", "either") and o.get("fn") is None:
            errs.append(f"set.futures.ops[{i}]: a {o['op']} op needs \"fn\"")
    return errs


# ---------------------------------------------------------------------------------------------- merging
LISTS = ("tasks", "listeners", "containers", "sites", "assumptions", "protocols")
NESTED = {"futures": ("types", "ops"), "messages": ("types", "handlers"), "commands": ("types", "apply"),
          "analyze": ("opaque", "ignore", "functional"), "guards": ("compare", "calls")}


def merge(base: dict, top: dict) -> dict:
    """top over base: lists of rules join (a rule of top replaces one of base with the same id), scalars of top win."""
    out = json.loads(json.dumps(base))

    def join(a: list, b: list) -> list:
        keyed = {x.get("id") or x.get("name"): x for x in b if isinstance(x, dict)}
        res = [x for x in a if not (isinstance(x, dict) and (x.get("id") or x.get("name")) in keyed)]
        res += [x for x in b if not (not isinstance(x, dict) and x in res)]
        return res
    for k in LISTS:
        if k in top:
            out[k] = join(out.get(k, []), top[k])
    for k, subs in NESTED.items():
        if k in top:
            o = out.setdefault(k, {})
            for kk, v in top[k].items():
                o[kk] = join(o.get(kk, []), v) if kk in subs else v
    for k in ("name", "description", "language"):
        if k in top:
            out[k] = top[k]
    return out


class SemSets:
    """Packs (from language plugins) and the named sets of each project."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.packs: dict[str, dict] = {}

    def add_pack(self, doc: dict) -> None:
        errs = check(doc)
        if errs:
            raise ValueError(f"pack {doc.get('name')}: " + "; ".join(errs))
        self.packs[doc["name"]] = doc

    def remove_pack(self, name: str) -> None:
        self.packs.pop(name, None)

    def user_dir(self, root: str) -> Path:
        key = hashlib.sha1(os.path.normcase(os.path.realpath(root)).encode()).hexdigest()[:12]
        return self.data_dir / key / "semantics"

    def dirs(self, root: str) -> list[tuple[str, Path]]:
        return [("repo", Path(root) / ".nspace" / "semantics"), ("user", self.user_dir(root))]

    def list(self, root: str) -> list[dict]:
        out: dict[str, dict] = {}
        for where, d in self.dirs(root):
            for f in sorted(d.glob("*.json")) if d.is_dir() else []:
                try:
                    doc = json.loads(f.read_text(encoding="utf-8"))
                    info = {"description": doc.get("description", ""), "extends": doc.get("extends", []),
                            "errors": check(doc)}
                except (OSError, ValueError) as e:
                    info = {"errors": [str(e)]}
                out[f.stem] = {"name": f.stem, "where": where, "file": str(f), **info}
        packs = [{"name": n, "where": "pack", "description": p.get("description", ""), "extends": p.get("extends", []),
                  "errors": []} for n, p in self.packs.items()]
        return packs + list(out.values())

    def file(self, root: str, name: str) -> Path | None:
        for _, d in reversed(self.dirs(root)):
            f = d / f"{name}.json"
            if f.is_file():
                return f
        return None

    def get(self, root: str, name: str) -> dict:
        if name in self.packs and not self.file(root, name):
            return self.packs[name]
        f = self.file(root, name)
        if not f:
            raise LookupError(f"no semantics set {name!r} (sets: {', '.join(x['name'] for x in self.list(root)) or 'none'})")
        return json.loads(f.read_text(encoding="utf-8"))

    def put(self, root: str, doc: dict, where: str = "user") -> Path:
        doc = {"schema": VERSION, **doc}
        errs = check(doc)
        if errs:
            raise ValueError("; ".join(errs))
        for e in doc.get("extends", []):
            if e != doc["name"] and e not in self.packs and not self.file(root, e):
                raise ValueError(f"set.extends: no pack or set {e!r}")
        d = dict(self.dirs(root))[where]
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{doc['name']}.json"
        f.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return f

    def delete(self, root: str, name: str, where: str = "user") -> bool:
        f = dict(self.dirs(root))[where] / f"{name}.json"
        if f.is_file():
            f.unlink()
            return True
        return False

    def resolve(self, root: str, name: str, _seen: tuple = ()) -> dict:
        """The set with everything it extends merged in (packs first, in order), validated."""
        if name in _seen:
            raise ValueError(f"semantics sets extend each other in a loop: {' -> '.join(_seen + (name,))}")
        doc = self.get(root, name)
        errs = check(doc)
        if errs:
            raise ValueError(f"set {name}: " + "; ".join(errs))
        out: dict = {"schema": VERSION, "name": name}
        for e in doc.get("extends", []):
            out = merge(out, self.resolve(root, e, _seen + (name,)))
        out = merge(out, doc)
        out["name"] = name
        out["sources"] = [*(_sources(self, root, doc, _seen + (name,)))]
        return out


def _sources(ss: SemSets, root: str, doc: dict, seen: tuple) -> list[str]:
    out = []
    for e in doc.get("extends", []):
        if e in seen:
            continue
        out += _sources(ss, root, ss.get(root, e), seen + (e,))
        out.append(e)
    return out


def get(service) -> SemSets:
    s = getattr(service, "semsets", None)
    if s is None:
        s = SemSets(service.config.data_dir / "analysis")
        service.semsets = s
    return s
