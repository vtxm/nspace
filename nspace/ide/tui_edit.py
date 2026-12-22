"""The terminal IDE's editor: a TextArea that indents as the window's editor does, and the completion list as a small
popup under the word it completes (not a picker in the middle of the screen)."""
from __future__ import annotations

import re
from typing import Callable

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import OptionList, TextArea
from textual.strip import Strip
from textual.widgets.option_list import Option

OPEN = {"{": "}", "(": ")", "[": "]"}
CLOSE = set(OPEN.values())
WORD = re.compile(r"[\w$]+")


_THEME = None


def use_editor_theme(ta: TextArea):
    """The IDE's readable editor colors (nspace/ide/tui_theme.py) on an editor."""
    global _THEME
    if _THEME is None:
        from nspace.ide.tui_theme import editor_theme
        _THEME = editor_theme()
    ta.register_theme(_THEME)
    ta.theme = "nspace"


class CodeArea(TextArea):
    """Enter keeps the line's indent, one step more after an opening bracket (or a colon in Python), and puts the
    closing bracket on a line of its own; a closing bracket typed on an empty line steps the indent back."""

    note_marks: dict = {}               # 0-based line -> "open" | "draft": a code note's mark in the gutter
    _on_note = None

    def on_mount(self):
        use_editor_theme(self)

    # the name at the caret: its every occurrence lit, as the window does. At once its whole words; then, when the editor
    # has a source (occ_source: the code service), only that symbol's - the language server's, writes in their own
    # colour, else the method it is declared in - so a local of another method with the same name stays dark
    occ_word: str | None = None
    occ_source = None                     # async (line, col) 1-based -> {"source", "rows": [[l, c, el, ec, kind]]}
    _occ_re = None
    _occ_exact: dict | None = None        # {"edits", "word", "lines": {row: [(c0, c1, kind)]}, "at": {(row, c0)}}
    _occ_state = None
    _occ_asked = None
    _occ_timer = None
    _edits = 0

    def edit(self, edit):
        self._edits += 1
        return super().edit(edit)

    def _undo_batch(self, edits):
        self._edits += 1
        return super()._undo_batch(edits)

    def _redo_batch(self, edits):
        self._edits += 1
        return super()._redo_batch(edits)

    def watch_selection(self, old, new) -> None:
        w = self._word_at_caret()
        word = w[0] if w else None
        ex = self._occ_exact
        exact = bool(w and ex and ex["edits"] == self._edits and ex["word"] == word and (self.selection.end[0], w[1]) in ex["at"])
        if word != self.occ_word:
            self._occ_re = re.compile(rf"(?<![\w$]){re.escape(word)}(?![\w$])") if word else None
        self.occ_word = word
        if (word, exact) != self._occ_state:
            self._occ_state = (word, exact)
            self._line_cache.clear()
            self.refresh()
        if w and not exact and self.selection.start == self.selection.end:
            self._ask(self.selection.end[0], w[1], word)

    def _ask(self, row: int, start: int, word: str) -> None:
        key = (self._edits, row, start)
        if self.occ_source is None or key == self._occ_asked:
            return
        self._occ_asked = key
        if self._occ_timer:
            self._occ_timer.stop()
        col = self.selection.end[1]
        self._occ_timer = self.set_timer(0.12, lambda: self.run_worker(self._fetch(key, row, col, word), group="occ",
                                                                        exclusive=True))

    async def _fetch(self, key, row: int, col: int, word: str) -> None:
        try:
            res = await self.occ_source(row + 1, col + 1)
        except Exception:  # noqa: BLE001 - no service: the words stay
            return
        if self._edits != key[0] or not res or res.get("source") == "none" or not res.get("rows"):
            return
        lines: dict[int, list] = {}
        for l0, c0, l1, c1, kind in res["rows"]:
            if l0 == l1:
                lines.setdefault(l0 - 1, []).append((c0 - 1, c1 - 1, kind))
        self._occ_exact = {"edits": key[0], "word": word, "lines": lines,
                           "at": {(r, c0) for r, xs in lines.items() for c0, _, _ in xs}}
        self.watch_selection(self.selection, self.selection)

    def _word_at_caret(self) -> tuple[str, int] | None:
        """The name at the caret and where it starts; a selection: itself when it is one word."""
        sel = self.selection
        r, c = sel.end
        try:
            line = self.document.get_line(r)
        except IndexError:
            return None
        if sel.start != sel.end:                 # a selection: lit only when it is one word
            (r0, c0), (r1, c1) = sorted([sel.start, sel.end])
            t = line[c0:c1] if r0 == r1 else ""
            return (t, c0) if WORD.fullmatch(t or "") and len(t) >= 2 else None
        for m in WORD.finditer(line):
            if m.start() <= c <= m.end():
                t = m.group(0)
                return None if t.isdigit() else (t, m.start())
        return None

    def _occurrences(self, strip, y: int):
        """The row's strip with the occurrences of occ_word lit (the wrapped section of its line, scrolled)."""
        if self._occ_re is None:
            return strip
        try:
            line, section = self.wrapped_document._offset_to_line_info[self.scroll_offset.y + y]
            text = self.document.get_line(line)
        except (IndexError, AttributeError):
            return strip
        if self._occ_state and self._occ_state[1]:          # the symbol's own occurrences
            hits = self._occ_exact["lines"].get(line, [])
        else:
            hits = [(m.start(), m.end(), "") for m in self._occ_re.finditer(text)]
        if not hits:
            return strip
        offs = [0, *self.wrapped_document.get_offsets(line)] if section else [0]
        start = offs[section] if section < len(offs) else 0
        tab = self.indent_width or 4
        w, sx = self.gutter_width, (0 if self.soft_wrap else int(self.scroll_offset.x))
        cells = []
        for h0, h1, kind in hits:
            if h1 <= start or (section + 1 < len(offs) and h0 >= offs[section + 1]):
                continue
            a = cell_len(text[start:max(start, h0)].expandtabs(tab))
            b = cell_len(text[start:h1].expandtabs(tab))
            a, b = max(w, w + a - sx), min(strip.cell_length, w + b - sx)
            if b > a:
                cells.append((a, b, kind))
        if not cells:
            return strip
        lit, wlit = self._occ_styles()
        parts, at = [], 0
        for a, b, kind in cells:
            st = wlit if kind == "w" else lit
            parts += [strip.crop(at, a), Strip(Segment.apply_style(list(strip.crop(a, b)), post_style=st))]
            at = b
        parts.append(strip.crop(at, strip.cell_length))
        return Strip.join(parts)

    _occ_cache: tuple | None = None

    def _occ_styles(self) -> tuple[Style, Style]:
        """Quiet tints of the editor's background, as the window's (themecheck.quiet_tint): read, and write."""
        bg = self.rich_style.bgcolor
        base = tuple(bg.get_truecolor()) if bg is not None else (30, 31, 34)
        if self._occ_cache is None or self._occ_cache[0] != base:
            from nspace.ide.themecheck import luminance, quiet_tint
            dark = luminance((*base, 1)) < 0.2
            self._occ_cache = (base, Style(bgcolor=quiet_tint(base, dark)), Style(bgcolor=quiet_tint(base, dark, write=True)))
        return self._occ_cache[1], self._occ_cache[2]

    def set_note_marks(self, marks: dict, on_click=None):
        """Code notes: a button right of their lines' numbers; a click in the line's gutter: on_click(line, 0-based)."""
        if marks == self.note_marks and on_click is None:
            return
        self.note_marks, self._on_note = dict(marks), on_click or self._on_note
        self._line_cache.clear()
        self.refresh()

    # a gap in the text: blank rows under a line, where a code note sits (it breaks the lines, it covers none)
    gap: tuple[int, int] | None = None       # (the row the gap goes under, its height) - rows of the wrapped text
    # the agent's note (a walk's step, a highlight's message): rows of its own above its line, wrapped to the text
    # area in sight and drawn in the editor itself, as the window's - the line numbers step over them
    agent_note: tuple[int, str] | None = None     # (0-based line, text)
    _gaps_cache = None

    def set_gap(self, gap: tuple[int, int] | None):
        if gap == self.gap:
            return
        self.gap = gap
        self._relayout()

    def set_agent_note(self, line0: int | None, text: str = ""):
        note = (line0, text) if line0 is not None and text else None
        if note == self.agent_note:
            return
        self.agent_note = note
        self._relayout()

    def _relayout(self):
        self._gaps_cache = None
        self._line_cache.clear()
        self._refresh_size()
        self.refresh()

    def gaps(self) -> list[tuple[int, int, list | None]]:
        """The rows put between the text's: [(the text row they go under (-1: above all), how many, the agent note's
        lines or None: a code note's blank rows)], in order."""
        width = self.size.width - self.gutter_width - 3
        key = (self.gap, self.agent_note, width, self._edits, self.document.line_count)
        if self._gaps_cache and self._gaps_cache[0] == key:
            return self._gaps_cache[1]
        out = []
        if self.gap:
            out.append((self.gap[0], self.gap[1], None))
        if self.agent_note and 0 <= self.agent_note[0] < self.document.line_count:
            import textwrap
            try:
                row = self.wrapped_document.location_to_offset((self.agent_note[0], 0)).y
            except Exception:  # noqa: BLE001
                row = self.agent_note[0]
            lines = [x for p in self.agent_note[1].split("\n") for x in (textwrap.wrap(p, max(20, width)) or [""])]
            out.append((row - 1, len(lines), lines))
        out.sort(key=lambda g: (g[0], g[2] is not None))
        self._gaps_cache = (key, out)
        return out

    def _at(self, row: int):
        """A row of the view -> ("text", the text's row) or ("gap", the text row above, the note's line or None)."""
        shift = 0
        for after, h, lines in self.gaps():
            start = after + 1 + shift
            if row < start:
                return "text", row - shift
            if row < start + h:
                return "gap", max(0, after), (lines[row - start] if lines else None)
            shift += h
        return "text", row - shift

    def text_row(self, row: int) -> int:
        """A row of the view (scrolled, with the gaps) -> the text's row."""
        return self._at(row)[1]

    def view_row(self, row: int) -> int:
        """A text row -> its row in the view (the rows put above it counted)."""
        return row + sum(h for after, h, _ in self.gaps() if after < row)

    def _refresh_size(self) -> None:
        super()._refresh_size()
        extra = sum(h for _, h, _ in self.gaps()) if (self.gap or self.agent_note) else 0
        if extra:
            from textual.geometry import Size
            vs = self.virtual_size
            self.virtual_size = Size(vs.width, vs.height + extra)

    def watch_scroll_y(self, old, new) -> None:
        super().watch_scroll_y(old, new)
        if self.gap:
            lay = getattr(self.app, "note_layout", None)
            if lay:
                self.call_later(lay)

    def get_target_document_location(self, event) -> tuple[int, int]:
        if not (self.gap or self.agent_note):
            return super().get_target_document_location(event)
        from textual.geometry import Offset
        sx, sy = self.scroll_offset
        row = self.text_row(event.y + sy - self.gutter.top)
        return self.wrapped_document.offset_to_location(Offset(event.x - self.gutter_width + sx - self.gutter.left, row))

    def render_line(self, y: int):
        if self.gap or self.agent_note:
            at = self._at(self.scroll_offset.y + y)
            if at[0] == "gap":
                return self._note_row(at[2]) if at[2] is not None else Strip.blank(self.size.width, self.rich_style)
            y = at[1] - self.scroll_offset.y
        strip = self._occurrences(super().render_line(y), y)
        if not self.note_marks or not self.show_line_numbers:
            return strip
        try:
            line, section = self.wrapped_document._offset_to_line_info[self.scroll_offset.y + y]
        except (IndexError, AttributeError):
            return strip
        m = self.note_marks.get(line)
        if m is None or section:
            return strip
        w = self.gutter_width
        if w < 3 or strip.cell_length < w:
            return strip
        # a button the width of the gutter's margin (right of the number) on the line's row: a click opens the note
        bg = "#b3ae60" if m == "draft" else "#6f737a" if m == "resolved" else "#3574f0"
        mark = Strip([Segment("● ", Style(color="#ffffff", bgcolor=bg, bold=True))])
        return Strip.join([strip.crop(0, w - 2), mark, strip.crop(w, strip.cell_length)])

    def _note_row(self, text: str) -> Strip:
        """A row of the agent's note: the gutter left empty, a bar, the text - in sight whatever the text's scroll."""
        accent = getattr(getattr(self.app, "current_theme", None), "accent", None) or "#b46cff"
        base = self.rich_style
        bar = Style(color=accent, bgcolor=base.bgcolor if base else None)
        txt = Style(color=accent, italic=True, bgcolor=base.bgcolor if base else None)
        g = self.gutter_width
        segs = [Segment(" " * g, base), Segment("▌ ", bar), Segment(text, txt)]
        used = g + 2 + cell_len(text)
        if used < self.size.width:
            segs.append(Segment(" " * (self.size.width - used), base))
        return Strip(segs).crop(0, self.size.width)

    async def _on_mouse_down(self, event: events.MouseDown) -> None:
        if self.show_line_numbers and event.x < self.gutter_width and self._on_note:
            row = self.text_row(self.scroll_offset.y + event.y)
            try:
                line, section = self.wrapped_document._offset_to_line_info[row]
            except (IndexError, AttributeError):
                line, section = None, 1
            if line is not None and not section and line in self.note_marks:
                event.stop()
                event.prevent_default()
                return self._on_note(line)
        if event.button == 3:                    # the right button: the caret there (unless in the selection), a menu
            event.stop()
            event.prevent_default()
            loc = self.get_target_document_location(event)
            (r0, c0), (r1, c1) = sorted([self.selection.start, self.selection.end])
            if not ((r0, c0) <= loc <= (r1, c1)) or (r0, c0) == (r1, c1):
                self.move_cursor(loc)
            self.focus()
            menu = getattr(self.app, "note_menu", None)
            if menu:
                self.call_later(menu)
            return
        await super()._on_mouse_down(event)

    def _unit(self) -> str:
        return "\t" if self.indent_type == "tabs" else " " * (self.indent_width or 4)

    async def _on_key(self, event: events.Key) -> None:
        if self.read_only:
            return await super()._on_key(event)
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.newline()
            return
        if event.character in CLOSE and not self.selected_text:
            r, c = self.cursor_location
            line = self.document.get_line(r)
            if not line[:c].strip() and c > 0:
                unit = self._unit()
                cut = len(unit) if line[:c].endswith(unit) else min(c, len(unit))
                self.replace(event.character, (r, c - cut), (r, c))
                event.stop()
                event.prevent_default()
                return
        await super()._on_key(event)

    def newline(self):
        sel = self.selection
        start, end = sorted([sel.start, sel.end])
        r, c = start
        line = self.document.get_line(r)
        before, after = line[:c], self.document.get_line(end[0])[end[1]:]
        indent = re.match(r"[ \t]*", line).group(0)
        if len(indent) > len(before):
            indent = before
        stripped = before.rstrip()
        lang = (self.language or "")
        opens = stripped[-1:] in OPEN or (lang == "python" and stripped.endswith(":"))
        unit = self._unit()
        inner = indent + unit if opens else indent
        closes = opens and after.lstrip()[:1] == OPEN.get(stripped[-1:], "\0")
        rest = after.lstrip(" \t") if after.strip() else after
        text = "\n" + inner + ("\n" + indent if closes else "")
        self.replace(text + rest, start, (end[0], len(self.document.get_line(end[0]))))
        self.move_cursor((r + 1, len(inner)))


