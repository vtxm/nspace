"""Code notes in the terminal IDE (the window: web/notes.js). A note goes on the caret's line or on the selection, in
the editor or in a diff (its rows have a cursor here: Up/Down, Shift for a range, a click): Ctrl+Q, W or a right click
on the code. The user's notes and answers gather (pending) in the CodeNotes panel on the left (Ctrl+E, 5) and go to
the agent session all together with Send. The panel's tabs: Pending, Notes (the worktree's threads), Review pending,
Review (review notes a plugin collected). A note shows as ● left of its line; a click on it (or Enter in the panel)
opens its window: the whole thread, the messages not sent marked, an answer added, a draft changed or removed.
Every note has a number (#N, kept for good), a status and a severity: the agent sets them, the user too (S, I in the
panel, the note window's buttons); A shows only the active ones (not fixed, removed, outdated or withdrawn)."""
from __future__ import annotations

import datetime as dt
import os

from rich.console import Group
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from nspace import linediff

# the selected rows of a diff: a color of its own, as the window's (--sel-diff): the editor's selection blue was
# the changed rows' blue - nothing showed selected on them
SEL_DIFF = "#4b2306"
# a code note's button left of its line (the window's: the strip right of the numbers): the note open, not sent, resolved
MARK = Style(color="#ffffff", bgcolor="#3574f0", bold=True)
DRAFT = Style(color="#ffffff", bgcolor="#b3ae60", bold=True)
RESOLVED = Style(color="#ffffff", bgcolor="#6f737a")
BUTTON = {"open": MARK, "draft": DRAFT, "resolved": RESOLVED}
HINT = "Ctrl+S: add · Ctrl+R: say it · Ctrl+G: the code · Ctrl+E: edit · Ctrl+D: delete · Esc: close"


def is_active(t: dict) -> bool:
    """Still to deal with: not fixed, removed, outdated or withdrawn."""
    from nspace.threads import ACTIVE, ALIASES
    st = t.get("status") or "new"
    return ALIASES.get(st, st) in ACTIVE


def mark_of(notes: list[dict]) -> str:
    """The button of a line's notes: one not sent wins, then an active one, then the settled ones."""
    if any(n.get("pending") for n in notes):
        return "draft"
    return "open" if any(is_active(n) for n in notes) else "resolved"


# the colours of the statuses and severities (the window's: the git status colours of app.css)
ST_COLOR = {"new": "#6c9ef8", "fixed": "#5f9e5f", "replied": "#e0a85a", "ignored": "#cd635f"}
SEV_COLOR = {"critical": "bold #cd635f", "blocker": "#cd635f", "major": "#e0a85a", "question": "#6c9ef8"}


def badges(t: dict) -> Text:
    """#N, the severity and the status of a note."""
    from nspace.threads import SEVERITIES, STATUSES
    out = Text()
    if t.get("number"):
        out.append(f"#{t['number']} ", "bold")
    sev = t.get("severity")
    if sev in SEVERITIES:
        out.append(f"[{SEVERITIES[sev][0]}]", SEV_COLOR.get(sev, "dim"))
        out.append(" ")
    st = t.get("status") or "new"
    out.append(f"[{STATUSES.get(st, (st,))[0]}]", ST_COLOR.get(st, "dim"))
    if t.get("review_of"):                       # a code note about a review comment
        n = t.get("review_number")
        out.append(" ↳ review" + (f" #{n}" if n else ""), REVIEW_LINK)
    if t.get("code_notes"):                      # a review comment talked over in code notes
        out.append(f" ✎{len(t['code_notes'])}", REVIEW_LINK)
    return out


REVIEW_LINK = "#6c9ef8"


# ---------------------------------------------------------------------------------------------- the diff with a cursor
def diff_rows(left: str, right: str, lt: str, rt: str) -> tuple[list[tuple], list[int]]:
    """A unified diff as rows (text, style, old line, new line) - 1-based lines, None where the row has none - and
    the rows where changes start. IDEA-like colors: added green, removed grey, changed lines blue."""
    a, b = left.split("\n"), right.split("\n")
    rows: list[tuple] = [(f"--- {lt}", "dim", None, None), (f"+++ {rt}", "dim", None, None)]
    hunks: list[int] = []
    for tag, i1, i2, j1, j2 in linediff.opcodes(a, b):       # by lines, as the window's diff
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


# the changes on the diff's vertical scrollbar, as the window's (and IDEA's): the colors of the editor's change bars
RULER = {"mod": "#43698d", "add": "#447152", "del": "#8c8c8c"}


def row_kind(style: str) -> str | None:
    """A diff row's change: added, deleted, changed (the styles diff_rows gives), None for the others."""
    return {"on #1f3a22": "add", "on grey23": "del", "grey70 on #2a3550": "mod", "on #263c66": "mod"}.get(style)


def ruler_marks(rows: list[tuple]) -> list[tuple[float, float, str]]:
    """The changes as parts of the whole: (from, to, kind), runs of rows of one kind joined."""
    out: list[list] = []
    n = max(len(rows), 1)
    for i, r in enumerate(rows):
        k = row_kind(r[1])
        if k is None:
            continue
        if out and out[-1][2] == k and out[-1][1] == i / n:
            out[-1][1] = (i + 1) / n
        else:
            out.append([i / n, (i + 1) / n, k])
    return [tuple(x) for x in out]


