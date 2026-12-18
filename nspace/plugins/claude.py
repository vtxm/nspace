"""Claude Code: session history from transcripts, and the pipe delivery channel (`claude -p --resume`).

- Transcripts (~/.claude/projects/*/*.jsonl) are scanned every few minutes where the agent runs; changed files only.
  Each session gets its id, title (custom title > summary > first prompt), cwd, branch, times and token counts.
  Ticket keys in titles link sessions to tickets.
- Pipe: the job `agent.pipe` delivers one inbox message with `claude -p --resume <id>` on the machine where the
  session lives (the backend asks the collector with the event `agent.pipe.request` when that is another machine).
  With `agent.pipe_fallback_seconds > 0`, messages nobody took for that long are pushed this way.
"""
from __future__ import annotations

import asyncio
import json
import time

from nspace.agent.claude import app_sessions, run_pipe, scan_transcripts
from nspace.agent.sessions import format_inbox

def _load(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(p, data):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(p)


NAME = "claude"
DESCRIPTION = "Claude Code sessions from transcripts; pipe delivery"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "scan": "every 3m"}


def setup(ctx):
    s = ctx.service
    cfg = s.config
    projects = cfg.get("agent.projects_dir")
    seen: dict = {}
    s.config.cache_dir.mkdir(parents=True, exist_ok=True)
    state_file = s.config.cache_dir / f"claude-scan-{s.config.mode}.json"     # rebuildable: a full rescan

    @ctx.schedule("scan", ctx.config["scan"])
    async def scan(ev):
        nonlocal seen
        if not seen:
            seen = await asyncio.to_thread(_load, state_file)
        infos, new_seen = await asyncio.to_thread(scan_transcripts, ctx.path(projects), seen)
        app = await asyncio.to_thread(app_sessions)        # the desktop app's titles, archived, scheduled, parents
        for i in infos:
            i["app"] = app.get(i["id"]) or {}
            await s.register_session(i["id"], name=i["title"], cwd=i["cwd"], branch=i["branch"], transcript=i["transcript"],
                                     status="seen", seen=i["last_seen"],
                                     data={"started": i["started_at"], "messages": i["messages"], "model": i["model"],
                                           "tokens_in": i["input_tokens"], "tokens_out": i["output_tokens"],
                                           "tokens_cache_read": i["cache_read_tokens"],
                                           "custom_title": i["custom_title"], "summary": i["summary"],
                                           **({"app_title": i["app"].get("title"), "archived": i["app"].get("archived"),
                                               "scheduled": i["app"].get("scheduled"), "parent": i["app"].get("parent"),
                                               "app_id": i["app"].get("app_id")} if i["app"] else {})})
        # archived / unarchived in the app without a new line in the transcript: its flags still change
        known = {i["id"] for i in infos}
        for sid, m in app.items():
            if sid in known:
                continue
            old = await s.sessions.get(sid) if s.db is not None else None
            d = (old or {}).get("data") or {}
            if old and (d.get("archived") != m["archived"] or d.get("app_title") != m["title"]):
                await s.register_session(sid, status=old.get("status") or "seen", seen=old.get("last_seen"),
                                         data={"app_title": m["title"], "archived": m["archived"], "scheduled": m["scheduled"],
                                               "parent": m["parent"], "app_id": m["app_id"]})
        seen = new_seen
        await asyncio.to_thread(_save, state_file, seen)
        return {"sessions": len(infos)}

    # ------------------------------------------------------------------ pipe executor (where the agent runs)
    async def execute(inbox: dict, session: dict) -> dict:
        text = format_inbox([inbox])
        return await run_pipe(cfg.get("agent.claude_bin"), session["id"], session.get("cwd"), text,
                              cfg.get("agent.pipe_timeout_seconds", 900))

    @ctx.subscribe("agent.pipe.request")
    async def on_pipe_request(ev):
        d = ev["data"]
        if s.db is not None or d.get("host") != s.instance_id:
            return          # only the collector the request is addressed to runs it; the backend uses the job below
        try:
            res = await execute(d["inbox"], d["session"])
            await ctx.emit("agent.pipe.done", {"inbox_id": d["inbox"]["id"], **res}, session_id=d["session"]["id"])
        except Exception as e:  # noqa: BLE001
            await ctx.emit("agent.pipe.done", {"inbox_id": d["inbox"]["id"], "error": f"{type(e).__name__}: {e}"},
                           session_id=d["session"]["id"])

    if s.db is None:
        return

    # ------------------------------------------------------------------ backend side
    @ctx.job("agent.pipe", lane="agent.pipe", description="deliver an inbox message with claude -p --resume")
    async def pipe_job(job):
        inbox_id = int(job.params["inbox_id"])
        row = await s.db.aone("SELECT * FROM inbox WHERE id = ?", (inbox_id,))
        if not row:
            raise KeyError(f"no inbox message {inbox_id}")
        session = await s.sessions.get(row["session_id"])
        msg = await s.sessions.take_one(inbox_id, "pipe")
        if not msg:
            return {"skipped": "already delivered"}
        host = session.get("host")
        if host and host != s.instance_id:
            await job.stage("sent to the collector", {"host": host})
            await ctx.emit("agent.pipe.request", {"host": host, "inbox": msg, "session": session}, session_id=session["id"])
            return {"forwarded_to": host}
        await job.stage("running claude -p --resume")
        res = await execute(msg, session)
        if res.get("exit"):
            await s.sessions.mark_failed(inbox_id, res.get("stderr") or "claude failed")
        await ctx.emit("agent.pipe.done", {"inbox_id": inbox_id, **res}, session_id=session["id"])
        return res

    @ctx.subscribe("agent.pipe.done")
    async def on_done(ev):
        d = ev["data"]
        if d.get("error") or d.get("exit"):
            await s.sessions.mark_failed(int(d["inbox_id"]), d.get("error") or d.get("stderr") or "failed")

    fallback = float(cfg.get("agent.pipe_fallback_seconds", 0) or 0)
    if fallback > 0:
        @ctx.schedule("pipe-fallback", "every 15s", always=True)
        async def pipe_fallback(ev):
            cutoff = time.time() - fallback
            rows = await s.db.aquery("SELECT id, session_id FROM inbox WHERE status = 'pending' AND channel = 'auto'"
                                     " AND created_at < ? ORDER BY id LIMIT 20", (cutoff,))
            n = 0
            for r in rows:
                if s.bus.listeners(r["session_id"]):
                    continue        # a live `nspace listen` will take it
                await s.jobs.submit("agent.pipe", {"inbox_id": r["id"]}, owner="fallback", dedupe=str(r["id"]))
                n += 1
            return {"piped": n}
