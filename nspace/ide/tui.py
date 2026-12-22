"""The terminal view of the nspace IDE (Textual): the same core and the same keys as the window, drawn in a
terminal (Windows Terminal, SSH). `nspace ide --tui [paths]`.

Terminals do not deliver every key combination (Ctrl+Shift+letter usually arrives as Ctrl+letter, Ctrl+H as
Backspace, Ctrl+Tab as Tab). What a terminal may lose is also under Ctrl+Q with one more key (tui_keys.py: the same
in the window), and some function keys the window does not use stay as fallbacks: F5 structure, F8 select in the
tree, F9/F10 previous/next method, F12 commit view, Alt+F2 hierarchy. The keys the window has mean the same here
(F1 the keys, F2 next error, F3 next match, F4 jump to source, F6/F7 differences).

The rest of the window's features (find and replace, bookmarks, git, projects, settings, the plugins' panels: agents,
tickets, the execution graph, the terminal, the visualizer) are in tui_extra.py; Ctrl+E opens the panels by digit.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import re
import sys
import time
from dataclasses import dataclass, field

from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.message import Message
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, ContentSwitcher, Input, OptionList, Static, TextArea, Tree
from textual.widgets.option_list import Option
from textual.widgets.text_area import Selection

from nspace import linediff
from nspace.ide.core import IdeCore
from nspace.ide.tui_host import TuiPlugins
from nspace.ide.tui_edit import CodeArea, use_editor_theme
from nspace.ide.tui_keys import remap
from nspace.ide.tui_split import Splitter
from nspace.ide.tui_md import MdPreview, is_markdown
from nspace.ide.tui_commit import COMMIT_CSS, CommitMixin, commit_box
from nspace.ide.tui_extra import EXTRA_ACTIONS, EXTRA_BINDINGS, Extra, FindBar
from nspace.ide.tui_branchdiff import BranchDiffMixin
from nspace.ide.tui_notes import NotesMixin
from nspace.ide.tui_tasks import TasksMixin


def click(action: str) -> Style:
    """A clickable part of a line (tabs, projects, the status line): the mouse runs app.<action>."""
    return Style(meta={"@click": f"app.{action}"})


TS_LANG = {"java": "java", "python": "python", "javascript": "javascript", "typescript": "javascript", "json": "json",
           "markdown": "markdown", "toml": "toml", "yaml": "yaml", "xml": "xml", "html": "html", "css": "css",
           "sql": "sql", "shell": "bash", "rust": "rust", "go": "go", "kotlin": "kotlin", "tlaplus": "tlaplus"}
def status_style(status) -> str:
    """The style of a file by its git status, its color readable on the current theme."""
    from textual.app import active_app

    from nspace.ide.tui_theme import fit
    st = STATUS_STYLE.get(status or "", "")
    try:
        app = active_app.get()
    except LookupError:
        return st
    if not st:
        return st
    color, *rest = st.split(" ")
    return " ".join([fit(color, app), *rest])


STATUS_STYLE = {"untracked": "#e06c75", "added": "#73c991", "modified": "#8cb4ff", "deleted": "#9a9a9a strike", "conflict": "#e5c07b"}

# Kotlin: tree-sitter-kotlin ships no highlight query; these patterns are tried one by one and the ones the
# installed grammar does not know are dropped (node names differ between grammar versions).
KOTLIN_PATTERNS = [
    '["fun" "val" "var" "class" "object" "interface" "if" "else" "when" "for" "while" "do" "return" "import" '
    '"package" "try" "catch" "finally" "throw" "is" "as" "in" "by" "where" "typealias" "constructor" "init"] @keyword',
    '(class_modifier) @keyword', '(member_modifier) @keyword', '(visibility_modifier) @keyword',
    '(inheritance_modifier) @keyword', '(function_modifier) @keyword', '(modifiers (annotation) @attribute)',
    '(annotation) @attribute', '(string_literal) @string', '(character_literal) @string',
    '(line_comment) @comment', '(multiline_comment) @comment', '(block_comment) @comment',
    '(integer_literal) @number', '(long_literal) @number', '(real_literal) @number', '(float_literal) @number',
    '(hex_literal) @number', '(boolean_literal) @boolean', '"null" @constant.builtin', '"this" @variable.builtin',
    '(type_identifier) @type', '(user_type (identifier) @type)',
    '(function_declaration (simple_identifier) @function)', '(function_declaration (identifier) @function)',
    '(call_expression (simple_identifier) @function.call)', '(call_expression (identifier) @function.call)',
    '(class_declaration (type_identifier) @type)',
]


def _register_kotlin(ta: TextArea) -> bool:
    try:
        import tree_sitter_kotlin
        from tree_sitter import Language, Query
    except ImportError:
        return False
    lang = Language(tree_sitter_kotlin.language())
    ok = []
    for p in KOTLIN_PATTERNS:
        try:
            Query(lang, p)
            ok.append(p)
        except Exception:  # noqa: BLE001 - this grammar version names the node differently
            pass
    ta.register_language("kotlin", lang, "\n".join(ok))
    return True


def _register_tlaplus(ta: TextArea) -> bool:
    """TLA+ (and PlusCal in its comments): tree-sitter-tlaplus with the highlight query it ships."""
    try:
        import tree_sitter_tlaplus
        from tree_sitter import Language
    except ImportError:
        return False
    q = os.path.join(os.path.dirname(tree_sitter_tlaplus.__file__), "queries", "highlights.scm")
    try:
        with open(q, encoding="utf-8") as f:
            ta.register_language("tlaplus", Language(tree_sitter_tlaplus.language()), f.read())
    except Exception:  # noqa: BLE001 - a grammar this Textual cannot use: plain text
        return False
    return True


EXTRA_GRAMMARS = {"kotlin": _register_kotlin, "tlaplus": _register_tlaplus}


@dataclass
class TabView:
    path: str
    name: str
    language: str
    kind: str = "file"
    widget: object = None
    version: str | None = None
    eol: str = "\n"
    dirty: bool = False
    hunks: list[int] = field(default_factory=list)
    source: str | None = None
    conflict: bool = False          # changed on disk by another program: no autosave until Ctrl+S
    saving: bool = False
    project: str | None = None      # the project of a diff or blame tab (its key is not a path of the project)


# ------------------------------------------------------------------------------------------- screens
class PickList(OptionList):
    """The picker's list: a click takes the line it lands on. Textual's own takes the option from the style under the
    pointer, which after a hover may be the neighbour's: a click on the second quick filter turned the first one on."""

    async def _on_click(self, event) -> None:
        event.prevent_default()                     # not OptionList's own as well (it would take the neighbour)
        try:
            i = self._lines[event.y + self.scroll_offset.y][0]
        except (IndexError, AttributeError):
            return
        if not self.options[i].disabled:
            self.highlighted = i
            self.action_select()


class ResultsTree(Tree):
    """The bottom panel's tree (Find Usages, a plugin's tree), as the window's: a click chooses; a double click or
    Enter opens a group in two steps at most - first down to its last groups (the methods, or the classes for what is
    not in a method), then all of it to the rows; again: closed - and on a row goes to its place; → opens, ← closes."""

    class Open(Message):
        def __init__(self, tree, node):
            super().__init__()
            self.tree, self.node = tree, node

        @property
        def control(self):
            return self.tree

    BINDINGS = [Binding("enter", "act", show=False), Binding("right", "deeper", show=False),
                Binding("left", "shut", show=False)]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.auto_expand = False

    @staticmethod
    def step(node, close: bool = True) -> None:
        groups = []

        def walk(n):
            if n.children:
                groups.append(n)
                for k in n.children:
                    walk(k)
        walk(node)
        if not node.is_expanded:
            for g in groups:
                if g is node or any(k.children for k in g.children):
                    g.expand()
        elif any(not g.is_expanded for g in groups):
            for g in groups:
                g.expand()
        elif close:
            node.collapse()

    def act(self, node) -> None:
        if node is None:
            return
        if node.children and not isinstance(node.data, dict):
            self.step(node)
        elif node.data is not None:
            self.post_message(self.Open(self, node))
        elif node.children:
            self.step(node)

    def action_act(self):
        self.act(self.cursor_node)

    def action_deeper(self):
        n = self.cursor_node
        if n is not None and n.children:
            self.step(n, close=False)

    def action_shut(self):
        n = self.cursor_node
        if n is None:
            return
        if n.children and n.is_expanded:
            n.collapse()
        elif n.parent is not None and n.parent is not self.root:
            self.move_cursor(n.parent)

    async def _on_click(self, event) -> None:
        event.stop()
        event.prevent_default()
        line = event.style.meta.get("line", -1) if event.style else -1
        if line < 0:
            line = self.scroll_offset.y + event.y
        node = self.get_node_at_line(line)
        if node is None:
            return
        self.cursor_line = line
        self.focus()
        if event.chain >= 2 or (event.style and event.style.meta.get("toggle")):
            self.act(node) if event.chain >= 2 else self.step(node)


