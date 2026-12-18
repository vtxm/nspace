"""`nspace keys`: which of the IDE window's key combinations a terminal passes to a terminal program.

A terminal sends bytes, not keys: Ctrl+Shift+N is the byte of Ctrl+N, Ctrl+1 is a plain 1 or nothing, the terminal
keeps Ctrl+Shift+T, Ctrl+= or Alt+1 for itself, and nothing at all comes when a key is released. What passes depends
on the terminal (Windows Terminal, WSL in it, GNOME Terminal, Konsole, kitty...), on ssh and tmux in between and on
Textual's reading of it. This goes through every combination of the window (its actions, from app.js, and the keys
handled outside them), asks for each, records what arrived and writes a report (`nspace paths`: data/keys/).

Keys: press the asked combination; `x`: nothing arrived (the terminal took it), go on; `q`: stop and save.
"""
from __future__ import annotations

import os
import platform
import re
import time
from pathlib import Path

from textual import events
from textual.app import App, ComposeResult
from textual.keys import _character_to_key
from textual.widgets import Static

APP_JS = Path(__file__).parent / "web" / "app.js"

# handled outside the actions of app.js (its keydown handler, the editor's keymap, panels, plugins)
EXTRA = [
    ("Ctrl+Tab", "switcher (hold Ctrl, Tab moves, release opens)"), ("Ctrl+Shift+Tab", "switcher back"),
    *[(f"Ctrl+{d}", f"bookmark {d} / switcher panel {d}") for d in "1234567890"],
    *[(f"Ctrl+Shift+{d}", f"set bookmark {d}") for d in "1234567890"],
    ("Ctrl+F", "find in the file / filter of a panel"), ("F3", "find next"), ("Shift+F3", "find previous"),
    ("Ctrl+/", "comment line"), ("Ctrl+W", "extend selection"), ("Ctrl+Y", "delete line"), ("Ctrl+Z", "undo"),
    ("Ctrl+Shift+Z", "redo"), ("Alt+Shift+Up", "move line up"), ("Alt+Shift+Down", "move line down"),
    ("Ctrl+Enter", "commit / open from a picker"), ("Shift+Enter", "terminal: a new line"), ("Shift+Tab", "unindent / previous"),
    ("Ctrl+C", "terminal: copy or interrupt"), ("Ctrl+L", "terminal: clear"), ("Alt+C", "picker: match case"),
    *[(f"Alt+{c}", f"menu {m}") for c, m in (("F", "File"), ("E", "Edit"), ("V", "View"), ("N", "Navigate"),
                                             ("G", "Git"), ("T", "Tools"), ("H", "Help"))],
    ("Ctrl+Alt+G", "analysis: execution graph"), ("Ctrl+Alt+Shift+G", "analysis: what leads here"),
    ("Ctrl+Shift+V", "visualizer"), ("Ctrl+Q", "quick documentation (the TUI: quit)"),
]
MODS = ("ctrl", "alt", "shift")
NAMES = {"up": "up", "down": "down", "left": "left", "right": "right", "pageup": "pageup", "pagedown": "pagedown",
         "escape": "escape", "enter": "enter", "tab": "tab", "space": "space", "backspace": "backspace"}


def combos() -> list[tuple[str, str]]:
    """[(combination as the window writes it, what it does)], the window's actions first."""
    out: list[tuple[str, str]] = []
    src = APP_JS.read_text(encoding="utf-8") if APP_JS.exists() else ""
    for m in re.finditer(r"\{ id: '([^']+)', title: '([^']*)', keys: \[((?:'[^']*'(?:, )?)*)\]", src):
        for k in re.findall(r"'([^']+)'", m.group(3)):
            out.append((k, m.group(2)))
    seen, res = set(), []
    for k, what in out + EXTRA:
        if k.lower() not in seen:
            seen.add(k.lower())
            res.append((k, what))
    return res


def norm_window(combo: str) -> tuple[frozenset, str]:
    """'Ctrl+Alt+Shift+N' -> ({ctrl, alt, shift}, 'n'); the key as Textual names it."""
    parts = combo.split("+")
    key = parts[-1]
    mods = frozenset(p.lower() for p in parts[:-1] if p)
    low = key.lower()
    if low in NAMES or re.fullmatch(r"f\d+", low):
        name = NAMES.get(low, low)
    elif len(key) == 1:
        name = _character_to_key(key.lower())
    else:
        name = low
    return mods, name


def norm_textual(key: str) -> tuple[frozenset, str]:
    """A Textual key name ('ctrl+shift+n', 'ctrl+N', 'shift+tab', 'backtab') -> (modifiers, key)."""
    if key == "backtab":
        return frozenset({"shift"}), "tab"
    parts = key.split("+")
    mods, name = set(p for p in parts[:-1] if p in MODS), parts[-1]
    if len(name) == 1 and name.isalpha() and name.isupper():
        mods.add("shift")
        name = name.lower()
    return frozenset(mods), name


