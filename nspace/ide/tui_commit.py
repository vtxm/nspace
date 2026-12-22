"""The Commit view of the terminal IDE's left area (Ctrl+K), as the window's: the changed files with their
checkboxes (space stages), several of them selected (Ctrl+click adds one, Shift+click and Shift+arrows a range,
Ctrl+A all), "Rollback selected" (Ctrl+Alt+Z) with a window listing the files, and the commit message under the
tree with its Commit button (Ctrl+Enter)."""
from __future__ import annotations

import time

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Static, TextArea, Tree

PICKED = "on #264f78"


def commit_box() -> ComposeResult:
    """Under the tree, as in the window: the message, the counts and Commit, then on the left Rollback selected and
    what is selected. Shown in the Commit view."""
    with Vertical(id="commit-box", classes="hidden"):
        yield CommitMessage(id="commit-msg", placeholder="Commit message (Ctrl+Enter)")
        yield Static("", id="commit-count")                  # one line of what there is: changed, staged, selected
        with Horizontal(id="commit-bar"):                   # one line of buttons: Rollback on the left, Commit right
            yield Button("Rollback selected", id="commit-rollback", compact=True, tooltip="Rollback the selected files to HEAD (Ctrl+Alt+Z)")
            yield Static("", id="commit-gap")
            yield Button("Commit", id="commit-go", variant="primary", compact=True)


COMMIT_CSS = """
#commit-bar { height: 1; padding: 0 1; }
#commit-gap { width: 1fr; }
#commit-rollback.-none { color: auto 60%; }
#commit-box.hidden { display: none; }

#commit-box { height: auto; border-top: solid $panel-lighten-2; }
#commit-msg { height: 5; }
#commit-count { height: 1; padding: 0 1; color: auto 75%; }
#commit-go { width: auto; min-width: 8; }
"""


class CommitMessage(TextArea):
    BINDINGS = [Binding("ctrl+enter,ctrl+j", "app.commit", "Commit", show=False, priority=True),
                Binding("escape", "app.commit_list", show=False)]


class RollbackWindow(ModalScreen):
    """Rollback N files? The list, the new files apart (only out of git, or deleted when ticked), Cancel / Rollback.
    Returns {"delete": bool} or None."""
    BINDINGS = [Binding("escape", "dismiss(None)", show=False), Binding("enter", "go", show=False)]
    DEFAULT_CSS = """
    RollbackWindow { align: center middle; background: $background 40%; }
    RollbackWindow > Vertical { width: 80%; max-width: 100; height: auto; max-height: 80%; border: round $warning;
                                background: $panel; padding: 0 1; }
    RollbackWindow VerticalScroll { height: auto; max-height: 20; background: $surface; margin: 1 0; }
    RollbackWindow .btns { height: auto; align-horizontal: right; }
    RollbackWindow Button { margin-left: 2; }
    """

    def __init__(self, files: list[str], status: dict):
        super().__init__()
        self.files, self.status = files, status

    def compose(self) -> ComposeResult:
        n = len(self.files)
        new = [f for f in self.files if self.status.get(f) in ("added", "untracked")]
        with Vertical():
            yield Static(Text.assemble((f"Rollback {n} file{'s' if n > 1 else ''}?", "bold"),
                                       ("  Their changes are lost: they go back to HEAD.", "dim")))
            with VerticalScroll():
                for f in self.files:
                    yield Static(Text.assemble(f, (" (new)", "dim") if f in new else ""))
            if new:
                yield Checkbox(f"Delete the new files ({len(new)}); else they only leave git", id="rb-del")
            with Horizontal(classes="btns"):
                yield Button("Cancel", id="rb-no", compact=True)
                yield Button("Rollback", id="rb-yes", variant="warning", compact=True)

    def on_mount(self):
        self.query_one("#rb-yes", Button).focus()

    def action_go(self):
        dl = self.query("#rb-del")
        self.dismiss({"delete": bool(dl and dl.first(Checkbox).value)})

    @on(Button.Pressed, "#rb-yes")
    def yes(self):
        self.action_go()

    @on(Button.Pressed, "#rb-no")
    def no(self):
        self.dismiss(None)