def ruler_renderer(marks):
    """A scrollbar renderer that paints the changes (marks() -> ruler_marks) on the track; the thumb stays on top."""
    from rich.color import Color
    from rich.segment import Segment, Segments
    from textual.scrollbar import ScrollBarRender

    class Ruler(ScrollBarRender):
        def __rich_console__(self, console, options):
            size = options.height or console.height
            bar = next(iter(super().__rich_console__(console, options)))
            segs = list(bar.segments)
            cells = [i for i, x in enumerate(segs) if x.text != "\n"]
            if len(cells) != size:
                yield bar
                return
            for a, b, kind in marks():
                lo = min(size - 1, int(a * size))
                hi = max(lo, min(size - 1, int(b * size - 1e-9)))
                for c in range(lo, hi + 1):
                    sg = segs[cells[c]]
                    if sg.style and (sg.style.reverse or sg.text.strip()):
                        continue                          # the thumb
                    segs[cells[c]] = Segment(sg.text, (sg.style or Style()) + Style(bgcolor=Color.parse(RULER[kind])))
            yield Segments(segs, new_lines=bar.new_lines)
    return Ruler


class DiffView(VerticalScroll, can_focus=True):
    """A diff tab: the rows, a cursor row (and a range with Shift) - where a code note goes - and the notes' marks."""
    BINDINGS = [Binding("up", "move(-1)", show=False), Binding("down", "move(1)", show=False),
                Binding("shift+up", "move(-1, True)", show=False), Binding("shift+down", "move(1, True)", show=False),
                Binding("pageup", "move(-20)", show=False), Binding("pagedown", "move(20)", show=False),
                Binding("home", "edge(0)", show=False), Binding("end", "edge(1)", show=False),
                Binding("left", "hscroll(-8)", show=False), Binding("right", "hscroll(8)", show=False)]
    # long lines: a horizontal scrollbar at the bottom of the tab (Left / Right, Shift+wheel), as the window's
    DEFAULT_CSS = "DiffView { padding: 0 1; overflow-x: auto; } DiffView > Static { width: auto; }"

    def __init__(self, rows: list[tuple], hunks: list[int], **kw):
        super().__init__(**kw)
        self.rows, self.hunks = rows, hunks
        self.cur = self.anchor = 2 if len(rows) > 2 else 0
        self.marks: dict[tuple, str] = {}       # (side, line) -> "open" | "draft" | "resolved"
        self.on_mark = None                      # (side, line) -> the note's window
        self.gap: tuple[int, int] | None = None  # blank rows under a row: a code note sits there

    def action_hscroll(self, d: int):
        self.scroll_to(x=max(0, min(self.max_scroll_x, self.scroll_x + d)), animate=False)

    def set_gap(self, gap):
        if gap != self.gap:
            self.gap = gap
            self.draw()

    def text_row(self, row: int) -> int:
        if self.gap:
            after, h = self.gap
            if after < row <= after + h:
                return after
            if row > after + h:
                return row - h
        return row

    def watch_scroll_y(self, old, new) -> None:
        super().watch_scroll_y(old, new)
        if self.gap:
            self.call_later(self.app.note_layout)

    def compose(self) -> ComposeResult:
        yield Static(self.render_rows(), classes="diff")

    def on_mount(self):
        self._ruler = ruler_marks(self.rows)
        self.vertical_scrollbar.renderer = ruler_renderer(lambda: self._ruler)

    def set_rows(self, rows: list[tuple], hunks: list[int]) -> bool:
        """New rows (the file changed): the cursor and the scroll stay where they were. False: nothing changed."""
        if rows == self.rows:
            return False
        self.rows, self.hunks = rows, hunks
        self._ruler = ruler_marks(rows)
        last = max(0, len(rows) - 1)
        self.cur, self.anchor = min(self.cur, last), min(self.anchor, last)
        self.draw()
        self.vertical_scrollbar.refresh()
        return True

    def render_rows(self) -> Text:
        lo, hi = sorted((self.cur, self.anchor))
        out = Text()
        for i, (text, style, old, new) in enumerate(self.rows):
            m = self.marks.get(("b", new)) if new else None
            m = m or (self.marks.get(("a", old)) if old and not new else None)
            out.append("● " if m else "  ", BUTTON.get(m) or "")
            st = style
            if lo <= i <= hi:
                st = f"{style} reverse".strip() if i == self.cur else f"{style} on {SEL_DIFF}".strip()
            out.append(f" {text}\n", st)
            if self.gap and i == self.gap[0]:
                out.append("\n" * self.gap[1])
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
        i = self.text_row(ev.y + self.scroll_offset.y)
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


def md(text: str):
    from rich.markdown import Markdown
    return Markdown(text, code_theme="monokai", hyperlinks=False)


def md_lines(console, text: str, width: int) -> list[Text]:
    """Markdown rendered into lines of a width (for a list's rows)."""
    from rich.segment import Segment
    opts = console.options.update_width(max(10, width))
    out = []
    for line in Segment.split_and_crop_lines(console.render(md(text), opts), max(10, width), pad=False):
        t = Text()
        for seg in line:
            if not seg.control:
                t.append(seg.text, seg.style)
        out.append(t)
    while out and not out[-1].plain.strip():
        out.pop()
    return out


class NoteInput(TextArea):
    def __init__(self, **kw):
        super().__init__(soft_wrap=True, **kw)          # a long line wraps: it does not run off the field's edge


