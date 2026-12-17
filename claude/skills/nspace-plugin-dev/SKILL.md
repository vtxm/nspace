---
name: nspace-plugin-dev
description: Build or change an nspace plugin - backend (MCP tools, rpc, events, jobs), IDE window part (commands, views/windows, editor decorations), and skills shipped with it. Use when the user asks to extend nspace or the nspace IDE, add a window/panel/command, or automate something with a plugin.
---

# Developing nspace plugins

Read the reference once: the MCP tool `plugin_api`.

Loop (no restarts, no edits to nspace's own code):

1. `plugin_scaffold(name, parts=["backend","ui"] (+ "skill"), description)` — a working plugin, already loaded
   in the service and in every IDE window. It prints the file paths.
2. Edit the files. Saving reloads the plugin (backend and window).
3. `plugin_check(name)` — backend errors, rpc methods, tools, and in the IDE window: did `activate` run, what did it
   register. Then `plugin_logs(name, level="warning")` for tracebacks (window errors included).
4. Exercise it: `plugin_call(name, method, args)`, `ide_command(id, args)`, `ide_view(id, "show")`, `ide_state()`.
5. Repeat 2–4 until `plugin_check` is clean and the feature works; then tell the user which command or window to try.

Rules:
- Window code: plain ES modules (no build step). Everything through the `ide` object; register views, not raw DOM in
  the page. Remove your own `window.addEventListener` in `ide.onDispose`.
- Long backend work: `@ctx.job`, report progress with `ctx.ui.emit`; never block the event loop
  (use `asyncio.to_thread` for CPU work, `ctx.run` for CLIs).
- Ship skills in `skills/<name>/SKILL.md` and install them with `plugin_skills_install(name)`.
