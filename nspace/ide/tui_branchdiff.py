"""Ctrl+Q, D: the diff of this branch (or worktree) with another one, as a pull request into it shows it - the changes
since they parted (merge-base(branch, HEAD)..HEAD), not the difference of the two tips. The branch is chosen in the
branch switcher's list; the files in the left area as a tree (the Commit view's), how many changed; Up/Down choose,
Enter opens the file's diff, on a folder folds it. The agent sees the comparison and the file chosen (ns_context) and
the diff opened in its tab. The window's branchDiff (app.js)."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

STATUS = {"added": "green", "deleted": "red", "modified": "#6c9ef8"}


def tree_rows(files: list[dict], collapsed: set) -> list[dict]:
    """The files as rows of a tree: folders first, a folder with one folder inside as one row (a/b/c), as the
    window's compactTree."""
    root: dict = {"dirs": {}, "files": []}
    for f in files:
        parts = f["rel"].split("/")
        node = root
        for i, part in enumerate(parts[:-1]):
            node = node["dirs"].setdefault(part, {"dirs": {}, "files": [], "rel": "/".join(parts[: i + 1])})
        node["files"].append({**f, "name": parts[-1]})
    out: list[dict] = []

    def walk(node, depth):
        for name in sorted(node["dirs"], key=str.lower):
            d, label = node["dirs"][name], name
            while len(d["dirs"]) == 1 and not d["files"]:
                (sub, d2), = d["dirs"].items()
                label, d = f"{label}/{sub}", d2
            out.append({"dir": True, "name": label, "rel": d["rel"], "depth": depth})
            if d["rel"] not in collapsed:
                walk(d, depth + 1)
        for f in sorted(node["files"], key=lambda x: x["name"].lower()):
            out.append({**f, "dir": False, "depth": depth})
    walk(root, 0)
    return out


class BranchDiffView(Vertical):
    DEFAULT_CSS = """
    BranchDiffView { height: 1fr; }
    BranchDiffView #bd-head { height: auto; padding: 0 1; background: $panel; }
    BranchDiffView OptionList, BranchDiffView OptionList:focus { height: 1fr; border: none; padding: 0; }
    """
    BINDINGS = [Binding("escape", "leave", show=False), Binding("f5", "reload", show=False),
                Binding("c", "commits", show=False), Binding("b", "other", show=False)]

    def __init__(self, app_, pid: str | None = None, other: str | None = None):
        super().__init__()
        self.app_, self.pid, self.other = app_, pid, other
        self.base = self.cur = None
        self.files: list[dict] = []
        self.rows: list[dict] = []
        self.collapsed: set = set()

    def compose(self) -> ComposeResult:
        yield Static("", id="bd-head")
        yield OptionList(id="bd-list")

    def on_mount(self):
        if self.other:
            self.app.call_later(self.load)
        else:
            self.draw()

    def focus_target(self):
        return self.query_one("#bd-list")

    def update_args(self, pid: str | None = None, other: str | None = None, **_):
        self.pid, self.other, self.collapsed = pid, other, set()
        self.app.call_later(self.load)

    async def load(self):
        core = self.app_.core
        try:
            self.base = await core.git_merge_base(self.pid, self.other, "HEAD")
            if not self.base:
                self.app_.notify(f"{self.other} and this branch have no common history", severity="warning")
                return
            self.files = await core.git_commit_files(self.pid, "HEAD", self.base)
            self.cur = await core.git_branch(self.pid) or "HEAD"
        except Exception as e:  # noqa: BLE001
            self.app_.notify(f"Diff with {self.other}: {e}", severity="error")
            return
        self.draw()

    def draw(self):
        head = self.query_one("#bd-head", Static)
        ol = self.query_one("#bd-list", OptionList)
        keep = ol.highlighted
        ol.clear_options()
        if not self.other or self.base is None:
            head.update(Text("No diff yet: Ctrl+Q, D - choose a branch", style="dim"))
            return
        by = {s: sum(1 for f in self.files if f["status"] == s) for s in ("added", "modified", "deleted")}
        n = len(self.files)
        head.update(Text.assemble((self.cur or "HEAD", "bold"), " → ", (self.other, "bold"), "\n",
                                  (f"{n} file{'' if n == 1 else 's'} changed", "bold"), " · ",
                                  (f"{by['added']} added", "green"), f", {by['modified']} modified, ",
                                  (f"{by['deleted']} deleted", "red"), "\n",
                                  (f"as a pull request, from {self.base[:8]} · Enter: the file's diff · C: commits · "
                                   "B: another branch · F5", "dim")))
        self.rows = tree_rows(self.files, self.collapsed)
        if not self.rows:
            ol.add_option(Option(Text("No changes: nothing to merge", style="dim"), disabled=True))
            return
        ol.add_options([Option(Text.assemble(("  " * r["depth"], ""),
                                             (("▸ " if r["rel"] in self.collapsed else "▾ ") + r["name"], "bold") if r["dir"]
                                             else (r["name"], STATUS.get(r.get("status"), ""))))
                        for r in self.rows])
        ol.highlighted = min(keep or 0, len(self.rows) - 1)

    def on_option_list_option_selected(self, ev):
        i = ev.option_index
        if i >= len(self.rows):
            return
        r = self.rows[i]
        if r["dir"]:
            self.collapsed.symmetric_difference_update({r["rel"]})
            self.draw()
            return
        self.app.call_later(self.open_file, r["rel"])

    def open_file(self, rel: str):
        """The file's diff; F7 / F6 there go on through the branch's files (in the tree's order), the chosen row with
        them."""
        files = [r["rel"] for r in tree_rows(self.files, set()) if not r["dir"]]
        return self.app_.open_diff(rel, "HEAD", self.base, self.pid, files, self.show_file)

    def show_file(self, rel: str):
        """F7 / F6 went on to this file: it is the chosen row (its folders unfolded)."""
        if not self.is_attached:
            return
        self.collapsed = {d for d in self.collapsed if not rel.startswith(d + "/")}
        self.draw()
        i = next((j for j, r in enumerate(self.rows) if not r["dir"] and r["rel"] == rel), None)
        if i is not None:
            ol = self.query_one("#bd-list", OptionList)
            ol.highlighted = i
            ol.scroll_to_highlight()

    def open_selected(self):
        """Ctrl+D: the chosen file's diff; on a folder, its first file's."""
        ol = self.query_one("#bd-list", OptionList)
        i = next((j for j, r in enumerate(self.rows) if j >= (ol.highlighted or 0) and not r["dir"]), None)
        if i is not None:
            ol.highlighted = i
            self.app.call_later(self.open_file, self.rows[i]["rel"])

    def ns_context(self) -> dict:
        ol = self.query_one("#bd-list", OptionList)
        r = self.rows[ol.highlighted] if self.rows and ol.highlighted is not None and ol.highlighted < len(self.rows) else None
        return {"panel": "Diff with a branch",
                "comparison": f"{self.cur} → {self.other} as a pull request ({self.base}..HEAD)" if self.base else None,
                "files_changed": len(self.files), **({"selected_file": r["rel"], "status": r.get("status")} if r and not r["dir"] else {})}

    def action_reload(self):
        self.app.call_later(self.load)

    def action_commits(self):
        if self.base:
            self.app_.show_history(None, compare=self.base)

    def action_other(self):
        self.app_.action_diff_branch()

    def action_leave(self):
        ed = self.app_.active_editor()
        if ed:
            ed.focus()