class Picker(ModalScreen):
    """A searchable list with an optional preview (quick open, find in files, structure...)."""
    BINDINGS = [Binding("escape", "dismiss(None)", show=False), Binding("down", "move(1)", show=False, priority=True),
                Binding("up", "move(-1)", show=False, priority=True), Binding("pagedown", "move(15)", show=False, priority=True),
                Binding("pageup", "move(-15)", show=False, priority=True)]
    DEFAULT_CSS = """
    Picker { align: center top; background: $background 30%; }
    Picker > Vertical { width: 90%; max-width: 140; height: auto; max-height: 85%; margin-top: 2; border: round $accent; background: $panel; }
    Picker.wide > Vertical { height: 85%; }
    Picker #title { padding: 0 1; color: $text; text-style: bold; }
    Picker Input { margin: 0 1; }
    Picker OptionList { height: auto; max-height: 20; border: none; }
    Picker.wide OptionList { height: 40%; max-height: 40%; }
    Picker #preview { height: 1fr; border-top: solid $panel-lighten-2; }
    Picker #info { color: auto 75%; padding: 0 1; height: 1; }
    Picker #query-row { height: auto; }
    Picker #query-row #query { width: 1fr; }
    Picker #query-row #mask { width: 32; margin: 0 0 0 1; }
    Picker #mask-btn { width: 3; min-width: 3; height: 3; border: none; background: $panel; margin-right: 1; }
    Picker #mask-hist { display: none; height: auto; max-height: 10; margin: 0 1; border: round $accent; }
    Picker #mask-hist.open { display: block; }
    """

    def __init__(self, title, source, render, value="", preview=None, initial=0, allow_empty=False, mask_key=None):
        super().__init__(classes="wide" if preview else "")
        self.title_, self.source, self.render_row, self.value = title, source, render, value
        self.preview, self.initial, self.allow_empty = preview, initial, allow_empty
        # a file mask beside the query (Find in Files, Go to Class / File), as the window's: kept in the settings under
        # mask_key, the masks used before under mask_key_history - Alt+Down or ▾ lists them, the field stays editable
        self.mask_key = mask_key
        self.rows: list = []
        self.gen = 0

    def _settings(self) -> dict:
        return self.app.core.state.setdefault("settings", {})

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.title_, id="title")
            if self.mask_key:
                with Horizontal(id="query-row"):
                    yield Input(value=self.value, placeholder="type to search", id="query")
                    yield Input(value=self._settings().get(self.mask_key, ""), placeholder="file mask: *.java, !*Test*",
                                id="mask", tooltip="Globs split by commas, ! excludes; Alt+Down: the masks used before")
                    yield Button("▾", id="mask-btn", tooltip="The masks used before (Alt+Down)")
                yield OptionList(id="mask-hist")
            else:
                yield Input(value=self.value, placeholder="type to search", id="query")
            yield PickList()
            if self.preview:
                yield TextArea("", read_only=True, id="preview", show_line_numbers=True)
            yield Static("", id="info")

    @property
    def mask(self) -> str:
        return self.query_one("#mask", Input).value.strip() if self.mask_key else ""

    def history(self) -> list:
        return list(self._settings().get(f"{self.mask_key}_history") or [])

    def remember(self):
        v = self.mask if self.mask_key and self.is_attached else ""
        if v:
            self._settings()[f"{self.mask_key}_history"] = [v, *[x for x in self.history() if x != v]][:20]
            self.app.core.save_soon()

    def dismiss(self, result=None):
        self.remember()
        return super().dismiss(result)

    def action_mask_history(self):
        hl = self.query_one("#mask-hist", OptionList)
        if hl.has_class("open"):
            return self.close_history()
        past = self.history()
        if not past:
            return self.app.notify("No masks used before")
        hl.clear_options()
        hl.add_options(past)
        hl.highlighted = 0
        hl.add_class("open")
        hl.focus()

    def close_history(self):
        self.query_one("#mask-hist", OptionList).remove_class("open")
        self.query_one("#mask", Input).focus()

    @on(Button.Pressed, "#mask-btn")
    def mask_btn(self, ev):
        ev.stop()
        self.action_mask_history()

    @on(OptionList.OptionSelected, "#mask-hist")
    def mask_picked(self, ev):
        ev.stop()
        self.query_one("#mask", Input).value = str(ev.option.prompt)
        self.close_history()

    def on_key(self, ev):
        if not self.mask_key:
            return
        if ev.key == "alt+down" and self.focused is not None and self.focused.id in ("mask", "query"):
            ev.stop()
            ev.prevent_default()
            self.action_mask_history()
        elif ev.key == "escape" and self.query_one("#mask-hist", OptionList).has_class("open"):
            ev.stop()
            ev.prevent_default()
            self.close_history()

    def on_mount(self):
        self.query_one("#query", Input).focus()
        if self.preview:
            use_editor_theme(self.query_one("#preview", TextArea))
        if self.value or self.allow_empty:
            self.reload()

    @on(Input.Changed)
    def changed(self, ev):
        if ev.input.id == "mask":
            self._settings()[self.mask_key] = ev.value
            self.app.core.save_soon()
            return self.reload()
        self.filtered(ev.value)

    def filtered(self, value: str):
        self.reload()

    @work(exclusive=True, group="picker")
    async def reload(self):
        self.gen += 1
        my = self.gen
        await asyncio.sleep(0.08)
        if not self.is_attached:          # dismissed meanwhile
            return
        q = self.query_one("#query", Input).value
        if not q and not self.allow_empty:
            self.rows = []
        else:
            try:
                res = await (self.source(q, self.mask) if self.mask_key else self.source(q))
            except Exception as e:  # noqa: BLE001
                if self.is_attached:
                    self.query_one("#info", Static).update(str(e))
                return
            if my != self.gen or not self.is_attached:
                return
            info = ""
            if isinstance(res, dict):
                info, res = res.get("info", ""), res.get("rows", [])
            self.rows = list(res)
            infos = self.query("#info")
            if not infos:                       # closed while it searched: its widgets are gone
                return
            infos.first(Static).update(info or f"{len(self.rows)}")
        if not self.query(PickList):
            return
        ol = self.query_one(PickList)
        ol.clear_options()
        ol.add_options([Option(self.render_row(r, q)) for r in self.rows])
        if self.rows:
            ol.highlighted = min(self.initial, len(self.rows) - 1)
            self.initial = 0
            self.show_preview()

    def action_move(self, d: int):
        hl = self.query("#mask-hist")
        if hl and hl.first().has_class("open"):          # the mask's history open: the keys move in it
            h = hl.first(OptionList)
            h.highlighted = max(0, min(h.option_count - 1, (h.highlighted or 0) + (1 if d > 0 else -1)))
            return
        ol = self.query_one(PickList)
        if not self.rows:
            return
        ol.highlighted = max(0, min(len(self.rows) - 1, (ol.highlighted or 0) + d))
        self.show_preview()

    @on(OptionList.OptionHighlighted)
    def highlighted(self):
        self.show_preview()

    @work(exclusive=True, group="preview")
    async def show_preview(self):
        if not self.preview:
            return
        ol = self.query_one(PickList)
        if ol.highlighted is None or ol.highlighted >= len(self.rows):
            return
        p = self.preview(self.rows[ol.highlighted])
        if not p or not p.get("path"):
            return
        f = await self.app.core.read_file(p["path"])
        ta = self.query_one("#preview", TextArea)
        self.app.set_language(ta, f["language"])
        ta.load_text(f.get("text", ""))
        line = min(max(0, (p.get("line") or 1) - 1), max(0, ta.document.line_count - 1))
        end = (p.get("end_col") or len(ta.document.get_line(line)) + 1) - 1
        ta.selection = Selection((line, max(0, (p.get("col") or 1) - 1)), (line, end))
        ta.scroll_cursor_visible(center=True)

    @on(Input.Submitted)
    @on(OptionList.OptionSelected, "PickList")
    def accept(self, ev=None):
        ol = self.query_one(PickList)
        # a click: the option clicked, as the message says (the highlight may be another by now - a click on the
        # second filter took the first one)
        i = ev.option_index if isinstance(ev, OptionList.OptionSelected) else ol.highlighted
        if self.rows and i is not None and i < len(self.rows):
            ol.highlighted = i
            r = self.rows[i]
            if isinstance(r, dict) and r.get("stay"):        # "… N more": acts in place, the picker stays (the window's)
                if callable(r.get("act")):
                    r["act"]()
                self.initial = ol.highlighted
                self.query_one("#query", Input).focus()
                return self.reload()
            self.dismiss(r)


SHOWN_BRANCHES = 50


def main_rank(name: str) -> int:
    """main and master always among the first: the local one (0), then a remote's - origin/main (1), the rest (2)."""
    return 0 if name in ("main", "master") else 1 if re.fullmatch(r"[^/]+/(main|master)", name or "") else 2


def main_first(rows: list) -> list:
    return sorted(rows, key=lambda r: main_rank(r.get("name") or ""))


def branch_text(r: dict, mark: str = "  ", tag: str = ""):
    """A branch's line: the whole name, the worktree that holds it (its folder), the agent session there, then the
    rest - the commit, when (the window's branchRowHtml)."""
    from nspace.ide.tui_extra import _when
    wt = r.get("worktree") if r.get("kind") == "local" else None
    return Text.assemble((mark, "green"), (tag, "dim"), (r["name"], "bold"),
                         (f"  ⧉ worktree {os.path.basename(str(wt).rstrip('/').rstrip(chr(92)))}" if wt else "", "bold #c4a7ff"),
                         (f"  ✦ {r['session']}" if r.get("session") else "", "#c4a7ff"),
                         (f"  {r.get('subject') or r.get('path') or ''}  {_when(r.get('time'))}", "dim"))


def rank_branches(q: str, rows: list) -> list:
    """A name typed: the exact one, then the ones it starts, then the rest (the last part counts: origin/IGNITE-1)."""
    p = q.lower()

    def k(r):
        n = str(r.get("name") or "").lower()
        last = n.split("/")[-1]
        return 0 if p in (n, last) else 1 if n.startswith(p) or last.startswith(p) else 2
    return sorted(rows, key=k)


def shown_branches(rows: list, state: dict, q: str = "") -> list:
    """Thousands of branches: the newest SHOWN_BRANCHES of them, then "… N more" (Enter shows them all, the picker
    stays); a name typed: every branch that matches it, the best first - not only among the newest fifty (the
    window's shownBranches)."""
    if q:
        return rank_branches(q, rows)[:1000]
    if state.get("all") or len(rows) <= SHOWN_BRANCHES:
        return rows
    return rows[:SHOWN_BRANCHES] + [{"kind": "more", "stay": True, "more": len(rows) - SHOWN_BRANCHES,
                                     "act": lambda: state.__setitem__("all", True)}]


def more_row(r: dict) -> Text:
    return Text.assemble((f"… {r['more']} more branches", "italic"), ("   Enter: show them all · or type a name", "dim"))


class Switcher(Picker):
    """Ctrl+E: the recent files of the project, and the panels - with the filter empty, a panel's digit
    opens it (the window's switcher takes Ctrl+digit; a terminal does not deliver it)."""

    def __init__(self, panels, *a, **kw):
        super().__init__(*a, **kw)
        self.panels = {k.lower(): act for k, _, act in panels}

    # a switcher: nothing to type - the field (unseen) only takes the keys: a panel's digit opens it, the arrows and
    # Enter the files (the window's)
    DEFAULT_CSS = """
    Switcher Input { height: 0; min-height: 0; border: none; padding: 0; margin: 0; }
    """

    def filtered(self, v: str):
        if len(v) == 1 and v.lower() in self.panels:      # a key typed: a panel (the Input has the keys)
            self.dismiss({"panel": self.panels[v.lower()]})
            return
        if v:                                             # any other character: nothing (there is no filter)
            self.query_one(Input).value = ""


class Answer:
    """A dialog's answer straight to whoever awaits it (ui.prompt / ui.confirm): dismiss() hands the result to the
    screen below, and when that screen's own handler is the one awaiting, it never comes - the dialog stayed, Esc
    did nothing. Here the future gets it first."""

    def dismiss(self, result=None):
        fut = getattr(self, "fut", None)
        if fut is not None and not fut.done():
            fut.set_result(result)
        return super().dismiss(result)


class Prompt(Answer, ModalScreen):
    """A line to type: Enter or OK - the answer; Esc, Cancel or ✕ - none (the user changed their mind)."""
    BINDINGS = [Binding("escape", "dismiss(None)", show=False)]
    DEFAULT_CSS = """
    Prompt { align: center top; background: $background 30%; }
    Prompt > Vertical { width: 70; height: auto; margin-top: 3; border: round $accent; background: $panel; padding: 0 1; }
    Prompt .pr-btns { height: auto; align-horizontal: right; } Prompt Button { margin-left: 1; }
    """

    def __init__(self, title, value="", fut=None):
        super().__init__()
        self.title_, self.value, self.fut = title, value, fut

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.title_)
            yield Input(value=self.value)
            with Horizontal(classes="pr-btns"):
                yield Button("OK", id="pr-ok", variant="primary", compact=True)
                yield Button("Cancel", id="pr-cancel", compact=True)

    def on_mount(self):
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def done(self, ev):
        self.dismiss(ev.value)

    @on(Button.Pressed)
    def pressed(self, ev):
        self.dismiss(self.query_one(Input).value if ev.button.id == "pr-ok" else None)


class Confirm(Answer, ModalScreen):
    """A question with two answers (the window's confirmDialog): Enter or the first button - yes; Esc, N, the other - no.
    The focus starts on "no": a stray Enter does not remove anything."""
    BINDINGS = [Binding("escape", "dismiss(False)", show=False), Binding("n", "dismiss(False)", show=False),
                Binding("y", "dismiss(True)", show=False), Binding("left,right,tab", "other", show=False)]
    DEFAULT_CSS = """
    Confirm { align: center top; background: $background 30%; }
    Confirm > Vertical { width: 70; height: auto; margin-top: 3; border: round $warning; background: $panel; padding: 0 1; }
    Confirm #cf-text { margin: 0 0 1 0; }
    Confirm Horizontal { height: auto; align-horizontal: right; }
    Confirm Button { margin-left: 1; }
    """

    def __init__(self, text: str, yes: str = "OK", no: str = "Cancel", fut=None):
        super().__init__()
        self.text, self.yes, self.no, self.fut = text, yes, no, fut

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.text, id="cf-text")
            with Horizontal():
                yield Button(self.yes, id="cf-yes", variant="error", compact=True)
                yield Button(self.no, id="cf-no", compact=True)

    def on_mount(self):
        self.query_one("#cf-no").focus()

    def action_other(self):
        self.query_one("#cf-yes" if self.focused is self.query_one("#cf-no") else "#cf-no").focus()

    @on(Button.Pressed)
    def pressed(self, ev):
        self.dismiss(ev.button.id == "cf-yes")


