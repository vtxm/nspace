"""Agents in the terminal IDE, as in the window: the project's sessions in the left area (Ctrl+E, 2, in place of the
project tree), the Chat of the chosen session and its Files as tabs of the right area (Ctrl+E, 4), beside the editor. Enter sends (no session: starts one, nspace runs it); Ctrl+O the session's visualizations
(they play in this terminal); the chat's header (a click) chooses its session. The chat is read again every 1.5 s
while it is on screen, as the window's chat does.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import time

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option


def _when(t) -> str:
    try:
        return f"{dt.datetime.fromtimestamp(float(t)):%y-%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


def _c(color: str) -> str:
    """A color of the chat readable on the current theme (nspace/ide/tui_theme.py)."""
    from textual.app import active_app

    from nspace.ide.tui_theme import fit
    try:
        return fit(color, active_app.get())
    except LookupError:
        return color


def render_chat(msgs: list[dict]) -> Text:
    out = Text()
    for k, m in enumerate(msgs):
        role, txt = m.get("role"), (m.get("text") or "").strip()
        if role == "user":
            out.append("▌You  ", style=f"bold {_c('#6c9ef8')}")
            out.append(_when(m.get("ts")) + "\n", style="italic")
            out.append(txt + "\n\n")
        elif role == "queued":
            out.append("▌You · waiting\n", style=f"italic {_c('#6c9ef8')}")
            out.append(txt + "\n\n", style="dim")
        elif role == "assistant":
            out.append("▌Agent  ", style=f"bold {_c('#4caf50')}")
            out.append(_when(m.get("ts")) + "\n", style="italic")
            out.append(txt + "\n\n")
        elif role == "tool":
            out.append(f"  ├ {txt or m.get('name') or 'tool'}\n", style=_c("#8a8f98"))
        elif role == "viz":
            out.append(f"  ▶ visualization {m.get('title') or m.get('id')}  (Ctrl+O plays it)\n", style="#b46cff")
        elif role == "walk":
            # played again with its voice (kept a week): all of it, a step, or stopped - the window's buttons
            out.append("  ▶ a walk through the code:\n  ", style="#b46cff")
            out.append(" ▶ Play with voice ", style=Style.parse("bold #b46cff reverse") + Style(meta={"walk": (k, None)}))
            out.append("  ")
            out.append(" ■ Stop ", style=Style.parse("bold reverse") + Style(meta={"walk": (k, "stop")}))
            out.append("\n")
            for i, st in enumerate(m.get("steps") or []):
                where = (f"{os.path.basename(st['file'])}:{st.get('line') or ''}" if st.get("file") else st.get("symbol") or "")
                click = Style(meta={"walk": (k, i)})
                out.append("  │ ", style="dim")
                out.append(f" ▶ {i + 1} ", style=Style.parse("bold #b46cff reverse") + click)
                out.append(f" {where}  ", style=Style.parse(_c("#6c9ef8")) + click)
                out.append(f"{st.get('say') or ''}\n", style=Style.parse("dim") + click)
        elif role == "static":
            out.append(f"  ├ static analysis: {m.get('tool')}\n", style=_c("#8a8f98"))
        elif role == "note":
            out.append(f"  ─── {txt} ───\n", style="dim italic")
    return out


class ChatView(Vertical):
    """The chat of one agent session: what was said, what the agent does now, the input. In the IDE's right area (a
    tab, as the window's Chat) and in the Agents screen. It follows the session chosen in Agents; the header (a
    click) chooses another. Read again every 1.5 s while it is on screen."""
    DEFAULT_CSS = """
    ChatView { height: 1fr; }
    ChatView #cv-head { height: auto; background: $panel; padding: 0 1; link-style: none; link-color: $text;
                        link-background: transparent; link-style-hover: bold; link-background-hover: $panel-lighten-2; }
    ChatView #cv-chat { height: 1fr; padding: 0 1; }
    ChatView #cv-act { height: auto; max-height: 6; padding: 0 1; color: auto 85%; border-top: solid $panel-lighten-2; }
    ChatView #cv-input { height: 3; border: round $primary; }
    ChatView #cv-input:focus { border: heavy $accent; }
    """
    BINDINGS = [Binding("escape", "leave", show=False), Binding("ctrl+o", "files", show=False)]

    def __init__(self, tui, session: str | None = None, title: str | None = None, head: bool = True, new: bool = False):
        super().__init__()
        self.tui, self.head = tui, head
        self.sel: dict | None = {"id": session, "title": title or session} if session else None
        self.pinned = bool(session) or new     # chosen here (agents.open): it does not follow the Agents choice
        self.new = new                         # a new session: the first message starts it
        self.count = -1

    def compose(self) -> ComposeResult:
        yield Static("", id="cv-head")
        yield VerticalScroll(Static("", id="cv-log"), id="cv-chat")
        yield Static("", id="cv-act")
        yield Input(placeholder="message to the agent (Enter: send; /skill args)", id="cv-input")

    def on_mount(self):
        self.query_one("#cv-head").display = self.head
        self.query_one("#cv-chat").can_focus = True
        self.set_interval(1.5, self.tick)
        self.app.call_later(self.pull)

    def focus_target(self):
        return self.query_one("#cv-input")

    def on_click(self, ev) -> None:
        """A step of a walk through the code (a click on it): its place in the code, as the window's ▶ shows it."""
        w = (ev.style.meta or {}).get("walk") if ev.style else None
        if not w:
            return
        ev.stop()
        k, i = w
        if i == "stop":
            self.app.run_worker(self.tui.tool("editor_show_stop", {}), group="walk-stop", exit_on_error=False)
            return
        try:
            steps = getattr(self, "msgs", [])[k].get("steps") or []
            steps = steps if i is None else [steps[i]]
        except (IndexError, AttributeError):
            return
        self.app.run_worker(self.play(steps), group="walk", exit_on_error=False)

    async def play(self, steps: list[dict]):
        """Steps of a walk shown again as the agent did: the place (a symbol found in the code index), the note, then
        the voice (kept: the same, at once); a walk already playing stops first."""
        try:
            await self.tui.tool("editor_show_stop", {})
            await self.tui.tool("editor_show", {"steps": [dict(x) for x in steps], "speak": True})
        except Exception as e:  # noqa: BLE001
            self.app.notify(f"Could not show it: {e}", severity="error")

    def ns_context(self) -> dict:
        return {"panel": "Chat", **({"session": self.sel["id"], "session_title": self.sel.get("title")} if self.sel else {})}

    def shown(self):
        self.count = -1
        self.app.call_later(self.pull)

    def update_args(self, session: str | None = None, title: str | None = None, new: bool = False,
                    child: str | None = None, **_):
        if new:
            self.choose(None, pin=True)
        elif session:
            self.choose({"id": session, "title": title or session, **({"child": child} if child else {})}, pin=True)

    def choose(self, sel: dict | None, pin: bool = False):
        self.sel, self.pinned, self.count, self.new = sel, pin, -1, sel is None and pin
        self.app.call_later(self.pull)

    def _chosen_in_agents(self) -> str | None:
        return self.tui.storage.get("sel", {}).get(self.tui.project())

    def on_screen(self) -> bool:
        return self.is_attached and self.screen is self.app.screen and self.region.area > 0

    async def tick(self):
        if self.on_screen():
            await self.pull()

    def _head(self):
        t = Text()
        t.append("▾ ", style=Style(meta={"@click": "app.plugin('command:agents.choose')"}))
        t.append(self.sel.get("title") or self.sel["id"][:8] if self.sel else "no session", style=Style(bold=True)
                 + Style(meta={"@click": "app.plugin('command:agents.choose')"}))
        if self.sel and getattr(self, "worktree", None):     # the worktree it works in: it goes on there, whatever is shown
            t.append(f"\n  worktree {self.worktree}", style="italic")
        self.query_one("#cv-head", Static).update(t)

    async def pull(self):
        """The chat of the session, again. The view may be being made or taken away while the backend answers (a
        click on a session): then nothing - it ended the whole IDE before."""
        from textual.css.query import NoMatches
        try:
            await self._pull()
        except NoMatches:
            pass

    async def _pull(self):
        if not self.is_attached:
            return
        if not self.pinned:                     # the session chosen in Agents (as the window's Chat follows it)
            sid = self._chosen_in_agents()
            if sid and (not self.sel or self.sel["id"] != sid):
                self.sel, self.count = {"id": sid, "title": sid[:8]}, -1
        if not self.sel and not self.new:
            try:
                r = await self.tui.backend.call("sessions", {"root": self.tui.project()})
                xs = r.get("sessions") or []
                if xs:
                    self.sel = {"id": xs[0]["id"], "title": xs[0].get("title")}
            except Exception:  # noqa: BLE001
                pass
        self._head()
        log = self.query_one("#cv-log", Static)
        if not self.sel:
            log.update("A new session: write the first message (nspace runs it)." if self.new
                       else "No agent sessions in this project. Write a message: nspace starts one.")
            self.query_one("#cv-act", Static).update("")
            return
        try:
            r = await self.tui.backend.call("chat", {"id": self.sel["id"], **({"child": self.sel["child"]} if self.sel.get("child") else {})})
        except Exception as e:  # noqa: BLE001
            log.update(str(e))
            return
        if (r.get("title") and self.sel.get("title") != r["title"]) or r.get("worktree") != getattr(self, "worktree", None):
            self.sel["title"] = r.get("title") or self.sel.get("title")
            self.worktree = r.get("worktree")
            self._head()
        msgs = (r.get("messages") or []) + [{"role": "queued", "text": q["text"], "ts": q.get("ts")} for q in r.get("queued") or []]
        self.msgs = msgs
        if len(msgs) != self.count:
            self.count = len(msgs)
            log.update(render_chat(msgs))
            self.query_one("#cv-chat").scroll_end(animate=False)
        pr = r.get("progress") or {}
        act = Text()
        if pr.get("working"):
            act.append("◐ The agent is working", style="bold")
            if pr.get("started"):
                s = int(max(0, time.time() - pr["started"]))
                act.append(f"  {s // 60}:{s % 60:02d}", style="dim")
            for t in pr.get("running") or []:
                act.append(f"\n  ├ {t.get('name', t) if isinstance(t, dict) else t}", style=_c("#8a8f98"))
        elif msgs:
            act.append("○ The agent waits for you", style="dim")
        last = next((m for m in reversed(r.get("messages") or []) if m.get("role") == "assistant"), None)
        if last and (last.get("text") or "").strip().lower().startswith("not logged in") \
                and (not self.tui.storage.get("signed_in_at")                                       # not answered before
                     or float(last.get("ts") or 0) > float(self.tui.storage["signed_in_at"])):    # the sign-in
            act.append("\n  Claude Code that nspace runs is not signed in (the Claude app signs in only its own sessions). ",
                       style="yellow")
            act.append("[ Sign in… ]", style=Style.parse("bold reverse") + Style(meta={"@click": "app.plugin('command:agents.login')"}))
            act.append("  claude auth login in the Terminal panel: a browser page; paste the code there if it asks.", style="dim")
        d = r.get("delivery")
        if d in ("restart", "none"):
            act.append("\n  delivery: restart — the session gets messages after a restart" if d == "restart"
                       else "\n  nothing of nspace runs in this session: messages wait", style="yellow")
        self.query_one("#cv-act", Static).update(act)

    @on(Input.Submitted, "#cv-input")
    async def send(self, ev):
        text = ev.value.strip()
        if not text:
            return
        if self.sel and self.sel.get("child"):
            return self.tui.ui.notify("A subagent's run: read only - write to its session", severity="warning")
        try:
            if self.sel:
                await self.tui.backend.call("send", {"id": self.sel["id"], "text": text})
            else:
                r = await self.tui.backend.call("start", {"root": self.tui.project(), "text": text})
                self.sel, self.new = {"id": r["id"], "title": r.get("title") or r["id"][:8]}, False
        except Exception as e:  # noqa: BLE001
            self.tui.ui.notify(str(e), severity="error")
            return
        ev.input.value = ""
        self.count = -1
        await self.pull()

    def action_leave(self):
        ed = self.app.active_editor()
        if ed:
            ed.focus()

    async def action_files(self):
        await self.tui.commands.run("agents.files.pick", session=self.sel["id"] if self.sel else None)