class CommitMixin:
    """The IDE app's side of the Commit view (its handlers are called by the app's: @on needs a Textual class)."""

    def commit_state(self) -> dict:
        if not hasattr(self, "_cst"):
            self._cst = {"pick": set(), "anchor": None, "click": None, "shift": False, "rows": [], "staged": set(), "status": {}}
        return self._cst

    def commit_ui(self):
        """The bar and the message box: only while the Commit view is in front of the left area."""
        on_ = self.left_mode == "commit" and not self._area_cur().get("left")
        self.query_one("#commit-box").set_class(not on_, "hidden")

    async def fill_commit(self, tree: Tree):
        r = await self.core.commit_tree(self.project)
        cs = self.commit_state()
        cs["filling"] = True
        self.call_after_refresh(lambda: self.set_timer(0.05, lambda: cs.update(filling=False)))
        cs["staged"] = set(r["staged"])
        rows, status = [], {}

        def walk(items):
            for it in items:
                rows.append(it)
                if not it["dir"]:
                    status[it["rel"]] = it.get("status")
                walk(it.get("children", []))
        walk(r["tree"])
        cs["rows"], cs["status"] = rows, status
        keep = {x["rel"] for x in rows}
        cs["pick"] = {x for x in cs["pick"] if x in keep}

        def add(node, items):
            for it in items:
                if it["dir"]:
                    add(node.add(self.commit_label(it), data=it, expand=True), it.get("children", []))
                else:
                    node.add_leaf(self.commit_label(it), data=it)
        add(tree.root, r["tree"])
        cs["counts"] = f"{r['count']} changed, {len(r['staged'])} staged"
        self.paint_picks()

    def commit_label(self, it: dict) -> Text:
        from nspace.ide.tui import status_style
        cs = self.commit_state()
        label = Text(("☑ " if it["rel"] in cs["staged"] else "☐ ") if not it["dir"] else "")
        label.append(it["name"], style=status_style(it.get("status")))
        if it["rel"] in cs["pick"]:
            label.stylize(PICKED)
        return label

    def _commit_nodes(self):
        tree = self.query_one("#tree", Tree)
        out = []

        def walk(n):
            for c in n.children:
                out.append(c)
                walk(c)
        walk(tree.root)
        return out

    def paint_picks(self):
        for n in self._commit_nodes():
            if isinstance(n.data, dict):
                n.set_label(self.commit_label(n.data))
        n = len(self.picked_files())
        self.query_one("#commit-count", Static).update(self.commit_state().get("counts", "") + (f", {n} selected" if n else ""))
        # new files only (red: not in git): Add selected; anything changed or staged among them: Rollback selected
        b = self.query_one("#commit-rollback", Button)
        b.label = "Add selected" if self.adding() else "Rollback selected"
        b.tooltip = "Add the selected new files to git" if self.adding() else "Rollback the selected files to HEAD (Ctrl+Alt+Z)"
        b.set_class(not n, "-none")

    def adding(self) -> bool:
        """The selection is only new files (untracked): its button adds them."""
        files, st = self.picked_files(), self.commit_state()["status"]
        return bool(files) and all(st.get(f) == "untracked" for f in files)

    async def action_commit_button(self):
        if self.adding():
            files = self.picked_files()
            await self.core.git_stage(self.project, files, True)
            self.notify(f"Added {len(files)} file{'s' if len(files) > 1 else ''} to git")
            return await self.render_left()
        await self.action_rollback()

    def picked_files(self) -> list[str]:
        """The selected files: a selected folder means its changed files."""
        cs, out = self.commit_state(), set()
        for r in cs["pick"]:
            for x in cs["rows"]:
                if not x["dir"] and (x["rel"] == r or x["rel"].startswith(r + "/")):
                    out.add(x["rel"])
        return sorted(out)

    def commit_pick(self, node, how: str):
        """one: only this row; toggle: Ctrl+click; range: Shift+click / Shift+arrows, from the anchor."""
        if not isinstance(getattr(node, "data", None), dict):
            return
        cs, rel = self.commit_state(), node.data["rel"]
        tree = self.query_one("#tree", Tree)
        if how == "toggle":
            cs["pick"] ^= {rel}
            cs["anchor"] = node.line
        elif how == "range":
            a = cs["anchor"] if cs["anchor"] is not None else node.line
            lo, hi = sorted((a, node.line))
            cs["pick"] = {n.data["rel"] for n in (tree.get_node_at_line(i) for i in range(lo, hi + 1))
                          if n is not None and isinstance(n.data, dict)}
        else:
            cs["pick"], cs["anchor"] = {rel}, node.line
        self.paint_picks()

    # ---------------------------------------------------------------- the tree's events in the Commit view
    def commit_click(self, ev):
        """A mouse press, seen by the app before the tree: its modifiers decide what the selection does; a second
        press at the same place soon after is a double click."""
        cs, now = self.commit_state(), time.monotonic()
        last = cs.get("down")
        chain = 2 if last and now - last[0] < 0.5 and last[1] == (ev.screen_x, ev.screen_y) else 1
        cs["down"] = (now, (ev.screen_x, ev.screen_y))
        cs["click"] = (now, ev.ctrl, ev.shift, chain)

    def _fresh_click(self):
        c = self.commit_state()["click"]
        return c if c and time.monotonic() - c[0] < 0.4 else None

    def commit_highlighted(self, ev):
        """The cursor moved by the keys: it selects (Shift: a range). Not when the list is drawn again."""
        if self.left_mode != "commit" or self._fresh_click() or self.commit_state().get("filling"):
            return
        cs = self.commit_state()
        self.commit_pick(ev.node, "range" if cs["shift"] else "one")
        cs["shift"] = False

    async def commit_selected(self, node) -> bool:
        """A click (one, Ctrl, Shift; a double click opens the diff) or Enter (the diff). True: handled."""
        c = self._fresh_click()
        self.commit_state()["click"] = None
        d = node.data if isinstance(node.data, dict) else None
        if c:
            _, ctrl, shift, chain = c
            self.commit_pick(node, "toggle" if ctrl else "range" if shift else "one")
            if d and not d["dir"] and not ctrl and not shift:
                t = self._diff_tab()
                # a double click opens the diff; a click while a diff of the working tree is shown: that file's
                if chain >= 2 or (t is not None and t.diff_commit is None and t.diff_base is None
                                  and not t.path.endswith(f":{d['rel']}")):
                    await self.commit_open_diff(d["rel"])
                    if chain < 2:
                        self.query_one("#tree", Tree).focus()          # the next click, the arrows: still here
            return True
        if d and not d["dir"]:
            await self.commit_open_diff(d["rel"])
        return True

    def _commit_leaves(self) -> list:
        """The changed files of the Commit view's tree, top to bottom."""
        out = []

        def walk(n):
            for ch in n.children:
                if isinstance(ch.data, dict) and not ch.data.get("dir"):
                    out.append(ch)
                walk(ch)
        walk(self.query_one("#tree", Tree).root)
        return out

    async def commit_open_diff(self, rel: str):
        """A changed file's diff; F7 / F6 there go on through the changed files, the selection here with them."""
        await self.open_diff(rel, files=[n.data["rel"] for n in self._commit_leaves()], on_file=self.commit_show)

    def commit_show(self, rel: str):
        """F7 / F6 went on to this file: it is the one selected, the cursor on it."""
        if self.left_mode != "commit":
            return
        node = next((n for n in self._commit_leaves() if n.data["rel"] == rel), None)
        if node is None:
            return
        p = node.parent
        while p is not None:
            p.expand()
            p = p.parent
        tree = self.query_one("#tree", Tree)
        cs = self.commit_state()

        def go():
            cs["filling"] = True                     # the cursor moved by us: no second pick from its event
            try:
                tree.move_cursor(node)
            finally:
                self.call_after_refresh(lambda: cs.update(filling=False))
            self.commit_pick(node, "one")
        tree.call_after_refresh(go)

    async def commit_key(self, ev, tree: Tree) -> bool:
        """The Commit view's keys on its tree. True: handled."""
        n = tree.cursor_node
        if ev.key in ("shift+up", "shift+down"):
            self.commit_state()["shift"] = True
            (tree.action_cursor_up if ev.key == "shift+up" else tree.action_cursor_down)()
        elif ev.key == "ctrl+a":
            self.commit_state()["pick"] = {x["rel"] for x in self.commit_state()["rows"]}
            self.paint_picks()
        elif ev.key == "ctrl+alt+z":
            await self.action_rollback()
        elif ev.key == "space" and n is not None and isinstance(n.data, dict):
            files = self.picked_files() if n.data["rel"] in self.commit_state()["pick"] else []
            files = files or ([n.data["rel"]] if not n.data["dir"] else [])
            if files:
                cs = self.commit_state()
                await self.core.git_stage(self.project, files, not all(f in cs["staged"] for f in files))
                await self.render_left()
        elif ev.key == "c":
            self.query_one("#commit-msg", TextArea).focus()
        else:
            return False
        ev.stop()
        ev.prevent_default()
        return True

    # ---------------------------------------------------------------- actions
    def action_commit_list(self):
        self.query_one("#tree", Tree).focus()

    async def action_commit(self):
        ta = self.query_one("#commit-msg", TextArea)
        msg = ta.text
        if not msg.strip():
            self.notify("Write a commit message", severity="warning")
            return ta.focus()
        await self.autosave_all()
        try:
            await self.core.git_commit(self.project, msg)
            ta.text = ""
            self.notify("Committed")
        except Exception as e:  # noqa: BLE001
            self.notify(str(e), severity="error")
        await self.render_left()

    async def action_rollback(self):
        files = self.picked_files()
        if not files:
            return self.notify("Select files to roll back", severity="warning")
        status = self.commit_state()["status"]

        async def go(ok):
            if not ok:
                return
            try:
                r = await self.core.git_rollback(self.project, files, ok["delete"])
            except Exception as e:  # noqa: BLE001
                return self.notify(str(e), severity="error")
            for p in r["restored"]:                        # the open editors show the files as they are now
                t = self.tabs.get(p)
                if t is not None and isinstance(t.widget, TextArea) and t.kind == "file":
                    f = await self.core.read_file(p)
                    t.widget.load_text(f.get("text", ""))
                    t.version, t.dirty, t.conflict = f.get("version"), False, False
            self.commit_state()["pick"] = set()
            self.render_tabs()
            self.notify(f"Rolled back {len(files)} file{'s' if len(files) > 1 else ''}")
            await self.render_left()
            self.query_one("#tree", Tree).focus()
        self.push_screen(RollbackWindow(files, status), lambda ok: self.call_later(go, ok))
