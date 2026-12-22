"""The diff of two texts by lines, as git's and IDEA's - the same as the window's (nspace/ide/web/src/linediff.js), so
the terminal's diff shows the same changes: the lines met once on each side are the anchors (patience), the gaps
between them compared exactly. Fast on big files (difflib's SequenceMatcher is quadratic there)."""
from __future__ import annotations

EXACT = 1_000_000          # a gap with no anchors compared line by line when it has at most this many cells


def line_diff(a: list[str], b: list[str]) -> list[tuple[int, int, int, int]]:
    """[(a0, a1, b0, b1)]: lines a0..a1 of a became lines b0..b1 of b (ends exclusive), in order."""
    out: list[tuple[int, int, int, int]] = []
    stack = [(0, len(a), 0, len(b))]
    while stack:                                       # depth first, left to right: the ranges come out in order
        a0, a1, b0, b1 = stack.pop()
        while a0 < a1 and b0 < b1 and a[a0] == b[b0]:
            a0 += 1
            b0 += 1
        while a1 > a0 and b1 > b0 and a[a1 - 1] == b[b1 - 1]:
            a1 -= 1
            b1 -= 1
        if a0 == a1 and b0 == b1:
            continue
        if a0 == a1 or b0 == b1:
            out.append((a0, a1, b0, b1))
            continue
        anchors = _unique_common(a, b, a0, a1, b0, b1)
        if anchors:
            parts, pa, pb = [], a0, b0
            for i, j in anchors:
                parts.append((pa, i, pb, j))
                pa, pb = i + 1, j + 1
            parts.append((pa, a1, pb, b1))
            stack.extend(reversed(parts))
        elif (a1 - a0) * (b1 - b0) <= EXACT:
            out.extend(_lcs(a, b, a0, a1, b0, b1))
        else:
            out.append((a0, a1, b0, b1))
    return out


def opcodes(a: list[str], b: list[str]) -> list[tuple[str, int, int, int, int]]:
    """As difflib.SequenceMatcher.get_opcodes(): equal / replace / delete / insert, covering both texts."""
    ops, pa, pb = [], 0, 0
    for a0, a1, b0, b1 in line_diff(a, b):
        if a0 > pa:
            ops.append(("equal", pa, a0, pb, b0))
        ops.append(("replace" if a1 > a0 and b1 > b0 else "delete" if a1 > a0 else "insert", a0, a1, b0, b1))
        pa, pb = a1, b1
    if pa < len(a) or pb < len(b):
        ops.append(("equal", pa, len(a), pb, len(b)))
    return ops


def _unique_common(a, b, a0, a1, b0, b1) -> list[tuple[int, int]]:
    """The lines met once on each side, in an order both keep (the longest such sequence)."""
    ca: dict[str, list[int]] = {}
    for i in range(a0, a1):
        e = ca.get(a[i])
        if e:
            e[0] += 1
        else:
            ca[a[i]] = [1, i, -1, 0]
    for j in range(b0, b1):
        e = ca.get(b[j])
        if e:
            e[3] += 1
            e[2] = j
    pairs = sorted((e[1], e[2]) for e in ca.values() if e[0] == 1 and e[3] == 1)
    if not pairs:
        return []
    import bisect
    tails: list[int] = []            # j of the last pair of the best run of each length
    idx: list[int] = []
    prev = [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        n = bisect.bisect_left(tails, j)
        prev[k] = idx[n - 1] if n else -1
        if n == len(tails):
            tails.append(j)
            idx.append(k)
        else:
            tails[n] = j
            idx[n] = k
    res, k = [], idx[-1]
    while k >= 0:
        res.append(pairs[k])
        k = prev[k]
    return res[::-1]


def _lcs(a, b, a0, a1, b0, b1) -> list[tuple[int, int, int, int]]:
    """A gap with no anchors, compared exactly (the longest common subsequence of its lines)."""
    n, m = a1 - a0, b1 - b0
    w = m + 1
    ln = [0] * ((n + 1) * w)
    for i in range(n - 1, -1, -1):
        ai = a[a0 + i]
        for j in range(m - 1, -1, -1):
            if ai == b[b0 + j]:
                ln[i * w + j] = ln[(i + 1) * w + j + 1] + 1
            else:
                x, y = ln[(i + 1) * w + j], ln[i * w + j + 1]
                ln[i * w + j] = x if x >= y else y
    out, i, j, si, sj = [], 0, 0, 0, 0
    while i < n and j < m:
        if a[a0 + i] == b[b0 + j]:
            if i > si or j > sj:
                out.append((a0 + si, a0 + i, b0 + sj, b0 + j))
            i += 1
            j += 1
            si, sj = i, j
        elif ln[(i + 1) * w + j] >= ln[i * w + j + 1]:
            i += 1
        else:
            j += 1
    if n > si or m > sj:
        out.append((a0 + si, a1, b0 + sj, b1))
    return out
