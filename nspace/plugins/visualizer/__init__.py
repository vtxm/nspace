"""Visualizations with exec-visualizer (execviz): MCP tools that let the agent write a scenario, validate it,
add it (with a voice-over), and open it in a frontend (the VS Code extension shows the player in a tab).

Config: [plugins.visualizer] viewer = "E:/projects/exec-visualizer/viewer" (the folder with DSL.md and tools/),
python = interpreter for tools/add.py (default: viewer/.venv, else this one), node = "node".
The viewer's files are served at /api/p/visualizer/viewer/... so a web frontend can embed the player.

The IDE window part (ui.js) is a system plugin: the Visualization view (the player in an iframe) and the command
"Show Visualization" (Ctrl+Shift+V); the player's steps show their code in the editor.
"""
from __future__ import annotations

import json
import mimetypes
import os
import sys
from pathlib import Path

from aiohttp import web

NAME = "visualizer"
DESCRIPTION = "exec-visualizer scenarios: DSL, validate, add with voice, open in a frontend"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "viewer": "E:/projects/exec-visualizer/viewer", "python": "", "node": "node",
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


def setup(ctx):
    viewer = ctx.path(ctx.config["viewer"])
    ok = (viewer / "index.html").exists()

    @ctx.rpc("scenarios")            # the IDE window part (ui.js) lists them for its picker
    async def rpc_scenarios(args, call):
        return {"configured": ok, "viewer": str(viewer), "scenarios": scenarios(viewer) if ok else []}

    if not (viewer / "tools" / "add.py").exists():
        ctx.log.info("exec-visualizer not found at %s; visualizer tools are off", viewer)
        return

    def python() -> str:
        if ctx.config.get("python"):
            return ctx.config["python"]
        for p in (viewer / ".venv" / "Scripts" / "python.exe", viewer / ".venv" / "bin" / "python"):
            if p.exists():
                return str(p)
        return sys.executable

    async def run(args, stdin: dict | None = None, timeout: float = 120):
        code, out, err = await ctx.run(args, timeout=timeout, cwd=str(viewer),
                                       input=json.dumps(stdin, ensure_ascii=False).encode() if stdin is not None else None,
                                       env={"PYTHONIOENCODING": "utf-8"})
        try:
            res = json.loads(out)
        except ValueError:
            res = {"stdout": out[-4000:]}
        if isinstance(res, dict):
            res.setdefault("exit", code)
            if err.strip() and code:
                res["stderr"] = err[-4000:]
        return res

    @ctx.tool("viz_dsl", "The execviz scenario format (DSL.md) and the agent guide (AGENTS.md of exec-visualizer). "
                         "Read it before writing a scenario", {"part": {"type": "string", "enum": ["dsl", "guide", "both"]}},
              local=True)
    async def viz_dsl(args, call):
        part = args.get("part", "both")
        out = []
        if part in ("guide", "both") and (viewer.parent / "AGENTS.md").exists():
            out.append((viewer.parent / "AGENTS.md").read_text(encoding="utf-8"))
        if part in ("dsl", "both"):
            out.append((viewer / "DSL.md").read_text(encoding="utf-8"))
        return "\n\n---\n\n".join(out)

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
        if res.get("ok") and p.get("open"):
            await ctx.emit("viz.open", {"id": res.get("id"), "viewer": str(viewer), "host": ctx.service.instance_id},
                           session_id=p.get("session"))
            await ctx.ui.emit("open", {"id": res.get("id")})
        return res

    @ctx.tool("viz_add", "Save a scenario: validates, writes viewer/scenarios/<id>.json, rebuilds the bundle and makes the "
                         "voice-over (voice=false to skip). Runs as a job; waits up to wait_seconds for the result",
              {"scenario": {"type": "object"}, "voice": {"type": "boolean", "default": True},
               "overwrite": {"type": "boolean"}, "open": {"type": "boolean", "default": True},
               "wait_seconds": {"type": "number", "default": 60}}, required=["scenario"], local=True)
    async def viz_add(args, call):
        job = await ctx.service.jobs.submit("viz.add", {**{k: v for k, v in args.items() if k != "wait_seconds"},
                                                         "session": call.session_id}, owner=call.session_id or "agent")
        done = await ctx.service.jobs.wait(job["id"], float(args.get("wait_seconds", 60)))
        if done and done["status"] in ("done", "failed"):
            return {"job": job["id"], "status": done["status"], "result": done.get("result"), "error": done.get("error")}
        return {"job": job["id"], "status": "running", "hint": "the voice-over takes a while; check job_status"}

    @ctx.tool("viz_list", "Scenarios available in the viewer", {}, local=True)
    async def viz_list(args, call):
        return scenarios(viewer)

    @ctx.tool("viz_open", "Show a scenario to the user: frontends open the player (VS Code: a tab beside the editor)",
              {"id": {"type": "string"}, "step": {"type": "integer"}}, required=["id"], local=True)
    async def viz_open(args, call):
        await ctx.emit("viz.open", {"id": args["id"], "step": args.get("step"), "viewer": str(viewer),
                                    "host": ctx.service.instance_id,
                                    "url": f"/api/p/visualizer/viewer/index.html?scenario={args['id']}"},
                       session_id=call.session_id)
        await ctx.ui.emit("open", {"id": args["id"], "step": args.get("step")})       # the IDE window part
        return "sent to the frontends"

    @ctx.tool("viz_export_svg", "Export a scenario as an animated SVG to attach to a ticket", {"id": {"type": "string"}},
              required=["id"], local=True)
    async def viz_export_svg(args, call):
        res = await run([ctx.config["node"], "tools/export-svg.js", args["id"]], None, 120)
        res["dir"] = str(viewer / "export")
        return res

    @ctx.route("GET", "viewer/*")
    async def files(req):
        rel = req.match_info["tail"][len("viewer/"):] or "index.html"
        p = (viewer / rel).resolve()
        if viewer.resolve() not in p.parents or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": mimetypes.guess_type(p.name)[0] or "application/octet-stream"})
