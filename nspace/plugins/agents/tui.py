"""Agents in the terminal IDE: the project's agent sessions and the chosen one's chat (Ctrl+E, 2; Ctrl+E, 4 puts the
caret in the input). A box per part: the sessions on the left, the chat on the right, the agent's activity and the
input under it. Enter sends (no session: starts one, nspace runs it); Ctrl+O the session's visualizations (they play
in this terminal); Ctrl+N a new session; Ctrl+A the archived ones; Esc back. The mouse chooses a session, the wheel
scrolls the chat. While the screen is shown the chat is read again every 1.5 s, as the window's chat does.
"""
from __future__ import annotations

import datetime as dt
import os
import time

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from nspace.ide.tui_split import Splitter


def _when(t) -> str:
    try:
        return f"{dt.datetime.fromtimestamp(float(t)):%y-%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


def render_chat(msgs: list[dict]) -> Text:
    out = Text()
    for m in msgs:
        role, txt = m.get("role"), (m.get("text") or "").strip()
        if role == "user":
            out.append("▌You  ", style="bold #6c9ef8")
            out.append(_when(m.get("ts")) + "\n", style="dim")
            out.append(txt + "\n\n")
        elif role == "queued":
            out.append("▌You · waiting\n", style="italic #6c9ef8")
            out.append(txt + "\n\n", style="dim")
        elif role == "assistant":
            out.append("▌Agent  ", style="bold green")
            out.append(_when(m.get("ts")) + "\n", style="dim")
            out.append(txt + "\n\n")
        elif role == "tool":
            out.append(f"  ├ {txt or m.get('name') or 'tool'}\n", style="dim")
        elif role == "viz":
            out.append(f"  ▶ visualization {m.get('title') or m.get('id')}  (Ctrl+O plays it)\n", style="#b46cff")
        elif role == "walk":
            out.append("  ▶ a walk through the code:\n", style="#b46cff")
            for i, st in enumerate(m.get("steps") or []):
                out.append(f"  │ {i + 1}. {os.path.basename(st.get('file') or '')}:{st.get('line') or ''}  {st.get('say') or ''}\n", style="dim")
        elif role == "static":
            out.append(f"  ├ static analysis: {m.get('tool')}\n", style="dim")
        elif role == "note":
            out.append(f"  ─── {txt} ───\n", style="dim italic")
    return out


