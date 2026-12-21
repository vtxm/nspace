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
                Binding("space", "toggle", show=False), Binding("right", "files", show=False),
                Binding("shift+f10,menu", "menu", show=False)]

    def action_files(self):
        self.parent_view().query_one("#hv-files").focus()

    def action_menu(self):
        self.parent_view().menu()

    def action_extend(self, d: int):
        self.parent_view().extend(d)

    def action_toggle(self):
        self.parent_view().toggle()

    def parent_view(self) -> HistoryView:
        return next(a for a in self.ancestors if isinstance(a, HistoryView))

    def _on_mouse_down(self, ev: events.MouseDown):
        self.parent_view()._mods = (time.monotonic(), ev.ctrl, ev.shift)
        if ev.button == 3:                                   # the right button: the commit's menu, as the window's
            self.parent_view()._menu_after_pick = True


class Files(Tree):
    BINDINGS = [Binding("left", "back", show=False)]

    def action_back(self):
        n = self.cursor_node
        if n is not None and n.allow_expand and n.is_expanded:
            return n.collapse()
        if n is not None and n.parent is not None and n.parent is not self.root:
            return self.move_cursor(n.parent)
        next(a for a in self.ancestors if isinstance(a, HistoryView)).query_one("#hv-commits").focus()


class Query(Input):
    """The search line: Up and Down move along the commits while typing (as in the window)."""
    BINDINGS = [Binding("up", "move(-1)", show=False), Binding("down", "move(1)", show=False)]

    def action_move(self, d: int):
        ol = next(a for a in self.ancestors if isinstance(a, HistoryView)).query_one("#hv-commits", OptionList)
        if ol.option_count:
            ol.highlighted = max(0, min(ol.option_count - 1, (ol.highlighted or 0) + d))


