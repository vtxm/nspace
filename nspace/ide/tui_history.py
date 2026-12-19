"""Git history in the terminal IDE's bottom panel, as the window's (Ctrl+Alt+H; Ctrl+Q, J: of the selected file
or folder): the commits on the left with a search line (message, author, e-mail, hash), the files of the selected
commit on the right as a tree. Several commits (Shift+arrows, Shift+click, Ctrl+click, Space) show the files changed
across them - from the oldest one's parent to the newest. Enter or a double click on a file opens its diff; Enter on
a commit goes to its files; Tab between the lists; Esc back to the editor."""
from __future__ import annotations

import datetime as dt
import time

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, OptionList, Static, Tree
from textual.widgets.option_list import Option

PICKED = "on #264f78"


class Commits(OptionList):
    BINDINGS = [Binding("shift+up", "extend(-1)", show=False), Binding("shift+down", "extend(1)", show=False),
                Binding("space", "toggle", show=False)]

    def action_extend(self, d: int):
        self.parent_view().extend(d)

    def action_toggle(self):
        self.parent_view().toggle()

    def parent_view(self) -> HistoryView:
        return next(a for a in self.ancestors if isinstance(a, HistoryView))

    def _on_mouse_down(self, ev: events.MouseDown):
        self.parent_view()._mods = (time.monotonic(), ev.ctrl, ev.shift)


