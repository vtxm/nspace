"""The service: wires the database, bus, jobs, scheduler, plugins, agent sessions, threads and MCP together.

mode = "full":      backend with SQLite (may run locally or in the cloud).
mode = "collector": local background service without a database: runs the plugins that must collect on this
                    machine, the speech service and local tools; everything else is forwarded to `backend_url`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import time
import uuid
from typing import Any

from nspace import logs
from nspace.config import Config
from nspace.core.bus import Bus
from nspace.core.jobs import JobManager
from nspace.core.scheduler import Scheduler
from nspace.plugin import PluginManager, ToolCall, ToolRegistry

log = logging.getLogger("nspace.service")


class Service:
    def __init__(self, config: Config):
        self.config = config
        self.started_at = time.time()
        config.data_dir.mkdir(parents=True, exist_ok=True)
        config.files_dir.mkdir(parents=True, exist_ok=True)
        self.instance_id = self._instance_id()
        self.tools = ToolRegistry()
        self.db = None
        self.remote = None
        self._http = None
        if config.mode == "full":
            from nspace.db import Database
            from nspace.core.store import LocalStore
            self.db = Database(config.db_path, config.get("db.busy_timeout_ms", 5000), config.get("db.slow_write_ms", 1000))
            self.bus = Bus(self.db, ttl_days=config.get("ttl.events_days", 7))
            self.store = LocalStore(self.db, config.files_dir, self.bus)
        elif config.mode == "collector":
            from nspace.remote import Backend, RemoteStore
            if not config.get("service.backend_url"):
                raise ValueError("collector mode needs service.backend_url")
            self.remote = Backend(config.get("service.backend_url"), config.get("service.token", ""), self.instance_id)
            self.bus = Bus(None, forward=self.remote.forward_event)
            self.store = RemoteStore(self.remote)
        else:
            raise ValueError(f"unknown service.mode {config.mode!r}")
        self.jobs = JobManager(self.db, self.bus, ttl_days=config.get("ttl.jobs_days", 7))
        self.scheduler = Scheduler(self.db, self.bus)
        self.plugins = PluginManager(self)
        self.sessions = None
        self.threads = None
        if self.db is not None:
            from nspace.agent.sessions import Sessions
            from nspace.threads import Threads
            self.sessions = Sessions(self)
            self.threads = Threads(self)
        from nspace.mcp import McpServer
        self.mcp = McpServer(self)
        self.frontends: dict[str, dict] = {}
        self.session_frontend: dict[str, str] = {}   # agent session -> the frontend its user talks from
        self._rpc: dict[str, asyncio.Future] = {}
        self.speech = None
        from nspace.code.languages import Registry
        self.languages = Registry()      # code languages registered by plugins (lang_java, lang_kotlin, ...)
        self.code = None                 # nspace.code.service.CodeService, set by the `code` plugin

    def _instance_id(self) -> str:
        p = self.config.data_dir / f"instance-{self.config.mode}.id"
        try:
            return p.read_text().strip()
        except OSError:
            iid = f"{platform.node() or 'host'}-{self.config.mode}-{uuid.uuid4().hex[:6]}"
            p.write_text(iid)
            return iid

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self.db is not None:
            from nspace.db.migrate import migrate
            before, after = await asyncio.to_thread(migrate, self.db)
            if before != after:
                log.info("database schema v%s -> v%s", before, after)
        await self.bus.start()
        if self.remote:
            await self.remote.start(self)
        if self.threads is not None:
            await self.threads.load()
        await self.plugins.load_all()
        self.plugins.start_watch()
        await self.jobs.start()
        await self.scheduler.start()
        await self.bus.emit("service.started", {"mode": self.config.mode, "instance": self.instance_id}, source="service")
        log.info("nspace %s started (%s), %d plugins, %d tools", self.instance_id, self.config.mode,
                 len(self.plugins.loaded), len(self.tools.tools))

    async def stop(self) -> None:
        await self.plugins.stop_watch()
        for name in list(self.plugins.loaded):
            await self.plugins.unload(name)
        await self.scheduler.stop()
        await self.jobs.stop()
        if self.remote:
            await self.remote.stop()
        await self.bus.stop()
        if self._http is not None:
            await self._http.close()
        if self.db is not None:
            self.db.close()

    async def http_session(self):
        import aiohttp
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60, connect=10))
        return self._http

    def on_plugin_routes_changed(self) -> None:
        pass   # plugin routes are dispatched dynamically (/api/p/<plugin>/...)

    # ------------------------------------------------------------------ mode-independent facade
    async def tool_list(self) -> list[dict]:
        local = self.tools.list()
        if self.remote is None:
            return local
        names = {t["name"] for t in local}
        try:
            remote = await self.remote.tool_list()
        except Exception as e:  # noqa: BLE001
            log.warning("backend tools unavailable: %s", e)
            remote = []
        return local + [t for t in remote if t["name"] not in names]

    async def tool_call(self, name: str, args: dict, call: ToolCall) -> Any:
        if name in self.tools.tools or self.remote is None:
            return await self.tools.call(name, args, call)
        return await self.remote.tool_call(name, args, call.session_id)

    async def resolve_session(self, ref: str) -> dict | None:
        if self.sessions is not None:
            return await self.sessions.resolve(ref)
        return await self.remote.get_json(f"/api/agent/sessions/{ref}")

    async def register_session(self, session_id: str, **kw) -> dict | None:
        kw.setdefault("host", self.instance_id)
        if self.sessions is not None:
            return await self.sessions.register(session_id, **kw)
        return await self.remote.post_json("/api/agent/sessions/register", {"id": session_id, **kw})

    async def send_to_session(self, ref: str, text: str, kind: str = "message", meta: dict | None = None,
                              channel: str = "auto", source: str = "") -> dict:
        if self.sessions is not None:
            return await self.sessions.send(ref, text, kind, meta, channel, source)
        return await self.remote.post_json(f"/api/agent/sessions/{ref}/send",
                                           {"text": text, "kind": kind, "meta": meta, "channel": channel, "source": source})

    # ------------------------------------------------------------------ commands to frontends
    def frontend_alive(self, fe_id: str) -> bool:
        return any(l.meta.get("frontend") == fe_id for l in self.bus.listeners())

    def pick_frontend(self, session_id: str | None = None, explicit: str | None = None,
                      command: str | None = None) -> dict | None:
        """explicit > the frontend this session's user last wrote or spoke from > the focused one > the most recent."""
        if explicit:
            return self.frontends.get(explicit)
        fe = self.frontends.get(self.session_frontend.get(session_id or "", ""))
        if fe and self.frontend_alive(fe["id"]):
            return fe
        cands = [f for f in self.frontends.values() if self.frontend_alive(f["id"])
                 and (command is None or command in (f.get("commands") or []))]
        cands.sort(key=lambda f: (bool(f.get("focused")), f.get("last_active") or f.get("last_seen") or 0), reverse=True)
        return cands[0] if cands else None

    async def frontend_call(self, fe_id: str, command: str, args: dict, timeout: float = 15) -> Any:
        """Send a command to a frontend and wait until it reports the result (POST /api/frontends/<id>/result)."""
        if not self.frontend_alive(fe_id):
            raise RuntimeError(f"frontend {fe_id} is not connected")
        cid = uuid.uuid4().hex[:12]
        fut = asyncio.get_running_loop().create_future()
        self._rpc[cid] = fut
        try:
            await self.bus.emit("frontend.command", {"frontend": fe_id, "id": cid, "command": command, "args": args},
                                source="service", persist=False)
            res = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"frontend {fe_id} did not answer {command} in {timeout}s")
        finally:
            self._rpc.pop(cid, None)
        if not res.get("ok", True):
            raise RuntimeError(res.get("error") or f"{command} failed")
        return res.get("result")

    def frontend_result(self, cid: str, result: dict) -> bool:
        fut = self._rpc.get(cid)
        if fut and not fut.done():
            fut.set_result(result)
            return True
        return False

    def status(self) -> dict:
        return {"instance": self.instance_id, "mode": self.config.mode, "pid": os.getpid(),
                "uptime": round(time.time() - self.started_at), "plugins": sorted(self.plugins.loaded),
                "tools": len(self.tools.tools), "backend": self.config.get("service.backend_url") or None}


def build(config: Config) -> Service:
    logs.setup(config.log_dir, config.get("logs.level", "INFO"), config.get("logs.keep_days", 30),
               name=f"nspace-{config.mode}")
    return Service(config)
