"""What the window IDE has and the terminal one did not: find and replace in a file, comments, bookmarks, completion
and quick documentation, git (compare with HEAD, history of a file, blame, branches and worktrees), projects (open,
recent, close, next / previous), settings (languages and servers, secrets). The plugins' parts (agents, tickets, the
execution graph, the terminal, the visualizer) are their own tui.py (tui_host.py).

Keys: those of the window where a terminal delivers them (docs/tui-keys.md); everything is also in F1 (Actions) and
in Ctrl+E (a digit with an empty filter opens a panel, as in the window's switcher).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re

from rich.markdown import Markdown
from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, ContentSwitcher, Input, Static, TextArea, Tree
from textual.widgets.text_area import Selection

# line comments by language (Ctrl+/)
COMMENT = {"java": "//", "kotlin": "//", "javascript": "//", "typescript": "//", "go": "//", "rust": "//", "c": "//",
           "cpp": "//", "css": None, "python": "#", "shell": "#", "toml": "#", "yaml": "#", "sql": "--", "lua": "--",
           "properties": "#", "gradle": "//", "groovy": "//", "scala": "//", "csharp": "//", "php": "//", "ruby": "#",
           "tlaplus": "\\*"}

EXTRA_BINDINGS = [
    Binding("ctrl+f", "find_in_file", show=False, priority=True),
    Binding("ctrl+r", "voice", show=False, priority=True),          # as in the window; replace: the Ctrl+F bar
    Binding("ctrl+shift+r", "voice_cancel", show=False, priority=True),
    Binding("ctrl+shift+full_stop,ctrl+full_stop", "speech_stop", show=False, priority=True),
    Binding("ctrl+slash,ctrl+underscore", "comment", show=False, priority=True),
    Binding("ctrl+space,ctrl+@", "complete", show=False, priority=True),
]

# F1 (Actions): what has no key of its own in a terminal, with the window's names
EXTRA_ACTIONS = [
    ("Find…", "Ctrl+F", "find_in_file"), ("Replace…", "Ctrl+F", "replace_in_file"),
    ("Cancel the Recording (nothing is sent)", "Ctrl+Shift+R", "voice_cancel"),
    ("Stop the Agent Speaking", "Ctrl+Shift+.", "speech_stop"),
    ("Comment with Line Comment", "Ctrl+/", "comment"), ("Basic Completion", "Ctrl+Space", "complete"),
    ("Quick Documentation", "", "quick_doc"), ("Next Highlighted Error", "", "next_error"),
    ("Toggle Soft Wrap", "", "wrap"), ("Undo", "Ctrl+Z", "undo"), ("Redo", "Ctrl+Y", "redo"), ("Select All", "Ctrl+A", "select_all"),
    ("Save All", "", "save_all"),
    ("Toggle Bookmark", "", "bookmark"), ("Set Bookmark…", "Ctrl+Q, B", "bookmark_ask"), ("Bookmarks…", "Ctrl+E, 8", "bookmarks"),
    ("Compare with HEAD", "", "compare_head"), ("Git History of the Current File", "", "file_history"),
    ("Annotate with Git Blame (on / off)", "Ctrl+Q, L", "blame_toggle"), ("Branches and Worktrees…", "Ctrl+Q, C", "branches"),
    ("Diff with Branch… (as a pull request)", "Ctrl+Q, D", "diff_branch"),
    ("Add Code Note… (the caret's line or the selection)", "Ctrl+Q, W", "note_add"), ("Code Notes", "Ctrl+E, 5", "code_notes"), ("Open the Current Folder as a Project", "Ctrl+\\", "open_cwd"),
    ("Open File or Folder…", "", "open_path"), ("Open Recent Project…", "", "recent_projects"),
    ("Close Project", "", "close_project"), ("Next Project", "", "cycle_project(1)"), ("Previous Project", "", "cycle_project(-1)"),
    ("Exit and Stop Service", "Ctrl+Q, \\", "exit_stop"), ("Keys", "F1", "keys_help"),
    ("Settings: Languages and Language Servers", "", "languages"), ("Settings: Secrets", "", "secrets"),
    ("Scheduled Tasks…", "", "scheduled_tasks"), ("Problems (failed scheduled tasks…)", "", "problems"),
    ("Find Usages: Show", "Ctrl+E, 3", "show_bottom"),
]


def _when(t) -> str:
    try:
        return f"{dt.datetime.fromtimestamp(float(t)):%y-%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


# ------------------------------------------------------------------------------------------- widgets
class FindBar(Vertical):
    """Find and replace in the file: two compact rows under the editor, as the window's search panel.
    Enter / ↓ next, ↑ previous; in the replace row Enter replaces the match and goes to the next one, Alt+A replaces
    all; Alt+C match case, Alt+W words, Alt+X regex; Tab between the fields; Esc closes. Every button is a click too."""
    DEFAULT_CSS = """
    FindBar { height: 2; dock: bottom; background: $panel; display: none; }
    FindBar.on { display: block; }
    FindBar > Horizontal { height: 1; }
    FindBar .lab { width: 9; color: auto 75%; padding: 0 1; }
    FindBar Input { width: 1fr; height: 1; border: none; padding: 0 1; background: $boost; }
    FindBar Input:focus { border: none; background: $accent 25%; }
    FindBar .btns { width: auto; padding: 0 1; link-style: none; link-color: $text; link-background: transparent;
                    link-style-hover: bold; link-background-hover: $panel-lighten-2; link-color-hover: $text; }
    FindBar #fb-info { width: 12; color: auto 75%; padding: 0 1; }
    """
    BINDINGS = [Binding("escape", "close", show=False, priority=True), Binding("down", "step(1)", show=False, priority=True),
                Binding("up", "step(-1)", show=False, priority=True), Binding("alt+a", "replace_all", show=False, priority=True),
                Binding("alt+c", "toggle('case')", show=False, priority=True),
                Binding("alt+w", "toggle('words')", show=False, priority=True),
                Binding("alt+x", "toggle('regex')", show=False, priority=True)]

    def __init__(self, app):
        super().__init__(id="findbar")
        self.ide = app
        self.case = self.words = self.regex = False

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Static("Find", classes="lab")
            yield Input(placeholder="text", id="fb-find")
            yield Static("", id="fb-info")
            yield Static("", id="fb-opts", classes="btns")
        with Horizontal():
            yield Static("Replace", classes="lab")
            yield Input(placeholder="with (Enter: this one)", id="fb-repl")
            yield Static("", id="fb-rbtns", classes="btns")

    def on_mount(self):
        self._buttons()

    def _buttons(self):
        def b(label, act, on=False):
            return (f" {label} ", Style(bold=on, reverse=on) + Style(meta={"@click": f"app.findbar('{act}')"}))
        self.query_one("#fb-opts", Static).update(Text.assemble(
            b("Aa", "case", self.case), b("W", "words", self.words), b(".*", "regex", self.regex),
            b("↑", "prev"), b("↓", "next"), b("×", "close")))
        self.query_one("#fb-rbtns", Static).update(Text.assemble(b("Replace", "one"), b("All", "all")))

    def open(self, replace: bool, text: str = ""):
        self.set_class(True, "on")
        f = self.query_one("#fb-find", Input)
        if text:
            f.value = text
        (self.query_one("#fb-repl", Input) if replace and f.value else f).focus()
        self.count()

    def action_close(self):
        self.remove_class("on")
        ed = self.ide.active_editor()
        if ed:
            ed.focus()

    def action_toggle(self, what: str):
        setattr(self, what, not getattr(self, what))
        self._buttons()
        self.count()

    def action_toggle_case(self):
        self.action_toggle("case")

    def _matches(self, ta: TextArea) -> list[tuple[int, int]]:
        q = self.query_one("#fb-find", Input).value
        if not q:
            return []
        pat = q if self.regex else re.escape(q)
        if self.words:
            pat = rf"\b(?:{pat})\b"
        try:
            rx = re.compile(pat, 0 if self.case else re.IGNORECASE)
        except re.error:
            return []
        return [(m.start(), m.end()) for m in rx.finditer(ta.text) if m.end() > m.start()]

    @staticmethod
    def _loc(text: str, i: int) -> tuple[int, int]:
        line = text.count("\n", 0, i)
        return line, i - (text.rfind("\n", 0, i) + 1)

    @staticmethod
    def _off(text: str, loc: tuple[int, int]) -> int:
        lines = text.split("\n")
        return sum(len(x) + 1 for x in lines[:loc[0]]) + loc[1]

    def count(self, at: int | None = None):
        ta = self.ide.active_editor()
        ms = self._matches(ta) if ta else []
        q = self.query_one("#fb-find", Input).value
        k = f"{at + 1}/{len(ms)}" if at is not None and ms else (f"{len(ms)} found" if ms or not q else "no matches")
        self.query_one("#fb-info", Static).update(k)

    def action_step(self, d: int):
        ta = self.ide.active_editor()
        if not ta:
            return
        ms = self._matches(ta)
        if not ms:
            return self.count()
        text = ta.text
        cur = self._off(text, ta.selection.end if d > 0 else ta.selection.start)
        if d > 0:
            i = next((k for k, (s, _) in enumerate(ms) if s >= cur), 0)
        else:
            i = next((k for k in range(len(ms) - 1, -1, -1) if ms[k][1] <= cur), len(ms) - 1)
        s, e = ms[i]
        ta.selection = Selection(self._loc(text, s), self._loc(text, e))
        ta.scroll_cursor_visible(center=True)
        self.count(i)

    @on(Input.Changed, "#fb-find")
    def _changed(self):
        ta = self.ide.active_editor()
        if ta:      # from where the search started: the first match at or after the caret
            ta.selection = Selection(ta.selection.start, ta.selection.start)
            self.action_step(1)

    @on(Input.Submitted, "#fb-find")
    def _next(self):
        self.action_step(1)

    @on(Input.Submitted, "#fb-repl")
    def _replace_one(self):
        ta = self.ide.active_editor()
        if not ta or ta.read_only:
            return
        ms = self._matches(ta)
        text = ta.text
        s, e = self._off(text, ta.selection.start), self._off(text, ta.selection.end)
        if (s, e) in ms:
            ta.replace(self._with(text[s:e]), ta.selection.start, ta.selection.end)
        self.action_step(1)

    def _with(self, found: str) -> str:
        rep = self.query_one("#fb-repl", Input).value
        if not self.regex:
            return rep
        q = self.query_one("#fb-find", Input).value
        try:                                    # $1 / \1 groups, as in the window
            return re.sub(q, rep.replace("$", "\\"), found, count=1, flags=0 if self.case else re.IGNORECASE)
        except re.error:
            return rep

    def action_replace_all(self):
        ta = self.ide.active_editor()
        if not ta or ta.read_only:
            return
        ms = self._matches(ta)
        if not ms:
            return
        text = ta.text
        out, last = [], 0
        for s, e in ms:
            out.append(text[last:s] + self._with(text[s:e]))
            last = e
        new = "".join(out) + text[last:]
        end = self._loc(text, len(text))
        ta.replace(new, (0, 0), end)                # one edit: one undo
        self.ide.notify(f"{len(ms)} replaced")
        self.count()


class Doc(ModalScreen):
    """A text to read (quick documentation, a ticket, a commit): markdown, Esc closes."""
    BINDINGS = [Binding("escape,q", "dismiss(None)", show=False)]
    DEFAULT_CSS = """
    Doc { align: center middle; background: $background 30%; }
    Doc > Vertical { width: 90%; max-width: 120; height: auto; max-height: 85%; border: round $accent; background: $panel; padding: 0 1; }
    Doc VerticalScroll { height: auto; max-height: 100%; }
    Doc .btns { height: auto; align-horizontal: right; }
    """

    def __init__(self, title: str, body: str):
        super().__init__()
        self.title_, self.body = title, body

    def compose(self) -> ComposeResult:
        with Vertical() as v:
            v.border_title = self.title_
            v.border_subtitle = "Esc close"
            yield VerticalScroll(Static(Markdown(self.body or "_nothing_")))
            with Horizontal(classes="btns"):
                yield Button("Close", id="doc-close", compact=True)

    @on(Button.Pressed, "#doc-close")
    def close(self):
        self.dismiss(None)


class Shown(Static):
    """A read-only text in an editor tab (blame): it scrolls with the keys."""
    can_focus = True


# ------------------------------------------------------------------------------------------- the mixin
class Extra:
    """The actions this module adds to IdeTui (self is the app)."""

    # ---------------------------------------------------------------- find and replace, comments
    def action_find_in_file(self, replace: bool = False):
        # a panel with a search of its own (Git history): Ctrl+F there is its search, as in the window
        for w in (self.focused.ancestors_with_self if self.focused is not None else []):
            if callable(getattr(w, "panel_find", None)):
                return w.panel_find()
        ta = self.active_editor()
        if not ta:
            return
        sel = ta.selected_text
        self.query_one(FindBar).open(replace, sel if sel and "\n" not in sel else "")

    def action_replace_in_file(self):
        self.action_find_in_file(True)

    def action_find_next(self):
        """F3: the next match of the find bar's text (as in the window)."""
        fb = self.query_one(FindBar)
        if fb.query_one("#fb-find", Input).value:
            fb.action_step(1)
        else:
            self.action_find_in_file()

    def action_findbar(self, what: str):
        """The find bar's buttons (a click)."""
        fb = self.query_one(FindBar)
        if what in ("case", "words", "regex"):
            fb.action_toggle(what)
        elif what in ("next", "prev"):
            fb.action_step(1 if what == "next" else -1)
        elif what == "one":
            fb._replace_one()
        elif what == "all":
            fb.action_replace_all()
        elif what == "close":
            fb.action_close()

    def action_comment(self):
        ta = self.active_editor()
        t = self.tabs.get(self.active or "")
        if not ta or ta.read_only or not t:
            return
        mark = COMMENT.get(t.language, "//")
        if not mark:
            return self.notify(f"no line comment in {t.language}")
        sel = ta.selection
        a, b = sorted([sel.start[0], sel.end[0]])
        if b > a and sel.end == (b, 0) or (sel.start == (b, 0) and b > a):
            b -= 1
        lines = [ta.document.get_line(i) for i in range(a, b + 1)]
        body = [x for x in lines if x.strip()]
        off = all(x.lstrip().startswith(mark) for x in body) if body else False
        ind = min((len(x) - len(x.lstrip()) for x in body), default=0)
        out = []
        for x in lines:
            if not x.strip():
                out.append(x)
            elif off:
                i = x.index(mark)
                rest = x[i + len(mark):]
                out.append(x[:i] + (rest[1:] if rest.startswith(" ") else rest))
            else:
                out.append(x[:ind] + mark + " " + x[ind:])
        ta.replace("\n".join(out), (a, 0), (b, len(lines[-1])))
        if a == b:                                        # one line: down to the next, as in IDEA
            ta.move_cursor((min(a + 1, ta.document.line_count - 1), sel.end[1]))

    def action_wrap(self):
        ta = self.active_editor()
        if ta:
            ta.soft_wrap = not ta.soft_wrap
            self.render_status("soft wrap " + ("on" if ta.soft_wrap else "off"))

    def action_undo(self):
        ta = self.active_editor()
        if ta:
            ta.undo()

    def action_redo(self):
        ta = self.active_editor()
        if ta:
            ta.redo()

    async def action_save_all(self):
        n = 0
        for t in list(self.tabs.values()):
            if t.dirty and isinstance(t.widget, TextArea):
                r = await self.core.save_file(t.path, t.widget.text, t.version, t.eol)
                if r.get("conflict"):
                    self.notify(f"{t.name}: changed on disk by another program", severity="warning")
                    continue
                t.version, t.dirty, t.conflict = r["version"], False, False
                n += 1
        self.render_tabs()
        self.render_status(f"saved {n}")

    # ---------------------------------------------------------------- autosave, as in IDEA and the window
    # A file of an open project that exists on disk is saved a moment after the typing stops, when another tab is
    # shown, before a tab closes, before a commit, when the terminal loses the focus and at the exit. A file changed
    # on disk by another program is not overwritten: its autosave stops, Ctrl+S asks.
    def autosaves(self, t) -> bool:
        return (t is not None and t.kind == "file" and isinstance(t.widget, TextArea) and not t.widget.read_only
                and t.version is not None and not t.conflict and self.core.project_for(t.path) is not None)

    def autosave_soon(self, t):
        old = getattr(t, "_as", None)
        if old:
            old.stop()
        t._as = self.set_timer(1.0, lambda: self.call_later(self.autosave, t))

    async def autosave(self, t):
        if not t.dirty or not self.autosaves(t) or t.path not in self.tabs:
            return
        if t.saving:
            return self.autosave_soon(t)
        t.saving = True
        try:
            text = t.widget.text
            r = await self.core.save_file(t.path, text, t.version, t.eol)
            if r.get("conflict"):
                t.conflict = True
                self.notify(f"{t.name}: changed on disk by another program; autosave stopped (Ctrl+S overwrites)", severity="warning", timeout=10)
                return
            t.version = r["version"]
            if t.widget.text == text:
                t.dirty = False
                self.render_tabs()
        except Exception as e:  # noqa: BLE001
            self.render_status(f"{t.name}: autosave failed: {e}")
        finally:
            t.saving = False

    async def autosave_all(self):
        for t in list(self.tabs.values()):
            if t.dirty and self.autosaves(t):
                await self.autosave(t)

    def on_app_blur(self, _ev):
        self.call_later(self.autosave_all)

    # ---------------------------------------------------------------- Ctrl+Q, F1 and the keys of any layout
    def action_leader(self):
        from nspace.ide.tui_keys import LEADER, KeyWindow, _rows
        scr = self.screen
        own = list(getattr(scr, "LEADER", None) or [])      # the shown screen's own keys (Tickets: W, Q) come first
        rows = own + [r for r in LEADER if r[0] not in {o[0] for o in own}]

        def chosen(k):
            if not k:
                return
            if any(k == o[0] for o in own):
                act = next(a for key, _, a in own if key == k)
                return self.call_later(scr.run_action, act)
            if k in "123456789":
                return self.call_later(self.action_goto_bookmark, k)
            act = next((a for key, _, a in LEADER if key == k), None)
            if act:
                self.call_later(self.run_action, act)
        title = "Ctrl+Q" + (f" · {getattr(scr, 'title_', None) or getattr(scr, 'plugin_screen', '')}" if own else "")
        self.push_screen(KeyWindow(title, _rows([(k.upper(), t) for k, t, _ in rows])), chosen)

    def _cycle_pick(self, title: str, rows: list[str], cur: int, d: int, keys: dict, take):
        from nspace.ide.tui_keys import PickWindow
        n = len(rows)
        if n < 2:
            return
        first = (max(cur, 0) + d) % n
        self.push_screen(PickWindow(title, rows, cur, first, keys),
                         lambda i: i is not None and i != cur and self.call_later(take, i))

    def action_pick_project(self, d: int):
        ps = self.core.snapshot()["projects"]
        ids = [p["id"] for p in ps]

        async def take(i):
            await self._switch_project(ids[i])
        self._cycle_pick("Projects", [f"{p.get('name') or p['id']}  {p.get('root') or ''}" for p in ps],
                   ids.index(self.project) if self.project in ids else 0, d, {"]": 1, "[": -1}, take)

    def action_pick_view(self, d: int):
        views = [(None, "Code")] + [(s.id, s.title) for s in self.plugins.screens.values()]
        cur = getattr(self.screen, "plugin_screen", None)
        i = next((k for k, (v, _) in enumerate(views) if v == cur), 0)

        def take(k):
            v = views[k][0]
            self.plugins.show_screen(v) if v else self.plugins.hide_screen()
        self._cycle_pick("Views", [t for _, t in views], i, d, {"=": 1, "+": 1, "-": -1}, take)

    async def action_keys_help(self):
        from nspace.ide.tui_keys import help_window
        try:                                     # which commit the IDE and the service run (as the window's About)
            v = await asyncio.wait_for(self.core.version(), 3)
            ver = f"IDE {v['ide']['text']}" + (f" · service {v['service']['text']}" if v.get("service") else "")
        except Exception:  # noqa: BLE001
            from nspace import version_text
            ver = f"IDE {version_text()}"
        self.push_screen(help_window(ver), lambda k: k == "a" and self.call_later(self.action_find_action))

    def action_bookmark_ask(self):
        from nspace.ide.tui_keys import bookmark_window
        if not self.active_editor():
            return self.notify("Bookmarks are set in an editor")
        self.push_screen(bookmark_window(), lambda k: k and k in "123456789" and self.action_bookmark(k))

    async def action_goto_bookmark(self, digit: str):
        b = self._bm().get(digit)
        if not b:
            return self.notify(f"No bookmark {digit} (Ctrl+Q, B sets it)")
        await self.core.open_tab(b["path"], b["line"], 1)

    def action_history_here(self):
        """Ctrl+Q, J: the history of the selected file or folder in the project tree, else of the file in the editor."""
        tree = self.query_one("#tree", Tree)
        if self.focused is tree and self.left_mode == "project" and tree.cursor_node is not None:
            d = tree.cursor_node.data
            p = self.core.projects.get(self.project or "")
            if isinstance(d, dict) and p:
                return self.action_file_history(p.abs(d["rel"]))
        t = self.tabs.get(self.active or "")
        if t and t.kind == "file":
            return self.action_file_history(t.path)
        return self.action_git_history()

    async def action_open_cwd(self):
        """Ctrl+\\: the folder the IDE was started in, as a project."""
        await self._open_project(os.getcwd())

    def action_select_all(self):
        w = self.focused
        if isinstance(w, TextArea):
            return w.select_all()
        if isinstance(w, Input):
            return w.select_all() if hasattr(w, "select_all") else w.action_select_all()
        ta = self.active_editor()
        if ta:
            ta.select_all()

    def action_help_quit(self):
        """Ctrl+C where nothing takes it (the tree, a list): copies what is selected there, never quits."""
        w = self.focused
        tree = w if isinstance(w, Tree) else None
        if tree is not None and tree.cursor_node is not None:
            d = tree.cursor_node.data
            text = (d.get("path") or d.get("rel") or d.get("name")) if isinstance(d, dict) else str(tree.cursor_node.label)
            if text:
                self.copy_to_clipboard(str(text))
                self.render_status(f"copied {text}")
            return
        try:
            self.screen.action_copy_text()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- the language server
    async def action_quick_doc(self):
        h = self._here()
        if not h:
            return
        try:
            r = await self.core.hover(h["file"], h["line"], h["col"])
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        md = r.get("markdown") or r.get("text") or ""
        if not md:
            return self.notify("No documentation")
        self.push_screen(Doc("Quick Documentation", md))

    async def action_complete(self):
        ta = self.active_editor()
        h = self._here()
        if not ta or not h or ta.read_only:
            return
        try:
            r = await self.core.complete(h["file"], h["line"], h["col"], explicit=True)
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        items = r.get("items") or []
        if not items:
            return self.notify("No suggestions")
        line = ta.document.get_line(h["line"] - 1)
        m = re.search(r"[\w$]*$", line[:h["col"] - 1])
        word_from = (m.start() if m else h["col"] - 1)

        from nspace.ide.tui_edit import Completion

        def take(x):                    # what was typed since: the word up to the caret now
            r, c = ta.cursor_location
            frm = (x["from_col"] - 1) if x.get("from_col") else word_from
            ta.replace(x.get("insert") or x["label"], (r, frm), (r, c))
            for e in x.get("edits") or []:
                ta.replace(e["text"], (e["line"] - 1, e["col"] - 1), (e["end_line"] - 1, e["end_col"] - 1))
        pre = line[word_from:h["col"] - 1].lower()
        if not any(pre in x["label"].lower() for x in items):
            return self.notify("No suggestions")
        self.push_screen(Completion(ta, items, word_from, take))

    def action_next_error(self):
        ta = self.active_editor()
        d = sorted(self.diags.get(self.active or "") or [], key=lambda x: (x["line"], x.get("col", 1)))
        if not ta or not d:
            return self.render_status("no errors in this file")
        r, c = ta.cursor_location
        nxt = next((x for x in d if (x["line"] - 1, x.get("col", 1) - 1) > (r, c)), d[0])
        self.reveal(ta, {"line": nxt["line"], "col": nxt.get("col")})
        self.render_status(f"{nxt['severity']}: {nxt['message']}")

    # ---------------------------------------------------------------- bookmarks (shared with the window: settings.bookmarks)
    def _bm(self) -> dict:
        p = self.core.projects.get(self.project or "")
        all_ = self.core.state.setdefault("settings", {}).setdefault("bookmarks", {})
        return all_.setdefault(p.root if p else "*", {})

    def action_bookmark(self, digit: str | None = None):
        ta = self.active_editor()
        if not ta or not self.active:
            return self.notify("Bookmarks are set in an editor")
        line = ta.cursor_location[0] + 1
        store = self._bm()
        same = lambda a, b: os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))   # noqa: E731
        here = next((d for d, b in store.items() if same(b["path"], self.active) and b["line"] == line), None)
        if here and (digit is None or digit == here):
            del store[here]
            self.render_status(f"bookmark {here} removed")
        else:
            d = digit or next((x for x in "123456789" if x not in store), None)
            if not d:
                return self.notify("All nine bookmarks are set")
            if here:
                del store[here]
            store[d] = {"path": self.active, "line": line}
            self.render_status(f"bookmark {d}: {os.path.basename(self.active)}:{line}")
        self.core.save_soon()

    def action_bookmarks(self):
        store = self._bm()
        rows = [{"digit": d, **b} for d, b in sorted(store.items())]

        async def src(q):
            return [r for r in rows if not q or q in r["digit"] or q.lower() in r["path"].lower()]
        self._pick("Bookmarks (Enter: go; a digit: go to it)", src,
                   lambda r, q: Text.assemble((f"{r['digit']}  ", "bold yellow"), (os.path.basename(r["path"]), "bold"), (f":{r['line']}  {r['path']}", "dim")),
                   lambda r: self.call_later(self.core.open_tab, r["path"], r["line"], 1), allow_empty=True)

    # ---------------------------------------------------------------- git
    async def action_compare_head(self):
        t = self.tabs.get(self.active or "")
        p = self.core.project_for(self.active) if t and t.kind == "file" else None
        if not p:
            return self.notify("Compare with HEAD: a file of a project")
        await self.open_diff(p.rel(self.active))

    def action_file_history(self, path: str | None = None):
        path = path or self.active
        p = self.core.projects.get(self.project or "") if path else None
        p = self.core.project_for(path) if path and (p is None or not path.startswith(p.root)) else p
        if not p:
            return
        self.show_history(p.rel(path))

    def show_history(self, rel: str | None = None, select: str | None = None, compare: str | None = None):
        """Git history in the bottom panel, as the window's: of the project, or of a file or folder (rel)."""
        from nspace.ide.tui_history import HistoryView
        from nspace.ide.tui_host import PanelSpec
        title = f"History of {rel.rstrip('/').rsplit('/', 1)[-1]}" if rel else "Commits of the branch" if compare else "Git history"
        spec = self.plugins.panels_.get("git.history")
        if spec is None:
            spec = self.plugins.panels_["git.history"] = PanelSpec("git.history", title, lambda api, **a: HistoryView(self, **a), "", None, "bottom")
        spec.title = title
        # made once; opened again (another file, another project) it loads that - made anew it would meet the old
        # one, not yet gone, under the same id (it ended the IDE)
        self.show_panel("git.history", path=rel or None, select=select, ref=f"{compare}..HEAD" if compare else None)

    async def action_blame_toggle(self):
        """Ctrl+Q L: blame on (its tab beside the file), again: off (the tab closes, back to the file)."""
        t = self.tabs.get(self.active or "")
        if t and t.kind == "blame":
            src = t.source
            await self.action_close_tab()
            if src in self.tabs:
                await self.show_tab(src)
            return
        if t and f"blame:{t.path}" in self.tabs:
            cur = t.path
            await self.show_tab(f"blame:{t.path}")
            await self.action_close_tab()
            if cur in self.tabs:
                await self.show_tab(cur)
            return
        await self.action_blame()

    async def action_blame(self):
        t = self.tabs.get(self.active or "")
        ta = self.active_editor()
        if not t or not ta or t.kind != "file":
            return
        try:
            r = await self.core.git_blame(t.path, ta.text)
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        rows = r.get("lines") or []
        times = [x["time"] for x in rows if x and x.get("hash")]
        lo, hi = (min(times), max(times)) if times else (0, 1)
        out = Text()
        prev = None
        for i, line in enumerate(ta.text.split("\n")):
            b = rows[i] if i < len(rows) else None
            if b and b.get("hash"):
                age = (b["time"] - lo) / (hi - lo) if hi > lo else 1
                style = f"rgb({int(90 + 120 * age)},{int(110 + 100 * age)},{int(130 + 110 * age)})"
                lab = "" if b["hash"] == prev else f"{_when(b['time'])[:8]} {(b.get('author') or '')[:21]}"
                out.append(f"{lab:<31}", style=style)
                prev = b["hash"]
            else:
                out.append(f"{'not committed':<31}", style="dim italic")
                prev = None
            out.append(f"{i + 1:>5}  ", style="dim")
            out.append(line + "\n")
        key = f"blame:{t.path}"
        tab = self.ensure_tab(key, t.language, "blame", f"{t.name} (blame)")
        tab.project = getattr(self.core.project_for(t.path), "id", None)
        from textual.widgets import ContentSwitcher
        sw = self.query_one("#editors", ContentSwitcher)
        if tab.widget is not None:
            tab.widget.remove()
        tab.widget = VerticalScroll(Shown(out), id=self.tab_wid())
        tab.source = t.path
        await sw.mount(tab.widget)
        await self.show_tab(key)
        tab.widget.scroll_to(y=max(0, ta.cursor_location[0] - 5), animate=False)

    async def action_branches(self):
        if not self.project:
            return
        try:
            b = await self.core.git_branches(self.project)
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        rows = [{"kind": "new", "name": "", "title": "+ New branch from HEAD…"}]
        from nspace.ide.tui import main_first
        cur = b.get("current")
        # the current first, then main and master (the local ones before origin's)
        rows += sorted(main_first([{"kind": "local", **x} for x in b["local"]]), key=lambda r: r["name"] != cur)
        # a worktree on a branch is marked on that branch's line (the window's); one on no branch has a line of its own
        rows += [{"kind": "worktree", "name": w["path"], **w} for w in b["worktrees"] if not w["here"] and not w.get("branch")]
        rows += main_first([{"kind": "remote", **x} for x in b["remote"]])

        shown = {"all": False}

        async def src(q):
            from nspace.ide.tui import shown_branches
            hit = [r for r in rows[1:] if not q or q.lower() in (r.get("name") or "").lower()]
            return rows[:1] + shown_branches(hit, shown, q)

        def render(r, q):
            from nspace.ide.tui import more_row
            if r["kind"] == "more":
                return more_row(r)
            if r["kind"] == "new":
                return Text(r["title"], style="bold")
            from nspace.ide.tui import branch_text
            tag = {"local": "", "remote": "remote  ", "worktree": "worktree  "}[r["kind"]]
            return branch_text(r, "● " if r["kind"] == "local" and r["name"] == cur else "  ", tag)

        async def take(r):
            from nspace.ide.tui import Prompt
            if r["kind"] == "new":
                return self.push_screen(Prompt("New branch name"), lambda v: v and self.call_later(self._checkout, v, True))
            if r["kind"] == "worktree" or r.get("worktree"):
                return await self._open_project(r.get("path") or r["worktree"])
            await self._checkout(r["name"])
        self._pick(f"Branches and Worktrees (current: {cur})", src, render, lambda r: self.call_later(take, r), allow_empty=True)

    async def _checkout(self, name, create=False, stash=False):
        r = await self.core.git_checkout(self.project, name, create=create, stash=stash)
        if r.get("ok"):
            self.notify(f"on {r.get('branch')}" + (f" — the stash did not apply: {r['stash_conflict']}" if r.get("stash_conflict") else ""))
            self.render_top()
            self.notes_reload()                              # another branch: its notes
            await self.render_left()
            return
        if r.get("worktree"):
            return await self._open_project(r["worktree"])
        if r.get("dirty") and not stash:
            # local changes stand in the way: a worktree of its own for the branch (nothing moves here), or a smart
            # checkout, as the window asks
            choices = [{"v": "worktree", "t": "Open in a new worktree", "n": "nothing is stashed: this folder stays as it is"},
                       {"v": "stash", "t": "Smart checkout", "n": "stash the changes, switch here, put them back"}]

            async def src(q):
                return choices

            def render(c, q):
                return Text.assemble((c["t"], "bold"), (f"  {c['n']}", "italic"))

            async def take(c):
                if c["v"] == "stash":
                    return await self._checkout(name, create, True)
                w = await self.core.git_worktree_new(self.project, name)
                if not w.get("ok"):
                    return self.notify(f"New worktree for {name}: {w.get('error')}", severity="error")
                self.notify(f"{name} in a new worktree: {w['path']}")
                await self._open_project(w["path"])
            return self._pick(f"Local changes would be overwritten by {name}", src, render, lambda c: self.call_later(take, c))
        self.notify(r.get("error") or "checkout failed", severity="error")

    # ---------------------------------------------------------------- projects
    async def _open_project(self, path):
        snap = await self.core.open_paths([path])
        await self._switch_project(snap["active_project"])

    def action_open_path(self):
        from nspace.ide.tui import Prompt
        p = self.core.projects.get(self.project or "")

        def done(v):
            v = (v or "").strip().strip('"')
            if not v:
                return
            v = os.path.expanduser(v)
            if not os.path.isabs(v) and p:
                v = os.path.join(p.root, v)
            if os.path.isdir(v):
                self.call_later(self._open_project, v)
            elif os.path.isfile(v):
                self.call_later(self.core.open_tab, v)
            else:
                self.notify(f"no such file or folder: {v}", severity="warning")
        self.push_screen(Prompt("Open a file or a folder (a path; relative: to the project)", (p.root + os.sep) if p else ""), done)

    def action_recent_projects(self):
        rows = self.core.recent_projects()

        async def src(q):
            return [r for r in rows if not q or q.lower() in f"{r['name']} {r['root']}".lower()]
        self._pick("Open Recent Project", src, lambda r, q: Text.assemble(("● " if r.get("open") else "  ", "green"), (r["name"], "bold"), (f"  {r['root']}", "dim")),
                   lambda r: self.call_later(self._open_project, r["root"]), allow_empty=True)

    async def action_close_project(self):
        if not self.project:
            return
        snap = self.core.close_project(self.project)
        for path in [p for p, t in self.tabs.items() if t.kind == "file" and not self.core.project_for(p) and p not in {x["path"] for x in snap["tabs"]}]:
            self.drop_tab(path)
        self.project = snap.get("active_project")
        self.render_top()
        await self.render_left()
        if snap.get("active_tab") in self.tabs:
            await self.show_tab(snap["active_tab"])
        self.render_tabs()

    async def action_cycle_project(self, d: int):
        ids = [p["id"] for p in self.core.snapshot()["projects"]]
        if len(ids) > 1 and self.project in ids:
            await self._switch_project(ids[(ids.index(self.project) + d) % len(ids)])

    async def action_exit_stop(self):
        try:
            await self.core.stop_service()
        except Exception as e:  # noqa: BLE001
            self.notify(str(e), severity="warning")
        await self.action_quit()

    # ---------------------------------------------------------------- settings
    async def action_languages(self):
        try:
            r = await self.core.languages()
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        rows = []
        for lang in r.get("languages") or []:
            for s in lang.get("servers") or [{"id": None, "title": "none"}]:
                rows.append({"lang": lang["id"], "server": s.get("id"), "title": s.get("title") or s.get("id"),
                             "chosen": s.get("id") == lang.get("chosen"), "ok": s.get("installed", True)})

        async def src(q):
            return [x for x in rows if not q or q.lower() in f"{x['lang']} {x['title']}".lower()]
        self._pick("Languages and Language Servers (Enter: use this one)", src,
                   lambda x, q: Text.assemble(("● " if x["chosen"] else "  ", "green"), (f"{x['lang']:<12}", "bold"), (x["title"] or "", ""),
                                              ("" if x["ok"] else "  not installed", "dim")),
                   lambda x: self.call_later(self._choose_server, x), allow_empty=True)

    async def _choose_server(self, x):
        try:
            await self.core.language_choose(x["lang"], x["server"])
            self.notify(f"{x['lang']}: {x['title']}")
        except Exception as e:  # noqa: BLE001
            self.notify(str(e), severity="error")

    async def action_secrets(self):
        try:
            r = await self.core.secrets_list()
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        rows = r.get("secrets") or r.get("items") or []

        async def src(q):
            return [x for x in rows if not q or q.lower() in str(x.get("name") or x.get("key")).lower()]

        def take(x):
            name = x.get("name") or x.get("key")
            self.push_screen(SecretPrompt(f"New value of {name} (empty: delete)"),
                             lambda v: v is not None and self.call_later(self._secret, name, v))
        self._pick("Secrets (Enter: set; the value is never shown)", src,
                   lambda x, q: Text.assemble((str(x.get("name") or x.get("key")), "bold"),
                                              (f"  {'set' if x.get('set') or x.get('has') else 'not set'}  {x.get('description') or ''}", "dim")),
                   take, allow_empty=True)

    async def _secret(self, name, value):
        try:
            if value:
                await self.core.secret_set(name, value)
            else:
                await self.core.secret_delete(name)
            self.notify(f"{name}: {'set' if value else 'deleted'}")
        except Exception as e:  # noqa: BLE001
            self.notify(str(e), severity="error")

    # ---------------------------------------------------------------- panels (Ctrl+E: a digit or a letter)
    def panels(self) -> list[tuple[str, str, str]]:
        # digits only: a letter starts the filter (the window's letters - T Terminal - need Ctrl, which a terminal
        # does not deliver with a digit or a letter in the switcher)
        own = [("1", "Project", "toggle_tree('project')"), ("3", "Find Usages", "show_bottom"), ("5", "CodeNotes", "code_notes"),
               ("8", "Bookmarks", "bookmarks"),
               ("9", "Git history", "git_history"), ("0", "Commit", "toggle_tree('commit')")]
        taken = {k for k, _, _ in own}
        plug = []
        for k, t, w in self.plugins.panels():      # the IDE's own digits win, then the plugin loaded first; the rest: F1
            if k not in taken:
                taken.add(k)
                plug.append((k, t, f"plugin('{w}')"))
        return sorted(own + plug, key=lambda x: (x[0] == "0", x[0]))

    def action_show_bottom(self):
        if not self.query_one("#bottom-tree", Tree).root.children:
            return self.notify("No Find Usages yet (Alt+F7 / Ctrl+Q, G)")
        self.show_results()

    # ---------------------------------------------------------------- the plugins (tui_host.py)
    def action_plugin(self, what: str):
        self.plugins.fire(self.plugins.do, what)

    # ------------------------------------------------- the right and bottom areas: the plugins' panels as tabs
    # right: Chat, Files (agents); bottom: the IDE's own results (Usages, a plugin's tree) and Terminal.
    _AREAS = {"left": ("#left", "#left-views", "#left-title"), "right": ("#right", "#right-views", "#right-tabs"),
              "bottom": ("#bottom", "#bottom-views", "#bottom-title")}

    def left_tree(self):
        """The left area's own view in front: the project tree (or the commit tree)."""
        self.query_one("#left-views", ContentSwitcher).current = "tree"
        self._area_cur()["left"] = None
        self.query_one("#left-title").display = True
        self.commit_ui()

    def _right_panels(self) -> dict:
        if not hasattr(self, "_rpanels"):
            self._rpanels = {}
        return self._rpanels

    def _area_cur(self) -> dict:
        if not hasattr(self, "_acur"):
            self._acur = {}
        return self._acur

    @property
    def _right_current(self):
        return self._area_cur().get("right")

    def show_panel(self, id: str, focus: bool = True, **args):
        """Shows a plugin's panel in its area (made on first use; its tab stays while the area is open)."""
        spec = self.plugins.panels_.get(id)
        if not spec:
            raise KeyError(f"no panel {id}")
        box, views, _ = self._AREAS[spec.area]
        w = self._right_panels().get(id)
        if w is None:
            lp = self.plugins.loaded.get(spec.plugin)
            w = spec.create(lp.api if lp else None, **args)          # the IDE's own panels (git history): no plugin
            w.id = "rp-" + id.replace(".", "-")
            self._right_panels()[id] = w
            self.query_one(views, ContentSwitcher).mount(w)
            args = {}
        elif args and hasattr(w, "update_args"):
            w.update_args(**args)
        self.query_one(box).remove_class("hidden")
        self.call_after_refresh(self._front_panel, id, focus)

    def _front_panel(self, id: str, focus: bool):
        w = self._right_panels().get(id)
        spec = self.plugins.panels_.get(id)
        if w is None or spec is None or not w.is_attached:
            return
        self.query_one(self._AREAS[spec.area][1], ContentSwitcher).current = w.id
        self._area_cur()[spec.area] = id
        if spec.area == "left":              # one view at a time, as in the window: the panel has its own header
            self.query_one("#left-title").display = False
            self.commit_ui()
        else:
            self.render_area_tabs(spec.area)
        if hasattr(w, "shown"):
            w.shown()
        if focus:
            self._focus_panel(w)

    def _focus_panel(self, w, again: int = 3):
        """The panel's own place of the keys (its input), once the panel is built: a panel made a moment ago has
        no children yet (a click on its tab ended the IDE)."""
        from textual.css.query import NoMatches
        target = getattr(w, "focus_target", None)
        try:
            (target() if callable(target) else w).focus()
        except NoMatches:
            if again and w.is_attached:
                self.call_after_refresh(self._focus_panel, w, again - 1)
            elif w.is_attached:
                w.focus()

    def toggle_panel(self, id: str):
        spec = self.plugins.panels_.get(id)
        box = self.query_one(self._AREAS[spec.area if spec else "right"][0])
        if not box.has_class("hidden") and self._area_cur().get(spec.area if spec else "right") == id \
                and self.focused is not None and box in self.focused.ancestors_with_self:
            return self.hide_area(spec.area)
        self.show_panel(id)

    def hide_area(self, area: str):
        box = self.query_one(self._AREAS[area][0])
        if self.focused is not None and box in self.focused.ancestors_with_self:
            ed = self.active_editor()
            if ed:
                ed.focus()
        box.add_class("hidden")

    def hide_right(self):
        self.hide_area("right")

    def drop_panel(self, id: str):
        w = self._right_panels().pop(id, None)
        if w is not None:
            w.remove()
        for area, cur in list(self._area_cur().items()):
            if cur == id:
                self._area_cur()[area] = None
                if area == "right" and not any(p.area == "right" for k, p in self.plugins.panels_.items() if k in self._right_panels()):
                    self.query_one("#right").add_class("hidden")
                if area == "bottom":
                    self.show_results()
                if area == "left":
                    self.left_tree()
        self.render_area_tabs("right")
        self.render_area_tabs("bottom")

    def render_right_tabs(self):
        self.render_area_tabs("right")

    def render_area_tabs(self, area: str):
        out = Text()
        cur = self._area_cur().get(area)
        if area == "bottom":                   # Find Usages' scope: while its tree is in front
            for w in self.query("#usages-scope"):
                w.display = cur is None and getattr(self, "_usages", None) is not None
        if area == "bottom" and (cur is None or self.query_one("#bottom-tree", Tree).root.children):   # Usages, a tree
            title = getattr(self, "_results_title", "") or "Results"
            out.append(f" {title} ", style=Style.parse("reverse bold" if cur is None else "none") + Style(meta={"@click": "app.results"}))
            out.append("│", style="dim")
        for id, spec in self.plugins.panels_.items():          # every panel of the area: a tab (made when chosen)
            if spec.area != area:
                continue
            out.append(f" {spec.title} ", style=Style.parse("reverse bold" if id == cur else "none")
                       + Style(meta={"@click": f"app.right_tab({id!r})"}))
            out.append("│", style="dim")
        if area == "right":
            pad = max(0, self.query_one("#right").size.width - out.cell_len - 3)
            out.append(" " * pad)
            out.append(" × ", style=Style(meta={"@click": "app.hide_right"}))
        self.query_one(self._AREAS[area][2], Static).update(out)

    def show_results(self, title: str | None = None, focus: bool = True):
        """The bottom area's own tab: the Usages tree (or a plugin's tree) in front."""
        if title is not None:
            self._results_title = title
        self.query_one("#bottom-views", ContentSwitcher).current = "bottom-tree"
        self._area_cur()["bottom"] = None
        self.render_area_tabs("bottom")
        self.query_one("#bottom").remove_class("hidden")
        if focus:
            self.query_one("#bottom-tree", Tree).focus()

    def action_results(self):
        self.show_results()

    def action_right_tab(self, id: str):
        self.show_panel(id)

    def action_hide_right(self):
        self.hide_right()

    def show_tree(self, title: str, roots: list[dict]):
        """A plugin's tree in the bottom panel: {label, path, line, children, expand}; Enter on a node with a path opens it."""
        bt = self.query_one("#bottom-tree", Tree)
        bt.clear()
        self._usages = None                    # a plugin's tree: no usages' scope

        def add(tn, n):
            lab = n.get("label") or ""
            data = {"path": n["path"], "abs_path": n["path"], "line": n.get("line")} if n.get("path") else None
            kids = n.get("children") or []
            c = tn.add(lab, data=data, expand=bool(n.get("expand"))) if kids else tn.add_leaf(lab, data=data)
            for k in kids:
                add(c, k)
        for r in roots:
            add(bt.root, r)
        self.show_results(title)

    # ---------------------------------------------------------------- what plugins push to the window
    def on_plugin_event(self, ev: dict):
        self.plugins.on_event(ev)

    async def ide_command(self, command: str, args: dict):
        """An agent's ide.* command: the ones the terminal can do; the others say it cannot."""
        if command == "ide.command":
            cid, a = args.get("id"), args.get("args") or {}
            if cid in self.plugins.commands:
                r = await self.plugins.run_command(cid, a)
                return r if r is not None else {"ran": cid}
            act = getattr(self, "action_" + str(cid).replace("-", "_").replace(".", "_"), None)
            if act:
                r = act()
                if asyncio.iscoroutine(r):
                    await r
                return {"ran": cid}
            return {"error": f"the terminal IDE has no command {cid}"}
        if command == "ide.state":
            return {"terminal": True, "project": self.project, "file": self.active}
        return {"error": f"{command}: not in the terminal IDE"}


class SecretPrompt(ModalScreen):
    """A value that is not shown while it is typed."""
    BINDINGS = [Binding("escape", "dismiss(None)", show=False)]
    DEFAULT_CSS = """
    SecretPrompt { align: center top; background: $background 30%; }
    SecretPrompt > Vertical { width: 70; height: auto; margin-top: 3; border: round $accent; background: $panel; padding: 0 1; }
    SecretPrompt .btns { height: auto; align-horizontal: right; } SecretPrompt Button { margin-left: 1; }
    """

    def __init__(self, title):
        super().__init__()
        self.title_ = title

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.title_)
            yield Input(password=True)
            with Horizontal(classes="btns"):
                yield Button("OK", id="sp-ok", variant="primary", compact=True)
                yield Button("Cancel", id="sp-cancel", compact=True)

    @on(Button.Pressed)
    def pressed(self, ev):
        self.dismiss(self.query_one(Input).value if ev.button.id == "sp-ok" else None)

    def on_mount(self):
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def done(self, ev):
        self.dismiss(ev.value)


__all__ = ["Extra", "EXTRA_BINDINGS", "EXTRA_ACTIONS", "FindBar", "Doc", "Shown", "SecretPrompt"]
