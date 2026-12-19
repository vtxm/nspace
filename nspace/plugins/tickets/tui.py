"""Tickets in the terminal IDE: the board as a screen of its own (Ctrl+E, 5), drawn with box characters like the
window's: on the left Tickets and the quick filters, Needs attention (the queue, a card per item), Ticket candidates;
on the right the people on top (a click or P filters by person), the columns (statuses), a lane per person, a card
per ticket. The arrows move between the cards, Enter or a click opens the ticket's window: its fields, PRs, agent
sessions, description and buttons (message its agent, queue it, sub-status, the configured actions). The mouse works
everywhere: cards, filters, people, buttons; the wheel scrolls.
"""
from __future__ import annotations

import webbrowser

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Static

from nspace.ide.tui_split import Splitter

PRIO = {"critical": "bold red", "blocker": "bold red", "highest": "bold red", "high": "dark_orange", "medium": "yellow",
        "low": "green", "lowest": "green"}


def _style(color: str | None) -> str:
    """A configured color (a CSS name or #hex, as the window takes it) as a rich style."""
    if not color:
        return ""
    try:
        return Color.parse(color).hex
    except Exception:  # noqa: BLE001
        return ""



async def serial(w, fn):
    """fn once at a time for the widget w: called while it runs - one more run after it, however many calls."""
    if getattr(w, "_ns_running", False):
        w._ns_again = True
        return
    w._ns_running = True
    try:
        while True:
            w._ns_again = False
            if not w.is_attached:
                return
            await fn()
            if not w._ns_again:
                return
    finally:
        w._ns_running = False


class BoardX(HorizontalScroll, inherit_bindings=False, can_focus=False):
    """The board scrolled sideways: its arrows are the cards' (the card in focus brings the board along)."""

class Item(Static):
    """A line of the sidebar or a person on top: clickable, focusable."""
    can_focus = True

    def __init__(self, text, what, **kw):
        super().__init__(text, **kw)
        self.what = what

    BINDINGS = [Binding("enter", "take", show=False)]       # (a key_enter method was not always called)

    def on_click(self):
        self.screen.choose(self.what)

    def action_take(self):
        self.screen.choose(self.what)


class Card(Static):
    """A ticket on the board (or an item of the queue): a box with the key in its frame."""
    can_focus = True

    def __init__(self, t: dict, subs: dict, pos=None, queue: dict | None = None):
        self.t, self.pos, self.queue = t, pos, queue
        body = Text()
        if queue:
            body.append((queue.get("reason") or "") + "\n", style="bold")
            body.append(t.get("title") or queue.get("title") or "", style="dim")
        else:
            body.append(t.get("title") or t.get("summary") or "")
            line = Text()
            for f in t.get("fields") or []:
                v = str(f.get("value"))
                line.append(f" {v} ", style=f"reverse {_style(f.get('color')) or PRIO.get(v.lower(), '')}".strip())
                line.append(" ")
            s = subs.get(t.get("substatus") or "")
            if s:
                line.append(f"● {s.get('title') or s['id']}", style=_style(s.get("color")) or "magenta")
            if line.plain:
                body.append("\n")
                body.append_text(line)
        super().__init__(body, classes="card queued" if (t.get("queued") and not queue) else "card")
        self.border_title = Text(t.get("key") or "", style="bold")
        if t.get("queued") and not queue:
            self.border_subtitle = "⚑ attention"
        elif queue and queue.get("substatus_title"):
            self.border_subtitle = queue["substatus_title"]

    def on_click(self):
        self.focus()
        self.screen.open_ticket(self.t.get("key") or (self.queue or {}).get("ticket_key"))

    BINDINGS = [Binding("enter", "take", show=False)]

    def action_take(self):
        self.screen.open_ticket(self.t.get("key") or (self.queue or {}).get("ticket_key"))


