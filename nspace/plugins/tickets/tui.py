"""Tickets in the terminal IDE: the board as a screen of its own (Ctrl+E, 6), drawn with box characters like the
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


CI_STYLE = {"failed": "bold #ef4444", "running": "bold #f59e0b", "passed": "bold #22c55e"}
CI_MARK = {"failed": "✕", "running": "◷", "passed": "✓"}


def ci_text(ci: dict) -> Text:
    """The CI of a ticket's pull requests (failed / running / passed; another word: dim), as the window's tag."""
    return Text(f"{CI_MARK.get(ci.get('kind'), '●')} CI {ci.get('state')}", style=CI_STYLE.get(ci.get("kind"), "dim"))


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

class Lanes(VerticalScroll, inherit_bindings=False, can_focus=False):
    """The lanes scrolled up and down: not a stop of the focus and no arrows of its own - a click on the space between
    the cards left the arrows scrolling it instead of going from card to card. PgUp / PgDn scroll it (the board's)."""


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
            # the ticket's title on top, bright; below it, paler, why it is here (the window's)
            body.append((t.get("title") or queue.get("title") or "") + "\n", style="bold")
            body.append(queue.get("reason") or "", style="dim")
            if (queue.get("count") or 1) > 1:              # the board shows a ticket once; its reasons are the window's
                n = queue["count"] - 1
                body.append(f"\n+ {n} more reason{'s' if n > 1 else ''}: in the ticket", style="italic dim")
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
            if t.get("ci"):                                   # the CI of its pull requests, as the window's tag
                if line.plain:
                    line.append(" ")
                line.append_text(ci_text(t["ci"]))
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

    def on_focus(self):
        if self.pos is not None:
            self.screen._last_card = self

    BINDINGS = [Binding("enter", "take", show=False)]

    def action_take(self):
        self.screen.open_ticket(self.t.get("key") or (self.queue or {}).get("ticket_key"))


class Board(Screen):
    BINDINGS = [Binding("escape", "back", "Back", show=False), Binding("f5,ctrl+r", "reload", "Reload", show=False),
                Binding("p", "person", "Person", show=False), Binding("ctrl+u", "queue", "Queue", show=False),
                Binding("m", "message", "Message", show=False), Binding("g", "group_by", "Group by", show=False),
                Binding("tab", "side", show=False, priority=True),
                Binding("left", "move(0,-1)", show=False), Binding("right", "move(0,1)", show=False),
                Binding("up", "move(-1,0)", show=False), Binding("down", "move(1,0)", show=False),
                Binding("pageup", "page(-1)", show=False), Binding("pagedown", "page(1)", show=False)]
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
    Board .lane.group { margin-top: 1; border-top: heavy $secondary; }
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
                        yield Lanes(id="lanes")
        yield Static("↑↓←→ cards · PgUp/PgDn scroll · Enter/click open · W menu · Q queue · P person · M message · G group by (a filter) · "
                     "Ctrl+U queue a ticket · F5 · Esc back",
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
                 # the filter shown is named on its line (the line of its own under it, a click on which took it away
                 # and held one filter, is gone); Tickets: no filter
                 Item(Text.assemble("⚲ Quick filters", (f": {f.get('title') or f['id']}" if f else "", "#6c9ef8"),
                                    ("  ›", "dim")), "filters", classes="on" if board and f else "")]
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
        if listed and b.get("groups"):               # the filter's groups: each under its name, a gap between
            lanes_data = [{"name": g["title"], "group": True, "tickets": g["tickets"]} for g in b["groups"]]
            cols = [{"id": None}]
        elif listed:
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
            lane = Vertical(classes="lane group" if ln.get("group") else "lane me" if ln.get("me") else "lane")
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
        """The quick filters (the window's flyout): one to show, + Add a filter…, Remove a filter… (asked first)."""
        fs = self.b.get("filters") or []
        extra = [{"id": "+new", "title": "＋ Add a filter…"}] + ([{"id": "+remove", "title": "Remove a filter…"}] if fs else [])

        async def src(q):
            return [f for f in fs if not q or q.lower() in (f.get("title") or f["id"]).lower()] + extra

        def render(f, q):
            if f["id"].startswith("+"):
                return Text(f["title"], style="#6c9ef8")
            return Text.assemble(("☰ " if f.get("view") == "list" else "⚲ ", "dim"), (f.get("title") or f["id"], "bold"),
                                 (f"  {f.get('tracker') or ''} {f.get('query') or ''}".rstrip(), "dim"),
                                 (f"  by {f['group_by']}" if f.get("group_by") else "", "dim"))

        def take(f):
            if f["id"] == "+new":
                self.app.push_screen(FilterWindow(self.tui), lambda fid: fid and self.choose(f"filter:{fid}"))
            elif f["id"] == "+remove":
                self.remove_filter()
            else:
                self.choose(f"filter:{f['id']}")
        self.tui.ui.pick("Quick filters", src, render, take)

    def remove_filter(self):
        fs = self.b.get("filters") or []

        async def src(q):
            return [f for f in fs if not q or q.lower() in (f.get("title") or f["id"]).lower()]

        async def take(f):
            if await self.tui.ui.confirm(f'Remove the filter "{f.get("title") or f["id"]}"?', "Remove", "Keep"):
                await self.tui.backend.call("config_delete", {"table": "filters", "id": f["id"]})
                if self.filter == f["id"]:
                    self.choose("all")
                else:
                    await self.action_reload()
        self.tui.ui.pick("Remove a quick filter", src, lambda f, q: Text(f.get("title") or f["id"]), take)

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
            # the focus on nothing of the board (a click between the cards): back to the card it left, else the first
            last = getattr(self, "_last_card", None)
            first = last if last is not None and last.is_attached else next((c for lane in self.grid for col in lane for c in col), None)
            if first:
                first.focus()
                first.scroll_visible()
            return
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

    def action_page(self, d: int):
        """PgUp / PgDn: the lanes a screen up or down; the arrows stay the cards'."""
        lanes = self.query_one("#lanes")
        lanes.scroll_to(y=max(0, lanes.scroll_y + d * max(1, lanes.size.height - 2)), animate=False)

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

    def action_queue(self):
        key = self._key()
        if not key:
            return

        async def ask():                    # a worker: a prompt awaited in this screen's own handler would hang it
            reason = await self.tui.ui.prompt(f"Queue {key} for attention: why?", "")
            if reason is not None:
                await self.tui.backend.call("queue_add", {"key": key, "reason": reason or "queued by you"})
                await self.action_reload()
        self.app.plugins.fire(ask)

    async def queue_new(self):
        key = await self.tui.ui.prompt("Queue a ticket: its key", "")
        if key:
            await self.tui.backend.call("queue_add", {"key": key.strip(), "reason": "queued by you"})
            await self.action_reload()

    GROUPS = [("", "nothing (the board: by person)"), ("assignee", "Assignee"), ("status", "Status"), ("column", "Column"),
              ("substatus", "Sub-status"), ("priority", "Priority"), ("type", "Type"), ("component", "Component"),
              ("epic", "Epic"), ("tracker", "Tracker"), ("?", "data.… (a field of the tracker)")]

    def action_group_by(self):
        """G: how the quick filter shown groups its tickets (the board's lanes, the list's sections), as the window's
        Group by."""
        f = next((x for x in (self.b or {}).get("filters") or [] if x["id"] == self.filter), None) if self.filter else None
        if not f:
            self.tui.ui.notify("Group by belongs to a quick filter: choose one first", severity="warning")
            return
        rows = [{"id": k, "title": t} for k, t in self.GROUPS]

        async def src(q):
            return [r for r in rows if not q or q.lower() in r["title"].lower()]

        async def take(r):
            v = r["id"]
            if v == "?":
                v = await self.tui.ui.prompt("Group by a field of the tracker: data.<name>", "data.")
                if not v:
                    return
            await self.tui.backend.call("filter_group", {"id": f["id"], "group_by": v or None})
            await self.action_reload()
        cur = f.get("group_by") or ""
        self.tui.ui.pick(f"Group “{f.get('title')}” by", src,
                         lambda r, q: Text(("● " if r["id"] == cur else "  ") + r["title"]), take)

    def action_message(self):
        """M: the ticket's window with the cursor in its message box (as in the window: no window of its own)."""
        self.open_ticket(self._key(), message=True)

    def open_ticket(self, key: str | None, message: bool = False):
        if key:
            self.app.push_screen(TicketWindow(self.tui, key, message=message),
                                 lambda changed: changed and self.app.call_later(self.action_reload))

    async def open_candidate(self, cid: int):
        self.app.push_screen(CandidateWindow(self.tui, cid), lambda changed: changed and self.app.call_later(self.action_reload))


OPS = {"eq": "=", "ne": "≠", "in": "in", "contains": "contains", "empty": "is empty", "set": "is set"}
FIELDS = ["status", "substatus", "sources", "assignee", "type", "priority", "component", "epic", "tracker", "autofix", "mine"]


class FilterWindow(ModalScreen):
    """New quick filter, as the window's: Title; By the fields here (rules: field, op, value; + Rule) or A query of
    the tracker (tracker, query); Show as the board narrowed or a list; Group by; Cancel / Save. Esc cancels."""
    BINDINGS = [Binding("escape", "close", show=False)]
    DEFAULT_CSS = """
    FilterWindow { align: center middle; background: $background 50%; }
    FilterWindow > Vertical { width: 90; max-width: 96%; height: auto; max-height: 92%; border: double $accent;
                              background: $panel; padding: 0 1; border-title-style: bold; }
    FilterWindow VerticalScroll { height: auto; max-height: 30; }
    FilterWindow .lbl { margin: 1 0 0 0; color: $text-muted; height: 1; }
    FilterWindow .rule { height: auto; }
    FilterWindow .rule Input { width: 1fr; }
    FilterWindow .rule Select { width: 16; }
    FilterWindow .rule Button { min-width: 3; width: 5; }
    FilterWindow RadioSet { width: 100%; height: auto; layout: horizontal; border: none; background: $panel; }
    FilterWindow #fw-btns { height: auto; align-horizontal: right; margin: 1 0 0 0; }
    FilterWindow #fw-btns Button { margin-left: 1; }
    FilterWindow #fw-tracker { height: auto; }
    """

    def __init__(self, tui):
        super().__init__()
        self.tui = tui
        self.rules = [{"field": "status", "op": "eq", "value": ""}]
        self.n = 0

    def compose(self) -> ComposeResult:
        from textual.widgets import Input, RadioButton, RadioSet
        with Vertical() as v:
            v.border_title = " New quick filter "
            v.border_subtitle = " Esc cancel "
            with VerticalScroll():
                yield Static("Title", classes="lbl")
                yield Input(placeholder="My reviews", id="fw-title")
                with RadioSet(id="fw-kind"):
                    yield RadioButton("By the fields here", value=True, id="k-local")
                    yield RadioButton("A query of the tracker", id="k-tracker")
                yield Static("Show as", classes="lbl")
                with RadioSet(id="fw-view"):
                    yield RadioButton("The board, narrowed", value=True, id="v-board")
                    yield RadioButton("A list of the tickets it selects", id="v-list")
                yield Static("Group by (the board's lanes, the list's sections)", classes="lbl")
                yield Input(placeholder="nothing; or status, substatus, assignee, priority, data.sprint…", id="fw-group")
                with Vertical(id="fw-local"):
                    yield Static("All of these hold (field: " + ", ".join(FIELDS) + " or data.<name>)", classes="lbl")
                    yield Vertical(id="fw-rules")
                    yield Button("＋ Rule", id="fw-add", compact=True)
                with Vertical(id="fw-tracker"):
                    yield Static("Tracker", classes="lbl")
                    yield Input(placeholder="jira", id="fw-trk")
                    yield Static("Query (the collector of that tracker runs it: JQL, a saved filter's id…)", classes="lbl")
                    yield Input(placeholder="project = CORE AND type = Bug", id="fw-query")
            with Horizontal(id="fw-btns"):
                yield Button("Cancel", id="fw-cancel", compact=True)
                yield Button("Save", id="fw-save", variant="primary", compact=True)

    async def on_mount(self):
        self.query_one("#fw-tracker").display = False
        await self.draw_rules()
        self.query_one("#fw-title").focus()

    def _rule_row(self, i: int, r: dict):
        from textual.widgets import Input, Select
        self.n += 1                                       # fresh ids: a redraw does not meet the old ones
        return Horizontal(Input(r["field"], placeholder="field", id=f"rf-{self.n}-{i}"),
                          Select([(t, k) for k, t in OPS.items()], value=r["op"], allow_blank=False, id=f"ro-{self.n}-{i}"),
                          Input(r["value"] if isinstance(r["value"], str) else ", ".join(r["value"]),
                                placeholder="value (in: a, b)", id=f"rv-{self.n}-{i}", disabled=r["op"] in ("empty", "set")),
                          Button("✕", id=f"rm-{self.n}-{i}", compact=True, tooltip="Remove the rule"), classes="rule")

    async def draw_rules(self):
        box = self.query_one("#fw-rules")
        await box.remove_children()
        await box.mount_all([self._rule_row(i, r) for i, r in enumerate(self.rules)])

    def on_input_changed(self, ev):
        wid = ev.input.id or ""
        if wid.startswith(("rf-", "rv-")):
            i = int(wid.rsplit("-", 1)[1])
            if i < len(self.rules):
                self.rules[i]["field" if wid.startswith("rf-") else "value"] = ev.value

    async def on_select_changed(self, ev):
        wid = ev.select.id or ""
        if wid.startswith("ro-"):
            i = int(wid.rsplit("-", 1)[1])
            if i < len(self.rules) and self.rules[i]["op"] != ev.value:
                self.rules[i]["op"] = ev.value
                await self.draw_rules()

    def on_radio_set_changed(self, ev):
        if ev.radio_set.id == "fw-kind":
            tr = ev.pressed.id == "k-tracker"
            self.query_one("#fw-tracker").display = tr
            self.query_one("#fw-local").display = not tr

    @on(Button.Pressed)
    async def pressed(self, ev):
        bid = ev.button.id or ""
        if bid == "fw-cancel":
            return self.action_close()
        if bid == "fw-add":
            self.rules.append({"field": "", "op": "eq", "value": ""})
            return await self.draw_rules()
        if bid.startswith("rm-"):
            del self.rules[int(bid.rsplit("-", 1)[1])]
            return await self.draw_rules()
        if bid == "fw-save":
            await self.save()

    async def save(self):
        from textual.widgets import Input, RadioButton
        title = self.query_one("#fw-title", Input).value.strip()
        if not title:
            self.tui.ui.notify("The filter needs a title", severity="warning")
            return self.query_one("#fw-title").focus()
        tracker = self.query_one("#k-tracker", RadioButton).value
        args = {"title": title, "view": "list" if self.query_one("#v-list", RadioButton).value else "board",
                "group_by": self.query_one("#fw-group", Input).value.strip() or None}
        if tracker:
            args.update(kind="tracker", tracker=self.query_one("#fw-trk", Input).value.strip(),
                        query=self.query_one("#fw-query", Input).value.strip())
        else:
            args.update(kind="local", rules=[{**r, "value": [x.strip() for x in str(r["value"]).split(",")] if r["op"] == "in"
                                              else r["value"]} for r in self.rules if r["field"].strip()])
        try:
            f = await self.tui.backend.call("filter_save", args)
        except Exception as e:  # noqa: BLE001
            return self.tui.ui.notify(str(e), severity="error")
        self.dismiss(f["id"])

    def action_close(self):
        self.dismiss(None)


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


EVENTS = {"set": "sub-status", "renew": "renewed", "queued": "into Needs attention", "seen": "seen",
          "left": "left Needs attention"}


def _ago(t) -> str:
    import time as _t
    try:
        d = _t.time() - float(t)
    except (TypeError, ValueError):
        return ""
    return f"{max(1, int(d // 60))}m" if d < 3600 else f"{int(d // 3600)}h" if d < 86400 else f"{int(d // 86400)}d"


class TicketWindow(ModalScreen):
    """A ticket, as the window's: its key and title with ✕; tabs Overview (Needs attention, the actions, the fields,
    the sub-status, the agent: sessions, auto-fix, a message to the agent), Description, History. Esc or ✕ closes;
    nothing in it opens a window that cannot be closed."""
    BINDINGS = [Binding("escape", "close", show=False), Binding("ctrl+enter", "send", show=False, priority=True)]
    DEFAULT_CSS = """
    TicketWindow { align: center middle; background: $background 50%; }
    TicketWindow > Vertical { width: 94%; max-width: 140; height: 92%; border: double $accent; background: $panel;
                              border-title-style: bold; border-title-color: $text; border-subtitle-color: auto 75%; }
    TicketWindow #tw-head { height: 1; padding: 0 0 0 1; }
    TicketWindow #tw-title { width: 1fr; height: 1; }
    TicketWindow #b-close { min-width: 3; width: 5; }
    TicketWindow TabbedContent { height: 1fr; }
    TicketWindow TabPane { padding: 0; }
    TicketWindow .pane { height: 1fr; padding: 0 1; }
    TicketWindow .row { height: auto; margin: 0 0 1 0; }
    TicketWindow .row > Static { width: auto; height: auto; margin: 0 1 0 0; }
    TicketWindow .lbl { width: 16; color: $text-muted; }
    TicketWindow .grow { width: 1fr; }
    TicketWindow .hd { margin: 1 0 0 0; text-style: bold; color: $accent; }
    TicketWindow Button { margin: 0 1 0 0; min-width: 6; }
    TicketWindow Select { width: 44; }
    TicketWindow #msg { height: 6; }
    TicketWindow .q { color: $warning; width: 1fr; }
    """

    def __init__(self, tui, key: str, message: bool = False):
        super().__init__()
        self.tui, self.key, self.message = tui, key, message
        self.t: dict = {}
        self.changed = False
        self._loading = False

    def compose(self) -> ComposeResult:
        from textual.widgets import TabbedContent, TabPane, TextArea
        with Vertical() as v:
            v.border_title = f" {self.key} "
            v.border_subtitle = " Esc close · Ctrl+S send the message "
            with Horizontal(id="tw-head"):
                yield Static("…", id="tw-title")
                yield Button("✕", id="b-close", compact=True, tooltip="Close (Esc)")
            with TabbedContent(id="tw-tabs"):
                with TabPane("Overview", id="tab-overview"):
                    with VerticalScroll(classes="pane", id="ov"):
                        yield Vertical(id="ov-body")
                        yield Static("", id="msg-label", classes="hd")
                        yield TextArea(id="msg")
                        with Horizontal(classes="row"):
                            yield Static("", classes="grow")
                            yield Button("Send to agent", id="b-send", variant="primary", compact=True)
                with TabPane("Description", id="tab-description"):
                    yield VerticalScroll(Static("Loading…", id="desc"), classes="pane")
                with TabPane("History", id="tab-history"):
                    yield VerticalScroll(Static("", id="hist"), classes="pane")

    async def on_mount(self):
        await self.load()
        self.query_one("#msg" if self.message else "#b-close").focus()

    async def load(self):
        await serial(self, self._load)                       # once at a time (Board.action_reload)

    async def _load(self):
        from textual.widgets import Select, Switch
        try:
            t = self.t = await self.tui.backend.call("ticket", {"key": self.key})
        except Exception as e:  # noqa: BLE001
            self.query_one("#tw-title", Static).update(Text(str(e), style="red"))
            return
        self._loading = True
        try:
            self.query_one("#tw-title", Static).update(Text.assemble((self.key, "bold"), "  ", t.get("title") or ""))
            subs = t.get("substatuses") or []
            body = self.query_one("#ov-body")
            await body.remove_children()
            w: list = []
            for q in t.get("queue") or []:                       # Needs attention: its reason, its buttons, Seen
                kind = " (sub-status)" if q.get("kind") == "substatus" else ""
                w.append(Horizontal(Static(Text.assemble(("⚑ Needs attention" + kind + ": ", "bold"), q.get("reason") or ""),
                                           classes="q"),
                                    *[Button(a.get("title") or "…", id=f"q-{q['id']}-{i}", compact=True)
                                      for i, a in enumerate(q.get("actions") or [])],
                                    Button("Seen", id=f"seen-{q['id']}", variant="success", compact=True,
                                           tooltip="Off the attention queue"), classes="row"))
            if t.get("actions"):
                w.append(Horizontal(*[Button(a["title"], id=f"b-act-{i}", compact=True,
                                             variant="warning" if a.get("kind") == "agent" else "default")
                                      for i, a in enumerate(t["actions"])], classes="row"))

            def kv(label, *value):
                return Horizontal(Static(label, classes="lbl"), *value, classes="row")
            w.append(kv("Tracker", Button(f"{t.get('tracker') or 'Open'} ↗", id="b-url", compact=True) if t.get("url")
                        else Static(Text("no link", style="dim"))))
            w.append(kv("Status", Static(t.get("status") or "—")))
            sel = Select([(("● " if not x.get("quiet") else "") + (x.get("title") or x["id"]) + (" · quiet" if x.get("quiet") else ""),
                           x["id"]) for x in subs], prompt="—", allow_blank=True, id="sub",
                         value=t.get("substatus") if t.get("substatus") in {x["id"] for x in subs} else Select.NULL)
            note = (t.get("state") or {}).get("note")
            w.append(kv("Sub-status", sel if subs else Static(Text("none configured", style="dim")),
                        Static(Text(note or "", style="dim"))))
            w.append(kv("Assignee", Static(t.get("assignee_name") or t.get("assignee") or "—")))
            revs = Text()                                   # several: the tracker's and the PRs' reviewers
            for i, r in enumerate(t.get("reviewers") or []):
                if i:
                    revs.append(", ")
                revs.append(r["name"] + (" (you)" if r.get("me") else ""), style="bold" if r.get("me") else "")
                if r.get("state"):
                    st = {"approved": ("✓ approved", "green"), "changes_requested": ("✗ changes", "red")}.get(r["state"], (r["state"], "dim"))
                    revs.append(f" {st[0]}", style=st[1])
            w.append(kv("Reviewers", Static(revs if t.get("reviewers") else Text("none", style="dim"))))
            prs = Text()
            for p in t.get("prs") or []:
                prs.append(f"{p.get('id')}", style="bold")
                prs.append("  " + " · ".join(x for x in (p.get("state"), p.get("review_state")) if x) + "\n", style="dim")
            w.append(kv("Pull requests", Static(prs if t.get("prs") else Text("none", style="dim"))))
            ci = Text()
            with_ci = [p for p in t.get("prs") or [] if p.get("ci_state")]
            for p in with_ci:
                ci.append_text(ci_text({"state": p["ci_state"], "kind": p.get("ci_kind")}))
                if len(t.get("prs") or []) > 1:
                    ci.append(f"  {p['id']}", style="dim")
                ci.append("\n")
            w.append(kv("CI", Static(ci if with_ci else Text("no CI yet", style="dim"))))
            src = Text()
            for r in t.get("reasons") or []:
                src.append(r.get("source") or "")
                if r.get("reason") and r.get("reason") != r.get("source"):
                    src.append(f" — {r['reason']}", style="dim")
                src.append("\n")
            w.append(kv("Sources", Static(src if t.get("reasons") else Text("not on the board", style="dim"))))
            for f in t.get("fields") or []:
                w.append(kv(f["title"], Static(Text(str(f.get("value")), style=_style(f.get("color"))
                                                    or PRIO.get(str(f.get("value")).lower(), "")))))
            # the agent's part, as the window's ✦ Agent block
            w.append(Static("✦ Agent", classes="hd"))
            sess = t.get("sessions") or []
            for i, x in enumerate(sess):
                w.append(kv("Session" if i == 0 else "",
                            Static(Text.assemble(("● " if x.get("active") else "○ ", "green" if x.get("active") else "dim"),
                                                 (x["name"], "bold"), (f"  {_ago(x.get('last_seen'))}", "dim")), classes="grow"),
                            Button("nspace", id=f"b-chat-{i}", compact=True, tooltip="Its chat in nspace"),
                            *([Button("Claude Code ↗", id=f"b-ext-{i}", compact=True)] if x.get("url") else [])))
            if not sess:
                w.append(kv("Sessions", Static(Text("none: messages go to the project's session", style="dim"))))
            af = bool(t.get("autofix"))
            w.append(kv("Auto-fix", Switch(value=af, id="af"),
                        Static(Text("on: what the collectors find (a failed CI, a review, a conflict…) goes to the session to fix"
                                    if af else "off: the collectors send nothing to the agent", style="dim"))))
            if af:
                first = f" ({sess[0]['name']})" if sess else ": none - the events go to Needs attention"
                w.append(kv("Sends to", Select([(x["name"], x["id"]) for x in sess], prompt=f"the latest linked session{first}",
                                               allow_blank=True, id="afsess",
                                               value=t.get("autofix_session") if t.get("autofix_session") in {x["id"] for x in sess}
                                               else Select.NULL)))
                st = {"delivered": "sent to the session", "no_session": "no session: in Needs attention"}
                log = Text()
                for x in t.get("autofix_log") or []:
                    log.append(f"{_ago(x.get('at')):>4} ", style="dim")
                    log.append(f"{x.get('kind')} ", style="bold")
                    log.append(f"{x.get('title') or ''} ")
                    log.append(f"{'from ' + x['source'] + ' · ' if x.get('source') else ''}{st.get(x.get('status'), x.get('status'))}\n",
                               style="dim")
                w.append(kv("", Static(log if t.get("autofix_log") else
                                       Text("No events yet: the collectors send them as they find something.", style="dim"))))
            await body.mount_all(w)
            target = f"the session “{sess[0]['name']}”" if sess else "the project's agent session"
            self.query_one("#msg-label", Static).update(f"Message to {target} (Ctrl+S)")
            # description and history: tabs of their own, as in the window
            desc = self.query_one("#desc", Static)
            if t.get("description"):
                desc.update(Markdown(t["description"]))
            else:
                self.app.plugins.fire(self._describe)
            hist = Text()
            titles = {x["id"]: x.get("title") or x["id"] for x in subs}
            for h in t.get("history") or []:
                hist.append(f"{dt_str(h.get('at'))}  ", style="dim")
                hist.append(EVENTS.get(h.get("event"), h.get("event") or ""), style="bold")
                if h.get("event") == "set":
                    hist.append(f"  {titles.get(h.get('from_sub'), h.get('from_sub') or '—')} → "
                                f"{titles.get(h.get('to_sub'), h.get('to_sub') or '—')}")
                if h.get("note"):
                    hist.append(f"  — {h['note']}")
                if h.get("source"):
                    hist.append(f"  ({h['source']})", style="dim")
                hist.append("\n")
            self.query_one("#hist", Static).update(hist if t.get("history") else Text("No sub-status changes yet", style="dim"))
            n = len(t.get("history") or [])
            self.query_one("#tw-tabs").get_tab("tab-history").label = f"History {n}" if n else "History"
        finally:
            self.call_after_refresh(setattr, self, "_loading", False)

    async def _describe(self):
        try:
            d = await self.tui.backend.call("describe", {"key": self.key})
        except Exception:  # noqa: BLE001
            d = {}
        if self.is_attached:
            self.query_one("#desc", Static).update(
                Markdown(d["markdown"]) if d.get("markdown") else
                Text("No description: the tracker's collector puts it into tickets.data.description_md (asked now)", style="dim"))

    async def _changed(self):
        self.changed = True
        await self.load()

    # ------------------------------------------------------------------ what the user does
    async def on_select_changed(self, ev):
        from textual.widgets import Select
        if self._loading:
            return
        v = None if ev.value in (Select.BLANK, Select.NULL) else ev.value
        if ev.select.id == "afsess":
            await self.tui.backend.call("set_state", {"key": self.key, "autofix_session": v})
            await self._changed()
        elif ev.select.id == "sub":
            s = next((x for x in self.t.get("substatuses") or [] if x["id"] == v), None)

            async def go():                                   # it may ask (a prompt): a worker, the window stays free
                note = None
                if v and not (s or {}).get("quiet"):
                    note = await self.tui.ui.prompt(f'Why "{(s or {}).get("title") or v}"? (it goes to Needs attention)', "")
                    if note is None:                          # Esc: the user changed their mind
                        return await self.load()
                await self.tui.backend.call("set_state", {"key": self.key, "substatus": v, "note": note})
                await self._changed()
            self.app.plugins.fire(go)

    async def on_switch_changed(self, ev):
        if self._loading or ev.switch.id != "af":
            return
        await self.tui.backend.call("set_state", {"key": self.key, "autofix": bool(ev.value)})
        await self._changed()

    async def on_ctrl_s(self):                           # the IDE's Ctrl+S (save) is this window's send
        await self.action_send()

    async def action_send(self):
        from textual.widgets import TextArea
        box = self.query_one("#msg", TextArea)
        text = box.text.strip()
        if not text:
            return
        try:
            r = await self.tui.backend.call("send", {"key": self.key, "text": text})
            if not r.get("sent"):
                await self.tui.agent.send(f"{self.key}: {text}")
            box.text = ""
            self.tui.ui.notify("Sent to the ticket's session" if r.get("sent") else "Sent to the project's session")
        except Exception as e:  # noqa: BLE001
            self.tui.ui.notify(str(e), severity="warning")

    @on(Button.Pressed)
    async def pressed(self, ev):
        bid = ev.button.id or ""
        t = self.t
        if bid == "b-close":
            return self.action_close()
        if bid == "b-send":
            return await self.action_send()
        if bid == "b-url":
            webbrowser.open(t["url"])
            return
        if bid.startswith("seen-"):
            await self.tui.backend.call("queue_seen", {"id": int(bid[5:])})
            return await self._changed()
        if bid.startswith("q-"):
            _, qid, i = bid.split("-")
            q = next((x for x in t.get("queue") or [] if str(x["id"]) == qid), None)
            a = ((q or {}).get("actions") or [None] * (int(i) + 1))[int(i)]
            if a:
                await self._run(a)
            return
        if bid.startswith("b-chat-"):
            x = t["sessions"][int(bid.rsplit("-", 1)[1])]
            self.dismiss(self.changed)
            try:
                await self.tui.commands.run("agents.open", session=x["id"], title=x["name"])
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="warning")
            return
        if bid.startswith("b-ext-"):                                 # the session in Claude Code (the desktop app)
            x = t["sessions"][int(bid.rsplit("-", 1)[1])]
            try:
                r = await self.tui.backend.call("open_session", {"id": x["id"]})
                if not r.get("opened"):
                    self.tui.ui.notify(f"Could not open {r.get('url') or 'the session'}", severity="warning")
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="warning")
            return
        if bid.startswith("b-act-"):
            a = t["actions"][int(bid.rsplit("-", 1)[1])]
            r = await self.tui.backend.call("run_action", {"key": self.key, "id": a["id"]})
            await self._result(r, a)
            await self._changed()

    async def _run(self, a: dict):
        """A queue item's button (the window's runInline): a url, a command or the plugin's action."""
        if a.get("url"):
            webbrowser.open(a["url"])
        elif a.get("tool"):
            await self.tui.core.tool_call(a["tool"], a.get("args") or {})
            self.tui.ui.notify("Done")
        elif a.get("text") or a.get("kind") == "agent":
            r = await self.tui.backend.call("send", {"key": self.key, "text": a.get("text") or a.get("title")})
            if not r.get("sent"):
                await self.tui.agent.send(f"{self.key}: {a.get('text') or a.get('title')}")
            self.tui.ui.notify("Sent to the agent")
        elif a.get("command"):
            try:
                await self.tui.commands.run(a["command"], **(a.get("args") or {}))
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(f"{a['command']}: {e}", severity="warning")
        elif a.get("id"):
            await self._result(await self.tui.backend.call("run_action", {"key": self.key, "id": a["id"]}), a)
        await self._changed()

    async def _result(self, r: dict, a: dict):
        if r.get("kind") == "url" and r.get("url"):
            webbrowser.open(r["url"])
        elif r.get("kind") == "command" and r.get("command"):
            try:
                await self.tui.commands.run(r["command"], **(r.get("args") or {}))
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(f"{r['command']}: {e}", severity="warning")
        else:
            self.tui.ui.notify(f"{a.get('title') or 'done'}: done")

    def action_close(self):
        self.dismiss(self.changed)


def dt_str(t) -> str:
    import datetime as _dt
    try:
        return f"{_dt.datetime.fromtimestamp(float(t)):%Y-%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


def activate(tui):
    tui.screens.register("tickets", title="Tickets", key="6", create=lambda api, **a: Board(api, a.get("key")))
    tui.commands.register("tickets.toggle", title="Tickets: Board", panel=None, keys="Ctrl+E, 6",
                          run=lambda **a: tui.host.toggle_screen("tickets"))
    tui.commands.register("tickets.open", title="Tickets: Open a Ticket", description="args {key}",
                          run=lambda key=None, **a: tui.screens.show("tickets", key=key))

    async def queue(key=None, reason=None, **a):
        key = key or await tui.ui.prompt("Queue a ticket: its key", "")
        if key:
            await tui.backend.call("queue_add", {"key": key, "reason": reason or "queued by you"})
            tui.ui.notify(f"{key}: in Needs attention")
    tui.commands.register("tickets.queue", title="Tickets: Queue a Ticket", run=queue)