class HistoryView(Vertical):
    DEFAULT_CSS = """
    HistoryView { height: 1fr; }
    HistoryView #hv-q { height: 1; border: none; padding: 0 1; display: none; }
    HistoryView #hv-q.on { display: block; }
    HistoryView #hv-body { height: 1fr; }
    HistoryView #hv-commits { width: 3fr; height: 1fr; border: none; }
    HistoryView #hv-side { width: 2fr; height: 1fr; border-left: solid $panel-lighten-2; }
    HistoryView #hv-range { height: auto; padding: 0 1; color: auto 80%; }
    HistoryView #hv-files { height: 1fr; }
    """
    BINDINGS = [Binding("tab", "other", show=False), Binding("escape", "esc", show=False),
                Binding("o", "oldest", show=False)]

    def __init__(self, tui, path: str | None = None, select: str | None = None, ref: str | None = None, **kw):
        super().__init__(**kw)
        self.app_ = tui
        self.pid = tui.project
        self.path, self.want = path, select
        self.ref = ref                     # base..HEAD: the commits of a branch since it parted (the diff with a branch)
        self.rows: list[dict] = []
        self.picked: set[int] = {0}
        self.anchor = 0
        self.gen = 0
        self._mods = None
        self._files_key = None
        self.from_parent = True          # a range: from the oldest one's parent (with its changes), or from it
        self.pinned = None               # a comparison from the commit's menu: {head, base, label} until another pick
        self._menu_after_pick = False

    def compose(self) -> ComposeResult:
        yield Query(placeholder="search: message, author, e-mail, hash (Esc: close)", id="hv-q")
        with Horizontal(id="hv-body"):
            yield Commits(id="hv-commits")
            with Vertical(id="hv-side"):
                yield Static("", id="hv-range")
                yield Files("", id="hv-files")

    def on_mount(self):
        self.query_one("#hv-files", Tree).show_root = False
        self.call_later(self.load)

    def panel_find(self):
        """Ctrl+F in the panel: the search line (message, author, e-mail, hash), as the window's."""
        q = self.query_one("#hv-q", Input)
        q.add_class("on")
        q.focus()
        q.action_select_all()

    def action_esc(self):
        """Esc: from the search line - it goes away and the filter with it; elsewhere - the panel goes away."""
        q = self.query_one("#hv-q", Input)
        if self.app_.focused is q:
            q.remove_class("on")
            if q.value:
                q.value = ""                      # Input.Changed loads the whole list again
            self.query_one("#hv-commits").focus()
            return
        self.app_.call_later(self.app_.run_action, "hide_bottom")

    def focus_target(self):
        return self.query_one("#hv-commits")

    def update_args(self, path: str | None = None, select: str | None = None, ref: str | None = None, **_):
        """Opened again (another file's history, the whole project's): the list for it."""
        self.pid = self.app_.project
        self.path, self.want, self.ref = path, select, ref
        self._files_key = None
        self.pinned, self.from_parent = None, True          # a comparison of the history of before: not in this one
        q = self.query_one("#hv-q", Input)
        q.value = ""
        q.remove_class("on")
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
        try:
            rows = await self.app_.core.git_log(self.pid, q, path=self.path, limit=500, ref=self.ref or "HEAD")
        except Exception as e:  # noqa: BLE001 - not a git repository, git missing: said, the IDE stays
            rows = []
            self.app_.notify(f"Git history: {e}", severity="warning")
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
        self.pinned = None
        if self._menu_after_pick:
            self._menu_after_pick = False
            if i not in self.picked:
                self.picked, self.anchor = {i}, i
                self.draw(i)
            await self.load_files()
            return self.menu()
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
        """(commit, base) of what the files show: a comparison from the menu, one commit (base None: against its
        parent), or a range - from the oldest one's parent (with its changes) or from the oldest itself (O)."""
        if self.pinned:
            return self.pinned["head"], self.pinned["base"]
        rows = self.picked_rows()
        if not rows:
            return None, None
        if len(rows) == 1:
            return rows[0]["hash"], None
        old = rows[-1]["hash"]                                       # newest first: the last is the oldest
        return rows[0]["hash"], f"{old}^" if self.from_parent else old

    def action_oldest(self):
        """O: a range with the oldest one's own changes, or without them (the difference between the two)."""
        if len(self.picked) > 1 and not self.pinned:
            self.from_parent = not self.from_parent
            self.call_later(self.load_files)

    # ---------------------------------------------------------------- the commit's menu (the right button, Shift+F10)
    def menu(self):
        ol = self.query_one("#hv-commits", OptionList)
        if not self.rows or ol.highlighted is None:
            return
        c = self.rows[ol.highlighted]
        core, pid = self.app_.core, self.pid

        async def items(q):
            main = await core.git_default_branch(pid)
            out = []
            if main:
                out += [{"t": f"Compare with {main}", "do": ("cmp", main, False)},
                        {"t": f"Changes since {main} (as a pull request)", "do": ("cmp", main, True)}]
            out += [{"t": "Compare with Branch…", "do": ("branch", False)}, {"t": "Changes Since Branch…", "do": ("branch", True)},
                    {"t": "Copy Hash", "do": ("copy",)}]
            return [x for x in out if not q or q.lower() in x["t"].lower()]

        async def take(x):
            d = x["do"]
            if d[0] == "copy":
                self.app_.copy_to_clipboard(c["hash"])
                return self.app_.notify(f"Copied {c['short']}")
            if d[0] == "cmp":
                return await self.compare(c, d[1], d[2])

            from nspace.ide.tui import more_row, shown_branches
            shown = {"all": False}

            async def branches(q):
                if "bs" not in shown:                    # once per picker, not once per key typed
                    data = await core.git_branches(pid)
                    shown["bs"] = (data.get("local") or []) + (data.get("remote") or [])
                bs = shown["bs"]
                return shown_branches([b for b in bs if not q or q.lower() in b["name"].lower()], shown, q)
            self.app_._pick(f"{'Changes of' if d[1] else 'Compare'} {c['short']} {'since' if d[1] else 'with'}", branches,
                            lambda b, q: more_row(b) if b.get("kind") == "more"
                            else Text.assemble((b["name"], "bold"), (f"  {b.get('subject') or ''}", "italic")),
                            lambda b: self.call_later(self.compare, c, b["name"], d[1]), allow_empty=True)
        self.app_._pick(f"{c['short']} {c['subject']}", items, lambda x, q: Text(x["t"]),
                        lambda x: self.call_later(take, x), allow_empty=True)

    async def compare(self, c: dict, other: str, since_fork: bool):
        base = other
        if since_fork:
            base = await self.app_.core.git_merge_base(self.pid, other, c["hash"])
            if not base:
                return self.app_.notify(f"{other} and {c['short']} have no common history", severity="warning")
        self.pinned = {"head": c["hash"], "base": base,
                       "label": f"{c['short']}: changes since {other} (from {base[:8]}, as a pull request)" if since_fork
                       else f"{other} ↔ {c['short']}"}
        await self.load_files()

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
        if self.pinned:
            rng.update(Text.assemble((self.pinned["label"], "bold"), ("  (another commit: back)", "italic")))
        elif base:
            rng.update(Text.assemble(f"{len(rows)} commits: ", (f"{rows[-1]['short']}{'^' if self.from_parent else ''}", "bold"),
                                     " → ", (rows[0]["short"], "bold"),
                                     (f"   O: {'with' if self.from_parent else 'without'} the oldest one's changes", "italic")))
        else:
            rng.update("")
        try:
            files = await self.app_.core.git_commit_files(self.pid, commit, base)
        except Exception as e:  # noqa: BLE001 - a commit not in this repository any more: said, the IDE stays
            self._files_key = None
            return rng.update(Text(str(e), style="italic"))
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

    def _leaves(self) -> list:
        """The files of the tree, top to bottom."""
        out = []

        def walk(n):
            for ch in n.children:
                if ch.allow_expand:
                    walk(ch)
                elif isinstance(ch.data, dict):
                    out.append(ch)
        walk(self.query_one("#hv-files", Tree).root)
        return out

    def show_file(self, rel: str):
        """F7 / F6 went on to this file: the cursor on it (its folders opened), no diff opened again."""
        if not self.is_attached:
            return
        node = next((n for n in self._leaves() if n.data["rel"] == rel), None)
        if node is None:
            return
        p = node.parent
        while p is not None:
            p.expand()
            p = p.parent
        tree = self.query_one("#hv-files", Tree)
        tree.call_after_refresh(lambda: tree.move_cursor(node))

    @on(Tree.NodeSelected, "#hv-files")
    async def _open(self, ev):
        d = ev.node.data
        if not isinstance(d, dict):
            return
        commit, base = self.span()
        try:
            # F7 / F6 there go on through the commit's files (in the tree's order), the cursor here with them
            await self.app_.open_diff(d["rel"], commit, base, self.pid, [n.data["rel"] for n in self._leaves()],
                                      self.show_file)
        except Exception as e:  # noqa: BLE001
            self.app_.notify(f"Diff of {d['rel']}: {e}", severity="error")

    def action_other(self):
        c, f = self.query_one("#hv-commits"), self.query_one("#hv-files")
        (f if self.app_.focused is c else c).focus()
