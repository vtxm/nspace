"""The plugins' parts of the terminal IDE: a plugin's `tui.py` with `activate(tui)`, the terminal's counterpart of the
window's ui.js and `activate(ide)` (docs/plugins.md). The plugin draws its own windows with Textual; the host gives it
what the window's `ide` gives a ui.js, as far as a terminal has it:

  tui.screens.register(id, title=, create=, key=)   a screen of its own in place of the IDE (the window's ide.screens):
                                                    create(tui, **args) -> a textual Screen; key: its digit in Ctrl+E
  tui.screens.show(id, **args) / hide()
  tui.commands.register(id, title=, run=, keys=, panel=, description=)
                                                    in F1, for the agent (ide.command) and, with panel, in Ctrl+E;
                                                    run(**args) may be async; keys: the hint shown (no binding)
  tui.commands.run(id, **args)                      any command: a plugin's or the IDE's own (action name)
  tui.backend.call(method, args) / on(topic, fn)    the plugin's @ctx.rpc and its ctx.ui.emit(topic, data)
  tui.rpc(plugin, method, args) / tool(name, args)  another plugin's rpc, any MCP tool
  tui.agent.send(text, session=None)
  tui.ui.notify / pick / prompt / doc / tree        a message, the quick picker, a line, a markdown text, a tree in
                                                    the bottom panel ({label, path, line, children})
  tui.editor.open(path, line=None) / here()         open a file; the caret's file and line
  tui.project()                                     the active project's root
  tui.run_external(argv, cwd=, env=, banner=)       a program that needs a terminal (a player): on Windows in a console window of its own
  tui.panels.register(id, title=, create=, key=, area="right"|"bottom"|"left")
                                                    a panel of an area of the IDE (left: in place of the project tree,
                                                    one at a time; right, bottom: a tab beside the others)
                                                    (the window's areas): create(tui, **args) -> a widget; it may have
                                                    update_args(**args), shown(), focus_target(); key: its Ctrl+E digit
  tui.panels.show(id, focus=True, **args) / toggle(id) / hide(area)
  tui.storage                                       the plugin's own settings dict (saved with the IDE's state)
  tui.app / tui.core                                the Textual app and the IDE core, for what the API does not cover

Everything a plugin registered goes away when it is unloaded or reloaded; an error in a plugin is its own: shown,
logged to the service (plugin_logs), never the IDE's.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import os
import subprocess
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

SYSTEM = Path(__file__).resolve().parent.parent / "plugins"


@dataclass
class Command:
    id: str
    title: str
    run: Callable
    plugin: str
    keys: str = ""
    panel: str | None = None
    description: str = ""


@dataclass
class ScreenSpec:
    id: str
    title: str
    create: Callable
    plugin: str
    key: str | None = None


@dataclass
class Loaded:
    name: str
    path: str
    version: str
    module: Any = None
    api: "TuiApi | None" = None
    error: str | None = None
    owned: list = field(default_factory=list)


class _Screens:
    def __init__(self, api):
        self.api = api

    def register(self, id: str, *, title: str, create: Callable, key: str | None = None):
        h = self.api.host
        h.screens[id] = ScreenSpec(id, title, self.api._guard(create), self.api.name, key)
        self.api._own(lambda: h.screens.pop(id, None))

    def show(self, id: str, **args):
        self.api.host.show_screen(id, **args)

    def hide(self):
        self.api.host.hide_screen()


@dataclass
class PanelSpec:
    id: str
    title: str
    create: Callable
    plugin: str
    key: str | None = None
    area: str = "right"


class _Panels:
    """Panels of the IDE's right area (the window's area 'right'): tabs side by side, beside the editor."""

    def __init__(self, api):
        self.api = api

    def register(self, id: str, *, title: str, create: Callable, key: str | None = None, area: str = "right"):
        if area not in ("left", "right", "bottom"):
            raise ValueError(f"no area {area} (left, right, bottom)")
        h = self.api.host
        h.panels_[id] = PanelSpec(id, title, self.api._guard(create), self.api.name, key, area)

        def undo():
            h.panels_.pop(id, None)
            if hasattr(h.app, "drop_panel"):
                h.app.drop_panel(id)
        self.api._own(undo)

    def show(self, id: str, focus: bool = True, **args):
        self.api.app.show_panel(id, focus=focus, **args)

    def toggle(self, id: str):
        self.api.app.toggle_panel(id)

    def hide(self, area: str = "right"):
        self.api.app.hide_area(area)


class _Commands:
    def __init__(self, api):
        self.api = api

    def register(self, id: str, *, title: str, run: Callable, keys: str = "", panel: str | None = None, description: str = "",
                 menu: str | None = None):
        h = self.api.host
        h.commands[id] = Command(id, title, self.api._guard(run), self.api.name, keys, panel, description)
        self.api._own(lambda: h.commands.pop(id, None))
        if menu:                                         # in a menu of the menu bar, as the window's spec.menu
            self.api.menus.add(menu, id)

    async def run(self, id: str, /, **args):
        return await self.api.host.run_command(id, args)


class _Menus:
    """The menu bar's menus (the window's ide.menus): a plugin's command in File, View... or a menu of its own."""

    def __init__(self, api):
        self.api = api

    def add(self, menu: str, command_id: str):
        app, h = self.api.app, self.api.host
        cmd = h.commands.get(command_id)
        item = (cmd.title if cmd else command_id, f"plugin('command:{command_id}')")
        menus = app.__dict__.setdefault("plugin_menus", {})
        menus.setdefault(menu.lower(), []).append(item)
        app.render_top()

        def undo():
            xs = menus.get(menu.lower()) or []
            if item in xs:
                xs.remove(item)
            if not xs:
                menus.pop(menu.lower(), None)
            app.render_top()
        self.api._own(undo)


