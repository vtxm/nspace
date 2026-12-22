"""Core: housekeeping (TTL cleanup, log rotation) and the MCP tools every agent needs."""
from __future__ import annotations

import asyncio
from pathlib import Path

from nspace import logs
from nspace.agent.claude import new_session_url, open_url
from nspace.agent.sessions import format_inbox
from nspace.config import expand
from nspace.core.store import ENTITIES

NAME = "core"
DESCRIPTION = "housekeeping and the agent's core MCP tools"
MODES = ("full", "collector")
DEFAULTS = {"cleanup": "every 1h", "where": "any"}
GUIDE = Path(__file__).resolve().parent.parent / "agent_guide.md"

PLUGIN_TEMPLATE = '''"""{description}"""
NAME = "{name}"
DESCRIPTION = "{description}"
MODES = ("full",)            # add "collector" if it must collect on the user's machine
DEFAULTS = {{"interval": "every 30m"}}   # [plugins.{name}] in the config overrides these


def setup(ctx):
    @ctx.schedule("poll", ctx.config["interval"])
    async def poll(ev):
        # collect something; store it with ctx.store (entities / records / props / blobs)
        await ctx.store.put_record("sample", "last-poll", {{"ts": ev["ts"]}}, ttl=7 * 86400)
        await ctx.emit("{name}.polled", {{"missed": ev["data"].get("missed")}})

    @ctx.tool("{name}_status", "What {name} collected last", {{}})
    async def status(args, call):
        return await ctx.store.get_record("sample", "last-poll")
'''


PACKAGE_BACKEND = '''"""{description}"""
NAME = "{name}"
DESCRIPTION = "{description}"
MODES = ("full",)
DEFAULTS = {{}}                # [plugins.{name}] in the config overrides these


def setup(ctx):
    state = {{"clicks": 0}}

    @ctx.rpc("hello")                      # the window calls it: await ide.backend.call("hello", {{...}})
    async def hello(args, call):
        state["clicks"] += 1
        await ctx.ui.emit("count", state["clicks"])      # -> ide.backend.on("count", fn) in every window
        return {{"text": f"Hello, {{args.get('who', 'world')}}!", "clicks": state["clicks"]}}

    @ctx.tool("{name}_status", "What {name} knows", {{}})
    async def status(args, call):
        return state
'''

# a data collector: the skeleton only - what to collect, from where and how is for the user's agent to write, from
# the infrastructure the user (or the company) has; the secrets it needs are declared, the IDE asks the user for them
COLLECTOR_BACKEND = '''"""{description}

A collector: on a schedule it fetches data from a system the user works with (CI, tracker, code review, monitoring,
chat...) and keeps what matters in nspace (ctx.store), where the IDE, the agent and other plugins find it.

AGENT: this is a skeleton. Write the collection from the user's actual infrastructure - ask the user, or look at what
they use (CLIs on PATH: gh, tc, glab, jira, kubectl...; URLs in their configs; the company's docs). Rules:
- A CLI that keeps its own login (gh, tc, az, gcloud...) needs no secret here: call it with ctx.run([...]).
- An API token or password: declare it in SECRETS (below) and read it with ctx.secrets.get(name) at the moment of the
  request; never store it, log it, print it, put it in a file, a URL or a tool result, and never ask the user to paste
  it into the chat. The IDE asks the user for it on the plugin's first start (encrypted by the OS: nspace/secrets.py).
- A token the server rejects (401/403): await ctx.secrets.ask(name, "rejected by <server>") - the user is asked again.
- Keep the data in ctx.store (entities, records, props); events on the bus let the window and agents react.
- Auto-fix: a ticket with it on is subscribed to its agent session. If what this collects can be fixed by the agent
  (a failed CI, a review comment, a conflict with main...), watch the subscribed tickets (plugin_call tickets
  autofix_subscriptions: key, PRs, session, cwd, branch) and send what you found:
  await ctx.emit("tickets.autofix.event", {{"key": ..., "kind": "ci_failed", "title": "one line",
  "prompt": "what the agent should do", "meta": {{"logs": "<folder>", "failed": [...]}}, "dedupe": "<the same failure>"}})
  - nspace sends it into the ticket's session, which wakes up and works on it.
"""
from nspace.secrets import SecretMissing

NAME = "{name}"
DESCRIPTION = "{description}"
MODES = ("full", "collector")       # the backend, or a collector next to the data (where = "collector")
DEFAULTS = {{"where": "any", "interval": "every 15m", "url": ""}}   # [plugins.{name}] in the config overrides these

# the secrets this plugin needs: name -> what the user sees in the dialog (title, where to get it, a link)
SECRETS = {{
    # AGENT: the real ones, e.g.
    # "{name}.token": {{"title": "<System> API token", "help": "read-only rights are enough", "url": "https://..."}},
}}


def setup(ctx):
    @ctx.schedule("collect", ctx.config["interval"])
    async def collect(ev):
        try:
            # AGENT: fetch and store. E.g. with a token:
            #   token = ctx.secrets.get("{name}.token")
            #   http = await ctx.http()
            #   async with http.get(ctx.config["url"] + "/api/...", headers={{"Authorization": f"Bearer {{token}}"}}) as r:
            #       if r.status in (401, 403):
            #           return await ctx.secrets.ask("{name}.token", f"{{ctx.config['url']}} rejected it")
            #       data = await r.json()
            # or a CLI that is logged in by itself:
            #   code, out, err = await ctx.run(["gh", "pr", "list", "--json", "number,title"])
            # or a CLI that takes the token from the environment (only the child process gets it):
            #   await ctx.run(["tool", "..."], env=ctx.secrets.env({{"TOOL_TOKEN": "{name}.token"}}))
            # then: await ctx.store....  /  await ctx.emit("{name}.updated", {{...}})
            pass
        except SecretMissing as e:
            ctx.log.info("waiting for the secret %s (the IDE asks the user)", e)

    @ctx.secrets.on_change
    async def secret_changed(name, is_set):
        if is_set:
            await collect({{}})          # the user entered it: collect now

    @ctx.tool("{name}_status", "What {name} collected last", {{}})
    async def status(args, call):
        return {{"secrets": {{n: ctx.secrets.has(n) for n in SECRETS}}}}
'''

