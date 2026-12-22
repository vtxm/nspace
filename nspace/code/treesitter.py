"""Symbols from source text: tree-sitter for registered grammars, simple headings/keys for md/toml/json/yaml.

Ported from vimconf's bin/index.py (same rules: declarations, bases of types, parameter types of methods,
usage categories, method overload matching, index-based type hierarchy).

Positions: `line` 1-based; `col` 1-based in UTF-16 code units (as LSP and VS Code count). `begin`/`end` are the
lines of the whole declaration.

Parsing runs in worker processes (see `parse_many`); grammars are given to the workers as (extension, module,
factory) tuples so a language plugin can add one without code here.
"""
from __future__ import annotations

import importlib
import re
from collections import deque

TYPES = {
    "class_declaration", "abstract_class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration", "object_declaration", "class_definition",
    "type_alias_declaration", "companion_object",
}
METHODS = {
    "method_declaration", "constructor_declaration", "annotation_type_element_declaration", "method_definition",
    "function_declaration", "function_definition", "generator_function_declaration", "secondary_constructor",
}
FIELDS = {
    "field_declaration", "property_declaration", "public_field_definition", "required_parameter",
    "constant_declaration", "enum_constant",
}
HEADINGS = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
KEYS = re.compile(r'^\s*["\']?([\w.-]+)["\']?\s*[:=]')
WORD = re.compile(r"[\w$]+")
SIMPLE = {".md", ".markdown", ".toml", ".json", ".yaml", ".yml"}
TEXT_PARSERS = {".tla": "nspace.code.tla"}     # extension -> a module with symbols(text) (its VERSION: see index)

_parsers: dict = {}
_grammars: dict[str, tuple[str, str]] = {}


def init_worker(grammars: dict[str, tuple[str, str]]) -> None:
    _grammars.clear()
    _grammars.update(grammars)
    _parsers.clear()


def _parser(ext: str):
    if ext in _parsers:
        return _parsers[ext]
    p = None
    if ext in _grammars:
        try:
            from tree_sitter import Language, Parser
            module, factory = _grammars[ext]
            lang = Language(getattr(importlib.import_module(module), factory)())
            p = Parser(lang)
        except Exception:  # noqa: BLE001 - grammar not installed: no symbols for this extension
            p = None
    _parsers[ext] = p
    return p


def utf16_col(line_bytes: bytes, byte_col: int) -> int:
    s = line_bytes[:byte_col].decode("utf-8", "replace")
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def _children(node, types):
    return [c for c in node.named_children if c.type in types]


def _bases(node) -> list[str]:
    headers = {"superclass", "super_interfaces", "extends_interfaces", "delegation_specifier", "delegation_specifiers",
               "class_heritage", "argument_list"}
    names = []
    for header in _children(node, headers):
        stack = [header]
        while stack:
            part = stack.pop()
            if part.type in {"type_arguments", "value_arguments"}:
                continue
            if part.type in {"type_identifier", "identifier", "simple_identifier", "user_type", "generic_type",
                             "scoped_type_identifier", "member_expression"}:
                found = WORD.findall(part.text.decode().split("<", 1)[0].split("(", 1)[0])
                if found:
                    names.append(found[-1])
            else:
                stack.extend(reversed(part.named_children))
    return names


VIS = ("public", "protected", "private", "internal")


def _mods(node, ext: str, name: str) -> tuple[list[str], str]:
    """The modifiers of a declaration (no annotations) and its visibility, as IDEA shows it in File Structure:
    public | protected | private | package (Java's default) | internal (Kotlin). Implicit ones count: members of a
    Java interface are public, Kotlin's default is public, a Python / JS name with a leading _ is private."""
    words: list[str] = []
    for m in _children(node, {"modifiers"}):
        words += [w for w in m.text.decode("utf-8", "replace").split() if not w.startswith("@") and w.isalpha()]
    vis = next((w for w in words if w in VIS), "")
    if not vis:
        if ext == ".java":
            p, inside_interface = node.parent, False
            while p is not None and p.type not in ("class_body", "interface_body", "enum_body", "annotation_type_body", "program"):
                p = p.parent
            inside_interface = p is not None and p.type in ("interface_body", "annotation_type_body")
            vis = "public" if inside_interface else "package"
        elif ext in (".kt", ".kts"):
            vis = "public"
        else:
            vis = "private" if name.startswith("_") and not (name.startswith("__") and name.endswith("__")) else "public"
    return words, vis


