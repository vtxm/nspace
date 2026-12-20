"""Visualizations with exec-visualizer (execviz): MCP tools that let the agent write a scenario, validate it,
add it (with a voice-over), and open it in a frontend (the VS Code extension shows the player in a tab).

The player is nspace's own copy (nspace/visualizer, adapted from exec-visualizer); [plugins.visualizer] viewer = a
folder points at another one. The scenarios and their voice-over are the user's data: <nspace data>/visualizer
(scenarios/, audio/, export/), given to the tools as EXECVIZ_DATA. python = interpreter for tools/add.py (default:
this one), node = "node". The player's files are served at /api/p/visualizer/viewer/..., the data at .../data/....

The IDE window part (ui.js) is a system plugin: the Visualization view (the player in an iframe) and the command
"Show Visualization" (Ctrl+Shift+V); the player's steps show their code in the editor.
"""
from __future__ import annotations

import json
import mimetypes
import sys
import time
from pathlib import Path

from aiohttp import web

NAME = "visualizer"
DESCRIPTION = "exec-visualizer scenarios: DSL, validate, add with voice, open in a frontend"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "viewer": "", "python": "", "node": "node",
            "add_timeout": 900}


def scenarios(viewer: Path) -> list[dict]:
    d = viewer / "scenarios"
    out = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
            out.append({"id": j.get("id", p.stem), "title": j.get("title"), "kind": j.get("kind"),
                        "steps": len(j.get("steps") or [])})
        except (OSError, ValueError):
            out.append({"id": p.stem, "error": "unreadable"})
    return out


MADE = "made.json"          # the scenarios made in nspace (viz_add): {id: {ts, session}}


