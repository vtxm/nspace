"""A splitter of the terminal IDE: the line between two panels that the mouse drags to resize one of them.

    Splitter("#left", side="right")     docked inside #left at its right edge: dragging it sets #left's width
    Splitter("#bottom", side="top")     docked inside #bottom at its top edge: dragging it sets #bottom's height
    Splitter("#side", dock=False)       a line of its own between #side and the panel after it (framed panels)

Being inside the panel, it hides with it. Double click: the panel's size from before the drags. `on_change(size)`
is called when a drag ends (to save the size); `initial` gives the saved size back. Plugins use it for their own
panels the same way: from nspace.ide.tui_split import Splitter.
"""
from __future__ import annotations

from typing import Callable

from rich.text import Text
from textual import events
from textual.widget import Widget


class Splitter(Widget):
    DEFAULT_CSS = """
    Splitter { color: $panel-lighten-2; }
    Splitter.-v { width: 1; height: 1fr; }
    Splitter.-h { height: 1; width: 1fr; }
    Splitter.-dock.-right { dock: right; }
    Splitter.-dock.-left { dock: left; }
    Splitter.-dock.-top { dock: top; }
    Splitter.-dock.-bottom { dock: bottom; }
    Splitter:hover, Splitter.-drag { color: $accent; background: $boost; }
    """

    def __init__(self, target: str, side: str = "right", min_size: int = 8, max_frac: float = 0.8,
                 on_change: Callable[[int], None] | None = None, id: str | None = None, dock: bool = True,
                 initial: int | None = None):
        vertical = side in ("left", "right")
        super().__init__(id=id, classes=("-v" if vertical else "-h") + f" -{side}" + (" -dock" if dock else ""))
        self.target, self.side, self.vertical = target, side, vertical
        self.min_size, self.max_frac, self.on_change = min_size, max_frac, on_change
        self._from: tuple[int, int] | None = None     # (mouse position, panel size) when the drag began
        self._first: int | None = None                # the size before any drag (double click returns to it)
        self.initial = initial                        # a size saved before: the panel takes it once laid out

    def on_mount(self) -> None:
        if self.initial:
            self.call_after_refresh(lambda: self._set(int(self.initial)))

    def render(self) -> Text:
        w, h = self.size
        return Text("\n".join("│" * w for _ in range(h))) if self.vertical else Text("\n".join("─" * w for _ in range(h)))

    def panel(self) -> Widget:
        # its own screen's, not the one shown: the IDE's splitter of #right set the ticket board's #right (narrow, fixed)
        return self.screen.query_one(self.target) if self.target.startswith("#") else self.parent

    def _size_of(self, p: Widget) -> int:
        return p.outer_size.width if self.vertical else p.outer_size.height

    def _set(self, n: int) -> int:
        p = self.panel()
        room = (p.parent.size.width if self.vertical else p.parent.size.height) if p.parent else 200
        n = max(self.min_size, min(n, max(self.min_size, int(room * self.max_frac))))
        if self.vertical:
            p.styles.width = n
        else:
            p.styles.height = n
        return n

    async def _on_mouse_down(self, e: events.MouseDown) -> None:
        if e.button != 1:
            return
        p = self.panel()
        if self._first is None:
            self._first = self._size_of(p)
        self._from = (e.screen_x if self.vertical else e.screen_y, self._size_of(p))
        self.capture_mouse()
        self.add_class("-drag")
        e.stop()

    async def _on_mouse_move(self, e: events.MouseMove) -> None:
        if self._from is None:
            return
        at, size = self._from
        d = (e.screen_x if self.vertical else e.screen_y) - at
        grow = d if self.side in ("right", "bottom") else -d    # the panel's edge follows the mouse
        self._set(size + grow)
        e.stop()

    async def _on_mouse_up(self, e: events.MouseUp) -> None:
        if self._from is None:
            return
        self._from = None
        self.release_mouse()
        self.remove_class("-drag")
        if self.on_change:
            self.on_change(self._size_of(self.panel()))
        e.stop()

    async def _on_click(self, e: events.Click) -> None:
        if e.chain == 2 and self._first is not None:
            n = self._set(self._first)
            if self.on_change:
                self.on_change(n)
        e.stop()
