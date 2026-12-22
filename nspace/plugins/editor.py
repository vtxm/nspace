"""The agent drives the user's editor: open a file at a place, scroll, select, highlight with a note, and walk the
user through code step by step, speaking each step only after the editor shows it.

Protocol (any frontend can implement it; the VS Code extension does): the frontend registers with
`commands: ["editor.state", "editor.show", "editor.clear"]`, listens to the event `frontend.command`
({frontend, id, command, args}) and answers POST /api/frontends/<id>/result {id, ok, result | error}.
A tool returns only after the frontend has done the command, so calls are naturally sequential.

    editor.state  {}                       -> {file, abs_path, language, line, col, selection: {..., text},
                                               visible: [first, last], workspace_folders, open_files}
    editor.show   {file, line, end_line?, col?, end_col?, symbol?, select?, highlight?, message?, kind?, id?,
                   duration_s?, clear?}    -> {file, line, end_line}   (open + scroll to center + select/highlight)
    editor.clear  {id?}                    -> {cleared}

Positions: line 1-based, col 1-based (UTF-16), as everywhere in nspace. `file` absolute or relative to a workspace
folder of the frontend; `symbol` ("Child.run") is resolved through the code index when the file is not given.

The target frontend: the `frontend` argument, else the one the session's user last wrote or spoke from, else the
focused editor window.
"""
from __future__ import annotations

import asyncio
import os

NAME = "editor"
DESCRIPTION = "agent tools that drive the user's editor (open, scroll, select, highlight, guided walkthroughs)"
MODES = ("full",)

RANGE = {"file": {"type": "string", "description": "absolute, or relative to the workspace"},
         "line": {"type": "integer", "description": "1-based"}, "end_line": {"type": "integer"},
         "col": {"type": "integer"}, "end_col": {"type": "integer"},
         "text": {"type": "string", "description": "the text to select, found from `line` on (may span lines); "
                                                   "it is selected as a hand would, first character to last"},
         "symbol": {"type": "string", "description": "e.g. Child.run: a declaration to show instead of file/line"},
         "frontend": {"type": "string"}}


SAY_MAX = 300          # a step's words: 30-40 words


