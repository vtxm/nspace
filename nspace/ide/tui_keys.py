"""Keys of the terminal IDE that do not depend on the keyboard layout: Ctrl+Q with one more key, the F1 help, and the
latin key behind a letter of another layout (Russian, Ukrainian, Greek) or Caps Lock.

A terminal gives the character, not the key: with the Russian layout Ctrl+С comes as "ctrl+с" (Windows Terminal speaks
the kitty keyboard protocol). `latin()` gives back the key at that place of a QWERTY keyboard, so every Ctrl and Alt
shortcut and every key after Ctrl+Q works in any layout and with Caps Lock.
"""
from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

# the letters of other layouts at their QWERTY places
_ROWS = [
    ("йцукенгшщзхъфывапролджэячсмитьбюё", "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"),          # Russian
    ("іїєґ", "s]'`"),                                                                  # Ukrainian
    ("ςερτυθιοπασδφγηξκλζχψωβνμ", "wertyuiopasdfghjklzxcvbnm"),                         # Greek
    ("άέήίόύώ", "aehioyv"),
]
LATIN: dict[str, str] = {}
for _src, _dst in _ROWS:
    for _a, _b in zip(_src, _dst):
        LATIN.setdefault(_a, _b)
        LATIN.setdefault(_a.upper(), _b)


def latin(ch: str) -> str:
    """The QWERTY key of a character typed in any layout, lower case (Caps Lock does not matter)."""
    if not ch:
        return ch
    if len(ch) == 1:
        return LATIN.get(ch, ch.lower())        # only other layouts' letters move; ASCII keeps its place
    return ch


_NAMES = {"[": "left_square_bracket", "]": "right_square_bracket", ";": "semicolon", "'": "apostrophe",
          ",": "comma", ".": "full_stop", "/": "slash", "\\": "backslash", "`": "grave_accent"}


def latin_key(key: str) -> str:
    """"ctrl+с" -> "ctrl+c", "ctrl+shift+Ф" -> "ctrl+shift+a", "alt+х" -> "alt+left_square_bracket": a key with Ctrl
    or Alt in another layout as the binding names it. Plain keys (typing) stay as they are."""
    if "+" not in key:
        return key
    *mods, last = key.split("+")
    if not ({"ctrl", "alt"} & set(mods)) or len(last) != 1:
        return key
    k = latin(last)
    if k == last and not last.isupper():
        return key
    return "+".join(mods + [_NAMES.get(k, k.lower())])


def remap(event: events.Key) -> None:
    """Rewrites a key event in place: the binding of the latin key runs whatever the layout."""
    k = latin_key(event.key)
    if k != event.key:
        event.key = k


# Ctrl+Q, then one key (the window lists them): (key, title, action of the app)
LEADER = [
    ("1…9", "Go to bookmark", None),
    ("b", "Set a bookmark (then a digit)", "bookmark_ask"),
    ("h", "Git history of the project", "git_history"),
    ("j", "Git history of the file (editor) or of the selected folder (project tree)", "history_here"),
    ("f", "Find in files", "find_text"),
    ("g", "Find usages", "usages"),
    ("n", "Go to file", "files"),
    ("s", "File structure", "structure"),
    ("t", "Terminal", "plugin('command:terminal.show')"),
    ("v", "Visualizer", "plugin('command:viz')"),
    ("c", "Branches and worktrees", "branches"),
    ("q", "Quick documentation", "quick_doc"),
    ("a", "Find action", "find_action"),
    ("]", "Next project", "cycle_project(1)"),
    ("[", "Previous project", "cycle_project(-1)"),
    ("x", "Exit", "quit"),
    ("\\", "Exit and stop the service", "exit_stop"),
]

# F1: the main keys (the window's, as far as a terminal passes them)
HELP = [
    ("F1", "These keys"), ("Ctrl+Q", "One more key (below)"), ("Ctrl+Shift+A", "Find action (every command)"),
    ("Ctrl+E", "Recent files and panels"), ("Ctrl+N", "Go to class"), ("Ctrl+Shift+N, Alt+N", "Go to file"),
    ("Ctrl+Shift+F", "Find in files"), ("Alt+F7", "Find usages"), ("F2", "Next error"), ("F3", "Next match"), ("Ctrl+F12, F5", "File structure"),
    ("Ctrl+B", "Go to declaration"), ("Alt+Left / Alt+Right", "Back / forward"), ("Ctrl+G", "Go to line"),
    ("Alt+1", "Project view"), ("Ctrl+Alt+H", "Git history (file or folder)"), ("Ctrl+K, F12", "Commit"), ("Ctrl+S", "Save (autosave is on)"),
    ("Ctrl+F4", "Close tab"), ("Ctrl+PageUp / PageDown", "Previous / next tab"), ("Ctrl+\\", "Open the current folder as a project"),
    ("Ctrl+F", "Find and replace in the file"), ("Ctrl+Z / Ctrl+Y", "Undo / redo"), ("Ctrl+A", "Select all"),
    ("Ctrl+C / Ctrl+X / Ctrl+V", "Copy / cut / paste"), ("Ctrl+D", "Duplicate line"), ("Ctrl+/", "Comment"),
    ("Ctrl+Space", "Completion"), ("Alt+Up / Alt+Down", "Previous / next method"),
]


def _rows(rows) -> Text:
    out = Text()
    w = max(len(k) for k, *_ in rows) + 2
    for k, t, *_ in rows:
        out.append(f" {k:<{w}}", style="bold")
        out.append(f"{t}\n")
    return out


class KeyWindow(ModalScreen):
    """A small window that takes the next key, in any layout: dismissed with that key (latin, lower case:
    'a'..'z', '1'..'9', '[', ']', '\\') or None on Esc. A mouse click outside closes it too."""
    DEFAULT_CSS = """
    KeyWindow { align: center middle; background: $background 40%; }
    KeyWindow > Vertical { width: auto; min-width: 40; max-width: 96; height: auto; max-height: 90%;
                           border: round $accent; background: $panel; padding: 0 1; }
    KeyWindow VerticalScroll { height: auto; max-height: 40; }
    """

    def __init__(self, title: str, rows: Text, foot: str = "Esc: nothing"):
        super().__init__()
        self.title_, self.rows, self.foot = title, rows, foot

    def compose(self) -> ComposeResult:
        with Vertical() as v:
            v.border_title = self.title_
            v.border_subtitle = self.foot
            yield VerticalScroll(Static(self.rows))

    def on_key(self, e: events.Key) -> None:
        e.stop()
        e.prevent_default()
        if e.key in ("shift", "ctrl", "alt"):
            return
        ch = e.character or ""
        self.dismiss(latin(ch) if ch and ch.isprintable() and e.key not in ("escape", "ctrl+q") else None)

    def on_click(self, e: events.Click) -> None:
        if not self.query_one(Vertical).region.contains(e.screen_x, e.screen_y):
            self.dismiss(None)


def leader_window() -> KeyWindow:
    return KeyWindow("Ctrl+Q", _rows(LEADER))


def bookmark_window() -> KeyWindow:
    return KeyWindow("Set a bookmark: press its digit", _rows([("1…9", "the bookmark on the caret's line (the same digit again: removed)")]))


def help_window() -> KeyWindow:
    t = _rows(HELP)
    t.append("\n Ctrl+Q, then:\n", style="bold")
    t.append_text(_rows(LEADER))
    return KeyWindow("Keys", t, "Esc close · Ctrl+Shift+A every action")
