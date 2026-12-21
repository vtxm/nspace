"""TLA+ in the terminal IDE, as in the window: SANY's problems are the editor's diagnostics (the status line's count,
F2), the backend checks a spec when it is saved; the TLC panel (bottom) model-checks the active tab's spec with its
<Spec>.cfg, the output streams in, a click on "line L, col C of module M" opens that place (n: the next one).
Keys in the panel: r runs TLC (again), Ctrl+C stops it, Esc back to the editor. Commands: TLA+: Check the Spec
(SANY), TLA+: Model-Check with TLC, TLA+: Stop TLC (Ctrl+Shift+A finds them).
"""
from __future__ import annotations

import os
import re

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import RichLog, Static

LOC = re.compile(r"line (\d+), col(?:umn)? (\d+)(?: to line (\d+), col(?:umn)? (\d+))? of module (\w+)")


def line_text(ln: str) -> tuple[Text, list[tuple[str, int, int]]]:
    """A line of TLC's output: its places clickable (meta tla_loc), errors red, state headers bold."""
    base = "bold red" if ln.startswith("Error:") else "bold" if re.match(r"State \d+:", ln) else ""
    t, locs, at = Text(style=base), [], 0
    for m in LOC.finditer(ln):
        t.append(ln[at:m.start()])
        loc = (m.group(5), int(m.group(1)), int(m.group(2)))
        locs.append(loc)
        t.append(m.group(0), style=Style.parse("underline #6c9ef8") + Style(meta={"tla_loc": loc}))
        at = m.end()
    t.append(ln[at:])
    return t, locs


class TlcView(Vertical):
    DEFAULT_CSS = """
    TlcView { height: 1fr; }
    TlcView #tlc-head { height: auto; padding: 0 1; background: $panel; }
    TlcView RichLog { height: 1fr; padding: 0 1; background: $surface; }
    """
    BINDINGS = [Binding("ctrl+c", "stop", show=False, priority=True), Binding("r", "run", show=False),
                Binding("n", "next_loc", show=False), Binding("escape", "leave", show=False)]

    def __init__(self, tui):
        super().__init__()
        self.tui = tui
        self.run_id: str | None = None
        self.dir: str | None = None
        self.last: dict = {}
        self.part = ""
        self.locs: list[tuple[str, int, int]] = []
        self.li = -1

    def compose(self) -> ComposeResult:
        yield Static("TLA+ · TLC model-checks the spec of the active tab with its <Spec>.cfg · r: run", id="tlc-head")
        yield RichLog(id="tlc-log", max_lines=20000, wrap=True, markup=False, highlight=False, auto_scroll=True)

    def on_mount(self):
        self.query_one("#tlc-log").can_focus = True
        self.tui.backend.on("tlc.out", self._out)
        self.tui.backend.on("tlc.exit", self._exit)

    def focus_target(self):
        return self.query_one("#tlc-log")

    def ns_context(self) -> dict:
        tail = [str(x.text) for x in self.query_one("#tlc-log", RichLog).lines[-20:]]
        return {"panel": "TLC", "spec": self.last.get("file"), "output_tail": "\n".join(tail)[-2500:]}

    def head(self, text):
        self.query_one("#tlc-head", Static).update(text)

    def _write(self, text: str):
        log = self.query_one("#tlc-log", RichLog)
        lines = (self.part + text).split("\n")
        self.part = lines.pop()
        for ln in lines:
            t, locs = line_text(ln)
            self.locs += locs
            log.write(t)

    def _out(self, d):
        if self.is_attached and d and d.get("id") == self.run_id:
            self._write(d.get("text") or "")

    def _exit(self, d):
        if not self.is_attached or not d or d.get("id") != self.run_id:
            return
        if self.part:
            self._write("\n")
        self.run_id = None
        s = d.get("summary") or {}
        ok = s.get("result") == "ok"
        counts = f" · {s['generated']} states generated, {s['distinct']} distinct" if s.get("distinct") is not None else ""
        self.head(Text.assemble((("✓ " if ok else "✗ ") + (s.get("message") or f"TLC exit {d.get('code')}"),
                                 "bold green" if ok else "bold red"), (counts, "dim"), ("  · r: again", "dim")))
        self.tui.ui.notify(f"TLC: {s.get('message') or 'exit ' + str(d.get('code'))}",
                           severity="information" if ok else "warning")

    async def run(self, file: str | None = None, cfg: str | None = None):
        file = file or spec_of(self.tui)
        if not file:
            return self.head(Text("TLC: open a .tla spec (or its .cfg) first", style="yellow"))
        if self.run_id:
            await self.action_stop()
        self.query_one("#tlc-log", RichLog).clear()
        self.part, self.locs, self.li = "", [], -1
        try:
            r = await self.tui.backend.call("tlc", {"file": file, **({"cfg": cfg} if cfg else {})})
        except Exception as e:  # noqa: BLE001
            return self.head(Text(str(e), style="red"))
        self.run_id, self.dir, self.last = r["id"], r["dir"], {"file": file, "cfg": cfg}
        self.head(Text.assemble(("⏳ ", "yellow"), r.get("cmd", ""), ("  · Ctrl+C: stop", "dim")))

    async def action_run(self):
        await self.run(self.last.get("file"), self.last.get("cfg"))

    async def action_stop(self):
        if self.run_id:
            await self.tui.backend.call("stop", {"id": self.run_id})

    def open_loc(self, loc):
        mod, line, col = loc
        if self.dir:
            self.app.run_worker(self.tui.editor.open(os.path.join(self.dir, f"{mod}.tla"), line), group="tla-open")

    def action_next_loc(self):
        if self.locs:
            self.li = (self.li + 1) % len(self.locs)
            self.open_loc(self.locs[self.li])

    def on_click(self, ev) -> None:
        loc = (ev.style.meta or {}).get("tla_loc") if ev.style else None
        if loc:
            ev.stop()
            self.open_loc(loc)

    def action_leave(self):
        ed = self.app.active_editor()
        if ed:
            ed.focus()