def setup(ctx):
    s = ctx.service

    def target(call, args, command="editor.show") -> str:
        fe = s.pick_frontend(call.session_id, args.get("frontend"), command)
        if not fe:
            raise RuntimeError("no editor is connected (open VS Code with the nspace extension)")
        return fe["id"]

    async def resolve(args: dict) -> dict:
        """file/line from `symbol` through the code index (the frontend resolves it itself otherwise)."""
        out = {k: v for k, v in args.items() if v is not None and k != "frontend"}
        sym = out.get("symbol")
        if not sym or out.get("file") or s.code is None:
            return out
        name = sym.replace("#", ".").split(".")[-1].split("(")[0]
        for ws in list(s.code.workspaces.values()):
            rows = await ws.repo.symbols(ws.wt, name, exact=True, limit=50)
            rows = [r for r in rows if (r.get("qualified") or "").endswith(sym.replace("#", "."))] or rows
            if rows:
                r = rows[0]
                out.update(file=os.path.join(ws.root, r["path"]), line=r["line"], col=r["col"],
                           end_line=out.get("end_line") or r.get("end") or r["line"])
                out.pop("symbol", None)
                return out
        return out

    async def show(call, args, **flags) -> dict:
        fe = target(call, args)
        res = await s.frontend_call(fe, "editor.show", {**await resolve(args), **flags})
        return {"frontend": fe, **(res or {})}

    @ctx.tool("editor_state", "What the user sees in the editor now: file, cursor, selection (with its text), visible "
                              "lines, open files", {"frontend": {"type": "string"}})
    async def editor_state(args, call):
        fe = target(call, args, "editor.state")
        return {"frontend": fe, **(await s.frontend_call(fe, "editor.state", {}) or {})}

    @ctx.tool("editor_open", "Open a file in the user's editor and scroll to a line (or to a symbol's declaration)",
              RANGE)
    async def editor_open(args, call):
        return await show(call, args)

    @ctx.tool("editor_select", "Select a range in the user's editor (opens and scrolls to it)", RANGE)
    async def editor_select(args, call):
        return await show(call, args, select=True)

    @ctx.tool("editor_highlight", "Highlight lines in the user's editor with an optional note next to them "
                                  "(kind: focus | info | warning; duration_s: remove after; id: to clear it later)",
              {**RANGE, "message": {"type": "string"}, "kind": {"type": "string", "enum": ["focus", "info", "warning"]},
               "duration_s": {"type": "number"}, "id": {"type": "string"}})
    async def editor_highlight(args, call):
        return await show(call, args, highlight=True)

    @ctx.tool("editor_clear", "Remove highlights (all, or the one with this id)", {"id": {"type": "string"},
                                                                                  "frontend": {"type": "string"}})
    async def editor_clear(args, call):
        fe = target(call, args, "editor.clear")
        return await s.frontend_call(fe, "editor.clear", {"id": args.get("id")})

    walks = {"stop": 0}

    async def say_and_wait(text: str, call) -> str:
        if "speak" not in s.tools.tools:
            return "no speech"
        res = await s.tool_call("speak", {"text": text}, call)
        if isinstance(res, dict) and res.get("job"):
            job = await s.jobs.wait(res["job"], timeout=180)          # finishes when the voice has finished
            return (job or {}).get("status", "unknown")
        await asyncio.sleep(min(30, 0.07 * len(text) + 0.5))         # spoken elsewhere (collector): estimate
        return "sent"

    @ctx.tool("editor_show", "Answer by showing: a walk through the code in steps. For each step the editor opens the "
                             "place, slides to it, lights it with the note, selects the text you name (as a hand would) "
                             "and rings the parts of the open visualization you name (viz.ids: its actor / object ids); "
                             "then the step's `say` is spoken (when speech is on) and the next step starts after the "
                             "voice ends. `say`: 30-40 words, plain spoken text. The chat shows the walk as a list, "
                             "each step with a button that shows its place again. Use it instead of a long spoken answer.",
              {"steps": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object", "properties": {
                  **RANGE, "say": {"type": "string", "maxLength": SAY_MAX,
                                   "description": "30-40 words, spoken after the place is shown; also the note"},
                  "viz": {"type": "object", "description": "point at the open visualization: rings around these parts",
                          "properties": {"ids": {"type": "array", "items": {"type": "string"},
                                                 "description": "actor / object ids of the scenario"},
                                         "step": {"type": "integer", "description": "go to this step of it first"}}},
                  "select": {"type": "boolean", "description": "select the range (or `text`) as a hand with the "
                                                               "mouse would: from its first character to its last "
                                                               "in 350 ms"},
                  "highlight": {"type": "boolean", "default": True},
                  "pause_s": {"type": "number"}}}},
               "speak": {"type": "boolean", "default": True}, "keep": {"type": "boolean",
                                                                         "description": "keep every step highlighted"},
               "frontend": {"type": "string"}}, required=["steps"])
    async def editor_show(args, call):
        long = [i + 1 for i, st in enumerate(args["steps"]) if len(st.get("say") or "") > SAY_MAX]
        if long:
            raise ValueError(f"steps {long}: `say` is over {SAY_MAX} characters - keep each to 30-40 words, or split it "
                             "into more steps")
        fe = target(call, args)
        done = []
        gen = walks["stop"]                       # editor_show_stop (or a new walk from the chat) ends this one
        for i, step in enumerate(args["steps"]):
            if walks["stop"] != gen:
                return {"frontend": fe, "steps": done, "stopped": True}
            st = await resolve({**step, "frontend": None})
            res = await s.frontend_call(fe, "editor.show", {
                **st, "select": bool(step.get("select")), "highlight": step.get("highlight", True) and bool(st.get("file") or st.get("line")),
                "message": step.get("message") or step.get("say"), "kind": "focus",
                "id": f"walk-{i}" if args.get("keep") else "walk", "clear": None if args.get("keep") else "walk"})
            voice = None
            if step.get("say") and args.get("speak", True):
                voice = await say_and_wait(step["say"], call)
            if step.get("pause_s"):
                await asyncio.sleep(min(float(step["pause_s"]), 30))
            done.append({"step": i + 1, **(res or {}), **({"voice": voice} if voice else {})})
        return {"frontend": fe, "steps": done}

    @ctx.tool("editor_show_stop", "Stop a walk through the code being shown (editor_show) and its voice: the chat's "
                                  "Stop, or a walk played again from it", {})
    async def editor_show_stop(args, call):
        walks["stop"] += 1
        if "speech_stop" in s.tools.tools:
            await s.tool_call("speech_stop", {}, call)
        return "stopped"