def made(data: Path) -> dict | None:
    try:
        return json.loads((data / MADE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def remember(data: Path, sid: str, session: str | None, ts: float) -> None:
    m = made(data) or {}
    m[sid] = {"ts": ts, "session": session}
    data.mkdir(parents=True, exist_ok=True)
    tmp = data / (MADE + ".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(data / MADE)


def setup(ctx):
    from nspace.visualizer import VIEWER, data_dir
    viewer = ctx.path(ctx.config["viewer"]) if ctx.config.get("viewer") else VIEWER
    if viewer != VIEWER and not (viewer / "index.html").exists():   # a folder that is not there: nspace's own player
        ctx.log.warning("[plugins.visualizer] viewer %s has no player; nspace's own is used (%s)", viewer, VIEWER)
        viewer = VIEWER
    data = data_dir(ctx.service.config)
    ok = (viewer / "index.html").exists()

    async def mine() -> list[dict]:
        """The scenarios made in nspace (viz_add), the newest first - not every file of the folder: it also holds
        scenarios copied from elsewhere (an older exec-visualizer's). The first time: those of the viz.add jobs."""
        m = made(data)
        if m is None:
            m = {}
            for j in reversed(await ctx.service.jobs.list(limit=1000)):
                if j.get("kind") != "viz.add" or j.get("status") != "done":
                    continue
                try:
                    r = json.loads(j["result"]) if isinstance(j.get("result"), str) else (j.get("result") or {})
                    prm = json.loads(j["params"]) if isinstance(j.get("params"), str) else (j.get("params") or {})
                except ValueError:
                    continue
                if r.get("ok") and r.get("id"):
                    m[r["id"]] = {"ts": j.get("finished_at") or j.get("created_at"), "session": prm.get("session")}
            data.mkdir(parents=True, exist_ok=True)
            (data / MADE).write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        have = {s["id"]: s for s in scenarios(data)}
        return [{**have[k], "made": v.get("ts"), "session": v.get("session")}
                for k, v in sorted(m.items(), key=lambda kv: -(kv[1].get("ts") or 0)) if k in have]

    @ctx.rpc("scenarios")            # the IDE window part (ui.js) lists them for its picker
    async def rpc_scenarios(args, call):
        return {"configured": ok, "viewer": str(viewer), "data": str(data), "scenarios": await mine() if ok else []}

    if not (viewer / "tools" / "add.py").exists():
        ctx.log.info("exec-visualizer not found at %s; visualizer tools are off", viewer)
        return

    def python() -> str:
        if ctx.config.get("python"):
            return ctx.config["python"]
        return sys.executable

    async def run(args, stdin: dict | None = None, timeout: float = 120):
        code, out, err = await ctx.run(args, timeout=timeout, cwd=str(viewer),
                                       input=json.dumps(stdin, ensure_ascii=False).encode() if stdin is not None else None,
                                       env={"PYTHONIOENCODING": "utf-8", "EXECVIZ_DATA": str(data)})
        try:
            res = json.loads(out)
        except ValueError:
            res = {"stdout": out[-4000:]}
        if isinstance(res, dict):
            res.setdefault("exit", code)
            if err.strip() and code:
                res["stderr"] = err[-4000:]
        return res

    @ctx.tool("viz_dsl", "How to make a visualization: the agent guide (which scenario for which request: a bug, the correct "
                         "run, a change of code) and the execviz scenario format. Read it before writing a scenario",
              {"part": {"type": "string", "enum": ["dsl", "guide", "both"]}}, local=True)
    async def viz_dsl(args, call):
        part = args.get("part", "both")
        out = []
        guide = viewer / "AGENTS.md" if (viewer / "AGENTS.md").exists() else viewer.parent / "AGENTS.md"
        if part in ("guide", "both") and guide.exists():
            out.append(guide.read_text(encoding="utf-8"))
        if part in ("dsl", "both"):
            out.append((viewer / "DSL.md").read_text(encoding="utf-8"))
        return "\n\n---\n\n".join(out)

    @ctx.tool("viz_source", "The code a diff scenario walks through: resolves a \"source\" and lists the changed files with "
                            "their changed blocks (line ranges before / after, the method). Modes: worktree (everything not "
                            "committed), staged (what is about to be committed), commit (one commit), commits (two commits as "
                            "they are), branches (what head adds to base: from their merge base), patch (a patch file over the "
                            "repo at a commit), files (a folder + a patch), pr. Use it to write the steps' \"code\" refs",
              {"source": {"type": "object", "description": 'e.g. {"mode": "commit", "repo": "E:/r", "commit": "abc123"}; '
                                                           '{"mode": "branches", "repo": ..., "base": "main", "head": "feature"}; '
                                                           '{"mode": "patch", "repo": ..., "patch": "E:/x.diff", "base": "HEAD"}'}},
              required=["source"], local=True)
    async def viz_source(args, call):
        return await run([ctx.config["node"], "tools/diffsrc.js", "-", "--json"], {"source": args["source"]}, 120)

    @ctx.tool("viz_validate", "Validate a scenario (execviz/1 JSON) without saving it", {"scenario": {"type": "object"}},
              required=["scenario"], local=True)
    async def viz_validate(args, call):
        return await run([ctx.config["node"], "tools/validate.js"], args["scenario"], 60)

    @ctx.job("viz.add", lane="visualizer", description="validate, save and voice an execviz scenario")
    async def add_job(job):
        p = job.params
        env = {"scenario": p["scenario"], "voice": p.get("voice", True), "overwrite": p.get("overwrite", False)}
        if p.get("speaker"):
            env["speaker"] = p["speaker"]
        await job.stage("tools/add.py started", {"voice": env["voice"]})
        res = await run([python(), "tools/add.py", "-"], env, ctx.config["add_timeout"])
        if res.get("ok") and res.get("id"):
            await mine()                                        # the list exists before this one joins it
            remember(data, res["id"], p.get("session"), time.time())
        if res.get("ok") and p.get("open", True):          # the schema's default: shown as soon as it is made
            await ctx.emit("viz.open", {"id": res.get("id"), "viewer": str(viewer), "host": ctx.service.instance_id},
                           session_id=p.get("session"))
            await ctx.ui.emit("open", {"id": res.get("id"), "play": p.get("play", True)})
        return res

    @ctx.tool("viz_add", "Save a scenario and show it: validates, writes it to the user's visualizations (scenarios/<id>.json "
                         "in nspace's data folder; a diff scenario also gets its code, <id>.src.js), makes the voice-over "
                         "(voice=false to skip) and opens it in the IDE, playing (open=false not to; play=false: opened, paused). After it is shown, do not explain the scenario in the chat (its steps, what it shows): the player tells it with its voice-over. Answer in one short line that it is playing. A bug and its correct run: one "
                         "scenario with an alternative (kind bug, the fix as kind normal), or two scenarios. \"title\" is required: a "
                         "short human name, the one the user finds it by in the chat and its Files list. A scenario about code: "
                         "\"source\": {\"root\"}, each step's \"code\", and a \"transition\" on every step but the last "
                         "(the call that leads to the next step: the IDE blinks it and walks to the next place). Runs as a job; "
                         "waits up to wait_seconds for the result",
              {"scenario": {"type": "object"}, "voice": {"type": "boolean", "default": True},
               "overwrite": {"type": "boolean"}, "open": {"type": "boolean", "default": True}, "play": {"type": "boolean", "default": True},
               "wait_seconds": {"type": "number", "default": 60}}, required=["scenario"], local=True)
    async def viz_add(args, call):
        job = await ctx.service.jobs.submit("viz.add", {**{k: v for k, v in args.items() if k != "wait_seconds"},
                                                         "session": call.session_id}, owner=call.session_id or "agent")
        done = await ctx.service.jobs.wait(job["id"], float(args.get("wait_seconds", 60)))
        if done and done["status"] in ("done", "failed"):
            return {"job": job["id"], "status": done["status"], "result": done.get("result"), "error": done.get("error")}
        return {"job": job["id"], "status": "running", "hint": "the voice-over takes a while; check job_status"}

    @ctx.tool("viz_list", "The user's visualizations (scenarios saved with viz_add), the newest first", {}, local=True)
    async def viz_list(args, call):
        return await mine()

    @ctx.tool("viz_open", "Show a saved scenario to the user: the IDE plays it in its Visualization window; the code of a diff "
                          "scenario's steps opens in the editor's diff tabs. step: start at this step; play=false: opened, paused. After it is shown, do not explain the scenario in the chat (its steps, what it shows): the player tells it with its voice-over. Answer in one short line that it is playing.",
              {"id": {"type": "string"}, "step": {"type": "integer"}, "play": {"type": "boolean", "default": True},
               "alternative": {"type": "string", "description": "a scenario with alternatives: which run to show (e.g. the fix, "
                                                                "or \"after\" of a diff); default: the baseline"}},
              required=["id"], local=True)
    async def viz_open(args, call):
        await ctx.emit("viz.open", {"id": args["id"], "step": args.get("step"), "viewer": str(viewer),
                                    "host": ctx.service.instance_id,
                                    "url": f"/api/p/visualizer/viewer/index.html?scenario={args['id']}"},
                       session_id=call.session_id)
        await ctx.ui.emit("open", {"id": args["id"], "step": args.get("step"), "alternative": args.get("alternative"),
                                   "play": args.get("play", True)})
        return "sent to the frontends"

    @ctx.tool("viz_export_svg", "Export a scenario as an animated SVG to attach to a ticket", {"id": {"type": "string"}},
              required=["id"], local=True)
    async def viz_export_svg(args, call):
        res = await run([ctx.config["node"], "tools/export-svg.js", args["id"]], None, 120)
        res["dir"] = str(data / "export")
        return res

    @ctx.route("GET", "data/*")
    async def data_files(req):
        rel = req.match_info["tail"][len("data/"):]
        p = (data / rel).resolve()
        if data.resolve() not in p.parents or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                            "Cache-Control": "no-cache"})

    @ctx.route("GET", "viewer/*")
    async def files(req):
        rel = req.match_info["tail"][len("viewer/"):] or "index.html"
        p = (viewer / rel).resolve()
        if viewer.resolve() not in p.parents or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                            "Cache-Control": "no-cache"})