class FilesView(Vertical):
    """Files: what the chosen session's agent sent (now its visualizations), a tab beside Chat as in the window.
    Enter or a click plays one in this terminal."""
    DEFAULT_CSS = """
    FilesView { height: 1fr; }
    FilesView #fv-head { height: 1; background: $panel; padding: 0 1; color: auto 75%; }
    FilesView OptionList, FilesView OptionList:focus { height: 1fr; border: none; }
    """
    BINDINGS = [Binding("escape", "leave", show=False)]

    def __init__(self, tui):
        super().__init__()
        self.tui, self.rows = tui, []

    def compose(self) -> ComposeResult:
        yield Static("Visualizations", id="fv-head")
        yield OptionList(id="fv-list")

    def focus_target(self):
        return self.query_one("#fv-list")

    def shown(self):
        self.app.call_later(self.load)

    def on_mount(self):
        self.app.call_later(self.load)

    def _session(self) -> str | None:
        for cv in self.app.query(ChatView):            # the session the Chat shows, else the one chosen in Agents
            if cv.sel:
                return cv.sel["id"]
        return self.tui.storage.get("sel", {}).get(self.tui.project())

    async def load(self):
        sid = self._session()
        ol = self.query_one("#fv-list", OptionList)
        if not sid:
            ol.clear_options()
            self.rows = []
            self.query_one("#fv-head", Static).update("Visualizations: choose a session in Agents (Ctrl+E, 2)")
            return
        try:
            r = await self.tui.backend.call("files", {"id": sid})
        except Exception as e:  # noqa: BLE001
            ol.clear_options()
            self.rows = []
            self.query_one("#fv-head", Static).update(str(e))
            return
        if not self.is_attached:
            return
        ol.clear_options()                      # after the answer: two loads at once do not list the rows twice
        self.rows = r.get("visualizations") or []
        self.query_one("#fv-head", Static).update(f"Visualizations of the session · {len(self.rows)}")
        ol.add_options([Option(Text.assemble(("▶ " + (v.get("title") or v["id"]), "bold" if v.get("exists") else "dim"),
                                             (f"\n  {v['id']}{'' if v.get('exists') else ' · not saved'}", "dim"))) for v in self.rows])

    @on(OptionList.OptionSelected, "#fv-list")
    async def play(self, ev):
        await _play(self.tui, self.rows[ev.option_index])

    def action_leave(self):
        ed = self.app.active_editor()
        if ed:
            ed.focus()