def _subkind(node, kind: str) -> str:
    """class | interface | enum | record | annotation | object for a type; method | constructor for a method."""
    t = node.type
    if kind == "type":
        for k in ("interface", "enum", "record", "annotation", "object"):
            if k in t:
                return k
        if t == "class_declaration" and any(c.type == "interface" for c in node.children):   # Kotlin: interface X
            return "interface"
        return "class"
    if kind == "method":
        return "constructor" if "constructor" in t else "method"
    return kind


def _names(node):
    name = node.child_by_field_name("name")
    if name:
        return [name]
    if node.type in FIELDS:
        return [n for d in _children(node, {"variable_declarator", "variable_declaration"}) for n in _names(d)]
    return _children(node, {"identifier", "simple_identifier", "type_identifier"})[:1]


def _simple(ext: str, text: str) -> list[dict]:
    rows = []
    md = ext in (".md", ".markdown")
    for number, line in enumerate(text.splitlines(), 1):
        h = HEADINGS.match(line)
        k = KEYS.match(line) if not md else None
        if h or k:
            m = h or k
            g = 2 if h else 1
            rows.append(dict(name=m[g], qualified=m[g], kind="heading" if h else "field", line=number, end=number,
                             begin=number, col=len(line[:m.start(g)]) + 1, depth=len(h[1]) - 1 if h else 0,
                             owner="", container="", bases=[], types=[]))
    return rows


def _ext(path: str) -> str:
    return ("." + path.rsplit(".", 1)[-1].lower()) if "." in path.rsplit("/", 1)[-1] else ""


def symbols(path: str, text: str) -> list[dict]:
    return symbols_refs(path, text)[0]


def symbols_refs(path: str, text: str) -> tuple[list[dict], dict | None]:
    """The declarations of a file and, for Java, what its code refers to (nspace.code.javarefs) - one parse."""
    ext = _ext(path)
    if ext in TEXT_PARSERS:                     # languages read without a grammar (TLA+)
        return importlib.import_module(TEXT_PARSERS[ext]).symbols(text), None
    parser = _parser(ext)
    if parser is None:
        return (_simple(ext, text) if ext in SIMPLE else []), None
    data = text.encode("utf-8")
    root = parser.parse(data).root_node
    refs = None
    if ext == ".java":
        from nspace.code.javarefs import extract_tree
        refs = extract_tree(root, data)
    return _symbols(ext, root, data), refs


def _symbols(ext: str, root, data: bytes) -> list[dict]:
    lines = data.split(b"\n")
    rows = []
    stack = [(root, [], "")]
    while stack:
        node, scopes, owner = stack.pop()
        kind = "type" if node.type in TYPES else "method" if node.type in METHODS else "field" if node.type in FIELDS else ""
        if kind == "field" and scopes and scopes[-1][1] == "method":
            kind = ""
        names = _names(node) if kind else []
        if names:
            params = node.child_by_field_name("parameters")
            if params is None:
                params = next(iter(_children(node, {"function_value_parameters"})), None)
            ptypes = []
            if params is not None:
                for prm in _children(params, {"formal_parameter", "spread_parameter", "parameter"}):
                    pt = prm.child_by_field_name("type")
                    if pt is None:
                        pt = next(iter(_children(prm, {"user_type", "nullable_type", "function_type"})), None)
                    ptypes.append(pt.text.decode() if pt is not None else "")
            value = ""
            for name in names:
                value = name.text.decode().strip("`")
                qualified = ".".join([p for p, _ in scopes] + [value])
                r, c = name.start_point
                rows.append(dict(name=value, qualified=qualified, kind=kind, line=r + 1,
                                 col=utf16_col(lines[r], c) + 1 if r < len(lines) else c + 1,
                                 begin=node.start_point[0] + 1, end=node.end_point[0] + 1, depth=len(scopes),
                                 owner=owner, container=".".join(p for p, _ in scopes), types=ptypes,
                                 bases=_bases(node) if kind == "type" else [],
                                 **dict(zip(("mods", "vis"), _mods(node, ext, value))),
                                 sub=_subkind(node, kind)))
            if kind in ("type", "method") and value:
                scopes = scopes + [(value, kind)]
            if kind == "type" and value:
                owner = ".".join(p for p, _ in scopes)
        stack.extend((ch, scopes, owner) for ch in reversed(node.named_children))
    rows.sort(key=lambda r: (r["line"], r["col"]))
    return rows


