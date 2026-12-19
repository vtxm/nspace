"""What the window IDE has and the terminal one did not: find and replace in a file, comments, bookmarks, completion
and quick documentation, git (compare with HEAD, history of a file, blame, branches and worktrees), projects (open,
recent, close, next / previous), settings (languages and servers, secrets), and the plugins' parts the window has:
agents (sessions, chat, their visualizations), tickets, the execution graph, the terminal, the visualizer.

Keys: those of the window where a terminal delivers them (docs/tui-keys.md); everything is also in F1 (Actions) and
in Ctrl+E (a digit with an empty filter opens a panel, as in the window's switcher).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import shutil
import subprocess
import time

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Input, OptionList, Static, TextArea, Tree
from textual.widgets.option_list import Option
from textual.widgets.text_area import Selection

# line comments by language (Ctrl+/)
COMMENT = {"java": "//", "kotlin": "//", "javascript": "//", "typescript": "//", "go": "//", "rust": "//", "c": "//",
           "cpp": "//", "css": None, "python": "#", "shell": "#", "toml": "#", "yaml": "#", "sql": "--", "lua": "--",
           "properties": "#", "gradle": "//", "groovy": "//", "scala": "//", "csharp": "//", "php": "//", "ruby": "#"}

EXTRA_BINDINGS = [
    Binding("ctrl+f", "find_in_file", show=False, priority=True),
    Binding("ctrl+r", "replace_in_file", show=False, priority=True),
    Binding("ctrl+slash,ctrl+underscore", "comment", show=False, priority=True),
    Binding("ctrl+space,ctrl+@", "complete", show=False, priority=True),
]

# F1 (Actions): what has no key of its own in a terminal, with the window's names
EXTRA_ACTIONS = [
    ("Find…", "Ctrl+F", "find_in_file"), ("Replace…", "Ctrl+R", "replace_in_file"),
    ("Comment with Line Comment", "Ctrl+/", "comment"), ("Basic Completion", "Ctrl+Space", "complete"),
    ("Quick Documentation", "", "quick_doc"), ("Next Highlighted Error", "", "next_error"),
    ("Toggle Soft Wrap", "", "wrap"), ("Undo", "Ctrl+Z", "undo"), ("Redo", "", "redo"), ("Select All", "", "select_all"),
    ("Save All", "", "save_all"),
    ("Toggle Bookmark", "", "bookmark"), ("Bookmarks…", "Ctrl+E, 8", "bookmarks"),
    ("Compare with HEAD", "", "compare_head"), ("Git History of the Current File", "", "file_history"),
    ("Annotate with Git Blame", "", "blame"), ("Branches and Worktrees…", "", "branches"),
    ("Open File or Folder…", "", "open_path"), ("Open Recent Project…", "", "recent_projects"),
    ("Close Project", "", "close_project"), ("Next Project", "", "cycle_project(1)"), ("Previous Project", "", "cycle_project(-1)"),
    ("Exit and Stop Service", "", "exit_stop"),
    ("Settings: Languages and Language Servers", "", "languages"), ("Settings: Secrets", "", "secrets"),
    ("Agents: Sessions", "Ctrl+E, 2", "agents"), ("Agents: Chat", "Ctrl+E, 4", "chat"),
    ("Tickets: Board", "Ctrl+E, 5", "tickets"), ("Terminal", "Ctrl+E, 7", "terminal"),
    ("Show Visualization", "Ctrl+E, 6", "visualizations"), ("Find Usages: Show", "Ctrl+E, 3", "show_bottom"),
    ("Execution Graph from Here", "", "exec_graph"), ("Execution Graph: What Leads Here", "", "exec_callers"),
    ("Execution Graph of Method…", "", "exec_find"),
]


def _when(t) -> str:
    try:
        return f"{dt.datetime.fromtimestamp(float(t)):%y-%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


# ------------------------------------------------------------------------------------------- widgets
class FindBar(Horizontal):
    """Find (and replace) in the file: under the editor, as in the window. Enter / ↓ next, ↑ previous; in the
    replace field Enter replaces the match and goes to the next one, Alt+A replaces all. Esc closes."""
    DEFAULT_CSS = """
    FindBar { height: 3; dock: bottom; background: $panel; padding: 0 1; display: none; }
    FindBar.on { display: block; layout: horizontal; }
    FindBar Input { width: 1fr; }
    FindBar #fb-repl { display: none; }
    FindBar.repl #fb-repl { display: block; }
    FindBar #fb-info { width: 18; color: $text-muted; padding: 1 1; }
    """
    BINDINGS = [Binding("escape", "close", show=False, priority=True), Binding("down", "step(1)", show=False, priority=True),
                Binding("up", "step(-1)", show=False, priority=True), Binding("alt+a", "replace_all", show=False, priority=True),
                Binding("alt+c", "toggle_case", show=False, priority=True)]

    def __init__(self, app):
        super().__init__(id="findbar")
        self.ide = app
        self.case = False

    def compose(self) -> ComposeResult:
        yield Input(placeholder="find (Alt+C: match case)", id="fb-find")
        yield Input(placeholder="replace with (Enter: one, Alt+A: all)", id="fb-repl")
        yield Static("", id="fb-info")

    def open(self, replace: bool, text: str = ""):
        self.set_class(True, "on")
        self.set_class(replace, "repl")
        f = self.query_one("#fb-find", Input)
        if text:
            f.value = text
        f.focus()
        self.count()

    def action_close(self):
        self.remove_class("on")
        ed = self.ide.active_editor()
        if ed:
            ed.focus()

    def action_toggle_case(self):
        self.case = not self.case
        self.count()

    def _matches(self, ta: TextArea) -> list[tuple[int, int]]:
        q = self.query_one("#fb-find", Input).value
        if not q:
            return []
        text = ta.text
        flags = 0 if self.case else re.IGNORECASE
        return [(m.start(), m.end()) for m in re.finditer(re.escape(q), text, flags)]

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
        k = f"{at + 1}/{len(ms)}" if at is not None and ms else f"{len(ms)} found"
        self.query_one("#fb-info", Static).update(f"{k}{'  Aa' if self.case else ''}")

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
            ta.replace(self.query_one("#fb-repl", Input).value, ta.selection.start, ta.selection.end)
        self.action_step(1)

    def action_replace_all(self):
        ta = self.ide.active_editor()
        if not ta or ta.read_only:
            return
        ms = self._matches(ta)
        if not ms:
            return
        rep = self.query_one("#fb-repl", Input).value
        text = ta.text
        out, last = [], 0
        for s, e in ms:
            out.append(text[last:s] + rep)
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
    Doc > VerticalScroll { width: 90%; max-width: 120; height: auto; max-height: 85%; border: round $accent; background: $panel; padding: 0 1; }
    """

    def __init__(self, title: str, body: str):
        super().__init__()
        self.title_, self.body = title, body

    def compose(self) -> ComposeResult:
        with VerticalScroll() as v:
            v.border_title = self.title_
            yield Static(Markdown(self.body or "_nothing_"))