class SessionsView(Vertical):
    """Agents (Ctrl+E, 2): the project's agent sessions in the left area, in place of the project tree, as in the
    window. Up/Down choose, the chat on the right follows; Enter or a click: the chat with the caret in its input.
    N a new session, A the archived ones too, Esc back to the editor."""
    DEFAULT_CSS = """
    SessionsView { height: 1fr; }
    SessionsView #sv-head { height: 1; background: $panel; padding: 0 1; link-style: none; link-color: $text;
                            link-background: transparent; link-style-hover: bold; link-background-hover: $panel-lighten-2; }
    SessionsView OptionList, SessionsView OptionList:focus { height: 1fr; border: none; padding: 0; }
    SessionsView #sv-find { height: 3; margin: 0; }
    """
    BINDINGS = [Binding("escape", "leave", show=False), Binding("n", "new", show=False), Binding("a", "archived", show=False),
                Binding("f5", "reload", show=False)]

    def __init__(self, tui):
        super().__init__()
        self.tui, self.rows, self.archived, self.root = tui, [], bool(tui.storage.get("archived")), None
        self.sessions_tree: list = []
        self.open: set = set()              # the subagents' groups opened
        self.filter = ""

    def compose(self) -> ComposeResult:
        yield Static("", id="sv-head")
        yield Input(placeholder="Find a session by its title", id="sv-find")
        yield OptionList(id="sv-list")

    @on(Input.Changed, "#sv-find")
    def find(self, ev):
        self.filter = ev.value
        self.draw(self.sessions_tree)

    @on(Input.Submitted, "#sv-find")
    def find_go(self, ev):
        x = next((r for r in self.rows if not r.get("group")), None)
        if x:
            ol = self.query_one("#sv-list", OptionList)
            ol.highlighted = self.rows.index(x)
            ol.focus()
            self._choose(x, focus=False)

    def on_key(self, ev):
        f = self.query_one("#sv-find", Input)
        if self.app.focused is f and ev.key == "down":
            ev.stop()
            self.query_one("#sv-list", OptionList).focus()
        elif self.app.focused is f and ev.key == "escape" and f.value:
            ev.stop()
            f.value = ""

    def on_mount(self):
        self.tui.backend.on("changed", self._changed)
        self.root = self.tui.project()
        self._head()
        cached = (self.tui.storage.get("lists") or {}).get(self.root or "")
        if cached is not None and not self.archived:      # the last list at once; the service's answer replaces it
            self.draw(cached)
        else:                                               # as the window's: not "no sessions" before the answer
            ol = self.query_one("#sv-list", OptionList)
            ol.clear_options()
            ol.add_option(Option(Text("Loading the sessions…", style="dim"), disabled=True))
        self.app.call_later(self.load)

    def focus_target(self):
        return self.query_one("#sv-list")

    def shown(self):
        self.app.call_later(self.load)

    def _changed(self, d):
        """The service tells: a session began or was renamed (d.cwd: in that folder), the agents changed (d.root)."""
        d, r = d or {}, self.tui.project()
        if not self.is_attached or not r:
            return
        where = d.get("root") or d.get("cwd")
        if where:
            w = os.path.normcase(os.path.realpath(where.split(os.sep + ".claude" + os.sep + "worktrees")[0]))
            base = os.path.normcase(os.path.realpath(r))
            if w != base and not w.startswith(base + os.sep):
                return
        self.app.call_later(self.load)

    def _head(self):
        click = lambda a: Style(meta={"@click": f"app.plugin('command:{a}')"})   # noqa: E731
        t = Text()
        t.append("Agents" + (" · archived too" if self.archived else ""), style="bold")
        t.append("   ")
        t.append("＋ new", style=click("agents.new"))
        t.append("   ")
        t.append("⟳", style=click("agents.reload"))
        self.query_one("#sv-head", Static).update(t)

    async def load(self):
        """The service's sessions: only the latest call's answer is shown; not answering yet (it starts): asked again
        every 2 s for a minute - as the window's."""
        if not self.is_attached:
            return
        self.root = self.tui.project()
        self._head()
        ol = self.query_one("#sv-list", OptionList)
        self.loads = n = getattr(self, "loads", 0) + 1
        if getattr(self, "retry", None):
            self.retry.stop()
            self.retry = None
        try:
            r = await self.tui.backend.call("sessions", {"root": self.root, "archived": self.archived})
        except Exception as e:  # noqa: BLE001
            if n != self.loads or not self.is_attached:
                return
            ol.clear_options()
            ol.add_option(Option(Text(f"Agents: {e}", style="red"), disabled=True))
            self.retries = getattr(self, "retries", 0) + 1
            if self.retries <= 30:
                self.retry = self.set_timer(2, lambda: self.app.call_later(self.load))
            return
        if n != self.loads or not self.is_attached:
            return
        self.retries = 0
        if not self.archived:
            lists = dict(self.tui.storage.get("lists") or {})
            lists[self.root or ""] = r.get("sessions") or []
            self.tui.storage["lists"] = lists
            self.tui.save()
        self.draw(r.get("sessions") or [])

    @staticmethod
    def kids(x: dict) -> list:
        """A session's children, as the window's: the sessions it started, then its subagents' runs in a group."""
        if x.get("group"):
            return x["items"]
        if x.get("child"):
            return []
        subs = [{**c, "child": c["id"], "id": x["id"]} for c in x.get("children") or []]
        return [*(x.get("sessions") or []),
                *([{"group": True, "id": x["id"], "gkey": x["id"] + "#subagents", "title": f"Subagents ({len(subs)})",
                    "items": subs}] if subs else [])]

    def draw(self, sessions: list):
        self.sessions_tree = sessions
        ol = self.query_one("#sv-list", OptionList)
        flat = []
        q = self.filter.strip().lower()

        def hit(x):
            return not q or (not x.get("group") and q in (x.get("title") or x["id"]).lower()) or any(hit(k) for k in self.kids(x))

        def add(xs, depth):
            for x in xs:
                if not hit(x):
                    continue
                flat.append({**x, "depth": depth})
                ks = self.kids(x)
                if ks and (any(hit(k) for k in ks) if q else not x.get("group") or x["gkey"] in self.open):
                    add(ks, depth + 1)
        add(sessions, 0)
        self.rows = flat
        keep = ol.highlighted
        ol.clear_options()
        if not flat:
            ol.add_option(Option(Text("No session with this in its title." if q else
                                      "No agent sessions here. N: a new one (nspace runs it).", style="dim"), disabled=True))
            return

        def label(x):
            pad = "  " * x["depth"] + ("└ " if x["depth"] else "")
            if x.get("group"):
                return Text.assemble((pad, "dim"), ("▾ " if (x["gkey"] in self.open or q) else "▸ ", "dim"), (x["title"], "italic dim"))
            return Text.assemble((pad, "dim"), ("● " if x.get("active") else "○ ", "green" if x.get("active") else "dim"),
                                 (x.get("title") or x["id"][:8], "bold"), (f"\n  {'  ' * x['depth']}{_when(x.get('last_seen'))}", "dim"))
        ol.add_options([Option(label(x)) for x in flat])
        sid = self.tui.storage.get("sel", {}).get(self.root)
        i = next((k for k, x in enumerate(flat) if x["id"] == sid), None)
        ol.highlighted = i if i is not None else (keep if keep is not None and keep < len(flat) else 0)

    def ns_context(self) -> dict:
        ol = self.query_one("#sv-list", OptionList)
        x = self.rows[ol.highlighted] if self.rows and ol.highlighted is not None and ol.highlighted < len(self.rows) else None
        return {"panel": "Agents", **({"session": x["id"], "session_title": x.get("title")} if x else {})}

    def _choose(self, x: dict, focus: bool):
        if x.get("group"):
            if focus:                                # Enter / a click: the subagents shown or hidden
                self.open ^= {x["gkey"]}
                self.draw(self.sessions_tree)
            return
        if x.get("child"):                           # a subagent's run: its chat, read only
            self.tui.panels.show("agents.chat", focus=focus, session=x["id"], child=x["child"], title=x.get("title"))
            return
        self.tui.storage.setdefault("sel", {})[self.tui.project()] = x["id"]
        self.tui.save()
        self.tui.core.set_agent_session(x["id"])
        self.tui.panels.show("agents.chat", focus=focus, session=x["id"], title=x.get("title"))

    @on(OptionList.OptionHighlighted, "#sv-list")
    def highlighted(self, ev):
        if self.rows and ev.option_index < len(self.rows) and self.app.focused is self.query_one("#sv-list"):
            x = self.rows[ev.option_index]
            if x.get("group") or x.get("child"):
                return
            if self.tui.storage.get("sel", {}).get(self.tui.project()) != x["id"]:
                self._choose(x, focus=False)         # the chat follows the list, the caret stays in it

    @on(OptionList.OptionSelected, "#sv-list")
    def chosen(self, ev):
        if self.rows and ev.option_index < len(self.rows):
            self._choose(self.rows[ev.option_index], focus=True)

    def action_leave(self):
        ed = self.app.active_editor()
        if ed:
            ed.focus()

    def action_new(self):
        self.tui.panels.show("agents.chat", new=True)

    async def action_archived(self):
        self.archived = not self.archived
        self.tui.storage["archived"] = self.archived
        self.tui.save()
        await self.load()

    async def action_reload(self):
        await self.load()


