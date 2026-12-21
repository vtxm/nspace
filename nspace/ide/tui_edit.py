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

    # the word at the caret: every occurrence of it in the file lit (whole words), as the window does
    occ_word: str | None = None
    _occ_re = None

    def watch_selection(self, old, new) -> None:
        w = self._word_at_caret()
        if w != self.occ_word:
            self.occ_word = w
            self._occ_re = re.compile(rf"(?<![\w$]){re.escape(w)}(?![\w$])") if w else None
            self._line_cache.clear()
            self.refresh()

    def _word_at_caret(self) -> str | None:
        sel = self.selection
        r, c = sel.end
        try:
            line = self.document.get_line(r)
        except IndexError:
            return None
        if sel.start != sel.end:                 # a selection: lit only when it is one word
            (r0, c0), (r1, c1) = sorted([sel.start, sel.end])
            t = line[c0:c1] if r0 == r1 else ""
            return t if WORD.fullmatch(t or "") and len(t) >= 2 else None
        for m in WORD.finditer(line):
            if m.start() <= c <= m.end():
                t = m.group(0)
                return None if t.isdigit() else t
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
        hits = list(self._occ_re.finditer(text))
        if not hits:
            return strip
        offs = [0, *self.wrapped_document.get_offsets(line)] if section else [0]
        start = offs[section] if section < len(offs) else 0
        tab = self.indent_width or 4
        w, sx = self.gutter_width, (0 if self.soft_wrap else int(self.scroll_offset.x))
        cells = []
        for m in hits:
            if m.end() <= start or (section + 1 < len(offs) and m.start() >= offs[section + 1]):
                continue
            a = cell_len(text[start:max(start, m.start())].expandtabs(tab))
            b = cell_len(text[start:m.end()].expandtabs(tab))
            a, b = max(w, w + a - sx), min(strip.cell_length, w + b - sx)
            if b > a:
                cells.append((a, b))
        if not cells:
            return strip
        bg = self.rich_style.bgcolor
        dark = bg is None or sum(bg.get_truecolor()) < 384
        lit = Style(bgcolor="#3e4b3c" if dark else "#e2e6f8")
        parts, at = [], 0
        for a, b in cells:
            parts += [strip.crop(at, a), Strip(Segment.apply_style(list(strip.crop(a, b)), post_style=lit))]
            at = b
        parts.append(strip.crop(at, strip.cell_length))
        return Strip.join(parts)

    def set_note_marks(self, marks: dict, on_click=None):
        """Code notes: a button right of their lines' numbers; a click in the line's gutter: on_click(line, 0-based)."""
        if marks == self.note_marks and on_click is None:
            return
        self.note_marks, self._on_note = dict(marks), on_click or self._on_note
        self._line_cache.clear()
        self.refresh()

    # a gap in the text: blank rows under a line, where a code note sits (it breaks the lines, it covers none)
    gap: tuple[int, int] | None = None       # (the row the gap goes under, its height) - rows of the wrapped text

    def set_gap(self, gap: tuple[int, int] | None):
        if gap == self.gap:
            return
        self.gap = gap
        self._line_cache.clear()
        self._refresh_size()
        self.refresh()

    def text_row(self, row: int) -> int:
        """A row of the view (scrolled, with the gap) -> the text's row."""
        if self.gap:
            after, h = self.gap
            if after < row <= after + h:
                return after
            if row > after + h:
                return row - h
        return row

    def _refresh_size(self) -> None:
        super()._refresh_size()
        if self.gap:
            from textual.geometry import Size
            vs = self.virtual_size
            self.virtual_size = Size(vs.width, vs.height + self.gap[1])

    def watch_scroll_y(self, old, new) -> None:
        super().watch_scroll_y(old, new)
        if self.gap:
            lay = getattr(self.app, "note_layout", None)
            if lay:
                self.call_later(lay)

    def get_target_document_location(self, event) -> tuple[int, int]:
        if not self.gap:
            return super().get_target_document_location(event)
        from textual.geometry import Offset
        sx, sy = self.scroll_offset
        row = self.text_row(event.y + sy - self.gutter.top)
        return self.wrapped_document.offset_to_location(Offset(event.x - self.gutter_width + sx - self.gutter.left, row))

    def render_line(self, y: int):
        if self.gap:
            after, h = self.gap
            a = self.scroll_offset.y + y
            if after < a <= after + h:
                return Strip.blank(self.size.width, self.rich_style)
            if a > after + h:
                y -= h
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
