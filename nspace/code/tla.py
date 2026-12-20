"""TLA+ symbols for the index, without a grammar: modules (EXTENDS as their bases), CONSTANTS / VARIABLES, operator
and function definitions (LOCAL ones private, LET ones inside their definition), theorems, INSTANCE definitions, and
PlusCal inside its (* --algorithm ... *) comment: the algorithm, its variables, procedures, macros, processes,
labels and define-block definitions. Definition, usages, structure and Go to Symbol use them as any language's.

Rows as treesitter.symbols(): line 1-based, col 1-based in UTF-16 units, begin/end the lines of the whole thing.
"""
from __future__ import annotations

import bisect
import re

VERSION = "tla1"          # changes when these rules change: the index parses .tla files again

KEYWORDS = set("""MODULE EXTENDS CONSTANT CONSTANTS VARIABLE VARIABLES ASSUME ASSUMPTION AXIOM THEOREM LEMMA COROLLARY
PROPOSITION LOCAL INSTANCE WITH LET IN IF THEN ELSE CASE OTHER CHOOSE EXCEPT DOMAIN SUBSET UNION ENABLED UNCHANGED
RECURSIVE LAMBDA PROOF BY QED OBVIOUS OMITTED USE HIDE DEFINE DEF DEFS HAVE PICK SUFFICES TAKE WITNESS STATE ACTION
TEMPORAL NEW ONLY PROVE TRUE FALSE BOOLEAN STRING""".split())
PCAL_SECTIONS = r"begin|define|macro|procedure|process|fair|end"

_ALG = re.compile(r"--(?:fair[ \t]+)?algorithm\b")
_END_ALG = re.compile(r"end[ \t]+algorithm\b")
_MODULE = re.compile(r"^[ \t]*-{4,}[ \t]*MODULE[ \t]+([A-Za-z_]\w*)", re.M)
_MODULE_END = re.compile(r"^[ \t]*={4,}", re.M)
_DEF = re.compile(r"^([ \t]*)(LOCAL[ \t]+)?([A-Za-z_]\w*)[ \t]*(\([^)\n]*\)|\[[^\]\n]*\])?[ \t]*==(?!=)", re.M)
_LET_DEF = re.compile(r"\bLET[ \t]+([A-Za-z_]\w*)[ \t]*(\([^)\n]*\)|\[[^\]\n]*\])?[ \t]*==(?!=)")
_THEOREM = re.compile(r"^[ \t]*(?:THEOREM|LEMMA|COROLLARY|PROPOSITION|AXIOM|ASSUME|ASSUMPTION)[ \t]+([A-Za-z_]\w*)[ \t]*==", re.M)
_DECL = re.compile(r"^[ \t]*(CONSTANTS?|VARIABLES?)\b", re.M)
_EXTENDS = re.compile(r"^[ \t]*EXTENDS\b([^\n]*(?:\n[ \t]+[^\n]*)*)", re.M)
_INSTANCE = re.compile(r"[ \t]*INSTANCE\b")           # matched at a position (.match(s, pos))
_P_ALG = re.compile(r"--(?:fair[ \t]+)?algorithm[ \t]+([A-Za-z_]\w*)")
_P_PROC = re.compile(r"\b(procedure|macro)[ \t]+([A-Za-z_]\w*)")
_P_PROCESS = re.compile(r"\bprocess[ \t]*\(?[ \t]*([A-Za-z_]\w*)")
_P_LABEL = re.compile(r"(?:^|[;{}])[ \t]*([A-Za-z_]\w*)[ \t]*:(?![=:])", re.M)
_P_VARS = re.compile(r"\bvariables?\b")
_P_DEF = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]*(\([^)\n]*\)|\[[^\]\n]*\])?[ \t]*==(?!=)", re.M)
_IDENT = re.compile(r"[ \t\n]*([A-Za-z_]\w*)")