def parse_many(items: list[tuple[str, str, str]]) -> list[tuple[str, list[dict] | None, str | None, dict | None]]:
    """[(oid, path, text)] -> [(oid, symbols, error, refs)]; refs: a Java file's (nspace.code.javarefs), else None.
    Runs in a worker process."""
    out = []
    for oid, path, text in items:
        try:
            out.append((oid, *_pair(symbols_refs(path, text))))
        except Exception as e:  # noqa: BLE001
            out.append((oid, None, f"{type(e).__name__}: {e}", None))
    return out


def _pair(sr):
    return sr[0], None, sr[1]


# ---------------------------------------------------------------------------------------------- usages
def usage_kind(line: str, start: int, end: int) -> str:
    stripped = line.lstrip()
    if stripped.startswith(("import ", "from ", "package ", "EXTENDS ", "INSTANCE ")):
        return "Imports and packages"
    if stripped.startswith(("//", "#", "/*", "*", "\\*", "(*")):
        return "Comments"
    following = line[end:].lstrip()
    if re.match(r"(?:[+\-*/%]?=(?!=)|\+\+|--|'|:=)", following):     # x' = (TLA+), x := (PlusCal) too
        return "Writes"
    if following.startswith("("):
        return "Calls"
    if re.search(r"\b(?:extends|implements|new|is|as)\s+$", line[:start]) or line[:start].rstrip().endswith(":"):
        return "Type references"
    return "Reads and other references"


def method_matches(left: list[str], right: list[str]) -> bool:
    def tname(v):
        simple = v.strip().rstrip("?").rsplit(".", 1)[-1].lower()
        return {"integer": "int", "character": "char", "unit": "void"}.get(simple, simple)
    return len(left) == len(right) and all(
        not a or not b or tname(a) == tname(b) or re.fullmatch(r"[A-Z]", a) or re.fullmatch(r"[A-Z]", b)
        for a, b in zip(left, right))


def hierarchy(types: list[dict], methods: list[dict], local: list[dict], kind: str, line: int, word: str) -> list[dict]:
    """Parents / children by declared bases (no semantic analysis: same-named types may mix)."""
    containing = [r for r in local if r["kind"] in ("type", "method") and r["begin"] <= line <= r["end"]]
    declared = next((r for r in reversed(containing) if r["name"] == word), None)
    named = [r for r in types if r["name"] == word]
    targets = [declared] if declared else (named or containing[-1:])
    results, seen = [], set()
    for target in targets:
        is_method = target["kind"] == "method"
        owner = next((r for r in types if r["path"] == target["path"] and r["qualified"] == target["owner"]), None) \
            if is_method else target
        if owner is None:
            continue
        for direction in ("Parents", "Children"):
            if kind == "parent" and direction != "Parents" or kind == "implementation" and direction != "Children":
                continue
            pending = deque([(owner, 0)])
            visited = {(owner["path"], owner["line"])}
            while pending:
                base, depth = pending.popleft()
                for r in types:
                    key = (r["path"], r["line"])
                    related = r["name"] in base["bases"] if direction == "Parents" else base["name"] in r["bases"]
                    if not related or key in visited:
                        continue
                    visited.add(key)
                    pending.append((r, depth + 1))
                    matches = [r]
                    if is_method:
                        matches = [m for m in methods if m["path"] == r["path"] and m["owner"] == r["qualified"]
                                   and m["name"] == target["name"] and method_matches(m["types"], target["types"])]
                    for m in matches:
                        k = (direction, m["path"], m["line"], m["col"])
                        if k not in seen:
                            seen.add(k)
                            results.append(dict(m, direction=direction, depth=depth))
    return results


def parse_with(grammars: dict[str, tuple[str, str]], items: list[tuple[str, str, str]]):
    """Worker entry point: (re)load grammars when the set changed, then parse."""
    if grammars != _grammars:
        init_worker(grammars)
    return parse_many(items)