class AgentsScreen(Screen):
    BINDINGS = [Binding("escape", "back", show=False), Binding("tab", "focus_next", show=False),
                Binding("shift+tab", "focus_previous", show=False),
                Binding("ctrl+o", "files", "Visualizations", priority=True),
                Binding("ctrl+n", "new", "New session", priority=True),
                Binding("ctrl+a", "archived", "Archived", priority=True)]
    DEFAULT_CSS = """
    AgentsScreen { background: $background; }
    AgentsScreen #ag-main { height: 1fr; }
    AgentsScreen #ag-list { width: 40; border: round $primary; border-title-style: bold; border-title-color: $text; }
    AgentsScreen #ag-list:focus { border: heavy $accent; }
    AgentsScreen #ag-right { width: 1fr; }
    AgentsScreen #ag-chat { height: 1fr; border: round $primary; padding: 0 1; border-title-style: bold; border-title-color: $text; }
    AgentsScreen #ag-chat:focus { border: heavy $accent; }
    AgentsScreen #ag-act { height: auto; max-height: 6; border: round $panel-lighten-2; padding: 0 1; color: $text-muted; }
    AgentsScreen #ag-input { height: 3; border: round $primary; }
    AgentsScreen #ag-input:focus { border: heavy $accent; }
    AgentsScreen #ag-keys { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    """

    def __init__(self, tui, chat: bool = False, session: str | None = None, title: str | None = None):
        super().__init__()
        self.tui, self.focus_chat = tui, chat
        self.rows: list[dict] = []
        self.sel: dict | None = {"id": session, "title": title or session} if session else None
        self.archived = False
        self.count = -1

    def compose(self) -> ComposeResult:
        with Horizontal(id="ag-main"):
            yield OptionList(id="ag-list")
            yield Splitter("#ag-list", dock=False, min_size=16, initial=self.tui.storage.get("list"), on_change=self._list_size)
            with Vertical(id="ag-right"):
                yield VerticalScroll(Static("", id="ag-log"), id="ag-chat")
                yield Static("", id="ag-act")
                yield Input(placeholder="message to the agent (Enter: send; /skill args)", id="ag-input")
        yield Static("Enter/click choose · Tab list / chat / input · Ctrl+O visualizations · Ctrl+N new · Ctrl+A archived · Esc back",
                     id="ag-keys")

    def _list_size(self, n: int):
        self.tui.storage["list"] = n
        self.tui.save()

    async def on_mount(self):
        self.query_one("#ag-list").border_title = "Agent sessions"
        self.query_one("#ag-chat").can_focus = True
        self.tui.backend.on("changed", self._changed)
        await self.load()
        if not self.sel:
            sid = self.tui.storage.get("sel", {}).get(self.tui.project())
            self.sel = next((r for r in self.rows if r["id"] == sid), self.rows[0] if self.rows else None)
        await self.pull()
        (self.query_one("#ag-input") if self.focus_chat else self.query_one("#ag-list")).focus()
        self.set_interval(1.5, self.pull)      # the chat grows while the screen is shown (stops with it)

    def update_args(self, session: str | None = None, title: str | None = None, **_):
        if session:
            self.sel = {"id": session, "title": title or session}
            self.count = -1
            self.app.call_later(self.pull)

    def _changed(self, d):
        if self.is_attached and (d or {}).get("root") in (None, self.tui.project()):
            self.app.call_later(self.load)

    async def load(self):
        try:
            r = await self.tui.backend.call("sessions", {"root": self.tui.project(), "archived": self.archived})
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
        ol.border_title = "Archived sessions" if self.archived else "Agent sessions"
        ol.clear_options()
        ol.add_options([Option(Text.assemble(("  " * x["depth"] + ("└ " if x["depth"] else ""), "dim"),
                                             ("● " if x.get("active") else "○ ", "green" if x.get("active") else "dim"),
                                             (x["title"], "bold"), (f"\n  {_when(x.get('last_seen'))}", "dim"))) for x in flat])
        if self.sel:
            i = next((k for k, x in enumerate(flat) if x["id"] == self.sel["id"]), None)
            if i is not None:
                ol.highlighted = i

    @on(OptionList.OptionSelected, "#ag-list")
    async def chosen(self, ev):
        self.sel = self.rows[ev.option_index]
        self.tui.storage.setdefault("sel", {})[self.tui.project()] = self.sel["id"]
        self.tui.save()
        self.tui.core.set_agent_session(self.sel["id"])
        self.count = -1
        await self.pull()
        self.query_one("#ag-input").focus()

    async def pull(self):
        chat = self.query_one("#ag-chat")
        if not self.sel:
            chat.border_title = "Chat"
            self.query_one("#ag-log", Static).update("No agent sessions in this project. Write a message: nspace starts one.")
            return
        chat.border_title = self.sel.get("title") or self.sel["id"][:8]
        try:
            r = await self.tui.backend.call("chat", {"id": self.sel["id"]})
        except Exception as e:  # noqa: BLE001
            self.query_one("#ag-log", Static).update(str(e))
            return
        msgs = (r.get("messages") or []) + [{"role": "queued", "text": q["text"], "ts": q.get("ts")} for q in r.get("queued") or []]
        if len(msgs) != self.count:
            self.count = len(msgs)
            self.query_one("#ag-log", Static).update(render_chat(msgs))
            chat.scroll_end(animate=False)
        pr = r.get("progress") or {}
        act = Text()
        if pr.get("working"):
            act.append("◐ The agent is working", style="bold")
            if pr.get("started"):
                s = int(max(0, time.time() - pr["started"]))
                act.append(f"  {s // 60}:{s % 60:02d}", style="dim")
            for t in pr.get("running") or []:
                act.append(f"\n  ├ {t.get('name', t) if isinstance(t, dict) else t}", style="dim")
        elif msgs:
            act.append("○ The agent waits for you", style="dim")
        d = r.get("delivery")
        if d in ("restart", "none"):
            act.append("\n  delivery: restart — the session gets messages after a restart" if d == "restart"
                       else "\n  nothing of nspace runs in this session: messages wait", style="yellow")
        self.query_one("#ag-act", Static).update(act)

    @on(Input.Submitted, "#ag-input")
    async def send(self, ev):
        text = ev.value.strip()
        if not text:
            return
        try:
            if self.sel:
                await self.tui.backend.call("send", {"id": self.sel["id"], "text": text})
            else:
                r = await self.tui.backend.call("start", {"root": self.tui.project(), "text": text})
                self.sel = {"id": r["id"], "title": r.get("title") or r["id"][:8]}
                await self.load()
        except Exception as e:  # noqa: BLE001
            self.tui.ui.notify(str(e), severity="error")
            return
        ev.input.value = ""
        self.count = -1
        await self.pull()

    def action_back(self):
        self.tui.screens.hide()

    async def action_new(self):
        self.sel = None
        await self.pull()
        self.query_one("#ag-log", Static).update("A new session: write the first message (nspace runs it).")
        self.query_one("#ag-input").focus()

    async def action_archived(self):
        self.archived = not self.archived
        await self.load()

    async def action_files(self):
        if not self.sel:
            return
        try:
            r = await self.tui.backend.call("files", {"id": self.sel["id"]})
        except Exception as e:  # noqa: BLE001
            return self.tui.ui.notify(str(e), severity="error")
        rows = r.get("visualizations") or []

        async def src(q):
            return [v for v in rows if not q or q.lower() in f"{v.get('title')} {v['id']}".lower()]

        async def take(v):
            await self.tui.commands.run("visualizer.play", id=v["id"])
        self.tui.ui.pick("Visualizations of the session (play in this terminal; Q returns)", src,
                         lambda v, q: Text.assemble(("▶ " + (v.get("title") or v["id"]), "bold" if v.get("exists") else "dim"),
                                                    (f"  {v['id']}{'' if v.get('exists') else ' · not saved'}", "dim")), take)


def activate(tui):
    tui.screens.register("agents", title="Agents", key="2", create=lambda api, **a: AgentsScreen(api, **a))
    tui.screens.register("agents.chat", title="Chat", key="4", create=lambda api, **a: AgentsScreen(api, chat=True, **a))
    tui.commands.register("agents.show", title="Agents: Sessions", keys="Ctrl+E, 2", run=lambda **a: tui.screens.show("agents"))
    tui.commands.register("agents.chat.show", title="Agents: Chat", keys="Ctrl+E, 4", run=lambda **a: tui.screens.show("agents.chat"))
    tui.commands.register("agents.open", title="Agents: Open a Session", description="args {session, title?}",
                          run=lambda session=None, title=None, **a: tui.screens.show("agents.chat", session=session, title=title))

    async def send(text=None, session=None, **a):
        text = text or await tui.ui.prompt("Message to the session", "")
        if text:
            await tui.agent.send(text, session)
            return {"sent": True}
    tui.commands.register("agents.chat.send", title="Agents: Send to the Chat", description="args {text, session?}", run=send)
