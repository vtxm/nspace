"""The terminal in the terminal IDE, as in the window: a panel of the bottom area (a tab beside Usages) with the
output and a command line under it. A command runs in a shell of its own in the panel's folder (the backend's
`run`, PowerShell on Windows), its output streams in, `cd` carries over. No TTY, as in the window: builds, git, tests
and scripts, not editors or pagers; a line typed while a command runs goes to it (a code it asks for). Enter runs,
Up/Down the history, Ctrl+C stops the command (with nothing running:
copies), Ctrl+L or cls clears, Esc back to the editor. Ctrl+Q, T shows it (again: hides it). The IDE never leaves
for a shell: that took the keyboard from it.
"""
from __future__ import annotations

import asyncio
import os

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, RichLog, Static


class TermView(Vertical):
    DEFAULT_CSS = """
    TermView { height: 1fr; }
    TermView RichLog { height: 1fr; padding: 0 1; background: $surface; scrollbar-size-vertical: 1; }
    TermView #tv-line { height: 1; background: $surface; }
    TermView #tv-prompt { width: auto; max-width: 60%; height: 1; padding: 0 0 0 1; color: $accent; text-style: bold; }
    TermView Input, TermView Input:focus { height: 1; border: none; padding: 0 1; background: $surface; width: 1fr; }
    """
    BINDINGS = [Binding("ctrl+c", "interrupt", show=False, priority=True), Binding("ctrl+l", "clear", show=False),
                Binding("escape", "leave", show=False)]

    def __init__(self, tui):
        super().__init__()
        self.tui = tui
        self.cwd = tui.storage.get("cwd", {}).get(tui.project()) or tui.project()
        self.running: str | None = None
        self.part = ""                       # the line not ended yet
        self.hi = -1

    def compose(self) -> ComposeResult:
        yield RichLog(id="tv-log", max_lines=5000, wrap=True, markup=False, highlight=False, auto_scroll=True)
        with Horizontal(id="tv-line"):
            yield Static("", id="tv-prompt")
            yield Input(placeholder="a command (Enter); while one runs: a line for it", id="tv-input")

    def on_mount(self):
        self.tui.backend.on("out", self._out)
        self.tui.backend.on("exit", self._exit)
        self._prompt()

    def focus_target(self):
        return self.query_one("#tv-input")

    def ns_context(self) -> dict:
        tail = [str(x.text) for x in self.log_.lines[-15:]]
        return {"panel": "Terminal", "cwd": self.cwd, "output_tail": "\n".join(tail)[-2000:]}

    def shown(self):
        root = self.tui.project()
        if root and not os.path.normcase(self.cwd or "").startswith(os.path.normcase(root)):
            self.cwd = self.tui.storage.get("cwd", {}).get(root) or root   # another project: its folder
            self._prompt()

    def _prompt(self):
        p = self.cwd or ""
        if len(p) > 50:
            p = "…" + p[-49:]
        self.query_one("#tv-prompt", Static).update(("■ " if self.running else "") + f"{p}>")

    @property
    def log_(self) -> RichLog:
        return self.query_one("#tv-log", RichLog)

    def _write(self, text: str, style: str = ""):
        text = self.part + text.replace("\r\n", "\n")
        lines = text.split("\n")
        self.part = lines.pop()
        for ln in lines:
            ln = ln.rsplit("\r", 1)[-1]                    # a progress line: what it ends with
            self.log_.write(Text.from_ansi(ln, style=style) if "\x1b" in ln else Text(ln, style=style))

    def _flush(self):
        if self.part:
            self._write("\n")

    def _out(self, d):
        if self.is_attached and d and d.get("id") == self.running:
            self._write(d.get("text") or "", "red" if d.get("err") else "")

    def _exit(self, d):
        if not self.is_attached or not d or d.get("id") != self.running:
            return
        self._flush()
        code = d.get("code")
        if code:
            self.log_.write(Text(f"exit code {code}", style="dim red"))
        self.running = None
        if d.get("cwd"):
            self.cwd = d["cwd"]
            self.tui.storage.setdefault("cwd", {})[self.tui.project()] = self.cwd
            self.tui.save()
        self._prompt()

    @on(Input.Submitted, "#tv-input")
    async def submitted(self, ev):
        cmd = ev.value.strip()
        ev.input.value = ""
        if cmd:
            await self.run(cmd)

    async def run(self, cmd: str):
        if self.running:                       # the command asks for something (a code, an answer): its stdin
            self._flush()
            self.log_.write(Text(cmd, style="italic #6c9ef8"))
            try:
                await self.tui.backend.call("input", {"id": self.running, "text": cmd})
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="error")
            return
        hist = [cmd] + [h for h in self.tui.storage.get("history", []) if h != cmd]
        self.tui.storage["history"] = hist[:200]
        self.tui.save()
        self.hi = -1
        if cmd in ("cls", "clear"):
            return self.action_clear()
        self.log_.write(Text.assemble((f"{self.cwd}> ", "bold"), (cmd, "bold")))
        try:
            r = await self.tui.backend.call("run", {"cmd": cmd, "cwd": self.cwd})
        except Exception as e:  # noqa: BLE001
            self.log_.write(Text(str(e), style="red"))
            return
        self.running = r.get("id")
        self.part = ""
        self._prompt()

    def on_key(self, e):
        if e.key in ("up", "down") and self.app.focused is self.query_one("#tv-input"):
            hist = self.tui.storage.get("history", [])
            self.hi = max(-1, min(len(hist) - 1, self.hi + (1 if e.key == "up" else -1)))
            inp = self.query_one("#tv-input", Input)
            inp.value = hist[self.hi] if self.hi >= 0 else ""
            inp.cursor_position = len(inp.value)
            e.stop()
            e.prevent_default()

    async def action_interrupt(self):
        if self.running:
            self._flush()
            self.log_.write(Text("^C", style="dim"))
            try:
                await self.tui.backend.call("kill", {"id": self.running})
            except Exception as e:  # noqa: BLE001
                self.tui.ui.notify(str(e), severity="error")
        else:
            self.app.action_help_quit()                    # nothing runs: Ctrl+C copies, as everywhere

    def action_clear(self):
        self.log_.clear()

    def action_leave(self):
        ed = self.app.active_editor()
        if ed:
            ed.focus()


def activate(tui):
    tui.panels.register("terminal", title="Terminal", area="bottom", create=lambda api, **a: TermView(api))
    tui.commands.register("terminal.show", title="Terminal", keys="Ctrl+Q, T", run=lambda **a: tui.panels.toggle("terminal"))

    async def run(cmd=None, **a):
        tui.panels.show("terminal")
        for _ in range(50):                                # made on first use: after its mount
            views = list(tui.app.query(TermView))
            if views and views[0].is_mounted:
                break
            await asyncio.sleep(0.02)
        if cmd and views:
            await views[0].run(cmd)
    tui.commands.register("terminal.run", title="Terminal: Run a Command", description="args {cmd}", run=run)