class NoteBox(Vertical):
    """The note: the place, the code, every message (the ones not sent marked: Edit / Delete the one chosen), the
    answer field. Ctrl+S adds (it waits with the other notes until sent) and closes; Esc closes. It sits under the
    note's line in the code (the code above it, the rest below in the editor), or in a window from the panel."""
    BINDINGS = [Binding("escape", "close", show=False), Binding("ctrl+shift+d", "discuss", show=False)]
    DEFAULT_CSS = """
    NoteBox { height: auto; max-height: 24; border: round $accent; background: $panel; padding: 0 1; }
    NoteBox #nw-head { height: auto; }
    NoteBox #nw-code { height: auto; max-height: 6; background: $surface; color: $text-muted; }
    NoteBox #nw-msgs { height: auto; max-height: 14; border: none; padding: 0; }
    NoteBox NoteInput { height: 5; }
    NoteBox #nw-hint { height: auto; color: $text-muted; }
    NoteBox.rec NoteInput { border: tall #e06c75; }
    NoteBox Horizontal { height: auto; }
    NoteBox Button { margin-right: 1; }
    """

    def __init__(self, thread_id: str | None = None, place: dict | None = None, on_close=None, **kw):
        super().__init__(**kw)
        self.thread_id, self.place, self.on_close = thread_id, place, on_close
        self.editing: int | None = None
        self.rec = False                             # Ctrl+R: the note is being said aloud
        self.tab_key: str | None = None             # inline: the tab it belongs to (it goes when another is shown)

    def thread(self) -> dict | None:
        return self.app.note_by_id(self.thread_id) if self.thread_id else None

    def compose(self) -> ComposeResult:
        yield Static("", id="nw-head")
        yield Static("", id="nw-code")
        yield OptionList(id="nw-msgs")
        yield NoteInput(id="nw-new")
        yield Static(HINT, id="nw-hint")
        with Horizontal():
            yield Button("Add (Ctrl+S)", id="nw-add", variant="primary", compact=True)
            yield Button("Edit (Ctrl+E)", id="nw-edit", compact=True)
            yield Button("Delete… (Ctrl+D)", id="nw-drop", compact=True)
            yield Button("Status…", id="nw-status", compact=True)
            yield Button("Severity…", id="nw-sev", compact=True)
            yield Button("Discuss with agent (Ctrl+Shift+D)", id="nw-discuss", compact=True)
            yield Button("Go to code (Ctrl+G)", id="nw-go", compact=True)
            yield Button("Close (Esc)", id="nw-close", compact=True)

    def on_mount(self):
        self.redraw()
        self.query_one("#nw-new").focus()

    def close(self):
        if self.rec:                                 # closed while recording: the recording is dropped
            self.rec = False
            self.app.run_worker(self.app.core.voice_cancel(), group="note-voice")
        if self.on_close:
            self.on_close()

    async def on_ctrl_r(self):
        """Ctrl+R: the note said aloud. Again: the recording ends; it is recognized and goes into the note by itself
        (not sent: it waits with the others) - nothing more to do. Esc while recording drops it."""
        app = self.app
        hint = self.query_one("#nw-hint", Static)
        try:
            if not self.rec:
                await app.core.note_voice_start()
                self.rec = True
                self.add_class("rec")
                hint.update(Text.assemble(("● Recording…", "bold #e06c75"), "  Ctrl+R: done · Esc: cancel"))
                return
            self.rec = False
            p = self.place
            place = {k: p.get(k) for k in ("path", "line", "end_line", "selection", "rev", "side", "kind", "review_of")} if p else None
            await app.core.note_voice_stop(self.thread_id, place, app.project)
            app.notify("The note is being recognized: it goes into CodeNotes by itself")
            self.close()
        except Exception as e:  # noqa: BLE001
            self.rec = False
            self.remove_class("rec")
            app.notify(f"Voice: {e}", severity="error")

    def on_resize(self):
        if self.id == "note-inline":
            self.app.note_layout()

    def redraw(self):
        t = self.thread()
        if self.thread_id and t is None:
            return self.close()
        head = self.query_one("#nw-head", Static)
        code = self.query_one("#nw-code", Static)
        ol = self.query_one("#nw-msgs", OptionList)
        keep = ol.highlighted
        ol.clear_options()
        if t:
            kind = f"Review · {t.get('source') or ''}" if t.get("kind") == "review" else "Code note"
            head.update(Text.assemble((kind, "bold"), "  ", badges(t), "  ", (where(t), "underline #6c9ef8"),
                                      (f" · {t['pending']} not sent" if t.get("pending") else "", "#e0a85a")))
            snip = (t.get("anchor") or {}).get("snippet") or (t.get("anchor") or {}).get("selection") or ""
            msgs = t.get("messages") or []
            for m in msgs:
                top = Text.assemble((who(m), "bold"), " ", (_when(m.get("created_at")), "dim"),
                                    ("  not sent", "bold #e0a85a") if m.get("draft") else "")
                # a sent message's text as markdown; one not sent as typed (it is still being edited)
                body = Text(m.get("text") or "") if m.get("draft") else md(m.get("text") or "")
                ol.add_option(Option(Group(top, body)))
            if msgs:
                ol.highlighted = min(keep, len(msgs) - 1) if keep is not None else len(msgs) - 1
        else:
            p = self.place or {}
            rv = self.app.note_by_id(p["review_of"]) if p.get("review_of") else None
            head.update(Text.assemble(("New review note" if p.get("kind") == "review" else
                                       "New code note about a review comment" if rv else "New code note", "bold"), "  ",
                                      f"{os.path.basename(p.get('path') or '')}:{p.get('line')}"
                                      + (f"-{p['end_line']}" if (p.get("end_line") or 0) > (p.get("line") or 0) else ""),
                                      ("  (the old side of the diff)", "dim") if p.get("side") == "a" else ""))
            snip = p.get("selection") or ""
            if rv:                                   # the comment it talks over, above the field
                m = next((x for x in rv.get("messages") or [] if x.get("text")), {})
                snip = f"{m.get('author') or 'reviewer'}: {m.get('text') or ''}"
        code.update(Text(snip.rstrip()[:600]))
        code.display = bool(snip.strip())
        ol.display = bool(t and t.get("messages"))
        for b in ("#nw-edit", "#nw-drop", "#nw-go"):
            self.query_one(b).display = bool(t)
        for b in ("#nw-status", "#nw-sev"):
            self.query_one(b).display = bool(t)
        dis = self.query_one("#nw-discuss", Button)
        dis.display = bool(t and (t.get("kind") == "review" or t.get("review_of")))
        if t and t.get("kind") == "review":
            dis.label = ("Its code note" if t.get("code_notes") else "Discuss with agent") + " (Ctrl+Shift+D)"
        elif t and t.get("review_of"):
            dis.label = "Review comment (Ctrl+Shift+D)"
        if self.editing is None:
            self.query_one("#nw-add", Button).label = self.add_label()

    def add_label(self) -> str:
        """What Add does: a new note, or an answer in the thread."""
        return "Add answer (Ctrl+S)" if self.thread_id else "Add note (Ctrl+S)"

    # keys of the note while the focus is in it (they win over the IDE's Ctrl+G / Ctrl+E / Ctrl+D: tui.own_key)
    def on_ctrl_g(self):
        self.act("nw-go")

    def on_ctrl_e(self):
        self.act("nw-edit")

    def on_ctrl_d(self):
        self.act("nw-drop")

    def _msg(self) -> dict | None:
        t = self.thread()
        ol = self.query_one("#nw-msgs", OptionList)
        if not t or ol.highlighted is None:
            return None
        msgs = t.get("messages") or []
        return msgs[ol.highlighted] if ol.highlighted < len(msgs) else None

    def action_close(self):
        if self.rec:                                 # Esc while recording: the recording goes, the note stays
            self.rec = False
            self.remove_class("rec")
            self.query_one("#nw-hint", Static).update("Recording cancelled · " + HINT)
            self.app.run_worker(self.app.core.voice_cancel(), group="note-voice")
            return
        if self.editing is not None:
            self.editing = None
            self.query_one("#nw-new", TextArea).text = ""
            self.query_one("#nw-add", Button).label = self.add_label()
            return
        self.close()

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
                if self.editing is not None:              # a message not sent, changed: the note stays open
                    await app.core.note_edit(self.thread_id, self.editing, text)
                    self.editing = None
                    self.query_one("#nw-add", Button).label = self.add_label()
                    ta.text = ""
                    await app.notes_load()
                    return self.redraw()
                if self.thread_id:
                    await app.core.note_message(self.thread_id, text)
                else:
                    p = self.place
                    r = await app.core.note_new(app.project, p["path"], p["line"], p.get("end_line"), text,
                                                p.get("selection"), p.get("rev"), p.get("side"), p.get("kind") or "code",
                                                p.get("review_of"))
                    self.thread_id, self.place = r["id"], None
                ta.text = ""
                await app.notes_load()
                app.notify("Note added: it waits in CodeNotes → Pending until you send them (Ctrl+E, 5)")
                self.close()                              # added: the note gets out of the way
            except Exception as e:  # noqa: BLE001
                app.notify(f"Note: {e}", severity="error")
        self.app.run_worker(go(), group="note-add")

    def on_button_pressed(self, ev: Button.Pressed):
        ev.stop()
        self.act(ev.button.id)

    def act(self, b: str):
        t, m = self.thread(), self._msg()
        if b in ("nw-edit", "nw-drop") and t and not (m and m.get("draft")):   # the chosen one, or the last not sent
            m = next((x for x in reversed(t.get("messages") or []) if x.get("draft")), m)
        if b == "nw-add":
            return self.action_add()
        if b == "nw-close":
            return self.close()
        if b == "nw-go" and t:
            self.close()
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
            if not t.get("sent") and len(t.get("messages") or []) <= 1:     # its only message: the note itself goes
                return self.app.notes_ask(f"Delete the note at {where(t)}? It was not sent.",
                                          lambda: self.app.core.note_delete(t["id"]), after=self.close)
            return self.app.notes_ask("Delete this message? It was not sent.",
                                      lambda: self.app.core.note_drop(t["id"], m["id"]), after=self.redraw)
        if b == "nw-status" and t:
            return self.app.note_pick(t, "status")
        if b == "nw-sev" and t:
            return self.app.note_pick(t, "severity")
        if b == "nw-discuss" and t:
            return self.app.note_discuss(t)

    def action_discuss(self):
        """Ctrl+Shift+D (where the terminal tells it from Ctrl+D; else the button): a review note - its code note,
        talk it over with the agent; a code note about one - that review note."""
        self.act("nw-discuss")

    def ns_context(self) -> dict:
        t = self.thread()
        return ({"window": "Code note", "note": t["id"], "number": t.get("number"), "status": t.get("status"),
                 "severity": t.get("severity"), "kind": t.get("kind"), "at": where(t), "not_sent": t.get("pending", 0)}
                if t else {"window": "New code note", "at": f"{(self.place or {}).get('path')}:{(self.place or {}).get('line')}"})


