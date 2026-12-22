"""Plugins.

A plugin is a Python module (a file `name.py` or a package `name/__init__.py`) in `nspace/plugins/` (built-in) or
in one of `plugins.dirs` from the config (user and agent plugins). It defines:

    NAME = "jira"                       # optional, default: the module name
    DESCRIPTION = "..."
    MODES = ("full", "collector")       # where it may load; default ("full",)
    DEFAULTS = {"interval": "every 15m"}   # defaults of [plugins.<name>] in the config

    def setup(ctx: PluginContext):      # sync or async
        @ctx.schedule("poll", ctx.config["interval"])
        async def poll(ev): ...         # runs on the event schedule.<name>.poll

        @ctx.subscribe("ui.ticket.refresh")
        async def on_click(ev): ...

        @ctx.tool("jira_search", "Search Jira with JQL", {"jql": {"type": "string"}}, required=["jql"])
        async def search(args, call): ...

        @ctx.job("jira.refresh")
        async def refresh(job): await job.stage("fetched", {...}); return {...}

    def teardown(ctx): ...              # optional

Collection happens where the data is reachable: `[plugins.<name>] where = "backend" | "collector" | "any"`.
`ctx.collects` is True when this process should collect (register schedules) for the plugin; query tools and
routes are registered by the backend regardless.

Plugins must not change the DB schema. They store data via `ctx.store` (entities, records, props, blobs).

A plugin may be a folder (a package) with more than Python in it; see docs/plugins.md and nspace/plugin_api.md:

    my_plugin/
      __init__.py       the backend, as above (optional: a folder with only ui.js is a window-only plugin)
      plugin.toml       optional: title, description, version
      ui.js             optional: an ES module for the IDE window, `export function activate(ide) {...}`
      assets/ ...       served to the window next to ui.js
      skills/<name>/SKILL.md   optional: agent skills that come with the plugin

The window part talks to the backend part: `ide.backend.call("m", args)` runs `@ctx.rpc("m")`, and `ctx.ui.emit("t", d)`
reaches `ide.backend.on("t", fn)` in every window. A plugin's files are watched: a change reloads it on the fly
(the backend and every window), and errors land in `plugin_logs(name)`, not in a broken IDE.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import logging
import os
import pkgutil
import json
import sys
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from nspace.config import expand
from nspace.core.store import PluginStore

log = logging.getLogger("nspace.plugins")


def files_version(d) -> str:
    """A plugin's version: a fingerprint of its files (names, sizes, times). The same files - the same version from
    one start of the service to the next, so a window that kept the plugin's parts from the last start (to show them
    at once) does not load them again when the service comes; a changed file - a new version."""
    import hashlib
    if not d:
        return f"{int(time.time() * 1000):x}"
    h = hashlib.sha1()
    for p in sorted(Path(d).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and "node_modules" not in p.parts:
            st = p.stat()
            h.update(f"{p.relative_to(d).as_posix()}:{st.st_size}:{st.st_mtime_ns}".encode())
    return h.hexdigest()[:12]


# ---------------------------------------------------------------------------------------------- tools
@dataclass
class ToolCall:
    """What a tool knows about its caller."""
    session_id: str | None = None        # the agent session bound to the MCP connection, if known
    mcp_session: str | None = None
    frontend_id: str | None = None
    service: Any = None


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    func: Callable[[dict, ToolCall], Any]
    owner: str = ""
    local: bool = False                  # must run on the machine where the agent runs (collector forwards the rest)


class ToolRegistry:
    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def add(self, tool: Tool) -> None:
        if tool.name in self.tools and self.tools[tool.name].owner != tool.owner:
            log.warning("tool %s from %s replaces the one from %s", tool.name, tool.owner, self.tools[tool.name].owner)
        self.tools[tool.name] = tool

    def remove_owner(self, owner: str) -> None:
        for k in [k for k, t in self.tools.items() if t.owner == owner]:
            del self.tools[k]

    def list(self) -> list[dict]:
        return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                for t in sorted(self.tools.values(), key=lambda t: t.name)]

    async def call(self, name: str, args: dict, call: ToolCall) -> Any:
        t = self.tools.get(name)
        if not t:
            raise KeyError(f"unknown tool {name}")
        r = t.func(args or {}, call)
        return await r if inspect.isawaitable(r) else r


def schema(props: dict | None = None, required: list[str] | None = None) -> dict:
    s: dict = {"type": "object", "properties": props or {}}
    if required:
        s["required"] = required
    return s


# ---------------------------------------------------------------------------------------------- context
@dataclass
class LoadedPlugin:
    name: str
    module: ModuleType
    ctx: "PluginContext"
    origin: str
    error: str | None = None
    routes: list = field(default_factory=list)
    dir: Path | None = None              # the plugin's folder (a package), where ui.js and assets live
    manifest: dict = field(default_factory=dict)
    version: str = ""                    # changes on every (re)load: the window imports ui.js anew

    @property
    def ui(self) -> bool:
        return bool(self.dir and (self.dir / "ui.js").is_file())

    @property
    def tui(self) -> str | None:
        """The terminal IDE's part (tui.py: activate(tui)), its path."""
        p = self.dir / "tui.py" if self.dir else None
        return str(p) if p and p.is_file() else None


