"""The terminal IDE's editor: a TextArea that indents as the window's editor does, and the completion list as a small
popup under the word it completes (not a picker in the middle of the screen)."""
from __future__ import annotations

import re
from typing import Callable

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import OptionList, TextArea
from textual.widgets.option_list import Option

OPEN = {"{": "}", "(": ")", "[": "]"}
CLOSE = set(OPEN.values())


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

    def on_mount(self):
        use_editor_theme(self)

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