class NoteScreen(ModalScreen):
    """The note in a window of its own (from the CodeNotes panel: Enter or a double click)."""
    BINDINGS = [Binding("escape", "close", show=False)]
    DEFAULT_CSS = """
    NoteScreen { align: center middle; background: $background 40%; }
    NoteScreen NoteBox { width: 96; max-width: 95%; max-height: 90%; }
    NoteScreen NoteBox #nw-msgs { max-height: 22; }
    """

    def __init__(self, thread_id: str | None = None, place: dict | None = None):
        super().__init__()
        self.box = NoteBox(thread_id, place, on_close=lambda: self.dismiss(None))

    def compose(self) -> ComposeResult:
        yield self.box

    def redraw(self):
        self.box.redraw()

    def action_close(self):
        self.box.action_close()

    async def on_ctrl_s(self):
        self.box.action_add()

    def ns_context(self) -> dict:
        return self.box.ns_context()


# ---------------------------------------------------------------------------------------------- the panel
TABS = [("pending", "Pending", "code"), ("notes", "Notes", "code"), ("rpending", "Review pending", "review"),
        ("review", "Review", "review")]


ACTIVE_CHIP = " Active only "


def tab_rows(data: dict, tab: str, active: bool = False) -> list[dict]:
    """A tab's notes; active: of Notes and Review only the active ones."""
    code, review = data.get("code") or [], data.get("review") or []
    rows = {"pending": [t for t in code if t.get("pending")], "notes": [t for t in code if t.get("sent")],
            "rpending": [t for t in review if t.get("pending")], "review": review}[tab]
    return [t for t in rows if is_active(t)] if active and tab in ("notes", "review") else rows


