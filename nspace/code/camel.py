"""Name matching as IDEA's Go to Class / File / Symbol (CamelHumps).

The pattern is matched against the starts of the name's words: `RMana` finds Raft*Mana*ger, not cluste*rMana*gement;
`CMGM` finds *C*luster*M*anagement*G*roup*M*anager; `nPE` finds *N*ull*P*ointer*E*xception.
- An uppercase letter of the pattern starts a word of the name (a word starts at the name's start, at an uppercase
  letter, at a digit after a letter, after `_ . - $ /` and spaces).
- A lowercase letter continues the word matched so far, or starts a word (case ignored): `clMan`, `clusman`.
- The first letter starts a word too; `*` or a space before a letter lets it match anywhere (`*mana` finds
  cluster*Mana*gement and also *mana* inside a word).
Better matches come first: the whole name, the name's start, words in a row, exact case, a shorter name.

The same rules are in the window (app.js camelMatch) for its own lists (F12, recent files, actions).
"""
from __future__ import annotations

import re
from functools import lru_cache

SEPARATORS = set("_.-$/\\ :<>()")


def word_starts(name: str) -> list[bool]:
    out = []
    for i, ch in enumerate(name):
        if i == 0:
            out.append(True)
            continue
        prev = name[i - 1]
        out.append(prev in SEPARATORS
                   or (ch.isupper() and (prev.islower() or prev.isdigit()))
                   or (ch.isupper() and prev.isupper() and i + 1 < len(name) and name[i + 1].islower())
                   or (ch.isdigit() and not prev.isdigit())
                   or (ch.isalpha() and prev.isdigit()))
    return out


def parse(pattern: str) -> tuple[tuple[str, bool], ...]:
    """The pattern's letters, each with `anywhere` (after * or a space)."""
    out, anywhere = [], False
    for ch in pattern:
        if ch in "* ":
            anywhere = True
            continue
        out.append((ch, anywhere or not ch.isalnum()))      # `.` `_` `/` of the pattern: anywhere after
        anywhere = False
    return tuple(out)


def match(pattern: str, name: str) -> tuple[int, tuple[int, ...]] | None:
    """(score, positions of the matched letters) or None."""
    pat = parse(pattern)
    if not pat:
        return (0, ())
    if len(pat) > len(name):
        return None
    starts = word_starts(name)
    low = name.lower()
    n = len(name)

    @lru_cache(maxsize=None)
    def best(pi: int, prev: int):
        if pi == len(pat):
            return (0, ())
        c, anywhere = pat[pi]
        cl, up = c.lower(), c.isupper()
        top = None
        j0 = prev + 1
        for j in range(j0, n - (len(pat) - pi) + 1):
            if low[j] != cl:
                continue
            cont = pi > 0 and j == j0
            if up and not (starts[j] or name[j] == c):
                continue
            if not (cont or starts[j] or anywhere):
                continue
            rest = best(pi + 1, j)
            if rest is None:
                continue
            s = 1 + (4 if starts[j] else 0) + (1 if name[j] == c else 0) + (3 if cont else 0) + (12 if j == 0 else 0)
            cand = (s + rest[0], (j, *rest[1]))
            if top is None or cand[0] > top[0]:
                top = cand
        return top

    return best(0, -1)


def rank(pattern: str, name: str) -> tuple | None:
    """A sort key (smaller is better) or None when the name does not match."""
    m = match(pattern, name)
    if m is None:
        return None
    p = pattern.strip("* ")
    exact = name == p or name.lower() == p.lower()
    prefix = name.lower().startswith(p.lower())
    return (not exact, not prefix, -m[0], len(name), name)


def like_pattern(pattern: str) -> str:
    """A cheap SQL prefilter: the pattern's letters in order (LIKE, case ignored)."""
    esc = lambda ch: "\\" + ch if ch in "%_\\" else ch  # noqa: E731
    return "%" + "%".join(esc(ch) for ch, _ in parse(pattern)) + "%"


def upper_regex(pattern: str) -> re.Pattern | None:
    """A second prefilter: the pattern's uppercase letters must be in the name, in order, as they are."""
    ups = [re.escape(ch) for ch, _ in parse(pattern) if ch.isupper()]
    return re.compile(".*".join(ups)) if ups else None


def filter_names(pattern: str, items, key=lambda x: x, limit: int | None = None) -> list:
    """The items whose key matches, best first."""
    rx = upper_regex(pattern)
    scored = []
    for it in items:
        name = key(it)
        if rx and not rx.search(name):
            continue
        r = rank(pattern, name)
        if r is not None:
            scored.append((r, it))
    scored.sort(key=lambda x: x[0])
    out = [it for _, it in scored]
    return out[:limit] if limit else out


def path_rank(pattern: str, path: str) -> tuple | None:
    """Go to File: the last part of the pattern against the file name, a directory part (`cluster/Mana`) inside the
    path's folders."""
    pat = pattern.replace("\\", "/")
    dirs, _, last = pat.rpartition("/")
    folder, _, base = path.replace("\\", "/").rpartition("/")
    if dirs and dirs.strip("/").lower() not in folder.lower():
        return None
    r = rank(last, base) if last else (True, True, 0, len(base), base)
    return None if r is None else (*r, len(path), path)