class BranchDiffMixin:
    def action_diff_branch(self):
        """Ctrl+Q, D: choose the branch (the branch switcher's list, searched through all of them), then the diff."""
        if not self.project:
            return

        async def go():
            from nspace.ide.tui import rank_branches, shown_branches
            try:
                b = await self.core.git_branches(self.project)
                main = await self.core.git_default_branch(self.project)
            except Exception as e:  # noqa: BLE001
                return self.notify(str(e), severity="warning")
            from nspace.ide.tui import main_first, main_rank
            # main and master first (the local one, then origin's); the default branch too if it is another name
            rows = main_first([{"kind": "local", **x} for x in b["local"] if x["name"] != b.get("current")]
                              + [{"kind": "remote", **x} for x in b["remote"]])
            dflt = main if main and main_rank(main.removeprefix("origin/")) == 2 else None
            if dflt:
                rows.sort(key=lambda r: r["name"] != dflt)
            shown = {"all": False}
            pid = self.project

            async def src(q):
                hit = [r for r in rows if not q or q.lower() in r["name"].lower()]
                return shown_branches(rank_branches(q, hit) if q else hit, shown, q)

            def render(r, q):
                from nspace.ide.tui import branch_text, more_row
                if r.get("kind") == "more":
                    return more_row(r)
                return branch_text(r, "☁ " if r["kind"] == "remote" else "  ")

            def take(r):
                from nspace.ide.tui_host import PanelSpec
                if "git.diff" not in self.plugins.panels_:
                    self.plugins.panels_["git.diff"] = PanelSpec("git.diff", "Diff", lambda api, **a: BranchDiffView(self, **a),
                                                                 "", None, "left")
                self.show_panel("git.diff", pid=pid, other=r["name"])
            self._pick(f"Diff {b.get('current') or 'HEAD'} with… (as a pull request)", src, render, take, allow_empty=True)
        self.run_worker(go(), group="diff-branch")