class Board(Screen):
    BINDINGS = [Binding("escape", "back", "Back", show=False), Binding("f5,ctrl+r", "reload", "Reload", show=False),
                Binding("p", "person", "Person", show=False), Binding("ctrl+u", "queue", "Queue", show=False),
                Binding("m", "message", "Message", show=False), Binding("tab", "side", show=False, priority=True),
                Binding("left", "move(0,-1)", show=False), Binding("right", "move(0,1)", show=False),
                Binding("up", "move(-1,0)", show=False), Binding("down", "move(1,0)", show=False)]
    # Ctrl+Q, then: keys of this screen (they win over the IDE's own while it is shown)
    COLW = 30          # a column of a status: one fixed width (the window's 18em); more than fit - scrolled sideways
    DEFAULT_CSS = """
    Board { background: $background; }
    Board #split { height: 1fr; }
    Board #nav { height: auto; }
    Board #side { width: 36; border: round $primary; border-title-color: $text; border-title-style: bold; padding: 0 0; }
    Board #side Item { padding: 0 1; height: 1; }
    Board #side Item:hover { background: $boost; }
    /* two marks, never alike: .on is the section shown (a bar on the left), :focus where the keys are (the cursor) */
    Board #side Item.on { border-left: outer $primary; padding-left: 0; text-style: bold; }
    Board #side Item:focus { background: $primary; color: auto 100%; text-style: bold; }
    Board .sec { padding: 0 1; margin-top: 1; color: auto 75%; text-style: bold; border-top: solid $panel-lighten-2; height: 2; }
    Board #side VerticalScroll { height: 1fr; }
    Board #side .card { margin: 0 1; }
    Board #add { dock: bottom; height: 1; padding: 0 1; color: $accent; }
    Board #tk-main { width: 1fr; }
    Board #people { height: 1; padding: 0 1; }
    Board #people Item { width: auto; height: 1; margin-right: 1; padding: 0 1; background: $panel; }
    Board #people Item:hover { background: $boost; }
    Board #people Item.on { background: $primary 35%; color: auto 100%; text-style: bold; }
    Board #people Item:focus { background: $primary; color: auto 100%; }
    Board #board-x { height: 1fr; overflow-y: hidden; }
    Board #board-in { width: 100%; height: 1fr; }
    Board #cols { height: 3; }
    Board #cols Static { width: 30; height: 3; border: double $primary; content-align: center middle; text-style: bold; margin: 0 1 0 0; }
    Board #lanes { height: 1fr; }
    Board .lane { height: auto; border-top: heavy $primary-darken-1; border-title-align: left; border-title-style: bold;
                  border-title-color: $text; padding: 0 0 1 0; }
    Board .lane.me { border-top: heavy $accent; }
    Board .row { height: auto; }
    Board .col { width: 30; height: auto; margin: 0 1 0 0; }
    Board .listed .col { width: 1fr; }
    Board .card { height: auto; border: round $panel-lighten-3; padding: 0 1; margin: 0 0 0 0; }
    Board .card.queued { border: round $warning; }
    Board .card:hover { border: round $primary-lighten-1; }
    Board .card:focus { border: heavy $primary; background: $primary 15%; }
    Board #empty { padding: 1 2; color: auto 75%; }
    Board #lanes .cand { height: 1; padding: 0 1; }
    Board #lanes .cand:hover { background: $boost; }
    Board #lanes .cand:focus { background: $primary; color: auto 100%; }
    Board #side .none { padding: 0 2; height: 1; }
    Board #keys { dock: bottom; height: 1; background: $panel; color: auto 75%; padding: 0 1; }
    """

    def __init__(self, tui, key: str | None = None):
        super().__init__()
        self.tui, self.open_key = tui, key
        st = tui.storage
        self.filter, self.person = st.get("filter"), st.get("person")
        self.section = "board"                 # or "cands": the ticket candidates in place of the board, as in the window
        self.b: dict = {}
        self.grid: list[list[list[Card]]] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="split"):
            with Vertical(id="side") as side:
                side.border_title = "Tickets"
                yield Vertical(id="nav")
                yield VerticalScroll(id="sidelist")
                yield Item("＋ Queue a ticket…", "queue_new", id="add")
            yield Splitter("#side", dock=False, min_size=20, initial=self.tui.storage.get("side"), on_change=self._side_size)
            with Vertical(id="tk-main"):
                yield Horizontal(id="people")
                # the titles and the lanes in one sideways scroll: the columns keep their width, the titles stay above
                with BoardX(id="board-x"):
                    with Vertical(id="board-in"):
                        yield Horizontal(id="cols")
                        yield VerticalScroll(id="lanes")
        yield Static("↑↓←→ cards · Enter/click open · W menu · Q queue · P person · M message · Ctrl+U queue a ticket · F5 · Esc back",
                         id="keys")

    def _side_size(self, n: int):
        self.tui.storage["side"] = n
        self.tui.save()

    async def on_mount(self):
        self.tui.backend.on("*", self._changed)
        await self.action_reload()
        if self.open_key:
            self.open_ticket(self.open_key)

    def update_args(self, key: str | None = None, **_):
        if key:
            self.open_ticket(key)

    def _changed(self, data, topic=None):
        if not self.is_attached:
            return
        if self.app.screen is self:
            self.app.call_later(self.action_reload)
        else:                                  # a ticket's window over it, or the IDE shown: once it is back
            self._stale = True

    def on_screen_resume(self):
        if getattr(self, "_stale", False):
            self._stale = False
            self.app.call_later(self.action_reload)

    # ---------------------------------------------------------------- drawing
    async def action_reload(self):
        """Once at a time: the reloads asked for while one runs (an event of the service each) are one more after
        it - not two drawings mixed (the same rows twice, two #empty: DuplicateIds), not one per event."""
        await serial(self, self._reload)

    async def _reload(self):
        args = {k: v for k, v in (("filter", self.filter), ("person", self.person)) if v}
        try:
            self.b = b = await self.tui.backend.call("board", args)
        except Exception as e:  # noqa: BLE001
            await self.query_one("#lanes").remove_children()
            await self.query_one("#lanes").mount(Static(f"Tickets: {e}", id="empty"))
            return
        subs = {s["id"]: s for s in b.get("substatuses") or []}
        focused = getattr(self.focused, "t", {}).get("key") if isinstance(self.focused, Card) else None

        nav = self.query_one("#nav")
        await nav.remove_children()
        board = self.section == "board"
        cands = b.get("candidates") or []
        f = next((x for x in b.get("filters") or [] if x["id"] == self.filter), None)
        items = [Item(Text("▦ Tickets", style="bold"), "all", classes="on" if board and not f else ""),
                 Item(Text.assemble("⚲ Quick filters", ("  ›", "dim")), "filters", classes="on" if board and f else "")]
        if f:
            items.append(Item(Text.assemble(("    " + ("☰ " if f.get("view") == "list" else "") + (f.get("title") or f["id"]), "#6c9ef8"),
                                            ("  ✕", "dim")), "filter:"))
        items.append(Item(Text.assemble("✧ Ticket candidates  ", (f" {len(cands)} ", "reverse bold")) if cands
                          else Text("✧ Ticket candidates"), "cands", classes="on" if not board else ""))
        await nav.mount_all(items)

        side = self.query_one("#sidelist")
        await side.remove_children()
        q = b.get("queue") or []
        sec = [Static(Text.assemble("NEEDS ATTENTION  ", (f" {len(q)} ", "reverse bold" if q else "dim")), classes="sec")]
        sec += [Card({"key": x.get("ticket_key"), "title": x.get("title")}, subs, queue=x) for x in q]
        if not q:
            sec.append(Static(Text("Nothing needs your reaction", style="dim"), classes="none"))
        await side.mount_all(sec)

        people = self.query_one("#people")
        await people.remove_children()
        ps = [Item(Text.assemble(("Everyone", "bold")), "person:", classes="on" if not self.person else "")]
        ps += [Item(Text.assemble((p["name"] + (" (me)" if p.get("me") else ""), ""), (f" {p['count']}", "dim")), f"person:{p['id']}",
                    classes="on" if self.person == p["id"] else "") for p in b.get("people") or []]
        await people.mount_all(ps)

        cols = b.get("columns") or []
        listed = b.get("view") == "list"
        head = self.query_one("#cols")
        await head.remove_children()
        head.display = not listed
        await head.mount_all([Static(c["title"]) for c in cols])

        lanes = self.query_one("#lanes")
        await lanes.remove_children()
        inner = self.query_one("#board-in")
        wide = board and not listed and cols
        # fixed columns: as wide as they all are (+ the lanes' scrollbar); a list, the candidates: the width shown
        inner.styles.width = len(cols) * (self.COLW + 1) + 2 if wide else "100%"
        inner.set_class(not wide, "listed")
        self.grid = []
        people.display = board
        if not board:                          # the ticket candidates: what plugins suggest a ticket for
            head.display = False
            if not cands:
                await lanes.mount(Static("No ticket candidates. Plugins put here what may deserve a ticket: an alert, a red "
                                         "nightly build, a message in a chat (tickets_candidate_add).", id="empty"))
                return
            await lanes.mount_all([Item(Text.assemble(("✧ ", "#0ea5e9"), (c.get("title") or "", "bold"),
                                                      ("  " + " · ".join(x for x in (c.get("source") and f"from {c['source']}", c.get("project")) if x), "dim")),
                                        f"cand:{c['id']}", classes="cand") for c in cands])
            first = lanes.query(Item)
            if first and not isinstance(self.focused, Item):
                first.first().focus()
            return
        if listed:
            lanes_data = [{"name": next((f.get("title") for f in b.get("filters") or [] if f["id"] == self.filter), "List"),
                           "me": True, "tickets": b.get("list") or []}]
            cols = [{"id": None}]
        else:
            lanes_data = b.get("lanes") or []
        if not lanes_data or not any(ln["tickets"] for ln in lanes_data):
            await lanes.mount(Static("No tickets here. The agent fills the board (tickets_* tools); a filter or a person "
                                     "may hide them.", id="empty"))
            return
        for li, ln in enumerate(lanes_data):
            lane = Vertical(classes="lane me" if ln.get("me") else "lane")
            lane.border_title = f" {ln['name']} · {len(ln['tickets'])} "
            row = Horizontal(classes="row")
            g = []
            columns = []
            for ci, c in enumerate(cols):
                ts = [t for t in ln["tickets"] if listed or t.get("column") == c["id"]]
                cards = [Card(t, subs, (li, ci, i)) for i, t in enumerate(ts)]
                g.append(cards)
                columns.append(Vertical(*cards, classes="col"))
            self.grid.append(g)
            await lanes.mount(lane)
            await lane.mount(row)
            await row.mount_all(columns)
        again = next((c for lane in self.grid for col in lane for c in col if c.t.get("key") == focused), None)
        first = again or next((c for lane in self.grid for col in lane for c in col), None)
        if first and (again or not isinstance(self.focused, Item)):
            first.focus()

    # ---------------------------------------------------------------- choosing
    def choose(self, what: str):
        kind, _, v = what.partition(":")
        if kind == "all":
            self.section, self.filter = "board", None
            self.tui.storage["filter"] = None
        elif kind == "cands":
            self.section = "cands"
        elif kind == "filters":
            return self.pick_filter()
        elif kind == "filter":
            self.section = "board"
            self.filter = v or None
            self.tui.storage["filter"] = self.filter
        elif kind == "person":
            self.person = v or None
            self.tui.storage["person"] = self.person
        elif kind == "cand":
            return self.app.call_later(self.open_candidate, int(v))
        elif kind == "queue_new":
            return self.app.plugins.fire(self.queue_new)          # a worker: the prompt gets its keys (Esc)
        self.tui.save()
        self.app.call_later(self.action_reload)

    def pick_filter(self):
        fs = self.b.get("filters") or []

        async def src(q):
            return [f for f in fs if not q or q.lower() in (f.get("title") or f["id"]).lower()]
        self.tui.ui.pick("Quick filters", src,
                         lambda f, q: Text.assemble(("☰ " if f.get("view") == "list" else "⚲ ", "dim"), (f.get("title") or f["id"], "bold"),
                                                    (f"  {f.get('tracker') or ''} {f.get('query') or ''}".rstrip(), "dim")),
                         lambda f: self.choose(f"filter:{f['id']}"))

    def ns_context(self) -> dict:
        """For the agent, while the user speaks: what of the board they look at (the window's nsContext)."""
        f = self.focused
        c = {"panel": "Tickets", "filter": self.filter, "person": self.person, "section": self.section,
             "queue": [f"{q.get('ticket_key')}: {q.get('reason')}" for q in (self.b.get("queue") or [])][:20]}
        if isinstance(f, Card):
            c["ticket"] = f.t.get("key")
            c["ticket_title"] = f.t.get("title")
        elif isinstance(f, Item):
            c["item"] = f.what
        return c

    def _side(self) -> list:
        return [w for w in self.query("#nav Item, #sidelist Card, #sidelist Item, #add") if w.display]

    def on_key(self, e):
        """W: the main menu, Q: the queue - right on the board too, as after Ctrl+Q; in any layout (Ц, Й), not while
        typing in a field."""
        from textual.widgets import Input, TextArea
        from nspace.ide.tui_keys import latin
        if isinstance(self.focused, (Input, TextArea)) or e.key.startswith(("ctrl+", "alt+", "shift+")):
            return
        k = latin(e.character or "").lower()
        if k in ("w", "q"):
            e.stop()
            e.prevent_default()
            self.action_side_nav() if k == "w" else self.action_side_queue()

    def action_side_nav(self):
        on = self.query("#nav Item.on")
        (on.first() if on else self.query_one("#nav Item")).focus()

    def action_side_queue(self):
        q = self.query("#sidelist Card")
        (q.first() if q else self.query_one("#add")).focus()
        self.focused.scroll_visible()

    def action_move(self, dl: int, dc: int):
        f = self.focused
        side = self._side()
        if f in side and dl:                          # the left side: up and down along its lines
            k = side.index(f) + dl
            if 0 <= k < len(side):
                side[k].focus()
                side[k].scroll_visible()
            return
        if f in side and dc < 0:
            return
        if not isinstance(f, Card) or f.pos is None:
            first = next((c for lane in self.grid for col in lane for c in col), None)
            return first and first.focus()
        li, ci, i = f.pos
        g = self.grid
        if dc:
            c = ci + dc
            while 0 <= c < len(g[li]):
                if g[li][c]:
                    g[li][c][min(i, len(g[li][c]) - 1)].focus()
                    break
                c += dc
        else:
            if 0 <= i + dl < len(g[li][ci]):
                g[li][ci][i + dl].focus()
            else:
                lj = li + dl
                while 0 <= lj < len(g):
                    order = sorted(range(len(g[lj])), key=lambda c: abs(c - ci))
                    c = next((c for c in order if g[lj][c]), None)
                    if c is not None:
                        g[lj][c][0 if dl > 0 else -1].focus()
                        break
                    lj += dl
        if isinstance(self.focused, Card):
            self.focused.scroll_visible()

    def action_side(self):
        if isinstance(self.focused, Item) or (isinstance(self.focused, Card) and self.focused.pos is None):
            self.action_move(0, 0)
        else:
            on = self.query("#nav Item.on")
            (on.first() if on else self.query_one("#nav Item")).focus()

    def action_person(self):
        ids = [None] + [p["id"] for p in self.b.get("people") or []]
        k = ids.index(self.person) if self.person in ids else 0
        self.choose(f"person:{ids[(k + 1) % len(ids)] or ''}")

    def action_back(self):
        self.tui.screens.hide()

    def _key(self) -> str | None:
        f = self.focused
        return (f.t.get("key") or (f.queue or {}).get("ticket_key")) if isinstance(f, Card) else None

    async def action_queue(self):
        key = self._key()
        if key:
            reason = await self.tui.ui.prompt(f"Queue {key} for attention: why?", "")
            if reason is not None:
                await self.tui.backend.call("queue_add", {"key": key, "reason": reason or "queued by you"})
                await self.action_reload()

    async def queue_new(self):
        key = await self.tui.ui.prompt("Queue a ticket: its key", "")
        if key:
            await self.tui.backend.call("queue_add", {"key": key.strip(), "reason": "queued by you"})
            await self.action_reload()

    async def action_message(self):
        key = self._key()
        if key:
            await message(self.tui, key)

    def open_ticket(self, key: str | None):
        if key:
            self.app.push_screen(TicketWindow(self.tui, key), lambda changed: changed and self.app.call_later(self.action_reload))

    async def open_candidate(self, cid: int):
        self.app.push_screen(CandidateWindow(self.tui, cid), lambda changed: changed and self.app.call_later(self.action_reload))


