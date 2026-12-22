"""HTTP API, SSE and the MCP endpoint (aiohttp).

Every handler is short: it reads, or does one short write and returns. Anything slow is a job (202 + id) whose
completion comes as `job.*` events. See README, "HTTP API".
"""
from __future__ import annotations

import asyncio
import os
import json
import logging
import mimetypes
import time
import uuid
from pathlib import Path

from aiohttp import web

from nspace.agent.claude import handle_hook, new_session_url, open_url
from nspace.agent.sessions import format_inbox
from nspace.core.bus import Listener
from nspace.core.store import ENTITIES
from nspace.plugin import ToolCall

log = logging.getLogger("nspace.http")
STATIC = Path(__file__).parent / "static"
LOCAL_IN_COLLECTOR = ("/api/health", "/api/status", "/api/tools", "/api/p/", "/mcp", "/static", "/api/local", "/api/code")


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))


async def _body(req: web.Request) -> dict:
    if not req.can_read_body:
        return {}
    try:
        b = await req.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="expected a JSON body")
    return b if isinstance(b, (dict, list)) else {}


def make_app(service) -> web.Application:
    token = service.config.get("service.token", "")
    collector = service.config.mode == "collector"

    @web.middleware
    async def auth(req: web.Request, handler):
        p = req.path
        if token and p not in ("/api/health",) and not p.startswith("/static") and p != "/":
            got = req.headers.get("Authorization", "").removeprefix("Bearer ").strip() or req.query.get("token", "")
            if got != token:
                raise web.HTTPUnauthorized(text="bad token")
        return await handler(req)

    @web.middleware
    async def errors(req: web.Request, handler):
        try:
            return await handler(req)
        except web.HTTPException:
            raise
        except KeyError as e:
            return _json({"error": str(e).strip("'\"")}, 404)
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            log.exception("%s %s", req.method, req.path)
            return _json({"error": f"{type(e).__name__}: {e}"}, 500)

    @web.middleware
    async def proxy(req: web.Request, handler):
        if collector and req.path.startswith("/api/") and not req.path.startswith(LOCAL_IN_COLLECTOR):
            return await _proxy(service, req)
        return await handler(req)

    app = web.Application(middlewares=[errors, auth, proxy], client_max_size=256 * 1024 * 1024)
    app["service"] = service
    r = app.router
    s = service

    # ------------------------------------------------------------------ basics
    async def index(req):
        return web.FileResponse(STATIC / "index.html")

    async def health(req):
        from nspace import build_id, version_info
        return _json({"ok": True, **s.status(), "build": build_id(), "version": version_info(), "pid": os.getpid(),
                      "stoppable": req.app.get("stop") is not None})

    async def status(req):
        out = s.status()
        if s.db is not None:
            from nspace.db.migrate import current_version
            out["schema_version"] = await asyncio.to_thread(current_version, s.db)
        out["schedules"] = await s.scheduler.rows()
        out["plugins"] = s.plugins.info()
        out["listeners"] = len(s.bus.listeners())
        out["frontends"] = list(s.frontends.values())
        if s.remote:
            out["backend_connected"] = s.remote.connected
        return _json(out)

    r.add_get("/", index)
    r.add_static("/static", STATIC)
    r.add_get("/api/health", health)
    r.add_get("/api/status", status)

    # ------------------------------------------------------------------ events
    # the long streams (events, a session's listen): ended at once on shutdown - aiohttp waits for running handlers,
    # and one waiting for the next event held a stop (and a test's server) for minutes
    streams: set = set()
    # one `nspace listen` per session: a stray one (started twice, a leftover) took messages that woke no one
    listening: dict = {}

    async def end_streams(_app):
        for t in list(streams):
            t.cancel()
    app.on_shutdown.append(end_streams)

    async def sse(req: web.Request):
        topics = [t for t in req.query.get("topics", "*").split(",") if t] or ["*"]
        session = req.query.get("session") or None
        last = req.headers.get("Last-Event-ID") or req.query.get("last_id")
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(req)
        listener = s.bus.add_listener(Listener(topics, session, meta={"host": req.query.get("host"),
                                                                       "frontend": req.query.get("frontend")}))
        streams.add(asyncio.current_task())

        async def send(ev):
            await resp.write(f"id: {ev['id']}\ndata: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n".encode())
        try:
            if last and last.lstrip("-").isdigit() and int(last) > 0:
                for ev in await s.bus.replay(int(last), topics, session):
                    await send(ev)
            await resp.write(b": connected\n\n")
            while True:
                try:
                    ev = await asyncio.wait_for(listener.queue.get(), timeout=20)
                    await send(ev)
                except asyncio.TimeoutError:
                    await resp.write(b": ping\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            s.bus.remove_listener(listener)
            streams.discard(asyncio.current_task())
        return resp

    async def events_recent(req):
        return _json(await s.bus.recent(req.query.get("pattern", "*"), int(req.query.get("limit", 100))))

    async def events_post(req):
        b = await _body(req)
        if not b.get("topic"):
            raise ValueError("topic is required")
        src = b.get("source") or req.headers.get("X-Nspace-Host") or "api"
        ev = await s.bus.emit(b["topic"], b.get("data"), source=src, session_id=b.get("session_id"))
        return _json({"id": ev["id"]}, 202)

    async def events_batch(req):
        b = await _body(req)
        src = b.get("source") or req.headers.get("X-Nspace-Host") or "collector"
        for e in b.get("events", []):
            await s.bus.emit(e["topic"], e.get("data"), source=src, session_id=e.get("session_id"))
        return _json({"ok": True}, 202)

    r.add_get("/api/events", sse)
    r.add_get("/api/events/recent", events_recent)
    r.add_post("/api/events", events_post)
    r.add_post("/api/events/batch", events_batch)

    # ------------------------------------------------------------------ jobs, schedules, plugins, tools
    async def jobs_list(req):
        return _json(await s.jobs.list(req.query.get("status"), int(req.query.get("limit", 100))))

    async def jobs_submit(req):
        b = await _body(req)
        job = await s.jobs.submit(b["kind"], b.get("params"), owner=b.get("owner", "api"), dedupe=b.get("dedupe"))
        return _json({"id": job["id"], "status": job["status"], "deduplicated": job.get("deduplicated", False)}, 202)

    async def jobs_get(req):
        job = await s.jobs.get(req.match_info["id"])
        if not job:
            raise KeyError("no such job")
        return _json(job)

    async def jobs_cancel(req):
        return _json({"cancelled": await s.jobs.cancel(req.match_info["id"])})

    async def job_kinds(req):
        return _json([{"kind": k.kind, "lane": k.lane, "owner": k.owner, "description": k.description}
                      for k in s.jobs.kinds.values()])

    async def schedules(req):
        return _json(await s.scheduler.rows())

    async def schedule_run(req):
        try:
            await s.scheduler.run_now(req.match_info["name"])
        except KeyError:
            return _json({"error": f"no active schedule {req.match_info['name']}"}, 404)
        return _json({"started": True}, 202)

    async def schedule_runs(req):
        q = req.query
        return _json(await s.scheduler.runs(req.match_info["name"], int(q.get("limit", 50)),
                                            int(q["before"]) if q.get("before") else None))

    async def schedule_enabled(req):
        b = await _body(req)
        await s.scheduler.set_enabled(req.match_info["name"], bool(b.get("enabled")))
        return _json({"ok": True})

    async def schedule_run_get(req):
        r = await s.scheduler.run(int(req.match_info["id"]))
        return _json(r) if r else _json({"error": "no such run"}, 404)

    async def problems(req):
        return _json({"problems": await s.scheduler.problems()})

    async def problem_dismiss(req):
        return _json({"dismissed": await s.scheduler.dismiss(req.match_info["id"])})

    async def plugins(req):
        return _json(s.plugins.info())

    async def plugin_reload(req):
        return _json(await s.plugins.reload(req.match_info["name"]))

    async def tools(req):
        return _json(await s.tool_list())

    async def tool_call(req):
        b = await _body(req)
        name = req.match_info["name"]
        try:
            res = await s.tool_call(name, b.get("arguments") or {}, ToolCall(session_id=b.get("session"), service=s,
                                                                            frontend_id=b.get("frontend")))
            return _json({"result": res})
        except KeyError as e:
            return _json({"error": str(e)}, 404)
        except Exception as e:  # noqa: BLE001
            return _json({"error": f"{type(e).__name__}: {e}"}, 200)

    r.add_get("/api/jobs", jobs_list)
    r.add_post("/api/jobs", jobs_submit)
    r.add_get("/api/jobs/{id}", jobs_get)
    r.add_post("/api/jobs/{id}/cancel", jobs_cancel)
    r.add_get("/api/job-kinds", job_kinds)
    r.add_get("/api/schedules", schedules)
    r.add_post("/api/schedules/{name}/run", schedule_run)
    r.add_get("/api/schedules/{name}/runs", schedule_runs)
    r.add_post("/api/schedules/{name}/enabled", schedule_enabled)
    r.add_get("/api/schedule-runs/{id}", schedule_run_get)
    r.add_get("/api/problems", problems)
    r.add_post("/api/problems/{id}/dismiss", problem_dismiss)
    r.add_get("/api/plugins", plugins)
    r.add_post("/api/plugins/{name}/reload", plugin_reload)
    # ------------------------------------------------------------------ secrets (names and status only; a value goes
    # in, never out: the plugin that declared it reads it in this process)
    async def secrets_list(req):
        return _json({"secrets": s.secrets_status(), "dir": str(s.secrets.dir)})

    async def secret_put(req):
        b = await _body(req)
        name = req.match_info["name"]
        try:
            await s.secret_set(name, b.get("value") or "", who=b.get("who") or "ide")
        except Exception as e:  # noqa: BLE001
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True, "name": name})

    async def secret_del(req):
        try:
            return _json({"ok": await s.secret_delete(req.match_info["name"], who="ide")})
        except Exception as e:  # noqa: BLE001
            return _json({"ok": False, "error": str(e)}, 400)

    async def secrets_log(req):
        return _json({"log": s.secrets.accesses(int(req.query.get("limit", 200)))})

    async def secrets_ask(req):
        await s.secrets_announce("asked")
        return _json({"missing": s.secrets_missing()})

    # ------------------------------------------------------------------ languages: which provider serves which language
    async def languages_get(req):
        return _json({"languages": s.languages.info(), "custom": s.custom_servers()})

    async def languages_choose(req):
        b = await _body(req)
        try:
            return _json({"languages": await s.choose_language(b["language"], b.get("provider") or None)})
        except (KeyError, ValueError) as e:
            return _json({"error": str(e)}, 400)

    async def languages_custom(req):
        b = await _body(req)
        servers = b.get("servers")
        if not isinstance(servers, list) or any(not isinstance(x, dict) or not x.get("id") or not x.get("language")
                                                 or not x.get("command") for x in servers):
            return _json({"error": "servers: a list of {id, language, command, ...}"}, 400)
        return _json({"languages": await s.set_custom_servers(servers), "custom": s.custom_servers()})

    r.add_get("/api/languages", languages_get)
    r.add_post("/api/languages/choose", languages_choose)
    r.add_post("/api/languages/custom", languages_custom)

    r.add_get("/api/secrets", secrets_list)
    r.add_get("/api/secrets/log", secrets_log)
    r.add_post("/api/secrets/announce", secrets_ask)
    r.add_post("/api/secrets/{name}", secret_put)
    r.add_delete("/api/secrets/{name}", secret_del)
    r.add_get("/api/tools", tools)
    r.add_post("/api/tools/{name}", tool_call)

    # ------------------------------------------------------------------ plugin routes
    async def plugin_route(req: web.Request):
        name, tail = req.match_info["plugin"], req.match_info["tail"]
        lp = s.plugins.loaded.get(name)
        if not lp:
            raise KeyError(f"no plugin {name}")
        for method, path, fn in lp.ctx.routes:
            if method in (req.method, "*") and (path == tail or path.endswith("*") and tail.startswith(path[:-1])):
                res = await fn(req)
                return res if isinstance(res, web.StreamResponse) else _json(res)
        raise web.HTTPNotFound()

    r.add_route("*", "/api/p/{plugin}/{tail:.*}", plugin_route)

    # ------------------------------------------------------------------ plugins with a window part (the IDE)
    async def ui_plugins(req):
        return _json(s.plugins.ui_list())

    async def tui_plugins(req):
        """Plugins with a part for the terminal IDE (tui.py): it imports them from their folder (the same machine)."""
        return _json(s.plugins.tui_list())

    async def ui_file(req: web.Request):
        """A file of a plugin's folder: /api/ui/plugins/<name>[@version]/<path> (ui.js, its modules, assets)."""
        name = req.match_info["name"].split("@", 1)[0]
        lp = s.plugins.loaded.get(name)
        if not lp or not lp.dir:
            raise web.HTTPNotFound()
        root = lp.dir.resolve()
        p = (root / req.match_info["tail"]).resolve()
        if root not in p.parents or not p.is_file() or p.suffix in (".py", ".pyc") or "__pycache__" in p.parts:
            raise web.HTTPNotFound()
        ctype = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
                 ".wasm": "application/wasm", ".svg": "image/svg+xml"}.get(p.suffix) or \
            (mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        return web.FileResponse(p, headers={"Content-Type": ctype, "Cache-Control": "no-cache"})

    async def plugin_rpc(req: web.Request):
        name, method = req.match_info["name"], req.match_info["method"]
        lp = s.plugins.loaded.get(name)
        if not lp:
            return _json({"error": f"no plugin {name}" + (f" (failed to load: {s.plugins.failed[name].strip().splitlines()[-1]})"
                                                        if name in s.plugins.failed else "")}, 404)
        b = await _body(req)
        try:
            res = await lp.ctx.call_rpc(method, b.get("args") or {},
                                        ToolCall(session_id=b.get("session"), service=s, frontend_id=b.get("frontend")))
            return _json({"result": res})
        except KeyError as e:
            return _json({"error": str(e).strip("'\"")}, 404)
        except Exception as e:  # noqa: BLE001
            return _json({"error": f"{type(e).__name__}: {e}"}, 200)

    async def plugin_log(req: web.Request):
        b = await _body(req)
        s.plugins.logs.add(req.match_info["name"], b.get("level", "error"), str(b.get("message", "")),
                           b.get("where", "window"), str(b.get("stack") or ""))
        return _json({"ok": True})

    async def plugin_logs(req: web.Request):
        return _json(s.plugins.logs.get(req.match_info["name"], int(req.query.get("limit", 50)), req.query.get("level")))

    r.add_get("/api/ui/plugins", ui_plugins)
    r.add_get("/api/tui/plugins", tui_plugins)
    r.add_get("/api/ui/plugins/{name}/{tail:.*}", ui_file)
    r.add_post("/api/plugins/{name}/rpc/{method}", plugin_rpc)
    r.add_post("/api/plugins/{name}/log", plugin_log)
    r.add_get("/api/plugins/{name}/logs", plugin_logs)

    # ------------------------------------------------------------------ MCP
    async def mcp_post(req: web.Request):
        body = await _body(req)
        mcp_sid = req.headers.get("Mcp-Session-Id")
        agent_sid, app_id = req.headers.get("X-Agent-Session"), req.headers.get("X-Agent-App")
        if mcp_sid and agent_sid and not s.mcp._bound(mcp_sid):
            # a connection this service does not know (it was restarted): the bridge names its session again
            s.mcp.bind_agent(mcp_sid, agent_sid, app_id)
        out, new_sid = await s.mcp.handle(body, mcp_sid)
        if new_sid and (agent_sid or app_id):
            s.mcp.bind_agent(new_sid, agent_sid, app_id)
            if agent_sid:
                await s.sessions.register(agent_sid, cwd=req.headers.get("X-Agent-Cwd") or None, status="active",
                                          data={"app_id": app_id} if app_id else None)
        headers = {"Mcp-Session-Id": new_sid} if new_sid else {}
        if out is None:
            return web.Response(status=202, headers=headers)
        return web.json_response(out, headers=headers, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))

    async def mcp_get(req):
        return web.Response(status=405, text="this server sends no server-initiated stream")

    async def mcp_delete(req):
        s.mcp.sessions.pop(req.headers.get("Mcp-Session-Id", ""), None)
        return web.Response(status=204)

    r.add_post("/mcp", mcp_post)
    r.add_get("/mcp", mcp_get)
    r.add_delete("/mcp", mcp_delete)

    # ------------------------------------------------------------------ code navigation (runs where the code is)
    def code():
        if s.code is None:
            raise web.HTTPServiceUnavailable(text="code navigation is off ([code] enabled = false)")
        return s.code

    async def code_status(req):
        return _json(await code().status(req.query.get("workspace")))

    async def code_open(req):
        b = await _body(req)
        return _json(await code().open(b["path"]), 202)

    async def code_close(req):
        b = await _body(req) if req.can_read_body else {}
        await code().close_workspace(b.get("path") or req.query["path"])
        return _json({"ok": True})

    async def code_query(req):
        if req.method == "GET":
            p = dict(req.query)
            for k in ("case_sensitive", "group", "lsp", "index_only"):
                if k in p:
                    p[k] = p[k] in ("1", "true", "yes")
        else:
            p = await _body(req)
        return _json(await code().query(p))

    async def code_overlay(req):
        b = await _body(req)
        await code().overlay(b["file"], b.get("text"))
        return _json({"ok": True})

    async def code_changed(req):
        b = await _body(req)
        res = await code().changed(b.get("files"), b.get("workspace"))
        return _json([{k: v for k, v in r.items() if k != "changed"} | {"nchanged": len(r.get("changed") or [])} for r in res])

    async def code_gc(req):
        return _json(await code().gc())

    async def shutdown(req):
        stop = req.app.get("stop")
        if stop is None:
            return _json({"error": "this service is not stoppable over HTTP"}, 400)
        asyncio.get_running_loop().call_later(0.2, stop.set)
        return _json({"stopping": True})

    async def code_complete(req):
        return _json(await code().complete(await _body(req)))

    async def code_highlight(req):
        return _json(await code().highlight(await _body(req)))

    async def code_hover(req):
        return _json(await code().hover(await _body(req)))

    async def code_diagnostics(req):
        return _json(await code().diagnostics(req.query["file"]))

    r.add_get("/api/code/status", code_status)
    r.add_get("/api/code/workspaces", code_status)
    r.add_post("/api/code/workspaces", code_open)
    r.add_delete("/api/code/workspaces", code_close)
    r.add_get("/api/code/query", code_query)
    r.add_post("/api/code/query", code_query)
    r.add_post("/api/code/overlay", code_overlay)
    r.add_post("/api/code/changed", code_changed)
    r.add_post("/api/code/gc", code_gc)
    r.add_post("/api/code/complete", code_complete)
    r.add_post("/api/shutdown", shutdown)
    r.add_post("/api/code/hover", code_hover)
    r.add_post("/api/code/highlight", code_highlight)
    r.add_get("/api/code/diagnostics", code_diagnostics)

    if collector:
        return app

    # ================================================================== backend-only routes
    async def entities(req):
        ent = req.match_info["entity"]
        if ent not in ENTITIES:
            raise KeyError(f"unknown entity {ent}")
        where = {k: v for k, v in req.query.items() if k not in ("limit", "props")}
        rows = await s.store.list(ent, where, int(req.query.get("limit", 500)))
        if req.query.get("props") and rows:
            pk = ENTITIES[ent][0]
            props = await s.store.props_many(ent, [str(x[pk]) for x in rows])
            for x in rows:
                x["props"] = props.get(str(x[pk]), {})
        return _json(rows)

    async def entity(req):
        ent, key = req.match_info["entity"], req.match_info["key"]
        if ent not in ENTITIES:
            raise KeyError(f"unknown entity {ent}")
        row = await s.store.get(ent, key)
        if not row:
            raise KeyError(f"no {ent} {key}")
        row["props"] = await s.store.props(ent, key)
        row["records"] = await s.store.records(ref=(ent, key), limit=50)
        if ent == "tickets":
            row["sessions"] = await s.sessions.list(ticket=key)
            row["prs"] = await s.store.list("prs", {"ticket_key": key})
        return _json(row)

    async def records(req):
        q = req.query
        if q.get("key"):
            rows = await s.db.aquery("SELECT * FROM records WHERE plugin=? AND kind=? AND key=?", (q["plugin"], q["kind"], q["key"]))
            return _json(rows)
        ref = (q["ref_entity"], q["ref_id"]) if q.get("ref_entity") else None
        return _json(await s.store.records(q.get("plugin"), q.get("kind"), ref, int(q.get("limit", 200))))

    async def props(req):
        return _json(await s.store.props(req.match_info["entity"], req.match_info["id"]))

    async def ingest(req):
        from nspace.remote import apply_ops
        b = await _body(req)
        return _json(await apply_ops(s, b.get("ops", [])))

    async def blob_upload(req: web.Request):
        reader = await req.multipart()
        meta, data = {}, b""
        async for part in reader:
            if part.name == "meta":
                meta = json.loads(await part.text())
            elif part.name == "file":
                data = await part.read()
        bid = await s.store.put_blob(meta["plugin"], meta["kind"], meta.get("key"), data, meta.get("mime", "text/plain"),
                                     meta.get("ttl"), tuple(meta["ref"]) if meta.get("ref") else None)
        return _json({"id": bid})

    async def blob_find(req):
        q = req.query
        return _json(await s.store.blob_by_key(q["plugin"], q["kind"], q["key"]))

    async def blob_get(req):
        b = await s.store.blob(req.match_info["id"])
        if not b:
            raise KeyError("no such blob")
        tail = int(req.query.get("tail", 0))
        if tail:
            def read():
                with open(b["abspath"], "rb") as f:
                    f.seek(max(0, b["size"] - tail))
                    return f.read()
            return web.Response(body=await asyncio.to_thread(read), content_type=b["mime"] or "application/octet-stream")
        return web.FileResponse(b["abspath"], headers={"Content-Type": b["mime"] or "application/octet-stream"})

    r.add_get("/api/entities/{entity}", entities)
    r.add_get("/api/entities/{entity}/{key}", entity)
    r.add_get("/api/records", records)
    r.add_get("/api/props/{entity}/{id}", props)
    r.add_post("/api/ingest", ingest)
    r.add_post("/api/blobs", blob_upload)
    r.add_get("/api/blobs", blob_find)
    r.add_get("/api/blobs/{id}", blob_get)

    # ------------------------------------------------------------------ agent
    async def sessions_list(req):
        q = req.query
        return _json(await s.sessions.list(int(q.get("limit", 200)),
                                           float(q["active_within"]) if q.get("active_within") else None, q.get("ticket")))

    async def session_get(req):
        sess = await s.sessions.resolve(req.match_info["ref"])
        if not sess:
            raise KeyError("no such session")
        sess["tickets"] = await s.sessions.tickets_of(sess["id"])
        sess["pending"] = await s.sessions.pending_count(sess["id"])
        sess["listening"] = bool(s.bus.listeners(sess["id"]))
        return _json(sess)

    async def session_register(req):
        b = await _body(req)
        sid = b.pop("id")
        host = b.pop("host", None) or req.headers.get("X-Nspace-Host")
        allowed = {"name", "cwd", "transcript", "branch", "agent", "status", "data", "seen"}
        return _json(await s.sessions.register(sid, host=host, **{k: v for k, v in b.items() if k in allowed}))

    async def session_rename(req):
        b = await _body(req)
        return _json(await s.sessions.rename(req.match_info["ref"], b["name"]))

    async def session_send(req):
        b = await _body(req)
        msg = await s.sessions.send(req.match_info["ref"], b["text"], b.get("kind", "message"), b.get("meta"),
                                    b.get("channel", "auto"), b.get("source") or "api")
        return _json(msg, 202)

    async def session_inbox(req):
        sess = await s.sessions.resolve(req.match_info["ref"])
        if not sess:
            raise KeyError("no such session")
        return _json(await s.sessions.messages(sess["id"], int(req.query.get("limit", 100))))

    async def link_ticket(req):
        b = await _body(req)
        sess = await s.sessions.resolve(req.match_info["ref"])
        if not sess:
            raise KeyError("no such session")
        await s.store.link_ticket_session(b["ticket"], sess["id"], b.get("role"))
        return _json({"ok": True})

    async def hook(req):
        payload = await _body(req)
        remote = req.headers.get("X-Nspace-Host")
        return _json(await handle_hook(s, payload, remote or s.instance_id, local=not remote))

    async def listen(req: web.Request):
        """NDJSON stream of inbox messages for one session; messages are taken (delivered via 'listen')."""
        app_id = req.query.get("app") or None
        sess = await s.sessions.resolve(req.query.get("session", ""))
        if not sess and app_id and req.query.get("session"):     # a transcript the scan has not seen yet
            sess = await s.sessions.register(req.query["session"], cwd=req.query.get("cwd") or None, status="active",
                                             data={"app_id": app_id})
        if not sess:
            raise KeyError("no such session")
        sid = sess["id"]
        fmt = req.query.get("format", "json")
        via = "channel" if req.query.get("via") == "channel" else "listen"
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-cache"})
        await resp.prepare(req)
        # every session's inbox events: a message to another transcript of the same app session counts too
        listener = s.bus.add_listener(Listener(["agent.inbox"], None if app_id else sid,
                                               meta={"kind": via, "session": sid, "app": app_id}))
        streams.add(asyncio.current_task())
        await s.bus.emit("agent.listen.started", {"id": sid}, source="agent", session_id=sid, persist=False)

        once = req.query.get("once") == "1"      # `nspace listen --once`: the messages there are, then the end
        # a newer listen of the session replaces this one: it ends without taking anything (the newest is the one the
        # agent waits on)
        slot = (sid, via)
        old = listening.get(slot)
        if old is not None:
            old.meta["replaced"] = True
            old.queue.put_nowait(None)
        listening[slot] = listener

        async def replaced() -> bool:
            if not listener.meta.get("replaced"):
                return False
            await resp.write((json.dumps({"nspace": "replaced"}) + "\n").encode())
            return True

        async def flush() -> int:
            got = await s.sessions.take(sid, via, app_id=app_id)
            for m in got:
                if fmt == "channel":
                    line = json.dumps({"id": m["id"], "content": format_inbox([m]), "kind": m["kind"],
                                       "source": (m.get("meta") or {}).get("source") or ""}, ensure_ascii=False)
                else:
                    line = format_inbox([m]).replace("\n", "\\n") if fmt == "text" else \
                    json.dumps({"id": m["id"], "kind": m["kind"], "text": m["text"], "meta": m.get("meta")}, ensure_ascii=False)
                await resp.write((line + "\n").encode())
            return len(got)
        try:
            if await flush() and once:
                return resp
            while True:
                try:
                    await asyncio.wait_for(listener.queue.get(), timeout=25)
                    if await replaced():
                        return resp
                    if await flush() and once:
                        return resp
                except asyncio.TimeoutError:
                    await resp.write(b"\n")       # keep-alive (an empty line)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            s.bus.remove_listener(listener)
            streams.discard(asyncio.current_task())
            if listening.get(slot) is listener:
                listening.pop(slot, None)
        return resp

    async def agent_new(req):
        b = await _body(req)
        tmpl = s.config.get("agent.new_cli_session_url" if b.get("cli") else "agent.new_session_url")
        prompt = b.get("prompt", "")
        if b.get("ticket"):
            prompt = f"{b['ticket']}: {prompt}".strip()
        url = new_session_url(tmpl, prompt, b.get("folder", ""))
        opened = open_url(url) if b.get("open") else False
        await s.bus.emit("agent.open_url", {"url": url, "ticket": b.get("ticket"), "opened_by_service": opened},
                         source=b.get("frontend") or "api")
        return _json({"url": url, "opened": opened})

    r.add_get("/api/agent/sessions", sessions_list)
    r.add_post("/api/agent/sessions/register", session_register)
    r.add_get("/api/agent/sessions/{ref}", session_get)
    r.add_post("/api/agent/sessions/{ref}/rename", session_rename)
    r.add_post("/api/agent/sessions/{ref}/send", session_send)
    r.add_get("/api/agent/sessions/{ref}/inbox", session_inbox)
    r.add_post("/api/agent/sessions/{ref}/tickets", link_ticket)
    r.add_post("/api/agent/hook", hook)
    r.add_get("/api/agent/listen", listen)
    r.add_post("/api/agent/new", agent_new)

    # ------------------------------------------------------------------ frontends and threads
    async def fe_register(req):
        b = await _body(req)
        fid = b.get("id") or f"{b.get('kind', 'fe')}-{uuid.uuid4().hex[:8]}"
        now = time.time()
        fe = {"id": fid, "kind": b.get("kind", "web"), "name": b.get("name"), "capabilities": b.get("capabilities") or [],
              "commands": b.get("commands") or [], "meta_schema": b.get("meta_schema") or {}, "registered_at": now,
              "last_seen": now, "focused": bool(b.get("focused")), "last_active": now}
        s.frontends[fid] = fe
        await s.db.aexecute("INSERT INTO frontends (id, kind, name, capabilities, meta_schema, registered_at, last_seen)"
                            " VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
                            " capabilities=excluded.capabilities, meta_schema=excluded.meta_schema, last_seen=excluded.last_seen",
                            (fid, fe["kind"], fe["name"], json.dumps(fe["capabilities"]), json.dumps(fe["meta_schema"]), now, now))
        await s.bus.emit("frontend.registered", {"id": fid, "kind": fe["kind"], "name": fe["name"]}, source=fid)
        return _json({"id": fid, "events": f"/api/events?frontend={fid}", "mcp": "/mcp"})

    async def fe_heartbeat(req):
        """Liveness, and focus: {focused: true} when the user is in this frontend's window."""
        fid = req.match_info["id"]
        b = await _body(req) if req.can_read_body else {}
        fe = s.frontends.get(fid)
        if not fe:
            raise KeyError("unknown frontend: register again")
        fe["last_seen"] = time.time()
        if "focused" in b:
            fe["focused"] = bool(b["focused"])
            if fe["focused"]:
                fe["last_active"] = time.time()
                for other in s.frontends.values():
                    if other is not fe:
                        other["focused"] = False
        return _json({"ok": True})

    async def fe_result(req):
        b = await _body(req)
        return _json({"accepted": s.frontend_result(b["id"], b)})

    async def threads_list(req):
        q = req.query
        repos = q.get("repos")
        return _json(await s.threads.list(q.get("session"), q.get("file"), q.get("status"), int(q.get("limit", 200)),
                                          q.get("workspace"), q.get("branch"), q.get("messages") in ("1", "true"),
                                          q.get("kind"), repos.split(",") if repos is not None else None,
                                          active=q.get("active") in ("1", "true")))

    async def thread_create(req):
        b = await _body(req)
        review = b.get("kind") == "review"     # a review note the user starts: a new comment for the pull request
        return _json(await s.threads.create(anchor=b.get("anchor"), session=b.get("session"), frontend_id=b.get("frontend"),
                                            title=b.get("title"), meta=b.get("meta"), thread_id=b.get("id"),
                                            severity=b.get("severity"),
                                            workspace=b.get("workspace"), branch=b.get("branch"),
                                            kind="review" if review else "code",
                                            extra={"source": b.get("source") or "user", "external_id": None,
                                                   "repo": b.get("repo")} if review else
                                            ({"review_of": _review_id(b["review_of"])} if b.get("review_of") else None)))

    def _review_id(rid: str) -> str:
        r = s.threads.index.get(rid)
        if not r or r.get("kind") != "review":
            raise ValueError(f"{rid} is not a review note")
        return rid

    async def thread_link(req):
        """A code note about a review note (review_of), or none."""
        b = await _body(req)
        await s.threads.set_review_of(req.match_info["id"], b.get("review_of") or None)
        return _json({"ok": True})

    async def thread_get(req):
        t = await s.threads.get(req.match_info["id"])
        if not t:
            raise KeyError("no such thread")
        return _json(t)

    async def thread_message(req):
        b = await _body(req)
        return _json(await s.threads.add_message(req.match_info["id"], b.get("role", "user"), b["text"], b.get("meta"),
                                                 draft=bool(b.get("draft"))))

    async def thread_draft_edit(req):
        b = await _body(req)
        await s.threads.edit_draft(req.match_info["id"], int(req.match_info["mid"]), b["text"])
        return _json({"ok": True})

    async def thread_draft_drop(req):
        await s.threads.drop_draft(req.match_info["id"], int(req.match_info["mid"]))
        return _json({"ok": True})

    async def thread_delete(req):
        await s.threads.delete(req.match_info["id"])
        return _json({"ok": True})

    async def drafts_send(req):
        b = await _body(req)
        return _json(await s.threads.send_drafts(b["session"], b.get("threads"), b.get("frontend"), b.get("meta"),
                                                 b.get("kind"), b.get("workspace"), b.get("branch"), b.get("repos")))

    async def thread_status(req):
        b = await _body(req)
        if req.match_info["id"] not in s.threads.index:
            raise KeyError("no such thread")
        await s.threads.set_status(req.match_info["id"], b["status"], b.get("by") or "user")
        return _json({"ok": True})

    async def thread_severity(req):
        b = await _body(req)
        await s.threads.set_severity(req.match_info["id"], b.get("severity"), b.get("by") or "user")
        return _json({"ok": True})

    async def thread_kinds(req):
        from nspace.threads import severities, statuses
        return _json({"statuses": statuses(), "severities": severities()})

    async def thread_anchor(req):
        b = await _body(req)
        if req.match_info["id"] not in s.threads.index:
            raise KeyError("no such thread")
        await s.threads.set_anchor(req.match_info["id"], b["anchor"])
        return _json({"ok": True})

    async def batch_send(req):
        b = await _body(req)
        return _json(await s.threads.send_batch(b["session"], b["items"], b.get("frontend"), b.get("meta")), 202)

    async def threads_reply(req):
        b = await _body(req)
        return _json(await s.threads.reply(b["replies"], b.get("batch_id"), b.get("session")))

    r.add_post("/api/frontends/register", fe_register)
    r.add_post("/api/frontends/{id}/heartbeat", fe_heartbeat)
    r.add_post("/api/frontends/{id}/result", fe_result)
    r.add_get("/api/threads", threads_list)
    r.add_get("/api/threads/kinds", thread_kinds)
    r.add_post("/api/threads", thread_create)
    r.add_post("/api/threads/reply", threads_reply)
    r.add_post("/api/threads/send_drafts", drafts_send)
    r.add_post("/api/threads/{id}/messages/{mid}", thread_draft_edit)
    r.add_delete("/api/threads/{id}/messages/{mid}", thread_draft_drop)
    r.add_delete("/api/threads/{id}", thread_delete)
    r.add_get("/api/threads/{id}", thread_get)
    r.add_post("/api/threads/{id}/messages", thread_message)
    r.add_post("/api/threads/{id}/status", thread_status)
    r.add_post("/api/threads/{id}/severity", thread_severity)
    r.add_post("/api/threads/{id}/link", thread_link)
    r.add_post("/api/threads/{id}/anchor", thread_anchor)
    r.add_post("/api/batches", batch_send)
    return app


async def _proxy(service, req: web.Request) -> web.StreamResponse:
    """Collector: forward an API request to the backend (streams the response: SSE and listen work through it)."""
    import aiohttp
    b = service.remote
    url = b.url + req.path_qs
    headers = {k: v for k, v in req.headers.items() if k.lower() in ("content-type", "last-event-id", "accept")}
    headers.update(b.headers())
    data = await req.read() if req.can_read_body else None
    async with b._session.request(req.method, url, data=data, headers=headers,
                                  timeout=aiohttp.ClientTimeout(total=None, sock_read=None)) as up:
        resp = web.StreamResponse(status=up.status, headers={k: v for k, v in up.headers.items()
                                                             if k.lower() in ("content-type", "cache-control", "mcp-session-id")})
        await resp.prepare(req)
        async for chunk in up.content.iter_any():
            await resp.write(chunk)
        await resp.write_eof()
        return resp