class Shown(Static):
    """A read-only text in an editor tab (blame): it scrolls with the keys."""
    can_focus = True


# ------------------------------------------------------------------------------------------- agents
class AgentsScreen(Screen):
    """Agents (2) and Chat (4): the project's agent sessions on the left, the chosen one's chat on the right, the
    input under it. Enter sends; Tab moves between the list, the chat and the input; F the session's
    visualizations; N a new session (nspace runs it); Esc back to the code."""
    BINDINGS = [Binding("escape", "app.pop_screen", show=False), Binding("tab", "focus_next", show=False),
                Binding("shift+tab", "focus_previous", show=False),
                Binding("ctrl+o", "files", "Visualizations", priority=True),
                Binding("ctrl+n", "new", "New session", priority=True),
                Binding("ctrl+a", "archived", "Archived", priority=True)]
    DEFAULT_CSS = """
    AgentsScreen { layout: vertical; }
    AgentsScreen #ag-top { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    AgentsScreen #ag-main { height: 1fr; }
    AgentsScreen #ag-list { width: 38; border-right: solid $panel-lighten-2; }
    AgentsScreen #ag-chat { width: 1fr; padding: 0 1; }
    AgentsScreen #ag-act { height: auto; max-height: 5; color: $text-muted; padding: 0 1; background: $panel; }
    AgentsScreen #ag-input { height: 3; }
    """

    def __init__(self, ide, chat: bool = False):
        super().__init__()
        self.ide, self.focus_chat = ide, chat
        self.rows: list[dict] = []
        self.sel: dict | None = None
        self.archived = False
        self.count = -1
        self.timer = None

    def compose(self) -> ComposeResult:
        yield Static("Agents — Enter: choose · Tab: chat / input · Ctrl+O visualizations · Ctrl+N new · Esc back", id="ag-top")
        with Horizontal(id="ag-main"):
            yield OptionList(id="ag-list")
            with Vertical():
                yield VerticalScroll(Static("", id="ag-log"), id="ag-chat")
                yield Static("", id="ag-act")
                yield Input(placeholder="message to the agent (Enter: send; /skill args)", id="ag-input")

    def root(self) -> str:
        p = self.ide.core.projects.get(self.ide.project or "")
        return p.root if p else os.getcwd()

    async def on_mount(self):
        await self.load()
        sid = self.ide.core.state.get("settings", {}).get("agent_sel", {}).get(self.root())
        self.sel = next((r for r in self.rows if r["id"] == sid), self.rows[0] if self.rows else None)
        await self.pull()
        (self.query_one("#ag-input") if self.focus_chat else self.query_one("#ag-list")).focus()
        self.timer = self.set_interval(1.5, self.pull)     # the chat grows while it is shown (stopped with the screen)

    async def load(self):
        try:
            r = await self.ide.core.plugin_rpc("agents", "sessions", {"root": self.root(), "archived": self.archived})
        except Exception as e:  # noqa: BLE001
            self.query_one("#ag-log", Static).update(f"Agents: {e}")
            return
        flat = []

        def add(xs, depth):
            for x in xs:
                flat.append({**x, "depth": depth})
                add(x.get("sessions") or [], depth + 1)
        add(r.get("sessions") or [], 0)
        self.rows = flat
        ol = self.query_one("#ag-list", OptionList)
        ol.clear_options()
        ol.add_options([Option(Text.assemble(("  " * x["depth"] + ("● " if x.get("active") else "○ "), "green" if x.get("active") else "dim"),
                                             (x["title"], "bold"), (f"  {_when(x.get('last_seen'))}", "dim"))) for x in flat])
        if self.sel:
            i = next((k for k, x in enumerate(flat) if x["id"] == self.sel["id"]), None)
            if i is not None:
                ol.highlighted = i

    @on(OptionList.OptionSelected, "#ag-list")
    async def chosen(self, ev):
        self.sel = self.rows[ev.option_index]
        self.ide.core.state.setdefault("settings", {}).setdefault("agent_sel", {})[self.root()] = self.sel["id"]
        self.ide.core.save_soon()
        self.ide.core.set_agent_session(self.sel["id"])
        self.count = -1
        await self.pull()
        self.query_one("#ag-input").focus()

    async def pull(self):
        if not self.sel:
            self.query_one("#ag-log", Static).update("No agent sessions in this project. Ctrl+N starts one.")
            return
        try:
            r = await self.ide.core.plugin_rpc("agents", "chat", {"id": self.sel["id"]})
        except Exception as e:  # noqa: BLE001
            self.query_one("#ag-log", Static).update(str(e))
            return
        msgs = (r.get("messages") or []) + [{"role": "queued", "text": q["text"], "ts": q.get("ts")} for q in r.get("queued") or []]
        if len(msgs) != self.count:
            self.count = len(msgs)
            self.query_one("#ag-log", Static).update(render_chat(msgs, self.sel["title"]))
            self.query_one("#ag-chat", VerticalScroll).scroll_end(animate=False)
        pr = r.get("progress") or {}
        act = Text()
        if pr.get("working"):
            act.append("The agent is working", style="bold")
            if pr.get("started"):
                s = int(max(0, time.time() - pr["started"]))
                act.append(f"  {s // 60}:{s % 60:02d}", style="dim")
            for t in pr.get("running") or []:
                act.append(f"\n  {t.get('name', t) if isinstance(t, dict) else t}", style="dim")
        elif msgs:
            act.append("The agent waits for you", style="dim")
        d = r.get("delivery")
        if d in ("restart", "none"):
            act.append(f"\n  delivery: {d} — the session gets messages after a restart" if d == "restart"
                       else "\n  nothing of nspace runs in this session: messages wait", style="yellow")
        self.query_one("#ag-act", Static).update(act)

    @on(Input.Submitted, "#ag-input")
    async def send(self, ev):
        text = ev.value.strip()
        if not text:
            return
        try:
            if self.sel:
                await self.ide.core.plugin_rpc("agents", "send", {"id": self.sel["id"], "text": text})
            else:
                r = await self.ide.core.plugin_rpc("agents", "start", {"root": self.root(), "text": text})
                self.sel = {"id": r["id"], "title": r.get("title") or r["id"][:8]}
                await self.load()
        except Exception as e:  # noqa: BLE001
            self.ide.notify(str(e), severity="error")
            return
        ev.input.value = ""
        self.count = -1
        await self.pull()

    async def action_new(self):
        self.sel = None
        self.query_one("#ag-log", Static).update("A new session: write the first message (nspace runs it).")
        self.query_one("#ag-input").focus()

    async def action_archived(self):
        self.archived = not self.archived
        await self.load()

    async def action_files(self):
        if not self.sel:
            return
        try:
            r = await self.ide.core.plugin_rpc("agents", "files", {"id": self.sel["id"]})
        except Exception as e:  # noqa: BLE001
            return self.ide.notify(str(e), severity="error")
        rows = r.get("visualizations") or []

        async def src(q):
            return [v for v in rows if not q or q.lower() in f"{v.get('title')} {v['id']}".lower()]
        self.ide._pick("Visualizations of the session", src,
                       lambda v, q: Text.assemble(("▶ " + (v.get("title") or v["id"]), "bold" if v.get("exists") else "dim"),
                                                  (f"  {v['id']}{'' if v.get('exists') else ' · not saved'}", "dim")),
                       lambda v: self.ide.call_later(self.ide.play_visualization, v["id"]), allow_empty=True)


