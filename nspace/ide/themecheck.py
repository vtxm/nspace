"""Validation of the IDE's color schemes: every text color must be readable on every background it is drawn on.

The schemes are sets of CSS variables in web/app.css ([data-theme=...] blocks; the darcula block is also :root, so
the other schemes inherit what they leave out). A check is a pair "text variable on background variable" with a
minimum contrast ratio (WCAG 2: 4.5 for body text, 3 for large or decorative text). Translucent backgrounds (the
highlights, the diff lines) are blended over the background they lie on first.

    python -m nspace.ide.themecheck          # prints the failing pairs of every scheme, exit code 1 if any
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CSS = Path(__file__).parent / "web" / "app.css"

UI_TEXT = ["fg", "fg2"]
UI_MUTED = ["mut"]
UI_BACK = ["bg", "bg2", "bg3", "panel", "edit"]
SYNTAX = ["k", "s", "n", "c", "t", "f", "v", "a", "h", "fg"]          # fg: plain code text
# the backgrounds code text lies on, and what each of them lies over (translucent ones are blended over it)
CODE_BACK = {
    "edit": None, "line": "edit", "sel": "edit", "match": "edit", "hl-focus": "edit", "hl-info": "edit", "hl-warn": "edit",
    "d-mod": "edit", "d-add": "edit", "d-del": "edit", "d-mod-word": "d-mod", "occ": "edit", "occ-w": "edit",
    "sel-diff": "edit",
}
STATUS = ["st-new", "st-mod", "st-untracked", "st-conflict"]          # file names colored by git status

# (texts, backgrounds, minimum ratio, what it is). WCAG AA: 4.5 for text; code keeps 4 on the plain editor and 3.6 on
# a highlight (its colors are hues, read together with the shape of the code)
RULES = [
    (UI_TEXT, UI_BACK + ["sel", "hover"], 4.5, "text of the window"),
    (UI_MUTED, UI_BACK + ["sel", "hover"], 4.5, "secondary text (labels, counters, buttons)"),
    (["selfg"], ["sel"], 4.5, "selected row"),
    (SYNTAX, ["edit"], 4.0, "code"),
    (SYNTAX, [b for b in CODE_BACK if b not in ("edit", "d-mod-word", "occ", "occ-w")], 3.2, "code on a highlight"),
    (SYNTAX, ["occ", "occ-w"], 3.0, "code on the occurrences of the name at the caret (a moment's, read with the caret)"),
    (SYNTAX, ["d-mod-word"], 2.6, "code in a changed word of a diff"),
    (STATUS, ["bg", "bg2", "panel", "edit", "hover", "sel"], 3.6, "file names by git status"),
]
# the selection in a diff (a color of its own, as IDEA's: the editor's is near the changed blue) lies over the change's
# color, under the text: it must show on each of them
OVER = {"sel-diff": ["edit", "d-mod", "d-add", "d-del", "d-mod-word"]}
# the backgrounds that are tints over a base (fix: faded toward the base); the rest are bases (fix: the text changes)
TINTS = {"line": "edit", "sel": "edit", "match": "edit", "hl-focus": "edit", "hl-info": "edit", "hl-warn": "edit",
         "d-mod": "edit", "d-add": "edit", "d-del": "edit", "d-mod-word": "d-mod", "hover": "bg2", "occ": "edit", "occ-w": "edit"}
# and the other side: a tint must stay visible on its base (the distance of the two colors in RGB)
VISIBLE = {"sel": 40, "sel-diff": 40, "d-mod": 32, "d-add": 28, "d-del": 14, "d-mod-word": 18, "match": 24, "hover": 18,
           "line": 6, "hl-focus": 18, "hl-info": 14, "hl-warn": 14, "occ": 28, "occ-w": 30}
# and quiet: a tint that is always on (the occurrences of the name at the caret, as IntelliJ's) stays near its base
QUIET = {"occ": 44, "occ-w": 48}


def schemes(css: str | None = None) -> dict[str, dict[str, str]]:
    """{scheme: {variable: value}} with the inherited variables filled in."""
    css = css if css is not None else CSS.read_text(encoding="utf-8")
    root: dict[str, str] = {}
    themes: dict[str, dict[str, str]] = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        sel = sel.strip().split("\n")[-1].strip()
        vars_ = dict(re.findall(r"--([\w-]+)\s*:\s*([^;]+);", body))
        if not vars_:
            continue
        names = re.findall(r'data-theme="([\w-]+)"', sel)
        if sel.startswith(":root"):
            root.update(vars_)
        for n in names:
            themes.setdefault(n, {}).update(vars_)
    return {n: {**root, **v} for n, v in themes.items()}


def rgba(value: str) -> tuple[float, float, float, float] | None:
    v = value.strip().lower()
    m = re.fullmatch(r"#([0-9a-f]{3,8})", v)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return r, g, b, a
    m = re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", v)
    if m:
        return float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4) or 1)
    return None


def resolve(vs: dict[str, str], name: str, depth: int = 0) -> str | None:
    v = vs.get(name)
    if v is None or depth > 8:
        return None
    m = re.fullmatch(r"var\(--([\w-]+)(?:\s*,\s*(.+))?\)", v.strip())
    if m:
        return resolve(vs, m.group(1), depth + 1) or (m.group(2) and m.group(2).strip())
    return v


def over(top, under):
    r, g, b, a = top
    return (r * a + under[0] * (1 - a), g * a + under[1] * (1 - a), b * a + under[2] * (1 - a), 1.0)


def luminance(c) -> float:
    def ch(x):
        x /= 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def contrast(a, b) -> float:
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def background(vs: dict[str, str], name: str):
    """The opaque color of a background variable, blended over what it lies on ("top/base": top laid over base)."""
    if "/" in name:
        top, base = name.split("/", 1)
        c, u = rgba(resolve(vs, top) or ""), background(vs, base)
        return over(c, u) if c and u else None
    c = rgba(resolve(vs, name) or "")
    if c is None:
        return None
    if c[3] < 1:
        base = TINTS.get(name) or CODE_BACK.get(name) or "edit"
        under = background(vs, base) if base != name else (0, 0, 0, 1)
        c = over(c, under or (0, 0, 0, 1))
    return c


def check(css: str | None = None) -> list[dict]:
    """The failing pairs: [{scheme, text, back, ratio, min, what}], and the tints too faint or too loud on their base."""
    out = []
    for scheme, vs in sorted(schemes(css).items()):
        out += check_vars(vs, scheme)
        out += check_tints(vs, scheme)
    return out


def quiet_tint(base, dark: bool, write: bool = False, d: float | None = None) -> str:
    """The quiet tint of the occurrences of a name over `base` (r, g, b): read ones green in a dark scheme and lavender in
    a light one, writes warm, as IntelliJ's - the window's --occ / --occ-w and the terminal's (its theme). It differs
    from the base by its hue (saturation) more than by its lightness, so the code on it reads as on the base."""
    import colorsys
    hue = ((210, 110, 90) if write else (110, 175, 120)) if dark else ((230, 90, 160) if write else (110, 100, 230))
    d = d or ((40 if write else 36) if dark else (44 if write else 40))
    h = colorsys.rgb_to_hls(*(x / 255 for x in hue))[0]
    l0 = colorsys.rgb_to_hls(*(x / 255 for x in base[:3]))[1]
    c = tuple(base[:3]) + (1.0,)
    for k in range(40):                              # the least change of lightness that lets the hue reach d
        ll = l0 + (0.01 + k * 0.005) * (1 if dark else -1)
        for j in range(19 if dark else 36):          # dark: saturation up to .36 - a tone, not a color
            c = _rgb(h, j * 0.02, ll)
            if _dist(c, base) >= d:
                return _hex(c)
    return _hex(c)


def occ_values(vs: dict[str, str]) -> dict[str, str]:
    """--occ / --occ-w for a scheme: quiet_tint as visible as it goes while the code on it stays readable."""
    vs, base = dict(vs), background(vs, "edit")
    dark = luminance(base) < 0.2
    out = {}
    for name, write in (("occ", False), ("occ-w", True)):
        top = (40 if write else 36) if dark else (44 if write else 40)
        for d in range(top, VISIBLE[name] - 1, -2):
            vs[name] = quiet_tint(base, dark, write, d)
            if not any(b["back"] == name for b in check_vars(vs)):
                break
        out[name] = vs[name]
    return out


def check_tints(vs: dict[str, str], scheme: str = "") -> list[dict]:
    """A highlight must show on what it lies on (VISIBLE: the least distance of the two colors in RGB), and a quiet
    one (QUIET) must not shout: no farther from it than that."""
    bad = []
    for b, base in TINTS.items():
        c, u = background(vs, b), background(vs, base)
        if c is None or u is None:
            continue
        d = _dist(c, u)
        if b in VISIBLE and d < VISIBLE[b] and b in QUIET:
            bad.append({"scheme": scheme, "text": None, "back": b, "ratio": round(d, 1), "min": VISIBLE[b], "what": "too faint"})
        if b in QUIET and d > QUIET[b]:
            bad.append({"scheme": scheme, "text": None, "back": b, "ratio": round(d, 1), "max": QUIET[b], "what": "too loud"})
    for top, bases in OVER.items():
        for base in bases:
            c, u = background(vs, f"{top}/{base}"), background(vs, base)
            if c is not None and u is not None and (d := _dist(c, u)) < VISIBLE[top]:
                bad.append({"scheme": scheme, "text": None, "back": f"{top}/{base}", "ratio": round(d, 1),
                            "min": VISIBLE[top], "what": "too faint"})
    return bad


def _hex(c) -> str:
    r, g, b, a = c
    h = "#%02x%02x%02x" % (round(r), round(g), round(b))
    return h if a >= 0.999 else f"rgba({round(r)}, {round(g)}, {round(b)}, {round(a, 3)})"


def _mix(c, d, t):
    return tuple(c[i] + (d[i] - c[i]) * t for i in range(3)) + (c[3],)


def _hsl(c):
    import colorsys
    h, l, s_ = colorsys.rgb_to_hls(c[0] / 255, c[1] / 255, c[2] / 255)
    return h, s_, l


def _rgb(h, s_, l):
    import colorsys
    r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, l)), max(0.0, min(1.0, s_)))
    return r * 255, g * 255, b * 255, 1.0


def _dist(a, b) -> float:
    return sum((a[i] - b[i]) ** 2 for i in range(3)) ** 0.5


def fixed(css: str | None = None) -> dict[str, dict[str, str]]:
    """New values that make every scheme pass: {scheme: {variable: value}}.

    The text colors stay: a highlight that a text is unreadable on gets deeper instead, in its own hue (darker in a dark
    scheme, lighter in a light one), and more saturated where it would otherwise melt into the background it lies on.
    Only a text that fails on a plain background (no highlight to change) is moved, toward the background's opposite.
    """
    out: dict[str, dict[str, str]] = {}
    for scheme, vs0 in sorted(schemes(css).items()):
        vs = dict(vs0)
        dark = luminance(background(vs, "edit")) < 0.2
        for _ in range(5000):
            bad = check_vars(vs)
            if not bad:
                break
            f = next((x for x in bad if x["back"] not in TINTS), bad[0])    # the plain backgrounds first
            t, b = f["text"], f["back"]
            if b in TINTS:
                base = background(vs, TINTS[b])
                h, s_, l = _hsl(background(vs, b))           # a translucent one becomes the opaque color it shows
                l += -0.006 if dark else 0.006
                c = _rgb(h, s_, l)
                while _dist(c, base) < VISIBLE.get(b, 10) and 0.12 < s_ < 0.85:   # a gray stays gray
                    s_ += 0.02
                    c = _rgb(h, s_, l)
                if not (0.0 < l < 1.0) or _dist(c, base) < VISIBLE.get(b, 10):   # it would vanish: the text moves
                    vs[t] = _hex(_mix(rgba(resolve(vs, t)), (255, 255, 255) if dark else (0, 0, 0), 0.03))
                else:
                    vs[b] = _hex(c)
            else:
                vs[t] = _hex(_mix(rgba(resolve(vs, t)), (255, 255, 255) if dark else (0, 0, 0), 0.03))
        out[scheme] = {k: v for k, v in vs.items() if vs0.get(k) != v}
    return out


def check_vars(vs: dict[str, str], scheme: str = "") -> list[dict]:
    bad = []
    for texts, backs, need, what in RULES:
        for t in texts:
            tc = rgba(resolve(vs, t) or "")
            if tc is None:
                continue
            for b in backs:
                bc = background(vs, b)
                if bc is None:
                    continue
                r = contrast(over(tc, bc), bc)
                if r < need:
                    bad.append({"scheme": scheme, "text": t, "back": b, "ratio": round(r, 2), "min": need, "what": what})
    return bad


def _set_vars(css: str, scheme: str, vals: dict[str, str]) -> str:
    pat = re.compile(r'((?:^|\n)[^{}\n]*\[data-theme="%s"\][^{}]*\{)([^{}]*)(\})' % re.escape(scheme))
    m = pat.search(css)
    body, extra = m.group(2), []
    for k, v in vals.items():
        rx = re.compile(r"(--%s\s*:\s*)([^;]+)(;)" % re.escape(k))
        if rx.search(body):
            body = rx.sub(lambda mm, v=v: mm.group(1) + v + mm.group(3), body, count=1)
        else:
            extra.append(f"--{k}: {v};")
    if extra:
        body = body.rstrip() + "\n  /* contrast (themecheck --fix) */ " + " ".join(extra) + "\n"
    return css[:m.start(2)] + body + css[m.end(2):]


def write_fix(path: Path = CSS) -> dict:
    """Writes fixed() into the scheme blocks of app.css. The darcula block is also :root, so a value changed there
    would reach the schemes that inherit it: those get their own (old) value written."""
    css = path.read_text(encoding="utf-8")
    want = schemes(css)
    fx = fixed(css)
    for scheme, vals in fx.items():
        want[scheme].update(vals)
    for scheme, vals in fx.items():
        if vals:
            css = _set_vars(css, scheme, vals)
    now = schemes(css)
    for scheme, vs in want.items():
        keep = {k: v for k, v in vs.items() if now[scheme].get(k) != v}
        if keep:
            css = _set_vars(css, scheme, keep)
    path.write_text(css, encoding="utf-8")
    return fx


def main() -> int:
    if "--fix" in sys.argv:
        for scheme, vals in write_fix().items():
            for k, v in vals.items():
                print(f"{scheme:10} --{k}: {v}")
    bad = check()
    for f in bad:
        if f["text"] is None:            # a tint against its base: the distance of the two colors
            lim = f"< {f['min']}" if "min" in f else f"> {f['max']}"
            print(f"{f['scheme']:10} --{f['back']:<30} {f['ratio']:5.1f} {lim}  ({f['what']})")
        else:
            print(f"{f['scheme']:10} --{f['text']:<13} on --{f['back']:<11} {f['ratio']:5.2f} < {f['min']}  ({f['what']})")
    print(f"{len(bad)} pair(s) below the minimum" if bad else "all schemes pass")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