# ------------------------------------------------------------------------------------------- the app
class IdeTui(CommitMixin, TasksMixin, BranchDiffMixin, NotesMixin, Extra, App):
    TITLE = "nspace"
    CSS = """
    Screen { layout: vertical; }
    #top { height: 1; background: $panel; color: auto 75%; padding: 0 1; }
    #main { height: 1fr; }
    #left { width: 34; }
    #left.hidden, #bottom.hidden { display: none; }
    #left-title { height: 1; background: $panel; padding: 0 1; text-style: bold; }
    #tree { height: 1fr; }
    #left-views { height: 1fr; }
    """ + COMMIT_CSS + """
    #center { width: 1fr; }
    #right { width: 56; }
    #right.hidden { display: none; }
    #right-tabs { height: 1; background: $panel; }
    #right-views { height: 1fr; }
    #tabs { height: 1; background: $panel; }
    #edit-row { height: 1fr; }
    #editors { height: 1fr; width: 1fr; }
    #bottom { height: 14; }
    #bottom-bar { height: 1; }
    #bottom-title { height: 1; width: 1fr; background: $panel; padding: 0 1; text-style: bold; }
    #bottom-close { height: 1; width: 3; background: $panel; }
    #top, #tabs, #status, #status-right, #bottom-close, #right-tabs, #bottom-title { link-style: none; link-style-hover: bold; link-background-hover: $panel-lighten-2;
                                          link-color: $text; link-color-hover: $text; link-background: transparent; }
    #bottom-tree { height: 1fr; }
    #bottom-views { height: 1fr; }
    #usages-scope { width: auto; padding: 0 1; }
    #statusbar { height: 1; background: $panel; }
    #status { height: 1; width: 1fr; background: $panel; color: auto 75%; padding: 0 1; }
    #status-right { height: 1; width: auto; background: $panel; padding: 0 1 0 0; }
    /* readable in every theme (nspace/ide/tui_theme.py; the check: tests/test_tui.py): the muted texts of the bars
       and the placeholders lighter (darker on a light theme), the colored buttons' text black or white */
    #top, #status, #status-right { color: auto 80%; link-color: auto 90%; link-color-hover: auto 100%; }
    #left-title { color: auto 95%; }
    Tree > .tree--cursor { color: auto 100%; }
    Input > .input--placeholder, TextArea > .text-area--placeholder { color: auto 62%; }
    Button.-primary, Button.-warning, Button.-error, Button.-success { color: auto 100%; }
    TextArea { border: none; padding: 0; }
    .diff { padding: 0 1; }
    #welcome { padding: 2 4; color: auto 75%; }
    """
    BINDINGS = [
        Binding("ctrl+q", "leader", "Ctrl+Q…", priority=True),
        Binding("ctrl+backslash", "open_cwd", show=False, priority=True),
        Binding("ctrl+a", "select_all", show=False, priority=True),
        Binding("f1", "keys_help", "Keys", priority=True),
        Binding("ctrl+shift+a", "find_action", "Actions", priority=True),
        Binding("ctrl+n", "classes", "Class", priority=True),
        Binding("ctrl+shift+n,alt+n", "files", "File", priority=True),
        Binding("ctrl+alt+shift+n,alt+s", "symbols", "Symbol", priority=True, show=False),
        Binding("ctrl+shift+f", "find_text", "Find", priority=True),
        Binding("ctrl+e", "recent", "Recent", priority=True),
        Binding("ctrl+b", "definition", "Declaration", priority=True),
        Binding("ctrl+alt+b", "implementation", show=False, priority=True),
        Binding("ctrl+u", "super", show=False, priority=True),
        Binding("ctrl+h,alt+f2", "hierarchy", show=False, priority=True),
        Binding("ctrl+alt+shift+h", "calls", show=False, priority=True),
        Binding("alt+f7", "usages", "Usages", priority=True),
        Binding("f2", "next_error", show=False, priority=True),
        Binding("f3", "find_next", show=False, priority=True),
        Binding("ctrl+f12,f5", "structure", "Structure", priority=True),
        Binding("alt+up,f9", "adjacent('previous')", show=False, priority=True),
        Binding("alt+down,f10", "adjacent('next')", show=False, priority=True),
        Binding("alt+left", "navigate(-1)", show=False, priority=True),
        Binding("alt+right", "navigate(1)", show=False, priority=True),
        Binding("ctrl+g", "goto_line", show=False, priority=True),
        Binding("alt+f1,f8", "reveal", show=False, priority=True),
        Binding("alt+1", "toggle_tree('project')", show=False, priority=True),
        Binding("ctrl+k,f12", "toggle_tree('commit')", show=False, priority=True),
        Binding("ctrl+alt+h", "history_here", "History", priority=True),
        Binding("ctrl+p", "md_preview", "Preview", show=False, priority=True),
        Binding("ctrl+shift+h,alt+h", "git_history", show=False, priority=True),
        Binding("ctrl+s", "save", "Save", priority=True),
        Binding("ctrl+f4", "close_tab", show=False, priority=True),
        Binding("alt+shift+right,ctrl+pagedown", "cycle_tab(1)", show=False, priority=True),
        Binding("alt+shift+left,ctrl+pageup", "cycle_tab(-1)", show=False, priority=True),
        Binding("alt+shift+p", "projects", show=False, priority=True),
        Binding("f7", "next_change", show=False, priority=True),
        Binding("f6,shift+f7", "prev_change", show=False, priority=True),
        Binding("f4", "diff_source", show=False, priority=True),
        Binding("ctrl+alt+space,ctrl+shift+space,alt+t", "voice", "Talk", priority=True),
        Binding("alt+shift+a", "voice_session", show=False, priority=True),
        Binding("escape", "hide_bottom", show=False),
        Binding("ctrl+d", "show_diff", show=False, priority=True),
        Binding("alt+f", "menu_open('File')", show=False, priority=True),
        Binding("alt+e", "menu_open('Edit')", show=False, priority=True),
        Binding("alt+v", "menu_open('View')", show=False, priority=True),
        Binding("alt+g", "menu_open('Git')", show=False, priority=True),
        Binding("ctrl+y", "redo", show=False, priority=True),
        *EXTRA_BINDINGS,
    ]

    def __init__(self, core: IdeCore, paths: list[str] | None = None, connect: bool = True):
        super().__init__()
        from nspace.ide import tui_safety
        tui_safety.install()                 # an error of a handler: reported, not the IDE's end (tui_safety.py)
        # dim text drawn by the IDE, not by the terminal (Windows Terminal's faint is half the color: unreadable on
        # the dark themes): 70% of the color over its background (nspace/ide/tui_theme.py checks it)
        from textual.filter import DimFilter

        from nspace.ide.tui_theme import DIM
        self._filters.append(DimFilter(DIM))
        self.connect = connect
        self.ready_at = None
        self.core = core
        self.paths = paths or []
        self.tabs: dict[str, TabView] = {}
        self.order: list[str] = []
        self.active: str | None = None
        self.project: str | None = None
        self.left_mode = "project"
        self.bottom_rows: list = []
        self._kotlin = None
        self.diags: dict[str, list] = {}
        self._voice_timer = None
        from nspace.ide.tui_sound import Cues
        self.cues = Cues(self)
        self._vstate = "idle"                    # the recording's state the sounds started from
        self.plugins = TuiPlugins(self)
        self._listed = False
        self._tab_paths: list[str] = []

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Static("", id="top")
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield Splitter("#left", side="right", min_size=12, on_change=lambda n: self.keep_size("left", n))
                yield Static("Project", id="left-title")
                yield ContentSwitcher(Tree("", id="tree"), id="left-views", initial="tree")
                yield from commit_box()
            with Vertical(id="center"):
                yield Static("", id="tabs")
                with Horizontal(id="edit-row"):
                    with ContentSwitcher(id="editors", initial="welcome"):
                        yield Static("nspace — F1 keys · Ctrl+Q one more key · Ctrl+N class · Alt+N file · Ctrl+Shift+F find · Ctrl+E recent and panels", id="welcome")
                    yield MdPreview(self, id="md-preview", classes="hidden")
                yield FindBar(self)
            with Vertical(id="right", classes="hidden"):
                yield Splitter("#right", side="left", min_size=24, on_change=lambda n: self.keep_size("right", n))
                yield Static("", id="right-tabs")
                yield ContentSwitcher(id="right-views")
        with Vertical(id="bottom", classes="hidden"):
            yield Splitter("#bottom", side="top", min_size=4, on_change=lambda n: self.keep_size("bottom", n))
            with Horizontal(id="bottom-bar"):
                yield Static("", id="bottom-title")
                yield Static("", id="usages-scope")
                yield Static(Text(" × ", style=click("hide_bottom")), id="bottom-close")
            yield ContentSwitcher(ResultsTree("", id="bottom-tree"), id="bottom-views", initial="bottom-tree")
        # the status line as the window's: messages on the left; the microphone, problems, the language and the cursor
        # on the right, the plugins' items (the problems' light) at the very end
        with Horizontal(id="statusbar"):
            # kept, not queried: the status line is redrawn on every key, a blink and a recording's tick
            self._st_left, self._st_right = Static("", id="status"), Static("", id="status-right")
            yield self._st_left
            yield self._st_right

    async def on_mount(self):
        self.theme = self.core.state.get("settings", {}).get("tui_theme", "textual-dark")
        self.theme_changed_signal.subscribe(self, lambda _t: self.render_tabs())    # the active tab's colors
        sizes = self.core.state.get("settings", {}).get("tui_sizes", {})
        if sizes.get("left"):
            self.query_one("#left").styles.width = int(sizes["left"])
        if sizes.get("bottom"):
            self.query_one("#bottom").styles.height = int(sizes["bottom"])
        if sizes.get("right"):
            self.query_one("#right").styles.width = int(sizes["right"])
        self.core.listen(self.on_core)
        snap = self.core.restore()
        if self.paths:
            snap = await self.core.open_paths(self.paths)
        self.project = snap["active_project"]
        self.query_one("#tree", Tree).show_root = False
        self.query_one("#bottom-tree", Tree).show_root = False
        for t in snap["tabs"]:
            self.ensure_tab(t["path"], t["language"])
        self.render_top()
        if snap.get("active_tab") in self.tabs:
            await self.show_tab(snap["active_tab"])
        self.render_tabs()
        await self.render_left()
        self.ready_at = asyncio.get_running_loop().time()
        self.plugins.load_system()
        if self.connect:
            self.core.connect_service()

    # ------------------------------------------------------------------ core events
    def on_core(self, ev: str, data):
        if ev == "tab.open":
            self.call_later(self._open_event, data)
        elif ev == "tab.closed":
            self.drop_tab(data["path"])
        elif ev == "agent.command":
            # a worker, not the IDE's own loop: a command that asks the user (a prompt) waits there for the answer
            self.run_worker(self._agent(data), group="agent", exit_on_error=False)
        elif ev in ("service", "voice", "speech"):
            if ev == "speech":
                self._speaking = (data or {}).get("state") == "speaking"
                if self._speaking:
                    self.cues.stop()                     # the answer came: no more waiting sound
            if ev == "voice":
                now = (data or {}).get("state") or "idle"
                self.cues.voice(getattr(self, "_vstate", None), now, bool((data or {}).get("heard")),
                                bool((data or {}).get("dictation")))
                self._vstate = now
            self.render_status()
            if ev == "service":
                self.call_later(self.refresh_problems)
                self.call_later(self.notes_reload)
            if ev == "service" and (data or {}).get("state") == "connected" and not self._listed:
                self._listed = True
                self.call_later(self.plugins.load_listed)
        elif ev == "diagnostics":
            self.diags[data["path"]] = data["items"]
            if data["path"] == self.active:
                self.render_status()
        elif ev == "tree.changed":
            self.call_later(self.render_left)
            self.run_worker(self.refresh_diffs((data or {}).get("project")), group="diff-refresh", exit_on_error=False)
        elif ev == "notes.changed":
            self.call_later(self.notes_reload)
        elif ev == "note_dictated":
            self.call_later(self.note_dictated, data or {})
        elif ev == "plugin.event":
            self.call_later(self.on_plugin_event, data)
        elif ev == "service.event":
            self.on_tasks_event(data or {})

    async def _open_event(self, ev):
        info = next((t for t in ev["tabs"] if t["path"] == ev["path"]), {"language": "text"})
        self.ensure_tab(ev["path"], info.get("language", "text"))
        await self.show_tab(ev["path"], ev)

    # ------------------------------------------------------------------ tabs
    def ensure_tab(self, path, language="text", kind="file", name=None):
        if path not in self.tabs:
            self.tabs[path] = TabView(path, name or os.path.basename(path), language, kind)
            self.order.append(path)
        return self.tabs[path]

    def set_language(self, ta: TextArea, lang: str):
        name = TS_LANG.get(lang)
        if name in EXTRA_GRAMMARS and name not in ta.available_languages:
            if not EXTRA_GRAMMARS[name](ta):
                name = None
        try:
            ta.language = name if name in ta.available_languages else None
        except Exception:  # noqa: BLE001 - the grammar is not installed: plain text
            ta.language = None

    async def show_tab(self, path, reveal=None):
        t = self.tabs.get(path)
        if not t:
            return
        sw = self.query_one("#editors", ContentSwitcher)
        if t.widget is None and t.kind == "file":
            f = await self.core.read_file(path)
            t.version, t.eol, t.language = f.get("version"), f.get("eol", "\n"), f["language"]
            if f.get("binary") or f.get("too_large"):
                t.widget = Static("binary file" if f.get("binary") else "too large", id=self.tab_wid())
            else:
                ta = CodeArea.code_editor(f.get("text", ""), id=self.tab_wid(),
                                          soft_wrap=is_markdown(path, f["language"]),          # Markdown: wrapped
                                          read_only=bool(f.get("readonly")), tab_behavior="indent")
                self.set_language(ta, f["language"])
                ta.occ_source = lambda line, col, t=t, ta=ta: self.core.highlight(t.path, line, col,
                                                                                  ta.text if t.dirty else None)
                t.widget = ta
            await sw.mount(t.widget)
        prev = self.tabs.get(self.active or "")
        if prev is not None and prev is not t and prev.dirty:
            self.call_later(self.autosave, prev)
        sw.current = t.widget.id
        self.active = path
        self.mru = [path, *(x for x in getattr(self, "mru", []) if x != path)]   # as last shown: Ctrl+E
        p = self.core.project_for(path) if t.kind == "file" else None
        if p and p.id != self.project:
            self.project = p.id
            self.render_top()
            await self.render_left()
        if isinstance(t.widget, TextArea):
            if reveal and reveal.get("line"):
                self.reveal(t.widget, reveal)
            t.widget.focus()
            if not reveal:
                self.core.activate_tab(path)
        elif t.widget is not None:
            t.widget.focus()
        await self.md_follow_tab()
        self.render_tabs()
        self.render_status()

    # ---------------------------------------------------------------- Markdown preview (Ctrl+P)
    async def action_md_preview(self):
        t = self.tabs.get(self.active or "")
        if not t or t.kind != "file" or not isinstance(t.widget, TextArea):
            return
        if not is_markdown(t.path, t.language):
            return self.notify("Preview: a Markdown file (.md)")
        t.md = not getattr(t, "md", False)
        await self.md_follow_tab()
        if not t.md:
            t.widget.focus()

    async def md_follow_tab(self):
        """The preview beside the tab in front when it has one on, else none."""
        pv = self.query_one("#md-preview", MdPreview)
        t = self.tabs.get(self.active or "")
        if t and getattr(t, "md", False) and isinstance(t.widget, TextArea):
            if pv.ta is not t.widget or pv.has_class("hidden"):
                await pv.attach(t.widget, t.path)
        elif not pv.has_class("hidden"):
            pv.detach()

    def reveal(self, ta: TextArea, r: dict):
        line = max(0, min(ta.document.line_count - 1, (r.get("line") or 1) - 1))
        col = max(0, (r.get("col") or 1) - 1)
        if r.get("end_line") and r.get("select"):
            el = max(0, min(ta.document.line_count - 1, r["end_line"] - 1))
            ec = (r.get("end_col") or len(ta.document.get_line(el)) + 1) - 1
            ta.selection = Selection((line, col), (el, ec))
        else:
            ta.selection = Selection((line, col), (line, col))
        self.center_range(ta, line, ta.selection.end[0])

    def center_range(self, ta: TextArea, a: int, b: int):
        """The lines a..b (0-based) in the middle of the editor, all of them (taller than it: a near the top), once it
        is laid out - where the user looks, not at an edge."""
        def go():
            h = ta.scrollable_content_region.height
            if h <= 1:
                return self.set_timer(0.05, go)
            lo, hi = min(a, b), max(a, b)
            y = lo - 2 if hi - lo + 1 > h * 0.8 else (lo + hi + 1) // 2 - h // 2
            ta.scroll_to(y=max(0, y), animate=False)
        self.call_after_refresh(go)

    def render_tabs(self):
        self.note_tab_changed()
        out = Text()
        self._tab_paths = []
        for p in self.order:
            t = self.tabs[p]
            pid = self._tab_project(p)
            if pid and self.project and pid != self.project:
                continue                    # each project shows its own tabs
            i = len(self._tab_paths)
            self._tab_paths.append(p)
            style = f"bold on {self.current_theme.background or '#121212'}" if p == self.active else ""
            out.append(f" {t.name}{' •' if t.dirty else ''}{' (diff)' if t.kind == 'diff' else ''}",
                       style=Style.parse(style or "none") + click(f"tab_click({i})"))
            out.append(" × ", style=Style.parse((style + " dim") if style else "dim") + click(f"tab_close({i})"))
            out.append("│", style="dim")
        self.query_one("#tabs", Static).update(out)

    async def action_tab_click(self, i: int):
        if 0 <= i < len(self._tab_paths):
            await self.show_tab(self._tab_paths[i])

    async def action_tab_close(self, i: int):
        if 0 <= i < len(self._tab_paths):
            await self.show_tab(self._tab_paths[i])
            await self.action_close_tab()

    def tab_wid(self) -> str:
        """A new id for a tab's widget: never one of before - the count of the tabs repeats one still there once a
        tab before it is closed (three files open, the first closed, another opened: DuplicateIds, the IDE's end)."""
        self._wid = getattr(self, "_wid", 0) + 1
        return f"tw{self._wid}"

    def drop_tab(self, path):
        t = self.tabs.pop(path, None)
        if t and t.widget is not None:
            t.widget.remove()
        if path in self.order:
            self.order.remove(path)

    def active_editor(self) -> TextArea | None:
        t = self.tabs.get(self.active or "")
        return t.widget if t and isinstance(t.widget, TextArea) else None

    @on(TextArea.Changed)
    def text_changed(self, ev):
        for t in self.tabs.values():
            if t.widget is ev.text_area and t.kind == "file":
                if not t.dirty:
                    t.dirty = True
                    self.render_tabs()
                self._overlay(t)
                self.autosave_soon(t)
                pv = self.query_one("#md-preview", MdPreview)
                if pv.ta is t.widget:
                    pv.changed()

    def _overlay(self, t):
        """The unsaved text goes to the service (its index and the language server see it), as the window does."""
        old = getattr(t, "_ov", None)
        if old:
            old.stop()
        t._ov = self.set_timer(0.4, lambda: self.core.buffer(t.path, t.widget.text if isinstance(t.widget, TextArea) else None))

    @on(TextArea.SelectionChanged)
    def selection_changed(self, ev):
        self.render_status()
        ta = ev.text_area
        if self.active and ta is self.active_editor():
            (r, c) = ta.cursor_location
            sel = ta.selected_text
            self.core.set_view_state({"file": self.active, "line": r + 1, "col": c + 1,
                                      "selection": {"text": sel[:4000]} if sel else None,
                                      "visible": [ta.scroll_offset.y + 1, ta.scroll_offset.y + ta.size.height]})

    # ------------------------------------------------------------------ top, status
    def render_top(self):
        if self.project != getattr(self, "_notes_for", None):      # another project: its notes
            self._notes_for = self.project
            self.notes_reload()
        from nspace.ide.tui_menu import render_titles
        snap = self.core.snapshot()
        out = Text()
        self._menu_x = render_titles(self, out)            # the menus, then the projects (the window's two rows in one)
        for p in snap["projects"]:
            out.append(f" {p['name']} ", style=Style.parse("reverse" if p["id"] == self.project else "none") + click(f"project_click({p['id']!r})"))
            out.append(" ")
        out.append(" ＋ ", style=Style.parse("bold") + click("open_path"))
        self.query_one("#top", Static).update(out)

    def on_click(self, ev):
        """A click on the dimmed background around a window closes it, as the window's overlay does: every window
        has a way out without its keys (Esc) - nobody restarts the IDE because they changed their mind."""
        scr = self.screen
        if isinstance(scr, ModalScreen) and ev.widget is scr and not getattr(scr, "OWN_CLICK", False):
            close = getattr(scr, "action_close", None)
            if close:
                r = close()
                if asyncio.iscoroutine(r):
                    self.call_later(lambda: r)
            else:
                scr.dismiss(False if isinstance(scr, Confirm) else None)

    def action_menu_open(self, index: int | str):
        from nspace.ide.tui_menu import MenuPopup, menus_of
        ms = menus_of(self)
        if isinstance(index, str):
            index = next((i for i, (n, _) in enumerate(ms) if n.lower() == index.lower()), 0)
        if not hasattr(self, "_menu_x"):
            self.render_top()
        x = self._menu_x.get(ms[index][0], 1)

        def done(r):
            if not r:
                return
            what, v = r
            if what == "menu":
                self.call_later(self.action_menu_open, v)
            else:
                self.call_later(self.run_action, v)
        self.push_screen(MenuPopup(index, x), done)

    async def action_project_click(self, pid: str):
        if pid != self.project:
            await self._switch_project(pid)

    def render_status(self, msg: str | None = ""):
        """msg: the message on the left ("" clears it, as any redraw did; None keeps it - the blinking light's redraw)."""
        ta = self.active_editor()
        pos = ""
        if ta:
            r, c = ta.cursor_location
            pos = f"{r + 1}:{c + 1}"
        svc = self.core.service.status()["state"] if self.core.service else "off"
        t = self.tabs.get(self.active or "")
        if msg is not None:
            self._status_msg = msg
        if not hasattr(self, "_st_left") or not self._st_left.is_attached:
            return
        self._st_left.update(Text(getattr(self, "_status_msg", "") or "", overflow="ellipsis", no_wrap=True))
        out = Text()
        v = self.core.voice_status()
        if v["state"] == "recording":
            s = int(v.get("seconds") or 0)
            out.append(f" ● REC {s // 60}:{s % 60:02d} → {v['session'].get('name', '')} ", style=Style.parse("bold white on red") + click("voice"))
            out.append("  ")
        elif v["state"] in ("sending", "transcribing"):
            out.append("… recognizing  ", style="italic")
        elif v.get("heard"):
            out.append(f"🎤 “{v['heard'][:40]}”  ", style="dim")
        d = self.diags.get(self.active or "") or []
        e, w = sum(x["severity"] == "error" for x in d), sum(x["severity"] == "warning" for x in d)
        if e or w:
            out.append(f"⛔{e} ⚠{w}", style=Style.parse("yellow") + click("next_error"))
            out.append("  ")
        # the microphone, as in the window: a click talks (again: sends), ✕ cancels, ■ stops the agent's speech
        if v["state"] == "recording":
            out.append(" ✕ ", style=Style.parse("bold") + click("voice_cancel"))
            out.append("  ")
        elif getattr(self, "_speaking", False):
            out.append(" ■ stop ", style=Style.parse("bold") + click("speech_stop"))
            out.append("  ")
        else:
            out.append(" 🎤 ", style=click("voice"))
            out.append("  ")
        out.append("editor only   " if not self.connect else f"{'●' if svc == 'connected' else '○'} nspace   ")
        out.append(t.language if t else "", style=click("languages"))
        out.append(f"   {pos}", style=click("goto_line") if pos else "")
        items = self.__dict__.get("status_items") or {}
        blinking = False
        for it in items.values():                     # the plugins' items, last: the corner
            blinking |= bool(it.get("blink"))
            on = not it.get("blink") or getattr(self, "_blink_on", True)
            st = Style.parse(it.get("style") or "none") if on else Style.parse("dim")
            out.append("   ")
            act = it.get("action") or (f"plugin('command:{it['command']}')" if it.get("command") else None)
            out.append(it["text"], style=st + (click(act) if act else Style()))
        self._blink(blinking)
        self._st_right.update(out)

    def _blink(self, on: bool):
        """A timer only while an item blinks (the problems' light): nothing runs otherwise."""
        tm = getattr(self, "_blink_timer", None)
        if on and tm is None:
            def flip():
                self._blink_on = not getattr(self, "_blink_on", True)
                self.render_status(None)
            self._blink_timer = self.set_interval(0.6, flip)
        elif not on and tm is not None:
            tm.stop()
            self._blink_timer = None
            self._blink_on = True

    # ------------------------------------------------------------------ tree
    async def render_left(self):
        tree = self.query_one("#tree", Tree)
        tree.clear()
        if not self.project:
            return
        p = self.core.project(self.project)
        self.commit_ui()
        if self.left_mode == "commit":
            self.query_one("#left-title", Static).update(f"Commit — {p.name}")
            line = max(tree.cursor_line, 0)
            await self.fill_commit(tree)
            tree.cursor_line = min(line, max(tree.last_line, 0))
            return
        self.query_one("#left-title", Static).update(p.name)
        self._restoring = True
        try:
            await self._fill(tree.root, "")
            await self._restore_tree(tree)
        finally:
            self.call_after_refresh(setattr, self, "_restoring", False)
        st = await self.core.tree_status(self.project)
        self._paint(tree.root, st["status"])

    # the project tree keeps its state (open folders, the selected row) per project, across hiding, switching and
    # restarts, as the window's does
    def _tree_state(self) -> dict:
        p = self.core.projects.get(self.project or "")
        all_ = self.core.state.setdefault("settings", {}).setdefault("tui_tree", {})
        return all_.setdefault(p.root if p else "*", {"open": [], "sel": None})

    async def _restore_tree(self, tree):
        st = self._tree_state()
        byrel = {}

        def index(node):
            for ch in node.children:
                if isinstance(ch.data, dict):
                    byrel[ch.data["rel"]] = ch
        index(tree.root)
        for rel in sorted(st.get("open") or [], key=lambda r: r.count("/")):
            n = byrel.get(rel)
            if n is None or not n.allow_expand:
                continue
            await self._fill(n, rel)
            n.expand()
            index(n)
        sel = byrel.get(st.get("sel") or "")
        tree.cursor_line = 0

        def to_sel():                   # once the tree has laid out the opened folders' lines
            if sel is not None and sel.tree is tree:
                tree.move_cursor(sel)
                tree.scroll_to_node(sel, animate=False)
        self.call_after_refresh(to_sel)

    def _keep_tree(self, rel: str | None = None, opened: bool | None = None, sel: str | None = None):
        if getattr(self, "_restoring", False) or self.left_mode != "project":
            return
        st = self._tree_state()
        if rel is not None and opened is not None:
            s = set(st.get("open") or [])
            if opened:
                s.add(rel)
            else:
                s = {r for r in s if r != rel and not r.startswith(rel + "/")}
            st["open"] = sorted(s)
        if sel is not None:
            st["sel"] = sel
        self.core.save_soon()

    @on(Tree.NodeCollapsed, "#tree")
    def collapsed(self, ev):
        d = ev.node.data
        if isinstance(d, dict) and d.get("dir"):
            self._keep_tree(d["rel"], False)

    @on(Tree.NodeHighlighted, "#tree")
    def highlighted_row(self, ev):
        n = self.query_one("#tree", Tree).cursor_node          # the row now (the event may be an older one)
        d = n.data if n is not None else None
        if isinstance(d, dict):
            self._keep_tree(sel=d["rel"])

    async def _fill(self, node, rel):
        node.remove_children()
        for it in await self.core.list_dir(self.project, rel):
            label = Text(it["name"])
            if it["dir"]:
                n = node.add(label, data=it, allow_expand=True)
                n.add_leaf("…")                 # a placeholder: the folder is listed when it is opened
            else:
                node.add_leaf(label, data=it)

    def _paint(self, node, status):
        dirs = {}
        for path, s in status.items():
            parts = path.split("/")
            for i in range(1, len(parts)):
                dirs.setdefault("/".join(parts[:i]), s)
        for ch in node.children:
            if isinstance(ch.data, dict):
                s = (dirs if ch.data["dir"] else status).get(ch.data["rel"])
                ch.set_label(Text(ch.data["name"], style=status_style(s)))
                self._paint(ch, status)

    @on(Tree.NodeExpanded, "#tree")
    async def expanded(self, ev):
        d = ev.node.data
        if self.left_mode == "project" and isinstance(d, dict) and d["dir"]:
            self._keep_tree(d["rel"], True)
        if self.left_mode == "project" and isinstance(d, dict) and d["dir"] and ev.node.children and ev.node.children[0].data is None:
            await self._fill(ev.node, d["rel"])
            p = self.core.project(self.project)
            if p._status:
                self._paint(ev.node, p._status[1])

    @on(Tree.NodeSelected, "#tree")
    async def tree_open(self, ev):
        d = ev.node.data
        if self.left_mode == "commit":
            return await self.commit_selected(ev.node)
        if not isinstance(d, dict) or d["dir"]:
            return
        p = self.core.project(self.project)
        if self.left_mode == "commit":
            await self.commit_selected(ev.node)
        else:
            await self.core.open_tab(p.abs(d["rel"]))

    async def on_event(self, event):
        if isinstance(event, events.Key):
            remap(event)                 # Ctrl+С in the Russian layout is Ctrl+C: the key's place, not its letter
        elif isinstance(event, events.MouseDown) and self.left_mode == "commit":
            self.commit_click(event)
        await super().on_event(event)
        if self.core.voice.get("state") == "recording":
            if isinstance(event, events.MouseUp) and event.y < self.size.height - 1:     # not the status line
                w, _ = self.screen.get_widget_at(event.screen_x, event.screen_y) if self.screen else (None, None)
                words = ""
                if w is not None and w is not self.active_editor():
                    words = " ".join(str(getattr(w, "renderable", "") or "").split())
                self.set_timer(0.06, lambda: self._note(words))      # after the click has done its work
            elif isinstance(event, events.Key) and event.key in ("up", "down", "left", "right", "pageup", "pagedown",
                                                                 "home", "end", "shift+up", "shift+down", "shift+left", "shift+right"):
                self.set_timer(0.06, self._note)

    async def action_voice_cancel(self):
        if self.core.voice.get("state") == "recording":
            self._marks = []
            await self.core.voice_cancel()
            self.render_status("Recording cancelled: nothing was sent")

    async def action_speech_stop(self):
        self._speaking = False
        await self.core.speech_stop()
        self.render_status()

    async def on_key(self, ev: events.Key):
        tree = self.query_one("#tree", Tree)
        if ev.key == "ctrl+alt+z" and self.left_mode == "commit" and self.focused is not None \
                and self.query_one("#left") in self.focused.ancestors_with_self:
            ev.stop()
            return await self.action_rollback()
        if self.focused is tree and tree.cursor_node is not None:
            n = tree.cursor_node
            if ev.key == "right" and n.allow_expand:
                if not n.is_expanded:
                    n.expand()
                elif n.children:
                    tree.move_cursor(n.children[0])
                ev.stop()
            elif ev.key == "left":
                if n.allow_expand and n.is_expanded:
                    n.collapse()
                elif n.parent is not None and n.parent is not tree.root:
                    tree.move_cursor(n.parent)
                ev.stop()
            elif self.left_mode == "commit" and await self.commit_key(ev, tree):
                pass
            elif ev.key == "tab":
                ed = self.active_editor()
                if ed:
                    ed.focus()
                ev.stop()

    @on(Tree.NodeHighlighted, "#tree")
    def _tree_highlighted(self, ev):
        self.commit_highlighted(ev)

    @on(Button.Pressed, "#commit-rollback")
    async def _rollback_pressed(self):
        await self.action_commit_button()

    @on(Button.Pressed, "#commit-go")
    async def _commit_pressed(self):
        await self.action_commit()

    def action_toggle_tree(self, mode):
        left = self.query_one("#left")
        if self.left_mode == mode and "hidden" not in left.classes and self.focused is not None \
                and left in self.focused.ancestors_with_self and not self._area_cur().get("left"):
            left.add_class("hidden")
            ed = self.active_editor()
            if ed:
                ed.focus()
            return
        left.remove_class("hidden")
        self.left_tree()
        self.left_mode = mode
        self.call_later(self._show_tree)

    async def _show_tree(self):
        await self.render_left()
        # the Commit view: straight to the message, as in the window (Esc: the list of files)
        self.query_one("#commit-msg" if self.left_mode == "commit" else "#tree").focus()

    async def action_reveal(self):
        if not self.active or not self.project:
            return
        p = self.core.project(self.project)
        rel = p.rel(self.active)
        self.left_mode = "project"
        self.query_one("#left").remove_class("hidden")
        self.left_tree()
        await self.render_left()
        tree = self.query_one("#tree", Tree)
        node = tree.root
        for i, part in enumerate(rel.split("/")):
            nxt = next((c for c in node.children if isinstance(c.data, dict) and c.data["name"] == part), None)
            if nxt is None:
                break
            node = nxt
            if node.data["dir"]:
                await self._fill(node, node.data["rel"])
                node.expand()
        tree.move_cursor(node)
        tree.focus()

    # ------------------------------------------------------------------ pickers
    def _here(self):
        ta = self.active_editor()
        if not ta:
            return None
        r, c = ta.cursor_location
        return {"file": self.active, "line": r + 1, "col": c + 1}

    def _goto(self, row):
        if row and (row.get("abs_path") or row.get("path")):
            self.call_later(self.core.open_tab, row.get("abs_path") or row["path"], row.get("line"), row.get("col"))

    def _pick(self, title, source, render, accept, **kw):
        def done(r):
            if r is None:
                return
            res = accept(r)
            if inspect.isawaitable(res):      # async: a worker of its own - waited for in the loop of the one who
                self.run_worker(res, group="pick")   # opened the picker, a prompt in it would freeze the IDE
        self.push_screen(Picker(title, source, render, **kw), done)

    def action_classes(self, kind="classes", title="Class"):
        async def src(q, mask=""):
            r = await self.core.code({"kind": kind, "query": q, "project": self.project, "limit": 200, "mask": mask or None})
            return {"rows": r.get("rows", []), "info": f"{len(r.get('rows', []))} · {r.get('source', '')}"}

        def render(r, q):
            if r.get("name"):
                return Text.assemble((r["name"], "bold"), ("  " + (r.get("container") or "") + "  " + r["path"], "dim"))
            return Text.assemble((os.path.basename(r["path"]), "bold"), ("  " + r["path"], "dim"))
        self._pick(title, src, render, self._goto, preview=lambda r: {"path": r.get("abs_path"), "line": r.get("line"), "col": r.get("col")},
                   mask_key=None if kind == "symbols" else "goto_mask")

    def action_files(self):
        self.action_classes("files", "File")

    def action_symbols(self):
        self.action_classes("symbols", "Symbol")

    def action_find_text(self):
        async def src(q, mask=""):
            r = await self.core.code({"kind": "text", "query": q, "project": self.project, "limit": 1000, "mask": mask or None})
            return {"rows": r.get("rows", []), "info": f"{len(r.get('rows', []))}{'+' if r.get('limited') else ''} · {r.get('source', '')}"}
        ta = self.active_editor()
        sel = ta.selected_text if ta else ""
        self._pick("Find in Files", src, lambda r, q: Text.assemble((r.get("text", ""), ""), (f"  {os.path.basename(r['path'])}:{r['line']}", "dim")),
                   lambda r: self.call_later(self.core.open_tab, r["abs_path"], r["line"], r["col"], end_line=r["line"],
                                             end_col=r.get("end_col"), select=True),
                   value=sel if sel and "\n" not in sel else "", mask_key="find_mask",
                   preview=lambda r: {"path": r.get("abs_path"), "line": r.get("line"), "col": r.get("col"), "end_col": r.get("end_col")})

    def own_key(self, key: str):
        """A part of the screen with a key of its own (a code note: Ctrl+G its code, Ctrl+E edit, Ctrl+D delete): the
        window over the IDE, or the focused widget or one of its parents, that has `on_<key>` (ctrl_g...) - it wins over
        the IDE's own priority key while the focus is in it. Returns the handler, or None."""
        name = f"on_{key}"
        own = getattr(self.screen, name, None)
        w = self.focused
        while own is None and w is not None:
            own = getattr(w, name, None)
            w = w.parent
        return own

    def _own(self, key: str) -> bool:
        own = self.own_key(key)
        if own is None:
            return False
        r = own()
        if inspect.isawaitable(r):
            self.run_worker(r, group="own-key")
        return True

    def action_recent(self):
        if self._own("ctrl_e"):
            return
        def key(p):
            return os.path.normcase(os.path.normpath(p))

        async def src(q):
            # this project's tabs (files, loose ones, diffs), most recent first - only the open ones: a closed tab is
            # gone from here. The order: as they were shown, then (after a restart) the files as the IDE remembers them
            known = self.core.recent(self.project)
            rows_of = {key(r["path"]): r for r in known}
            mru = getattr(self, "mru", [])
            out = []
            for path, t in self.tabs.items():
                kind = getattr(t, "kind", "file")
                if kind == "diff":
                    if self._tab_project(path) not in (None, self.project):
                        continue
                    r = {"path": path, "name": f"{t.name} (diff)", "rel": path.split(":", 2)[-1], "project": None,
                         "diff": True}
                elif kind == "file" and key(path) in rows_of:
                    r = rows_of[key(path)]
                else:
                    continue
                i = mru.index(path) if path in mru else 10_000 + next((j for j, x in enumerate(known)
                                                                         if key(x["path"]) == key(path)), 10_000)
                out.append((0 if path == self.active else 1, i, r))
            return [r for *_, r in sorted(out, key=lambda x: x[:2]) if not q or q.lower() in r["rel"].lower()]
        panels = self.panels()
        legend = " · ".join(f"{k} {t}" for k, t, _ in panels)

        def take(r):
            if r is None:
                return
            if "panel" in r:
                return self.call_later(self.run_action, r["panel"])
            if r.get("diff"):
                return self.call_later(self.show_tab, r["path"])
            self.call_later(self.core.open_tab, r["path"])
        self.push_screen(Switcher(panels, f"Recent Files — a key with the filter empty opens a panel: {legend}", src,
                                  lambda r, q: Text.assemble((r["name"], "bold"), (f"  {r['project'] or ''} {r['rel']}", "dim")),
                                  allow_empty=True, initial=1), take)

    def action_find_action(self):
        names = {"find_action": "Find Action", "classes": "Go to Class", "files": "Go to File", "symbols": "Go to Symbol",
                 "find_text": "Find in Files", "recent": "Recent Files and Panels", "definition": "Go to Declaration",
                 "implementation": "Go to Implementation(s)", "super": "Go to Super Method / Class",
                 "hierarchy": "Type Hierarchy", "calls": "Call Hierarchy", "usages": "Find Usages",
                 "structure": "File Structure", "adjacent('previous')": "Previous Method", "adjacent('next')": "Next Method",
                 "navigate(-1)": "Back", "navigate(1)": "Forward", "goto_line": "Go to Line",
                 "reveal": "Select in Project View", "toggle_tree('project')": "Project View",
                 "toggle_tree('commit')": "Commit", "git_history": "Git History", "save": "Save",
                 "close_tab": "Close Tab", "cycle_tab(1)": "Next Tab", "cycle_tab(-1)": "Previous Tab",
                 "projects": "Switch Project", "next_change": "Next Difference", "prev_change": "Previous Difference",
                 "diff_source": "Jump to Source", "voice": "Talk to the Agent (press again to send)",
                 "voice_session": "Choose the Agent Session for Voice", "hide_bottom": "Hide Active Panel",
                 "duplicate_line": "Duplicate Line", "delete_line": "Delete Line"}
        extra = {a for _, _, a in EXTRA_ACTIONS}
        acts = [(names.get(b.action, b.description or b.action), b.key.replace(",", " · "), b.action)
                for b in self.BINDINGS if b.action not in ("quit",) and b.action not in extra]
        acts += list(EXTRA_ACTIONS) + [(t, k, f"plugin('{w}')") for t, k, w in self.plugins.actions()]
        acts += [("Exit", "Ctrl+Q, X", "quit")]
        acts += [(f"Theme: {t}", "", f"theme('{t}')") for t in ("textual-dark", "nord", "gruvbox", "monokai", "dracula", "tokyo-night", "textual-light")]

        async def src(q):
            return [a for a in acts if not q or q.lower() in f"{a[0]} {a[2]}".lower()]
        self._pick("Actions", src, lambda a, q: Text.assemble((a[0], "bold"), (f"  {a[1]}", "dim")),
                   lambda a: self.call_later(self.run_action, a[2]), allow_empty=True)

    def keep_size(self, panel: str, n: int):
        """A panel's size dragged with its splitter: kept with the IDE's state."""
        self.core.state.setdefault("settings", {}).setdefault("tui_sizes", {})[panel] = n
        self.core.save_soon()

    def action_theme(self, name):
        self.theme = name
        self.core.state["settings"]["tui_theme"] = name
        self.core.save_soon()

    def action_projects(self):
        snap = self.core.snapshot()

        async def src(q):
            return [p for p in snap["projects"] if not q or q.lower() in p["root"].lower()]
        self._pick("Projects", src, lambda p, q: Text.assemble((p["name"], "bold"), (f"  {p['root']}", "dim")),
                   lambda p: self.call_later(self._switch_project, p["id"]), allow_empty=True)

    async def _switch_project(self, pid):
        snap = self.core.set_active_project(pid)
        self.project = pid
        self.render_top()
        await self.render_left()
        if snap.get("active_tab") in self.tabs:
            await self.show_tab(snap["active_tab"])
        cur = self.tabs.get(self.active or "")
        if cur is not None and self._tab_project(self.active) not in (None, pid):     # another project's (a diff)
            mine = [p for p in self.order if self._tab_project(p) in (None, pid)]
            if mine:
                await self.show_tab(mine[-1])
            else:
                self.active = None
                self.query_one("#editors", ContentSwitcher).current = "welcome"
                self.query_one("#md-preview", MdPreview).detach()
        self.render_tabs()

    def _tab_project(self, path: str | None) -> str | None:
        t = self.tabs.get(path or "")
        if t is None:
            return None
        if t.project:
            return t.project
        p = self.core.project_for(path)
        return p.id if p else None

    # ------------------------------------------------------------------ navigation
    async def _code(self, kind):
        h = self._here()
        if not h:
            return None, []
        self.render_status(f"{kind}…")
        r = await self.core.code({"kind": kind, **h, "project": self.project})
        self.render_status(f"{kind}: {len(r.get('rows', []))} · {r.get('source', '')}")
        if r.get("error") and not r.get("rows"):
            self.notify(r["error"], severity="warning")
        return r, [x for x in r.get("rows", []) if x.get("abs_path") or x.get("path")]

    async def action_definition(self, kind="definition"):
        r, rows = await self._code(kind)
        if not rows:
            return self.notify(f"No {kind}")
        # Ctrl+B on the declaration itself, as in IDEA and the window: its usages to choose from, not a jump to where
        # the caret already is
        if kind == "definition" and len(rows) == 1 and self._at_itself(rows[0]):
            return await self.usages_popup()
        if len(rows) == 1:
            return self._goto(rows[0])
        self._choose(f"{kind} of {r.get('query', '')}", rows)

    def _at_itself(self, row: dict) -> bool:
        h = self._here()
        if not h:
            return False
        same = os.path.normcase(os.path.normpath(row.get("abs_path") or row.get("path") or "")) == \
            os.path.normcase(os.path.normpath(h["file"]))
        n = len(row.get("name") or "") or 1
        return same and row.get("line") == h["line"] and (row.get("col") or 0) <= h["col"] <= (row.get("col") or 0) + n

    async def usages_popup(self):
        """The usages of the symbol at the caret in a list (Ctrl+B on a declaration): one usage - straight there."""
        r, rows = await self._code("usages")
        # the resolved ones only: a reference whose receiver's type is not known stays in Find Usages (Alt+F7)
        rows = [x for x in rows if x.get("category") != "Declaration" and not self._at_itself(x)
                and not (x.get("category") or "").startswith("Not resolved")]
        if not rows:
            return self.notify(f"No usages of {(r or {}).get('query', '')}")
        if len(rows) == 1:
            return self._goto(rows[0])

        async def src(q):
            return [x for x in rows if not q or q.lower() in f"{x.get('path', '')} {x.get('container', '')} {x.get('text', '')}".lower()]
        self._pick(f"Usages of {r.get('query', '')} ({len(rows)})", src,
                   lambda x, q: Text.assemble(((x.get("text") or "").strip(), "bold"),
                                              (f"  {x.get('container') or ''} {os.path.basename(x.get('path') or '')}:{x.get('line')}", "dim")),
                   self._goto, allow_empty=True, preview=lambda x: {"path": x.get("abs_path"), "line": x.get("line"), "col": x.get("col")})

    def _choose(self, title, rows):
        async def src(q):
            return [x for x in rows if not q or q.lower() in f"{x.get('name', '')} {x.get('path', '')}".lower()]
        arrow = {"Parents": "↑ ", "Children": "↓ ", "Incoming": "← ", "Outgoing": "→ "}
        self._pick(title, src, lambda x, q: Text.assemble((arrow.get(x.get("direction"), "") + (x.get("name") or x.get("text") or ""), "bold"),
                                                          (f"  {x.get('path')}:{x.get('line')}", "dim")),
                   self._goto, allow_empty=True, preview=lambda x: {"path": x.get("abs_path"), "line": x.get("line"), "col": x.get("col")})

    async def action_implementation(self):
        await self.action_definition("implementation")

    async def action_super(self):
        r, rows = await self._code("parent")
        if len(rows) == 1:
            return self._goto(rows[0])
        if rows:
            self._choose("Super", rows)

    async def action_hierarchy(self, kind="hierarchy"):
        r, rows = await self._code(kind)
        if rows:
            self._choose(f"{kind} of {r.get('query', '')}", rows)
        else:
            self.notify(f"No {kind}")

    async def action_calls(self):
        await self.action_hierarchy("calls")

    async def action_structure(self):
        r, rows = await self._code("structure")
        h = self._here()
        near = max([i for i, x in enumerate(rows) if x["line"] <= h["line"]] or [0])

        async def src(q):
            return [x for x in rows if not q or q.lower() in x["name"].lower()]
        icon = {"type": "C ", "method": "m ", "field": "f ", "heading": "# "}
        self._pick("Structure", src, lambda x, q: Text.assemble(("  " * x.get("depth", 0) + icon.get(x.get("kind"), "· "), "dim"),
                                                                (x["name"], "bold"), (f"  {x['line']}", "dim")),
                   lambda x: self.call_later(self.core.open_tab, self.active, x["line"], x.get("col")), allow_empty=True, initial=near)

    def check_action(self, action: str, parameters) -> bool | None:
        # Alt+Up / Alt+Down move between the editor's methods; over a dialog the keys are the dialog's (the file mask's
        # Alt+Down: the masks used before)
        if action == "adjacent" and isinstance(self.screen, ModalScreen):
            return False
        return True

    async def action_adjacent(self, kind):
        r, rows = await self._code(kind)
        ta = self.active_editor()
        if rows and ta:
            self.reveal(ta, {"line": rows[0]["line"], "col": rows[0].get("col")})

    async def action_navigate(self, d):
        await self.core.navigate(d)

    def action_goto_line(self):
        if self._own("ctrl_g"):
            return
        ta = self.active_editor()
        if not ta:
            return
        r, c = ta.cursor_location

        def done(v):
            try:
                parts = (v or "").split(":")
                self.call_later(self.core.open_tab, self.active, int(parts[0]), int(parts[1]) if len(parts) > 1 else 1)
            except ValueError:
                pass
        self.push_screen(Prompt("Go to line[:column]", f"{r + 1}:{c + 1}"), done)

    async def action_usages(self):
        r, rows = await self._code("usages")
        self._usages = (r or {}, (r or {}).get("groups") or [])
        self.draw_usages()

    USAGE_SCOPES = (("all", "All"), ("prod", "Production"), ("test", "Tests"))

    def _usage_groups(self, scope: str) -> list:
        """The usages in a scope, as the window's: the whole project, its production code, its tests (the service tells
        which files are tests)."""
        out = []
        for g in self._usages[1]:
            files = [f for f in g["files"] if scope == "all" or (scope == "test") == bool(f.get("test"))]
            n = sum(len(c["rows"]) for f in files for c in f["containers"])
            if n:
                out.append({**g, "files": files, "count": n})
        return out

    def action_usages_scope(self, scope: str):
        self.core.state.setdefault("settings", {})["usages_scope"] = scope
        self.core.save_soon()
        self.draw_usages()

    def draw_usages(self):
        r, _ = self._usages
        scope = self.core.state.get("settings", {}).get("usages_scope") or "all"
        bar = Text()
        for k, t in self.USAGE_SCOPES:
            n = sum(g["count"] for g in self._usage_groups(k) if g["category"] != "Declaration")
            bar.append(f" {t} {n} ", style=Style.parse("reverse bold" if k == scope else "dim") + Style(meta={"@click": f"app.usages_scope('{k}')"}))
            bar.append(" ")
        self.query_one("#usages-scope", Static).update(bar)
        groups = self._usage_groups(scope)
        bt = self.query_one("#bottom-tree", Tree)
        bt.clear()
        total = sum(g["count"] for g in self._usages[1])
        for g in groups:
            gn = bt.root.add(Text.assemble((g["category"], "bold"), (f"  {g['count']}", "dim")))   # closed, as the window's
            for f in g["files"]:
                fn = gn.add(Text.assemble((os.path.basename(f["path"]), ""), (f"  {f['path']}", "dim")))
                for c in f["containers"]:
                    cn = fn.add(Text(c["container"], style="italic")) if c["container"] else fn
                    for row in c["rows"]:
                        cn.add_leaf(Text.assemble((f"{row['line']:>5}  ", "dim"), (row.get("text", ""), "")), data=row)
        self.show_results(f"Usages of {r.get('query', '') if r else ''} — {total} · {r.get('source', '') if r else ''}")

    @on(ResultsTree.Open, "#bottom-tree")
    def bottom_open(self, ev):
        if isinstance(ev.node.data, dict):
            self._goto(ev.node.data)

    # ------------------------------------------------------------------ voice: press to talk, press again to send
    def view_context(self) -> dict:
        """Where the user is looking, for the agent (as the window's viewContext): the editor's place, and the part of
        the IDE that has the focus when it is not the editor (a panel, a list, a tree, a plugin's screen)."""
        out: dict = {}
        ta = self.active_editor()
        h = self._here()
        if h and ta is not None:
            out.update(h)
            if ta.selected_text:
                out["selection"] = {"text": ta.selected_text[:2000]}
            top = int(ta.scroll_offset.y)
            out["visible"] = [top + 1, top + ta.size.height]
        f = self.focus_context()
        try:                                          # text selected with the mouse outside the editor: the chat, the
            sel = (self.screen.get_selected_text() or "").strip()    # terminal's output, a ticket (as the window sends)
        except Exception:  # noqa: BLE001
            sel = ""
        if sel:
            f = {**(f or {"panel": type(self.focused).__name__ if self.focused else "IDE"}), "selected_text": sel[:2000]}
        if f:
            out["focus"] = f
        return out

    def focus_context(self) -> dict | None:
        w = self.focused
        if w is None or w is self.active_editor():
            return None
        for a in w.ancestors_with_self:              # a widget or screen may describe itself: ns_context() -> dict
            fn = getattr(a, "ns_context", None)
            if callable(fn):
                try:
                    c = fn()
                except Exception:  # noqa: BLE001
                    c = None
                if c:
                    return c
        if isinstance(w, Tree) and w.cursor_node is not None:
            d = w.cursor_node.data
            c = {"panel": "Project" if w.id == "tree" else (str(self.query_one("#bottom-title").render())[:80] or "tree"),
                 "item": str(w.cursor_node.label)[:200]}
            if isinstance(d, dict) and (d.get("rel") or d.get("path")):
                c["path"] = d.get("rel") or d.get("path")
                if d.get("line"):
                    c["line"] = d["line"]
            return c
        from textual.widgets import OptionList
        if isinstance(w, OptionList) and w.highlighted is not None:
            try:
                return {"panel": type(w.parent).__name__, "item": str(w.get_option_at_index(w.highlighted).prompt)[:200]}
            except Exception:  # noqa: BLE001
                return None
        text = getattr(w, "value", None) or str(getattr(w, "renderable", "") or "")
        return {"panel": type(w.screen).__name__ if w.screen is not self.screen_stack[0] else type(w).__name__,
                **({"text": text[:200]} if text else {})}

    # what the user points at while speaking: each click, and moves in a list, with its time (the window's pointing)
    def _note(self, clicked: str = ""):
        if self.core.voice.get("state") != "recording":
            return
        ctx = self.view_context()
        if clicked and len(clicked) <= 160:
            ctx["clicked"] = clicked
        key = repr(sorted(ctx.items(), key=lambda x: x[0]))
        if key == getattr(self, "_mark_last", ""):
            return
        self._mark_last = key
        self._marks = (getattr(self, "_marks", []) + [{"at": time.time(), "context": ctx}])[-30:]

    async def action_voice(self):
        w = self.focused
        while w is not None:                       # Ctrl+R in a code note's field: the note said aloud
            own = getattr(w, "on_ctrl_r", None)
            if own is not None:
                return await own()
            w = w.parent
        recording = self.core.voice.get("state") == "recording"
        from nspace.ide.tui_notes import NoteBox     # a note's window shown, the focus out of it: into that note too
        box = getattr(self.screen, "box", None)
        if not isinstance(box, NoteBox):
            box = next(iter(self.screen.query("#note-inline")), None)
        if isinstance(box, NoteBox) and box.is_attached and (box.rec or not recording):
            return await box.on_ctrl_r()
        marks = getattr(self, "_marks", []) if recording else None
        self._marks, self._mark_last = [], ""
        try:
            v = await self.core.voice_toggle(self.view_context(), marks)
        except Exception as e:  # noqa: BLE001
            self.render_status(str(e))
            if "no agent session" in str(e):
                await self.action_voice_session()
            return
        self.render_status()
        if v["state"] == "recording" and not self._voice_timer:
            self._voice_timer = self.set_interval(0.5, self._voice_tick)

    def _voice_tick(self):
        self.render_status()
        if self.core.voice.get("state") != "recording" and self._voice_timer:
            self._voice_timer.stop()
            self._voice_timer = None

    async def action_voice_session(self):
        try:
            rows = await self.core.agent_sessions()
        except Exception as e:  # noqa: BLE001
            self.render_status(str(e))
            return

        async def src(q):
            return [r for r in rows if not q or q.lower() in f"{r.get('name') or ''} {r['id']} {r.get('cwd') or ''}".lower()]
        self._pick("Agent session for voice", src,
                   lambda r, q: Text.assemble((r.get("name") or r["id"][:8], "bold"),
                                              (f"  {r.get('cwd') or ''}{' · this project' if r['in_project'] else ''}", "dim")),
                   lambda r: (self.core.set_agent_session(r["id"]), self.render_status(f"voice → {r.get('name') or r['id'][:8]}")),
                   allow_empty=True)

    def action_hide_bottom(self):
        if self.core.voice.get("state") == "recording":
            self.call_later(self.core.voice_cancel)
            self.render_status("recording cancelled")
            return
        self.query_one("#bottom").add_class("hidden")
        ed = self.active_editor()
        if ed:
            ed.focus()

    # ------------------------------------------------------------------ git history and diffs
    def action_git_history(self):
        if self.project:
            self.show_history()

    async def open_diff(self, rel, commit=None, base=None, pid=None, files=None, on_file=None, at="first"):
        """A file's diff in a tab. files: the files of the list it was opened from (a branch diff, a commit's) - F7
        past the last difference goes on to the next of them, F6 before the first to the previous one (as the
        window and IDEA); on_file(rel): that list's panel is told which file is shown, its selection follows."""
        key = f"diff:{f'{base}..' if base else ''}{commit or 'work'}:{rel}"
        d = await self.core.git_diff(pid or self.project, rel, commit, base)
        t = self.ensure_tab(key, d["language"], "diff", os.path.basename(rel))
        t.project = pid or self.project                         # shown with that project's tabs only
        t.source = d.get("path")
        t.diff_commit, t.diff_base = commit, base
        if files is not None:
            t.diff_files, t.diff_on_file, t.diff_rel, t.diff_pid = list(files), on_file, rel, pid
        if t.widget is not None and commit is None:     # open again: what the file is now
            from nspace.ide.tui_notes import diff_rows
            rows, hunks = diff_rows(d["left"], d["right"], d["left_title"], d["right_title"])
            if t.widget.set_rows(rows, hunks):
                t.hunks = hunks
        if t.widget is None:
            from nspace.ide.tui_notes import DiffView, diff_rows
            rows, hunks = diff_rows(d["left"], d["right"], d["left_title"], d["right_title"])
            t.hunks = hunks
            sw = self.query_one("#editors", ContentSwitcher)
            t.widget = DiffView(rows, hunks, id=self.tab_wid())        # a cursor row: where a code note goes
            await sw.mount(t.widget)
            self.notes_apply()
        await self.show_tab(key)
        if t.hunks:                                   # the first difference (F6 from the next file: the last one)
            h = t.hunks[-1] if at == "last" else t.hunks[0]
            t.widget.scroll_to(y=max(0, h - 3), animate=False)
            t.widget.cur = t.widget.anchor = h
            t.widget.draw()

    async def refresh_diffs(self, pid: str | None = None):
        """The working tree's diffs shown again as the files are now (as the window's): after a save, a commit, a
        checkout (tree.changed), a change by another program (the terminal's focus back). A commit's diff does not
        change."""
        from nspace.ide.tui_notes import diff_rows
        for key, t in list(self.tabs.items()):
            if t.kind != "diff" or t.diff_commit or t.widget is None or (pid and t.project != pid):
                continue
            rel = key.split(":", 2)[2]
            try:
                d = await self.core.git_diff(t.project, rel, None, t.diff_base)
            except Exception:  # noqa: BLE001 - the file or the project gone: the tab stays as it was
                continue
            rows, hunks = diff_rows(d["left"], d["right"], d["left_title"], d["right_title"])
            if self.tabs.get(key) is t and t.widget.set_rows(rows, hunks):
                t.hunks = hunks

    def on_app_focus(self, _ev):
        self.run_worker(self.refresh_diffs(), group="diff-refresh", exit_on_error=False)

    def _diff_tab(self):
        t = self.tabs.get(self.active or "")
        return t if t and t.kind == "diff" else None

    def action_next_change(self, d=1):
        t = self._diff_tab()
        if not t:
            return
        if hasattr(t.widget, "set_cursor"):          # from the cursor row (a short diff does not scroll)
            y = t.widget.cur
            nxt = [h for h in t.hunks or [] if (h > y if d > 0 else h < y)]
        else:
            y = t.widget.scroll_offset.y
            nxt = [h for h in t.hunks or [] if (h > y + 1 if d > 0 else h < y - 1)]
        if nxt:
            self._diff_edge = None
            h = nxt[0] if d > 0 else nxt[-1]
            t.widget.scroll_to(y=max(0, h - 3), animate=False)
            if hasattr(t.widget, "set_cursor"):
                t.widget.cur = t.widget.anchor = h
                t.widget.draw()
            return
        # the last difference (the first): the next file of the list - the first press says where, the second goes
        files = getattr(t, "diff_files", None) or []
        rel = getattr(t, "diff_rel", None)
        i = files.index(rel) if rel in files else -1
        nb = files[i + d] if i >= 0 and 0 <= i + d < len(files) else None
        if not nb:
            return self.notify(f"{'Last' if d > 0 else 'First'} difference" + (" of the last file" if files and d > 0
                               else " of the first file" if files else ""))
        k = (t.path, d)
        if getattr(self, "_diff_edge", None) != k:
            self._diff_edge = k
            return self.notify(f"{'Last' if d > 0 else 'First'} difference. Press {'F7' if d > 0 else 'F6'} again to go "
                               f"to the {'next' if d > 0 else 'previous'} file: {nb}")
        self._diff_edge = None
        on_file = getattr(t, "diff_on_file", None)
        if on_file:
            try:
                on_file(nb)                      # the list's selection follows
            except Exception:  # noqa: BLE001 - its panel is gone
                pass
        self.run_worker(self.open_diff(nb, t.diff_commit, t.diff_base, getattr(t, "diff_pid", None), files, on_file,
                                       "first" if d > 0 else "last"), group="diff-step")

    def action_prev_change(self):
        self.action_next_change(-1)

    async def action_diff_source(self):
        """F4, as in IDEA and the window: the source of whatever is focused. A list with a code preview: the chosen
        place; a diff: the file at the cursor's line; the editor: the declaration under the caret; a tree or a list:
        what Enter opens."""
        if self._own("f4"):
            return
        scr = self.screen
        if isinstance(scr, Picker):
            return scr.accept()
        t = self.tabs.get(self.active or "")
        f = self.focused
        in_tab = t is not None and t.widget is not None and (f is None or f is t.widget or t.widget in f.ancestors_with_self)
        if t and t.kind == "diff" and in_tab:
            if not t.source:
                return self.notify("Jump to Source: no file for this diff")
            p = t.widget.place() if hasattr(t.widget, "place") else None
            line = (p or {}).get("line") if (p or {}).get("side") == "b" else None
            if line is None and p:                     # a removed line: the nearest line of the new side above it
                line = next((r[3] for r in reversed(t.widget.rows[:t.widget.cur + 1]) if r[3]), 1)
            if not os.path.isfile(t.source):
                return self.notify(f"Jump to Source: {t.source} is not in the working copy", severity="warning")
            return await self.core.open_tab(t.source, line)
        if t and t.kind == "file" and in_tab:
            return await self.action_definition()
        if isinstance(f, Tree):
            return f.action_select_cursor()
        if isinstance(f, OptionList):
            return f.action_select()

    # ------------------------------------------------------------------ editing
    async def action_save(self):
        own = getattr(self.screen, "on_ctrl_s", None)     # a window over the IDE with Ctrl+S of its own (send a message)
        w = self.focused
        while own is None and w is not None:              # or a part of the screen with one (a note under a code line)
            own = getattr(w, "on_ctrl_s", None)
            w = w.parent
        if own is not None:
            return await own()
        t = self.tabs.get(self.active or "")
        if not t or not isinstance(t.widget, TextArea) or not t.dirty:
            return
        r = await self.core.save_file(t.path, t.widget.text, t.version, t.eol)
        if r.get("conflict"):
            self.notify("Changed on disk by another program: Ctrl+S again to overwrite", severity="warning")
            t.version = r["version"]
            return
        t.version, t.dirty, t.conflict = r["version"], False, False
        self.render_tabs()
        self.render_status("saved")

    async def action_close_tab(self):
        if not self.active:
            return
        path = self.active
        t = self.tabs[path]
        if t.dirty:
            await self.autosave(t)
        if t.kind == "file":
            self.core.close_tab(path)
        i = self.order.index(path)
        self.drop_tab(path)
        self.active = None
        if self.order:
            await self.show_tab(self.order[min(i, len(self.order) - 1)])
        else:
            self.query_one("#editors", ContentSwitcher).current = "welcome"
            self.query_one("#md-preview", MdPreview).detach()
            self.render_tabs()

    async def action_cycle_tab(self, d):
        vis = [p for p in self.order if not self.core.project_for(p) or self.core.project_for(p).id == self.project or self.tabs[p].kind != "file"]
        if vis:
            i = vis.index(self.active) if self.active in vis else 0
            await self.show_tab(vis[(i + d) % len(vis)])

    async def action_show_diff(self):
        if self._own("ctrl_d"):
            return
        """Ctrl+D, as in IDEA (the window's showDiff): in the text, Duplicate Line; in a tree of a diff - the Commit
        view, a commit's files in the history, the diff with a branch - the diff of the file chosen; in the project
        tree, the file against HEAD."""
        from nspace.ide.tui_branchdiff import BranchDiffView
        from nspace.ide.tui_history import HistoryView
        f = self.focused
        if isinstance(f, TextArea) and f is self.active_editor():
            return self.action_duplicate_line()
        chain = list(f.ancestors_with_self) if f is not None else []
        bd = next((w for w in chain if isinstance(w, BranchDiffView)), None)
        if bd is not None:
            return bd.open_selected()
        hv = next((w for w in chain if isinstance(w, HistoryView)), None)
        if hv is not None:
            files = hv.query_one("#hv-files", Tree)
            node = files.cursor_node if files.cursor_node is not None else None
            d = node.data if node is not None else None
            if isinstance(d, dict) and not d.get("dir", False):
                commit, base = hv.span()
                return await self.open_diff(d["rel"], commit, base, hv.pid, [n.data["rel"] for n in hv._leaves()],
                                            hv.show_file)
            return self.notify("Show Diff: choose a file of the commit")
        if isinstance(f, Tree) and f.id == "tree":
            node = f.cursor_node
            d = node.data if node is not None and isinstance(node.data, dict) else None
            if d and not d.get("dir"):
                return await self.commit_open_diff(d["rel"])
            return
        if isinstance(f, TextArea):
            return self.action_duplicate_line()
        self.notify("Show Diff: select a change, a file or a commit")

    def action_duplicate_line(self):
        ta = self.active_editor()
        if ta and not ta.read_only:
            r, c = ta.cursor_location
            line = ta.document.get_line(r)
            ta.insert("\n" + line, (r, len(line)))
            ta.move_cursor((r + 1, c))

    def action_delete_line(self):
        ta = self.active_editor()
        if ta and not ta.read_only:
            r, _ = ta.cursor_location
            end = (r + 1, 0) if r + 1 < ta.document.line_count else (r, len(ta.document.get_line(r)))
            ta.delete((r, 0), end)

    # ------------------------------------------------------------------ the agent drives the editor
    async def _agent(self, d):
        result = None
        a = d.get("args") or {}
        if d["command"].startswith("ide."):
            try:
                result = await self.ide_command(d["command"], a)
            except Exception as e:  # noqa: BLE001
                result = {"error": str(e)}
        elif d["command"] == "editor.show":
            t = self.tabs.get(a.get("file") or "")
            if t:
                await self.show_tab(t.path)
                ta = self.active_editor()
                if ta:
                    self.reveal(ta, {**a, "select": True if a.get("highlight") or a.get("select") else False,
                                     "end_line": a.get("end_line") or a.get("line")})
                    # the note above its line, in the editor (as the window's), not a toast in a corner
                    if hasattr(ta, "set_agent_note"):
                        ta.set_agent_note((a.get("line") or 1) - 1 if a.get("message") else None, a.get("message") or "")
                result = {"file": t.path, "line": a.get("line")}
        elif d["command"] == "editor.clear":
            for tab in self.tabs.values():
                if hasattr(tab.widget, "set_agent_note"):
                    tab.widget.set_agent_note(None)
            result = {"cleared": True}
        self.core.view_result(d["id"], result)

    async def action_quit(self):
        await self.autosave_all()
        dirty = [t.name for t in self.tabs.values() if t.dirty]
        if dirty and not getattr(self, "_quit_confirmed", False):
            self._quit_confirmed = True
            self.notify(f"Unsaved: {', '.join(dirty)}. Ctrl+Q, X again to quit without saving", severity="warning")
            return
        await self.core.close()
        self.exit()