def render_chat(msgs: list[dict], title: str) -> Text:
    out = Text()
    out.append(f"{title}\n\n", style="bold")
    for m in msgs:
        role, txt = m.get("role"), (m.get("text") or "").strip()
        if role == "user":
            out.append("You  ", style="bold #6c9ef8")
            out.append(_when(m.get("ts")) + "\n", style="dim")
            out.append(txt + "\n\n")
        elif role == "queued":
            out.append("You (waiting)\n", style="italic #6c9ef8")
            out.append(txt + "\n\n", style="dim")
        elif role == "assistant":
            out.append("Agent  ", style="bold green")
            out.append(_when(m.get("ts")) + "\n", style="dim")
            out.append(txt + "\n\n")
        elif role == "tool":
            out.append(f"  · {txt or m.get('name') or 'tool'}\n", style="dim")
        elif role == "viz":
            out.append(f"  ▶ visualization {m.get('title') or m.get('id')} (Ctrl+O to play)\n", style="#b46cff")
        elif role == "walk":
            out.append("  ▶ a walk through the code:\n", style="#b46cff")
            for i, st in enumerate(m.get("steps") or []):
                out.append(f"     {i + 1}. {os.path.basename(st.get('file') or '')}:{st.get('line') or ''}  {st.get('say') or ''}\n", style="dim")
        elif role == "static":
            out.append(f"  · static analysis: {m.get('tool')}\n", style="dim")
        elif role == "note":
            out.append(f"  — {txt} —\n", style="dim italic")
    return out


