"""The terminal IDE's menu bar: the window's menus (File, Edit, View, Navigate, Git, Tools, Help) on the top line,
before the projects. A click on a title (or Alt+F / Alt+E / Alt+V / Alt+G, Ctrl+Q M) opens it under the title; arrows
move, Left / Right go to the next menu, Enter runs, Esc closes. Plugins add their commands (tui.menus.add)."""
from __future__ import annotations

from rich.text import Text
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option

# (title, action of the app) or "-"; the key shown is the action's binding (the app's BINDINGS)
MENUS: list[tuple[str, list]] = [
    ("File", [("Open File or Folder…", "open_path"), ("Open Recent Project…", "recent_projects"),
              ("Open the Current Folder as a Project", "open_cwd"), ("Projects…", "projects"), ("Close Project", "close_project"),
              "-", ("Save", "save"), ("Save All", "save_all"), ("Close Tab", "close_tab"),
              "-", ("Settings: Languages and Language Servers", "languages"), ("Settings: Secrets", "secrets"),
              ("Scheduled Tasks…", "scheduled_tasks"),
              "-", ("Exit", "quit"), ("Exit and Stop Service", "exit_stop")]),
    ("Edit", [("Undo", "undo"), ("Redo", "redo"), "-", ("Select All", "select_all"),
              "-", ("Find…", "find_in_file"), ("Replace…", "replace_in_file"), ("Find in Files…", "find_text"),
              "-", ("Duplicate Line", "duplicate_line"), ("Delete Line", "delete_line"), ("Comment with Line Comment", "comment"),
              "-", ("Basic Completion", "complete")]),
    ("View", [("Project", "toggle_tree('project')"), ("Commit", "toggle_tree('commit')"), "-",
              ("Quick Documentation", "quick_doc"), ("File Structure", "structure"), ("Markdown Preview", "md_preview"),
              ("Soft Wrap", "wrap"), "-", ("Recent Files and Panels…", "recent"), ("Find Usages: Show", "show_bottom")]),
    ("Navigate", [("Class…", "classes"), ("File…", "files"), ("Symbol…", "symbols"), "-",
                  ("Line…", "goto_line"), ("Back", "navigate(-1)"), ("Forward", "navigate(1)"), "-",
                  ("Declaration", "definition"), ("Implementation", "implementation"), ("Super Method", "super"),
                  ("Find Usages", "usages"), ("Type Hierarchy", "hierarchy"), ("Call Hierarchy", "calls"), "-",
                  ("Previous Method", "adjacent('previous')"), ("Next Method", "adjacent('next')"),
                  ("Next Highlighted Error", "next_error"), "-", ("Select in Project View", "reveal"),
                  ("Next Tab", "cycle_tab(1)"), ("Previous Tab", "cycle_tab(-1)"),
                  ("Next Project", "cycle_project(1)"), ("Previous Project", "cycle_project(-1)")]),
    ("Git", [("Commit…", "toggle_tree('commit')"), ("Branches and Worktrees…", "branches"),
             ("Git History", "git_history"), ("Git History of the Current File", "file_history"),
             ("Compare with HEAD", "compare_head"), ("Annotate with Git Blame (on / off)", "blame_toggle"), "-",
             ("Next Change", "next_change"), ("Previous Change", "prev_change"), ("Jump to Source", "diff_source")]),
    ("Tools", [("Talk to the Agent", "voice"), ("Cancel the Recording", "voice_cancel"),
               ("Choose the Voice Session…", "voice_session"), ("Stop the Agent Speaking", "speech_stop"), "-",
               ("Terminal", "plugin('command:terminal.show')"), ("Visualizer", "plugin('command:viz')"), "-",
               ("Find Action…", "find_action")]),
    ("Help", [("Keys", "keys_help"), ("Find Action…", "find_action")]),
]
KEYS = {"File": "alt+f", "Edit": "alt+e", "View": "alt+v", "Git": "alt+g"}


def menus_of(app) -> list[tuple[str, list]]:
    """The menus with the plugins' commands (tui.menus.add) after a separator."""
    extra = getattr(app, "plugin_menus", {}) or {}
    out = []
    for name, items in MENUS:
        more = extra.get(name.lower()) or []
        out.append((name, items + (["-"] + more if more else [])))
    for name, more in extra.items():                     # a menu of a plugin's own: before Help
        if not any(n.lower() == name for n, _ in MENUS):
            out.insert(len(out) - 1, (name.title(), more))
    return out


def key_of(app, action: str) -> str:
    for b in type(app).BINDINGS:
        if getattr(b, "action", None) == action:
            k = b.key.split(",")[0]
            names = {"backslash": "\\", "pagedown": "PgDn", "pageup": "PgUp"}
            return "+".join(names.get(p) or (p.capitalize() if len(p) > 1 else p.upper()) for p in k.split("+"))
    return ""


class MenuPopup(ModalScreen):
    """One menu, under its title on the top line."""
    OWN_CLICK = True
    BINDINGS = [Binding("escape", "dismiss(None)", show=False), Binding("left", "other(-1)", show=False),
                Binding("right", "other(1)", show=False)]
    DEFAULT_CSS = """
    MenuPopup { background: transparent; }
    MenuPopup > Vertical { width: auto; height: auto; border: round $accent; background: $panel; }
    MenuPopup OptionList, MenuPopup OptionList:focus { width: auto; min-width: 30; max-height: 30; border: none;
        background: $panel; padding: 0; }
    """

    def __init__(self, index: int, x: int):
        super().__init__()
        self.index, self.x = index, x

    def compose(self):
        name, items = menus_of(self.app)[self.index]
        self.items = items
        rows = []
        width = max((len(i[0]) for i in items if i != "-"), default=10) + 4
        for it in items:
            if it == "-":
                rows.append(None)
                continue
            title, action = it
            k = key_of(self.app, action)
            rows.append(Option(Text.assemble(title.ljust(width), (k, "dim"))))
        with Vertical():
            yield OptionList(*rows)

    def on_mount(self):
        box = self.query_one(Vertical)
        box.styles.offset = (max(0, self.x), 1)
        ol = self.query_one(OptionList)
        ol.highlighted = 0
        ol.focus()

    def on_click(self, ev):
        if not self.query_one(Vertical).region.contains(ev.screen_x, ev.screen_y):
            self.dismiss(None)                             # a click outside closes it

    def action_other(self, d: int):
        self.dismiss(("menu", (self.index + d) % len(menus_of(self.app))))

    def on_option_list_option_selected(self, ev):
        real = [i for i in self.items if i != "-"]
        self.dismiss(("run", real[ev.option_index][1]))


def render_titles(app, out: Text) -> dict[str, int]:
    """The menu titles at the start of the top line; returns where each one begins (the popup opens under it)."""
    from nspace.ide.tui import click
    xs, x = {}, 1                                          # #top has a padding of 1
    for i, (name, _) in enumerate(menus_of(app)):
        xs[name] = x
        label = f" {name} "
        out.append(label, style=click(f"menu_open({i})"))
        x += len(label)
    out.append(" │ ", style="dim")
    return xs
