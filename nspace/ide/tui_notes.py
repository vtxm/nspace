"""Code notes in the terminal IDE (the window: web/notes.js). A note goes on the caret's line or on the selection, in
the editor or in a diff (its rows have a cursor here: Up/Down, Shift for a range, a click): Ctrl+Q, W or a right click
on the code. The user's notes and answers gather (pending) in the CodeNotes panel on the left (Ctrl+E, 5) and go to
the agent session all together with Send. The panel's tabs: Pending, Notes (the worktree's threads), Review pending,
Review (review notes a plugin collected). A note shows as ● left of its line; a click on it (or Enter in the panel)
opens its window: the whole thread, the messages not sent marked, an answer added, a draft changed or removed."""
from __future__ import annotations

import datetime as dt
import difflib
import os

from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static, TextArea
from textual.widgets.option_list import Option

MARK = Style(color="#3574f0", bold=True)
DRAFT = Style(color="#e0a85a", bold=True)


# ---------------------------------------------------------------------------------------------- the diff with a cursor
def diff_rows(left: str, right: str, lt: str, rt: str) -> tuple[list[tuple], list[int]]:
    """A unified diff as rows (text, style, old line, new line) - 1-based lines, None where the row has none - and
    the rows where changes start. IDEA-like colors: added green, removed grey, changed lines blue."""
    a, b = left.split("\n"), right.split("\n")
    rows: list[tuple] = [(f"--- {lt}", "dim", None, None), (f"+++ {rt}", "dim", None, None)]
    hunks: list[int] = []
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            lines = list(range(i1, i2))
            keep = lines if len(lines) <= 8 else lines[:3] + [None] + lines[-3:]
            for k in keep:
                if k is None:
                    rows.append((f"{'':>5} {'':>5}   ⋯ {len(lines) - 6} unchanged lines", "dim", None, None))
                else:
                    n = j1 + (k - i1)
                    rows.append((f"{k + 1:>5} {n + 1:>5}   {a[k]}", "", k + 1, n + 1))
            continue
        hunks.append(len(rows))
        if tag in ("replace", "delete"):
            for k in range(i1, i2):
                rows.append((f"{k + 1:>5} {'':>5} - {a[k]}", "on grey23" if tag == "delete" else "grey70 on #2a3550", k + 1, None))
        if tag in ("replace", "insert"):
            for k in range(j1, j2):
                rows.append((f"{'':>5} {k + 1:>5} + {b[k]}", "on #1f3a22" if tag == "insert" else "on #263c66", None, k + 1))
    return rows, hunks


