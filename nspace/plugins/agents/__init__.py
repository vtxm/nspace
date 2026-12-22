"""Agents: the agent sessions of a project in the IDE (ui.js: the list on the left, the chat of a session on the
right).

A project is connected to an agent (Claude Code for now): from then on the service follows the agent's sessions in
the project's folder - their transcripts are read as they grow (a quick scan of that project's transcripts every
few seconds, besides the claude plugin's scan of all of them), so the list and the chat stay current.

rpc:
  agents {root}                      -> the agents connected to the project, the agents that can be
  connect {root, agent} / disconnect {root, agent}
  sessions {root, archived?}         -> the project's sessions, newest first, with their children (subagents);
                                        archived and scheduler-made sessions only with archived=true
  chat {id, child?, offset?}         -> {messages, offset, queued}: the chat from a transcript, from where the last call
                                        stopped; queued = messages sent to the session and not taken yet
  send {id, text}                    -> into the session's inbox (as voice and plugins do: hooks, MCP, pipe deliver it)
The agent can call them too: plugin_call('agents', 'send', {...}).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

from nspace.agent import headless
from nspace.agent.sessions import format_inbox
from nspace.agent.claude import project_dir_name, read_chat, scan_transcripts, subagents_of, turn_progress, visualizations_of

NAME = "agents"
DESCRIPTION = "agent sessions of the project and a session's chat in the IDE"
MODES = ("full",)
DEFAULTS = {"follow": "every 10s"}
AGENTS = {"claude": "Claude Code"}


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _inside(path: str | None, root: str) -> bool:
    if not path:
        return False
    a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


_TREES: dict = {}


def repo_trees(root: str) -> tuple[list[str], str]:
    """The folders whose agent sessions are the project's: every worktree of its repository
    (a session lives in the worktree it was started in, the project may show another one), and the main checkout
    (git lists it first; the folder itself outside git). Cached for a minute."""
    hit = _TREES.get(root)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    wts = []
    try:
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=root, capture_output=True, timeout=10, **kw)
        if r.returncode == 0:
            wts = [os.path.normpath(ln[9:]) for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("worktree ")]
    except (OSError, subprocess.SubprocessError):
        pass
    res = (wts or [root], wts[0] if wts else root)         # in git the project's folder is inside one of them
    _TREES[root] = (time.time(), res)
    return res


def worktree_of(cwd: str | None, trees: list[str]) -> str | None:
    """The folder of the repository a session's folder is in: the innermost (worktrees lie inside the main checkout
    too, in .claude/worktrees)."""
    best = None
    for t in trees:
        if _inside(cwd, t) and (best is None or len(t) > len(best)):
            best = t
    return best


def worktree_name(cwd: str | None) -> str | None:
    """The worktree a session works in, when it is not the main checkout: the session goes on there, whatever
    folder the IDE shows."""
    if not cwd or not os.path.isdir(cwd):
        return None
    trees, main = repo_trees(cwd)
    w = worktree_of(cwd, trees)
    return os.path.basename(w) if w and not _same(w, main) else None


def setup(ctx):
    s = ctx.service
    seen: dict = {}
    tried: dict = {}                       # project -> when its MCP registration was last tried
    checked: set = set()                   # projects whose MCP registration was checked since the start

    def _list(v) -> list:
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                v = []
        return list(v or [])

    async def keys(root: str) -> list[str]:
        """Where a project's connection is kept: its repository's main checkout - one for all its worktrees (the IDE
        open in a worktree asked to connect again) - and, for a connection made before, the folder itself."""
        _, main = await asyncio.to_thread(repo_trees, root)
        return list(dict.fromkeys([os.path.realpath(main), os.path.realpath(root)]))

    async def connected(root: str) -> list[str]:
        out: list[str] = []
        for k in await keys(root):
            out += _list((await ctx.store.props("project", k)).get(f"{ctx.name}.agents"))
        return sorted(set(out))

    async def set_connected(root: str, agents: list[str]) -> None:
        ks = await keys(root)
        await ctx.store.set_prop("project", ks[0], "agents", sorted(set(agents)))
        for k in ks[1:]:                       # the folder's own, older: the main checkout's holds it now
            if (await ctx.store.props("project", k)).get(f"{ctx.name}.agents"):
                await ctx.store.set_prop("project", k, "agents", [])

    async def roots() -> list[str]:
        rows = await s.db.aquery("SELECT entity_id, value FROM props WHERE plugin = ? AND entity = 'project' AND name = 'agents'",
                                 (ctx.name,))
        return [r["entity_id"] for r in rows if _list(r.get("value"))]

    async def follow_project(root: str) -> int:
        """Read the transcripts of a project that changed (its folder under ~/.claude/projects, and its worktrees')."""
        base = ctx.path(s.config.get("agent.projects_dir"))
        name = project_dir_name(os.path.realpath(root))
        n = 0
        for d in Path(base).glob(f"{name}*"):
            infos, new = await asyncio.to_thread(scan_transcripts_dir, d, seen)
            seen.update(new)
            for i in infos:
                await s.register_session(i["id"], name=i["title"], cwd=i["cwd"], branch=i["branch"],
                                         transcript=i["transcript"], status="seen", seen=i["last_seen"],
                                         data={"started": i["started_at"], "messages": i["messages"], "model": i["model"]})
                n += 1
        return n

    @ctx.schedule("follow", ctx.config["follow"])
    async def follow(ev):
        n = 0
        try:
            for r in await roots():
                if r not in checked:
                    checked.add(r)
                    await ensure_mcp(r)
                n += await follow_project(r)
        except Exception:  # noqa: BLE001
            ctx.log.exception("follow")
        return {"sessions": n}

    async def ensure_mcp(root: str) -> bool:
        """A project connected to Claude has nspace's MCP server registered for it. A project connected before Connect
        registered it (or whose registration was removed) gets it here: the panel asks on every show, the follow
        task on start, so a new session in the project has nspace without a reconnect."""
        from nspace.agent import claude_mcp
        if "claude" not in await connected(root):
            return False
        if await asyncio.to_thread(claude_mcp.registered, root):
            return True
        if time.time() - tried.get(root, 0) < 300:             # the chat asks every 1.5 s: one try in 5 minutes
            return False
        tried[root] = time.time()
        try:
            r = await asyncio.to_thread(claude_mcp.register, root)
            ctx.log.info("MCP for %s registered: %s", root, r)
        except Exception:  # noqa: BLE001
            ctx.log.exception("MCP for %s", root)
        return await asyncio.to_thread(claude_mcp.registered, root)

    mcp_ok: dict = {}                      # project -> nspace's MCP server is registered for it (the last check)
    busy: dict = {}                        # project -> the task registering it and reading its sessions

    def background(root: str, coro) -> None:
        """Slow work for a project (`claude mcp add-json` takes seconds, the first read of its transcripts longer) off
        the panel's way: the list answers at once and reloads when it is done."""
        if root in busy and not busy[root].done():
            coro.close()
            return

        async def run():
            try:
                await coro
            except Exception:  # noqa: BLE001
                ctx.log.exception("agents: %s", root)
            await ctx.ui.emit("changed", {"root": root})
        busy[root] = asyncio.get_running_loop().create_task(run())

    async def check_mcp(root: str) -> None:
        mcp_ok[root] = await ensure_mcp(root)

    @ctx.rpc("agents")
    async def agents(args, call):
        root = args.get("root") or ""
        on = await connected(root) if root else []
        if not on:              # the panel offers Connect: which root it asked about, to see why if it was connected
            ctx.log.info("agents: %r (%s) has no agent connected (connected: %s)", root,
                         os.path.realpath(root) if root else "-", await roots())
        elif root not in mcp_ok or not mcp_ok[root]:
            background(root, check_mcp(root))
        return {"connected": on, "available": AGENTS, "mcp": bool(mcp_ok.get(root))}

    @ctx.rpc("connect")
    async def connect(args, call):
        root, agent = args["root"], args.get("agent") or "claude"
        if agent not in AGENTS:
            raise ValueError(f"no agent {agent} (there is: {', '.join(AGENTS)})")
        await set_connected(root, [*await connected(root), agent])
        # the agent gets nspace's tools and messages: the MCP server, registered for this project only (no hooks); and
        # its sessions are read - both in the background: the panel shows the sessions already known at once
        from nspace.agent import claude_mcp

        async def setup():
            mcp = await asyncio.to_thread(claude_mcp.register, root)
            ctx.log.info("connect %s: MCP %s", root, mcp)
            mcp_ok[root] = bool(mcp.get("ok")) if isinstance(mcp, dict) else bool(mcp)
            await follow_project(root)
        busy.pop(root, None)
        background(root, setup())
        await ctx.ui.emit("changed", {"root": root})
        return await agents({"root": root}, call)

    @ctx.rpc("disconnect")
    async def disconnect(args, call):
        root, agent = args["root"], args.get("agent") or "claude"
        await set_connected(root, [a for a in await connected(root) if a != agent])
        mcp_ok.pop(root, None)
        from nspace.agent import claude_mcp
        await asyncio.to_thread(claude_mcp.unregister, root)
        await ctx.ui.emit("changed", {"root": root})
        return await agents({"root": root}, call)

    @ctx.subscribe("agent.session.new")
    async def on_session_new(ev):
        """A session began (a hook, the follow scan): the Agents lists of its folder reload, nobody waits for a poll."""
        await ctx.ui.emit("changed", {"cwd": (ev.get("data") or {}).get("cwd")})

    @ctx.subscribe("agent.session.renamed")
    async def on_session_renamed(ev):
        await ctx.ui.emit("changed", {})

    @ctx.rpc("sessions")
    async def sessions(args, call):
        root = args["root"]
        archived = bool(args.get("archived"))
        trees, _ = await asyncio.to_thread(repo_trees, root)
        rows = [r for r in await s.sessions.list(limit=1000) if any(_inside(r.get("cwd"), t) for t in trees)]
        # one app session, several transcripts (a new one after each compaction or resume): one row - the newest
        # transcript, which holds the conversation as it goes on
        latest: dict = {}
        for r in rows:
            k = ((r.get("data") or {}).get("app_id")) or r["id"]
            if k not in latest or (r.get("last_seen") or 0) > (latest[k].get("last_seen") or 0):
                latest[k] = r
        same = {r["id"]: latest[((r.get("data") or {}).get("app_id")) or r["id"]]["id"] for r in rows}
        rows = sorted(latest.values(), key=lambda r: r.get("last_seen") or 0, reverse=True)
        out = []
        for r in rows:
            d = r.get("data") or {}
            if not archived and (d.get("archived") or d.get("scheduled")):
                continue
            out.append({"id": r["id"], "title": d.get("app_title") or r.get("name") or d.get("title") or r["id"][:8],
                        "headless": bool(d.get("headless")), "mode": d.get("mode"),
                        "last_seen": r.get("last_seen"), "cwd": r.get("cwd"), "branch": r.get("branch"),
                        "messages": d.get("messages"), "model": d.get("model"), "archived": bool(d.get("archived")),
                        "parent": same.get(d.get("parent"), d.get("parent")), "agent": r.get("agent") or "claude",
                        "active": bool(r.get("last_seen") and time.time() - r["last_seen"] < 120),
                        "children": await asyncio.to_thread(subagents_of, r["transcript"]) if r.get("transcript") else []})
        # sessions started by another session (the app's parent link) go under it
        by = {x["id"]: x for x in out}
        top = []
        for x in out:
            p = by.get(x.get("parent") or "")
            (p.setdefault("sessions", []) if p else top).append(x)
        return {"sessions": top}

    def shown(m: dict) -> str:
        """What the chat shows of a message: of a voice message only the user's words, not the instruction for the
        agent that comes with them."""
        meta = m.get("meta") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        return meta.get("transcript") or m["text"] if m.get("kind") == "voice" else m["text"]

    # ------------------------------------------------------------------ what the agent runs in nspace, live
    # The tools it calls and the jobs they start (a visualization: the scenario, the voice-over...), per session: the
    # chat shows them under its input as they go; a finished one stays a while, a visualization with a Play button.
    activity: dict[str, list[dict]] = {}          # session id or app id -> items, newest last
    app_of: dict[str, str] = {}                   # session id -> app id (a session's transcripts share it)
    jobs_of: dict[str, dict] = {}                 # job id -> its item

    def keep(item: dict, *keys: str | None) -> None:
        for k in {k for k in keys if k}:
            rows = activity.setdefault(k, [])
            if item not in rows:
                rows.append(item)
            del rows[:-12]

    JOB_TITLES = {"viz.add": "visualization", "static.analyze": "static analysis", "speech.say": "speaking", "speech.transcribe": "recognizing speech"}

    @ctx.subscribe("agent.tool.*")
    async def on_tool(ev):
        d = ev.get("data") or {}
        sid, app = d.get("session"), d.get("app_id")
        if app:
            app_of[sid] = app
        rows = activity.get(sid) or []
        item = next((x for x in rows if x.get("call") == d.get("call")), None)
        if ev["topic"].endswith(".started"):
            keep({"call": d.get("call"), "kind": "tool", "name": d.get("name"), "args": d.get("args"), "state": "running",
                  "ts": ev.get("ts") or time.time()}, sid, app)
        elif item:
            item.update(state="failed" if d.get("error") else "done", ms=d.get("ms"), error=d.get("error"),
                        ended=ev.get("ts") or time.time())
            if d.get("job"):
                item["job"] = d["job"]

    @ctx.subscribe("job.*")
    async def on_job(ev):
        d = ev.get("data") or {}
        owner, jid = d.get("owner"), d.get("id")
        if not owner or not jid:
            return
        item = jobs_of.get(jid)
        if item is None:
            if ev["topic"] in ("job.done", "job.failed", "job.cancelled") and d.get("kind") not in JOB_TITLES:
                return
            item = jobs_of[jid] = {"job": jid, "kind": "job", "name": JOB_TITLES.get(d.get("kind"), d.get("kind")),
                                   "job_kind": d.get("kind"), "state": "running", "ts": ev.get("ts") or time.time()}
            keep(item, owner, app_of.get(owner))
            while len(jobs_of) > 200:
                jobs_of.pop(next(iter(jobs_of)))
        t = ev["topic"]
        if t == "job.progress":
            item["stage"] = d.get("stage")
        elif t in ("job.done", "job.failed", "job.cancelled"):
            res = d.get("result") if isinstance(d.get("result"), dict) else {}
            ok = t == "job.done" and res.get("ok", True) is not False
            item.update(state="done" if ok else "failed", ended=ev.get("ts") or time.time(),
                        error=d.get("error") or (None if ok else (res.get("error") or res.get("stderr") or "failed")))
            if ok and d.get("kind") == "viz.add" and res.get("id"):
                item.update(title=f"visualization {res['id']} is ready", play={"command": "viz", "args": {"id": res["id"]}})

    def activity_of(sess: dict) -> list[dict]:
        keys = {sess["id"], (sess.get("data") or {}).get("app_id")}
        now = time.time()
        rows = {id(x): x for k in keys if k for x in activity.get(k, [])}.values()
        # running ones; finished ones for a minute; a ready visualization for 15 minutes
        live = [x for x in rows if x["state"] == "running" or now - x.get("ended", now) < (900 if x.get("play") else 60)]
        return sorted(live, key=lambda x: x["ts"])[-8:]

    def viz_info(vid: str, title: str | None = None) -> dict:
        """A visualization as the chat shows it: its title and whether it is saved (the user's visualizations folder)."""
        from nspace.visualizer import data_dir
        p = data_dir(s.config) / "scenarios" / f"{vid}.json"
        info = {"exists": p.is_file(), "title": title or ""}
        if info["exists"]:
            try:
                j = json.loads(p.read_text(encoding="utf-8"))
                info.update(title=j.get("title") or info["title"], kind=j.get("kind"), steps=len(j.get("steps") or []),
                            saved=p.stat().st_mtime)
            except (OSError, ValueError):
                pass
        return info

    @ctx.rpc("files")
    async def files(args, call):
        """What the session's agent sent: its visualizations (made with viz_add or shown with viz_open), the latest first."""
        sess = await s.sessions.resolve(args["id"])
        if not sess:
            raise KeyError(f"no session {args['id']}")
        path = sess.get("transcript")
        if args.get("child") and path:
            kid = next((c for c in subagents_of(path) if c["id"] == args["child"]), None)
            path = kid and kid["transcript"]
        vis = await asyncio.to_thread(visualizations_of, path) if path else []
        return {"visualizations": [{**v, **viz_info(v["id"], v["title"])} for v in vis]}

    @ctx.rpc("chat")
    async def chat(args, call):
        sess = await s.sessions.resolve(args["id"])
        if not sess:
            raise KeyError(f"no session {args['id']}")
        path = sess.get("transcript")
        if args.get("child"):
            kid = next((c for c in subagents_of(path) if c["id"] == args["child"]), None) if path else None
            path = kid and kid["transcript"]
        r = await asyncio.to_thread(read_chat, path, args.get("offset")) if path else {"messages": [], "offset": 0, "missing": True}
        for m in r["messages"]:
            if m.get("role") == "viz":
                m.update(viz_info(m["id"], m.get("title")))
        rows = await s.sessions.messages(sess["id"], 30)
        r["queued"] = [{"id": m["id"], "text": shown(m), "ts": m["created_at"]} for m in reversed(rows) if m["status"] == "pending"]
        # taken by the agent but maybe not in its transcript yet (a listener takes a message at once, the agent's turn
        # writes it later): the panel shows these until the transcript has them (its messages carry inbox_id)
        # (a session nspace runs gets the user's text as its own prompt: the transcript has it at once, not as an
        # nspace message)
        r["sent"] = [{"id": m["id"], "text": shown(m), "ts": m["created_at"]} for m in reversed(rows)
                     if m["status"] != "pending" and m.get("delivered_via") != "headless"
                     and time.time() - (m["created_at"] or 0) < 1800]
        r["delivery"] = delivery(sess)
        r["activity"] = activity_of(sess)
        r["worktree"] = await asyncio.to_thread(worktree_name, sess.get("cwd"))    # shown under the chat's title
        # the current turn: the skills it used, the tools running now (from the transcript); working: the hooks say
        # so (active until Stop), else a tool has no result yet, else the transcript grew in the last minute
        pr = await asyncio.to_thread(turn_progress, path) if path else {}
        if pr:
            hooked = sess.get("status") in ("active", "idle")
            pr["working"] = (sess.get("status") == "active") if hooked else \
                bool(pr["running"]) or (not pr["ended"] and time.time() - (pr["last"] or 0) < 60)
            if pr["ended"] and not pr["running"]:
                pr["working"] = False
        r["progress"] = pr
        d = sess.get("data") or {}
        if d.get("headless"):
            r["headless"] = {"mode": d.get("mode"), "running": runner.running(sess["id"]), "last": d.get("last_turn")}
            if runner.running(sess["id"]) and pr:
                pr["working"] = True
        if r["delivery"] == "none" and d.get("headless"):
            r["delivery"] = "headless"
        if r["delivery"] == "none":
            # registered for its project: the session is older than the registration (or ran without it) - restart it
            cwd = sess.get("cwd")
            for root in await roots():
                if _inside(cwd, root) and await ensure_mcp(root):
                    r["delivery"] = "restart"
        return r

    def delivery(sess: dict) -> str:
        """How a message reaches the session now: direct (Claude Code's own channel into it: at once, nothing to
        run), channel (pushed at once), mcp (with its next nspace tool call), listen (`nspace listen` in the session),
        none (nothing of nspace runs in it)."""
        sid, app = sess["id"], (sess.get("data") or {}).get("app_id")
        chans = getattr(s, "cc_channels", {})
        if sid in chans:
            return "direct"
        mine = lambda x, y: (x and x == sid) or (app and y == app)          # noqa: E731
        kinds = {(l.meta or {}).get("kind") for l in s.bus.listeners()
                 if mine((l.meta or {}).get("session") or l.session_id, (l.meta or {}).get("app"))}
        if "channel" in kinds:
            return "channel"
        if any(mine(m.get("session_id"), m.get("app_id")) for m in s.mcp.sessions.values()):
            return "mcp"
        return "listen" if "listen" in kinds else "none"

    @ctx.rpc("send")
    async def send(args, call):
        text = (args.get("text") or "").strip()
        if not text:
            raise ValueError("an empty message")
        meta = {"source": "nspace-ide", **({"frontend": call.frontend_id} if call.frontend_id else {})}
        sess = await s.sessions.resolve(args["id"])
        if sess and not (sess.get("data") or {}).get("headless"):
            # `/skill args`: Claude Code expands it only in its own prompt; this one comes inside an nspace message
            text = headless.as_instruction(text, {k["name"] for k in headless.skills(sess.get("cwd"))})
        m = await s.sessions.send(args["id"], text, meta=meta, source="nspace-ide")
        return {"id": m["id"], "session": m["session_id"]}

    # ------------------------------------------------------------------ sessions nspace runs (claude -p)
    def claude_exe() -> str | list[str] | None:
        from nspace.agent.claude_mcp import claude_cli
        import shutil
        b = s.config.get("agent.claude_bin") or "claude"
        if isinstance(b, list):                 # a command with its arguments (a wrapper)
            return b
        return shutil.which(b) or (b if os.path.isfile(b) else None) or claude_cli()

    async def after_turn(sid: str, res: dict) -> None:
        sess = await s.sessions.get(sid)
        if not sess:
            return
        stopped = bool((sess.get("data") or {}).get("stopping"))
        await s.sessions.register(sid, status="idle", data={"last_turn": {**res, "stopped": stopped, "ended": time.time()},
                                                             "stopping": False})
        await ctx.emit("agent.headless.turn", {"session": sid, **res}, session_id=sid)
        await ctx.ui.emit("changed", {"root": sess.get("cwd")})
        if not stopped:
            await kick(sid)                 # what came while the turn ran and its hooks did not take: the next turn

    # one runner for the service: a reload of the plugin keeps the turns that run (it only takes the new callback)
    runner = getattr(s, "headless_runner", None)
    if runner is None:
        runner = s.headless_runner = headless.Runner(claude_exe)
    runner.exe, runner.on_exit = claude_exe, after_turn
    runner.timeout = float(s.config.get("agent.headless_timeout_seconds", 3600) or 3600)

    async def kick(sid: str) -> None:
        """A message for a session nspace runs and no turn of it runs now: a turn with it (`--resume`)."""
        sess = await s.sessions.get(sid)
        d = (sess or {}).get("data") or {}
        if not d.get("headless") or runner.running(sid):
            return
        rows = await s.sessions.take(sid, "headless")
        if not rows:
            return
        one = rows[0]
        # the user's own words as the prompt (a skill as `/name` works only so); others in nspace's form
        plain = len(rows) == 1 and one.get("kind") == "message" and (one.get("meta") or {}).get("source") == "nspace-ide"
        text = one["text"] if plain else format_inbox(rows)
        try:
            await s.sessions.register(sid, status="active")
            await runner.turn(sid, sess.get("cwd"), text, new=False, mode=d.get("mode") or headless.DEFAULT_MODE)
        except Exception as e:  # noqa: BLE001
            for r in rows:
                await s.sessions.mark_failed(r["id"], f"{type(e).__name__}: {e}")
            await s.sessions.register(sid, status="idle", data={"last_turn": {"exit": -1, "error": str(e), "ended": time.time()}})

    @ctx.subscribe("agent.inbox")
    async def on_inbox(ev):
        if ev.get("session_id"):
            await kick(ev["session_id"])

    @ctx.rpc("start")
    async def start(args, call):
        """A new Claude Code session in the project, run by nspace: {root, text, mode?}. The text may start with
        `/skill`."""
        root, text = args["root"], (args.get("text") or "").strip()
        if not text:
            raise ValueError("an empty message")
        if not os.path.isdir(root):
            raise FileNotFoundError(root)
        mode = args.get("mode") if args.get("mode") in headless.MODES else headless.DEFAULT_MODE
        sid = headless.new_id()
        title = " ".join(text.split())[:60]
        await s.sessions.register(sid, cwd=root, transcript=str(headless.transcript_of(root, sid)), status="active",
                                  data={"headless": True, "mode": mode, "title": title, "started_by": "nspace-ide"})
        try:
            await runner.turn(sid, root, text, new=True, mode=mode, name=title)
        except Exception:
            await s.sessions.register(sid, status="ended")
            raise
        await ctx.ui.emit("changed", {"root": root})
        return {"id": sid, "title": title, "mode": mode}

    @ctx.rpc("stop")
    async def stop(args, call):
        """Stop the turn a session nspace runs is in now."""
        sess = await s.sessions.resolve(args["id"])
        if not sess:
            raise KeyError(f"no session {args['id']}")
        sid = sess["id"]
        if runner.running(sid):
            await s.sessions.register(sid, data={"stopping": True}, status="idle")
        ok = await runner.stop(sid)
        return {"stopped": ok}

    @ctx.rpc("set_mode")
    async def set_mode(args, call):
        """The permission mode of a session nspace runs (from its next turn)."""
        if args.get("mode") not in headless.MODES:
            raise ValueError(f"mode: one of {', '.join(headless.MODES)}")
        sess = await s.sessions.resolve(args["id"])
        if not sess or not (sess.get("data") or {}).get("headless"):
            raise KeyError("not a session nspace runs")
        await s.sessions.register(sess["id"], status=sess.get("status") or "idle", data={"mode": args["mode"]})
        return {"mode": args["mode"]}

    @ctx.rpc("claude_auth")
    async def claude_auth(args, call):
        """The Claude Code nspace runs sessions with: whether it is signed in, and the command line (PowerShell on
        Windows) that signs it in - `claude auth login`: a browser page, a code pasted back if it asks. Sessions
        nspace starts say "Not logged in" until then: the Claude app signs in its own sessions, not this program."""
        exe = claude_exe()
        if not exe or isinstance(exe, list):
            return {"exe": exe, "status": None, "login": None}
        status = None
        try:
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            p = await asyncio.create_subprocess_exec(exe, "auth", "status", stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL, **kw)
            out, _ = await asyncio.wait_for(p.communicate(), 20)
            status = json.loads(out.decode("utf-8", "replace") or "null")
        except Exception as e:  # noqa: BLE001
            status = {"error": str(e)}
        q = exe.replace("'", "''")
        login = f"& '{q}' auth login" if os.name == "nt" else f"'{exe}' auth login"
        return {"exe": exe, "status": status, "login": login}

    @ctx.rpc("retry_last")
    async def retry_last(args, call):
        """After signing in: the session's last answer was "Not logged in" - its last message from the user goes
        again, so the agent answers it now (nothing to retype)."""
        sess = await s.sessions.resolve(args["id"])
        if not sess or not sess.get("transcript"):
            return {"retried": False}
        msgs = (await asyncio.to_thread(read_chat, sess["transcript"], None))["messages"]
        said = [m for m in msgs if m.get("role") in ("user", "assistant")]
        if not said or said[-1].get("role") != "assistant" or not (said[-1].get("text") or "").strip().lower().startswith("not logged in"):
            return {"retried": False}
        last = next((m for m in reversed(said) if m.get("role") == "user" and (m.get("text") or "").strip()), None)
        if not last:
            return {"retried": False}
        meta = {"source": "nspace-ide", "retry": "signed in", **({"frontend": call.frontend_id} if call.frontend_id else {})}
        m = await s.sessions.send(sess["id"], last["text"].strip(), meta=meta, source="nspace-ide")
        return {"retried": True, "id": m["id"], "text": last["text"].strip()}

    @ctx.rpc("skills")
    async def skills(args, call):
        """The skills a session in the project can run (the project's and the user's), and the permission modes."""
        return {"skills": await asyncio.to_thread(headless.skills, args.get("root")),
                "modes": [{"id": k, "title": v} for k, v in headless.MODES.items()], "default_mode": headless.DEFAULT_MODE}


def scan_transcripts_dir(d: Path, seen: dict) -> tuple[list[dict], dict]:
    """scan_transcripts of one project folder (its *.jsonl)."""
    return scan_transcripts(d.parent, seen, only=d.name)