class HistoryView(Vertical):
    DEFAULT_CSS = """
    HistoryView { height: 1fr; }
    HistoryView #hv-q { height: 1; border: none; padding: 0 1; }
    HistoryView #hv-body { height: 1fr; }
    HistoryView #hv-commits { width: 3fr; height: 1fr; border: none; }
    HistoryView #hv-side { width: 2fr; height: 1fr; border-left: solid $panel-lighten-2; }
    HistoryView #hv-range { height: auto; padding: 0 1; color: auto 80%; }
    HistoryView #hv-files { height: 1fr; }
    """
    BINDINGS = [Binding("tab", "other", show=False), Binding("escape", "app.focus_editor", show=False)]

    def __init__(self, tui, path: str | None = None, select: str | None = None, **kw):
        super().__init__(**kw)
        self.app_ = tui
        self.pid = tui.project
        self.path, self.want = path, select
        self.rows: list[dict] = []
        self.picked: set[int] = {0}
        self.anchor = 0
        self.gen = 0
        self._mods = None
        self._files_key = None

    def compose(self) -> ComposeResult:
        yield Input(placeholder="search: message, author, e-mail, hash", id="hv-q")
        with Horizontal(id="hv-body"):
            yield Commits(id="hv-commits")
            with Vertical(id="hv-side"):
                yield Static("", id="hv-range")
                yield Tree("", id="hv-files")

    def on_mount(self):
        self.query_one("#hv-files", Tree).show_root = False
        self.call_later(self.load)

    def focus_target(self):
        return self.query_one("#hv-commits")

    def update_args(self, path: str | None = None, select: str | None = None, **_):
        """Opened again (another file's history, the whole project's): the list for it."""
        self.pid = self.app_.project
        self.path, self.want = path, select
        self._files_key = None
        self.query_one("#hv-q", Input).value = ""
        self.call_later(self.load)

    @property
    def title(self) -> str:
        return f"History of {self.path.rsplit('/', 1)[-1]}" if self.path else "Git history"

    def ns_context(self) -> dict:
        """For the agent, while the user speaks: the commits picked and the file selected."""
        out = {"panel": self.title + (f" ({self.path})" if self.path else ""),
               "commits": [f"{c['hash']} {c['subject']} ({c['author']})" for c in self.picked_rows()[:20]]}
        n = self.query_one("#hv-files", Tree).cursor_node
        if n is not None and isinstance(n.data, dict):
            out["selected_file"] = n.data["rel"]
        return out

    # ---------------------------------------------------------------- commits
    async def load(self):
        self.gen += 1
        my = self.gen
        q = self.query_one("#hv-q", Input).value
        rows = await self.app_.core.git_log(self.pid, q, path=self.path, limit=500)
        if my != self.gen or not self.is_attached:
            return
        self.rows = rows
        sel = 0
        if self.want:
            sel = next((i for i, c in enumerate(rows) if c["hash"].startswith(self.want) or self.want.startswith(c["hash"])), 0)
            self.want = None
        self.picked, self.anchor = {sel}, sel
        self.draw(sel)
        await self.load_files()

    def row_text(self, i: int, c: dict) -> Text:
        t = Text()
        for r in [x for x in (c.get("refs") or "").split(", ") if x]:
            t.append(f" {r} ", style="bold reverse")
            t.append(" ")
        t.append(c["subject"])
        t.append(f"  {c['author']}  {dt.datetime.fromtimestamp(c['time']):%y-%m-%d %H:%M}  {c['short']}", style="italic")
        if i in self.picked and len(self.picked) > 1:
            t.stylize(PICKED)
        return t

    def draw(self, cur: int | None = None):
        ol = self.query_one("#hv-commits", Commits)
        if self.rows and ol.option_count == len(self.rows) and cur is not None and ol.highlighted == cur:
            for i, c in enumerate(self.rows):             # the picks only: the rows in place, the cursor stays
                ol.replace_option_prompt_at_index(i, self.row_text(i, c))
            return
        keep = ol.highlighted if cur is None else cur
        ol.clear_options()
        ol.add_options([Option(self.row_text(i, c)) for i, c in enumerate(self.rows)] or [Option("No commits", disabled=True)])
        if self.rows:
            ol.highlighted = min(keep or 0, len(self.rows) - 1)

    def picked_rows(self) -> list[dict]:
        return [self.rows[i] for i in sorted(self.picked) if i < len(self.rows)]

    @on(Input.Changed, "#hv-q")
    def _search(self):
        self.call_later(self.load)

    @on(Input.Submitted, "#hv-q")
    def _search_done(self):
        self.query_one("#hv-commits").focus()

    @on(OptionList.OptionHighlighted, "#hv-commits")
    async def _moved(self, ev):
        i = ev.option_index
        m, self._mods = self._mods, None
        if m and time.monotonic() - m[0] < 0.4 and (m[1] or m[2]):
            if m[1]:                                       # Ctrl+click: one more, or one less
                self.picked ^= {i}
                self.picked = self.picked or {i}
                self.anchor = i
            else:                                          # Shift+click: a range from the anchor
                self.picked = set(range(min(self.anchor, i), max(self.anchor, i) + 1))
            self.draw(i)
        elif getattr(self, "_extending", False):
            self._extending = False
            self.picked = set(range(min(self.anchor, i), max(self.anchor, i) + 1))
            self.draw(i)
        elif self.picked != {i}:
            redraw = len(self.picked) > 1
            self.picked, self.anchor = {i}, i
            if redraw:
                self.draw(i)
        await self.load_files()

    def extend(self, d: int):
        ol = self.query_one("#hv-commits", Commits)
        i = (ol.highlighted or 0) + d
        if 0 <= i < len(self.rows):
            self._extending = True
            ol.highlighted = i

    def toggle(self):
        i = self.query_one("#hv-commits", Commits).highlighted or 0
        self.picked ^= {i}
        self.picked = self.picked or {i}
        self.anchor = i
        self.draw(i)
        self.call_later(self.load_files)

    @on(OptionList.OptionSelected, "#hv-commits")
    def _enter(self):
        self.query_one("#hv-files", Tree).focus()

    # ---------------------------------------------------------------- files
    def span(self) -> tuple[str | None, str | None]:
        """(commit, base) of what the files show: one commit (base None: against its parent), or a range."""
        rows = self.picked_rows()
        if not rows:
            return None, None
        if len(rows) == 1:
            return rows[0]["hash"], None
        return rows[0]["hash"], f"{rows[-1]['hash']}^"               # newest first: the last is the oldest

    async def load_files(self):
        commit, base = self.span()
        key = (commit, base)
        if key == self._files_key:
            return
        self._files_key = key
        tree = self.query_one("#hv-files", Tree)
        rng = self.query_one("#hv-range", Static)
        if not commit:
            tree.clear()
            rng.update("")
            return
        rows = self.picked_rows()
        rng.update(f"{len(rows)} commits: {rows[-1]['short']}^ → {rows[0]['short']}" if base else "")
        files = await self.app_.core.git_commit_files(self.pid, commit, base)
        if self._files_key != key or not self.is_attached:
            return
        from nspace.ide.tui import status_style
        tree.clear()
        nodes: dict = {}
        for f in sorted(files, key=lambda x: x["rel"].lower()):
            parts = f["rel"].split("/")
            parent = tree.root
            for k in range(len(parts) - 1):
                d = "/".join(parts[:k + 1])
                if d not in nodes:
                    nodes[d] = parent.add(parts[k], data=None, expand=True)
                parent = nodes[d]
            parent.add_leaf(Text(parts[-1], style=status_style(f.get("status"))), data={"rel": f["rel"]})
        self._compact(tree.root)

    def _compact(self, node):
        """Folders with one folder in them as one row (a/b/c), as the window's tree."""
        for ch in list(node.children):
            while ch.allow_expand and len(ch.children) == 1 and ch.children[0].allow_expand:
                only = ch.children[0]
                ch.set_label(f"{ch.label}/{only.label}")
                for g in list(only.children):
                    if g.allow_expand:
                        n = ch.add(g.label, data=None, expand=True)
                        self._move(g, n)
                    else:
                        ch.add_leaf(g.label, data=g.data)
                only.remove()
            self._compact(ch)

    def _move(self, src, dst):
        for g in list(src.children):
            if g.allow_expand:
                self._move(g, dst.add(g.label, data=None, expand=True))
            else:
                dst.add_leaf(g.label, data=g.data)

    @on(Tree.NodeSelected, "#hv-files")
    async def _open(self, ev):
        d = ev.node.data
        if not isinstance(d, dict):
            return
        commit, base = self.span()
        await self.app_.open_diff(d["rel"], commit, base, pid=self.pid)

    def action_other(self):
        c, f = self.query_one("#hv-commits"), self.query_one("#hv-files")
        (f if self.app_.focused is c else c).focus()