class DiffView(VerticalScroll, can_focus=True):
    """A diff tab: the rows, a cursor row (and a range with Shift) - where a code note goes - and the notes' marks."""
    BINDINGS = [Binding("up", "move(-1)", show=False), Binding("down", "move(1)", show=False),
                Binding("shift+up", "move(-1, True)", show=False), Binding("shift+down", "move(1, True)", show=False),
                Binding("pageup", "move(-20)", show=False), Binding("pagedown", "move(20)", show=False),
                Binding("home", "edge(0)", show=False), Binding("end", "edge(1)", show=False)]
    DEFAULT_CSS = "DiffView { padding: 0 1; } DiffView > Static { width: auto; }"

    def __init__(self, rows: list[tuple], hunks: list[int], **kw):
        super().__init__(**kw)
        self.rows, self.hunks = rows, hunks
        self.cur = self.anchor = 2 if len(rows) > 2 else 0
        self.marks: dict[tuple, str] = {}       # (side, line) -> "open" | "draft"
        self.on_mark = None                      # (side, line) -> the note's window

    def compose(self) -> ComposeResult:
        yield Static(self.render_rows(), classes="diff")

    def render_rows(self) -> Text:
        lo, hi = sorted((self.cur, self.anchor))
        out = Text()
        for i, (text, style, old, new) in enumerate(self.rows):
            m = self.marks.get(("b", new)) if new else None
            m = m or (self.marks.get(("a", old)) if old and not new else None)
            out.append("●" if m else " ", DRAFT if m == "draft" else MARK)
            st = style
            if lo <= i <= hi:
                st = f"{style} reverse".strip() if i == self.cur else f"{style} on #214283".strip()
            out.append(f" {text}\n", st)
        return out

    def draw(self):
        if self.is_mounted and self.children:
            self.query_one(Static).update(self.render_rows())

    def set_cursor(self, i: int, extend: bool = False):
        self.cur = max(0, min(len(self.rows) - 1, i))
        if not extend:
            self.anchor = self.cur
        self.draw()
        y = self.scroll_offset.y
        if self.cur < y + 1:
            self.scroll_to(y=max(0, self.cur - 2), animate=False)
        elif self.cur >= y + self.size.height - 1:
            self.scroll_to(y=self.cur - self.size.height + 3, animate=False)

    def action_move(self, d: int, extend: bool = False):
        self.set_cursor(self.cur + d, extend)

    def action_edge(self, last: int):
        self.set_cursor(len(self.rows) - 1 if last else 0)

    def place(self) -> dict | None:
        """The lines the cursor (or the range) is on: the new side's, else the old side's (a removed line)."""
        lo, hi = sorted((self.cur, self.anchor))
        sel = self.rows[lo:hi + 1]
        new = [r[3] for r in sel if r[3]]
        old = [r[2] for r in sel if r[2]]
        if new:
            return {"side": "b", "line": min(new), "end_line": max(new), "selection": "\n".join(r[0][14:] for r in sel if r[3]) if hi > lo else None}
        if old:
            return {"side": "a", "line": min(old), "end_line": max(old), "selection": "\n".join(r[0][14:] for r in sel) if hi > lo else None}
        return None

    def _on_mouse_down(self, ev: events.MouseDown):
        i = ev.y + self.scroll_offset.y
        if not 0 <= i < len(self.rows):
            return
        r = self.rows[i]
        if ev.x <= 2 and self.on_mark:          # the mark: the note's window
            for side, line in (("b", r[3]), ("a", r[2])):
                if line and (side, line) in self.marks:
                    ev.stop()
                    return self.on_mark(side, line)
        self.focus()
        self.set_cursor(i, ev.shift)
        if ev.button == 3:
            ev.stop()
            self.app.note_menu()


# ---------------------------------------------------------------------------------------------- the note's window
def _when(t) -> str:
    return dt.datetime.fromtimestamp(t).strftime("%b %d %H:%M") if t else ""


def who(m: dict) -> str:
    return "You" if m.get("role") == "user" else "Agent" if m.get("role") == "agent" else (m.get("author") or m.get("role") or "?")


def where(t: dict) -> str:
    a = t.get("anchor") or {}
    if not a.get("file"):
        return "(no place in the code)"
    s = (a.get("start") or {}).get("line")
    e = (a.get("end") or {}).get("line")
    return a["file"] + (f":{s + 1}" + (f"-{e + 1}" if e is not None and e > s else "") if s is not None else "")


class NoteInput(TextArea):
    pass