async def _play(tui, v: dict):
    """A visualization of the session plays in this terminal; what goes wrong is said, it does not end the IDE."""
    try:
        await tui.commands.run("visualizer.play", id=v["id"])
    except Exception as e:  # noqa: BLE001
        tui.ui.notify(f"Visualization {v['id']}: {e}", severity="error")


def activate(tui):
    tui.panels.register("agents.sessions", title="Agents", key="2", area="left", create=lambda api, **a: SessionsView(api))
    tui.panels.register("agents.chat", title="Chat", key="4", create=lambda api, **a: ChatView(api, **a))
    tui.panels.register("agents.files", title="Files", create=lambda api, **a: FilesView(api))
    tui.commands.register("agents.show", title="Agents: Sessions", keys="Ctrl+E, 2", run=lambda **a: tui.panels.toggle("agents.sessions"))
    tui.commands.register("agents.new", title="Agents: New Session", run=lambda **a: tui.panels.show("agents.chat", new=True))

    async def reload(**a):
        for v in tui.app.query(SessionsView):
            await v.load()
    tui.commands.register("agents.reload", title="Agents: Read the Sessions Again", run=reload)
    tui.commands.register("agents.chat.show", title="Agents: Chat", keys="Ctrl+E, 4", run=lambda **a: tui.panels.show("agents.chat"))
    tui.commands.register("agents.files.show", title="Agents: Files", run=lambda **a: tui.panels.show("agents.files"))
    tui.commands.register("agents.open", title="Agents: Open a Session", description="args {session, title?}",
                          run=lambda session=None, title=None, **a: tui.panels.show("agents.chat", session=session, title=title))

    async def choose(**a):
        r = await tui.backend.call("sessions", {"root": tui.project()})
        flat = []

        def add(xs, depth):
            for x in xs:
                flat.append({**x, "depth": depth})
                add(x.get("sessions") or [], depth + 1)
        add(r.get("sessions") or [], 0)

        async def src(q):
            return [x for x in flat if not q or q.lower() in (x.get("title") or "").lower()]

        def take(x):
            tui.storage.setdefault("sel", {})[tui.project()] = x["id"]
            tui.save()
            tui.core.set_agent_session(x["id"])
            tui.panels.show("agents.chat", session=x["id"], title=x.get("title"))
        tui.ui.pick("Agent session for the chat", src,
                    lambda x, q: Text.assemble(("  " * x["depth"], ""), ("● " if x.get("active") else "○ ", "green" if x.get("active") else "dim"),
                                               (x.get("title") or x["id"][:8], "bold"), (f"  {_when(x.get('last_seen'))}", "dim")), take)
    tui.commands.register("agents.choose", title="Agents: Choose the Chat's Session", run=choose)

    async def files_pick(session=None, **a):
        if not session:
            return
        r = await tui.backend.call("files", {"id": session})
        rows = r.get("visualizations") or []

        async def src(q):
            return [v for v in rows if not q or q.lower() in f"{v.get('title')} {v['id']}".lower()]

        async def take(v):
            await _play(tui, v)
        tui.ui.pick("Visualizations of the session (play in this terminal; Q returns)", src,
                    lambda v, q: Text.assemble(("▶ " + (v.get("title") or v["id"]), "bold" if v.get("exists") else "dim"),
                                               (f"  {v['id']}{'' if v.get('exists') else ' · not saved'}", "dim")), take)
    tui.commands.register("agents.files.pick", title="Agents: Visualizations of the Session", description="args {session}", run=files_pick)

    async def login(**a):
        r = await tui.backend.call("claude_auth", {})
        if not r.get("login"):
            return tui.ui.notify("Claude Code is not found: install it or set [agent] claude_bin", severity="error")
        if (r.get("status") or {}).get("loggedIn"):
            tui.ui.notify(f"Claude Code is signed in already ({r['status'].get('authMethod')}): signing in again")
        await tui.commands.run("terminal.run", cmd=r["login"])
        for _ in range(100):                          # signed in in the Terminal panel: seen within 3 s (5 minutes at most)
            await asyncio.sleep(3)
            try:
                st = (await tui.backend.call("claude_auth", {})).get("status") or {}
            except Exception:  # noqa: BLE001
                continue
            if st.get("loggedIn"):
                break
        else:
            return
        tui.storage["signed_in_at"] = time.time()
        tui.save()
        tui.ui.notify("Signed in to Claude Code: the last message goes to the agent again")
        for cv in tui.app.query(ChatView):
            if cv.sel:
                try:
                    await tui.backend.call("retry_last", {"id": cv.sel["id"]})
                except Exception as e:  # noqa: BLE001
                    tui.ui.notify(str(e), severity="warning")
                cv.count = -1
                await cv.pull()
    tui.commands.register("agents.login", title="Agents: Sign In to Claude Code", run=login)

    async def send(text=None, session=None, **a):
        text = text or await tui.ui.prompt("Message to the session", "")
        if text:
            await tui.agent.send(text, session)
            return {"sent": True}
    tui.commands.register("agents.chat.send", title="Agents: Send to the Chat", description="args {text, session?}", run=send)
