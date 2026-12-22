"""References, our own index (as IDEA's), common to every language that has a reader of them: what each file declares
(facts), its types by qualified name, and what each name in its code refers to (refs) - see patches/p0003_refs.py.

A language's module (LANGS) gives: LANG, VERSION, EXTS, extract_tree(root, data) -> {"ctx", "types", "refs"},
qnames(out), a Resolver(types, load_facts), match(resolver, target, oid, name, ref) and declaration_at(...).
Rows of a file depend on its content only; what a name refers to across files is resolved at query time - a changed
file is read again alone, nothing else is invalidated."""
from __future__ import annotations

import importlib
import json

LANGS = {".java": "nspace.code.javarefs"}


def module_for(path: str):
    ext = ("." + path.rsplit(".", 1)[-1].lower()) if "." in path.rsplit("/", 1)[-1] else ""
    m = LANGS.get(ext)
    return importlib.import_module(m) if m else None


def versions() -> dict[str, int]:
    return {importlib.import_module(m).LANG: importlib.import_module(m).VERSION for m in set(LANGS.values())}


def rows(oid: str, path: str, out: dict | None) -> tuple[list, list, list]:
    """A parsed file -> (facts rows, qnames rows, refs rows)."""
    mod = module_for(path)
    if mod is None:
        return [], [], []
    if out is None:                                # not readable: an empty row, not read again
        return [(oid, mod.LANG, mod.VERSION, json.dumps({"ctx": {"pkg": "", "imports": []}, "types": [], "d": []}))], [], []
    facts = [(oid, mod.LANG, mod.VERSION, json.dumps({"ctx": out["ctx"], "types": out["types"], "d": out.get("d", [])}, separators=(",", ":")))]
    q = [(name, oid, i) for name, i in mod.qnames(out)]
    r = [(oid, name, json.dumps(v, separators=(",", ":"))) for name, v in out["refs"].items()]
    return facts, q, r


def write(c, facts, qn, refs) -> None:
    oids = list({f[0] for f in facts})
    for i in range(0, len(oids), 500):
        part = oids[i:i + 500]
        marks = ",".join("?" * len(part))
        for t in ("facts", "qnames", "refs"):
            c.execute(f"DELETE FROM {t} WHERE oid IN ({marks})", part)
    c.executemany("INSERT INTO facts (oid, lang, version, data) VALUES (?,?,?,?)", facts)
    c.executemany("INSERT INTO qnames (qname, oid, idx) VALUES (?,?,?)", qn)
    c.executemany("INSERT INTO refs (oid, name, refs) VALUES (?,?,?)", refs)