class NoteScreen(ModalScreen):
    """The note's window: the place, the code, every message (the ones not sent marked: e - edit, Del - delete the
    one chosen), the answer field. Ctrl+S adds (it waits with the other notes until sent); Esc closes."""
    BINDINGS = [Binding("escape", "close", show=False)]          # Ctrl+S: the IDE's save asks on_ctrl_s
    DEFAULT_CSS = """
    NoteScreen { align: right top; background: $background 20%; }
    NoteScreen > Vertical { width: 84; max-width: 95%; height: auto; max-height: 90%; margin: 1 2; border: round $accent;
        background: $panel; padding: 0 1; }
    NoteScreen #nw-head { height: auto; }
    NoteScreen #nw-code { height: auto; max-height: 6; background: $surface; color: $text-muted; }
    NoteScreen #nw-msgs { height: auto; max-height: 18; border: none; padding: 0; }
    NoteScreen NoteInput { height: 5; }
    NoteScreen Horizontal { height: auto; }
    NoteScreen Button { margin-right: 1; }
    """

    def __init__(self, thread_id: str | None = None, place: dict | None = None):
        super().__init__()
        self.thread_id, self.place = thread_id, place
        self.editing: int | None = None

    def thread(self) -> dict | None:
        return self.app.note_by_id(self.thread_id) if self.thread_id else None

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("", id="nw-head")
            yield Static("", id="nw-code")
            yield OptionList(id="nw-msgs")
            yield NoteInput(id="nw-new")
            with Horizontal():
                yield Button("Add (Ctrl+S)", id="nw-add", variant="primary", compact=True)
                yield Button("Edit", id="nw-edit", compact=True)
                yield Button("Delete…", id="nw-drop", compact=True)
                yield Button("Delete note…", id="nw-del", compact=True)
                yield Button("Resolve", id="nw-resolve", compact=True)
                yield Button("Go to code", id="nw-go", compact=True)
                yield Button("Close (Esc)", id="nw-close", compact=True)

    def on_mount(self):
        self.redraw()
        self.query_one("#nw-new").focus()

    def redraw(self):
        t = self.thread()
        if self.thread_id and t is None:
            return self.dismiss(None)
        head = self.query_one("#nw-head", Static)
        code = self.query_one("#nw-code", Static)
        ol = self.query_one("#nw-msgs", OptionList)
        keep = ol.highlighted
        ol.clear_options()
        if t:
            kind = f"Review · {t.get('source') or ''}" if t.get("kind") == "review" else "Code note"
            head.update(Text.assemble((kind, "bold"), "  ", (where(t), "underline #6c9ef8"), "  ",
                                      ("✓ resolved" if t.get("status") == "resolved" else "open", "dim"),
                                      (f" · {t['pending']} not sent" if t.get("pending") else "", "#e0a85a")))
            snip = (t.get("anchor") or {}).get("snippet") or (t.get("anchor") or {}).get("selection") or ""
            msgs = t.get("messages") or []
            for m in msgs:
                ol.add_option(Option(Text.assemble((who(m), "bold"), " ", (_when(m.get("created_at")), "dim"),
                                                   ("  not sent", "bold #e0a85a") if m.get("draft") else "", "\n",
                                                   m.get("text") or "")))
            if msgs:
                ol.highlighted = min(keep, len(msgs) - 1) if keep is not None else len(msgs) - 1
        else:
            p = self.place or {}
            head.update(Text.assemble(("New code note", "bold"), "  ",
                                      f"{os.path.basename(p.get('path') or '')}:{p.get('line')}"
                                      + (f"-{p['end_line']}" if (p.get("end_line") or 0) > (p.get("line") or 0) else ""),
                                      ("  (the old side of the diff)", "dim") if p.get("side") == "a" else ""))
            snip = p.get("selection") or ""
        code.update(Text(snip.rstrip()[:600]))
        code.display = bool(snip.strip())
        ol.display = bool(t and t.get("messages"))
        for b in ("#nw-edit", "#nw-drop", "#nw-go"):
            self.query_one(b).display = bool(t)
        self.query_one("#nw-del").display = bool(t) and not t.get("sent")        # only a note not sent is deleted
        res = self.query_one("#nw-resolve", Button)
        res.display = bool(t and t.get("sent"))                                  # a thread is resolved, not deleted
        res.label = "Reopen" if t and t.get("status") == "resolved" else "Resolve"

    def _msg(self) -> dict | None:
        t = self.thread()
        ol = self.query_one("#nw-msgs", OptionList)
        if not t or ol.highlighted is None:
            return None
        msgs = t.get("messages") or []
        return msgs[ol.highlighted] if ol.highlighted < len(msgs) else None

    def action_close(self):
        if self.editing is not None:
            self.editing = None
            self.query_one("#nw-new", TextArea).text = ""
            self.query_one("#nw-add", Button).label = "Add (Ctrl+S)"
            return
        self.dismiss(None)

    async def on_ctrl_s(self):
        self.action_add()

    def action_add(self):
        ta = self.query_one("#nw-new", TextArea)
        text = ta.text.strip()
        if not text:
            return
        app = self.app

        async def go():
            try:
                if self.editing is not None:
                    await app.core.note_edit(self.thread_id, self.editing, text)
                    self.editing = None
                    self.query_one("#nw-add", Button).label = "Add (Ctrl+S)"
                elif self.thread_id:
                    await app.core.note_message(self.thread_id, text)
                else:
                    p = self.place
                    r = await app.core.note_new(app.project, p["path"], p["line"], p.get("end_line"), text,
                                                p.get("selection"), p.get("rev"), p.get("side"))
                    self.thread_id, self.place = r["id"], None
                ta.text = ""
                await app.notes_load()
                self.redraw()
                app.notify("Note added: it waits in CodeNotes → Pending until you send them (Ctrl+E, 5)")
            except Exception as e:  # noqa: BLE001
                app.notify(f"Note: {e}", severity="error")
        self.app.run_worker(go(), group="note-add")

    def on_button_pressed(self, ev: Button.Pressed):
        b = ev.button.id
        t, m = self.thread(), self._msg()
        if b == "nw-add":
            return self.action_add()
        if b == "nw-close":
            return self.dismiss(None)
        if b == "nw-go" and t:
            self.dismiss(None)
            return self.app.note_go(t)
        if b == "nw-edit":
            if not m or not m.get("draft"):
                return self.app.notify("Only a message not sent changes: choose it in the list")
            self.editing = m["id"]
            ta = self.query_one("#nw-new", TextArea)
            ta.text = m["text"]
            ta.focus()
            self.query_one("#nw-add", Button).label = "Save (Ctrl+S)"
            return
        if b == "nw-drop":
            if not m or not m.get("draft"):
                return self.app.notify("Only a message not sent is deleted: choose it in the list")
            return self.app.notes_ask("Delete this message? It was not sent.",
                                      lambda: self.app.core.note_drop(t["id"], m["id"]), after=self.redraw)
        if b == "nw-resolve" and t:
            return self.app.note_resolve(t)
        if b == "nw-del" and t:
            return self.app.notes_ask(f"Delete the note at {where(t)}? It was not sent.",
                                      lambda: self.app.core.note_delete(t["id"]), after=lambda: self.dismiss(None))

    def ns_context(self) -> dict:
        t = self.thread()
        return ({"window": "Code note", "note": t["id"], "kind": t.get("kind"), "at": where(t), "not_sent": t.get("pending", 0)}
                if t else {"window": "New code note", "at": f"{(self.place or {}).get('path')}:{(self.place or {}).get('line')}"})