class _Statusbar:
    """Items of a plugin at the right end of the status line (the window's ide.statusbar): set(id, text, style, title,
    command, blink) - command: a plugin command run on a click; blink: the item flashes (it wants the user's eye)."""

    def __init__(self, api):
        self.api = api

    def set(self, id: str, text: str, style: str = "", command: str | None = None, blink: bool = False, title: str = ""):
        app = self.api.app
        items = app.__dict__.setdefault("status_items", {})
        first = id not in items
        items[id] = {"text": text, "style": style, "command": command, "blink": blink, "title": title}
        if first:
            self.api._own(lambda: self.clear(id))
        app.render_status()

    def clear(self, id: str):
        app = self.api.app
        if (app.__dict__.get("status_items") or {}).pop(id, None) is not None:
            app.render_status()


class _Backend:
    def __init__(self, api):
        self.api = api

    async def call(self, method: str, args: dict | None = None):
        return await self.api.core.plugin_rpc(self.api.name, method, args or {})

    def on(self, topic: str, fn: Callable):
        h, key = self.api.host, (self.api.name, topic)
        w = self.api._guard(fn)
        h.handlers.setdefault(key, []).append(w)
        self.api._own(lambda: h.handlers.get(key, []).remove(w) if w in h.handlers.get(key, []) else None)


class _Agent:
    def __init__(self, api):
        self.api = api

    async def send(self, text: str, session: str | None = None):
        return await self.api.core.agent_send(text, session)


class _Ui:
    def __init__(self, api):
        self.api = api

    def notify(self, message: str, severity: str = "information", timeout: float = 5, title: str = ""):
        self.api.app.notify(message, severity=severity, timeout=timeout, title=title or self.api.name)

    def pick(self, title: str, source: Callable, render: Callable, take: Callable, allow_empty: bool = True):
        """The quick picker: source(query) -> rows (async), render(row, query) -> text, take(row)."""
        app = self.api.app
        app._pick(title, source, render, lambda r: self.api.host.fire(self.api._guard(take), r), allow_empty=allow_empty)

    async def prompt(self, title: str, value: str = "") -> str | None:
        """The user's answer. Awaited in the IDE's own loop (an app handler, app.call_later) it would never come -
        no key reaches the window while that loop waits: an error says so instead of a frozen IDE (run it from a
        key of a widget, or in a worker: host.fire)."""
        from nspace.ide.tui import Prompt
        app = self.api.app
        if app._task is not None and asyncio.current_task() is app._task:       # the IDE's own loop itself
            raise RuntimeError(f"prompt {title!r} awaited in the IDE's own loop: it would freeze the IDE")
        fut = asyncio.get_running_loop().create_future()
        app.push_screen(Prompt(title, value, fut), lambda v: fut.done() or fut.set_result(v))
        return await fut

    async def confirm(self, text: str, yes: str = "OK", no: str = "Cancel") -> bool:
        """The user's yes or no (the window's ide.ui.confirm); the same rule as prompt: not in the IDE's own loop."""
        from nspace.ide.tui import Confirm
        app = self.api.app
        if app._task is not None and asyncio.current_task() is app._task:
            raise RuntimeError(f"confirm {text[:40]!r} awaited in the IDE's own loop: it would freeze the IDE")
        fut = asyncio.get_running_loop().create_future()
        app.push_screen(Confirm(text, yes, no, fut), lambda v: fut.done() or fut.set_result(bool(v)))
        return bool(await fut)

    def doc(self, title: str, markdown: str):
        from nspace.ide.tui_extra import Doc
        self.api.app.push_screen(Doc(title, markdown))

    def tree(self, title: str, roots: list[dict]):
        """A tree in the bottom panel: nodes {label (str or rich Text), path, line, children, expand}; Enter opens."""
        self.api.app.show_tree(title, roots)