class TabBar(Static):
    def on_click(self, ev: events.Click):
        x = 0
        view = self.parent
        for tid, title, _ in TABS:
            w = len(title) + 4 + len(str(len(tab_rows(view.app_.notes_data, tid, view.active))))
            if x <= ev.x < x + w:
                return view.set_tab(tid)
            x += w
        if x <= ev.x < x + len(ACTIVE_CHIP):
            view.action_active()


class NotesList(OptionList):
    """The notes: a click picks one, a double click opens it; the ✕ at the right of its first line deletes a pending
    one (asked first)."""

    async def _on_click(self, ev: events.Click) -> None:
        ev.prevent_default()                            # OptionList's own click would open the note at once
        i = ev.style.meta.get("option")
        if i is None or self._options[i].disabled:
            return
        self.highlighted = i
        y = ev.y + int(self.scroll_offset.y)
        first_line = 0 <= y < len(self._lines) and self._lines[y][1] == 0
        view = self.parent
        if first_line and ev.x >= self.scrollable_content_region.width - 3 and view.tab in ("pending", "rpending"):
            return view.action_delete()
        if ev.chain >= 2:
            view.action_open()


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
                Binding("g", "go", show=False), Binding("s", "send_or_status", show=False),
                Binding("i", "severity", show=False), Binding("a", "active", show=False),
                Binding("d", "discuss", show=False), Binding("escape", "leave", show=False)]

    def __init__(self, app_):
        super().__init__()
        self.app_ = app_
        self.tab: str | None = None
        self.picked = False
        self.rows: list[dict] = []
        self.rows_shown: list[dict] = []        # the rows of the list as drawn (the chosen one is found again by id)
        self.active = False                     # only the active notes (A)

    def compose(self) -> ComposeResult:
        yield TabBar("", id="cn-tabs")
        yield NotesList(id="cn-list")
        with Horizontal(id="cn-bottom"):                 # under the notes, on the right: towards the middle of the screen
            yield Static("not sent yet", id="cn-wait")
            # on every tab (not only on Pending), a button for each kind, saying what goes where (as the window's)
            yield Button("", id="cn-send-code", compact=True)
            yield Button("", id="cn-send-review", compact=True)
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
        self.rows_shown = []                    # another tab: its first note
        self.draw()
        self.query_one("#cn-list").focus()

    def action_tab(self, d: int):
        ids = [x[0] for x in TABS]
        self.set_tab(ids[(ids.index(self.tab or "notes") + d) % len(ids)])

    def draw(self):
        if not self.is_mounted:
            return
        d = self.app_.notes_data
        if self.tab is None:          # the default only the first time: a note changed does not switch the tab
            self.tab = self.default_tab()
        bar = Text()
        for tid, title, _ in TABS:
            n = len(tab_rows(d, tid, self.active))
            bar.append(f" {title} {n} ", "bold reverse" if tid == self.tab else ("" if n else "dim"))
            bar.append(" ")
        bar.append(ACTIVE_CHIP, "bold reverse" if self.active else "dim")
        self.query_one("#cn-tabs", Static).update(bar)
        self.rows = tab_rows(d, self.tab, self.active)
        pend = self.tab in ("pending", "rpending")
        code, review = len(tab_rows(d, "pending")), len(tab_rows(d, "rpending"))
        self.query_one("#cn-bottom").display = bool(code or review)
        kind = TABS[[x[0] for x in TABS].index(self.tab)][2]
        for k, n, what in (("code", code, "code notes"), ("review", review, "review answers")):
            b = self.query_one(f"#cn-send-{k}", Button)
            b.display = bool(n)
            b.label = f"Send {what} ({n}) → agent"
            b.variant = "primary" if k == kind or not (code and review) else "default"
        self.query_one("#cn-keys", Static).update(
            "Enter / double click: open · Del or ✕: delete · G: go to the code · S: send · ←→ tabs" if pend
            else "Enter / double click: open · S: status · I: severity · A: active only · G: go to the code · "
                 "D: talk a review comment over with the agent · ←→ tabs")
        ol = self.query_one("#cn-list", OptionList)
        keep = ol.highlighted
        # the chosen note stays chosen, and the list where it was (the rows are by number: the note does not move)
        sel_id = self.rows_shown[keep]["id"] if keep is not None and keep < len(self.rows_shown) else None
        scroll = ol.scroll_offset.y
        ol.clear_options()
        if not self.rows:
            self.rows_shown = []
            svc = self.app_.core.service and self.app_.core.service.connected
            msg = ("Code notes need the nspace service" if not svc else
                   "Nothing waits to be sent. A note: Ctrl+Q, W or a right click on the code" if pend else
                   "No active notes here (A: show all)" if self.active else
                   "No review notes for this branch (a plugin collects them)" if self.tab == "review" else
                   "No notes on this branch yet: Ctrl+Q, W or a right click on the code")
            ol.add_option(Option(Text(msg, style="dim"), disabled=True))
            return
        for t in self.rows:
            msgs = t.get("messages") or []
            first = next((m for m in msgs if (m.get("text") or "").strip()), {})
            text = " · ".join(m["text"] for m in msgs if m.get("draft")) if pend else first.get("text") or ""
            mark = ("✎", "#e0a85a") if t.get("pending") else ("●", "#3574f0") if is_active(t) else ("✓", "dim")
            last = [m for m in msgs if not m.get("draft")][-1:]
            w = max(20, ol.scrollable_content_region.width or 40)
            l1 = Text.assemble(mark, " ", badges(t), " ", (where(t), "underline #6c9ef8"), "  ",
                               (f"{len(msgs)} msg{'' if len(msgs) == 1 else 's'}"
                                + (f" · {t['pending']} not sent" if t.get("pending") else "")
                                + (" · agent answered" if last and last[0].get("role") == "agent" else ""), "dim"))
            l1.truncate(w - 3, overflow="ellipsis")
            l1.pad_right(w - 3 - l1.cell_len)
            x = (" ✕", "bold #e06c75") if pend else ("  ", "")
            who_ = f"{first.get('author')}: " if t.get("kind") == "review" and first.get("author") else ""
            if pend:                            # not sent: as typed
                body = Text.assemble((who_, "bold"), text.strip())
                lines = body.wrap(self.app.console, w - 2)[:7]
            else:                               # sent: as markdown, up to 7 lines of it
                lines = md_lines(self.app.console, (f"**{who_.strip()}** " if who_ else "") + text.strip()[:3000], w - 2)[:7]
            ol.add_option(Option(Text.assemble(l1, x, "\n", Text("\n").join(Text("  ") + ln for ln in lines))))
        at = next((i for i, t in enumerate(self.rows) if t["id"] == sel_id), None)
        ol.highlighted = at if at is not None else min(keep or 0, len(self.rows) - 1)
        self.rows_shown = list(self.rows)
        ol.scroll_to(y=scroll, animate=False, immediate=True)
        ol.scroll_to_highlight()

    def current(self) -> dict | None:
        ol = self.query_one("#cn-list", OptionList)
        return self.rows[ol.highlighted] if self.rows and ol.highlighted is not None and ol.highlighted < len(self.rows) else None

    def on_resize(self):
        self.draw()

    def on_option_list_option_selected(self, ev):         # Enter: the note in a window
        t = self.current()
        if t:
            self.app_.open_note(t["id"], window=True)

    def action_open(self):
        t = self.current()
        if t:
            self.app_.open_note(t["id"], window=True)

    def action_go(self):
        t = self.current()
        if t:
            self.app_.note_go(t)

    def action_discuss(self):
        """D: a review note's code note (talk it over with the agent); a code note's review note."""
        t = self.current()
        if t:
            self.app_.note_discuss(t)

    def action_send_or_status(self):
        """S: in the pending tabs - send them; in the others - the note's status."""
        if self.tab in ("pending", "rpending"):
            return self.action_send()
        t = self.current()
        if t:
            self.app_.note_pick(t, "status")

    def action_severity(self):
        t = self.current()
        if t:
            self.app_.note_pick(t, "severity")

    def action_active(self):
        self.active = not self.active
        self.draw()
        self.app_.notify("CodeNotes: only the active ones (new, replied, ignored)" if self.active else "CodeNotes: all")

    def action_delete(self):
        t = self.current()
        if not t:
            return
        core = self.app_.core
        if self.tab not in ("pending", "rpending"):
            return self.app_.notify("A note that was sent is not deleted: S sets its status (withdrawn, fixed, …)")
        if t.get("sent"):
            drafts = [m for m in t.get("messages") or [] if m.get("draft")]

            async def drop():
                for m in drafts:
                    await core.note_drop(t["id"], m["id"])
            return self.app_.notes_ask(f"Delete {len(drafts)} answer{'' if len(drafts) == 1 else 's'} not sent at {where(t)}? "
                                       "The thread stays.", drop)
        self.app_.notes_ask(f"Delete the note at {where(t)}? It was not sent.", lambda: core.note_delete(t["id"]))

    def action_send(self, kind: str | None = None):
        """The code notes or the review answers not sent yet, to the agent: the kind given (its button), else the
        pending tab's."""
        if kind is None:
            if self.tab not in ("pending", "rpending") or not self.rows:
                return
            kind = "review" if self.tab == "rpending" else "code"
        if not tab_rows(self.app_.notes_data, "rpending" if kind == "review" else "pending"):
            return
        app = self.app_
        was = self.tab

        async def go():
            try:
                r = await app.core.notes_send(app.project, kind)
                what = "review answer" if kind == "review" else "code note"
                app.notify(f"{r['sent']} {what}{'' if r['sent'] == 1 else 's'} sent to {r['session']}")
                if was == ("rpending" if kind == "review" else "pending"):    # its tab is empty: the one with what is left
                    self.picked = False
                    self.tab = None                    # sent from another tab: the user stays there
                await app.notes_load()
            except Exception as e:  # noqa: BLE001
                app.notify(f"Send: {e}", severity="error")
        app.run_worker(go(), group="notes-send")

    def on_button_pressed(self, ev: Button.Pressed):
        if ev.button.id in ("cn-send-code", "cn-send-review"):
            self.action_send(ev.button.id.rsplit("-", 1)[1])

    def action_leave(self):
        ed = self.app_.active_editor()
        if ed:
            ed.focus()

    def ns_context(self) -> dict:
        t = self.current()
        return {"panel": "CodeNotes", "tab": dict((x[0], x[1]) for x in TABS)[self.tab or "notes"], "active_only": self.active,
                **({"selected_note": t["id"], "number": t.get("number"), "status": t.get("status"),
                    "severity": t.get("severity"), "at": where(t), "kind": t.get("kind"),
                    "not_sent": t.get("pending", 0)} if t else {})}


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
                by: dict = {}
                for n in self._notes_of(t.path):
                    s = ((n.get("anchor") or {}).get("start") or {}).get("line")
                    if s is not None and (n.get("anchor") or {}).get("side") != "a":
                        by.setdefault(s, []).append(n)
                marks = {k: mark_of(v) for k, v in by.items()}
                t.widget.set_note_marks(marks, lambda line, path=t.path: self.note_at(path, line, None))
            elif isinstance(t.widget, DiffView):
                by = {}
                for n in self._notes_of(self._diff_path(t)):
                    a = n.get("anchor") or {}
                    s = (a.get("start") or {}).get("line")
                    if s is not None:
                        by.setdefault(("a" if a.get("side") == "a" else "b", s + 1), []).append(n)
                t.widget.marks = {k: mark_of(v) for k, v in by.items()}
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

    def note_discuss(self, t: dict):
        """A review note: its code note - the newest one about it, or a new one at its place - where the user talks
        the comment over with the agent; a code note about a review note: that review note."""
        if t.get("kind") != "review":
            if t.get("review_of") and self.note_by_id(t["review_of"]):
                return self.open_note(t["review_of"], window=True)
            return self.notify("This note is not about a review comment")
        mine = [self.note_by_id(i) for i in t.get("code_notes") or []]
        mine = [c for c in mine if c]
        if mine:
            return self.open_note(max(mine, key=lambda c: c.get("updated_at") or 0)["id"], window=True)
        a = t.get("anchor") or {}
        if not a.get("path"):
            return self.notify("This review comment has no place in the code")
        line = (a.get("start") or {}).get("line", 0) + 1
        end = (a.get("end") or a.get("start") or {}).get("line", 0) + 1
        self.open_note(None, {"path": a["path"], "line": line, "end_line": end, "kind": "code", "review_of": t["id"]},
                       window=True)

    def open_note(self, thread_id: str | None = None, place: dict | None = None, window: bool = False):
        """In the code: the note goes under its line - the code above it, the rest in the editor (it breaks the lines,
        it covers none); from the panel (window): in a window of its own."""
        if isinstance(self.screen, NoteScreen):
            self.screen.dismiss(None)
        self.note_close_inline()
        t = self.tabs.get(self.active or "")
        th = self.note_by_id(thread_id) if thread_id else None
        if not window and t and (th or place):
            a = (th or {}).get("anchor") or {}
            line0 = ((a.get("end") or a.get("start") or {}).get("line") if th else (place.get("end_line") or place["line"]) - 1)
            side = a.get("side") if th else place.get("side")
            path = a.get("path") if th else place.get("path")
            here = (t.path if isinstance(t.widget, TextArea) else self._diff_path(t) if isinstance(t.widget, DiffView) else None)
            if line0 is not None and path and here and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(here)):
                return self._note_inline(t, thread_id, place, line0, side)
        self.push_screen(NoteScreen(thread_id, place))

    def _note_inline(self, t, thread_id, place, line0: int, side):
        """The note under its line: the editor leaves blank rows there (a gap) and the note sits in them."""
        w = t.widget
        if isinstance(w, TextArea):
            try:
                doc = w.document.get_line(line0)
                row = w.wrapped_document.location_to_offset((line0, len(doc))).y      # its last wrapped row
            except Exception:  # noqa: BLE001
                row = line0
        else:
            row = next((k for k, r in enumerate(w.rows) if (r[3] if side != "a" else r[2]) == line0 + 1), None)
            if row is None:
                return self.push_screen(NoteScreen(thread_id, place))
        box = NoteBox(thread_id, place, on_close=self.note_close_inline, id="note-inline")
        box.tab_key, box.row = self.active, row
        box.styles.position = "absolute"
        box.styles.overlay = "screen"
        y = w.scroll_offset.y
        if not y <= row < y + max(3, w.scrollable_content_region.height - 12):    # the line in sight, room under it
            w.scroll_to(y=max(0, row - 3), animate=False)
        self.query_one("#center").mount(box)
        self.call_after_refresh(self.note_layout)

    def note_layout(self):
        """The inline note: the gap in the editor as tall as the note, the note in the gap (it follows the scroll)."""
        box = next(iter(self.query("#note-inline")), None)
        t = self.tabs.get(getattr(box, "tab_key", None) or "") if box else None
        if not box or not t or not box.is_mounted:
            return
        w = t.widget
        h = box.outer_size.height
        if not h:
            return self.call_after_refresh(self.note_layout)
        w.set_gap((box.row, h))
        r, c = w.region, self.query_one("#center").region        # the offset counts from the note's parent
        g = w.gutter_width if isinstance(w, TextArea) else 0
        row = w.view_row(box.row) if hasattr(w, "view_row") else box.row     # the agent's note above it counted
        y = r.y + row + 1 - int(w.scroll_offset.y)
        y = max(r.y, min(y, r.bottom - h))                 # it stays in the editor when its line scrolls away
        box.styles.width = max(30, r.width - g - 1)
        box.styles.offset = (r.x + g - c.x, y - c.y)

    def note_close_inline(self):
        for b in self.query("#note-inline"):
            back = b.has_focus_within
            t = self.tabs.get(getattr(b, "tab_key", None) or "")
            if t and hasattr(t.widget, "set_gap"):
                t.widget.set_gap(None)
            b.remove()
            if back:
                ed = self.active_editor()
                if ed:
                    self.call_after_refresh(ed.focus)

    def note_tab_changed(self):
        """Another tab shown: the inline note of the one before goes."""
        for b in self.query("#note-inline"):
            if getattr(b, "tab_key", None) != self.active:
                self.note_close_inline()

    def note_pick(self, t: dict, what: str):
        """The note's status or severity, chosen from a list (the note's own ticked)."""
        from nspace.threads import SEVERITIES, STATUSES
        if what == "status":
            items, cur = [{"id": k, "label": v[0], "title": v[1]} for k, v in STATUSES.items()], t.get("status") or "new"
        else:
            items = [{"id": k, "label": v[0], "title": v[1]} for k, v in SEVERITIES.items()] + \
                    [{"id": "", "label": "None", "title": "no severity"}]
            cur = t.get("severity") or ""

        async def src(q):
            return [x for x in items if not q or q.lower() in (x["label"] + " " + x["title"]).lower()]

        def render(x, q):
            return Text.assemble(("✓ " if x["id"] == cur else "  ", "bold"), (x["label"], "bold"), ("  " + x["title"], "dim"))

        async def take(x):
            try:
                if what == "status":
                    await self.core.note_status(t["id"], x["id"])
                else:
                    await self.core.note_severity(t["id"], x["id"] or None)
                await self.notes_load()
                self.notify(f"#{t.get('number') or ''} {where(t)}: {x['label']}")
            except Exception as e:  # noqa: BLE001
                self.notify(str(e), severity="error")
        self._pick(f"#{t.get('number') or ''} {'Status' if what == 'status' else 'Severity'}", src, render, take)

    def note_go(self, t: dict):
        a = t.get("anchor") or {}
        if not a.get("path"):
            return self.notify("This note has no place in the code")
        line = ((a.get("start") or {}).get("line") or 0) + 1

        async def go():
            try:
                await self.core.open_tab(a["path"], line, 1)
            except Exception as e:  # noqa: BLE001
                self.notify(f"Go to the code: {e}", severity="error")
        self.run_worker(go(), group="note-go")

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

    def note_dictated(self, d: dict):
        """A note said aloud has been recognized: it is in the list now."""
        if d.get("error"):
            return self.notify(f"The note: {d['error']}", severity="error")
        if not d.get("text"):
            return self.notify("The recording was too short: no note" if d.get("skipped") == "too short"
                               else "No speech recognized: no note", severity="warning")
        self.notify(f"Note: “{d['text'][:80]}” - it waits in CodeNotes until you send them")
        self.notes_reload()

    def action_note_add(self, kind: str = "code"):
        """Ctrl+Q, W: a code note on the caret's line or the selection (it waits in CodeNotes until sent)."""
        p = self.note_place()
        if not p:
            return self.notify("A code note goes on a line of a file or of a diff: put the caret there (or select the lines)")
        if not (self.core.service and self.core.service.connected):
            return self.notify("Code notes need the nspace service", severity="warning")
        self.open_note(None, {**p, "kind": kind})

    def note_menu(self):
        """The right click on the code: a note here, the notes on this line, the code's actions."""
        p = self.note_place()
        items = [{"t": "Add Code Note… (Ctrl+Q, W)", "do": "add"}, {"t": "Add Review Note…", "do": "review"}]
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
            if d == "review":
                return self.action_note_add("review")
            if isinstance(d, tuple):
                return self.open_note(d[1])
            if d == "panel":
                return self.action_code_notes()
            return self.run_action(d)                # a coroutine: _pick runs it (it was dropped, nothing happened)
        self._pick("Code", src, lambda x, q: Text(x["t"]), take)

    def action_code_notes(self):
        from nspace.ide.tui_host import PanelSpec
        if "code.notes" not in self.plugins.panels_:
            self.plugins.panels_["code.notes"] = PanelSpec("code.notes", "CodeNotes", lambda api, **a: NotesView(self),
                                                           "", None, "left")
        self.show_panel("code.notes")