# ---------------------------------------------------------------------------------------------- the panel
TABS = [("pending", "Pending", "code"), ("notes", "Notes", "code"), ("rpending", "Review pending", "review"),
        ("review", "Review", "review")]


def tab_rows(data: dict, tab: str) -> list[dict]:
    code, review = data.get("code") or [], data.get("review") or []
    return {"pending": [t for t in code if t.get("pending")], "notes": [t for t in code if t.get("sent")],
            "rpending": [t for t in review if t.get("pending")], "review": review}[tab]


class TabBar(Static):
    def on_click(self, ev: events.Click):
        x = 0
        for tid, title, _ in TABS:
            w = len(title) + 4 + len(str(len(tab_rows(self.parent.app_.notes_data, tid))))
            if x <= ev.x < x + w:
                return self.parent.set_tab(tid)
            x += w


class NotesView(Vertical):
    DEFAULT_CSS = """
    NotesView { height: 1fr; }
    NotesView #cn-tabs { height: auto; padding: 0 1; background: $panel; }
    NotesView #cn-bottom { height: auto; padding: 0 1; align-horizontal: right; }
    NotesView #cn-bottom Static { width: 1fr; color: $text-muted; }
    NotesView OptionList, NotesView OptionList:focus { height: 1fr; border: none; padding: 0; }
    NotesView #cn-keys { height: auto; padding: 0 1; color: $text-muted; }
    """
    BINDINGS = [Binding("left", "tab(-1)", show=False), Binding("right", "tab(1)", show=False),
                Binding("delete", "delete", show=False), Binding("e", "open", show=False),
                Binding("g", "go", show=False), Binding("s", "send", show=False), Binding("r", "resolve", show=False),
                Binding("escape", "leave", show=False)]

    def __init__(self, app_):
        super().__init__()
        self.app_ = app_
        self.tab: str | None = None
        self.picked = False
        self.rows: list[dict] = []

    def compose(self) -> ComposeResult:
        yield TabBar("", id="cn-tabs")
        yield OptionList(id="cn-list")
        with Horizontal(id="cn-bottom"):                 # under the notes, on the right: towards the middle of the screen
            yield Static("the notes wait until you send them", id="cn-wait")
            yield Button("Send all", id="cn-send", variant="primary", compact=True)
        yield Static("", id="cn-keys")

    def focus_target(self):
        return self.query_one("#cn-list")

    def default_tab(self) -> str:
        d = self.app_.notes_data
        return "pending" if tab_rows(d, "pending") else "rpending" if tab_rows(d, "rpending") else \
            "notes" if tab_rows(d, "notes") or not tab_rows(d, "review") else "review"

    def shown(self):
        if not self.picked:
            self.tab = self.default_tab()
        self.draw()

    def on_mount(self):
        self.shown()
        self.app_.notes_reload()

    def set_tab(self, tid: str):
        self.tab, self.picked = tid, True
        self.draw()
        self.query_one("#cn-list").focus()

    def action_tab(self, d: int):
        ids = [x[0] for x in TABS]
        self.set_tab(ids[(ids.index(self.tab or "notes") + d) % len(ids)])

    def draw(self):
        if not self.is_mounted:
            return
        d = self.app_.notes_data
        if not self.picked or self.tab is None:
            self.tab = self.default_tab()
        bar = Text()
        for tid, title, _ in TABS:
            n = len(tab_rows(d, tid))
            bar.append(f" {title} {n} ", "bold reverse" if tid == self.tab else ("" if n else "dim"))
            bar.append(" ")
        self.query_one("#cn-tabs", Static).update(bar)
        self.rows = tab_rows(d, self.tab)
        pend = self.tab in ("pending", "rpending")
        self.query_one("#cn-bottom").display = pend and bool(self.rows)
        self.query_one("#cn-send", Button).label = f"Send all ({len(self.rows)})"
        self.query_one("#cn-keys", Static).update(
            "Enter: open · Del: delete · E: edit · G: go to the code · S: send · ←→ tabs" if pend
            else "Enter: open · R: resolve / reopen · G: go to the code · ←→ tabs")
        ol = self.query_one("#cn-list", OptionList)
        keep = ol.highlighted
        ol.clear_options()
        if not self.rows:
            svc = self.app_.core.service and self.app_.core.service.connected
            msg = ("Code notes need the nspace service" if not svc else
                   "Nothing waits to be sent. A note: Ctrl+Q, W or a right click on the code" if pend else
                   "No review notes for this branch (a plugin collects them)" if self.tab == "review" else
                   "No notes on this branch yet: Ctrl+Q, W or a right click on the code")
            ol.add_option(Option(Text(msg, style="dim"), disabled=True))
            return
        for t in self.rows:
            msgs = t.get("messages") or []
            first = next((m for m in msgs if (m.get("text") or "").strip()), {})
            text = " · ".join(m["text"] for m in msgs if m.get("draft")) if pend else first.get("text") or ""
            mark = ("✎", "#e0a85a") if t.get("pending") else ("✓", "dim") if t.get("status") == "resolved" else ("●", "#3574f0")
            last = [m for m in msgs if not m.get("draft")][-1:]
            ol.add_option(Option(Text.assemble(mark, " ", (where(t), "underline #6c9ef8"), "  ",
                                               (f"{len(msgs)} msg{'' if len(msgs) == 1 else 's'}"
                                                + (f" · {t['pending']} not sent" if t.get("pending") else "")
                                                + (" · agent answered" if last and last[0].get("role") == "agent" else ""), "dim"),
                                               "\n  ", (f"{first.get('author')}: " if t.get("kind") == "review" and first.get("author") else "", "bold"),
                                               text[:160].replace("\n", " "))))
        ol.highlighted = min(keep or 0, len(self.rows) - 1)

    def current(self) -> dict | None:
        ol = self.query_one("#cn-list", OptionList)
        return self.rows[ol.highlighted] if self.rows and ol.highlighted is not None and ol.highlighted < len(self.rows) else None

    def on_option_list_option_selected(self, ev):
        t = self.current()
        if t:
            self.app_.open_note(t["id"])

    def action_open(self):
        t = self.current()
        if t:
            self.app_.open_note(t["id"])

    def action_go(self):
        t = self.current()
        if t:
            self.app_.note_go(t)

    def action_resolve(self):
        t = self.current()
        if t and t.get("sent"):
            self.app_.note_resolve(t)

    def action_delete(self):
        t = self.current()
        if not t:
            return
        core = self.app_.core
        if self.tab not in ("pending", "rpending"):
            return self.app_.notify("A thread that was sent is not deleted: R resolves it (or opens it again)")
        if t.get("sent"):
            drafts = [m for m in t.get("messages") or [] if m.get("draft")]

            async def drop():
                for m in drafts:
                    await core.note_drop(t["id"], m["id"])
            return self.app_.notes_ask(f"Delete {len(drafts)} answer{'' if len(drafts) == 1 else 's'} not sent at {where(t)}? "
                                       "The thread stays.", drop)
        self.app_.notes_ask(f"Delete the note at {where(t)}? It was not sent.", lambda: core.note_delete(t["id"]))

    def action_send(self):
        if self.tab not in ("pending", "rpending") or not self.rows:
            return
        kind = "review" if self.tab == "rpending" else "code"
        app = self.app_

        async def go():
            try:
                r = await app.core.notes_send(app.project, kind)
                app.notify(f"{r['sent']} note{'' if r['sent'] == 1 else 's'} sent to {r['session']}")
                self.picked = False
                await app.notes_load()
            except Exception as e:  # noqa: BLE001
                app.notify(f"Send: {e}", severity="error")
        app.run_worker(go(), group="notes-send")

    def on_button_pressed(self, ev: Button.Pressed):
        if ev.button.id == "cn-send":
            self.action_send()

    def action_leave(self):
        ed = self.app_.active_editor()
        if ed:
            ed.focus()

    def ns_context(self) -> dict:
        t = self.current()
        return {"panel": "CodeNotes", "tab": dict((x[0], x[1]) for x in TABS)[self.tab or "notes"],
                **({"selected_note": t["id"], "at": where(t), "kind": t.get("kind"), "not_sent": t.get("pending", 0)} if t else {})}