class _Editor:
    def __init__(self, api):
        self.api = api

    async def open(self, path: str, line: int | None = None):
        await self.api.core.open_tab(path, line=line) if line else await self.api.core.open_tab(path)

    def here(self) -> dict | None:
        return self.api.app._here()


class TuiApi:
    """The `tui` object a plugin's activate() gets."""

    def __init__(self, host: "TuiPlugins", loaded: Loaded):
        self.host, self.loaded, self.name = host, loaded, loaded.name
        self.app, self.core = host.app, host.app.core
        self.screens, self.commands, self.backend = _Screens(self), _Commands(self), _Backend(self)
        self.panels = _Panels(self)
        self.menus, self.statusbar = _Menus(self), _Statusbar(self)
        self.agent, self.ui, self.editor = _Agent(self), _Ui(self), _Editor(self)

    def _own(self, undo: Callable):
        self.loaded.owned.append(undo)

    def _guard(self, fn: Callable) -> Callable:
        host, name = self.host, self.name
        if inspect.iscoroutinefunction(fn):
            async def wa(*a, **kw):
                try:
                    return await fn(*a, **kw)
                except Exception as e:  # noqa: BLE001
                    host.report(name, e)
                    e._nspace_reported = True
                    raise
            return wa

        def w(*a, **kw):
            try:
                r = fn(*a, **kw)
            except Exception as e:  # noqa: BLE001
                host.report(name, e)
                e._nspace_reported = True
                raise
            if inspect.isawaitable(r):          # a lambda that returns a coroutine: its errors are the plugin's too
                async def later():
                    try:
                        return await r
                    except Exception as e:  # noqa: BLE001
                        host.report(name, e)
                        e._nspace_reported = True
                        raise
                return later()
            return r
        return w

    async def rpc(self, plugin: str, method: str, args: dict | None = None):
        return await self.core.plugin_rpc(plugin, method, args or {})

    async def tool(self, name: str, args: dict | None = None):
        return await self.core.tool_call(name, args or {})

    def project(self) -> str:
        p = self.core.projects.get(self.app.project or "")
        return p.root if p else os.getcwd()

    @property
    def storage(self) -> dict:
        s = self.core.state.setdefault("settings", {}).setdefault("tui_plugins", {})
        return s.setdefault(self.name, {})

    def save(self):
        self.core.save_soon()

    async def run_external(self, argv: list[str], cwd: str | None = None, env: dict | None = None, banner: str = "") -> int:
        return await self.host.run_external(argv, cwd=cwd, env=env, banner=banner)