async def message(tui, key: str):
    text = await tui.ui.prompt(f"Message to the agent of {key}", "")
    if not text:
        return
    r = await tui.backend.call("send", {"key": key, "text": text})
    if r.get("sent") or r.get("id"):
        tui.ui.notify(f"sent to the agent of {key}")
    else:
        tui.ui.notify(f"{key} has no agent session: {r.get('error') or 'link one first'}", severity="warning")


REMOVE_TEXT = ("Remove the ticket candidate \"{title}\"?\n\n"
               "It leaves the list; its plugin does not bring it back when it finds the same again.")


class CandidateWindow(ModalScreen):
    """A ticket candidate, as the window's: where it came from, what happened, Ask the agent to investigate, the buttons
    of the plugin that found it, Remove… (asked first), Close."""
    BINDINGS = [Binding("escape", "close", show=False)]
    DEFAULT_CSS = """
    CandidateWindow { align: center middle; background: $background 50%; }
    CandidateWindow > Vertical { width: 92%; max-width: 130; height: auto; max-height: 90%; border: double $accent;
                                 background: $panel; border-title-style: bold; border-title-color: $text;
                                 border-subtitle-color: auto 75%; }
    CandidateWindow #cd-head { padding: 0 1; height: auto; color: auto 75%; }
    CandidateWindow #cd-body { height: auto; max-height: 60vh; padding: 0 1; border-top: solid $panel-lighten-2; }
    CandidateWindow #cd-btns { height: auto; padding: 0 1; border-top: solid $panel-lighten-2; }
    CandidateWindow #cd-btns .grow { width: 1fr; height: 1; }
    CandidateWindow Button { margin: 0 1 0 0; min-width: 6; }
    """

    def __init__(self, tui, cid: int):
        super().__init__()
        self.tui, self.cid = tui, cid
        self.c: dict = {}
        self.changed = False

    def compose(self) -> ComposeResult:
        with Vertical() as v:
            v.border_title = " Candidate "
            v.border_subtitle = " Esc close "
            yield Static("…", id="cd-head")
            yield VerticalScroll(Static("", id="cd-desc"), id="cd-body")
            yield Horizontal(id="cd-btns")

    async def on_mount(self):
        try:
            c = self.c = await self.tui.backend.call("candidate", {"id": self.cid})
        except Exception as e:  # noqa: BLE001
            self.query_one("#cd-head", Static).update(str(e))
            return
        self.query_one(Vertical).border_title = f" Candidate: {c.get('title') or ''} "
        meta = [c.get("source") and f"from {c['source']}", c.get("project") and f"project {c['project']}", c.get("url"),
                c.get("status") != "open" and f"{c.get('status')}{' → ' + c['ticket_key'] if c.get('ticket_key') else ''}"]
        self.query_one("#cd-head", Static).update(Text(" · ".join(x for x in meta if x)))
        self.query_one("#cd-desc", Static).update(Markdown(c.get("body") or "_No details_"))
        bs = [Button("Ask the agent to investigate", id="cd-investigate", variant="primary", compact=True)]
        bs += [Button(a.get("title") or "…", id=f"cd-ca-{i}", compact=True) for i, a in enumerate(c.get("actions") or [])]
        bs.append(Button("Remove…", id="cd-remove", variant="error", compact=True) if c.get("status") == "open"
                  else Button("Back to the list", id="cd-reopen", compact=True))
        bs += [Static("", classes="grow"), Button("Close", id="cd-close", compact=True)]
        await self.query_one("#cd-btns").mount_all(bs)
        self.query_one("#cd-close").focus()

    def action_close(self):
        self.dismiss(self.changed)

    async def _status(self, status: str):
        await self.tui.backend.call("candidate_set", {"id": self.cid, "status": status})
        self.changed = True
        self.dismiss(True)

    async def _remove(self):
        if await self.tui.ui.confirm(REMOVE_TEXT.format(title=self.c.get("title")), "Remove", "Keep"):
            await self._status("dismissed")

    @on(Button.Pressed)
    async def pressed(self, ev):
        bid, c = ev.button.id or "", self.c
        try:
            if bid == "cd-close":
                return self.action_close()
            if bid == "cd-remove":                  # asked in a worker: this window's loop stays free (Esc, the mouse)
                return self.app.plugins.fire(self._remove)
            elif bid == "cd-reopen":
                await self._status("open")
            elif bid == "cd-investigate":
                text = (f"Investigate a ticket candidate (#{c['id']}{', from ' + c['source'] if c.get('source') else ''}): "
                        f"{c.get('title')}{chr(10) + c['url'] if c.get('url') else ''}"
                        f"{chr(10) * 2 + c['body'] if c.get('body') else ''}")
                await self.tui.agent.send(text)
                self.tui.ui.notify("Sent to the agent")
            elif bid.startswith("cd-ca-"):
                r = await self.tui.backend.call("candidate_action", {"id": self.cid, "index": int(bid.rsplit("-", 1)[1])})
                if r.get("kind") == "agent":
                    await self.tui.agent.send(r.get("text") or "")
                    self.tui.ui.notify("Sent to the agent")
                elif r.get("kind") == "url" and r.get("url"):
                    webbrowser.open(r["url"])
                elif r.get("kind") == "command":
                    await self.tui.commands.run(r["command"], **(r.get("args") or {}))
                else:
                    self.tui.ui.notify("Done")
                self.changed = True
        except Exception as e:  # noqa: BLE001
            self.tui.ui.notify(str(e), severity="warning")