# ---------------------------------------------------------------------------------------------- the app's side
class NotesMixin:
    notes_data: dict = {"code": [], "review": []}

    def notes_reload(self):
        if getattr(self, "_notes_timer", None):
            self._notes_timer.stop()
        self._notes_timer = self.set_timer(0.15, lambda: self.run_worker(self.notes_load(), group="notes", exclusive=True))

    async def notes_load(self):
        svc = self.core.service
        if not self.project or not svc or not svc.connected:
            self.notes_data = {"code": [], "review": []}
        else:
            try:
                self.notes_data = await self.core.notes(self.project)
            except Exception:  # noqa: BLE001 - the service went away: the notes as they were
                return
        self.notes_apply()
        v = self._right_panels().get("code.notes") if hasattr(self, "_right_panels") else None
        if v is not None and v.is_attached:
            v.draw()
        if isinstance(self.screen, NoteScreen):
            self.screen.redraw()

    def note_by_id(self, tid: str) -> dict | None:
        return next((t for t in [*self.notes_data.get("code", []), *self.notes_data.get("review", [])] if t["id"] == tid), None)

    def _notes_of(self, path: str | None) -> list[dict]:
        if not path:
            return []
        n = os.path.normcase(os.path.normpath(path))
        return [t for t in [*self.notes_data.get("code", []), *self.notes_data.get("review", [])]
                if (t.get("anchor") or {}).get("path") and os.path.normcase(os.path.normpath(t["anchor"]["path"])) == n]

    def _diff_path(self, t) -> str | None:
        if t.source:
            return t.source
        rel = t.path.split(":", 2)[-1] if t.path.startswith("diff:") else None
        p = self.core.projects.get(t.project or self.project or "")
        return p.abs(rel) if p and rel else None

    def notes_apply(self):
        from nspace.ide.tui_edit import CodeArea
        for t in self.tabs.values():
            if isinstance(t.widget, CodeArea):
                marks = {}
                for n in self._notes_of(t.path):
                    s = ((n.get("anchor") or {}).get("start") or {}).get("line")
                    if s is not None and (n.get("anchor") or {}).get("side") != "a":
                        marks[s] = "draft" if n.get("pending") or marks.get(s) == "draft" else "open"
                t.widget.set_note_marks(marks, lambda line, path=t.path: self.note_at(path, line, None))
            elif isinstance(t.widget, DiffView):
                marks = {}
                for n in self._notes_of(self._diff_path(t)):
                    a = n.get("anchor") or {}
                    s = (a.get("start") or {}).get("line")
                    if s is not None:
                        k = ("a" if a.get("side") == "a" else "b", s + 1)
                        marks[k] = "draft" if n.get("pending") or marks.get(k) == "draft" else "open"
                t.widget.marks = marks
                t.widget.on_mark = lambda side, line, tab=t: self.note_at(self._diff_path(tab), line - 1, side)
                t.widget.draw()

    def note_at(self, path: str, line0: int, side: str | None):
        """The note(s) at a line (0-based): one - its window; several - a list to choose from."""
        here = [n for n in self._notes_of(path) if ((n.get("anchor") or {}).get("start") or {}).get("line") == line0
                and (side is None or ((n.get("anchor") or {}).get("side") == "a") == (side == "a"))]
        if len(here) == 1:
            return self.open_note(here[0]["id"])
        if here:
            async def src(q):
                return here

            def render(n, q):
                m = next((x for x in n.get("messages") or [] if x.get("text")), {})
                return Text.assemble(("Review · " if n.get("kind") == "review" else "", "dim"), (m.get("text") or where(n))[:80])
            self._pick("Notes on this line", src, render, lambda n: self.open_note(n["id"]))

    def open_note(self, thread_id: str | None = None, place: dict | None = None):
        if isinstance(self.screen, NoteScreen):
            self.screen.dismiss(None)
        self.push_screen(NoteScreen(thread_id, place))

    def note_resolve(self, t: dict):
        """A thread that was sent: resolved (closed as settled), or opened again."""
        on = t.get("status") != "resolved"

        async def go():
            try:
                await self.core.note_resolve(t["id"], on)
                await self.notes_load()
                self.notify(f"{where(t)}: {'resolved' if on else 'open again'}")
            except Exception as e:  # noqa: BLE001
                self.notify(str(e), severity="error")
        self.run_worker(go(), group="notes-do")

    def note_go(self, t: dict):
        a = t.get("anchor") or {}
        if not a.get("path"):
            return self.notify("This note has no place in the code")
        line = ((a.get("start") or {}).get("line") or 0) + 1
        self.call_later(self.core.open_tab, a["path"], {"line": line})

    def notes_ask(self, text: str, do, after=None):
        """A question first (every removal is asked), then `do()` (async), the notes again, then `after()`."""
        from nspace.ide.tui import Confirm

        def done(yes):
            if not yes:
                return

            async def go():
                try:
                    await do()
                    await self.notes_load()
                    if after:
                        after()
                except Exception as e:  # noqa: BLE001
                    self.notify(str(e), severity="error")
            self.run_worker(go(), group="notes-do")
        self.push_screen(Confirm(text, "Delete", "Cancel"), done)

    def note_place(self) -> dict | None:
        """Where a new note goes: the caret's line or the selection - of the editor, or of a diff's cursor."""
        t = self.tabs.get(self.active or "")
        if not t:
            return None
        if isinstance(t.widget, TextArea) and t.kind == "file":
            ta = t.widget
            sel = ta.selection
            (r0, c0), (r1, c1) = sorted([sel.start, sel.end])
            if (r0, c0) == (r1, c1):
                return {"path": t.path, "line": r0 + 1, "end_line": r0 + 1}
            if c1 == 0 and r1 > r0:
                r1 -= 1
            return {"path": t.path, "line": r0 + 1, "end_line": r1 + 1, "selection": ta.selected_text[:4000]}
        if isinstance(t.widget, DiffView):
            p = t.widget.place()
            path = self._diff_path(t)
            if not p or not path:
                return None
            commit, base = getattr(t, "diff_commit", None), getattr(t, "diff_base", None)
            p["rev"] = (base or (f"{commit}^" if commit else "HEAD")) if p["side"] == "a" else commit
            return {**p, "path": path}
        return None

    def action_note_add(self):
        """Ctrl+Q, W: a code note on the caret's line or the selection (it waits in CodeNotes until sent)."""
        p = self.note_place()
        if not p:
            return self.notify("A code note goes on a line of a file or of a diff: put the caret there (or select the lines)")
        if not (self.core.service and self.core.service.connected):
            return self.notify("Code notes need the nspace service", severity="warning")
        self.open_note(None, p)

    def note_menu(self):
        """The right click on the code: a note here, the notes on this line, the code's actions."""
        p = self.note_place()
        items = [{"t": "Add Code Note… (Ctrl+Q, W)", "do": "add"}]
        if p:
            for n in self._notes_of(p["path"]):
                s = ((n.get("anchor") or {}).get("start") or {}).get("line")
                if s is not None and s + 1 == p["line"]:
                    m = next((x for x in n.get("messages") or [] if x.get("text")), {})
                    items.append({"t": f"Open Note: {(m.get('text') or '')[:50]}", "do": ("open", n["id"])})
        items += [{"t": "Go to Declaration (Ctrl+B)", "do": "definition"}, {"t": "Find Usages (Alt+F7)", "do": "usages"},
                  {"t": "CodeNotes Panel (Ctrl+E, 5)", "do": "panel"}]

        async def src(q):
            return [x for x in items if not q or q.lower() in x["t"].lower()]

        def take(x):
            d = x["do"]
            if d == "add":
                return self.action_note_add()
            if isinstance(d, tuple):
                return self.open_note(d[1])
            if d == "panel":
                return self.action_code_notes()
            self.run_action(d)
        self._pick("Code", src, lambda x, q: Text(x["t"]), take)

    def action_code_notes(self):
        from nspace.ide.tui_host import PanelSpec
        if "code.notes" not in self.plugins.panels_:
            self.plugins.panels_["code.notes"] = PanelSpec("code.notes", "CodeNotes", lambda api, **a: NotesView(self),
                                                           "", None, "left")
        self.show_panel("code.notes")