def spec_of(tui) -> str | None:
    h = tui.editor.here() or {}
    f = h.get("file")
    return f if f and f.lower().endswith((".tla", ".cfg")) else None


def activate(tui):
    tui.panels.register("tla.tlc", title="TLC", area="bottom", create=lambda api, **a: TlcView(api))

    async def view() -> TlcView | None:
        import asyncio
        tui.panels.show("tla.tlc")
        for _ in range(50):                                # made on first use: after its mount
            vs = list(tui.app.query(TlcView))
            if vs and vs[0].is_mounted:
                return vs[0]
            await asyncio.sleep(0.02)
        return None

    async def tlc(file=None, cfg=None, **a):
        spec = file or spec_of(tui)
        v = await view()
        if v:
            await v.run(spec, cfg)

    async def stop(**a):
        for v in tui.app.query(TlcView):
            await v.action_stop()

    async def check(**a):
        f = spec_of(tui)
        if not f:
            return tui.ui.notify("SANY: open a .tla spec first")
        try:
            r = await tui.backend.call("check", {"file": f[:-4] + ".tla" if f.lower().endswith(".cfg") else f})
        except Exception as e:  # noqa: BLE001
            return tui.ui.notify(f"SANY: {e}", severity="error")
        n = len(r.get("items") or []) + sum(len(v) for v in (r.get("others") or {}).values())
        tui.ui.notify("SANY: no errors" + (f" ({n} warnings)" if n else "") if r.get("ok")
                      else f"SANY: {n} problem{'s' if n > 1 else ''} (F2: the next one)",
                      severity="information" if r.get("ok") else "warning")
    tui.commands.register("tla.check", title="TLA+: Check the Spec (SANY)", run=check)
    tui.commands.register("tla.tlc", title="TLA+: Model-Check with TLC", description="args {file?, cfg?}", run=tlc)
    tui.commands.register("tla.stop", title="TLA+: Stop TLC", run=stop)
