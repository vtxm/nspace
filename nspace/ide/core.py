"""The logical core of the nspace IDE, shared by the window view and the terminal view.

The core owns what is not drawing: open projects and loose files, tabs, recent files, navigation history, the
project / commit tree, git (status, history with search, file versions, diffs, staging, commits), code navigation
through the nspace service, and the agent's editor commands. A view renders it and sends what the user does.

Speed rules (the IDE must start in a fraction of a second, whatever the projects):
- nothing is scanned at start: the tree lists a folder when it is expanded; git status runs when the tree or the
  commit view asks for it, and is cached briefly;
- restored tabs are only names until shown: a file is read when a view asks for it;
- the nspace service (code index, language servers) is reached in the background; until it answers, text and
  file search run locally with ripgrep;
- per-project state is written to <user data>/ide/projects/<name>-<hash>/ only when there is something to keep.

Positions everywhere: line 1-based, col 1-based (UTF-16 units), as in the rest of nspace.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("nspace.ide")

MAX_TABS = 20
MAX_RECENT = 50
MAX_HISTORY = 100
MAX_FILE = 16 * 1024 * 1024

LANGUAGES = {
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".py": "python", ".js": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript", ".json": "json",
    ".md": "markdown", ".markdown": "markdown", ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".xml": "xml",
    ".html": "html", ".htm": "html", ".css": "css", ".scss": "css", ".sql": "sql", ".sh": "shell", ".bash": "shell",
    ".gradle": "groovy", ".groovy": "groovy", ".properties": "properties", ".go": "go", ".rs": "rust", ".c": "cpp",
    ".h": "cpp", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp", ".cs": "csharp", ".bat": "shell", ".ps1": "shell",
    ".diff": "diff", ".patch": "diff",
}
NAMES = {"Dockerfile": "shell", "Makefile": "shell", "pom.xml": "xml", "Jenkinsfile": "groovy"}


def language_of(path: str) -> str:
    name = os.path.basename(path)
    if name in NAMES:
        return NAMES[name]
    return LANGUAGES.get(os.path.splitext(name)[1].lower(), "text")


def _roots() -> list[str]:
    """Drives on Windows (C:\\, E:\\ ...), / elsewhere."""
    if os.name != "nt":
        return ["/"]
    import string
    return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]


def norm(p: str | os.PathLike) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(str(p))))


def same(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def inside(path: str, root: str) -> bool:
    p, r = os.path.normcase(path), os.path.normcase(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


async def run(args: list[str], cwd: str, timeout: float = 30, input: bytes | None = None) -> tuple[int, bytes, bytes]:
    # a worker thread, not asyncio's subprocesses: those can hang a cancelled task on Windows
    import subprocess

    def go():
        return subprocess.run(args, cwd=cwd, input=input, stdin=None if input else subprocess.DEVNULL,
                              capture_output=True, timeout=timeout)
    try:
        proc = await asyncio.to_thread(go)
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"{args[0]} {args[1] if len(args) > 1 else ''} timed out") from None
    return proc.returncode or 0, proc.stdout, proc.stderr


async def git(cwd: str, *args: str, timeout: float = 30, check: bool = True, input: bytes | None = None) -> bytes:
    code, out, err = await run(["git", "-c", "core.quotepath=off", *args], cwd, timeout, input)
    if check and code:
        from nspace.code.git import explain
        raise RuntimeError(explain(err.decode("utf-8", "replace").strip(), f"git {args[0]}"))
    return out


@dataclass
class Project:
    id: str
    root: str
    name: str
    git_root: str | None = None
    opened_at: float = field(default_factory=time.time)
    _status: tuple[float, dict] | None = None
    _status_task: asyncio.Task | None = None

    def rel(self, path: str) -> str:
        return os.path.relpath(path, self.root).replace("\\", "/")

    def abs(self, rel: str) -> str:
        return os.path.normpath(os.path.join(self.root, rel))

    @property
    def key(self) -> str:
        safe = re.sub(r"[^\w.-]+", "_", self.name)
        return f"{safe}-{hashlib.sha1(os.path.normcase(self.root).encode()).hexdigest()[:8]}"

    def info(self) -> dict:
        return {"id": self.id, "root": self.root, "name": self.name, "git": bool(self.git_root)}


class IdeCore:
    def __init__(self, data_dir: str | os.PathLike | None = None, service_url: str | None = None,
                 service_token: str | None = None, max_tabs: int = MAX_TABS):
        if data_dir is None:
            from nspace import paths
            data_dir = paths.data_dir() / "ide"
        self.dir = Path(data_dir)
        self.projects: dict[str, Project] = {}
        self.active_project: str | None = None
        self.tabs: list[dict] = []                      # {path, project}
        self.active_tab: str | None = None
        self.project_tab: dict[str, str] = {}           # project id -> its last active tab
        self.max_tabs = max_tabs
        self.history: list[dict] = []                   # navigation: {path, line, col}
        self.hpos = -1
        self.view_state: dict = {}                      # what the user sees (reported by the active view)
        self._listeners: list[Callable[[str, Any], Any]] = []
        self._state: dict | None = None
        self._save_handle: asyncio.TimerHandle | None = None
        self.service_url = service_url
        self.service_token = service_token or ""
        self.service: "ServiceLink | None" = None
        self._pending_views: dict[str, asyncio.Future] = {}
        self.voice: dict = {"state": "idle"}            # idle | recording | sending | transcribing

    # ------------------------------------------------------------------ events to views
    def listen(self, fn: Callable[[str, Any], Any]) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    def emit(self, event: str, data: Any = None) -> None:
        for fn in list(self._listeners):
            try:
                r = fn(event, data)
                if asyncio.iscoroutine(r):
                    asyncio.ensure_future(r)
            except Exception:  # noqa: BLE001
                log.exception("view listener")

    # ------------------------------------------------------------------ persisted state (small, global)
    @property
    def state(self) -> dict:
        if self._state is None:
            try:
                self._state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._state = {}
            self._state.setdefault("recent", [])
            self._state.setdefault("projects", [])
            self._state.setdefault("tabs", [])
            self._state.setdefault("settings", {})
            self._state.setdefault("recent_projects", [])
        return self._state

    def save_soon(self, delay: float = 0.5) -> None:
        """Coalesce writes of the state file (never on the hot path of a key press)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.save_now()
            return
        if self._save_handle:
            self._save_handle.cancel()
        self._save_handle = loop.call_later(delay, self.save_now)

    def save_now(self) -> None:
        self._save_handle = None
        st = self.state
        st["projects"] = [p.root for p in self.projects.values()]
        st["active_project"] = self.projects[self.active_project].root if self.active_project in self.projects else None
        st["tabs"] = [t["path"] for t in self.tabs]
        st["active_tab"] = self.active_tab
        st["project_tabs"] = {self.projects[pid].root: path for pid, path in self.project_tab.items() if pid in self.projects}
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.dir / "state.json")

    def project_dir(self, project: Project, create: bool = False) -> Path:
        """<user data>/ide/projects/<name>-<hash>/: only created when something must be kept there."""
        d = self.dir / "projects" / project.key
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def project_state(self, project: Project) -> dict:
        try:
            return json.loads((self.project_dir(project) / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_project_state(self, project: Project, data: dict) -> None:
        d = self.project_dir(project, create=True)
        tmp = d / "state.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(d / "state.json")

    # ------------------------------------------------------------------ session
    def restore(self) -> dict:
        """Projects and tabs of the last session: names only, nothing is read or scanned."""
        st = self.state
        for root in st.get("projects", []):
            if os.path.isdir(root):
                self._add_project(root)
        if st.get("active_project"):
            p = self.project_for(st["active_project"])
            if p:
                self.active_project = p.id
        for path in st.get("tabs", [])[: self.max_tabs]:
            if os.path.isfile(path):
                self.tabs.append({"path": path, "project": (self.project_for(path) or Project("", "", "")).id or None})
        for root, path in (st.get("project_tabs") or {}).items():
            p = self.project_for(root)
            if p and any(same(t["path"], path) for t in self.tabs):
                self.project_tab[p.id] = path
        self.active_tab = self._tab_of(self.active_project)
        if self.active_tab is None and st.get("active_tab") and any(same(t["path"], st["active_tab"]) for t in self.tabs):
            if self.project_for(st["active_tab"]) is None:
                self.active_tab = st["active_tab"]                  # a loose file
        return self.snapshot()

    def _tab_of(self, pid: str | None) -> str | None:
        """The tab to show for a project: the last active one, else its last opened one, else none."""
        if pid in self.project_tab and any(same(t["path"], self.project_tab[pid]) for t in self.tabs):
            return self.project_tab[pid]
        mine = [t["path"] for t in self.tabs if t.get("project") == pid]
        return mine[-1] if mine else None

    def snapshot(self) -> dict:
        return {"projects": [p.info() for p in self.projects.values()], "active_project": self.active_project,
                "tabs": [self._tab_info(t) for t in self.tabs], "active_tab": self.active_tab,
                "settings": self.state.get("settings", {}), "can_back": self.hpos > 0,
                "can_forward": self.hpos < len(self.history) - 1,
                "service": self.service.status() if self.service else {"state": "off"}, "voice": self.voice_status()}

    def _tab_info(self, t: dict) -> dict:
        return {"path": t["path"], "name": os.path.basename(t["path"]), "project": t.get("project"),
                "language": language_of(t["path"])}

    # ------------------------------------------------------------------ projects
    def _add_project(self, root: str) -> Project:
        root = norm(root)
        for p in self.projects.values():
            if same(p.root, root):
                return p
        p = Project(uuid.uuid4().hex[:8], root, os.path.basename(root.rstrip(os.sep)) or root)
        g = Path(root)
        for d in (g, *g.parents):
            if (d / ".git").exists():
                p.git_root = str(d)
                break
        self.projects[p.id] = p
        if self.active_project is None:
            self.active_project = p.id
        self._remember_project(root)
        return p

    def _remember_project(self, root: str) -> None:
        rp = [r for r in self.state["recent_projects"] if not same(r, root)]
        self.state["recent_projects"] = [root, *rp][:30]

    def recent_projects(self) -> list[dict]:
        """Folders opened before (File → Open Recent), open ones marked; missing ones dropped."""
        out = []
        for r in self.state["recent_projects"]:
            if os.path.isdir(r):
                out.append({"root": r, "name": os.path.basename(r.rstrip(os.sep)) or r,
                            "open": any(same(p.root, r) for p in self.projects.values())})
        return out

    def forget_recent(self, root: str | None = None) -> list[dict]:
        self.state["recent_projects"] = [r for r in self.state["recent_projects"] if root and not same(r, root)]
        self.save_soon()
        return self.recent_projects()

    @staticmethod
    def browse(path: str | None = None) -> dict:
        """One folder for the in-window Open dialog (when there is no native one): folders first, then files."""
        if not path:
            path = str(Path.home())
        path = norm(os.path.expanduser(path))
        if os.path.isfile(path):
            path = os.path.dirname(path)
        rows = []
        try:
            with os.scandir(path) as it:
                for e in it:
                    if e.name.startswith(".") and e.name not in (".github",):
                        continue
                    try:
                        d = e.is_dir()
                    except OSError:
                        continue
                    rows.append({"name": e.name, "path": os.path.join(path, e.name), "dir": d,
                                 "git": d and os.path.exists(os.path.join(e.path, ".git"))})
        except OSError as e:
            return {"path": path, "error": str(e), "rows": [], "parent": os.path.dirname(path), "roots": _roots(),
                    "home": str(Path.home())}
        rows.sort(key=lambda r: (not r["dir"], r["name"].lower()))
        parent = os.path.dirname(path)
        return {"path": path, "parent": parent if parent != path else None, "rows": rows,
                "git": os.path.exists(os.path.join(path, ".git")), "roots": _roots(), "home": str(Path.home())}

    def project_for(self, path: str) -> Project | None:
        path = norm(path)
        best = None
        for p in self.projects.values():
            if inside(path, p.root) and (best is None or len(p.root) > len(best.root)):
                best = p
        return best

    def project(self, pid: str | None) -> Project:
        p = self.projects.get(pid or self.active_project or "")
        if not p:
            raise KeyError("no such project")
        return p

    async def open_paths(self, paths: list[str]) -> dict:
        """Folders open as projects, files as tabs (in the project that contains them, or loose)."""
        last = None
        for raw in paths:
            path = norm(raw)
            if os.path.isdir(path):
                p = self._add_project(path)
                self.active_project = p.id
                self.active_tab = self._tab_of(p.id)
                self.emit("projects", self.snapshot())
                last = {"project": p.id}
                if self.service:
                    self.service.open_workspace(p.root)
            elif os.path.isfile(path) or not os.path.exists(path):
                last = await self.open_tab(path)
        self.save_soon()
        return {"opened": last, **self.snapshot()}

    def set_active_project(self, pid: str) -> dict:
        self.project(pid)
        self.active_project = pid
        self.active_tab = self._tab_of(pid)
        self.save_soon()
        self.emit("projects", self.snapshot())
        return self.snapshot()

    def close_project(self, pid: str) -> dict:
        p = self.projects.pop(pid, None)
        if p:
            self.tabs = [t for t in self.tabs if t.get("project") != pid]
            if self.active_project == pid:
                self.active_project = next(iter(self.projects), None)
            if self.active_tab and not any(same(t["path"], self.active_tab) for t in self.tabs):
                self.active_tab = self.tabs[-1]["path"] if self.tabs else None
        self.save_soon()
        self.emit("projects", self.snapshot())
        return self.snapshot()

    # ------------------------------------------------------------------ files
    @staticmethod
    def _version(st: os.stat_result) -> str:
        return f"{st.st_mtime_ns}:{st.st_size}"

    async def read_file(self, path: str) -> dict:
        path = norm(path)

        def r():
            try:
                st = os.stat(path)
            except FileNotFoundError:
                return {"path": path, "text": "", "version": None, "missing": True}
            if st.st_size > MAX_FILE:
                return {"path": path, "text": "", "version": self._version(st), "too_large": st.st_size}
            with open(path, "rb") as fh:
                data = fh.read()
            if b"\0" in data[:8192]:
                return {"path": path, "text": "", "version": self._version(st), "binary": True}
            text = data.decode("utf-8", "replace")
            eol = "\r\n" if "\r\n" in text[:20000] else "\n"
            return {"path": path, "text": text.replace("\r\n", "\n"), "eol": eol, "version": self._version(st),
                    "readonly": not os.access(path, os.W_OK)}
        out = await asyncio.to_thread(r)
        out["language"] = language_of(path)
        p = self.project_for(path)
        out["project"] = p.id if p else None
        out["rel"] = p.rel(path) if p else path
        return out

    async def save_file(self, path: str, text: str, base_version: str | None = None, eol: str = "\n",
                        force: bool = False) -> dict:
        """Write a file. If it changed on disk since `base_version` (another program wrote it), refuse unless
        force: the view asks the user."""
        path = norm(path)

        def w():
            try:
                cur = self._version(os.stat(path))
            except FileNotFoundError:
                cur = None
            if base_version and cur and cur != base_version and not force:
                return {"conflict": True, "version": cur}
            data = (text.replace("\n", eol) if eol != "\n" else text).encode("utf-8")
            tmp = path + ".nspace-tmp"
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
            return {"saved": True, "version": self._version(os.stat(path))}
        res = await asyncio.to_thread(w)
        if res.get("saved"):
            p = self.project_for(path)
            if p:
                p._status = None                      # git status is stale now
                self.emit("tree.changed", {"project": p.id})
            if self.service:
                self.service.file_saved(path)
                self.buffer(path, None)             # saved: the file on disk is the truth again
        return res

    async def stat(self, paths: list[str]) -> dict:
        def s():
            out = {}
            for p in paths:
                try:
                    out[p] = self._version(os.stat(norm(p)))
                except OSError:
                    out[p] = None
            return out
        return await asyncio.to_thread(s)

    # ------------------------------------------------------------------ tabs, recent, history
    async def open_tab(self, path: str, line: int | None = None, col: int | None = None, record: bool = True,
                       end_line: int | None = None, end_col: int | None = None, select: bool = False) -> dict:
        path = norm(path)
        # one file, one tab: navigation results may spell the path in another letter case (g:\x vs G:\X on
        # Windows); the open tab keeps its spelling, a new one gets the file's real one
        known = next((t["path"] for t in self.tabs if same(t["path"], path)), None)
        path = known or (os.path.realpath(path) if os.name == "nt" else path)
        if record:
            self._record_jump(path, line or 1, col or 1)
        if not known:
            p = self.project_for(path)
            self.tabs.append({"path": path, "project": p.id if p else None})
            while len(self.tabs) > self.max_tabs:
                victim = next((t for t in self.tabs if not same(t["path"], path)), None)
                if victim is None:
                    break
                self.tabs.remove(victim)
                self.emit("tab.closed", {"path": victim["path"]})
        self.active_tab = path
        p = self.project_for(path)
        if p:
            self.active_project = p.id
            self.project_tab[p.id] = path
        self._add_recent(path)
        self.save_soon()
        ev = {"path": path, "line": line, "col": col, "end_line": end_line, "end_col": end_col, "select": select,
              **self.snapshot()}
        self.emit("tab.open", ev)
        return ev

    def close_tab(self, path: str) -> dict:
        path = norm(path)
        self.tabs = [t for t in self.tabs if not same(t["path"], path)]
        for pid, t in list(self.project_tab.items()):
            if same(t, path):
                del self.project_tab[pid]
        if self.active_tab and same(self.active_tab, path):
            self.active_tab = self._tab_of(self.active_project)
        self.save_soon()
        return self.snapshot()

    def activate_tab(self, path: str) -> dict:
        path = norm(path)
        self.active_tab = path
        p = self.project_for(path)
        if p:
            self.project_tab[p.id] = path
        self._add_recent(path)
        self.save_soon()
        return self.snapshot()

    def _add_recent(self, path: str) -> None:
        rec = [r for r in self.state["recent"] if not same(r, path)]
        rec.insert(0, path)
        self.state["recent"] = rec[:MAX_RECENT]

    def recent(self) -> list[dict]:
        out = []
        for path in self.state["recent"]:
            p = self.project_for(path)
            out.append({"path": path, "name": os.path.basename(path), "rel": p.rel(path) if p else path,
                        "project": p.name if p else None, "open": any(same(t["path"], path) for t in self.tabs)})
        return out

    def cursor(self, path: str, line: int, col: int) -> None:
        """The view reports where the caret is: the current entry of the navigation history follows it."""
        if 0 <= self.hpos < len(self.history) and same(self.history[self.hpos]["path"], path):
            self.history[self.hpos].update(line=line, col=col)

    def _record_jump(self, path: str, line: int, col: int) -> None:
        # forward entries are dropped by a new jump, like in IDEA
        del self.history[self.hpos + 1:]
        if self.history and same(self.history[-1]["path"], path) and abs(self.history[-1]["line"] - line) < 2:
            self.history[-1].update(line=line, col=col)
        else:
            self.history.append({"path": path, "line": line, "col": col})
        del self.history[:-MAX_HISTORY]
        self.hpos = len(self.history) - 1

    async def navigate(self, direction: int) -> dict | None:
        """Alt+Left / Alt+Right."""
        pos = self.hpos + direction
        if not 0 <= pos < len(self.history):
            return None
        self.hpos = pos
        h = self.history[pos]
        return await self.open_tab(h["path"], h["line"], h["col"], record=False)

    # ------------------------------------------------------------------ tree
    async def git_status(self, pid: str, max_age: float = 2.0) -> dict:
        """{rel path: untracked | added | modified | deleted | conflict} relative to the project root."""
        p = self.project(pid)
        if not p.git_root:
            return {}
        if p._status and time.time() - p._status[0] < max_age:
            return p._status[1]
        if p._status_task and not p._status_task.done():
            return await asyncio.shield(p._status_task)

        async def load():
            out = await git(p.root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", timeout=60)
            res: dict[str, str] = {}
            prefix = os.path.relpath(p.root, p.git_root).replace("\\", "/")
            prefix = "" if prefix == "." else prefix + "/"
            for rec in out.split(b"\0"):
                if len(rec) < 4:
                    continue
                xy, path = rec[:2].decode(), rec[3:].decode("utf-8", "replace")
                if prefix and not path.startswith(prefix):
                    continue
                rel = path[len(prefix):]
                if xy == "??":
                    res[rel] = "untracked"
                elif "U" in xy or xy in ("AA", "DD"):
                    res[rel] = "conflict"
                elif "D" in xy:
                    res[rel] = "deleted"
                elif xy[0] == "A":
                    res[rel] = "added"
                else:
                    res[rel] = "modified"
            p._status = (time.time(), res)
            return res
        p._status_task = asyncio.ensure_future(load())
        return await p._status_task

    async def list_dir(self, pid: str, rel: str = "") -> list[dict]:
        p = self.project(pid)
        base = p.abs(rel) if rel else p.root

        def scan():
            out = []
            try:
                with os.scandir(base) as it:
                    for e in it:
                        if e.name == ".git":
                            continue
                        try:
                            is_dir = e.is_dir()
                        except OSError:
                            is_dir = False
                        r = f"{rel}/{e.name}" if rel else e.name
                        out.append({"name": e.name, "rel": r, "dir": is_dir})
            except OSError:
                pass
            out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
            return out
        items = await asyncio.to_thread(scan)
        p_status = p._status[1] if p._status else None
        if p_status is not None:
            self._decorate(items, p_status)
        return items

    @staticmethod
    def _decorate(items: list[dict], status: dict) -> None:
        dirs = {}
        for path, st in status.items():
            parts = path.split("/")
            for i in range(1, len(parts)):
                dirs.setdefault("/".join(parts[:i]), st)
        for it in items:
            it["status"] = status.get(it["rel"]) if not it["dir"] else dirs.get(it["rel"])

    async def tree_status(self, pid: str) -> dict:
        """Statuses for the tree (runs git status in the background, then the view repaints the colors)."""
        st = await self.git_status(pid)
        return {"project": pid, "status": st}

    async def commit_tree(self, pid: str) -> dict:
        """Changed files and their folders (the commit mode of the tree), expanded."""
        st = await self.git_status(pid, max_age=0)
        root: dict = {"name": "", "rel": "", "dir": True, "children": {}}
        for rel, s in sorted(st.items()):
            node = root
            parts = rel.split("/")
            for i, part in enumerate(parts[:-1]):
                node = node["children"].setdefault(part, {"name": part, "rel": "/".join(parts[:i + 1]), "dir": True,
                                                          "children": {}, "status": s})
            node["children"][parts[-1]] = {"name": parts[-1], "rel": rel, "dir": False, "status": s}

        def flat(n):
            kids = sorted(n["children"].values(), key=lambda x: (not x["dir"], x["name"].lower()))
            return [{**{k: v for k, v in c.items() if k != "children"}, **({"children": flat(c)} if c["dir"] else {})}
                    for c in kids]
        staged = await self._staged(pid)
        return {"project": pid, "tree": flat(root), "count": len(st), "staged": staged}

    async def _staged(self, pid: str) -> list[str]:
        p = self.project(pid)
        if not p.git_root:
            return []
        out = await git(p.root, "diff", "--cached", "--name-only", "-z", "--relative", check=False)
        return [x for x in out.decode("utf-8", "replace").split("\0") if x]

    # ------------------------------------------------------------------ git
    async def git_log(self, pid: str, query: str = "", path: str | None = None, limit: int = 300,
                      ref: str = "HEAD") -> list[dict]:
        """History of the project's branch (or of a file / folder), searched by message, author, e-mail and hash."""
        p = self.project(pid)
        if not p.git_root:
            return []
        fmt = "%H%x1f%h%x1f%an%x1f%ae%x1f%at%x1f%D%x1f%B%x1e"
        args = ["log", f"--format={fmt}", f"-n{5000 if query else limit}", ref]
        if path:
            args += ["--", p.rel(norm(path)) if os.path.isabs(path) else path]
        out = (await git(p.root, *args, timeout=60)).decode("utf-8", "replace")
        q = query.lower().strip()
        rows = []
        for rec in out.split("\x1e"):
            f = rec.strip("\n").split("\x1f")
            if len(f) < 7:
                continue
            h, short, an, ae, at, refs, body = f[:7]
            if q and not (h.startswith(q) or q in body.lower() or q in an.lower() or q in ae.lower()):
                continue
            subject, _, rest = body.strip().partition("\n")
            rows.append({"hash": h, "short": short, "author": an, "email": ae, "time": int(at or 0),
                         "refs": refs, "subject": subject, "body": rest.strip()})
            if len(rows) >= limit:
                break
        return rows

    async def git_commit_files(self, pid: str, commit: str) -> list[dict]:
        p = self.project(pid)
        out = await git(p.root, "show", "--format=", "--name-status", "-z", "--no-renames", "--relative", commit)
        parts = [x for x in out.decode("utf-8", "replace").split("\0") if x]
        names = {"A": "added", "M": "modified", "D": "deleted"}
        return [{"status": names.get(parts[i][0], "modified"), "rel": parts[i + 1]} for i in range(0, len(parts) - 1, 2)]

    async def git_show(self, pid: str, rev: str, rel: str) -> str | None:
        p = self.project(pid)
        prefix = os.path.relpath(p.root, p.git_root).replace("\\", "/") if p.git_root else "."
        spec = f"{rev}:{rel}" if prefix == "." else f"{rev}:{prefix}/{rel}"
        code, out, _ = await run(["git", "show", spec], p.root, 30)
        return out.decode("utf-8", "replace").replace("\r\n", "\n") if code == 0 else None

    async def git_diff(self, pid: str, rel: str, commit: str | None = None) -> dict:
        """Left and right texts of a file: a commit against its parent, or HEAD against the working copy."""
        p = self.project(pid)
        if commit:
            left = await self.git_show(pid, f"{commit}^", rel)
            right = await self.git_show(pid, commit, rel)
            return {"rel": rel, "left": left or "", "right": right or "", "left_title": f"{commit[:8]}^",
                    "right_title": commit[:8], "language": language_of(rel)}
        left = await self.git_show(pid, "HEAD", rel)
        cur = await self.read_file(p.abs(rel))
        return {"rel": rel, "path": p.abs(rel), "left": left or "", "right": cur.get("text", ""), "left_title": "HEAD",
                "right_title": "working copy", "language": language_of(rel), "editable": not cur.get("missing")}

    async def git_stage(self, pid: str, rels: list[str], stage: bool = True) -> dict:
        p = self.project(pid)
        if stage:
            await git(p.root, "add", "--", *rels)
        else:
            await git(p.root, "reset", "-q", "HEAD", "--", *rels, check=False)
        p._status = None
        return await self.commit_tree(pid)

    async def git_commit(self, pid: str, message: str) -> dict:
        p = self.project(pid)
        if not message.strip():
            raise ValueError("empty commit message")
        await git(p.root, "commit", "-q", "-F", "-", input=message.encode("utf-8"))
        p._status = None
        self.emit("tree.changed", {"project": pid})
        return {"committed": True, **await self.commit_tree(pid)}

    async def git_branch(self, pid: str) -> str | None:
        p = self.project(pid)
        if not p.git_root:
            return None
        code, out, _ = await run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], p.root, 5)
        if code == 0:
            return out.decode().strip()
        code, out, _ = await run(["git", "rev-parse", "--short", "HEAD"], p.root, 5)
        return f"detached {out.decode().strip()}" if code == 0 else None

    # ------------------------------------------------------------------ code navigation
    async def code(self, params: dict) -> dict:
        """IDE queries (definition, usages, hierarchy, structure, text, files, classes...): the nspace service
        answers them from its language servers and shared index; while it is unreachable, text and file search run
        here with ripgrep."""
        pid = params.pop("project", None)
        p = self.projects.get(pid or "") or (self.project_for(params["file"]) if params.get("file") else None) \
            or self.projects.get(self.active_project or "")
        if p and not params.get("workspace"):
            params["workspace"] = p.root
        if self.service and self.service.connected:
            try:
                res = await self.service.query(params)
                if p:
                    for r in res.get("rows", []):
                        r.setdefault("abs_path", os.path.join(res.get("workspace", p.root), r["path"]) if r.get("path") else None)
                return res
            except Exception as e:  # noqa: BLE001
                log.info("service query failed: %s", e)
                out = await self._local_code(params, p)
                if not out.get("rows"):
                    out["error"] = str(e)          # say why (e.g. git does not trust the folder), not "nothing found"
                return out
        return await self._local_code(params, p)

    async def _local_code(self, params: dict, p: Project | None) -> dict:
        from nspace.code import search as S
        kind = params.get("kind")
        root = params.get("workspace") or (p.root if p else None)
        out = {"kind": kind, "source": "local", "rows": [], "ready": False}
        if not root:
            return out
        q = params.get("query", "")
        if kind == "text" and q:
            rows, lim, tool = await S.text(root, q, bool(params.get("case_sensitive")), limit=int(params.get("limit") or 1000))
            out.update(rows=rows, limited=lim, source=tool)
        elif kind in ("files", "classes") and q:
            rows, lim, tool = await S.files(root, q, int(params.get("limit") or 300))
            out.update(rows=rows, limited=lim, source=tool)
        elif kind == "usages" and (q or params.get("file")):
            word = q or await self._word_at(params)
            rows, lim, tool = await S.text(root, word, word=True, limit=1000)
            for r in rows:
                r["category"] = "Text matches"
            out.update(rows=rows, limited=lim, source=tool, query=word,
                       groups=[{"category": "Text matches", "count": len(rows), "files": _group_files(rows)}])
        else:
            out["error"] = "needs the nspace service (python -m nspace serve)"
        for r in out["rows"]:
            r.pop("text_full", None)
            r["abs_path"] = os.path.join(root, r["path"])
        return out

    async def _word_at(self, params: dict) -> str:
        f = await self.read_file(params["file"])
        lines = f.get("text", "").split("\n")
        ln = int(params.get("line") or 1)
        if not 0 < ln <= len(lines):
            return ""
        s, c = lines[ln - 1], int(params.get("col") or 1) - 1
        for m in re.finditer(r"[\w$]+", s):
            if m.start() <= c <= m.end():
                return m.group(0)
        return ""

    # ------------------------------------------------------------------ typing: completion, hover, diagnostics
    def _svc(self) -> "ServiceLink":
        if not self.service or not self.service.connected:
            raise RuntimeError("the nspace service is not connected")
        return self.service

    async def complete(self, file: str, line: int, col: int, explicit: bool = False, trigger: str | None = None) -> dict:
        if not self.service or not self.service.connected:
            return {"items": [], "source": "none"}
        return await self.service.post("/api/code/complete", {"file": norm(file), "line": line, "col": col,
                                                              "explicit": explicit, "trigger": trigger})

    async def hover(self, file: str, line: int, col: int) -> dict:
        if not self.service or not self.service.connected:
            return {"markdown": ""}
        return await self.service.post("/api/code/hover", {"file": norm(file), "line": line, "col": col})

    async def diagnostics(self, file: str) -> list:
        if not self.service or not self.service.connected:
            return []
        return await self.service.get("/api/code/diagnostics", {"file": norm(file)})

    def buffer(self, path: str, text: str | None) -> None:
        """The unsaved text of an editor (debounced by the view): the index and the language server see it."""
        if self.service and self.service.connected:
            asyncio.ensure_future(self.service._quiet_post("/api/code/overlay", {"file": norm(path), "text": text}))

    # ------------------------------------------------------------------ voice: toggle the microphone, talk to an agent session
    async def agent_sessions(self) -> list[dict]:
        rows = await self._svc().get("/api/agent/sessions", {"limit": 100})
        p = self.projects.get(self.active_project or "")
        for r in rows:
            r["in_project"] = bool(p and r.get("cwd") and inside(norm(r["cwd"]), p.root))
        rows.sort(key=lambda r: (not r["in_project"], -(r.get("last_seen") or 0)))
        return rows

    def set_agent_session(self, session_id: str | None) -> dict:
        p = self.projects.get(self.active_project or "")
        key = p.root if p else "*"
        m = self.state["settings"].setdefault("agent_sessions", {})
        if session_id:
            m[key] = session_id
        else:
            m.pop(key, None)
        self.save_soon()
        return self.voice_status()

    async def voice_session(self) -> dict | None:
        """The chosen session of this project, else the latest session started in the project's folder."""
        p = self.projects.get(self.active_project or "")
        chosen = self.state["settings"].get("agent_sessions", {}).get(p.root if p else "*")
        if chosen:
            try:
                return await self._svc().get(f"/api/agent/sessions/{chosen}")
            except Exception:  # noqa: BLE001 - gone: fall back
                pass
        rows = await self.agent_sessions()
        if not p:                       # a lone file, no project: the latest session
            return rows[0] if rows else None
        return rows[0] if rows and rows[0]["in_project"] else None

    def voice_status(self) -> dict:
        v = dict(self.voice)
        if v.get("since"):
            v["seconds"] = round(time.time() - v["since"], 1)
        return v

    async def _voice_context(self, ctx: dict | None) -> dict:
        """Where the user is looking, in the form the speech service sends to the agent (0-based lines)."""
        v = {**self.view_state, **(ctx or {})}
        f = v.get("file")
        if not f:
            return {}
        p = self.project_for(f)
        out: dict = {"file": p.rel(f) if p else f, "line": int(v.get("line") or 1) - 1, "column": int(v.get("col") or 1) - 1}
        sel = (v.get("selection") or {}).get("text") if isinstance(v.get("selection"), dict) else None
        if sel:
            out["selection"] = sel[:2000]
        try:
            text = (await self.read_file(f)).get("text", "")
            lines = text.split("\n")
            ln = out["line"]
            if 0 <= ln < len(lines):
                out["line_text"] = lines[ln]
                for m in re.finditer(r"[\w$]+", lines[ln]):
                    if m.start() <= out["column"] <= m.end():
                        out["word"] = m.group(0)
        except Exception:  # noqa: BLE001
            pass
        if v.get("visible"):
            out["visible"] = [int(v["visible"][0]) - 1, int(v["visible"][1]) - 1]
        try:     # the method / class around the caret, from the index (fast); skipped if it does not answer at once
            r = await asyncio.wait_for(self.code({"kind": "structure", "file": f}), 0.8)
            ln1 = out["line"] + 1
            chain = [s for s in r.get("rows", []) if s.get("kind") in ("type", "method") and s.get("begin", s["line"]) <= ln1 <= s.get("end", s["line"])]
            if chain:
                out["symbol"] = max(chain, key=lambda s: s.get("depth", 0)).get("qualified") or chain[-1]["name"]
        except Exception:  # noqa: BLE001
            pass
        if p:
            out["extra"] = {"project": p.name}
        return out

    async def voice_toggle(self, context: dict | None = None) -> dict:
        """First press: the microphone records (what the agent says is cut off). Second press: the recording goes
        to the agent session with where the user is looking."""
        svc = self._svc()
        if self.voice.get("state") == "recording":
            ctx = await self._voice_context(context)
            sess = self.voice.get("session") or {}
            self.voice.update(state="sending")
            self.emit("voice", self.voice_status())
            r = await svc.post("/api/p/speech/listen/stop", {"session": sess.get("id"), "context": ctx,
                                                             "frontend": svc.frontend_id})
            self.voice = {"state": "transcribing", "session": sess, "job": r.get("job"), "seconds": r.get("seconds")}
            self.emit("voice", self.voice_status())
            return self.voice_status()
        sess = await self.voice_session()
        if not sess:
            raise RuntimeError("no agent session for this project: choose one (Alt+Shift+A)")
        try:
            st = await svc.get("/api/p/speech/status")
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("the speech service is off: [speech] enabled = true in the nspace config "
                               "(and scripts/setup_speech)") from e
        if st.get("speaking"):
            await svc.post("/api/p/speech/stop", {})
        ctx = await self._voice_context(context)
        await svc.post("/api/p/speech/listen/start", {"session": sess["id"], "context": ctx, "frontend": svc.frontend_id})
        self.voice = {"state": "recording", "since": time.time(),
                      "session": {"id": sess["id"], "name": sess.get("name") or sess["id"][:8]}}
        self.emit("voice", self.voice_status())
        return self.voice_status()

    async def voice_cancel(self) -> dict:
        if self.voice.get("state") == "recording" and self.service and self.service.connected:
            try:
                await self.service.post("/api/p/speech/listen/cancel", {})
            except Exception:  # noqa: BLE001
                pass
        self.voice = {"state": "idle"}
        self.emit("voice", self.voice_status())
        return self.voice_status()

    def _speech_event(self, ev: dict) -> None:
        t, d = ev["topic"], ev.get("data") or {}
        if t == "speech.transcribed" and self.voice.get("state") in ("transcribing", "sending"):
            self.voice = {"state": "idle", "heard": d.get("text", "")}
            self.emit("voice", self.voice_status())
        elif t in ("speech.speaking", "speech.done"):
            self.emit("speech", {"state": "speaking" if t == "speech.speaking" else "done", "text": d.get("text", "")})
        elif t == "speech.cancelled" and self.voice.get("state") == "recording":
            self.voice = {"state": "idle"}
            self.emit("voice", self.voice_status())

    # ------------------------------------------------------------------ the agent drives the editor
    async def view_command(self, command: str, args: dict, timeout: float = 10) -> Any:
        """Ask the views to do an editor command (from the agent through the nspace service) and wait for the
        first one that reports it done."""
        if command == "editor.state":
            return self.view_state or {"file": self.active_tab}
        cid = uuid.uuid4().hex[:10]
        fut = asyncio.get_running_loop().create_future()
        self._pending_views[cid] = fut
        try:
            if command == "editor.show":
                path = args.get("file")
                if path and not os.path.isabs(path):
                    p = self.projects.get(self.active_project or "")
                    cand = [pp.abs(path) for pp in ([p] if p else []) + list(self.projects.values())]
                    path = next((c for c in cand if os.path.isfile(c)), path)
                if path:
                    await self.open_tab(path, args.get("line"), args.get("col"), end_line=args.get("end_line"),
                                        end_col=args.get("end_col"), select=bool(args.get("select")))
                    args = {**args, "file": norm(path)}
            self.emit("agent.command", {"id": cid, "command": command, "args": args})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending_views.pop(cid, None)

    def view_result(self, cid: str, result: Any) -> None:
        fut = self._pending_views.get(cid)
        if fut and not fut.done():
            fut.set_result(result)

    def set_view_state(self, state: dict) -> None:
        self.view_state = state
        if state.get("file") and state.get("line"):
            self.cursor(state["file"], state["line"], state.get("col", 1))

    # ------------------------------------------------------------------ plugins: their window parts talk to their backends
    async def plugin_ui(self) -> list[dict]:
        """Plugins with a window part (ui.js), loaded by the service."""
        if not self.service or not self.service.connected:
            return []
        return await self.service.get("/api/ui/plugins")

    async def plugin_rpc(self, plugin: str, method: str, args: dict | None = None) -> Any:
        r = await self._svc().post(f"/api/plugins/{plugin}/rpc/{method}",
                                   {"args": args or {}, "frontend": self.service.frontend_id})
        if isinstance(r, dict) and r.get("error"):
            raise RuntimeError(r["error"])
        return r.get("result") if isinstance(r, dict) else r

    async def tool_call(self, name: str, args: dict | None = None) -> Any:
        r = await self._svc().post(f"/api/tools/{name}", {"arguments": args or {}, "frontend": self.service.frontend_id})
        if isinstance(r, dict) and r.get("error"):
            raise RuntimeError(r["error"])
        return r.get("result") if isinstance(r, dict) else r

    async def plugin_log(self, plugin: str, message: str, level: str = "error", stack: str = "", where: str = "window") -> None:
        if self.service and self.service.connected:
            await self.service.post(f"/api/plugins/{plugin}/log",
                                    {"message": message, "level": level, "stack": stack, "where": where})

    async def agent_send(self, text: str, session: str | None = None, meta: dict | None = None) -> dict:
        """A message from the IDE (a plugin) to the project's agent session (the one voice uses)."""
        if not session:
            sess = await self.voice_session()
            if not sess:
                raise RuntimeError("no agent session for this project: choose one (Tools → Agent Session)")
            session = sess["id"]
        return await self._svc().post(f"/api/agent/sessions/{session}/send",
                                      {"text": text, "meta": meta or {}, "source": "nspace-ide"})

    # ------------------------------------------------------------------ the nspace service
    async def stop_service(self) -> dict:
        """File -> Exit and Stop Service: the local nspace service stops too (and is not started again by this IDE)."""
        svc = self.service
        if svc is None or not svc.url:
            return {"stopped": False, "why": "no service"}
        if not re.match(r"https?://(127\.0\.0\.1|localhost)[:/]", svc.url):
            return {"stopped": False, "why": f"not a local service: {svc.url}"}
        svc.start_if_down = False
        try:
            await svc.post("/api/shutdown", {})
            return {"stopped": True}
        except Exception as e:  # noqa: BLE001
            return {"stopped": False, "why": str(e)}

    def connect_service(self, start_if_down: bool = True) -> "ServiceLink":
        if self.service is None:
            self.service = ServiceLink(self, self.service_url, self.service_token, start_if_down)
            self.service.start()
        return self.service

    async def close(self) -> None:
        if self.voice.get("state") == "recording":        # the microphone lives only as long as the IDE
            await self.voice_cancel()
        if self._save_handle:
            self._save_handle.cancel()
            self.save_now()
        if self.service:
            await self.service.stop()


def _group_files(rows: list[dict]) -> list[dict]:
    files: dict[str, list] = {}
    for r in rows:
        files.setdefault(r["path"], []).append(r)
    return [{"path": k, "containers": [{"container": "", "rows": v}]} for k, v in sorted(files.items())]


IDE_COMMANDS = ("ide.commands", "ide.command", "ide.views", "ide.view", "ide.layout", "ide.appearance",
                "ide.plugin.load", "ide.state")


class ServiceLink:
    """The core's connection to the nspace service: code queries, worktree indexing, and the agent's editor
    commands (the IDE registers as a frontend with editor.state / editor.show / editor.clear). Runs in the
    background: the IDE never waits for it at start."""

    def __init__(self, core: IdeCore, url: str | None, token: str, start_if_down: bool):
        self.core = core
        self.url = url
        self.token = token
        self.start_if_down = start_if_down
        self.connected = False
        self.frontend_id: str | None = None
        self.session = None
        self.task: asyncio.Task | None = None
        self.error: str | None = None
        self.started_service = False
        self._restarted = False

    def status(self) -> dict:
        return {"state": "connected" if self.connected else ("starting" if self.started_service else "offline"),
                "url": self.url, "error": self.error}

    def start(self) -> None:
        self.task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
        if self.session:
            await self.session.close()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def _run(self) -> None:
        import aiohttp
        if not self.url:
            from nspace.client import base_url
            self.url, tok = await asyncio.to_thread(base_url)
            self.token = self.token or tok
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=3), headers=self._headers())
        delay = 0.5
        while True:
            try:
                async with self.session.post(self.url + "/api/frontends/register", json={
                        "id": self.frontend_id, "kind": "nspace-ide", "name": "nspace IDE", "focused": True,
                        "capabilities": ["editor", "threads", "voice", "visualizer"],
                        "commands": ["editor.state", "editor.show", "editor.clear", *IDE_COMMANDS]}) as r:
                    r.raise_for_status()
                    self.frontend_id = (await r.json())["id"]
                if await self._restart_if_old():
                    await asyncio.sleep(1.5)
                    continue
                self.connected, self.error, delay = True, None, 0.5
                self.core.emit("service", self.status())
                for p in list(self.core.projects.values()):
                    self.open_workspace(p.root)
                await self._events()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                was = self.connected
                self.connected, self.error = False, str(e)
                if was or delay == 0.5:
                    self.core.emit("service", self.status())
                if self.start_if_down and not self.started_service:
                    self.started_service = await asyncio.to_thread(_start_service)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10)

    async def _restart_if_old(self) -> bool:
        """A local service started from older code (before an update) is stopped; the loop then starts a new one."""
        if self._restarted or not self.start_if_down or not re.match(r"https?://(127\.0\.0\.1|localhost)[:/]", self.url or ""):
            return False
        from nspace import build_id
        try:
            async with self.session.get(self.url + "/api/health") as r:
                h = await r.json()
        except Exception:  # noqa: BLE001
            return False
        if not h.get("build") or h["build"] == build_id():
            if not h.get("build"):
                log.warning("the running nspace service is older than this IDE; restart it to update "
                            "(close the IDE, end the 'nspace serve' process)")
            return False
        log.info("the running service is old code (%s, this IDE %s): restarting it", h["build"], build_id())
        self._restarted = True                   # once per IDE start: never a restart loop
        try:
            await self._post("/api/shutdown", {})
        except Exception as e:  # noqa: BLE001
            log.info("shutdown: %s", e)
            if h.get("pid"):
                await asyncio.to_thread(_kill_pid, int(h["pid"]))
        self.started_service = False
        self.connected = False
        return True

    async def _events(self) -> None:
        import aiohttp
        params = {"frontend": self.frontend_id,
                  "topics": "frontend.command,thread.*,batch.*,code.index.idle,code.lsp.status,code.diagnostics,speech.*,"
                            "plugin.*,ui.*"}
        async with self.session.get(self.url + "/api/events", params=params,
                                    timeout=aiohttp.ClientTimeout(total=None, sock_read=60)) as r:
            r.raise_for_status()
            data: list[str] = []
            async for raw in r.content:
                line = raw.decode("utf-8").rstrip("\r\n")
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    ev = json.loads("\n".join(data))
                    data = []
                    asyncio.ensure_future(self._on_event(ev))

    async def _on_event(self, ev: dict) -> None:
        d = ev.get("data") or {}
        if ev["topic"] == "frontend.command":
            if d.get("frontend") != self.frontend_id:
                return
            try:
                result = await self.core.view_command(d["command"], d.get("args") or {})
                body = {"id": d["id"], "ok": True, "result": result}
            except Exception as e:  # noqa: BLE001
                body = {"id": d["id"], "ok": False, "error": f"{type(e).__name__}: {e}"}
            await self._post(f"/api/frontends/{self.frontend_id}/result", body)
        elif ev["topic"] == "code.diagnostics":
            self.core.emit("diagnostics", d)
        elif ev["topic"].startswith("speech."):
            self.core._speech_event(ev)
        elif ev["topic"].startswith(("plugin.", "ui.")):
            if ev["topic"].startswith("ui.") and d.get("frontend") not in (None, self.frontend_id):
                return
            self.core.emit("plugin.event", {"topic": ev["topic"], "data": d})
        else:
            self.core.emit("service.event", ev)

    async def _post(self, path: str, body: Any) -> Any:
        async with self.session.post(self.url + path, json=body) as r:
            r.raise_for_status()
            return await r.json()

    async def post(self, path: str, body: Any) -> Any:
        async with self.session.post(self.url + path, json=body) as r:
            j = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError((j or {}).get("error") if isinstance(j, dict) else str(j) or r.reason)
            return j

    async def get(self, path: str, params: dict | None = None) -> Any:
        async with self.session.get(self.url + path, params=params) as r:
            j = await r.json(content_type=None) if r.status != 404 else None
            if r.status >= 400:
                raise RuntimeError((j or {}).get("error") if isinstance(j, dict) else f"{r.status} {r.reason}")
            return j

    async def query(self, params: dict) -> dict:
        async with self.session.post(self.url + "/api/code/query", json=params) as r:
            j = await r.json()
            if r.status >= 400:
                raise RuntimeError(j.get("error") if isinstance(j, dict) else str(j))
            return j

    def open_workspace(self, root: str) -> None:
        if self.connected:
            asyncio.ensure_future(self._quiet_post("/api/code/workspaces", {"path": root}))

    def file_saved(self, path: str) -> None:
        if self.connected:
            asyncio.ensure_future(self._quiet_post("/api/code/changed", {"files": [path]}))

    def focus(self, focused: bool) -> None:
        if self.connected and self.frontend_id:
            asyncio.ensure_future(self._quiet_post(f"/api/frontends/{self.frontend_id}/heartbeat", {"focused": focused}))

    async def _quiet_post(self, path: str, body: Any) -> None:
        try:
            await self._post(path, body)
        except Exception as e:  # noqa: BLE001
            log.info("service %s: %s", path, e)


def _kill_pid(pid: int) -> None:
    import subprocess
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _start_service() -> bool:
    """Start `python -m nspace serve` in the background when nothing answers (detached; it outlives the IDE)."""
    import subprocess
    import sys
    if os.environ.get("NSPACE_IDE_NO_SERVICE"):
        return False
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, "-m", "nspace", "serve"], **kw)
        log.info("started the nspace service")
        return True
    except OSError as e:
        log.warning("cannot start the nspace service: %s", e)
        return False