class Completion(ModalScreen):
    """A small list under the word being completed. Typing goes on into the editor and narrows the list; ↑↓ choose,
    Enter / Tab insert, Esc closes, a click inserts."""
    DEFAULT_CSS = """
    Completion { background: transparent; }
    Completion OptionList { width: auto; min-width: 24; max-width: 70; height: auto; max-height: 10;
                            border: round $accent; background: $panel; padding: 0; }
    """
    BINDINGS = [Binding("escape", "dismiss(None)", show=False), Binding("tab", "take", show=False, priority=True),
                Binding("enter", "take", show=False, priority=True)]

    def __init__(self, ta: TextArea, items: list[dict], word_from: int, take: Callable[[dict], None]):
        super().__init__()
        self.ta, self.items, self.word_from, self.take = ta, items, word_from, take

    def compose(self) -> ComposeResult:
        yield OptionList()

    def prefix(self) -> str:
        r, c = self.ta.cursor_location
        return self.ta.document.get_line(r)[self.word_from:c]

    def rows(self) -> list[dict]:
        q = self.prefix().lower()
        first = [x for x in self.items if x["label"].lower().startswith(q)]
        rest = [x for x in self.items if x not in first and q in x["label"].lower()]
        return (first + rest)[:200]

    def on_mount(self):
        self.refill()
        r, c = self.ta.cursor_location
        x, y = self.ta.cursor_screen_offset
        ol = self.query_one(OptionList)
        x0 = max(0, x - (c - self.word_from) - 1)          # under the word's first letter
        h = min(10, len(self.shown) + 2)
        below = y + 1 + h <= self.app.size.height
        ol.styles.offset = (min(x0, max(0, self.app.size.width - 40)), y + 1 if below else max(0, y - h))
        ol.focus()

    def refill(self):
        self.shown = self.rows()
        ol = self.query_one(OptionList)
        ol.clear_options()
        if not self.shown:
            self.dismiss(None)
            return
        w = max(len(x["label"]) for x in self.shown[:50])
        for x in self.shown:
            detail = x.get("detail") or x.get("kind") or ""
            ol.add_option(Option(Text.assemble((x["label"].ljust(w), "bold"), ("  " + detail[:30] if detail else "", "dim"))))
        ol.highlighted = 0

    def action_take(self):
        ol = self.query_one(OptionList)
        i = ol.highlighted
        if i is not None and 0 <= i < len(self.shown):
            x = self.shown[i]
            self.dismiss(None)
            self.take(x)
        else:
            self.dismiss(None)

    def on_option_list_option_selected(self, ev: OptionList.OptionSelected):
        ev.stop()
        self.action_take()

    def on_key(self, e: events.Key):
        if e.key in ("up", "down", "pageup", "pagedown", "home", "end", "enter", "tab", "escape"):
            return
        if e.key == "backspace":
            e.stop()
            r, c = self.ta.cursor_location
            if c <= self.word_from:
                self.dismiss(None)
                return
            self.ta.delete((r, c - 1), (r, c))
            self.refill()
            return
        ch = e.character
        if ch and ch.isprintable():
            e.stop()
            self.ta.insert(ch)
            if not re.match(r"[\w$]", ch):
                self.dismiss(None)
                return
            self.refill()

    def on_click(self, e: events.Click):
        if not self.query_one(OptionList).region.contains(e.screen_x, e.screen_y):
            self.dismiss(None)