# ------------------------------------------------------------------------------------------- tickets
class TicketsScreen(Screen):
    """The tickets board as a list: lane (person) → column → tickets. Enter opens a ticket; Ctrl+S sends a message
    to its agent session; Ctrl+U queues it for attention; R reloads; Esc back."""
    BINDINGS = [Binding("escape", "app.pop_screen", show=False), Binding("ctrl+s", "send", "Send to its agent", priority=True),
                Binding("ctrl+u", "queue", "Queue", priority=True), Binding("f5", "reload", "Reload", priority=True)]
    DEFAULT_CSS = """
    TicketsScreen #tk-top { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    TicketsScreen Tree { height: 1fr; }
    """

    def __init__(self, ide):
        super().__init__()
        self.ide = ide

    def compose(self) -> ComposeResult:
        yield Static("Tickets — Enter: open · Ctrl+S: message its agent · Ctrl+U: queue · F5: reload · Esc back", id="tk-top")
        yield Tree("tickets", id="tk-tree")

    async def on_mount(self):
        self.query_one(Tree).show_root = False
        await self.action_reload()
        self.query_one(Tree).focus()

    async def action_reload(self):
        tree = self.query_one(Tree)
        tree.clear()
        try:
            b = await self.ide.core.plugin_rpc("tickets", "board", {})
        except Exception as e:  # noqa: BLE001
            tree.root.add_leaf(str(e))
            return
        cols = {c["id"]: c["title"] for c in b.get("columns") or []}
        if b.get("queue"):
            q = tree.root.add(Text("Queue", style="bold yellow"), expand=True)
            for x in b["queue"]:
                q.add_leaf(Text.assemble((x.get("ticket_key") or "", "bold"), (f"  {x.get('reason') or x.get('title') or ''}", "")),
                           data={"key": x.get("ticket_key")})
        lanes = b.get("lanes") or ([{"name": "List", "tickets": b.get("list") or []}] if b.get("list") else [])
        for ln in lanes:
            n = tree.root.add(Text.assemble((ln["name"], "bold"), (f"  {len(ln['tickets'])}", "dim")), expand=bool(ln.get("me")))
            by: dict = {}
            for t in ln["tickets"]:
                by.setdefault(t.get("column"), []).append(t)
            for cid, ts in by.items():
                cn = n.add(Text(cols.get(cid) or cid or "—", style="italic"), expand=True)
                for t in ts:
                    cn.add_leaf(Text.assemble((t["key"], "bold"), (f"  {t.get('summary') or t.get('title') or ''}", ""),
                                              (f"  {t.get('status') or ''}", "dim")), data=t)
        if b.get("candidates"):
            c = tree.root.add(Text("Candidates", style="bold"), expand=False)
            for x in b["candidates"]:
                c.add_leaf(Text.assemble((x.get("key") or x.get("title") or "", "bold"), (f"  {x.get('summary') or x.get('reason') or ''}", "")),
                           data={"key": x.get("key")} if x.get("key") else None)

    def _key(self):
        n = self.query_one(Tree).cursor_node
        return (n.data or {}).get("key") if n and isinstance(n.data, dict) else None

    @on(Tree.NodeSelected)
    async def opened(self, ev):
        key = (ev.node.data or {}).get("key") if isinstance(ev.node.data, dict) else None
        if not key:
            return
        try:
            t = await self.ide.core.plugin_rpc("tickets", "ticket", {"key": key})
        except Exception as e:  # noqa: BLE001
            return self.ide.notify(str(e), severity="error")
        md = [f"**{t.get('status') or ''}** · {t.get('assignee_name') or 'unassigned'}", ""]
        for p in t.get("prs") or []:
            md.append(f"- PR {p.get('id')}: {p.get('title')} ({p.get('state')}, CI {p.get('ci_state') or '-'})")
        for s in t.get("sessions") or []:
            md.append(f"- session {s['name']} {'(active)' if s.get('active') else ''}")
        md += ["", t.get("description") or ""]
        self.app.push_screen(Doc(f"{key}: {t.get('summary') or t.get('title') or ''}", "\n".join(md)))

    def action_send(self):
        key = self._key()
        if not key:
            return

        async def go(text):
            if not text:
                return
            r = await self.ide.core.plugin_rpc("tickets", "send", {"key": key, "text": text})
            self.ide.notify("sent" if r.get("sent") else "no agent session for this ticket", severity="information" if r.get("sent") else "warning")
        from nspace.ide.tui import Prompt
        self.app.push_screen(Prompt(f"Message to the agent of {key}"), lambda v: self.ide.call_later(go, v))

    async def action_queue(self):
        key = self._key()
        if key:
            await self.ide.core.plugin_rpc("tickets", "queue_add", {"key": key})
            await self.action_reload()