def environment() -> dict:
    keys = ("TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "WT_SESSION", "WSL_DISTRO_NAME", "SSH_CONNECTION", "TMUX",
            "STY", "COLORTERM", "KONSOLE_VERSION", "VTE_VERSION", "KITTY_WINDOW_ID", "WEZTERM_PANE", "ALACRITTY_SOCKET")
    env = {k: os.environ[k] for k in keys if os.environ.get(k)}
    if env.get("SSH_CONNECTION"):
        env["SSH_CONNECTION"] = "yes"                 # addresses are not needed
    env["platform"] = f"{platform.system()} {platform.release()}"
    try:
        import textual
        env["textual"] = textual.__version__
    except Exception:  # noqa: BLE001
        pass
    return env


def terminal_label(env: dict) -> str:
    parts = []
    if env.get("WSL_DISTRO_NAME"):
        parts.append("wsl")
    if env.get("SSH_CONNECTION"):
        parts.append("ssh")
    if env.get("TMUX"):
        parts.append("tmux")
    term = env.get("TERM_PROGRAM") or ("windows-terminal" if env.get("WT_SESSION") else None) \
        or ("konsole" if env.get("KONSOLE_VERSION") else "vte" if env.get("VTE_VERSION") else None) \
        or ("kitty" if env.get("KITTY_WINDOW_ID") else None) or env.get("TERM") or "console"
    parts.insert(0, re.sub(r"[^\w.-]+", "-", term))
    return "-".join(parts)


class KeyProbe(App, inherit_bindings=False):
    """One combination at a time: what arrives for it (several events within 0.4 s are one answer)."""

    ENABLE_COMMAND_PALETTE = False
    CSS = "Screen { padding: 1 2; } #ask { text-style: bold; margin-bottom: 1; } #log { color: $text-muted; }"

    def __init__(self, out_dir: Path, items: list[tuple[str, str]] | None = None):
        super().__init__()
        self.items = items if items is not None else combos()
        self.i = 0
        self.got: list[str] = []
        self.results: list[dict] = []
        self.out_dir = out_dir
        self.report: Path | None = None
        self._timer = None

    def compose(self) -> ComposeResult:
        yield Static(id="ask")
        yield Static(id="log")

    def on_mount(self) -> None:
        self._show()

    def _show(self) -> None:
        if self.i >= len(self.items):
            self._finish()
            return
        k, what = self.items[self.i]
        self.query_one("#ask", Static).update(
            f"[{self.i + 1}/{len(self.items)}]  press  {k}   ({what})\n"
            "x: nothing arrived (the terminal took it) · q: stop and save")
        tail = self.results[-12:]
        self.query_one("#log", Static).update("\n".join(
            f"{'OK ' if r['ok'] else '-- '} {r['combo']:<22} {', '.join(r['got']) or 'nothing'}" for r in reversed(tail)))

    def on_key(self, event: events.Key) -> None:
        event.prevent_default()
        event.stop()
        if not self.got and event.key == "x":
            self._record([])
            return
        if not self.got and event.key == "q":
            self._finish()
            return
        self.got.append(event.key)
        if self._timer:
            self._timer.stop()
        self._timer = self.set_timer(0.4, lambda: self._record(self.got))

    def _record(self, got: list[str]) -> None:
        if self.i >= len(self.items):
            return
        k, what = self.items[self.i]
        want = norm_window(k)
        ok = len(got) == 1 and norm_textual(got[0]) == want
        self.results.append({"combo": k, "action": what, "got": list(got), "ok": ok})
        self.got = []
        self._timer = None
        self.i += 1
        self._show()

    def _finish(self) -> None:
        env = environment()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.report = self.out_dir / f"{terminal_label(env)}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        lines = [f"nspace keys: {terminal_label(env)}", *(f"  {k}: {v}" for k, v in env.items()), ""]
        bad = [r for r in self.results if not r["ok"]]
        lines.append(f"passed {len(self.results) - len(bad)} of {len(self.results)} asked ({len(self.items)} in all)")
        lines.append("")
        for r in self.results:
            lines.append(f"{'OK ' if r['ok'] else '-- '} {r['combo']:<22} {', '.join(r['got']) or 'nothing (taken by the terminal)':<34} {r['action']}")
        self.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.exit(str(self.report))


def run() -> int:
    from nspace import paths
    app = KeyProbe(paths.data_dir() / "keys")
    res = app.run()
    if res:
        print(f"report: {res}")
    return 0
