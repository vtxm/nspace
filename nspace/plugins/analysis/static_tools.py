"""Static scenarios: the agent's tools around nspace.analysis.static - semantics sets (read, write, check), the
analysis of chosen modules and files into a scenario document (nspace.exec/1, a job), its steps with their code,
the agent's words for them, and the visualization (execviz, voiced) made from it deterministically.

Documents: <nspace data>/analysis/<project>/exec/<id>.json, the agent's words next to them (<id>.notes.json).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

from nspace.analysis.semsets import SCHEMA, check, get as semsets
from nspace.analysis.static.ir import Program
from nspace.analysis.static.scenario import _call_on, analyze, check_notes, describe_request, to_execviz

GUIDE = Path(__file__).resolve().parents[2] / "analysis" / "static" / "GUIDE.md"
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def setup_static(ctx, an, root_of, ROOT):
    s = ctx.service
    ss = semsets(s)
    programs: dict[str, Program] = {}

    def exec_dir(root: str) -> Path:
        d = ss.user_dir(root).parent / "exec"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def load_doc(root: str, sid: str) -> dict:
        f = exec_dir(root) / f"{sid}.json"
        if not f.is_file():
            have = sorted(x.stem for x in exec_dir(root).glob("*.json") if not x.stem.endswith(".notes"))
            raise LookupError(f"no static scenario {sid!r} (scenarios: {', '.join(have) or 'none'})")
        return json.loads(f.read_text(encoding="utf-8"))

    def load_notes(root: str, sid: str) -> dict:
        f = exec_dir(root) / f"{sid}.notes.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}

    def summary(doc: dict, path: Path | None = None) -> dict:
        V = {v["id"]: v for v in doc["vertices"]}
        kinds: dict[str, int] = {}
        for x in doc["incomplete"]:
            kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
        out = {"id": doc["id"], "title": doc.get("title"), "stats": doc["stats"],
               "run": [{"step": i + 1, "id": vid, "kind": V[vid]["kind"],
                        "at": [f"{a['file']}:{a['line']} {a['method']}" for a in V[vid]["instances"][:2]]}
                       for i, vid in enumerate(doc["run"])],
               "edges": [f"{e['from']} {'->' if e['kind'] == 'must' else '~>'} {e['to']}" for e in doc["edges"]],
               "never": [v["id"] for v in doc["vertices"] if v.get("never")],
               "incomplete": {"counts": kinds, "first": doc["incomplete"][:25]}}
        if path:
            out["file"] = str(path)
        return out

    # ------------------------------------------------------------------ semantics sets
    @ctx.tool("static_guide", "How to build a scenario of execution by static analysis: the semantics sets (their JSON "
                              "schema), the analysis, the steps, annotating them and showing them. Read it first",
              {"part": {"type": "string", "enum": ["guide", "schema", "both"]}}, local=True)
    async def static_guide(args, call):
        part = args.get("part", "both")
        out = []
        if part in ("guide", "both"):
            out.append(GUIDE.read_text(encoding="utf-8"))
        if part in ("schema", "both"):
            out.append("## The schema of a semantics set (nspace.semantics/1)\n\n```json\n" + json.dumps(SCHEMA, indent=1) + "\n```")
        return "\n\n".join(out)

    @ctx.tool("static_sets", "The semantics sets of a project: packs of language plugins (java.concurrent ...) and the "
                             "project's named sets (shared in the repository, the user's own), with their errors",
              {**ROOT}, local=True)
    async def static_sets(args, call):
        root = await root_of(args, call)
        return {"root": root, "sets": ss.list(root), "dirs": {w: str(d) for w, d in ss.dirs(root)}}

    @ctx.tool("static_set_get", "A semantics set: as written (resolved=false) or merged with what it extends (resolved=true)",
              {"name": {"type": "string"}, "resolved": {"type": "boolean"}, **ROOT}, required=["name"], local=True)
    async def static_set_get(args, call):
        root = await root_of(args, call)
        return ss.resolve(root, args["name"]) if args.get("resolved") else ss.get(root, args["name"])

    @ctx.tool("static_set_put", "Write a semantics set (nspace.semantics/1; validated, nothing is written on an error). "
                                "where: user (nspace's data of the project, default) or repo (<project>/.nspace/semantics, only when the user wants it committed)",
              {"set": {"type": "object"}, "where": {"type": "string", "enum": ["user", "repo"]}, **ROOT},
              required=["set"], local=True)
    async def static_set_put(args, call):
        root = await root_of(args, call)
        f = ss.put(root, args["set"], args.get("where", "user"))
        return {"written": str(f), "project": root, "resolved_sources": ss.resolve(root, args["set"]["name"]).get("sources", [])}

    @ctx.tool("static_set_check", "Validate a semantics set without writing it", {"set": {"type": "object"}}, required=["set"],
              local=True)
    async def static_set_check(args, call):
        errs = check({"schema": "nspace.semantics/1", **args["set"]})
        return {"ok": not errs, "errors": errs}

    @ctx.tool("static_set_delete", "Delete a semantics set of the project", {"name": {"type": "string"},
              "where": {"type": "string", "enum": ["user", "repo"]}, **ROOT}, required=["name"], local=True)
    async def static_set_delete(args, call):
        root = await root_of(args, call)
        return {"deleted": ss.delete(root, args["name"], args.get("where", "user"))}

    # ------------------------------------------------------------------ the analysis
    async def program(root: str, language: str, modules: list[str], progress) -> tuple[Program, dict]:
        cands = [a for a in an.analyzers.values() if a.extract_ir and (not language or a.language == language)]
        if not cands:
            raise LookupError(f"no analyzer that reads the whole code for {language or 'any language'}")
        a = cands[0]
        info = await a.extract_ir(root, {"modules": modules}, exec_dir(root).parent, progress)
        p = programs.get(info["ir"])
        if p is None:
            progress("loading the code")
            p = await asyncio.to_thread(Program.load, info["ir"])
            programs.clear()
            programs[info["ir"]] = p
        return p, {**info, "language": a.language}

    @ctx.job("static.analyze", lane="analysis", description="a scenario of execution from static analysis")
    async def analyze_job(job):
        p = job.params
        root = p["root"]
        sid = p["id"]
        loop = asyncio.get_running_loop()

        def progress(m):           # from the event loop or from a worker thread
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(job.stage(m)))
        await job.stage("reading the code", {"modules": p.get("modules"), "set": p["set"]})
        prog, info = await program(root, p.get("language", ""), p.get("modules") or [], progress)
        await job.stage(f"analyzing {len(prog.methods)} methods", {"cached": info["cached"]})
        sem = ss.resolve(root, p["set"])
        st = an.state(root)
        req = {**{k: p.get(k) for k in ("set", "modules", "files", "entries", "protocol", "start", "target", "title")},
               "id": sid, "language": info["language"]}
        doc = await asyncio.to_thread(analyze, prog, sem, req, lambda rel: an.locate(st, rel), lambda m: None)
        f = exec_dir(root) / f"{sid}.json"
        f.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        await ctx.ui.emit("static", {"id": sid, "root": root})
        return summary(doc, f)

    @ctx.tool("static_analyze", "Build a scenario of execution by static analysis: the analyzer of the language reads the "
                                "code of the given modules (the other modules give the class hierarchy only), the semantics "
                                "set says what calls mean, and the engine derives the steps (key points, messages, commands) "
                                "and their order. files / entries: where it starts (default: every method of the modules); "
                                "protocol: which steps (a protocol of the set); start / target: globs over step ids to keep "
                                "what lies between. Saves the document as <id>; then static_steps, static_annotate, "
                                "static_show. Runs as a job; waits up to wait_seconds",
              {"id": {"type": "string", "description": "a short id: letters, digits, . _ -"},
               "title": {"type": "string", "description": "a short human name of the scenario"},
               "set": {"type": "string", "description": "the semantics set"},
               "modules": {"type": "array", "items": {"type": "string"}, "description": "modules (folder names or paths)"},
               "files": {"type": "array", "items": {"type": "string"}},
               "entries": {"type": "array", "items": {"type": "string"}, "description": "methods: Class.method with as much of the package as you like (LeaseUpdater$Updater.run, org.x.LeaseUpdater$Updater.run, Outer.Inner.run), or ids 'org/x/A.m(desc)'"},
               "protocol": {"type": "string"}, "start": {"type": "array", "items": {"type": "string"}},
               "target": {"type": "array", "items": {"type": "string"}}, "language": {"type": "string"},
               "wait_seconds": {"type": "number", "default": 300}, **ROOT},
              required=["id", "set", "title"], local=True)
    async def static_analyze(args, call):
        root = await root_of(args, call)
        if not ID_RE.match(args["id"]):
            raise ValueError("id: letters, digits, . _ - (up to 80)")
        ss.resolve(root, args["set"])          # a broken set fails here, before the job
        params = {k: v for k, v in args.items() if k not in ("wait_seconds", "root")}
        job = await s.jobs.submit("static.analyze", {**params, "root": root, "session": sid_of(call)},
                                  owner=sid_of(call) or "agent")
        done = await s.jobs.wait(job["id"], float(args.get("wait_seconds", 300)))
        if done and done["status"] in ("done", "failed"):
            return {"job": job["id"], "status": done["status"], "result": done.get("result"), "error": done.get("error")}
        return {"job": job["id"], "status": "running", "hint": "a large module takes a while; check job_status"}

    @ctx.tool("static_scenarios", "The static scenarios of a project (made with static_analyze)", {**ROOT}, local=True)
    async def static_scenarios(args, call):
        root = await root_of(args, call)
        out = []
        for f in sorted(exec_dir(root).glob("*.json")):
            if f.stem.endswith(".notes"):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append({"id": d["id"], "title": d.get("title"), "steps": len(d["run"]), "made": d.get("made"),
                            "request": d.get("request")})
            except (OSError, ValueError, KeyError):
                continue
        return out

    @ctx.tool("static_get", "A static scenario's whole document (nspace.exec/1): vertices with their places in the code "
                            "and preconditions, must / may edges, guards, the run, what the analysis could not follow",
              {"id": {"type": "string"}, **ROOT}, required=["id"], local=True)
    async def static_get(args, call):
        return load_doc(await root_of(args, call), args["id"])

    @ctx.tool("static_steps", "The steps of a static scenario with the code they point at (a few lines around each place), "
                              "their preconditions and the agent's words so far: what you need to annotate them",
              {"id": {"type": "string"}, "context_lines": {"type": "integer", "default": 2}, **ROOT}, required=["id"], local=True)
    async def static_steps(args, call):
        root = await root_of(args, call)
        doc = load_doc(root, args["id"])
        notes = load_notes(root, args["id"])
        n = int(args.get("context_lines", 2))
        V = {v["id"]: v for v in doc["vertices"]}
        preds = {}
        for e in doc["edges"]:
            preds.setdefault(e["to"], []).append(f"{e['from']} ({e['kind']})")
        steps = []
        for i, vid in enumerate(doc["run"]):
            v = V[vid]
            code = []
            for a in v["instances"][:3]:
                code.append({"at": f"{a['file']}:{a['line']}", "method": a["method"], "context": a.get("context"),
                             "lines": _lines(root, a["file"], a["line"], n)})
            note = (notes.get("steps") or {}).get(vid) or {}
            a0 = v["instances"][0] if v["instances"] else None
            guess = _call_on(root, a0["file"], a0["line"]) if a0 and i + 1 < len(doc["run"]) else None
            steps.append({"step": i + 1, "id": vid, "kind": v["kind"], "after": preds.get(vid, []),
                          "precondition": v.get("precondition"), "code": code, "text": note.get("text"),
                          # how the player walks the code to the next step: the agent's, else a guess (the first call
                          # on the step's line) to check against the code above
                          **({"transition": note["transition"]} if note.get("transition") else
                             {"transition_guess": {"file": a0["file"], "line": a0["line"], "text": guess}} if guess else {}),
                          **({"select": note["select"]} if note.get("select") else {})})
        return {"id": doc["id"], "title": notes.get("title") or doc.get("title"), "steps": steps,
                "note": "static_annotate sets the words of these steps and how the code is walked (per step: "
                        "transition - the call that leads to the next step; select - text to select); the steps "
                        "themselves and their order are the analysis'"}

    @ctx.tool("static_annotate", "The agent's words for a static scenario: title, summary, initial (the intro: '<actor> — "
                                 "<role>; ...'), and per step id {\"text\"} (what the narrator says), and how the IDE "
                                 "walks the code: {\"transition\": {\"line\", \"text\", \"file\"?}} - the call on the "
                                 "step's code that leads to the next step (it blinks, then the editor goes on; add it to "
                                 "every step but the last: static_steps shows a guess to check), {\"select\": {\"line\", "
                                 "\"text\"?, \"end_line\"?}} - text selected on the step. The steps and their order stay "
                                 "the analysis'. Unknown step ids are an error. merge=true (default) keeps what is not given",
              {"id": {"type": "string"}, "notes": {"type": "object"}, "merge": {"type": "boolean", "default": True}, **ROOT},
              required=["id", "notes"], local=True)
    async def static_annotate(args, call):
        root = await root_of(args, call)
        doc = load_doc(root, args["id"])
        notes = args["notes"]
        if args.get("merge", True):
            old = load_notes(root, args["id"])
            # per step too: transitions added later keep the step's words, and the other way round
            steps = dict(old.get("steps") or {})
            for vid, x in (notes.get("steps") or {}).items():
                steps[vid] = {**(steps.get(vid) or {}), **x} if isinstance(x, dict) else x
            notes = {**old, **notes, "steps": steps}
        errs = check_notes(doc, notes)
        if errs:
            raise ValueError("; ".join(errs))
        (exec_dir(root) / f"{args['id']}.notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": True, "annotated": sorted((notes.get("steps") or {})), "not_annotated":
                [v for v in doc["run"] if v not in (notes.get("steps") or {})]}

    @ctx.tool("static_show", "Show a static scenario: converts it into a visualization (the steps and their order exactly as "
                             "the analysis found them, the words from static_annotate), voices it and opens it in the IDE; "
                             "the code of each step opens in the editor as the player goes. After it is shown, do not explain the scenario in the chat (its steps, what it shows): the player tells it with its voice-over. Answer in one short line that it is playing.",
              {"id": {"type": "string"}, "voice": {"type": "boolean", "default": True}, "open": {"type": "boolean", "default": True},
               "lang": {"type": "string", "enum": ["ru", "en"], "default": "ru"}, "wait_seconds": {"type": "number", "default": 120},
               **ROOT}, required=["id"], local=True)
    async def static_show(args, call):
        root = await root_of(args, call)
        doc = load_doc(root, args["id"])
        # each step names its code and the call that leads on: the player walks the code in the editor as it goes
        sc, _ = to_execviz(doc, load_notes(root, args["id"]), args.get("lang", "ru"), root=root)
        job = await s.jobs.submit("viz.add", {"scenario": sc, "voice": args.get("voice", True), "overwrite": True,
                                              "open": args.get("open", True), "session": sid_of(call)},
                                  owner=sid_of(call) or "agent")
        done = await s.jobs.wait(job["id"], float(args.get("wait_seconds", 120)))
        if done and done["status"] in ("done", "failed"):
            return {"job": job["id"], "status": done["status"], "result": done.get("result"), "error": done.get("error"),
                    "steps": len(sc["steps"])}
        return {"job": job["id"], "status": "running", "hint": "the voice-over takes a while; check job_status"}

    @ctx.rpc("static_describe")
    async def static_describe(args, call):
        """For the chat: a static analysis call in a few lines (what went in) and its result, by its arguments."""
        a = args.get("args") or {}
        out = {"lines": describe_request(a), "id": a.get("id"), "title": a.get("title")}
        try:
            root = await root_of({"root": args.get("root")} if args.get("root") else {}, call)
            doc = load_doc(root, a["id"]) if a.get("id") else None
        except (LookupError, ValueError, KeyError):
            doc = None
        if doc:
            V = {v["id"]: v for v in doc["vertices"]}
            out["result"] = {"stats": doc["stats"], "run": [{"id": vid, "kind": V[vid]["kind"],
                                                             "at": (V[vid]["instances"] or [{}])[0]} for vid in doc["run"]],
                             "incomplete": len(doc["incomplete"]), "semantics": doc.get("semantics")}
        return out


def sid_of(call) -> str | None:
    return getattr(call, "session_id", None)


def _lines(root: str, rel: str, line: int | None, n: int) -> list[str]:
    if not line:
        return []
    p = Path(rel) if os.path.isabs(rel) else Path(root) / rel
    try:
        text = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    a, z = max(1, line - n), min(len(text), line + n)
    return [f"{i}{'>' if i == line else ' '} {text[i - 1]}" for i in range(a, z + 1)]