class TicketWindow(ModalScreen):
    """A ticket: double frame, the fields, sub-status, PRs, sessions, history, description, the buttons."""
    BINDINGS = [Binding("escape", "close", show=False), Binding("m", "message", show=False), Binding("s", "substatus", show=False)]
    DEFAULT_CSS = """
    TicketWindow { align: center middle; background: $background 50%; }
    TicketWindow > Vertical { width: 92%; max-width: 130; height: auto; max-height: 90%; border: double $accent; background: $panel;
                              border-title-style: bold; border-title-color: $text; border-subtitle-color: auto 75%; }
    TicketWindow #head { padding: 0 1; height: auto; }
    TicketWindow #body { height: auto; max-height: 60vh; padding: 0 1; border-top: solid $panel-lighten-2; }
    TicketWindow #btns { height: auto; padding: 0 1; border-top: solid $panel-lighten-2; }
    TicketWindow Button { margin: 0 1 0 0; min-width: 6; }
    """

    def __init__(self, tui, key: str):
        super().__init__()
        self.tui, self.key = tui, key
        self.t: dict = {}
        self.changed = False

    def compose(self) -> ComposeResult:
        with Vertical() as v:
            v.border_title = f" {self.key} "
            v.border_subtitle = " Esc close · M message · S sub-status "
            yield Static("…", id="head")
            yield VerticalScroll(Static("", id="desc"), id="body")
            yield Horizontal(id="btns")

    async def on_mount(self):
        await self.load()

    async def load(self):
        await serial(self, self._load)                       # once at a time (Board.action_reload)

    async def _load(self):
        try:
            t = self.t = await self.tui.backend.call("ticket", {"key": self.key})
        except Exception as e:  # noqa: BLE001
            self.query_one("#head", Static).update(str(e))
            return
        subs = {s["id"]: s for s in t.get("substatuses") or []}
        h = Text()
        h.append((t.get("title") or t.get("summary") or "") + "\n", style="bold")
        h.append(f"{t.get('status') or '—'}", style="reverse")
        h.append(f"  {t.get('assignee_name') or 'unassigned'}", style="")
        s = subs.get(t.get("substatus") or "")
        if s:
            h.append(f"   ● {s.get('title') or s['id']}", style=_style(s.get("color")) or "magenta")
        for f in t.get("fields") or []:
            h.append(f"   {f['title']}: ", style="dim")
            h.append(str(f.get("value")), style=_style(f.get("color")) or PRIO.get(str(f.get("value")).lower(), ""))
        for q in t.get("queue") or []:
            h.append(f"\n⚑ {q.get('reason') or ''}", style="bold yellow")
        self.query_one("#head", Static).update(h)

        md = []
        if t.get("prs"):
            md += ["**PULL REQUESTS**", ""]
            md += [f"- **{p.get('id')}** {p.get('title') or ''} — {p.get('state') or ''}, CI {p.get('ci_state') or '—'}"
                   f", review {p.get('review_state') or '—'}" for p in t["prs"]]
        if t.get("sessions"):
            md += ["", "**AGENT SESSIONS**", ""]
            md += [f"- {'● ' if x.get('active') else '○ '}**{x['name']}** {x.get('branch') or ''}" for x in t["sessions"]]
        if t.get("autofix"):                        # the subscription: where it sends, what the collectors sent
            sess = next((x for x in t.get("sessions") or [] if x["id"] == t.get("autofix_session")), None)
            to = sess["name"] if sess else (f"the latest linked session ({t['sessions'][0]['name']})" if t.get("sessions")
                                            else "no session: the events go to Needs attention")
            md += ["", "**AUTO-FIX**", "", f"On: what the collectors find goes to **{to}**.", ""]
            st = {"delivered": "sent to the session", "no_session": "no session: in Needs attention"}
            md += [f"- {x.get('kind')}: {x.get('title') or ''} _({'from ' + x['source'] + ' · ' if x.get('source') else ''}"
                   f"{st.get(x.get('status'), x.get('status'))})_" for x in t.get("autofix_log") or []] \
                or ["_No events yet: the collectors send them as they find something._"]
        if t.get("description"):
            md += ["", "**DESCRIPTION**", "", t["description"]]
        if t.get("history"):
            md += ["", "**SUB-STATUS HISTORY**", ""]
            md += [f"- {h_.get('event')}: {h_.get('from_sub') or '—'} → {h_.get('to_sub') or '—'} {h_.get('note') or ''}"
                   for h_ in t["history"][:10]]
        self.query_one("#desc", Static).update(Markdown("\n".join(md) or "_No description._"))

        btns = self.query_one("#btns")
        await btns.remove_children()
        bs = [Button("Message its agent", id="b-message", variant="primary", compact=True),
              Button("Sub-status…", id="b-substatus", compact=True)]
        if t.get("queue"):
            bs.append(Button("Seen", id="b-seen", variant="success", compact=True))
        else:
            bs.append(Button("Queue", id="b-queue", compact=True))
        bs.append(Button(f"Auto-fix: {'on' if t.get('autofix') else 'off'}", id="b-autofix", compact=True,
                         variant="warning" if t.get("autofix") else "default"))
        if t.get("autofix") and t.get("sessions"):
            bs.append(Button("Sends to…", id="b-afsess", compact=True))
        for i, a in enumerate(t.get("actions") or []):
            b = Button(a["title"], id=f"b-act-{i}", compact=True, variant="warning" if a.get("kind") == "agent" else "default")
            bs.append(b)
        for i, x in enumerate(t.get("sessions") or []):
            bs.append(Button(f"{x['name'][:24]}: nspace", id=f"b-chat-{i}", compact=True))
            if x.get("url"):
                bs.append(Button("Claude Code ↗", id=f"b-ext-{i}", compact=True))
        bs.append(Button("Close", id="b-close", variant="error", compact=True))
        await btns.mount_all(bs)

    async def _queue(self):
        reason = await self.tui.ui.prompt(f"Queue {self.key}: why?", "")
        if reason is not None:
            await self.tui.backend.call("queue_add", {"key": self.key, "reason": reason or "queued by you"})
            self.changed = True
            await self.load()

    @on(Button.Pressed)
    async def pressed(self, ev):
        bid = ev.button.id or ""
        if bid == "b-close":
            return self.action_close()
        if bid == "b-message":                   # it asks (a prompt): in a worker, this window's loop stays free
            return self.app.plugins.fire(self.action_message)
        if bid == "b-substatus":
            return await self.action_substatus()
        if bid == "b-queue":
            return self.app.plugins.fire(self._queue)
        elif bid == "b-seen":
            await self.tui.backend.call("queue_seen", {"key": self.key})
        elif bid.startswith("b-chat-"):
            x = self.t["sessions"][int(bid.rsplit("-", 1)[1])]
            self.dismiss(self.changed)
            try:
                await self.tui.commands.run("agents.open", session=x["id"], title=x["name"])
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="warning")
            return
        elif bid == "b-autofix":
            await self.tui.backend.call("set_state", {"key": self.key, "autofix": not self.t.get("autofix")})
            self.changed = True
            await self.load()
            return
        elif bid == "b-afsess":                                       # the session auto-fix sends to
            rows = [{"id": None, "name": "the latest linked session"}] + list(self.t.get("sessions") or [])

            async def src(q):
                return [r for r in rows if not q or q.lower() in r["name"].lower()]

            async def take(r):
                await self.tui.backend.call("set_state", {"key": self.key, "autofix_session": r["id"]})
                self.changed = True
                await self.load()
            self.tui.ui.pick("Auto-fix sends to", src, lambda r, q: Text(("● " if r["id"] == self.t.get("autofix_session") else "  ")
                                                                          + r["name"]), take)
            return
        elif bid.startswith("b-ext-"):                                 # the session in Claude Code (the desktop app)
            x = self.t["sessions"][int(bid.rsplit("-", 1)[1])]
            try:
                r = await self.tui.backend.call("open_session", {"id": x["id"]})
                if not r.get("opened"):
                    self.tui.ui.notify(f"Could not open {r.get('url') or 'the session'}", severity="warning")
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="warning")
            return
        elif bid.startswith("b-act-"):
            a = self.t["actions"][int(bid.rsplit("-", 1)[1])]
            r = await self.tui.backend.call("run_action", {"key": self.key, "id": a["id"]})
            if r.get("kind") == "url" and r.get("url"):
                webbrowser.open(r["url"])
            elif r.get("kind") == "command" and r.get("command"):
                try:
                    await self.tui.commands.run(r["command"], **(r.get("args") or {}))
                except Exception as e:  # noqa: BLE001
                    self.tui.ui.notify(f"{r['command']}: {e}", severity="warning")
            else:
                self.tui.ui.notify(f"{a['title']}: done")
        self.changed = True
        await self.load()

    async def action_message(self):
        await message(self.tui, self.key)

    async def action_substatus(self):
        subs = self.t.get("substatuses") or []
        rows = [{"id": None, "title": "— none —"}] + subs

        async def src(q):
            return [s for s in rows if not q or q.lower() in (s.get("title") or s["id"] or "").lower()]

        async def take(s):
            note = await self.tui.ui.prompt(f"{self.key}: {s.get('title')} — a note (optional)", "")
            await self.tui.backend.call("set_state", {"key": self.key, "substatus": s["id"], "note": note or ""})
            self.changed = True
            await self.load()
        self.tui.ui.pick(f"Sub-status of {self.key}", src,
                         lambda s, q: Text("● " + (s.get("title") or s["id"] or ""), style=_style(s.get("color"))), take)

    def action_close(self):
        self.dismiss(self.changed)


def activate(tui):
    tui.screens.register("tickets", title="Tickets", key="5", create=lambda api, **a: Board(api, a.get("key")))
    tui.commands.register("tickets.toggle", title="Tickets: Board", panel=None, keys="Ctrl+E, 5",
                          run=lambda **a: tui.host.toggle_screen("tickets"))
    tui.commands.register("tickets.open", title="Tickets: Open a Ticket", description="args {key}",
                          run=lambda key=None, **a: tui.screens.show("tickets", key=key))

    async def queue(key=None, reason=None, **a):
        key = key or await tui.ui.prompt("Queue a ticket: its key", "")
        if key:
            await tui.backend.call("queue_add", {"key": key, "reason": reason or "queued by you"})
            tui.ui.notify(f"{key}: in Needs attention")
    tui.commands.register("tickets.queue", title="Tickets: Queue a Ticket", run=queue)