class TuiPlugins:
    """Loads the plugins' tui.py: the system ones from the package at once, the user's when the service lists them."""

    def __init__(self, app):
        self.app = app
        self.loaded: dict[str, Loaded] = {}
        self.commands: dict[str, Command] = {}
        self.screens: dict[str, ScreenSpec] = {}
        self.panels_: dict[str, PanelSpec] = {}
        self.handlers: dict[tuple[str, str], list[Callable]] = {}
        self.errors: list[tuple[str, str]] = []
        self.external: set[subprocess.Popen] = set()

    # ---------------------------------------------------------------- running plugin code from the UI
    def fire(self, fn: Callable, *a, **kw):
        """Runs a plugin's callback from a key, a click or a picker: an async one in a worker of its own, so the IDE
        keeps handling its messages, and an error in it is reported, never the IDE's end (Textual quits on an error
        that reaches a message handler or a worker with exit_on_error)."""
        try:
            r = fn(*a, **kw)
        except Exception as e:  # noqa: BLE001
            return self._failed(e)
        if inspect.isawaitable(r):
            async def run():
                try:
                    await r
                except Exception as e:  # noqa: BLE001
                    self._failed(e)
            self.app.run_worker(run(), group="plugins", exit_on_error=False)

    def _failed(self, e: BaseException):
        if not getattr(e, "_nspace_reported", False):      # _guard has shown and logged the plugin's own errors
            self.app.notify(f"{type(e).__name__}: {e}", severity="error", timeout=10)

    async def run_external(self, argv: list[str], cwd: str | None = None, env: dict | None = None, banner: str = "") -> int:
        """A program that needs a terminal of its own (the visualizer). On Windows it gets a console window of its own
        (Windows Terminal opens it as a window or a tab): sharing this console with a suspended IDE left the user
        with no keyboard in it and no way back. Closing that window ends it; it ends with the IDE too. Elsewhere it
        runs in this terminal while the IDE steps aside (Ctrl+C there is the program's)."""
        app = self.app
        full_env = {**os.environ, **(env or {})}
        if os.name == "nt":
            p = subprocess.Popen(argv, cwd=cwd, env=full_env, creationflags=subprocess.CREATE_NEW_CONSOLE)
            self.external.add(p)
            app.notify(banner or "Opened in a window of its own: closing it stops it", timeout=6)
            try:
                return await asyncio.to_thread(p.wait)
            finally:
                self.external.discard(p)
                if p.poll() is None:
                    self._stop(p)
        import signal
        prev = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        p = None
        try:
            with app.suspend():
                if banner:
                    print(f"\n  {banner}\n", flush=True)
                p = subprocess.Popen(argv, cwd=cwd, env=full_env)
                self.external.add(p)
                try:
                    return await asyncio.to_thread(p.wait)
                finally:
                    if p.poll() is None:
                        self._stop(p)
        finally:
            if p is not None:
                self.external.discard(p)
            signal.signal(signal.SIGINT, prev)
            app.refresh()

    @staticmethod
    def _stop(p: subprocess.Popen):
        if os.name == "nt":                                # the program and what it started (a voice-over's player)
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            return
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

    def stop_external(self):
        """At the IDE's end, however it ends: the programs it runs in this terminal end with it."""
        for p in list(self.external):
            if p.poll() is None:
                self._stop(p)
        self.external.clear()

    # ---------------------------------------------------------------- loading
    def system(self) -> list[tuple[str, str]]:
        return sorted((p.parent.name, str(p)) for p in SYSTEM.glob("*/tui.py"))

    def load_system(self):
        for name, path in self.system():
            if name not in self.loaded:
                self.load(name, path, "")

    async def load_listed(self):
        """The service's list: user plugins with a tui.py, and system ones in their reloaded versions."""
        try:
            listed = await self.app.core.plugin_tui()
        except Exception:  # noqa: BLE001
            return
        for p in listed:
            cur = self.loaded.get(p["name"])
            if not cur or cur.path != p["tui"] or (cur.version and cur.version != p.get("version")):
                self.load(p["name"], p["tui"], p.get("version") or "")

    def load(self, name: str, path: str, version: str) -> Loaded:
        self.unload(name)
        lp = Loaded(name, path, version)
        self.loaded[name] = lp
        try:
            modname = f"nspace_tui_{name}".replace("-", "_")
            spec = importlib.util.spec_from_file_location(modname, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[modname] = mod
            spec.loader.exec_module(mod)
            lp.module = mod
            if not callable(getattr(mod, "activate", None)):
                raise RuntimeError("tui.py has no activate(tui)")
            lp.api = TuiApi(self, lp)
            r = mod.activate(lp.api)
            if inspect.isawaitable(r):
                self.app.call_later(lambda: r)
        except Exception as e:  # noqa: BLE001
            lp.error = f"{type(e).__name__}: {e}"
            self.report(name, e, "activate")
            self._dispose(lp)
        return lp

    def unload(self, name: str):
        lp = self.loaded.pop(name, None)
        if not lp:
            return
        try:
            d = getattr(lp.module, "deactivate", None)
            if callable(d):
                d()
        except Exception as e:  # noqa: BLE001
            self.report(name, e, "deactivate")
        self._dispose(lp)

    def _dispose(self, lp: Loaded):
        for f in reversed(lp.owned):
            try:
                f()
            except Exception:  # noqa: BLE001
                pass
        lp.owned.clear()

    def report(self, name: str, e: BaseException, where: str = ""):
        msg = f"{type(e).__name__}: {e}"
        self.errors.append((name, msg))
        try:
            self.app.notify(f"plugin {name}{' (' + where + ')' if where else ''}: {msg}", severity="error", timeout=8)
        except Exception:  # noqa: BLE001
            pass
        core = self.app.core
        if core.service and core.service.connected:
            stack = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            asyncio.get_event_loop().create_task(core.plugin_log(name, msg, "error", stack, where="tui"))

    # ---------------------------------------------------------------- events from the service
    def on_event(self, ev: dict):
        topic, d = ev.get("topic") or "", ev.get("data") or {}
        if topic == "plugin.reloaded":
            name = d.get("name")
            if not d.get("loaded") or not d.get("tui"):
                if name in self.loaded and not (SYSTEM / name / "tui.py").is_file():
                    self.unload(name)
                return
            self.load(name, d["tui"], d.get("version") or "")
            self.app.notify(f"Plugin {name} reloaded" if not self.loaded[name].error else f"Plugin {name}: {self.loaded[name].error}")
            return
        if topic.startswith("ui."):
            plugin, sub, data = d.get("plugin"), d.get("topic"), d.get("data")
            own = list(self.handlers.get((plugin, sub), []))
            for fn in own + list(self.handlers.get((plugin, "*"), [])):
                self.fire(fn, data) if fn in own else self.fire(fn, data, sub)

    # ---------------------------------------------------------------- screens and commands
    def show_screen(self, id: str, **args):
        spec = self.screens.get(id)
        if not spec:
            raise KeyError(f"no screen {id}")
        app = self.app
        cur = getattr(app.screen, "plugin_screen", None)
        if cur == id:
            if args and hasattr(app.screen, "update_args"):
                app.screen.update_args(**args)
            return
        if cur:
            app.pop_screen()
        scr = spec.create(self.loaded[spec.plugin].api, **args)
        scr.plugin_screen = id
        app.push_screen(scr)

    def hide_screen(self):
        if getattr(self.app.screen, "plugin_screen", None):
            self.app.pop_screen()

    def toggle_screen(self, id: str):
        if getattr(self.app.screen, "plugin_screen", None) == id:
            self.hide_screen()
        else:
            self.show_screen(id)

    async def run_command(self, id: str, args: dict | None = None):
        c = self.commands.get(id)
        if c:
            r = c.run(**(args or {}))
            return await r if inspect.isawaitable(r) else r
        act = getattr(self.app, "action_" + id.replace("-", "_").replace(".", "_"), None)
        if not act:
            raise KeyError(f"no command {id}")
        r = act()
        return await r if inspect.isawaitable(r) else r

    def panels(self) -> list[tuple[str, str, str]]:
        """(digit, title, what): the plugins' screens and panel commands for Ctrl+E, in the order the plugins loaded."""
        out = []
        for name in self.loaded:
            out += [(s.key, s.title, f"screen:{s.id}") for s in self.screens.values() if s.key and s.plugin == name]
            out += [(c.panel, c.title, f"command:{c.id}") for c in self.commands.values() if c.panel and c.plugin == name]
            out += [(x.key, x.title, f"panel:{x.id}") for x in self.panels_.values() if x.key and x.plugin == name]
        return out

    def actions(self) -> list[tuple[str, str, str]]:
        """(title, keys, what) for F1; the Ctrl+E digit only where the plugin got it."""
        got = {w: k for k, _, w in (self.app.panels() if hasattr(self.app, "panels") else [])}
        dig = lambda w: f"Ctrl+E, {got[f'plugin({w!r})']}" if f"plugin({w!r})" in got else ""   # noqa: E731
        out = [(c.title, c.keys if c.keys and not c.keys.startswith("Ctrl+E") else dig(f"command:{c.id}") or dig(f"screen:{c.id.rsplit('.', 1)[0]}"),
                f"command:{c.id}") for c in self.commands.values()]
        have = {c.id for c in self.commands.values()}
        out += [(s.title, dig(f"screen:{s.id}"), f"screen:{s.id}") for s in self.screens.values()
                if not ({f"{s.id}.show", f"{s.id}.toggle"} & have)]
        out += [(x.title, dig(f"panel:{x.id}"), f"panel:{x.id}") for x in self.panels_.values()
                if not ({f"{x.id}.show", f"{x.id}.toggle"} & have)]
        return out

    async def do(self, what: str):
        """Runs a panel's or an action's target: screen:<id>, command:<id>."""
        kind, _, id = what.partition(":")
        if kind == "screen":
            self.toggle_screen(id)
        elif kind == "panel":
            self.app.toggle_panel(id)
        else:
            await self.run_command(id)