def masks(text: str) -> tuple[str, str]:
    """(tla, pcal): the text with what is not code blanked (newlines kept, offsets as in the text). tla: comments and
    strings blanked; pcal: only the PlusCal algorithms (in comments), their own comments and strings blanked."""
    n = len(text)
    t, p = list(text), [" " if c != "\n" else "\n" for c in text]
    i, depth, pcal, pdepth = 0, 0, False, 0

    def blank(a, b, keep_p=False):
        for k in range(a, b):
            if text[k] != "\n":
                t[k] = " "
                if not keep_p:
                    p[k] = " "
    while i < n:
        c2 = text[i:i + 2]
        if depth == 0:
            if c2 == "\\*":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank(i, j)
                i = j
            elif c2 == "(*":
                depth = 1
                blank(i, i + 2)
                i += 2
            elif text[i] == '"':
                j = _string_end(text, i)
                blank(i, j)
                i = j
            else:
                i += 1
            continue
        if not pcal:                                     # inside a comment
            m = _ALG.match(text, i)
            if m:
                pcal, pdepth = True, depth
                blank(i, m.end(), keep_p=True)
                for k in range(i, m.end()):
                    p[k] = text[k]
                i = m.end()
            elif c2 == "(*":
                depth += 1
                blank(i, i + 2)
                i += 2
            elif c2 == "*)":
                depth -= 1
                blank(i, i + 2)
                i += 2
            else:
                blank(i, i + 1)
                i += 1
            continue
        # PlusCal: code (in the pcal mask) until `end algorithm`, its own comments and strings blanked
        if depth > pdepth:                               # a comment inside the algorithm
            if c2 == "(*":
                depth += 1
            elif c2 == "*)":
                depth -= 1
            blank(i, i + (2 if c2 in ("(*", "*)") else 1))
            i += 2 if c2 in ("(*", "*)") else 1
            continue
        if c2 == "*)":                                   # the comment that holds the algorithm ends
            pcal = False
            depth -= 1
            blank(i, i + 2)
            i += 2
        elif c2 == "(*":
            depth += 1
            blank(i, i + 2)
            i += 2
        elif c2 == "\\*":
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text[i] == '"':
            j = _string_end(text, i)
            blank(i, j)
            i = j
        else:
            m = _END_ALG.match(text, i)
            j = m.end() if m else i + 1
            for k in range(i, j):
                if text[k] != "\n":
                    t[k] = " "
                p[k] = text[k]
            if m:
                pcal = False
            i = j
    return "".join(t), "".join(p)


def _string_end(text: str, i: int) -> int:
    j = i + 1
    while j < len(text) and text[j] not in '"\n':
        j += 2 if text[j] == "\\" else 1
    return min(len(text), j + 1)


def _split_top(s: str, seps: str) -> list[tuple[int, str]]:
    """Pieces of s split at the separators outside brackets: [(offset, piece)]."""
    out, depth, start = [], 0, 0
    for k, ch in enumerate(s):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>" and depth:
            depth -= 1
        elif ch in seps and depth == 0:
            out.append((start, s[start:k]))
            start = k + 1
    out.append((start, s[start:]))
    return out