# ------------------------------------------------------------------------------------------- the mixin
class Extra:
    """The actions this module adds to IdeTui (self is the app)."""

    # ---------------------------------------------------------------- find and replace, comments
    def action_find_in_file(self, replace: bool = False):
        ta = self.active_editor()
        if not ta:
            return
        sel = ta.selected_text
        self.query_one(FindBar).open(replace, sel if sel and "\n" not in sel else "")

    def action_replace_in_file(self):
        self.action_find_in_file(True)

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

    def action_select_all(self):
        ta = self.active_editor()
        if ta:
            ta.select_all()

    async def action_save_all(self):
        n = 0
        for t in list(self.tabs.values()):
            if t.dirty and isinstance(t.widget, TextArea):
                r = await self.core.save_file(t.path, t.widget.text, t.version, t.eol)
                if r.get("conflict"):
                    self.notify(f"{t.name}: changed on disk by another program", severity="warning")
                    continue
                t.version, t.dirty = r["version"], False
                n += 1
        self.render_tabs()
        self.render_status(f"saved {n}")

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

        async def src(q):
            return [x for x in items if not q or x["label"].lower().startswith(q.lower()) or q.lower() in x["label"].lower()]

        def take(x):
            frm = (x["from_col"] - 1) if x.get("from_col") else word_from
            ta.replace(x.get("insert") or x["label"], (h["line"] - 1, frm), (h["line"] - 1, h["col"] - 1))
            for e in x.get("edits") or []:
                ta.replace(e["text"], (e["line"] - 1, e["col"] - 1), (e["end_line"] - 1, e["end_col"] - 1))
        self._pick("Completion", src, lambda x, q: Text.assemble((x["label"], "bold"), (f"  {x.get('detail') or x.get('kind') or ''}", "dim")),
                   take, value=line[word_from:h["col"] - 1], allow_empty=True)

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
        p = self.core.project_for(path) if path else None
        if not p:
            return
        rel = p.rel(path)

        async def src(q):
            rows = await self.core.git_log(p.id, q, path=rel, limit=300)
            return {"rows": rows, "info": f"{len(rows)} commits of {rel}"}
        self._pick(f"History of {rel}", src,
                   lambda c, q: Text.assemble((c["subject"], "bold"), (f"  {c['author']}  {_when(c['time'])}  {c['short']}", "dim")),
                   lambda c: self.call_later(self.open_diff, rel, c["hash"]), allow_empty=True)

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
                lab = "" if b["hash"] == prev else f"{_when(b['time'])[:8]} {(b.get('author') or '')[:12]}"
                out.append(f"{lab:<22}", style=style)
                prev = b["hash"]
            else:
                out.append(f"{'not committed':<22}", style="dim italic")
                prev = None
            out.append(f"{i + 1:>5}  ", style="dim")
            out.append(line + "\n")
        key = f"blame:{t.path}"
        tab = self.ensure_tab(key, t.language, "blame", f"{t.name} (blame)")
        from textual.widgets import ContentSwitcher
        sw = self.query_one("#editors", ContentSwitcher)
        if tab.widget is not None:
            tab.widget.remove()
        tab.widget = VerticalScroll(Shown(out), id=f"t{len(sw.children)}x")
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
        rows += [{"kind": "local", **x} for x in b["local"]]
        rows += [{"kind": "worktree", "name": w["branch"] or w["path"], **w} for w in b["worktrees"] if not w["here"]]
        rows += [{"kind": "remote", **x} for x in b["remote"]]
        cur = b.get("current")

        async def src(q):
            return [r for r in rows if not q or q.lower() in (r.get("name") or r.get("title") or "").lower()]

        def render(r, q):
            if r["kind"] == "new":
                return Text(r["title"], style="bold")
            tag = {"local": "", "remote": "remote  ", "worktree": "worktree  "}[r["kind"]]
            mark = "● " if r["kind"] == "local" and r["name"] == cur else "  "
            return Text.assemble((mark, "green"), (tag, "dim"), (r["name"], "bold"),
                                 (f"  {r.get('subject') or r.get('path') or ''}  {_when(r.get('time'))}", "dim"))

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
            await self.render_left()
            return
        if r.get("worktree"):
            return await self._open_project(r["worktree"])
        if r.get("dirty") and not stash:
            from nspace.ide.tui import Prompt
            return self.push_screen(Prompt(f"Local changes stand in the way. Type yes to stash them, switch to {name} and put them back"),
                                    lambda v: (v or "").strip().lower() in ("y", "yes", "да") and self.call_later(self._checkout, name, create, True))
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
        return [("1", "Project", "toggle_tree('project')"), ("2", "Agents", "agents"), ("3", "Find Usages", "show_bottom"),
                ("4", "Chat", "chat"), ("5", "Tickets", "tickets"), ("6", "Visualizations", "visualizations"),
                ("7", "Terminal", "terminal"), ("8", "Bookmarks", "bookmarks"), ("9", "Git history", "git_history"),
                ("0", "Commit", "toggle_tree('commit')")]

    def action_show_bottom(self):
        if not self.query_one("#bottom-tree", Tree).root.children:
            return self.notify("No Find Usages yet (Alt+F7 / F3)")
        self.query_one("#bottom").remove_class("hidden")
        self.query_one("#bottom-tree", Tree).focus()

    def action_agents(self):
        self.push_screen(AgentsScreen(self))

    def action_chat(self):
        self.push_screen(AgentsScreen(self, chat=True))

    def action_tickets(self):
        self.push_screen(TicketsScreen(self))

    # ---------------------------------------------------------------- terminal: the shell in this terminal
    async def action_terminal(self):
        p = self.core.projects.get(self.project or "")
        cwd = p.root if p else os.getcwd()
        if os.name == "nt":
            shell = [shutil.which("pwsh") or shutil.which("powershell") or os.environ.get("COMSPEC", "cmd.exe"), "-NoLogo"] \
                if (shutil.which("pwsh") or shutil.which("powershell")) else [os.environ.get("COMSPEC", "cmd.exe")]
        else:
            shell = [os.environ.get("SHELL") or "/bin/sh"]
        with self.suspend():
            print(f"\n  nspace: a shell in {cwd}. exit returns to the IDE.\n", flush=True)
            env = {**os.environ, "NSPACE_IDE_SHELL": "1"}
            await asyncio.to_thread(subprocess.call, shell, cwd=cwd, env=env)
        self.refresh()

    # ---------------------------------------------------------------- the visualizer: its terminal player
    async def action_visualizations(self):
        try:
            r = await self.core.plugin_rpc("visualizer", "scenarios", {})
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        if not r.get("configured"):
            return self.notify("exec-visualizer is not configured", severity="warning")
        self._viz = r
        rows = r.get("scenarios") or []

        async def src(q):
            return [x for x in rows if not q or q.lower() in f"{x['id']} {x.get('title') or ''}".lower()]
        self._pick("Show Visualization (plays in this terminal; Q returns)", src,
                   lambda x, q: Text.assemble(("▶ " + (x.get("title") or x["id"]), "bold"), (f"  {x['id']} · {x.get('kind') or ''} · {x.get('steps') or 0} steps", "dim")),
                   lambda x: self.call_later(self.play_visualization, x["id"]), allow_empty=True)

    async def play_visualization(self, sid: str, step: int | None = None):
        r = getattr(self, "_viz", None)
        if not r:
            try:
                r = self._viz = await self.core.plugin_rpc("visualizer", "scenarios", {})
            except Exception as e:  # noqa: BLE001
                return self.notify(str(e), severity="warning")
        node = shutil.which("node")
        tool = os.path.join(r.get("viewer") or "", "tools", "term.js")
        if not node or not os.path.isfile(tool):
            return self.notify("the terminal player needs Node.js (node) and the visualizer's tools/term.js", severity="error")
        self._last_viz = sid
        with self.suspend():
            env = {**os.environ, "EXECVIZ_DATA": r.get("data") or ""}
            print(f"\n  {sid}: Space pause · ←/→ steps · Q back to the IDE\n", flush=True)
            await asyncio.to_thread(subprocess.call, [node, tool, sid], cwd=r.get("viewer"), env=env)
        self.refresh()

    # ---------------------------------------------------------------- the execution graph (analysis plugin)
    async def action_exec_graph(self, direction: str = "out"):
        h = self._here()
        p = self.core.projects.get(self.project or "")
        if not h or not p:
            return
        try:
            g = await self.core.plugin_rpc("analysis", "graph", {"root": p.root, "start": {"file": h["file"], "line": h["line"]},
                                                                 "direction": direction})
        except Exception as e:  # noqa: BLE001
            return self.notify(str(e), severity="warning")
        self.show_graph(g, "What leads to" if direction == "in" else "Execution graph from")

    def action_exec_callers(self):
        self.call_later(self.action_exec_graph, "in")

    def action_exec_find(self):
        p = self.core.projects.get(self.project or "")
        if not p:
            return

        async def src(q):
            if len(q) < 2:
                return []
            return await self.core.plugin_rpc("analysis", "find", {"root": p.root, "query": q})

        async def take(m):
            g = await self.core.plugin_rpc("analysis", "graph", {"root": p.root, "start": m["id"]})
            self.show_graph(g, "Execution graph of")
        self._pick("Execution Graph of Method (Class.method)", src, lambda m, q: Text.assemble((m.get("label") or m["id"], "bold"), (f"  {m.get('path') or ''}", "dim")),
                   lambda m: self.call_later(take, m))

    def show_graph(self, g: dict, title: str):
        nodes = {n["id"]: n for n in g.get("nodes") or []}
        out: dict = {}
        for e in g.get("edges") or []:
            a, b = (e["dst"], e["src"]) if g.get("direction") == "in" else (e["src"], e["dst"])
            out.setdefault(a, []).append((e, b))
        bt = self.query_one("#bottom-tree", Tree)
        bt.clear()
        root = nodes.get(g.get("root"))
        base = g.get("project") or (self.core.projects[self.project].root if self.project in self.core.projects else "")

        def where(n, line=None):
            path = n.get("path") or ""
            if path and not os.path.isabs(path) and base:
                path = os.path.join(base, path)
            return {"path": path, "abs_path": path, "line": line or n.get("line")}

        def lab(n, e=None):
            t = Text()
            if e:
                t.append(f"{e['kind']}{'(' + e['label'] + ')' if e.get('label') else ''} ", style="dim")
            t.append(n["label"], style="bold")
            t.append(f"  {os.path.basename(n.get('path') or '')}:{n.get('line') or ''}", style="dim")
            return t
        seen = set()

        def add(tn, nid, depth):
            if nid in seen or depth > 12:
                return
            seen.add(nid)
            for e, b in out.get(nid, []):
                n = nodes.get(b)
                if not n:
                    continue
                data = where(n, e.get("line"))
                kids = out.get(b)
                c = tn.add(lab(n, e), data=data, expand=depth < 2) if kids and b not in seen else tn.add_leaf(lab(n, e), data=data)
                if kids:
                    add(c, b, depth + 1)
        if root:
            top = bt.root.add(lab(root), data=where(root), expand=True)
            add(top, root["id"], 0)
        self.query_one("#bottom-title", Static).update(f"{title} {root['label'] if root else ''} — {len(nodes)} nodes"
                                                       f"{' (cut)' if g.get('truncated') else ''}")
        self.query_one("#bottom").remove_class("hidden")
        bt.focus()

    # ---------------------------------------------------------------- what plugins push to the window
    def on_plugin_event(self, ev: dict):
        topic, d = ev.get("topic") or "", (ev.get("data") or {}).get("data") or {}
        if topic == "ui.visualizer.open" and d.get("id"):
            self._last_viz = d["id"]
            self.notify(f"Visualization {d['id']} is ready: Ctrl+E, 6 plays it in this terminal", title="visualizer", timeout=12)
        elif topic.startswith("ui.tickets.") and isinstance(self.screen, TicketsScreen):
            self.call_later(self.screen.action_reload)

    async def ide_command(self, command: str, args: dict):
        """An agent's ide.* command: the ones the terminal can do; the others say it cannot."""
        if command == "ide.command":
            cid, a = args.get("id"), args.get("args") or {}
            if cid in ("viz", "visualizer.open") and a.get("id"):
                self._last_viz = a["id"]
                self.notify(f"Visualization {a['id']}: Ctrl+E, 6 plays it", title="agent", timeout=12)
                return {"shown": "notified (the terminal IDE plays it on Ctrl+E, 6)"}
            if cid == "exec.graph.show" and a.get("graph"):
                self.show_graph(a["graph"], a.get("title") or "Execution graph")
                return {"shown": True}
            if cid == "agents.chat.send" and a.get("text"):
                await self.core.agent_send(a["text"], a.get("session"))
                return {"sent": True}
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
    """

    def __init__(self, title):
        super().__init__()
        self.title_ = title

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.title_)
            yield Input(password=True)

    def on_mount(self):
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def done(self, ev):
        self.dismiss(ev.value)


__all__ = ["Extra", "EXTRA_BINDINGS", "EXTRA_ACTIONS", "FindBar", "AgentsScreen", "TicketsScreen", "render_chat"]