def plugin_dir(module: ModuleType) -> Path | None:
    f = getattr(module, "__file__", None)
    if f and Path(f).name in ("__init__.py", "backend.py"):
        return Path(f).parent
    return getattr(module, "__nspace_dir__", None)


def read_manifest(d: Path | None) -> dict:
    if not d or not (d / "plugin.toml").is_file():
        return {}
    import tomllib
    try:
        return tomllib.loads((d / "plugin.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"error": f"plugin.toml: {e}"}


def plugin_skill_dirs(config) -> list[Path]:
    """skills/<name>/ of the built-in plugin folders and of the user plugin folders (shipped with plugins)."""
    import nspace.plugins as builtin
    roots = [Path(builtin.__path__[0])] + [expand(d) for d in config.get("plugins.dirs", []) or []]
    out = []
    for r in roots:
        for sk in sorted(r.glob("*/skills/*/SKILL.md")) if r.is_dir() else []:
            out.append(sk.parent)
    return out


class PluginLogs(logging.Handler):
    """The last records of every plugin (its logger, failed bus handlers, load errors, errors of its window part)
    for `plugin_logs(name)`: what the agent reads to fix a plugin."""

    def __init__(self, keep: int = 300):
        super().__init__(logging.INFO)
        self.keep = keep
        self.rows: dict[str, deque] = {}

    def add(self, name: str, level: str, message: str, where: str = "backend", stack: str = "") -> None:
        q = self.rows.setdefault(name, deque(maxlen=self.keep))
        q.append({"ts": round(time.time(), 3), "level": level, "where": where, "message": message[:4000],
                  **({"stack": stack[-8000:]} if stack else {})})

    def emit(self, record: logging.LogRecord) -> None:
        try:
            name = None
            if record.name.startswith("nspace.plugin."):
                name = record.name[len("nspace.plugin."):]
            elif record.name == "nspace.bus" and record.levelno >= logging.ERROR and str(record.msg).startswith("handler"):
                name = str(record.args[0]) if record.args else None
            if not name:
                return
            stack = ""
            if record.exc_info:
                stack = "".join(traceback.format_exception(*record.exc_info))
            self.add(name, record.levelname.lower(), record.getMessage(), "backend", stack)
        except Exception:  # noqa: BLE001
            pass

    def get(self, name: str, limit: int = 50, level: str | None = None) -> list[dict]:
        rows = list(self.rows.get(name, ()))
        if level:
            order = ["debug", "info", "warning", "error", "critical"]
            rows = [r for r in rows if order.index(r["level"]) >= order.index(level)] if level in order else rows
        return rows[-limit:]


class UiBridge:
    """The plugin's window part, from the backend."""

    def __init__(self, ctx: "PluginContext"):
        self.ctx = ctx

    async def emit(self, topic: str, data: Any = None, frontend: str | None = None) -> None:
        """Push `data` to `ide.backend.on(topic)` of this plugin in every IDE window (or one frontend)."""
        await self.ctx.service.bus.emit(f"ui.{self.ctx.name}.{topic}", {"plugin": self.ctx.name, "topic": topic,
                                        "frontend": frontend, "data": data}, source=self.ctx.name, persist=False)

    async def command(self, command_id: str, args: dict | None = None, frontend: str | None = None,
                      timeout: float = 30) -> Any:
        """Run an IDE command (any plugin's, or a built-in one) in the user's window and return its result."""
        s = self.ctx.service
        fe = s.pick_frontend(explicit=frontend, command="ide.command")
        if not fe:
            raise RuntimeError("no IDE window is connected")
        return await s.frontend_call(fe["id"], "ide.command", {"id": command_id, "args": args or {}}, timeout)


class AgentBridge:
    """The plugin talks to agent sessions."""

    def __init__(self, ctx: "PluginContext"):
        self.ctx = ctx

    async def send(self, text: str, session: str, meta: dict | None = None) -> dict:
        return await self.ctx.service.send_to_session(session, text, "message", {"plugin": self.ctx.name, **(meta or {})},
                                                      source=f"plugin:{self.ctx.name}")

    async def skill(self, name: str, session: str, args: Any = None, text: str = "") -> dict:
        """Ask the session to run a skill (Claude Code: /<name>), with arguments and an optional note."""
        body = f"/{name}" + (f" {json.dumps(args, ensure_ascii=False)}" if args not in (None, "", {}) else "")
        if text:
            body += f"\n\n{text}"
        return await self.send(body, session, {"skill": name})


class SecretsBridge:
    """The plugin's secrets (API tokens): only the ones it declared (SECRETS / [secrets] in plugin.toml), read when
    needed and not kept. A missing one: the IDE asks the user (on the plugin's first start, and again on a read).

        SECRETS = {"teamcity.token": {"title": "TeamCity access token", "url": "https://tc/profile.html?item=accessTokens"}}
        token = ctx.secrets.get("teamcity.token")                   # raises SecretMissing until the user sets it
        await ctx.run(["tc", "..."], env=ctx.secrets.env({"TEAMCITY_TOKEN": "teamcity.token"}))
        await ctx.secrets.ask("teamcity.token", "the server rejected the token")   # expired: ask the user again
    """

    def __init__(self, ctx: "PluginContext"):
        self.ctx = ctx
        self.declared: dict[str, dict] = {}

    def _check(self, name: str) -> None:
        if name not in self.declared:
            raise PermissionError(f"plugin {self.ctx.name} did not declare the secret {name!r} "
                                  f"(SECRETS = {{{name!r}: {{...}}}} in the plugin)")

    def has(self, name: str) -> bool:
        self._check(name)
        return self.ctx.service.secrets.has(name)

    def get(self, name: str) -> str:
        from nspace.secrets import SecretMissing
        self._check(name)
        try:
            return self.ctx.service.secrets.get(name, who=f"plugin:{self.ctx.name}")
        except SecretMissing:
            asyncio.ensure_future(self.ctx.service.secrets_announce(f"{self.ctx.name} needs it"))
            raise

    def env(self, mapping: dict[str, str]) -> dict[str, str]:
        """{ENV_VAR: secret name} -> {ENV_VAR: value}, for ctx.run(..., env=...): the value goes to the child process
        only."""
        return {var: self.get(name) for var, name in mapping.items()}

    async def ask(self, name: str, reason: str = "") -> None:
        """Ask the user for the secret again (it was rejected, it expired): the stored one is dropped."""
        self._check(name)
        await self.ctx.service.secret_delete(name, who=f"plugin:{self.ctx.name}")
        await self.ctx.service.secrets_announce(reason or f"{self.ctx.name} asks for {name} again")

    def on_change(self, fn: Callable) -> Callable:
        """fn(name, is_set) when one of the plugin's secrets is set or removed (e.g. start collecting)."""
        async def h(ev):
            d = ev.get("data") if isinstance(ev, dict) else getattr(ev, "data", None)
            d = d or {}
            if d.get("name") in self.declared:
                r = fn(d["name"], d.get("set"))
                if inspect.isawaitable(r):
                    await r
        self.ctx.service.bus.subscribe("secrets.changed", h, owner=self.ctx.name)
        return fn


class ReviewNotesBridge:
    """Review notes a plugin collects (a pull request's review comments): the IDE shows them in Code Notes → Review
    by the repository and the branch of the worktree; the user's answers are sent to the agent session."""

    def __init__(self, ctx):
        self.ctx = ctx

    async def put(self, external_id: str, *, repo: str, branch: str | None, file: str | None = None,
                  line: int | None = None, end_line: int | None = None, title: str | None = None,
                  url: str | None = None, status: str | None = None, messages: list[dict] | None = None,
                  snippet: str | None = None) -> dict:
        """One review thread, made or updated: repo 'owner/name' (or a remote URL); line / end_line 1-based; status
        open | resolved (the pull request's: resolved makes the note fixed, open brings back one the plugin closed);
        messages [{id, author, text, created_at?, url?}] - the ones it has are skipped."""
        anchor = {"file": file, **({"start": {"line": line - 1}, "end": {"line": (end_line or line) - 1}} if line else {}),
                  **({"snippet": snippet} if snippet else {}), **({"branch": branch} if branch else {})} if file else None
        return await self.ctx.service.threads.put_review(self.ctx.name, str(external_id), repo=repo, branch=branch,
                                                         anchor=anchor, title=title, url=url, status=status,
                                                         messages=messages)

    async def remove(self, external_id: str) -> bool:
        """The comment is gone from the pull request: the note stays, as removed (its number with it)."""
        return await self.ctx.service.threads.remove_review(self.ctx.name, str(external_id))

    async def list(self, repo: str | None = None, branch: str | None = None) -> list[dict]:
        rows = await self.ctx.service.threads.list(None, None, None, 10000, None, branch, True, "review",
                                                   [repo] if repo else None)
        return [r for r in rows if r.get("source") == self.ctx.name]


class PluginContext:
    def __init__(self, service, name: str, config: dict, origin: str):
        self.service = service
        self.name = name
        self.config = config
        self.origin = origin
        self.mode: str = service.config.mode
        where = config.get("where", "backend")
        self.collects = (self.mode == "full" and where in ("backend", "any")) or \
                        (self.mode == "collector" and where in ("collector", "any"))
        self.store = PluginStore(service.store, name)
        self.log = logging.getLogger(f"nspace.plugin.{name}")
        self.files_dir = service.config.files_dir / "plugins" / name
        self.routes: list[tuple[str, str, Callable]] = []
        self.cleanups: list[Callable] = []
        self.rpcs: dict[str, Callable] = {}
        self.dir: Path | None = None     # the plugin's folder, when it is a package
        self.ui = UiBridge(self)
        self.agent = AgentBridge(self)
        self.secrets = SecretsBridge(self)
        self.review_notes = ReviewNotesBridge(self)

    def on_unload(self, fn: Callable) -> Callable:
        """Run `fn()` (sync or async) when the plugin is unloaded or reloaded (e.g. unregister a language)."""
        self.cleanups.append(fn)
        return fn

    # -------------------------------------------------------------- events
    def subscribe(self, pattern: str, handler: Callable | None = None):
        def deco(fn):
            self.service.bus.subscribe(pattern, fn, owner=self.name)
            return fn
        return deco(handler) if handler else deco

    async def emit(self, topic: str, data: Any = None, session_id: str | None = None) -> dict:
        return await self.service.bus.emit(topic, data, source=self.name, session_id=session_id)

    # -------------------------------------------------------------- schedules
    def schedule(self, name: str, spec: str, handler: Callable | None = None, always: bool = False):
        """Register `schedule.<plugin>.<name>`. Only where the plugin collects, unless always=True."""
        full = f"{self.name}.{name}"

        def deco(fn):
            if self.collects or always:
                self.service.scheduler.add(full, spec, owner=self.name)
                self.service.bus.subscribe(f"schedule.{full}", fn, owner=self.name)
            return fn
        return deco(handler) if handler else deco

    # -------------------------------------------------------------- tools, jobs, routes
    def tool(self, name: str, description: str, properties: dict | None = None, required: list[str] | None = None,
             local: bool = False):
        def deco(fn):
            self.service.tools.add(Tool(name, description, schema(properties, required), fn, self.name, local))
            return fn
        return deco

    def job(self, kind: str, lane: str | None = None, description: str = ""):
        def deco(fn):
            self.service.jobs.register(kind, fn, lane=lane, owner=self.name, description=description)
            return fn
        return deco

    def rpc(self, name: str, handler: Callable | None = None):
        """A method of the plugin's window part: `ide.backend.call(name, args)` -> fn(args, call) (sync or async).
        The agent calls it too: plugin_call(plugin, name, args)."""
        def deco(fn):
            self.rpcs[name] = fn
            return fn
        return deco(handler) if handler else deco

    async def call_rpc(self, name: str, args: dict, call: ToolCall | None = None) -> Any:
        fn = self.rpcs.get(name)
        if fn is None:
            raise KeyError(f"plugin {self.name} has no rpc {name} (has: {', '.join(sorted(self.rpcs)) or 'none'})")
        try:
            r = fn(args or {}, call or ToolCall(service=self.service))
            return await r if inspect.isawaitable(r) else r
        except Exception:
            self.log.exception("rpc %s failed", name)
            raise

    def route(self, method: str, path: str):
        """HTTP route under /api/p/<plugin>/<path>; handler(request) -> aiohttp response or JSON-able."""
        def deco(fn):
            self.routes.append((method.upper(), path.lstrip("/"), fn))
            return fn
        return deco

    # -------------------------------------------------------------- helpers
    async def run(self, args: list[str], timeout: float = 120, cwd: str | None = None, input: bytes | None = None,
                  env: dict | None = None) -> tuple[int, str, str]:
        """Run a CLI (gh, tc, git...) without a shell. Returns (exit code, stdout, stderr)."""
        e = {**os.environ, **(env or {})}
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=e, stdin=asyncio.subprocess.PIPE if input else None,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(input), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TimeoutError(f"{args[0]} timed out after {timeout}s")
        return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def http(self):
        return await self.service.http_session()

    def path(self, p: str) -> Path:
        return expand(p)


# ---------------------------------------------------------------------------------------------- loader
class PluginManager:
    def __init__(self, service):
        self.service = service
        self.loaded: dict[str, LoadedPlugin] = {}
        self.loaded_at: dict[str, float] = {}        # when each plugin was (re)loaded: the watcher skips older writes
        self.failed: dict[str, str] = {}
        self._contexts: dict[str, PluginContext] = {}
        self.logs = PluginLogs()
        logging.getLogger("nspace").addHandler(self.logs)
        self._watch: asyncio.Task | None = None
        self._stop_watch = None

    def _candidates(self) -> list[tuple[str, str]]:
        """(module name or file path, origin)."""
        out = []
        import nspace.plugins as builtin
        for info in pkgutil.iter_modules(builtin.__path__):
            if not info.name.startswith("_"):
                out.append((f"nspace.plugins.{info.name}", "builtin"))
        for d in self.service.config.get("plugins.dirs", []) or []:
            p = expand(d)
            if not p.is_dir():
                continue
            for entry in sorted(p.iterdir()):
                if entry.name.startswith(("_", ".")):
                    continue
                if entry.suffix == ".py" or (entry.is_dir() and any((entry / f).exists() for f in
                                                                     ("__init__.py", "backend.py", "ui.js", "plugin.toml"))):
                    out.append((str(entry), "user"))
        return out

    def user_dirs(self) -> list[Path]:
        return [p for p in (expand(d) for d in self.service.config.get("plugins.dirs", []) or []) if p.is_dir()]

    def _import(self, ref: str, reload: bool = False) -> ModuleType:
        if os.path.sep not in ref and not ref.endswith(".py") and "/" not in ref:
            mod = importlib.import_module(ref)
            return importlib.reload(mod) if reload else mod
        path = Path(ref)
        name = path.stem if path.suffix == ".py" else path.name
        modname = f"nspace_user_plugins.{name}"
        if path.is_dir() and not (path / "__init__.py").exists() and not (path / "backend.py").exists():
            mod = ModuleType(modname)                  # a window-only plugin: ui.js (and plugin.toml), no Python
            mod.__nspace_dir__ = path
            mod.setup = lambda ctx: None
            return mod
        if reload:
            for k in [k for k in sys.modules if k == modname or k.startswith(modname + ".")]:
                del sys.modules[k]                     # its submodules are imported anew too
        file = path if path.suffix == ".py" else (path / "__init__.py" if (path / "__init__.py").exists() else path / "backend.py")
        spec = importlib.util.spec_from_file_location(modname, file,
                                                      submodule_search_locations=[str(path)] if path.is_dir() else None)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        spec.loader.exec_module(mod)
        return mod

    async def load_all(self) -> None:
        disabled = set(self.service.config.get("plugins.disabled", []) or [])
        for ref, origin in self._candidates():
            await self._load(ref, origin, disabled)

    async def _load(self, ref: str, origin: str, disabled: set, reload: bool = False) -> LoadedPlugin | None:
        short = Path(ref).stem if origin == "user" else ref.rsplit(".", 1)[-1]
        try:
            mod = self._import(ref, reload)
        except Exception:  # noqa: BLE001
            self.failed[short] = traceback.format_exc()
            log.error("plugin %s failed to import:\n%s", short, self.failed[short])
            self.logs.add(short, "error", "import failed", "load", self.failed[short])
            return None
        d = plugin_dir(mod)
        manifest = read_manifest(d)
        name = manifest.get("name") or getattr(mod, "NAME", short)
        if name in disabled or not hasattr(mod, "setup"):
            return None
        modes = getattr(mod, "MODES", ("full",))
        cfg = {**getattr(mod, "DEFAULTS", {}), **self.service.config.plugin(name)}
        if cfg.get("enabled") is False:
            return None
        if self.service.config.mode not in modes:
            return None
        if self.service.config.mode == "collector" and cfg.get("where", "backend") not in ("collector", "any"):
            return None
        ctx = PluginContext(self.service, name, cfg, ref)
        ctx.dir = d
        try:
            from nspace.secrets import declared_secrets
            ctx.secrets.declared = declared_secrets(mod, manifest)
        except Exception as e:  # noqa: BLE001
            self.failed[name] = f"secrets: {e}"
            self.logs.add(name, "error", f"secrets: {e}", "load")
            return None
        self._contexts[name] = ctx
        lp = LoadedPlugin(name, mod, ctx, ref, dir=d, manifest=manifest, version=files_version(d))
        try:
            r = mod.setup(ctx)
            if inspect.isawaitable(r):
                await r
        except Exception:  # noqa: BLE001
            self._unregister(name)
            self.failed[name] = traceback.format_exc()
            log.error("plugin %s setup failed:\n%s", name, self.failed[name])
            self.logs.add(name, "error", "setup failed", "load", self.failed[name])
            return None
        self.failed.pop(name, None)
        self.loaded[name] = lp
        self.loaded_at[name] = time.time()
        if any(not self.service.secrets.has(n) and not sp["optional"] for n, sp in ctx.secrets.declared.items()):
            asyncio.ensure_future(self.service.secrets_announce(f"{name} needs it"))   # the first start: ask the user
        log.info("plugin %s loaded (%s)%s", name, origin, " collecting" if ctx.collects else "")
        return lp

    def _unregister(self, name: str) -> None:
        ctx = self._contexts.pop(name, None)
        for fn in (ctx.cleanups if ctx else []):
            try:
                r = fn()
                if inspect.isawaitable(r):
                    asyncio.ensure_future(r)
            except Exception:  # noqa: BLE001
                log.exception("plugin %s cleanup", name)
        s = self.service
        s.bus.unsubscribe_owner(name)
        s.tools.remove_owner(name)
        s.jobs.unregister_owner(name)
        s.scheduler.remove_owner(name)

    async def unload(self, name: str) -> None:
        lp = self.loaded.pop(name, None)
        if not lp:
            return
        td = getattr(lp.module, "teardown", None)
        if td:
            try:
                r = td(lp.ctx)
                if inspect.isawaitable(r):
                    await r
            except Exception:  # noqa: BLE001
                log.exception("plugin %s teardown", name)
        self._unregister(name)

    async def reload(self, name: str) -> dict:
        lp = self.loaded.get(name)
        ref, origin = (lp.origin, "user" if not lp.origin.startswith("nspace.") else "builtin") if lp else (None, None)
        if not ref:
            for r, o in self._candidates():
                short = Path(r).stem if o == "user" else r.rsplit(".", 1)[-1]
                if short == name:
                    ref, origin = r, o
        if not ref:
            raise KeyError(f"no plugin {name}")
        await self.unload(name)
        if origin == "builtin":                # its submodules too (nspace.plugins.<name>.*)
            for k in [k for k in sys.modules if k.startswith(ref + ".")]:
                del sys.modules[k]
        new = await self._load(ref, origin, set(), reload=True)
        if new:
            self.service.on_plugin_routes_changed()
        await self._announce(name)
        return {"name": name, "loaded": bool(new), "error": self.failed.get(name),
                "ui": bool(new and new.ui), "tui": new.tui if new else None, "version": new.version if new else None}

    async def _announce(self, name: str) -> None:
        """Every IDE window reloads the plugin's window part."""
        lp = self.loaded.get(name)
        try:
            await self.service.bus.emit("plugin.reloaded", {"name": name, "loaded": bool(lp), "ui": bool(lp and lp.ui), "tui": lp.tui if lp else None,
                                                            "version": lp.version if lp else None},
                                        source="plugins", persist=False)
        except Exception:  # noqa: BLE001 - the bus is stopping
            pass

    async def ui_changed(self, name: str) -> None:
        """Only window files changed (ui.js, assets): a new version, no backend reload."""
        lp = self.loaded.get(name)
        if lp and (v := files_version(lp.dir)) != lp.version:     # the same files (a late event of the load): nothing
            lp.version = v
            await self._announce(name)

    def ui_list(self) -> list[dict]:
        out = []
        for name, lp in sorted(self.loaded.items()):
            if lp.ui:
                m = lp.manifest
                out.append({"name": name, "version": lp.version, "title": m.get("title") or name,
                            "description": m.get("description") or getattr(lp.module, "DESCRIPTION", ""),
                            "rpc": sorted(lp.ctx.rpcs), "builtin": lp.origin.startswith("nspace.")})
        return out

    def tui_list(self) -> list[dict]:
        return [{"name": name, "version": lp.version, "tui": lp.tui} for name, lp in sorted(self.loaded.items()) if lp.tui]

    # -------------------------------------------------------------- live reload of user plugins
    def start_watch(self) -> None:
        if self._watch or not self.service.config.get("plugins.watch", True):
            return
        for d in self.service.config.get("plugins.dirs", []) or []:
            try:
                expand(d).mkdir(parents=True, exist_ok=True)      # the agent's first plugin is watched too
            except OSError:
                pass
        dirs = self.user_dirs()
        if self.service.config.get("plugins.watch_builtin", False):
            import nspace.plugins as builtin
            dirs.append(Path(builtin.__path__[0]))
        if not dirs:
            return
        try:
            import watchfiles  # noqa: F401
        except ImportError:
            return
        import threading
        self._stop_watch = threading.Event()
        self._watch = asyncio.ensure_future(self._watch_loop(dirs))

    async def stop_watch(self) -> None:
        if self._stop_watch:
            self._stop_watch.set()
        if self._watch:
            self._watch.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self._watch), 2)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
            self._watch = None

    def _owner_of(self, path: Path, dirs: list[Path]) -> tuple[str, str] | None:
        """(plugin name, 'py' | 'ui') of a changed file."""
        for d in dirs:
            try:
                rel = path.resolve().relative_to(d.resolve())
            except ValueError:
                continue
            if not rel.parts or rel.parts[0].startswith(("_", ".")) or "__pycache__" in rel.parts:
                return None
            top = rel.parts[0]
            short = top[:-3] if top.endswith(".py") else top
            for name, lp in self.loaded.items():
                if lp.dir and lp.dir.resolve() == (d / top).resolve() or Path(lp.origin).stem == short \
                        or lp.origin.rsplit(".", 1)[-1] == short:
                    return name, "py" if path.suffix in (".py", ".toml") else "ui"
            return short, "py"                      # a new plugin
        return None

    async def _watch_loop(self, dirs: list[Path]) -> None:
        from watchfiles import awatch
        try:
            async for changes in awatch(*dirs, stop_event=self._stop_watch, rust_timeout=1000, debounce=400,
                                        step=100, recursive=True):
                todo: dict[str, str] = {}
                newest: dict[str, float] = {}
                for _, p in changes:
                    o = self._owner_of(Path(p), dirs)
                    if o:
                        todo[o[0]] = "py" if "py" in (o[1], todo.get(o[0])) else "ui"
                        try:
                            newest[o[0]] = max(newest.get(o[0], 0), Path(p).stat().st_mtime)
                        except OSError:
                            newest[o[0]] = time.time()          # deleted: a change
                for name, kind in todo.items():
                    if kind == "py" and name in self.loaded and newest.get(name, 0) < self.loaded_at.get(name, 0):
                        continue           # already loaded after these writes (plugin_scaffold, plugin_check reload)
                    try:
                        if kind == "ui" and name in self.loaded:
                            await self.ui_changed(name)
                        else:
                            r = await self.reload(name)
                            log.info("plugin %s reloaded after a change: %s", name, "ok" if r["loaded"] else "failed")
                    except KeyError:
                        pass
                    except Exception:  # noqa: BLE001
                        log.exception("reload of %s", name)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("plugin watcher stopped")

    def info(self) -> list[dict]:
        out = []
        for name, lp in sorted(self.loaded.items()):
            out.append({"name": name, "origin": lp.origin, "description": getattr(lp.module, "DESCRIPTION", ""),
                        "collects": lp.ctx.collects, "dir": str(lp.dir) if lp.dir else None, "ui": lp.ui,
                        "rpc": sorted(lp.ctx.rpcs),
                        "tools": [t.name for t in self.service.tools.tools.values() if t.owner == name],
                        "schedules": [n for n, (_, o) in self.service.scheduler.specs.items() if o == name],
                        "jobs": [k for k, v in self.service.jobs.kinds.items() if v.owner == name]})
        for name, err in sorted(self.failed.items()):
            out.append({"name": name, "error": err.strip().splitlines()[-1]})
        return out
