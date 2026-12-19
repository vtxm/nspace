"""Markdown preview of the terminal IDE (Ctrl+P on a .md file), as the window's: the text rendered beside the editor,
the two scrolled together by the lines of the source (each block of the preview knows the lines it came from). A
click on a link to a file of the project opens it; Ctrl+P again closes the preview."""
from __future__ import annotations

import os
import re
import webbrowser

from textual.containers import VerticalScroll
from textual.geometry import Offset
from textual.widgets import Markdown, TextArea

MD = re.compile(r"\.(md|markdown|mdx)$", re.I)


def is_markdown(path: str | None, language: str | None = None) -> bool:
    return language == "markdown" or bool(path and MD.search(path))


class MdPreview(VerticalScroll):
    DEFAULT_CSS = """
    MdPreview { width: 1fr; height: 1fr; border-left: solid $panel-lighten-2; padding: 0 1; }
    MdPreview.hidden { display: none; }
    MdPreview Markdown { margin: 0; padding: 0; }
    """

    def __init__(self, tui, **kw):
        super().__init__(**kw)
        self.tui = tui
        self.ta: TextArea | None = None
        self.path: str | None = None
        self._watched: set[int] = set()
        self._lead = None            # who scrolls now: the other follows and does not answer
        self._marks = None
        self._timer = None

    def compose(self):
        yield Markdown(id="md-view", open_links=False)

    # ---------------------------------------------------------------- what it shows
    async def attach(self, ta: TextArea, path: str):
        """The preview of this editor's text (its tab came to the front, or Ctrl+P)."""
        self.ta, self.path = ta, path
        if id(ta) not in self._watched:
            self._watched.add(id(ta))
            self.watch(ta, "scroll_y", lambda *_: self._follow_editor(ta), init=False)
        self.remove_class("hidden")
        await self.render_md()
        self.call_after_refresh(self._follow_editor, ta)

    def detach(self):
        self.ta = None
        self.add_class("hidden")

    async def render_md(self):
        if self.ta is None:
            return
        y = self.scroll_y
        await self.query_one(Markdown).update(self.ta.text)
        self._marks = None
        self.scroll_to(y=y, animate=False)

    def changed(self):
        """The text was edited: drawn again a moment after the typing stops."""
        if self._timer:
            self._timer.stop()
        self._timer = self.set_timer(0.2, self.render_md)

    async def on_markdown_link_clicked(self, ev: Markdown.LinkClicked):
        ev.stop()
        h = ev.href
        if re.match(r"^[a-z]+:", h, re.I):
            webbrowser.open(h)
        elif h.startswith("#"):
            md = self.query_one(Markdown)
            await md.goto_anchor(h[1:]) if hasattr(md, "goto_anchor") else None
        elif self.path:
            p = os.path.normpath(os.path.join(os.path.dirname(self.path), h.split("#")[0]))
            await self.tui.core.open_tab(p, None, None)

    # ---------------------------------------------------------------- the two scrolls together
    def marks(self) -> list[tuple[float, float]]:
        """(line of the source, row of the preview) of every block, in order; the end as the last."""
        if self._marks is not None:
            return self._marks
        md = self.query_one(Markdown)
        top0 = self.region.y + self.gutter.top - self.scroll_y
        out = [(0.0, 0.0)]
        for b in md.children:
            r = getattr(b, "source_range", None)
            if not r or b.region.height == 0 and b.virtual_region.height == 0:
                continue
            y = b.virtual_region.y + md.virtual_region.y
            if b.region.height:
                y = b.region.y - top0
            if r[0] > out[-1][0] and y >= out[-1][1]:
                out.append((float(r[0]), float(y)))
        n = self.ta.document.line_count if self.ta else out[-1][0] + 1
        out.append((float(n), float(max(self.virtual_size.height, out[-1][1] + 1))))
        self._marks = out
        return out

    def _take(self, who: str) -> bool:
        import time
        now = time.monotonic()
        if self._lead and self._lead[0] != who and now - self._lead[1] < 0.15:
            return False
        self._lead = (who, now)
        return True

    @staticmethod
    def _between(ms, k: int, v: float):
        i = 0
        while i < len(ms) - 2 and ms[i + 1][k] <= v:
            i += 1
        return ms[i], ms[i + 1]

    def _follow_editor(self, ta: TextArea):
        if ta is not self.ta or self.has_class("hidden") or not self._take("ed"):
            return
        if ta.scroll_y >= ta.max_scroll_y and ta.max_scroll_y > 0:
            return self.scroll_to(y=self.max_scroll_y, animate=False)
        wd = ta.wrapped_document
        loc = wd.offset_to_location(Offset(0, int(ta.scroll_y)))
        row0 = wd.location_to_offset((loc[0], 0)).y
        rows = max(1, len(wd.get_offsets(loc[0])) + 1)
        line = loc[0] + min(1.0, (ta.scroll_y - row0) / rows)
        ms = self.marks()
        (la, ya), (lb, yb) = self._between(ms, 0, line)
        self.scroll_to(y=ya + (yb - ya) * ((line - la) / ((lb - la) or 1)), animate=False)

    def watch_scroll_y(self, old: float, new: float):
        super().watch_scroll_y(old, new)
        ta = self.ta
        if ta is None or self.has_class("hidden") or not self._take("pv"):
            return
        if new >= self.max_scroll_y and self.max_scroll_y > 0:
            return ta.scroll_to(y=ta.max_scroll_y, animate=False)
        ms = self.marks()
        (la, ya), (lb, yb) = self._between(ms, 1, new)
        line = la + (lb - la) * ((new - ya) / ((yb - ya) or 1))
        n = max(0, min(ta.document.line_count - 1, int(line)))
        wd = ta.wrapped_document
        row = wd.location_to_offset((n, 0)).y + (line - n) * (len(wd.get_offsets(n)) + 1)
        ta.scroll_to(y=row, animate=False)

    def on_resize(self):
        self._marks = None
