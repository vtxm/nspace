"""Code navigation and search (nspace/code): shared incremental index over git worktrees, language servers from
language plugins (lang_java, lang_kotlin), ripgrep fallback. HTTP API: /api/code/* (see README, "Навигация по
коду"); MCP tools for agents: code_query, code_status, code_open.

Runs where the code is: the local full service, or the collector when the backend is in the cloud.
"""
from __future__ import annotations

import asyncio

NAME = "code"
DESCRIPTION = "code navigation and search: shared worktree index, LSP, rg fallback"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "gc": "every 1h"}


async def setup(ctx):
    from nspace.code.service import KINDS, CodeService
    s = ctx.service
    cfg = dict(s.config.get("code", {}))
    if not cfg.get("enabled", True):
        return
    code = CodeService(s, cfg)
    s.code = code
    loop_task: dict = {}

    async def started(ev):
        await code.start()

        async def poll_loop():
            # with file watching the poll is only a safety net; without it, it is how edits are found.
            # Either way it waits at least 5x the last round, so a slow `git status` never keeps the machine busy.
            # git status on a large repository is a heavy process start: with the watcher it runs only on real
            # changes, and the poll is a rare safety net (5 min); without it, once a minute, never every few seconds.
            if code.watching():
                base = float(cfg.get("poll_seconds_watched", 300))
            else:
                base = float(cfg.get("poll_seconds", 60))
                ctx.log.warning("watchfiles is not installed: file changes are found by polling git every %.0f s "
                                "(pip install watchfiles)", base)
            took = 0.0
            while True:
                await asyncio.sleep(max(base, took * 5))
                try:
                    took = await code.poll()
                except Exception:  # noqa: BLE001
                    ctx.log.exception("code poll")
        loop_task["t"] = asyncio.create_task(poll_loop(), name="code-poll")
    ctx.subscribe("service.started", started)

    @ctx.on_unload
    async def unload():
        t = loop_task.get("t")
        if t:
            t.cancel()
        await code.close()
        if s.code is code:
            s.code = None

    @ctx.schedule("gc", ctx.config["gc"], always=True)
    async def gc(ev):
        return await code.gc()

    @ctx.tool("code_query", "Navigate and search the code of a git worktree like an IDE. kind: " + ", ".join(KINDS) +
              ". Give `file` (absolute, or relative to `workspace`) with `line`/`col` (1-based) for position kinds; "
              "`query` for text/files/classes/symbols (for position kinds it defaults to the word at the position). "
              "Uses the language server when one runs, else the shared index, else ripgrep. Usages come grouped.",
              {"kind": {"type": "string", "enum": list(KINDS)}, "workspace": {"type": "string"}, "file": {"type": "string"},
               "line": {"type": "integer"}, "col": {"type": "integer"}, "query": {"type": "string"},
               "case_sensitive": {"type": "boolean"}, "limit": {"type": "integer", "default": 200}},
              required=["kind"], local=True)
    async def code_query(args, call):
        res = await code.query({**args, "limit": args.get("limit", 200)})
        if args.get("kind") == "usages":
            res.pop("rows", None)          # the grouped tree carries the same rows
        for r in res.get("rows", []):
            r.pop("abs_path", None)
        return res

    @ctx.tool("code_status", "Indexed worktrees (files, pending, delta to the baseline branch) and running language servers",
              {"workspace": {"type": "string"}}, local=True)
    async def code_status(args, call):
        return await code.status(args.get("workspace"))

    @ctx.tool("code_open", "Start indexing a git worktree (and the other worktrees of its repository)",
              {"path": {"type": "string"}}, required=["path"], local=True)
    async def code_open(args, call):
        return await code.open(args["path"])