PACKAGE_TUI = '''"""{title}: its part of the terminal IDE (nspace ide --tui). The API: nspace/ide/tui_host.py."""
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Static


class Main(Screen):
    BINDINGS = [Binding("escape", "back", show=False)]
    DEFAULT_CSS = """
    Main #box { border: round $accent; border-title-style: bold; padding: 0 1; height: 1fr; }
    """

    def __init__(self, tui):
        super().__init__()
        self.tui = tui

    def compose(self) -> ComposeResult:
        yield Static("…", id="box")

    async def on_mount(self):
        box = self.query_one("#box")
        box.border_title = "{title}"
        try:
            box.update(str(await self.tui.backend.call("hello", {})))
        except Exception as e:  # noqa: BLE001
            box.update(f"no backend rpc hello: {e}")

    def action_back(self):
        self.tui.screens.hide()


def activate(tui):
    tui.screens.register("{name}", title="{title}", create=lambda api, **a: Main(api))
    tui.commands.register("{name}.show", title="{title}", run=lambda **a: tui.screens.show("{name}"))
'''

PACKAGE_UI = '''// {description}
// The window part of the plugin {name}. Everything registered through `ide` is removed on reload.
// API: the tool plugin_api (nspace/plugin_api.md).

export function activate(ide) {{
  ide.views.register('{name}.main', {{
    title: '{title}', area: 'right',
    create(el) {{
      el.innerHTML = `<div class="pl-pad"><button class="btn" data-act>Say hello</button><pre data-out></pre></div>`;
      const out = el.querySelector('[data-out]');
      el.querySelector('[data-act]').onclick = async () => {{
        const r = await ide.backend.call('hello', {{ who: ide.project()?.name || 'nspace' }});
        out.textContent = JSON.stringify(r, null, 2);
      }};
      const off = ide.backend.on('count', (n) => ide.ui.status(`{name}: ${{n}} clicks`));
      return {{ dispose: off }};
    }},
  }});
  ide.commands.register({{
    id: '{name}.show', title: '{title}: Show', menu: 'Tools',
    run: () => ide.views.show('{name}.main'),
  }});
}}
'''

PACKAGE_SKILL = '''---
name: {name}
description: {description}. Use when the user asks about {title}.
---

# {title}

Tools: `{name}_status`; the plugin's backend methods with `plugin_call(plugin="{name}", method=..., args=...)`;
its window with `ide_command(id="{name}.show")`.
'''


def _session(args, call) -> str | None:
    """The session a tool is about: the one named in the arguments, else the caller's."""
    return args.get("session") or call.session_id


