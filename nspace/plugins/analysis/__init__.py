"""Execution graphs of a project: MCP tools for the agent, rpc for the IDE window part (ui.js: the interactive
graph view anchored in the code), semantics rules per project.

The language parts are plugins too (analysis_java registers the Java analyzer and the java.concurrent pack); this
plugin is language-neutral. A project's own semantics (its messaging, its async helpers) are rules the agent writes
with exec_semantics_set (see nspace/analysis/semantics.py and the skill nspace-exec-graph).
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from nspace.analysis.graph import EDGE_KINDS
from nspace.analysis.semantics import KINDS as RULE_KINDS, Rule
from nspace.analysis.service import get as analysis

NAME = "analysis"
DESCRIPTION = "execution graphs: calls, async, futures, messages; anchored in the code; semantics rules per project"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "depth": 3, "max_nodes": 120}

START = {"type": "object", "description": "where the graph starts: {method: id or 'Class.method'} or {file, line}",
         "properties": {"method": {"type": "string"}, "file": {"type": "string"}, "line": {"type": "integer"}}}
KINDS = {"type": "array", "items": {"type": "string", "enum": list(EDGE_KINDS)},
         "description": "edge kinds to follow (default: all)"}
ROOT = {"root": {"type": "string", "description": "the project folder (default: the agent's or the IDE's project)"}}


def setup(ctx):
    s = ctx.service
    an = analysis(s)
    recent: dict = {"root": None}

    async def root_of(args, call) -> str:
        r = args.get("root")
        if not r and call is not None and call.session_id:
            try:
                sess = await s.resolve_session(call.session_id)
            except Exception:  # noqa: BLE001
                sess = None
            r = (sess or {}).get("cwd")
            if r:   # the session runs in a subfolder or a worktree: the analyzed project that contains it
                for st in an.projects.values():
                    if os.path.normcase(os.path.realpath(r)).startswith(os.path.normcase(st.root)):
                        r = st.root
                        break
                else:   # (its shell went into a subfolder: the repository that contains it, not the subfolder)
                    p = Path(os.path.realpath(r))
                    r = str(next((d for d in (p, *p.parents) if (d / ".git").exists()), p))
        r = r or recent["root"]
        if not r:
            raise ValueError("which project? pass root (the project folder)")
        recent["root"] = os.path.realpath(r)
        return recent["root"]

    def start_of(args) -> dict | str:
        st = args.get("start") or {}
        if isinstance(st, str):
            return st
        if st.get("method"):
            return st["method"]
        if st.get("file") and st.get("line"):
            return {"file": st["file"], "line": int(st["line"])}
        raise ValueError("start: {method} or {file, line}")

    def compact(g: dict) -> dict:
        """For the agent: short ids, the anchors, the edges as 'a -kind-> b @ path:line'."""
        ids = {n["id"]: i for i, n in enumerate(g["nodes"])}
        nodes = [{"n": ids[n["id"]], "label": n["label"], "at": f"{n.get('path')}:{n.get('line')}-{n.get('end_line')}",
                  "id": n["id"]} for n in g["nodes"]]
        edges = [f"{ids[e['src']]} -{e['kind']}{'(' + e['label'] + ')' if e.get('label') else ''}-> {ids[e['dst']]}"
                 f"  @ {e.get('path')}:{e.get('line')}{'  [' + e['rule'] + ']' if e.get('rule') else ''}" for e in g["edges"]]
        out = {"root": ids.get(g["root"]), "nodes": nodes, "edges": edges, "truncated": g.get("truncated")}
        for k in ("found", "length", "direction"):
            if k in g:
                out[k] = g[k]
        return out

    async def show(g: dict, title: str, call, depth: int | None = None) -> str | None:
        """Put the graph in the user's IDE window (the graph view of this plugin's window part)."""
        try:
            fe = s.pick_frontend(call.session_id if call else None, None, "ide.command")
            if fe and "ide.command" in (fe.get("commands") or []):
                await s.frontend_call(fe["id"], "ide.command", {"id": "exec.graph.show", "args": {"graph": g, "title": title, "depth": depth}}, 30)
                return fe["id"]
        except Exception as e:  # noqa: BLE001
            ctx.log.info("cannot show the graph: %s", e)
        return None

    from nspace.plugins.analysis.static_tools import setup_static
    setup_static(ctx, an, root_of, ROOT)

    # ------------------------------------------------------------------ tools
    @ctx.tool("exec_status", "Execution graph analysis of a project: analyzers, inputs found (compiled classes), "
                             "facts built, loaded size", {**ROOT})
    async def exec_status(args, call):
        return an.status(await root_of(args, call))

    @ctx.tool("exec_build", "Read the project's compiled code into facts (Java: WALA over build/classes). Run after a "
                            "build of the project; takes seconds to a minute", {**ROOT})
    async def exec_build(args, call):
        root = await root_of(args, call)
        r = await an.build(root, lambda m: ctx.log.info("%s", m))
        await ctx.ui.emit("built", {"root": root, **r})
        return {**r, "status": an.status(root)}

    @ctx.tool("exec_graph", "The execution graph from a method: what runs after it - calls, async tasks, future "
                            "continuations, messages to handlers - with code anchors; direction 'in' for what leads to "
                            "it. show=true puts it in the user's IDE (the Execution Graph view)",
              {"start": START, "depth": {"type": "integer", "default": 3}, "kinds": KINDS,
               "direction": {"type": "string", "enum": ["out", "in"]}, "max_nodes": {"type": "integer"},
               "show": {"type": "boolean"}, **ROOT}, required=["start"])
    async def exec_graph(args, call):
        root = await root_of(args, call)
        g = await an.graph(root, start_of(args), int(args.get("depth") or ctx.config["depth"]), args.get("kinds"),
                           int(args.get("max_nodes") or ctx.config["max_nodes"]), args.get("direction") or "out")
        g["project"] = root
        out = compact(g)
        if args.get("show"):
            out["shown_in"] = await show(g, "", call, int(args.get("depth") or ctx.config["depth"]))
        return out

    @ctx.tool("exec_paths", "The shortest execution paths from one method to another through calls, async tasks, "
                            "continuations and messages (does A lead to B, and how)",
              {"from": START, "to": START, "depth": {"type": "integer", "default": 10}, "kinds": KINDS,
               "show": {"type": "boolean"}, **ROOT}, required=["from", "to"])
    async def exec_paths(args, call):
        root = await root_of(args, call)
        g = await an.paths(root, start_of({"start": args["from"]}), start_of({"start": args["to"]}),
                           int(args.get("depth") or 10), args.get("kinds"))
        g["project"] = root
        out = compact(g)
        if args.get("show"):
            out["shown_in"] = await show(g, "paths", call)
        return out

    @ctx.tool("exec_find", "Methods of the analyzed project by name ('Class.method', a part of it)",
              {"query": {"type": "string"}, "limit": {"type": "integer"}, **ROOT}, required=["query"])
    async def exec_find(args, call):
        b = await an.builder(await root_of(args, call))
        return an.find_methods(b, args["query"], int(args.get("limit") or 30))

    @ctx.tool("exec_entries", "Entry points of the project to start graphs from: methods matching its 'entry' rules "
                              "(e.g. REST handlers, message handlers, main)", {"limit": {"type": "integer"}, **ROOT})
    async def exec_entries(args, call):
        root = await root_of(args, call)
        b = await an.builder(root)
        limit = int(args.get("limit") or 200)
        out = []
        rules = b.sem.of_kind("entry")
        for m in b.p.methods.values():
            r = next((r for r in rules if r.matches(f"{m.cls}.{m.name}")), None)
            if r and not m.abstract:
                out.append({**b.node(m.id), "rule": r.id})
        for r, impl in b.handler_methods():          # message handlers: implementations of the handler methods
            out.append({**b.node(impl), "rule": r.id})
        return out[:limit]

    @ctx.tool("exec_semantics", "The semantics rules in force for a project: built-in packs (java.concurrent ...) and the "
                                "project's own rules, with the rule format. Rules say what calls mean: async, "
                                "continuation, complete, send (messages), handler, register, entry",
              {**ROOT})
    async def exec_semantics(args, call):
        root = await root_of(args, call)
        return {**an.rules.describe(root), "format": Rule.__doc__ or "", "kinds": list(RULE_KINDS),
                "help": "see nspace/analysis/semantics.py (module docstring) and the skill nspace-exec-graph"}

    @ctx.tool("exec_semantics_set", "Set the project's own semantics rules (replaces them; validated) and which packs are "
                                    "on (null: the default packs). A rule: {id, kind, call|method (regex over "
                                    "'pkg/Class.method'), callback|message|handler|key (argument index, 0 = the first "
                                    "declared parameter), reply, key_match, label, note}",
              {"rules": {"type": "array", "items": {"type": "object"}}, "packs": {"type": "array", "items": {"type": "string"}},
               **ROOT}, required=["rules"])
    async def exec_semantics_set(args, call):
        root = await root_of(args, call)
        f = an.rules.write(root, args.get("packs"), args["rules"])
        await ctx.ui.emit("semantics", {"root": root})
        return {"file": str(f), "rules": len(args["rules"])}

    @ctx.tool("exec_rule_add", "Add or replace one semantics rule of the project (by id)",
              {"rule": {"type": "object"}, **ROOT}, required=["rule"])
    async def exec_rule_add(args, call):
        root = await root_of(args, call)
        cur = an.rules.read(root)
        Rule.from_json(args["rule"])
        rules = [r for r in cur["rules"] if r["id"] != args["rule"]["id"]] + [args["rule"]]
        f = an.rules.write(root, cur["packs"], rules)
        await ctx.ui.emit("semantics", {"root": root})
        return {"file": str(f), "rules": len(rules)}

    @ctx.tool("exec_rule_remove", "Remove a semantics rule of the project", {"id": {"type": "string"}, **ROOT}, required=["id"])
    async def exec_rule_remove(args, call):
        root = await root_of(args, call)
        cur = an.rules.read(root)
        rules = [r for r in cur["rules"] if r["id"] != args["id"]]
        an.rules.write(root, cur["packs"], rules)
        await ctx.ui.emit("semantics", {"root": root})
        return {"rules": len(rules)}

    # ------------------------------------------------------------------ the window part
    @ctx.rpc("graph")
    async def rpc_graph(args, call):
        root = await root_of(args, None)
        g = await an.graph(root, start_of(args), int(args.get("depth") or ctx.config["depth"]), args.get("kinds"),
                           int(args.get("max_nodes") or ctx.config["max_nodes"]), args.get("direction") or "out")
        g["project"] = root
        return g

    @ctx.rpc("paths")
    async def rpc_paths(args, call):
        root = await root_of(args, None)
        g = await an.paths(root, start_of({"start": args["from"]}), start_of({"start": args["to"]}),
                           int(args.get("depth") or 10), args.get("kinds"))
        g["project"] = root
        return g

    @ctx.rpc("status")
    async def rpc_status(args, call):
        return an.status(await root_of(args, None))

    @ctx.rpc("build")
    async def rpc_build(args, call):
        root = await root_of(args, None)
        t0 = time.time()

        def progress(m):
            import asyncio
            asyncio.ensure_future(ctx.ui.emit("progress", {"root": root, "message": m}))
        r = await an.build(root, progress)
        await ctx.ui.emit("built", {"root": root, **r})
        return {**r, "seconds": round(time.time() - t0, 1)}

    @ctx.rpc("find")
    async def rpc_find(args, call):
        b = await an.builder(await root_of(args, None))
        return an.find_methods(b, args.get("query", ""), int(args.get("limit") or 50))

    @ctx.rpc("semantics_file")
    async def rpc_semantics_file(args, call):
        """The project's rules file, created with the current rules (and a commented example) to edit in the IDE."""
        root = await root_of(args, None)
        f = an.rules.file(root)
        if not f.exists():
            cur = an.rules.read(root)
            an.rules.write(root, cur["packs"], cur["rules"])
        return {"file": str(f), "packs": {n: p["description"] for n, p in an.rules.packs.items()}}

    @ctx.rpc("explain")
    async def rpc_explain(args, call):
        """A graph as text for the agent."""
        return compact(args["graph"])
