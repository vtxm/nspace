"""Readable colors of the terminal IDE, as nspace/ide/themecheck.py keeps the window's: every text on every
background it is drawn on has a minimum contrast (WCAG 2: 4.5 for the text of the IDE and for code on the editor, 3.8
for code on a highlight - the selection, the current line, a matched bracket).

The editor's colors are Textual's monokai with what failed made readable: the comments lighter, the selection, the
current line and the matched bracket backgrounds darkened until every syntax color reads on them (and still seen
apart from the editor's background). The check of what is drawn (tests/test_tui.py) goes over every cell of the
screen in every theme the IDE offers."""
from __future__ import annotations

from rich.color import Color
from rich.style import Style
from textual.widgets.text_area import TextAreaTheme

THEMES = ("textual-dark", "nord", "gruvbox", "monokai", "dracula", "tokyo-night", "textual-light")
CODE, CODE_ON_HIGHLIGHT, UI = 4.5, 3.8, 4.5
DIM = 0.8                           # dim text: this much of its color over the background (the IDE's DimFilter)
# box drawing, block elements: lines and bars, not text
DECOR = range(0x2500, 0x25A0)


def lum(c) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = c
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def ratio(a, b) -> float:
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a, b, k: float):
    return tuple(round(a[i] + (b[i] - a[i]) * k) for i in range(3))


def rgb(c) -> tuple:
    if isinstance(c, str):
        c = Color.parse(c)
    t = c.get_truecolor()
    return (t.red, t.green, t.blue)


def hexc(c) -> str:
    return "#%02x%02x%02x" % tuple(c)


def readable(fg, bg, need: float):
    """fg moved toward white or black (whichever the background is far from) until it reads on bg."""
    fg, bg = rgb(fg) if not isinstance(fg, tuple) else fg, rgb(bg) if not isinstance(bg, tuple) else bg
    to = (255, 255, 255) if lum(bg) < 0.18 else (0, 0, 0)
    k = 0.0
    while ratio(fg, bg) < need and k < 1:
        k += 0.02
        fg2 = mix(fg, to, k)
        if ratio(fg2, bg) >= need:
            return fg2
    return fg if ratio(fg, bg) >= need else to


def _shade(bg, base, texts, need: float, apart: int = 10):
    """A highlight background moved toward the editor's (darker) until every text reads on it; kept apart from the
    editor's background by `apart` (the distance in RGB) so that it is still seen."""
    cur = bg
    for k in [i / 50 for i in range(51)]:
        cur = mix(bg, base, k)
        if all(ratio(t, cur) >= need for t in texts):
            break
    if sum(abs(cur[i] - base[i]) for i in range(3)) < apart:       # too close to see: a cooler tint, the same light
        cur = mix(base, (70, 90, 140), 0.25)
    return cur


def editor_theme() -> TextAreaTheme:
    m = TextAreaTheme.get_builtin_theme("monokai")
    base = rgb(m.base_style.bgcolor)
    syntax = {}
    for k, st in m.syntax_styles.items():
        syntax[k] = st + Style(color=hexc(readable(rgb(st.color), base, CODE))) if st.color is not None and st.color.triplet else st
    texts = {rgb(st.color) for st in syntax.values() if st.color is not None and st.color.triplet} | {rgb(m.base_style.color)}
    sel = _shade((38, 79, 120), base, texts, CODE_ON_HIGHLIGHT, apart=40)        # the window's selection hue
    line = _shade(rgb(m.cursor_line_style.bgcolor), base, texts, CODE_ON_HIGHLIGHT, apart=12)
    bracket = _shade(rgb(m.bracket_matching_style.bgcolor), base, texts, CODE_ON_HIGHLIGHT, apart=30)
    return TextAreaTheme(
        name="nspace", base_style=m.base_style,
        gutter_style=Style(color=hexc(readable(rgb(m.gutter_style.color), base, UI)), bgcolor=hexc(base)),
        cursor_style=m.cursor_style,
        cursor_line_style=Style(bgcolor=hexc(line)),
        cursor_line_gutter_style=Style(color=hexc(readable(rgb(m.cursor_line_gutter_style.color), line, UI)), bgcolor=hexc(line)),
        bracket_matching_style=Style(bgcolor=hexc(bracket), bold=True),
        selection_style=Style(bgcolor=hexc(sel)),
        syntax_styles=syntax,
    )


def cells(strips):
    """(fg, bg, text, y, decorative) of every drawn piece of text: what the check measures."""
    for y, strip in enumerate(strips):
        for seg in strip:
            st, t = seg.style, seg.text.strip()
            if not st or not t or st.color is None or st.bgcolor is None:
                continue
            f, b = rgb(st.color), rgb(st.bgcolor)
            if st.reverse:
                f, b = b, f
            if st.dim:
                f = mix(f, b, 1 - DIM)
            yield f, b, t, y, all(ord(ch) in DECOR for ch in t)


def code_backs() -> dict:
    """The editor's backgrounds and the minimum of code on each."""
    t = editor_theme()
    out = {rgb(t.base_style.bgcolor): CODE}
    for st in (t.selection_style, t.cursor_line_style, t.bracket_matching_style):
        out[rgb(st.bgcolor)] = CODE_ON_HIGHLIGHT
    return out


def low(strips, need_ui: float = UI) -> list[tuple]:
    """The pieces of text below their minimum: (ratio, fg, bg, text, y). Code on the editor's backgrounds has its
    own minimum."""
    backs, out, seen = code_backs(), [], set()
    for f, b, t, y, decor in cells(strips):
        if decor or (f, b) in seen:
            continue
        r = ratio(f, b)
        if r < backs.get(b, need_ui) - 0.005:
            seen.add((f, b))
            out.append((round(r, 2), hexc(f), hexc(b), t[:30], y))
    return sorted(out)


_FIT: dict = {}


def fit(color: str, app, need: float = UI) -> str:
    """A color of the IDE's own (a git status, who speaks in the chat) made readable on the theme's backgrounds the
    text lies on (the background, the surface, the panels)."""
    th = getattr(app, "current_theme", None)
    key = (color, getattr(th, "name", ""), need)
    if key not in _FIT:
        bgs = [rgb(c) for c in (getattr(th, "background", None), getattr(th, "surface", None), getattr(th, "panel", None)) if c]
        c = rgb(color)
        for _ in range(3):
            for b in bgs:
                c = readable(c, b, need)
        _FIT[key] = hexc(c)
    return _FIT[key]