def setup(ctx):
    s = ctx.service
    full = s.db is not None

    # ------------------------------------------------------------------ housekeeping
    @ctx.schedule("cleanup", ctx.config["cleanup"], always=True)
    async def cleanup(ev):
        out = {}
        if full:
            out = await asyncio.to_thread(s.store.cleanup_sync)
        out["log_files"] = await asyncio.to_thread(logs.sweep, s.config.log_dir, s.config.get("logs.keep_days", 30))
        if s.threads is not None:
            out["threads"] = await s.threads.gc(s.config.get("ttl.threads_days", 0))
        ctx.log.info("cleanup: %s", out)
        return out

    @ctx.tool("nspace_help", "How to work with nspace: concepts, message formats, tools, extending it with plugins", {})
    async def help_(args, call):
        return GUIDE.read_text(encoding="utf-8")

    @ctx.tool("nspace_status", "Service status: mode, plugins, schedules, listeners", {})
    async def status(args, call):
        out = s.status()
        out["schedules"] = await s.scheduler.rows()
        out["plugins"] = s.plugins.info()
        return out

    @ctx.tool("logs_tail", "Last lines of the service log (warnings and errors include full tracebacks)",
              {"lines": {"type": "integer", "default": 100}, "level": {"type": "string", "enum": ["INFO", "WARNING", "ERROR"]}})
    async def logs_tail(args, call):
        files = sorted(s.config.log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime)
        if not files:
            return "no logs"
        lines = (await asyncio.to_thread(files[-1].read_text, encoding="utf-8", errors="replace")).splitlines()
        lvl = args.get("level")
        if lvl:
            order = ["INFO", "WARNING", "ERROR"]
            keep = set(order[order.index(lvl):])
            lines = [l for l in lines if any(f" {k} " in l[:40] or f" {k:<7} " in l[:40] for k in keep) or l.startswith((" ", "\t", "Traceback"))]
        return "\n".join(lines[-int(args.get("lines", 100)):])

    @ctx.tool("plugins_list", "Loaded plugins with their tools, schedules and jobs (and load errors)", {})
    async def plugins_list(args, call):
        return s.plugins.info()

    @ctx.tool("plugin_reload", "Reload a plugin after editing its code (picks up a new plugin file too)",
              {"name": {"type": "string"}}, required=["name"])
    async def plugin_reload(args, call):
        return await s.plugins.reload(args["name"])

    @ctx.tool("plugin_scaffold", "Create a working plugin in the first user plugin directory and load it. "
                                 "parts: backend (Python: tools, rpc, events, jobs), ui (a window part for the IDE: "
                                 "commands, views), tui (its part for the terminal IDE: Textual screens and commands), collector (a skeleton of a data collector: schedule, declared secrets - write the collection "
                                 "for the user's infrastructure), skill (an agent skill shipped with it). Without parts: a one-file "
                                 "backend plugin. Then edit the files: a saved change reloads the plugin; "
                                 "plugin_check and plugin_logs show what went wrong. API: plugin_api",
              {"name": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$"}, "description": {"type": "string"},
               "title": {"type": "string"},
               "parts": {"type": "array", "items": {"type": "string", "enum": ["backend", "collector", "ui", "tui", "skill"]}}},
              required=["name"])
    async def plugin_scaffold(args, call):
        dirs = s.config.get("plugins.dirs", [])
        if not dirs:
            raise ValueError("no plugins.dirs configured")
        d = expand(dirs[0])
        d.mkdir(parents=True, exist_ok=True)
        name, parts = args["name"], args.get("parts") or []
        desc = args.get("description") or name
        if name in s.plugins.loaded or (d / name).exists() or (d / f"{name}.py").exists():
            raise ValueError(f"a plugin {name} exists")
        if not parts:
            p = d / f"{name}.py"
            p.write_text(PLUGIN_TEMPLATE.format(name=name, description=desc), encoding="utf-8")
            files = [p]
        else:
            title = args.get("title") or name.replace("_", " ").title()
            pd = d / name
            pd.mkdir()
            fmt = {"name": name, "description": desc, "title": title}
            (pd / "plugin.toml").write_text(f'name = "{name}"\ntitle = "{title}"\ndescription = "{desc}"\nversion = "0.1.0"\n',
                                            encoding="utf-8")
            files = [pd / "plugin.toml"]
            if "collector" in parts:
                (pd / "__init__.py").write_text(COLLECTOR_BACKEND.format(**fmt), encoding="utf-8")
                files.append(pd / "__init__.py")
            elif "backend" in parts:
                (pd / "__init__.py").write_text(PACKAGE_BACKEND.format(**fmt), encoding="utf-8")
                files.append(pd / "__init__.py")
            if "ui" in parts:
                (pd / "ui.js").write_text(PACKAGE_UI.format(**fmt), encoding="utf-8")
                files.append(pd / "ui.js")
            if "tui" in parts:
                (pd / "tui.py").write_text(PACKAGE_TUI.replace("{name}", name).replace("{title}", title), encoding="utf-8")
                files.append(pd / "tui.py")
            if "skill" in parts:
                (pd / "skills" / name).mkdir(parents=True)
                (pd / "skills" / name / "SKILL.md").write_text(PACKAGE_SKILL.format(**fmt), encoding="utf-8")
                files.append(pd / "skills" / name / "SKILL.md")
        res = await s.plugins.reload(name)
        return {"files": [str(f) for f in files], "loaded": res["loaded"], "error": res.get("error"),
                "next": "edit the files (a save reloads the plugin), then plugin_check(name) and plugin_logs(name)"}

    @ctx.tool("job_kinds", "Job kinds that can be submitted", {})
    async def job_kinds(args, call):
        return [{"kind": k.kind, "lane": k.lane, "owner": k.owner, "description": k.description} for k in s.jobs.kinds.values()]

    @ctx.tool("job_submit", "Start an asynchronous job; returns its id at once. Completion: job_status or the job.* events",
              {"kind": {"type": "string"}, "params": {"type": "object"}}, required=["kind"])
    async def job_submit(args, call):
        job = await s.jobs.submit(args["kind"], args.get("params"), owner=_session(args, call) or "agent")
        return {"id": job["id"], "status": job["status"]}

    @ctx.tool("job_status", "Status, stages and result of a job", {"id": {"type": "string"}}, required=["id"])
    async def job_status(args, call):
        return await s.jobs.get(args["id"])

    @ctx.tool("schedules_list", "Schedules with their last run, status and error", {})
    async def schedules_list(args, call):
        return await s.scheduler.rows()

    @ctx.tool("schedule_run", "Run a schedule now", {"name": {"type": "string"}}, required=["name"])
    async def schedule_run(args, call):
        await s.scheduler.run_now(args["name"])
        return "started"

    @ctx.tool("schedule_runs", "Runs of a scheduled task, newest first; with `run`: that run with each handler's "
              "result, error and traceback", {"name": {"type": "string"}, "run": {"type": "integer"},
                                              "limit": {"type": "integer"}})
    async def schedule_runs(args, call):
        if args.get("run"):
            return await s.scheduler.run(int(args["run"]))
        return await s.scheduler.runs(args.get("name"), int(args.get("limit") or 20))

    @ctx.tool("problems_list", "What needs the user's attention in nspace (the IDE's red light): scheduled tasks that "
              "failed, that nobody handles, that did not run", {})
    async def problems_list(args, call):
        return await s.scheduler.problems()

    @ctx.tool("emit_event", "Emit an event on the nspace bus (frontends and plugins may react)",
              {"topic": {"type": "string"}, "data": {"type": "object"}}, required=["topic"])
    async def emit_event(args, call):
        ev = await s.bus.emit(args["topic"], args.get("data"), source="agent", session_id=call.session_id)
        return {"id": ev["id"]}

    if not full:
        return

    # ------------------------------------------------------------------ data (backend only)
    @ctx.tool("query", "List core entities: tickets, prs, builds, people, teams, components, sessions. "
                       "`where` filters by columns (e.g. {\"status\": \"Open\"}); props=true adds plugin properties",
              {"entity": {"type": "string", "enum": sorted(ENTITIES)}, "where": {"type": "object"},
               "limit": {"type": "integer", "default": 50}, "props": {"type": "boolean"}}, required=["entity"])
    async def query(args, call):
        ent = args["entity"]
        rows = await s.store.list(ent, args.get("where"), int(args.get("limit", 50)))
        if args.get("props") and rows:
            pk = ENTITIES[ent][0]
            props = await s.store.props_many(ent, [str(r[pk]) for r in rows])
            for r in rows:
                r["props"] = props.get(str(r[pk]), {})
        return rows

    @ctx.tool("get", "One entity with its properties, records, and for a ticket its PRs and agent sessions",
              {"entity": {"type": "string", "enum": sorted(ENTITIES)}, "key": {"type": "string"}}, required=["entity", "key"])
    async def get(args, call):
        row = await s.store.get(args["entity"], args["key"])
        if not row:
            return None
        row["props"] = await s.store.props(args["entity"], args["key"])
        row["records"] = await s.store.records(ref=(args["entity"], args["key"]), limit=30)
        if args["entity"] == "tickets":
            row["prs"] = await s.store.list("prs", {"ticket_key": args["key"]})
            row["sessions"] = [{"id": x["id"], "name": x["name"], "last_seen": x["last_seen"]}
                               for x in await s.sessions.list(ticket=args["key"])]
        return row

    @ctx.tool("sql", "Read-only SQL over the nspace database (SELECT only). Tables: tickets, prs, builds, people, teams, "
                     "components, sessions, ticket_sessions, records, props, blobs, events, jobs, schedules, inbox, "
                     "ticket_tracks, ticket_state, attention_queue, ticket_columns, ticket_substatuses, ticket_fields, "
                     "ticket_filters, ticket_actions",
              {"query": {"type": "string"}, "limit": {"type": "integer", "default": 200}}, required=["query"])
    async def sql(args, call):
        q = args["query"].strip().rstrip(";")
        if not q.lower().startswith(("select", "with")) or ";" in q:
            raise ValueError("only a single SELECT is allowed")

        def run(c):
            c.execute("PRAGMA query_only = ON")
            try:
                cur = c.execute(q)
                cols = [d[0] for d in cur.description or []]
                return [dict(zip(cols, r)) for r in cur.fetchmany(int(args.get("limit", 200)))]
            finally:
                c.execute("PRAGMA query_only = OFF")
        return await s.db.aread(run)

    @ctx.tool("records_query", "Plugin records (documents) by plugin/kind or by the entity they refer to",
              {"plugin": {"type": "string"}, "kind": {"type": "string"}, "ref_entity": {"type": "string"},
               "ref_id": {"type": "string"}, "limit": {"type": "integer", "default": 50}})
    async def records_query(args, call):
        ref = (args["ref_entity"], args["ref_id"]) if args.get("ref_entity") else None
        return await s.store.records(args.get("plugin"), args.get("kind"), ref, int(args.get("limit", 50)))

    @ctx.tool("note_put", "Store a note/document of the agent (plugin 'agent'); optional TTL and link to an entity",
              {"kind": {"type": "string"}, "key": {"type": "string"}, "data": {}, "ttl_days": {"type": "number"},
               "ref_entity": {"type": "string"}, "ref_id": {"type": "string"}}, required=["kind", "key", "data"])
    async def note_put(args, call):
        ref = (args["ref_entity"], args["ref_id"]) if args.get("ref_entity") else None
        ttl = args["ttl_days"] * 86400 if args.get("ttl_days") else None
        return {"changed": await s.store.put_record("agent", args["kind"], args["key"], args["data"], ttl, ref)}

    @ctx.tool("prop_set", "Set a property of any object (stored as plugin 'agent')",
              {"entity": {"type": "string"}, "id": {"type": "string"}, "name": {"type": "string"}, "value": {},
               "ttl_days": {"type": "number"}}, required=["entity", "id", "name"])
    async def prop_set(args, call):
        ttl = args["ttl_days"] * 86400 if args.get("ttl_days") else None
        await s.store.set_prop("agent", args["entity"], args["id"], args["name"], args.get("value"), ttl)
        return "ok"

    @ctx.tool("blob_read", "Read a stored file (e.g. a build log); tail_bytes reads only its end",
              {"id": {"type": "string"}, "tail_bytes": {"type": "integer", "default": 20000}}, required=["id"])
    async def blob_read(args, call):
        b = await s.store.blob(args["id"])
        if not b:
            return None
        n = int(args.get("tail_bytes", 20000))

        def read():
            with open(b["abspath"], "rb") as f:
                f.seek(max(0, b["size"] - n))
                return f.read().decode("utf-8", "replace")
        return {"size": b["size"], "path": b["abspath"], "text": await asyncio.to_thread(read)}

    @ctx.tool("events_recent", "Recent events on the bus (pattern: glob over topics)",
              {"pattern": {"type": "string", "default": "*"}, "limit": {"type": "integer", "default": 50}})
    async def events_recent(args, call):
        return await s.bus.recent(args.get("pattern", "*"), int(args.get("limit", 50)))

    # ------------------------------------------------------------------ sessions
    @ctx.tool("session_bind", "Bind this MCP connection to your agent session (id from the SessionStart hook). "
                              "Registers the session if nspace has not seen it", {"session": {"type": "string"},
                                                                                   "name": {"type": "string"},
                                                                                   "cwd": {"type": "string"}},
              required=["session"])
    async def session_bind(args, call):
        sess = await s.sessions.resolve(args["session"])
        if not sess:
            sess = await s.sessions.register(args["session"], name=args.get("name"), cwd=args.get("cwd"))
        return {"id": sess["id"], "name": sess["name"], "tickets": await s.sessions.tickets_of(sess["id"])}

    @ctx.tool("session_info", "A session (default: yours): name, tickets, pending messages, whether it listens",
              {"session": {"type": "string"}})
    async def session_info(args, call):
        sess = await s.sessions.resolve(_session(args, call) or "")
        if not sess:
            return None
        sess["tickets"] = await s.sessions.tickets_of(sess["id"])
        sess["pending"] = await s.sessions.pending_count(sess["id"])
        sess["listening"] = bool(s.bus.listeners(sess["id"]))
        return sess

    @ctx.tool("sessions_list", "Agent sessions, most recent first", {"active_hours": {"type": "number"},
                                                                       "ticket": {"type": "string"},
                                                                       "limit": {"type": "integer", "default": 30}})
    async def sessions_list(args, call):
        aw = args["active_hours"] * 3600 if args.get("active_hours") else None
        rows = await s.sessions.list(int(args.get("limit", 30)), aw, args.get("ticket"))
        return [{k: r.get(k) for k in ("id", "name", "cwd", "branch", "status", "last_seen", "host")} for r in rows]

    @ctx.tool("session_rename", "Record a new name of a session (default: yours). Old names keep working as addresses",
              {"name": {"type": "string"}, "session": {"type": "string"}}, required=["name"])
    async def session_rename(args, call):
        return await s.sessions.rename(_session(args, call), args["name"])

    @ctx.tool("session_link_ticket", "Link a session (default: yours) with a ticket",
              {"ticket": {"type": "string"}, "session": {"type": "string"}, "role": {"type": "string"}}, required=["ticket"])
    async def session_link_ticket(args, call):
        await s.store.link_ticket_session(args["ticket"], _session(args, call), args.get("role"))
        return "ok"

    @ctx.tool("session_send", "Send a message to another agent session (by id, name, former name or ticket key)",
              {"to": {"type": "string"}, "text": {"type": "string"}, "kind": {"type": "string", "default": "message"},
               "channel": {"type": "string", "enum": ["auto", "mcp", "listen", "hook", "pipe"]}}, required=["to", "text"])
    async def session_send(args, call):
        m = await s.sessions.send(args["to"], args["text"], args.get("kind", "message"),
                                  {"from": call.session_id}, args.get("channel", "auto"), source=call.session_id or "agent")
        return {"id": m["id"], "session": m["session_id"]}

    @ctx.tool("session_new", "Make a link that opens a new Claude Code session (Desktop, or CLI with cli=true); "
                             "open=true opens it on the service machine, frontends get the agent.open_url event",
              {"prompt": {"type": "string"}, "folder": {"type": "string"}, "ticket": {"type": "string"},
               "cli": {"type": "boolean"}, "open": {"type": "boolean"}})
    async def session_new(args, call):
        tmpl = s.config.get("agent.new_cli_session_url" if args.get("cli") else "agent.new_session_url")
        prompt = args.get("prompt", "")
        if args.get("ticket"):
            prompt = f"{args['ticket']}: {prompt}".strip()
        url = new_session_url(tmpl, prompt, args.get("folder", ""))
        opened = open_url(url) if args.get("open") else False
        await s.bus.emit("agent.open_url", {"url": url, "ticket": args.get("ticket"), "opened_by_service": opened},
                         source="agent", session_id=call.session_id)
        return {"url": url, "opened": opened}

    @ctx.tool("inbox_read", "Take your pending messages from nspace; wait_seconds > 0 long-polls until one arrives",
              {"session": {"type": "string"}, "wait_seconds": {"type": "number", "default": 0}})
    async def inbox_read(args, call):
        sid = _session(args, call)
        if not sid:
            raise ValueError("no session: call session_bind first or pass session")
        if call.session_id and args.get("session"):     # taking marks them delivered: only your own messages
            other = await s.sessions.resolve(args["session"])
            if other and other["id"] != call.session_id:
                raise ValueError("inbox_read takes only your own messages; session_info shows another session's count")
        rows = await s.sessions.wait_and_take(sid, "mcp", min(float(args.get("wait_seconds", 0)), 300))
        return format_inbox(rows) if rows else "no messages"

    @ctx.tool("inbox_ack", "Confirm messages were handled", {"ids": {"type": "array", "items": {"type": "integer"}}},
              required=["ids"])
    async def inbox_ack(args, call):
        await s.sessions.ack([int(i) for i in args["ids"]])
        return "ok"

    # ------------------------------------------------------------------ threads
    from nspace.threads import ALIASES, SEVERITIES, STATUSES
    NOTE_STATUS = {"type": "string", "enum": [*STATUSES, *ALIASES], "description": "the note's status: " + "; ".join(
        f"{k} - {v[1]}" for k, v in STATUSES.items())}
    NOTE_SEVERITY = {"type": "string", "enum": [*SEVERITIES, ""], "description": "the note's severity: " + "; ".join(
        f"{k} - {v[1]}" for k, v in SEVERITIES.items()) + "; empty: none"}

    def _note_row(r: dict) -> dict:
        a = r.get("anchor") or {}
        return {"thread_id": r["id"], "number": r.get("number"), "status": r.get("status"),
                "severity": r.get("severity"), "kind": r.get("kind"),
                "at": a.get("file") and f"{a['file']}:{((a.get('start') or {}).get('line') or 0) + 1}",
                **({"review_note": r["review_of"]} if r.get("review_of") else {})}

    @ctx.tool("reply_threads", "Answer the threads of a code discussion batch: one reply per thread",
              {"batch_id": {"type": "string"},
               "replies": {"type": "array", "items": {"type": "object", "properties": {
                   "thread_id": {"type": "string"}, "text": {"type": "string"},
                   "status": NOTE_STATUS, "severity": NOTE_SEVERITY, "meta": {"type": "object"}},
                   "required": ["thread_id", "text"]}}},
              required=["replies"])
    async def reply_threads(args, call):
        return await s.threads.reply(args["replies"], args.get("batch_id"), call.session_id)

    @ctx.tool("threads_list", "Discussion threads (default: of your session)", {"session": {"type": "string"},
                                                                                  "file": {"type": "string"},
                                                                                  "status": {"type": "string"}})
    async def threads_list(args, call):
        rows = await s.threads.list(_session(args, call), args.get("file"), args.get("status"))
        return [{k: r.get(k) for k in ("id", "number", "title", "anchor", "status", "severity", "branch", "updated_at")}
                for r in rows]

    @ctx.tool("code_note_add", "Put a code note (a discussion thread) on lines of a file for the user: it shows in "
              "their IDE at those lines and in its Code Notes panel; they answer it there. file: relative to the "
              "repository (or absolute); line / end_line: 1-based. review_note: the review note (a pull request's "
              "comment, review_notes lists them) this note talks over with the user - its place is the comment's "
              "when file / line are left out", {
                  "review_note": {"type": "string", "description": "a review note's thread id"},
                  "file": {"type": "string"}, "line": {"type": "integer"}, "end_line": {"type": "integer"},
                  "text": {"type": "string"}, "title": {"type": "string"}, "workspace": {"type": "string",
                  "description": "the worktree folder (default: your session's folder)"},
                  "severity": NOTE_SEVERITY, "number": {"type": "integer", "description":
                  "its number (#N) in the branch's code notes, if you number them yourself: it must be free - a "
                  "number stays with its note for good, withdrawn or deleted too; default: the next one"}},
              required=["text"])
    async def code_note_add(args, call):
        rid = args.get("review_note")
        if rid:
            ra = (await _review_thread(rid)).get("anchor") or {}
            if not args.get("file") and ra.get("file"):
                args = {**args, "file": ra["file"], "line": (ra.get("start") or {}).get("line", 0) + 1,
                        "end_line": (ra.get("end") or ra.get("start") or {}).get("line", 0) + 1}
        if not args.get("file") or not args.get("line"):
            raise ValueError("file and line: where the note goes" + (" (the review note has no place in the code)" if rid else ""))
        sess = await s.sessions.resolve(call.session_id) if call.session_id else None
        ws = args.get("workspace") or (sess or {}).get("cwd")
        if not ws:
            raise ValueError("no workspace: pass the worktree folder")
        from nspace.code.git import current_branch, worktree_info
        root, f = ws, args["file"].replace("\\", "/")
        try:
            root = (await worktree_info(ws)).root
        except Exception:  # noqa: BLE001 - not a git folder: the folder itself
            pass
        rp = str(root).replace("\\", "/").rstrip("/")
        if f.lower().startswith(rp.lower() + "/"):
            f = f[len(rp) + 1:]
        line, end = int(args["line"]), int(args.get("end_line") or args["line"])
        snippet = ""
        try:
            with open(f"{rp}/{f}", encoding="utf-8", errors="replace") as fh:
                snippet = "".join(fh.readlines()[line - 1:end])[:4000]
        except OSError:
            pass
        branch = await current_branch(str(root)) or "_nobranch"
        t = await s.threads.create(anchor={"file": f, "start": {"line": line - 1}, "end": {"line": end - 1},
                                           "snippet": snippet, "branch": branch},
                                   session=call.session_id, frontend_id="agent", title=args.get("title"),
                                   workspace=str(root), branch=branch, number=args.get("number"),
                                   severity=args.get("severity"), extra={"review_of": rid} if rid else None)
        await s.threads.add_message(t["id"], "agent", args["text"])
        return {"thread_id": t["id"], "number": t["number"], "file": f, "line": line, "branch": branch,
                **({"review_note": rid} if rid else {})}

    @ctx.tool("thread_message", "Add your message to an existing code note / discussion thread (the user sees it in "
              "the IDE); to answer a batch use reply_threads", {"thread_id": {"type": "string"}, "text": {"type": "string"},
                                                                 "status": NOTE_STATUS},
              required=["thread_id", "text"])
    async def thread_message(args, call):
        m = await s.threads.add_message(args["thread_id"], "agent", args["text"])
        if args.get("status"):
            await s.threads.set_status(args["thread_id"], args["status"], "agent")
        return {"thread_id": args["thread_id"], "message": m["id"]}

    @ctx.tool("notes_set", "Set the status and/or severity of code notes and review notes (the user sees them in the "
              "IDE's CodeNotes panel and can change them too). A note's number never changes.",
              {"items": {"type": "array", "items": {"type": "object", "properties": {
                  "thread_id": {"type": "string"}, "status": NOTE_STATUS, "severity": NOTE_SEVERITY,
                  "review_note": {"type": ["string", "null"], "description": "a code note: the review note it talks "
                                  "over (its thread id); null: none"}},
                  "required": ["thread_id"]}}}, required=["items"])
    async def notes_set(args, call):
        out = []
        for it in args["items"]:
            tid = it["thread_id"]
            if tid not in s.threads.index:
                raise ValueError(f"no note {tid}")
            if it.get("status"):
                await s.threads.set_status(tid, it["status"], "agent")
            if "severity" in it:
                await s.threads.set_severity(tid, it["severity"], "agent")
            if "review_note" in it:
                await s.threads.set_review_of(tid, it["review_note"] or None)
            out.append(_note_row(s.threads.index[tid]))
        return out

    @ctx.tool("code_notes", "The code notes of a worktree's branch (its repository's), by number, with their "
              "status, severity and messages", {
                  "workspace": {"type": "string", "description": "the worktree folder (default: your session's folder)"},
                  "branch": {"type": "string", "description": "default: the worktree's current branch"},
                  "active_only": {"type": "boolean", "description": "only the ones still to deal with: new, replied, "
                                                                     "ignored"}})
    async def code_notes(args, call):
        sess = await s.sessions.resolve(call.session_id) if call.session_id else None
        ws = args.get("workspace") or (sess or {}).get("cwd")
        if not ws:
            raise ValueError("no workspace: pass the worktree folder")
        from nspace.code.git import current_branch
        branch = args.get("branch") or await current_branch(ws) or "_nobranch"
        rows = await s.threads.list(None, None, None, 10000, ws, branch, True, "code",
                                    active=bool(args.get("active_only")))
        rows.sort(key=lambda r: r.get("number") or 0)
        return [{**_note_row(r), "messages": [{"id": m["id"], "who": m.get("author") or m["role"], "text": m["text"],
                                               **({"pending": True} if m.get("draft") else {})}
                                              for m in r.get("messages") or []]} for r in rows]

    # review notes (a plugin's: a pull request's comments): the agent drafts answers - pending, as the user's are; the
    # user reads them in the IDE (CodeNotes → Review pending) and sends them; the plugin gets review.reply then
    async def _review_thread(tid: str) -> dict:
        t = s.threads.index.get(tid)
        if not t or t.get("kind") != "review":
            raise ValueError(f"{tid} is not a review note (review_notes lists them)")
        return t

    @ctx.tool("review_notes", "The review notes (a pull request's review comments a plugin collected) of a worktree's "
              "repository and branch, with their messages; pending messages are answers not sent yet", {
                  "workspace": {"type": "string", "description": "the worktree folder (default: your session's folder)"},
                  "branch": {"type": "string", "description": "default: the worktree's current branch"},
                  "pending_only": {"type": "boolean"},
                  "active_only": {"type": "boolean", "description": "only the ones still to deal with: new, replied, "
                                                                     "ignored"}})
    async def review_notes(args, call):
        sess = await s.sessions.resolve(call.session_id) if call.session_id else None
        ws = args.get("workspace") or (sess or {}).get("cwd")
        if not ws:
            raise ValueError("no workspace: pass the worktree folder")
        from nspace.code.git import current_branch, git
        branch = args.get("branch") or await current_branch(ws) or "_nobranch"
        out = await git(ws, "remote", "-v", check=False)
        remotes = sorted({ln.split()[1] for ln in out.decode(errors="replace").splitlines() if len(ln.split()) >= 2})
        rows = await s.threads.list(None, None, None, 1000, None, branch, True, "review", remotes,
                                    active=bool(args.get("active_only"))) if remotes else []
        if args.get("pending_only"):
            rows = [r for r in rows if r.get("pending")]
        rows.sort(key=lambda r: r.get("number") or 0)
        about = {}                                  # the code notes that talk each one over with the user
        for h in s.threads.index.values():
            if h.get("review_of") and h.get("status") != "deleted":
                about.setdefault(h["review_of"], []).append(h["id"])
        return [{**_note_row(r), "source": r.get("source"), "url": r.get("url"),
                 **({"code_notes": about[r["id"]]} if r["id"] in about else {}),
                 "messages": [{"id": m["id"], "who": m.get("author") or m["role"], "text": m["text"],
                               **({"pending": True} if m.get("draft") else {})} for m in r.get("messages") or []]}
                for r in rows]

    @ctx.tool("review_reply_draft", "Draft an answer to a review note: it waits (pending) in the user's IDE until they "
              "send it; review_draft_edit / review_draft_delete change it before that",
              {"thread_id": {"type": "string"}, "text": {"type": "string"}}, required=["thread_id", "text"])
    async def review_reply_draft(args, call):
        await _review_thread(args["thread_id"])
        m = await s.threads.add_message(args["thread_id"], "agent", args["text"], {"drafted_by": call.session_id},
                                        draft=True)
        return {"thread_id": args["thread_id"], "message_id": m["id"], "pending": True}

    @ctx.tool("review_draft_edit", "Change a pending (not sent) answer to a review note",
              {"thread_id": {"type": "string"}, "message_id": {"type": "integer"}, "text": {"type": "string"}},
              required=["thread_id", "message_id", "text"])
    async def review_draft_edit(args, call):
        await _review_thread(args["thread_id"])
        await s.threads.edit_draft(args["thread_id"], int(args["message_id"]), args["text"])
        return "ok"

    @ctx.tool("review_draft_delete", "Delete a pending (not sent) answer to a review note",
              {"thread_id": {"type": "string"}, "message_id": {"type": "integer"}},
              required=["thread_id", "message_id"])
    async def review_draft_delete(args, call):
        await _review_thread(args["thread_id"])
        await s.threads.drop_draft(args["thread_id"], int(args["message_id"]))
        return "ok"

    @ctx.tool("thread_get", "A thread with all its messages", {"id": {"type": "string"}}, required=["id"])
    async def thread_get(args, call):
        return await s.threads.get(args["id"])