def render_diff(left: str, right: str, lt: str, rt: str) -> tuple[Text, list[int]]:
    """A unified diff with IDEA-like colors: added green, removed grey, changed lines blue. Returns the text and
    the line numbers where changes start (F7 / F6 jump between them)."""
    a, b = left.split("\n"), right.split("\n")
    out = Text()
    out.append(f"--- {lt}\n+++ {rt}\n", style="dim")
    hunks, row = [], 2
    for tag, i1, i2, j1, j2 in linediff.opcodes(a, b):       # by lines, as the window's diff
        if tag == "equal":
            lines = list(range(i1, i2))
            keep = lines if len(lines) <= 8 else lines[:3] + [None] + lines[-3:]
            for k in keep:
                if k is None:
                    out.append(f"{'':>5} {'':>5}   ⋯ {len(lines) - 6} unchanged lines\n", style="dim")
                else:
                    out.append(f"{k + 1:>5} {j1 + (k - i1) + 1:>5}   {a[k]}\n")
                row += 1
            continue
        hunks.append(row)
        if tag in ("replace", "delete"):
            for k in range(i1, i2):
                out.append(f"{k + 1:>5} {'':>5} - {a[k]}\n", style="on grey23" if tag == "delete" else "grey70 on #2a3550")
                row += 1
        if tag in ("replace", "insert"):
            for k in range(j1, j2):
                out.append(f"{'':>5} {k + 1:>5} + {b[k]}\n", style="on #1f3a22" if tag == "insert" else "on #263c66")
                row += 1
    return out, hunks


def _handle_exception(self, error: Exception) -> None:
    """A failed worker: reported, the IDE goes on (tui_safety); anything else as Textual does - the end."""
    from nspace.ide import tui_safety
    if tui_safety.handle_worker_error(self, error):
        return
    App._handle_exception(self, error)


IdeTui._handle_exception = _handle_exception


def run(paths: list[str], service: bool = True) -> int:
    core = IdeCore()
    app = IdeTui(core, paths, connect=service)
    try:
        app.run()
    finally:
        app.plugins.stop_external()     # a player or a shell it started does not outlive it in this terminal
    err = getattr(app, "_exception", None)
    if err is not None:
        _log_crash(err)
        return 1
    return 0


def _log_crash(err: BaseException):
    """Textual prints the traceback into the terminal, where a program run after it may hide it: keep it in the log."""
    import datetime
    import traceback as tb
    from nspace import paths as npaths
    try:
        d = npaths.log_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "tui.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} the terminal IDE ended on an error\n")
            f.write("".join(tb.format_exception(type(err), err, err.__traceback__)) + "\n")
        print(f"\nThe terminal IDE ended on an error; the traceback is in {d / 'tui.log'}", file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass
