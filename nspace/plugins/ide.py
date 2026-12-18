"""The agent (and skills) drive the nspace IDE and its plugins: run any IDE command (built-in or a plugin's), show and
move windows, call a plugin's backend, read a plugin's errors, check that a plugin loads in the window.

The IDE registers as a frontend with the commands below; the service sends them with `frontend.command` and the window
answers (see nspace/plugins/editor.py for the protocol).

    ide.commands   {}                         -> [{id, title, keys, owner, menu}]
    ide.command    {id, args}                 -> what the command returned
    ide.views      {}                         -> [{id, title, owner, area, open}]
    ide.view       {id, action, area?}        -> {id, area, open}        action: show | hide | toggle | move
    ide.layout     {action, area?}            -> {left|right|bottom: {collapsed, empty, views, active}}
                                                  action: state | collapse | expand | toggle | hide_all
    ide.appearance {set?}                     -> {theme, editorFont, editorSize, lineHeight, uiFont, uiSize, themes}
    ide.plugin.load {name}                    -> {loaded, error, registered: {commands, views, ...}}
    ide.state      {}                         -> {project, file, line, col, layout, plugins}
"""
from __future__ import annotations

from pathlib import Path

NAME = "ide"
DESCRIPTION = "agent tools for the nspace IDE window and its plugins"
MODES = ("full", "collector")
DEFAULTS = {"where": "any"}
API = Path(__file__).resolve().parent.parent / "plugin_api.md"


def setup(ctx):
    s = ctx.service

    def window(args, call) -> str:
        fe = s.pick_frontend(call.session_id, args.get("frontend"), "ide.command")
        if not fe or "ide.command" not in (fe.get("commands") or []):
            raise RuntimeError("no nspace IDE window is connected (start it: nspace ide <folder>)")
        return fe["id"]

    FE = {"frontend": {"type": "string", "description": "a frontend id; default: the IDE window the user is in"}}

    @ctx.tool("ide_commands", "Every command of the nspace IDE window (built-in and from plugins) with its keys and "
                              "owner. Run one with ide_command", {"query": {"type": "string"}, **FE})
    async def ide_commands(args, call):
        rows = await s.frontend_call(window(args, call), "ide.commands", {})
        q = (args.get("query") or "").lower()
        return [r for r in rows if not q or q in f"{r.get('id')} {r.get('title')} {r.get('owner')}".lower()]

    @ctx.tool("ide_command", "Run a command in the nspace IDE window (e.g. 'goto-file', 'viz', a plugin's "
                             "'callgraph.show') and return its result", {"id": {"type": "string"}, "args": {"type": "object"}, **FE},
              required=["id"])
    async def ide_command(args, call):
        return await s.frontend_call(window(args, call), "ide.command", {"id": args["id"], "args": args.get("args") or {}},
                                     timeout=60)

    @ctx.tool("ide_views", "Windows (views) of the IDE: built-in and from plugins, where each one is and whether it is open",
              {**FE})
    async def ide_views(args, call):
        return await s.frontend_call(window(args, call), "ide.views", {})

    @ctx.tool("ide_view", "Show, hide or move an IDE window (view): area left | right | bottom | editor (the editor's bottom panel, under the code) | float",
              {"id": {"type": "string"}, "action": {"type": "string", "enum": ["show", "hide", "toggle", "move"]},
               "area": {"type": "string", "enum": ["left", "right", "bottom", "editor", "float"]}, **FE}, required=["id"])
    async def ide_view(args, call):
        return await s.frontend_call(window(args, call), "ide.view",
                                     {"id": args["id"], "action": args.get("action", "show"), "area": args.get("area")})

    @ctx.tool("ide_layout", "The IDE's panels (left, right, bottom, editor: under the editors): which are collapsed, which views each holds; "
                            "collapse or expand one, or hide them all (again: bring them back). A collapsed panel keeps its tabs",
              {"action": {"type": "string", "enum": ["state", "collapse", "expand", "toggle", "hide_all"]},
               "area": {"type": "string", "enum": ["left", "right", "bottom", "editor"]}, **FE})
    async def ide_layout(args, call):
        a = args.get("action") or "state"
        if a in ("collapse", "expand", "toggle") and not args.get("area"):
            raise ValueError(f"{a} needs an area: left, right or bottom")
        return await s.frontend_call(window(args, call), "ide.layout", {"action": a, "area": args.get("area")})

    @ctx.tool("ide_appearance", "Color scheme and fonts of the IDE window. Without 'set' it returns them; 'set' changes "
                                "any of: theme, editorFont, editorSize, lineHeight (text windows: editors, diffs), uiFont, "
                                "uiSize (tool windows: tree, git, panels, menus); {reset: true} restores the default fonts",
              {"set": {"type": "object", "properties": {
                  "theme": {"type": "string"}, "editorFont": {"type": "string"}, "editorSize": {"type": "number"},
                  "lineHeight": {"type": "number"}, "uiFont": {"type": "string"}, "uiSize": {"type": "number"},
                  "reset": {"type": "boolean"}}}, **FE})
    async def ide_appearance(args, call):
        return await s.frontend_call(window(args, call), "ide.appearance", {"set": args.get("set") or {}})

    @ctx.tool("ide_state", "What the user sees in the IDE: project, file and cursor, open windows, loaded window plugins",
              {**FE})
    async def ide_state(args, call):
        return await s.frontend_call(window(args, call), "ide.state", {})

    @ctx.tool("plugin_call", "Call an rpc method of a plugin's backend (@ctx.rpc), the same call its window part makes",
              {"plugin": {"type": "string"}, "method": {"type": "string"}, "args": {"type": "object"}},
              required=["plugin", "method"])
    async def plugin_call(args, call):
        lp = s.plugins.loaded.get(args["plugin"])
        if not lp:
            raise KeyError(f"no plugin {args['plugin']}")
        return await lp.ctx.call_rpc(args["method"], args.get("args") or {}, call)

    @ctx.tool("plugin_logs", "A plugin's recent log: load errors with tracebacks, failed handlers and rpc calls, and "
                             "errors of its window part (ui.js). Read it after a change",
              {"name": {"type": "string"}, "limit": {"type": "integer"},
               "level": {"type": "string", "enum": ["info", "warning", "error"]}}, required=["name"])
    async def plugin_logs(args, call):
        name = args["name"]
        rows = s.plugins.logs.get(name, int(args.get("limit") or 50), args.get("level"))
        return {"loaded": name in s.plugins.loaded, "failed": s.plugins.failed.get(name), "log": rows}

    @ctx.tool("plugin_check", "Reload a plugin (backend and window part) and report what happened: load errors, rpc "
                              "methods, tools, and in the IDE window the commands and views it registered or its error",
              {"name": {"type": "string"}, **FE}, required=["name"])
    async def plugin_check(args, call):
        name = args["name"]
        res = await s.plugins.reload(name)
        lp = s.plugins.loaded.get(name)
        out = {"backend": {"loaded": res["loaded"], "error": res.get("error"),
                           "rpc": sorted(lp.ctx.rpcs) if lp else [],
                           "tools": [t.name for t in s.tools.tools.values() if t.owner == name]},
               "ui": None}
        if lp and lp.ui:
            try:
                out["ui"] = await s.frontend_call(window(args, call), "ide.plugin.load", {"name": name, "version": lp.version},
                                                  timeout=30)
            except Exception as e:  # noqa: BLE001
                out["ui"] = {"loaded": False, "error": f"{type(e).__name__}: {e}"}
        out["log"] = [r for r in s.plugins.logs.get(name, 20) if r["level"] in ("warning", "error", "critical")]
        return out

    @ctx.tool("plugin_skills_install", "Install the skills a plugin ships (its skills/<name>/SKILL.md) into Claude Code "
                                       "(~/.claude/skills), so sessions can use them; new sessions pick them up",
              {"name": {"type": "string"}}, required=["name"])
    async def plugin_skills_install(args, call):
        import os
        import shutil
        lp = s.plugins.loaded.get(args["name"])
        if not lp or not lp.dir or not (lp.dir / "skills").is_dir():
            raise ValueError(f"plugin {args['name']} has no skills/ folder")
        dest = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills"
        done = []
        for d in sorted((lp.dir / "skills").iterdir()):
            if (d / "SKILL.md").is_file():
                shutil.copytree(d, dest / d.name, dirs_exist_ok=True)
                done.append(str(dest / d.name))
        return {"installed": done}

    @ctx.tool("plugin_api", "The plugin API reference: plugin folder layout, the backend ctx (rpc, ui, agent, tools, "
                            "events, jobs), the window's `ide` object (commands, views, layout, editor, backend, agent), "
                            "and how to develop a plugin with plugin_scaffold / plugin_check / plugin_logs", {})
    async def plugin_api(args, call):
        return API.read_text(encoding="utf-8")
