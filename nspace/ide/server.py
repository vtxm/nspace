"""The core for the window view: one WebSocket per window (JSON RPC + events), static files, and a small HTTP API
for the launcher (a second `nspace ide <path>` hands its paths to the running instance).

    -> {"id": 7, "method": "read_file", "params": {"path": "..."}}
    <- {"id": 7, "result": {...}}            or  {"id": 7, "error": "..."}
    <- {"event": "tab.open", "data": {...}}   pushed by the core
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import secrets
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from nspace.ide.core import IdeCore

log = logging.getLogger("nspace.ide.server")
WEB = Path(__file__).parent / "web"

# what a view may call: name -> core method
METHODS = {
    "open_paths", "set_active_project", "close_project", "read_file", "save_file", "stat", "open_tab", "close_tab",
    "activate_tab", "recent", "navigate", "cursor", "list_dir", "tree_status", "commit_tree", "git_log",
    "git_commit_files", "git_diff", "git_base", "git_stage", "git_rollback", "git_commit", "git_branch", "git_branches", "git_checkout", "switch_worktree", "git_worktree_new", "git_default_branch", "git_merge_base", "languages", "language_choose", "language_custom", "secrets_list", "secret_set", "secret_delete", "secrets_log", "schedules", "schedule_runs", "schedule_run_get", "schedule_run_now", "schedule_enable", "problems", "problem_dismiss", "open_url", "code", "view_result", "speech_install",
    "complete", "hover", "highlight", "diagnostics", "buffer", "agent_sessions", "set_agent_session", "voice_session", "git_blame", "voice_toggle", "voice_cancel", "speech_stop", "show_in_folder",
    "voice_status", "version", "recent_projects", "forget_recent", "browse", "stop_service",
    "plugin_ui", "plugin_rpc", "tool_call", "plugin_log", "agent_send",
    "big_open", "big_lines", "big_search", "big_find", "big_close",
    "notes", "note_new", "note_message", "note_edit", "note_drop", "note_delete", "note_status", "note_severity", "notes_send", "note_voice_start", "note_voice_stop",
}


class IdeServer:
    def __init__(self, core: IdeCore, token: str | None = None, idle_exit: float | None = None):
        self.core = core
        self.token = token or secrets.token_urlsafe(16)
        self.sockets: set[web.WebSocketResponse] = set()
        self.idle_exit = idle_exit            # stop when no window is connected for this long
        self.started = time.monotonic()
        self.stop_event = asyncio.Event()
        self._last_client = time.monotonic()
        self.dialog = None        # (kind, start) -> [paths] | None: the window's native Open dialog (pywebview)
        self.window_cmd = None    # (cmd) -> result: fullscreen / zoom / close of the native window
        self.app = self._make_app()
        core.listen(self._push)

    # ------------------------------------------------------------------ app
    def _make_app(self) -> web.Application:
        @web.middleware
        async def auth(req, handler):
            if req.path.startswith(("/api/", "/ws")) and req.query.get("token") != self.token and \
                    req.headers.get("X-Ide-Token") != self.token:
                raise web.HTTPForbidden()
            return await handler(req)

        app = web.Application(middlewares=[auth])
        app.router.add_get("/", self.index)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/api/ping", self.ping)
        app.router.add_post("/api/open", self.open)
        app.router.add_get("/viz/{tail:.*}", self.viz)
        app.router.add_get("/api/image", self.image)
        app.router.add_get("/plugins/{tail:.*}", self.plugin_file)
        app.router.add_static("/assets", WEB, append_version=False)

        async def revalidate(req, resp):     # the window's code changes with nspace: never run a stale copy
            if req.path.startswith("/assets/") and "Cache-Control" not in resp.headers:
                resp.headers["Cache-Control"] = "no-cache"
        app.on_response_prepare.append(revalidate)
        return app

    async def index(self, req):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def ping(self, req):
        return web.json_response({"ok": True, "pid": os.getpid(), "windows": len(self.sockets)})

    async def open(self, req):
        b = await req.json()
        res = await self.core.open_paths(b.get("paths") or [])
        self.core.emit("focus", {})
        return web.json_response({"ok": True, "windows": len(self.sockets), "opened": res.get("opened")})

    async def image(self, req):
        """A picture of an open project, for the Markdown preview (![](pic.png)): pictures only, inside a project."""
        path = os.path.realpath(req.query.get("path") or ".")
        typ = mimetypes.guess_type(path)[0] or ""
        if not typ.startswith("image/") or not os.path.isfile(path) or not self.core.project_for(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": typ, "Cache-Control": "no-cache"})

    async def viz(self, req):
        """The execviz player (nspace/visualizer, or [plugins.visualizer] viewer of the config); /viz/data/...: the
        scenarios and their voice-over, from the user's data folder."""
        rel = req.match_info["tail"] or "index.html"
        if rel.startswith("data/"):
            from nspace.visualizer import data_dir
            root = data_dir().resolve()
            p = (root / rel[len("data/"):]).resolve()
            if root not in p.parents or not p.is_file():
                raise web.HTTPNotFound()
            return web.FileResponse(p, headers={"Content-Type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                                "Cache-Control": "no-cache"})
        root = self.viewer_root()
        if not root:
            raise web.HTTPNotFound(text="the visualizer is not found")
        p = (root / rel).resolve()
        if root.resolve() not in p.parents and p != root.resolve() or not p.is_file():
            raise web.HTTPNotFound()
        # no-cache: the browser asks again each time (a 304 when unchanged), so a changed player file is never stale
        # behind the ?v= stamps of an index.html nobody restamped
        return web.FileResponse(p, headers={"Content-Type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                            "Cache-Control": "no-cache"})

    async def plugin_file(self, req):
        """A plugin's window files (ui.js, its modules, assets), from the service: same origin for the window,
        so `import()` and relative imports work. /plugins/<name>@<version>/<path>.
        Each is kept (the path has the plugin's version): at the next start, while the service starts, the window
        loads its plugins' parts from these at once."""
        import mimetypes
        tail = req.match_info["tail"]
        root = (self.core.dir / "plugin_files").resolve()
        kept = (root / tail).resolve()
        if not kept.is_relative_to(root) or kept == root:
            raise web.HTTPNotFound()
        svc = self.core.service
        if not svc or not svc.connected or not svc.session:
            if kept.is_file():
                ctype = mimetypes.guess_type(kept.name)[0] or "application/octet-stream"
                if kept.suffix in (".js", ".mjs"):
                    ctype = "text/javascript"
                return web.Response(body=kept.read_bytes(), headers={"Content-Type": ctype, "Cache-Control": "no-cache"})
            try:
                svc = await self.core.service_ready()
            except RuntimeError:
                raise web.HTTPServiceUnavailable(text="the nspace service is not connected") from None
        async with svc.session.get(f"{svc.url}/api/ui/plugins/{tail}") as r:
            if r.status != 200:
                raise web.HTTPNotFound()
            body = await r.read()
            try:
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_bytes(body)
            except OSError:
                pass
            return web.Response(body=body, headers={"Content-Type": r.headers.get("Content-Type", "application/octet-stream"),
                                                    "Cache-Control": "no-cache"})

    def viewer_root(self) -> Path | None:
        if not hasattr(self, "_viewer"):
            self._viewer = None
            try:
                from nspace.config import Config, expand
                from nspace.visualizer import VIEWER
                v = Config.load().get("plugins.visualizer.viewer")
                p = expand(v) if v else VIEWER
                p = p if (p / "index.html").exists() else VIEWER     # a folder that is not there: nspace's own player
                self._viewer = p if (p / "index.html").exists() else None
            except Exception:  # noqa: BLE001
                pass
        return self._viewer

    # ------------------------------------------------------------------ websocket
    async def ws(self, req):
        sock = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
        await sock.prepare(req)
        self.sockets.add(sock)
        try:
            async for msg in sock:
                if msg.type != WSMsgType.TEXT:
                    continue
                m = json.loads(msg.data)
                asyncio.ensure_future(self._call(sock, m))
        finally:
            self.sockets.discard(sock)
            self._last_client = time.monotonic()
        return sock

    async def _call(self, sock, m: dict) -> None:
        mid, method, params = m.get("id"), m.get("method", ""), m.get("params") or {}
        try:
            result = await self.dispatch(method, params)
            out = {"id": mid, "result": result}
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, (KeyError, ValueError, FileNotFoundError, RuntimeError)):
                log.exception("ide %s", method)
            out = {"id": mid, "error": f"{e}"}
        if mid is not None and not sock.closed:
            await sock.send_str(json.dumps(out, ensure_ascii=False, default=str))

    async def dispatch(self, method: str, params: dict):
        c = self.core
        if method == "hello":
            snap = c.snapshot()
            snap["viewer"] = bool(self.viewer_root())
            return snap
        if method == "view_state":
            c.set_view_state(params)
            return None
        if method == "focus":
            if c.service:
                c.service.focus(bool(params.get("focused")))
            return None
        if method == "settings":
            c.state["settings"].update(params)
            c.save_soon()
            return c.state["settings"]
        if method == "viz_list":
            return self._viz_list()
        if method == "pick_path":       # the native Open dialog of the window, when it has one
            if not self.dialog:
                return {"native": False}
            got = await asyncio.to_thread(self.dialog, params.get("kind", "folder"), params.get("start"))
            if got:
                await c.open_paths(list(got))
            return {"native": True, "paths": list(got or [])}
        if method == "window":          # window controls from the menu (fullscreen, zoom, close)
            if not self.window_cmd:
                return {"native": False}
            return {"native": True, "result": await asyncio.to_thread(self.window_cmd, params.get("cmd"))}
        if method == "code":
            return await c.code(dict(params))
        if method not in METHODS:
            raise ValueError(f"unknown method {method}")
        fn = getattr(c, method)
        r = fn(**params)
        return await r if asyncio.iscoroutine(r) else r

    def _viz_list(self) -> list[dict]:
        from nspace.visualizer import data_dir
        out = []
        for p in sorted((data_dir() / "scenarios").glob("*.json")):
            try:
                j = json.loads(p.read_text(encoding="utf-8"))
                out.append({"id": j.get("id", p.stem), "title": j.get("title"), "kind": j.get("kind")})
            except (OSError, ValueError):
                pass
        return out

    def _push(self, event: str, data) -> None:
        if not self.sockets:
            return
        msg = json.dumps({"event": event, "data": data}, ensure_ascii=False, default=str)
        for s in list(self.sockets):
            if not s.closed:
                asyncio.ensure_future(s.send_str(msg))

    async def watch_idle(self) -> None:
        """Stop when no window has been connected for `idle_exit` seconds (the window was closed)."""
        if not self.idle_exit:
            return
        while True:
            await asyncio.sleep(1)
            if not self.sockets and time.monotonic() - self._last_client > self.idle_exit:
                self.stop_event.set()
                return


async def serve(core: IdeCore, host: str = "127.0.0.1", port: int = 0, token: str | None = None,
                idle_exit: float | None = None) -> tuple[IdeServer, web.AppRunner, int]:
    server = IdeServer(core, token, idle_exit)
    runner = web.AppRunner(server.app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    real_port = site._server.sockets[0].getsockname()[1]
    return server, runner, real_port