def symbols(text: str) -> list[dict]:
    tm, pm = masks(text)
    starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def pos(off: int) -> tuple[int, int]:
        ln = bisect.bisect_right(starts, off) - 1
        return ln + 1, len(text[starts[ln]:off].encode("utf-16-le")) // 2 + 1
    rows: list[dict] = []

    def add(name, off, kind, sub, begin=None, end=None, depth=0, owner="", container="", bases=None, vis="public", mods=None):
        line, col = pos(off)
        rows.append(dict(name=name, qualified=".".join(x for x in (container, name) if x), kind=kind, line=line, col=col,
                         begin=begin or line, end=end or line, depth=depth, owner=owner, container=container,
                         bases=bases or [], types=[], mods=mods or [], vis=vis, sub=sub))
        return rows[-1]

    # modules: header ---- MODULE M ---- to its ==== (modules nest)
    mods, stack = [], []
    for m in sorted(list(_MODULE.finditer(tm)) + list(_MODULE_END.finditer(tm)), key=lambda m: m.start()):
        if m.re is _MODULE:
            stack.append(m)
        elif stack:
            mods.append((stack.pop(), m))
    mods += [(s, None) for s in stack]
    last_line = len(starts)
    mod_rows = []
    for head, tail in mods:
        end = pos(tail.start())[0] if tail else last_line
        r = add(head.group(1), head.start(1), "type", "module", begin=pos(head.start())[0], end=end)
        r["_span"] = (head.start(), tail.end() if tail else len(text))
        mod_rows.append(r)
    mod_rows.sort(key=lambda r: r["_span"][0])

    def module_at(off: int) -> dict | None:
        inside = [r for r in mod_rows if r["_span"][0] <= off < r["_span"][1]]
        return max(inside, key=lambda r: r["_span"][0]) if inside else None

    def scope(off: int) -> tuple[str, int]:
        md = module_at(off)
        return (md["qualified"], md["depth"] + 1) if md else ("", 0)
    for r in mod_rows:                                   # nested modules: inside their parent
        a = r["_span"][0]
        parent = max((x for x in mod_rows if x is not r and x["_span"][0] < a < x["_span"][1]), key=lambda x: x["_span"][0], default=None)
        if parent:
            r.update(depth=parent["depth"] + 1, container=parent["qualified"], owner=parent["qualified"],
                     qualified=f"{parent['qualified']}.{r['name']}")
    for m in _EXTENDS.finditer(tm):
        md = module_at(m.start())
        if md is not None and not md["bases"]:
            md["bases"] = [x.strip() for x in m.group(1).split(",") if x.strip()]

    # top-level items (their order gives each its last line)
    tops: list[dict] = []
    for m in _DECL.finditer(tm):
        sub = "constant" if m.group(1).startswith("C") else "variable"
        rest, k = "", m.end()
        while k < len(tm):                               # the list goes on while a line ends with a comma
            j = tm.find("\n", k)
            j = len(tm) if j < 0 else j
            rest += tm[k:j] + "\n"
            k = j + 1
            if not tm[m.end():j].rstrip().endswith(","):
                break
        cont, depth = scope(m.start())
        for o, piece in _split_top(rest, ","):
            im = _IDENT.match(piece)
            if im and im.group(1) not in KEYWORDS:
                tops.append(add(im.group(1), m.end() + o + im.start(1), "field", sub, depth=depth, owner=cont, container=cont))
    top_indent = min((len(m.group(1).expandtabs()) for m in _DEF.finditer(tm) if m.group(3) not in KEYWORDS), default=0)
    current: dict | None = None
    for m in sorted(list(_DEF.finditer(tm)) + list(_THEOREM.finditer(tm)), key=lambda m: m.start()):
        if m.re is _THEOREM:
            cont, depth = scope(m.start())
            current = add(m.group(1), m.start(1), "method", "theorem", depth=depth, owner=cont, container=cont)
            tops.append(current)
            continue
        name = m.group(3)
        if name in KEYWORDS:
            continue
        cont, depth = scope(m.start())
        local = bool(m.group(2))
        sub = "function" if (m.group(4) or "").startswith("[") else "operator"
        if _INSTANCE.match(tm, m.end()):
            sub = "instance"
        if len(m.group(1).expandtabs()) > top_indent and current is not None:     # a LET definition: inside its own
            add(name, m.start(3), "method", sub, depth=current["depth"] + 1, owner=cont, container=current["qualified"])
            continue
        current = add(name, m.start(3), "method", sub, depth=depth, owner=cont, container=cont,
                      vis="private" if local else "public", mods=["LOCAL"] if local else [])
        tops.append(current)
    for m in _LET_DEF.finditer(tm):                      # LET f == ... on the line of LET
        cont, _ = scope(m.start())
        holder = max((r for r in tops if r["kind"] == "method" and pos(m.start())[0] >= r["line"]), key=lambda r: r["line"], default=None)
        add(m.group(1), m.start(1), "method", "operator", depth=(holder["depth"] + 1) if holder else 1, owner=cont,
            container=holder["qualified"] if holder else cont)

    # PlusCal
    for am in _P_ALG.finditer(pm):
        a0 = am.start()
        a1 = (_END_ALG.search(pm, a0) or re.compile(r"\Z").search(pm)).end()
        cont, depth = scope(a0)
        alg = add(am.group(1), am.start(1), "type", "algorithm", begin=pos(a0)[0], end=pos(a1)[0], depth=depth,
                  owner=cont, container=cont)
        inner = dict(depth=depth + 1, owner=alg["qualified"], container=alg["qualified"])
        for m in _P_PROC.finditer(pm, a0, a1):
            add(m.group(2), m.start(2), "method", m.group(1), **inner)
        for m in _P_PROCESS.finditer(pm, a0, a1):
            if not re.search(r"\bend[ \t]+$", pm[max(a0, m.start() - 8):m.start()]):
                add(m.group(1), m.start(1), "method", "process", **inner)
        for m in _P_LABEL.finditer(pm, a0, a1):
            if m.group(1) not in KEYWORDS and not re.fullmatch(PCAL_SECTIONS, m.group(1)):
                add(m.group(1), m.start(1), "field", "label", **inner)
        for m in _P_VARS.finditer(pm, a0, a1):
            nxt = re.compile(rf"\b(?:{PCAL_SECTIONS})\b").search(pm, m.end(), a1)
            seg = pm[m.end():nxt.start() if nxt else a1]
            for o, piece in _split_top(seg, ",;"):
                im = _IDENT.match(piece)
                if im and re.match(r"[ \t\n]*(=|\\in\b)", piece[im.end():]):
                    add(im.group(1), m.end() + o + im.start(1), "field", "variable", **inner)
        for m in _P_DEF.finditer(pm, a0, a1):
            if m.group(1) not in KEYWORDS:
                add(m.group(1), m.start(1), "method", "operator", **inner)

    # the last line of a top-level item: the line before the next one (its trailing blank lines left out)
    lines = tm.split("\n")                              # code only: trailing comments are not the item's
    bounds = sorted({r["line"] for r in tops} | {r["end"] for r in mod_rows} | {r["line"] for r in mod_rows})
    for r in tops:
        k = bisect.bisect_right(bounds, r["line"])
        end = (bounds[k] - 1) if k < len(bounds) else last_line
        while end > r["line"] and not lines[end - 1].strip():
            end -= 1
        r["end"] = end
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: (r["line"], r["col"])):
        r.pop("_span", None)
        if (r["line"], r["col"]) not in seen:
            seen.add((r["line"], r["col"]))
            out.append(r)
    return out
