"""Tickets: the user's own board of the tickets they care about (ui.js: a screen of its own, Ctrl+Alt+T).

Not a tracker: the tracker's data comes from collectors (tickets, prs, ticket_sessions, people); this plugin decides
which of those tickets are the user's, shows them by status (columns) and person (lanes), and keeps what no tracker
has - the user's sub-status of a ticket, auto-fix, the attention queue ("needs a reaction"). The tables are in the
database patch p0003 (`ticket_*`, `attention_queue`); everything in them is the user's configuration, filled by the
user's agent (skill `nspace-tickets`), nothing is hard-coded.

A ticket is on the board when any of these holds (and the user has not hidden it):
  - its assignee is the user (people.is_me, or [plugins.tickets] me = [...]);
  - a reason in ticket_tracks (a collector, the user, a tracker filter: source filter:<id>);
  - a session is linked to it (ticket_sessions: a session whose name has the key);
  - it is in the attention queue; tickets.tracked is set (older collectors).

Events for other plugins (collectors and actors):
  tickets.filter.run     {filter}        a tracker filter to run: track what it finds with source filter:<id>
  tickets.describe.request {key}         the ticket's description is wanted: put markdown into tickets.data.description_md
  tickets.autofix.needed {key, pr, ci_state, sessions}   a ticket with auto-fix on has a failed CI
  tickets.queue.changed / tickets.state.changed / tickets.config.changed

rpc (the window; the agent: plugin_call('tickets', ...)):
  board {filter?, person?}  ticket {key}  describe {key}  send {key, text, session?}  run_action {id, key}
  queue  queue_add {key, reason, actions?, source?, dedupe?}  queue_move {id, to: top|bottom}  queue_seen {id | key}
  track {key, source, reason?, ref?, ttl?}  untrack {key, source}  hide {key, hidden}
  set_state {key, substatus?, note?, renew?, autofix?}  reconcile
  candidates  candidate {id}  candidate_add {title, body?, source?, url?, project?, actions?, data?, dedupe?}
  candidate_set {id, status: open|dismissed|done, ticket_key?}

Ticket candidates: a plugin found something that may deserve a ticket (an alert, a failed nightly build, a chat
message); the window lists them under "Ticket candidates", shows the body and the plugin's own buttons.

The attention queue is a state machine over the sub-status (see needs_reaction): a ticket is in it while its sub-status
is not quiet (ticket_substatuses.quiet is the white list) and the user has not marked it seen since the sub-status was
set or renewed; manual items (queue_add) stay until seen. Every step is in ticket_substatus_log.
  config  config_set {table, rows, replace?}  config_delete {table, id}  filter_save {...}  filter_run {id}
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from nspace.db import dumps

NAME = "tickets"
DESCRIPTION = "the user's ticket board: followed tickets, sub-statuses, the attention queue"
MODES = ("full",)
DEFAULTS = {
    "me": [],               # the user's ids in trackers (login, email, name); people.is_me is used as well
    # a link that opens an agent session outside nspace: {id} (session id), {app_id} (the desktop app's id), {cwd}
    "session_url": "",
    "ci_failed": ["failed", "failure", "error", "red"],
    "font_size": 14,        # the Tickets screen's font, px (Settings -> Appearance or Ctrl+wheel over it overrides it)
}

CONFIG = {  # table -> (columns other than id/updated_at, JSON columns)
    "columns": ("ticket_columns", ("title", "statuses", "color", "sort"), ("statuses",)),
    "substatuses": ("ticket_substatuses", ("title", "color", "quiet", "description", "sort"), ()),
    "fields": ("ticket_fields", ("title", "path", "on_card", "colors", "sort"), ("colors",)),
    "filters": ("ticket_filters", ("title", "kind", "rules", "tracker", "query", "view", "sort"), ("rules",)),
    "actions": ("ticket_actions", ("title", "kind", "target", "args", "color", "place", "rules", "sort"), ("args", "rules")),
}
TICKET_COLS = ("key", "tracker", "title", "status", "type", "priority", "assignee", "reporter", "component", "epic", "url",
               "tracked")
AGENT_COLOR = "#8b5cf6"


def _j(v: Any, dflt: Any = None) -> Any:
    if v is None or v == "":
        return dflt
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return dflt


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or f"x{int(time.time())}"


def get_path(card: dict, path: str) -> Any:
    """A field of a ticket by its path: a tickets column, data.<a>.<b>, state.<col>, or a card key."""
    cur: Any = card
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def passes(card: dict, rules: list | None) -> bool:
    """Every rule holds: {field, op: eq|ne|in|nin|contains|empty|set, value}. Strings are compared case ignored;
    a list field (sources) holds when any of its items does."""
    for r in rules or []:
        v = get_path(card, r.get("field") or "")
        op, want = r.get("op") or "eq", r.get("value")
        vals = v if isinstance(v, list) else [v]
        low = lambda x: str(x).lower() if x is not None else None          # noqa: E731
        if op == "empty":
            ok = v in (None, "", []) or v is False
        elif op == "set":
            ok = v not in (None, "", []) and v is not False
        elif op in ("in", "nin"):
            ws = {low(w) for w in (want if isinstance(want, list) else [want])}
            ok = any(low(x) in ws for x in vals)
            ok = ok if op == "in" else not ok
        elif op == "contains":
            ok = any(want is not None and str(want).lower() in str(x or "").lower() for x in vals)
        elif op == "ne":
            ok = all(low(x) != low(want) for x in vals)
        else:
            ok = any(low(x) == low(want) for x in vals)
        if not ok:
            return False
    return True


def fill(template: str, card: dict) -> str:
    """{key} {title} {url} {status} {substatus} {reason} {assignee} {data.x} in a template."""
    def sub(m):
        v = get_path(card, m.group(1))
        return "" if v is None else str(v)
    return re.sub(r"\{([a-zA-Z_][\w.]*)\}", sub, template or "")


def fill_args(v: Any, card: dict) -> Any:
    if isinstance(v, str):
        return fill(v, card)
    if isinstance(v, list):
        return [fill_args(x, card) for x in v]
    if isinstance(v, dict):
        return {k: fill_args(x, card) for k, x in v.items()}
    return v


def setup(ctx):
    s = ctx.service
    db = s.db

    # ------------------------------------------------------------------ configuration
    async def config_rows(name: str) -> list[dict]:
        table, cols, js = CONFIG[name]
        rows = await db.aquery(f"SELECT * FROM {table} ORDER BY sort, id")
        for r in rows:
            for c in js:
                r[c] = _j(r.get(c), [] if c in ("statuses", "rules") else {} if c in ("colors", "args") else None)
        return rows

    async def config_all() -> dict:
        return {k: await config_rows(k) for k in CONFIG}

    @ctx.rpc("config")
    async def config(args, call):
        return {**await config_all(), "me": await me_ids(), "session_url": bool(ctx.config.get("session_url")),
                "font_size": ctx.config.get("font_size")}

    @ctx.rpc("config_set")
    async def config_set(args, call):
        """Write rows of a configuration table (columns | substatuses | fields | filters | actions); rows without an id
        get one from their title; replace=true removes the rows not given."""
        name = args["table"]
        if name not in CONFIG:
            raise ValueError(f"no table {name} (there is: {', '.join(CONFIG)})")
        table, cols, js = CONFIG[name]
        rows = args.get("rows") or []
        now = time.time()

        def w(c):
            ids = []
            for i, r in enumerate(rows):
                rid = r.get("id") or _slug(r.get("title") or "")
                ids.append(rid)
                vals = {k: (dumps(r[k]) if k in js and not isinstance(r[k], str) else r[k]) for k in cols if k in r}
                if "sort" in cols and "sort" not in vals:
                    vals["sort"] = i
                if name == "columns" and "statuses" not in vals:
                    vals["statuses"] = dumps([r.get("title") or rid])
                old = c.execute(f"SELECT id FROM {table} WHERE id = ?", (rid,)).fetchone()
                if old:
                    if vals:
                        c.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in vals)}, updated_at = ? WHERE id = ?",
                                  (*vals.values(), now, rid))
                else:
                    if "title" in cols and not vals.get("title"):
                        vals["title"] = rid
                    names = ["id", *vals, "updated_at"]
                    c.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                              (rid, *vals.values(), now))
            if args.get("replace"):
                c.execute(f"DELETE FROM {table} WHERE id NOT IN ({', '.join('?' * len(ids)) or 'NULL'})", ids)
            return ids
        ids = await db.awrite(w)
        await changed("config", {"table": name})
        if name == "substatuses":            # the white list changed: the queue follows
            await reconcile_all()
        return {"ids": ids, name: await config_rows(name)}

    @ctx.rpc("config_delete")
    async def config_delete(args, call):
        table = CONFIG[args["table"]][0]
        await db.aexecute(f"DELETE FROM {table} WHERE id = ?", (args["id"],))
        await changed("config", {"table": args["table"]})
        if args["table"] == "substatuses":
            await reconcile_all()
        return {"deleted": args["id"]}

    @ctx.rpc("filter_save")
    async def filter_save(args, call):
        """A quick filter: {id?, title, kind: local, rules} or {title, kind: tracker, tracker, query}; view: board (the
        board narrowed by it) | list (a list of the tickets it selects). A tracker filter is run at once: the event
        tickets.filter.run asks the collector of that tracker."""
        row = {k: args[k] for k in ("id", "title", "kind", "rules", "tracker", "query", "view", "sort") if k in args}
        row.setdefault("kind", "tracker" if args.get("query") else "local")
        r = await config_set({"table": "filters", "rows": [row]}, call)
        fid = r["ids"][0]
        if row["kind"] == "tracker":
            await filter_run({"id": fid}, call)
        return next(f for f in r["filters"] if f["id"] == fid)

    @ctx.rpc("filter_run")
    async def filter_run(args, call):
        f = next((x for x in await config_rows("filters") if x["id"] == args["id"]), None)
        if not f:
            raise KeyError(f"no filter {args['id']}")
        await db.aexecute("UPDATE ticket_filters SET last_run = ?, last_error = NULL WHERE id = ?", (time.time(), f["id"]))
        await ctx.emit("tickets.filter.run", {"filter": f, "source": f"filter:{f['id']}"})
        return {"asked": True, "source": f"filter:{f['id']}"}

    # ------------------------------------------------------------------ who the user is
    async def me_ids() -> list[str]:
        ids = {str(x).lower() for x in ctx.config.get("me") or [] if x}
        for p in await db.aquery("SELECT id, name, email, github, jira FROM people WHERE is_me = 1"):
            ids |= {str(v).lower() for v in p.values() if v}
        return sorted(ids)

    async def people() -> dict[str, dict]:
        """Every id a person is known by (id, jira, github, email, name; lower case) -> the person."""
        out = {}
        for p in await db.aquery("SELECT id, name, email, team_id, github, jira, is_me FROM people"):
            for k in ("id", "jira", "github", "email", "name"):
                if p.get(k):
                    out[str(p[k]).lower()] = p
        return out

    # ------------------------------------------------------------------ the board
    async def interesting() -> list[dict]:
        """The tickets on the user's board, each with its state, reasons, sessions and queue items."""
        mine = await me_ids()
        now = time.time()

        def q(c):
            keys: dict[str, list[dict]] = {}

            def add(k, src, reason=None, ref=None):
                if k:
                    keys.setdefault(k, []).append({"source": src, "reason": reason, "ref": ref})
            if mine:
                for r in c.execute(f"SELECT key FROM tickets WHERE lower(assignee) IN ({', '.join('?' * len(mine))})", mine):
                    add(r[0], "mine", "assigned to you")
            for r in c.execute("SELECT ticket_key, source, reason, ref FROM ticket_tracks"
                               " WHERE expires_at IS NULL OR expires_at > ?", (now,)):
                add(*r)
            for r in c.execute("SELECT t.ticket_key, s.id, s.name FROM ticket_sessions t JOIN sessions s ON s.id = t.session_id"):
                add(r[0], "session", f"session {r[2] or r[1][:8]}", r[1])
            for r in c.execute("SELECT DISTINCT ticket_key FROM attention_queue WHERE status = 'open'"):
                add(r[0], "queue", "in the attention queue")
            for r in c.execute("SELECT key, tracked FROM tickets WHERE tracked IS NOT NULL AND tracked != ''"):
                add(r[0], r[1], r[1])
            if not keys:
                return [], {}, {}, {}
            ks = list(keys)
            ph = ", ".join("?" * len(ks))
            tickets = {r["key"]: dict(r) for r in c.execute(f"SELECT * FROM tickets WHERE key IN ({ph})", ks)}
            state = {r["ticket_key"]: dict(r) for r in c.execute(f"SELECT * FROM ticket_state WHERE ticket_key IN ({ph})", ks)}
            queue = {}
            for r in c.execute(f"SELECT * FROM attention_queue WHERE status = 'open' AND ticket_key IN ({ph}) ORDER BY pos", ks):
                queue.setdefault(r["ticket_key"], []).append(dict(r))
            return keys, tickets, state, queue
        keys, tickets, state, queue = await db.aread(q)
        if not keys:
            return []
        out = []
        for k, reasons in keys.items():
            st = state.get(k) or {}
            if st.get("hidden") and not queue.get(k):      # hidden by the user; a new reason (track) unhides it
                continue
            t = tickets.get(k) or {"key": k, "title": None, "status": None}
            seen, uniq = set(), []
            for r in reasons:
                if r["source"] not in seen:
                    seen.add(r["source"])
                    uniq.append(r)
            out.append(card_of(t, st, uniq, queue.get(k) or [], mine))
        return out

    def card_of(t: dict, st: dict, reasons: list[dict], queue: list[dict], mine: list[str]) -> dict:
        data = _j(t.get("data"), {}) or {}
        return {**{c: t.get(c) for c in TICKET_COLS}, "data": data, "known": "title" in t and t.get("title") is not None,
                "state": {"substatus": st.get("substatus"), "note": st.get("note"), "autofix": bool(st.get("autofix")),
                          "hidden": bool(st.get("hidden"))},
                "substatus": st.get("substatus"), "autofix": bool(st.get("autofix")),
                "sources": [r["source"] for r in reasons], "reasons": reasons,
                "reason": "; ".join(r["reason"] or r["source"] for r in reasons),
                "queued": [{"id": q["id"], "reason": q["reason"]} for q in queue],
                "mine": bool(t.get("assignee")) and str(t.get("assignee")).lower() in mine}

    def column_of(status: str | None, columns: list[dict]) -> str | None:
        st = (status or "").lower()
        for c in columns:
            if st in {str(x).lower() for x in c["statuses"] or []}:
                return c["id"]
        return None

    def chips(card: dict, fields: list[dict], place: str) -> list[dict]:
        out = []
        for f in fields:
            if place == "card" and not f.get("on_card"):
                continue
            v = get_path(card, f["path"])
            if v in (None, "", []):
                continue
            colors = f.get("colors") or {}
            out.append({"id": f["id"], "title": f["title"], "value": v if not isinstance(v, (dict, list)) else json.dumps(v),
                        "color": colors.get(str(v)) or colors.get(str(v).lower()) or colors.get("*")})
        return out

    def actions_for(card: dict, actions: list[dict], place: str) -> list[dict]:
        return [{"id": a["id"], "title": a["title"], "kind": a["kind"],
                 "color": a.get("color") or (AGENT_COLOR if a["kind"] == "agent" else None)}
                for a in actions if a.get("place", "both") in (place, "both") and passes(card, a.get("rules"))]

    @ctx.rpc("board")
    async def board(args, call):
        """The board: columns, lanes (the user first, then the team, then others) of cards, the people on it, the
        configuration, the attention queue, the ticket candidates. filter: a quick filter's id (a list filter gives
        `list`: its tickets in one list, whatever their status); person: only that person's tickets."""
        cfg = await config_all()
        cards = await interesting()
        pmap = await people()
        mine = await me_ids()
        me = next((p for k, p in pmap.items() if p.get("is_me")), None)
        team = me.get("team_id") if me else None
        f = next((x for x in cfg["filters"] if x["id"] == args.get("filter")), None) if args.get("filter") else None
        if f and f["kind"] == "tracker":       # what the tracker's query found (a collector tracked it)
            cards = [c for c in cards if f"filter:{f['id']}" in c["sources"]]
        elif f:
            cards = [c for c in cards if passes(c, f.get("rules"))]
        columns = cfg["columns"]
        as_list = bool(f and f.get("view") == "list")
        if not columns:      # no configuration: a column per status, in the order they come
            names = []
            for c in cards:
                if (c["status"] or "") not in names:
                    names.append(c["status"] or "")
            columns = [{"id": n or "-", "title": n or "No status", "statuses": [n], "color": None} for n in names]
        lanes: dict[str, dict] = {}
        everyone: dict[str, dict] = {}
        for c in cards:
            c["column"] = column_of(c["status"], columns)
            if c["column"] is None and not as_list:   # a status no column takes: not on the board (done, closed...)
                continue
            who = str(c["assignee"] or "").lower()
            p = pmap.get(who)
            pid = (p or {}).get("id") or c["assignee"] or ""
            name = (p or {}).get("name") or c["assignee"] or "Unassigned"
            is_me = bool(who and who in mine)
            rank = 0 if is_me else 1 if p and team and p.get("team_id") == team else 2 if pid else 3
            everyone.setdefault(pid, {"id": pid, "name": name, "me": is_me, "rank": rank, "count": 0})["count"] += 1
            if args.get("person") is not None and args["person"] != pid:
                continue
            c["fields"] = chips(c, cfg["fields"], "card")
            c["actions"] = actions_for(c, cfg["actions"], "card")
            lane = lanes.setdefault(pid, {"id": pid, "name": name, "me": is_me, "rank": rank, "tickets": []})
            lane["tickets"].append(c)
        order = lambda x: (x["rank"], x["name"].lower())     # noqa: E731
        lanes_sorted = sorted(lanes.values(), key=order)
        listed = None
        if as_list:           # one list: queued first, then the user's, then by person; the lane's name on each
            listed = [{**t, "assignee_name": ln["name"], "lane_me": ln["me"]} for ln in lanes_sorted for t in ln["tickets"]]
            listed.sort(key=lambda t: (not t["queued"], not t["lane_me"]))
        return {"columns": [{k: c.get(k) for k in ("id", "title", "color")} for c in columns],
                "lanes": [] if as_list else lanes_sorted, "list": listed, "view": "list" if as_list else "board",
                "people": sorted(everyone.values(), key=order),
                "filters": cfg["filters"], "substatuses": cfg["substatuses"],
                "queue": await queue_list(), "candidates": await candidate_list(),
                "filter": args.get("filter"), "person": args.get("person"),
                "configured": bool(cfg["columns"])}

    @ctx.rpc("ticket")
    async def ticket(args, call):
        """Everything about one ticket for its window."""
        key = args["key"]
        cfg = await config_all()
        mine = await me_ids()
        card = next((c for c in await interesting() if c["key"] == key), None)
        if card is None:
            t = await db.aone("SELECT * FROM tickets WHERE key = ?", (key,)) or {"key": key}
            st = await db.aone("SELECT * FROM ticket_state WHERE ticket_key = ?", (key,)) or {}
            card = card_of(t, st, [], [], mine)
        prs = await db.aquery("SELECT * FROM prs WHERE ticket_key = ? ORDER BY updated_at DESC", (key,))
        sess = await db.aquery("SELECT s.id, s.name, s.agent, s.cwd, s.branch, s.last_seen, s.data, t.role FROM ticket_sessions t"
                               " JOIN sessions s ON s.id = t.session_id WHERE t.ticket_key = ? ORDER BY s.last_seen DESC", (key,))
        tmpl = ctx.config.get("session_url") or ""
        sessions = []
        for x in sess:
            d = _j(x.get("data"), {}) or {}
            app_id = d.get("app_id") or ""
            url = tmpl.replace("{id}", x["id"]).replace("{app_id}", app_id).replace("{cwd}", x.get("cwd") or "") if tmpl else None
            sessions.append({"id": x["id"], "name": d.get("app_title") or x.get("name") or x["id"][:8], "agent": x.get("agent"),
                             "cwd": x.get("cwd"), "branch": x.get("branch"), "last_seen": x.get("last_seen"),
                             "active": bool(x.get("last_seen") and time.time() - x["last_seen"] < 120), "url": url})
        queue = await db.aquery("SELECT * FROM attention_queue WHERE ticket_key = ? AND status = 'open' ORDER BY pos", (key,))
        history = await db.aquery("SELECT event, from_sub, to_sub, note, source, at FROM ticket_substatus_log"
                                  " WHERE ticket_key = ? ORDER BY id DESC LIMIT 30", (key,))
        data = card.get("data") or {}
        who = (await people()).get(str(card.get("assignee") or "").lower()) or {}
        return {**card, "assignee_name": who.get("name") or card.get("assignee"), "fields": chips(card, cfg["fields"], "modal"), "actions": actions_for(card, cfg["actions"], "modal"),
                "prs": [{k: p.get(k) for k in ("id", "title", "state", "url", "ci_state", "review_state", "author", "branch")}
                        for p in prs],
                "sessions": sessions, "queue": [{**q, "actions": _j(q.get("actions"), [])} for q in queue],
                "substatuses": cfg["substatuses"], "history": history,
                "description": data.get("description_md") or data.get("description")}

    @ctx.rpc("describe")
    async def describe(args, call):
        """The ticket's description as markdown; when no collector put it yet, ask them (tickets.describe.request)."""
        t = await db.aone("SELECT data FROM tickets WHERE key = ?", (args["key"],))
        d = _j((t or {}).get("data"), {}) or {}
        md = d.get("description_md") or d.get("description")
        if md is None or args.get("refresh"):
            await ctx.emit("tickets.describe.request", {"key": args["key"]})
        return {"markdown": md, "requested": md is None or bool(args.get("refresh"))}

    # ------------------------------------------------------------------ the attention queue: a state machine
    # Two kinds of items. substatus: kept by the ticket's sub-status - a ticket whose sub-status is not quiet (the
    # white list of ticket_substatuses.quiet) is in the queue until the user marks it seen; seen holds until the
    # sub-status changes or a collector renews it (new information in the same sub-status); a quiet sub-status (or
    # none) takes it out. manual: queued by the user or a plugin with a reason; seen takes it out.
    # Every step goes to ticket_substatus_log: set | renew | queued | seen | left.
    def log_sync(c, key: str, event: str, from_sub=None, to_sub=None, note=None, source=None) -> None:
        c.execute("INSERT INTO ticket_substatus_log (ticket_key, event, from_sub, to_sub, note, source, at)"
                  " VALUES (?,?,?,?,?,?,?)", (key, event, from_sub, to_sub, note, source, time.time()))

    def bottom_sync(c, top: bool = False) -> float:
        lo, hi = c.execute("SELECT MIN(pos), MAX(pos) FROM attention_queue WHERE status = 'open'").fetchone()
        return ((lo or 0) - 1) if top else ((hi or 0) + 1)

    def needs_reaction(st: dict | None, subs: dict) -> bool:
        """The rule: a sub-status that is not quiet (an unknown one is loud: nothing is missed), not seen since it was set."""
        sub = (st or {}).get("substatus")
        if not sub or (subs.get(sub) or {}).get("quiet"):
            return False
        return st.get("seen_at") is None or st["seen_at"] < (st.get("substatus_at") or 0)

    def reconcile_sync(c, key: str, source: str | None = None) -> str | None:
        """Make the ticket's substatus item match the rule. Returns queued | left | None."""
        subs = {r["id"]: dict(r) for r in c.execute("SELECT * FROM ticket_substatuses")}
        r = c.execute("SELECT * FROM ticket_state WHERE ticket_key = ?", (key,)).fetchone()
        st = dict(r) if r else None
        item = c.execute("SELECT id, reason FROM attention_queue WHERE ticket_key = ? AND kind = 'substatus'"
                         " AND status = 'open'", (key,)).fetchone()
        if needs_reaction(st, subs):
            sub = subs.get(st["substatus"]) or {}
            reason = st.get("note") or sub.get("title") or st["substatus"]
            if item is None:
                c.execute("INSERT INTO attention_queue (ticket_key, reason, kind, source, pos, created_at)"
                          " VALUES (?,?,'substatus',?,?,?)", (key, reason, source or "substatus", bottom_sync(c), time.time()))
                log_sync(c, key, "queued", to_sub=st["substatus"], note=reason, source=source)
                return "queued"
            if item[1] != reason:
                c.execute("UPDATE attention_queue SET reason = ? WHERE id = ?", (reason, item[0]))
            return None
        if item is not None:
            c.execute("UPDATE attention_queue SET status = 'resolved', seen_at = ? WHERE id = ?", (time.time(), item[0]))
            log_sync(c, key, "left", from_sub=(st or {}).get("substatus"), note="quiet sub-status" if (st or {}).get("substatus")
                     else "no sub-status", source=source)
            return "left"
        return None

    async def reconcile_all(source: str = "config") -> int:
        def w(c):
            keys = {r[0] for r in c.execute("SELECT ticket_key FROM ticket_state WHERE substatus IS NOT NULL")}
            keys |= {r[0] for r in c.execute("SELECT ticket_key FROM attention_queue WHERE kind = 'substatus' AND status = 'open'")}
            return sum(1 for k in keys if reconcile_sync(c, k, source))
        n = await db.awrite(w)
        if n:
            await changed("queue", {"reconciled": n})
        return n

    @ctx.rpc("reconcile")
    async def reconcile(args, call):
        """Bring the queue in line with the sub-statuses (after the white list changed, or to repair)."""
        return {"changed": await reconcile_all(args.get("source") or "user")}

    async def queue_list() -> list[dict]:
        rows = await db.aquery("SELECT q.*, t.title, t.status, t.url, s.substatus, ss.title AS substatus_title,"
                               " ss.color AS substatus_color FROM attention_queue q LEFT JOIN tickets t ON t.key = q.ticket_key"
                               " LEFT JOIN ticket_state s ON s.ticket_key = q.ticket_key"
                               " LEFT JOIN ticket_substatuses ss ON ss.id = s.substatus"
                               " WHERE q.status = 'open' ORDER BY q.pos, q.id")
        for r in rows:
            r["actions"] = _j(r.get("actions"), [])
        return rows

    @ctx.rpc("queue")
    async def queue(args, call):
        return {"queue": await queue_list()}

    async def queue_add_(key: str, reason: str, source: str = "user", actions: list | None = None,
                         dedupe: str | None = None, top: bool = False) -> dict:
        """A manual item: the user or a plugin queues a ticket with a reason (no sub-status needed)."""
        key = key.strip()
        if not key or not (reason or "").strip():
            raise ValueError("a ticket and a reason are needed")

        def w(c):
            if dedupe:
                old = c.execute("SELECT id FROM attention_queue WHERE ticket_key = ? AND dedupe = ? AND status = 'open'",
                                (key, dedupe)).fetchone()
                if old:
                    c.execute("UPDATE attention_queue SET reason = ?, actions = ? WHERE id = ?", (reason, dumps(actions), old[0]))
                    return old[0], False
            cur = c.execute("INSERT INTO attention_queue (ticket_key, reason, kind, source, actions, dedupe, pos, created_at)"
                            " VALUES (?,?,'manual',?,?,?,?,?)",
                            (key, reason.strip(), source, dumps(actions), dedupe, bottom_sync(c, top), time.time()))
            log_sync(c, key, "queued", note=reason.strip(), source=source)
            return cur.lastrowid, True
        qid, new = await db.awrite(w)
        await changed("queue", {"key": key, "id": qid})
        return {"id": qid, "added": new}

    @ctx.rpc("queue_add")
    async def queue_add(args, call):
        return await queue_add_(args["key"], args.get("reason") or "", args.get("source") or (call.session_id or "user"),
                                args.get("actions"), args.get("dedupe"), bool(args.get("top")))

    @ctx.rpc("queue_move")
    async def queue_move(args, call):
        top = (args.get("to") or "bottom") == "top"
        await db.awrite(lambda c: c.execute("UPDATE attention_queue SET pos = ? WHERE id = ?", (bottom_sync(c, top), args["id"])))
        await changed("queue", {"id": args["id"]})
        return {"queue": await queue_list()}

    @ctx.rpc("queue_seen")
    async def queue_seen(args, call):
        """Seen: off the queue (one item by id, or every item of a ticket by key). A substatus item stays away until the
        ticket's sub-status changes or is renewed."""
        source = args.get("source") or call.session_id or "user"

        def w(c):
            if args.get("id") is not None:
                rows = c.execute("SELECT * FROM attention_queue WHERE id = ? AND status = 'open'", (args["id"],)).fetchall()
            else:
                rows = c.execute("SELECT * FROM attention_queue WHERE ticket_key = ? AND status = 'open'", (args["key"],)).fetchall()
            now = time.time()
            for r in rows:
                c.execute("UPDATE attention_queue SET status = 'seen', seen_at = ? WHERE id = ?", (now, r["id"]))
                sub = None
                if r["kind"] == "substatus":
                    c.execute("UPDATE ticket_state SET seen_at = ? WHERE ticket_key = ?", (now, r["ticket_key"]))
                    sub = (c.execute("SELECT substatus FROM ticket_state WHERE ticket_key = ?", (r["ticket_key"],)).fetchone() or [None])[0]
                log_sync(c, r["ticket_key"], "seen", from_sub=sub, to_sub=sub, note=r["reason"], source=source)
            return len(rows)
        n = await db.awrite(w)
        await changed("queue", {"key": args.get("key"), "id": args.get("id")})
        return {"seen": n}

    # ------------------------------------------------------------------ why a ticket is followed, the user's state
    async def track_(key: str, source: str, reason: str | None = None, ref: str | None = None, ttl: float | None = None):
        now = time.time()
        await db.aexecute("INSERT INTO ticket_tracks (ticket_key, source, reason, ref, created_at, updated_at, expires_at)"
                          " VALUES (?,?,?,?,?,?,?) ON CONFLICT(ticket_key, source) DO UPDATE SET reason = excluded.reason,"
                          " ref = excluded.ref, updated_at = excluded.updated_at, expires_at = excluded.expires_at",
                          (key, source, reason, ref, now, now, now + ttl if ttl else None))
        # a new reason brings back a ticket the user hid
        await db.aexecute("UPDATE ticket_state SET hidden = 0 WHERE ticket_key = ? AND hidden = 1"
                          " AND ? NOT IN ('mine', 'session')", (key, source))
        await changed("board", {"key": key})

    @ctx.rpc("track")
    async def track(args, call):
        await track_(args["key"], args.get("source") or "watch", args.get("reason"), args.get("ref"), args.get("ttl"))
        return {"tracked": args["key"]}

    @ctx.rpc("untrack")
    async def untrack(args, call):
        n = await db.aexecute("DELETE FROM ticket_tracks WHERE ticket_key = ? AND source = ?", (args["key"], args["source"]))
        await changed("board", {"key": args["key"]})
        return {"removed": n}

    async def set_state_(key: str, renew: bool = False, source: str | None = None, **vals) -> dict:
        """Write the user's state; a sub-status change (or renew) is a step of the state machine: logged, and the
        queue follows it in the same transaction."""
        vals = {k: v for k, v in vals.items() if v is not None or k in ("substatus", "note")}

        def w(c):
            r = c.execute("SELECT * FROM ticket_state WHERE ticket_key = ?", (key,)).fetchone()
            old = dict(r) if r else {}
            if not r:
                c.execute("INSERT INTO ticket_state (ticket_key, updated_at) VALUES (?, ?)", (key, time.time()))
            v = dict(vals)
            step = None
            if "substatus" in v and (v["substatus"] != old.get("substatus") or renew):
                step = "set" if v["substatus"] != old.get("substatus") else "renew"
                v["substatus_at"] = time.time()
            elif renew and old.get("substatus"):
                step, v["substatus_at"] = "renew", time.time()
            if v:
                c.execute(f"UPDATE ticket_state SET {', '.join(f'{k} = ?' for k in v)}, updated_at = ? WHERE ticket_key = ?",
                          (*v.values(), time.time(), key))
            if step:
                log_sync(c, key, step, old.get("substatus"), v.get("substatus", old.get("substatus")),
                         v.get("note", old.get("note")), source)
            moved = reconcile_sync(c, key, source)
            return old, step, moved
        old, step, moved = await db.awrite(w)
        await ctx.emit("tickets.state.changed", {"key": key, "old": {k: old.get(k) for k in vals}, "new": vals,
                                                 "step": step, "queue": moved})
        await changed("queue" if moved else "board", {"key": key})
        return old

    @ctx.rpc("hide")
    async def hide(args, call):
        await set_state_(args["key"], hidden=1 if args.get("hidden", True) else 0)
        return {"hidden": bool(args.get("hidden", True))}

    @ctx.rpc("set_state")
    async def set_state(args, call):
        """substatus (an id of ticket_substatuses, or null) with a note, autofix; renew=true: new information in the same
        sub-status (a seen ticket comes back to the queue unless the sub-status is quiet). The queue follows the rule
        of needs_reaction: a sub-status that is not quiet, not seen since it was set."""
        key = args["key"]
        vals: dict = {}
        if "substatus" in args:
            vals["substatus"] = args["substatus"] or None
            vals["note"] = args.get("note")
        elif "note" in args:
            vals["note"] = args["note"]
        if "autofix" in args:
            vals["autofix"] = 1 if args["autofix"] else 0
        await set_state_(key, renew=bool(args.get("renew")), source=args.get("source") or call.session_id or "user", **vals)
        return await ticket({"key": key}, call)

    # ------------------------------------------------------------------ talking to the ticket's session, actions
    async def session_of(key: str) -> dict | None:
        return await db.aone("SELECT s.* FROM ticket_sessions t JOIN sessions s ON s.id = t.session_id"
                             " WHERE t.ticket_key = ? ORDER BY s.last_seen DESC LIMIT 1", (key,))

    @ctx.rpc("send")
    async def send(args, call):
        """A message into the ticket's session (the latest one linked to it, or args.session)."""
        text = (args.get("text") or "").strip()
        if not text:
            raise ValueError("an empty message")
        sid = args.get("session") or ((await session_of(args["key"])) or {}).get("id")
        if not sid:
            return {"sent": False, "no_session": True}
        m = await s.sessions.send(sid, text, meta={"source": "nspace-tickets", "ticket": args["key"]}, source="nspace-ide")
        return {"sent": True, "id": m["id"], "session": m["session_id"]}

    @ctx.rpc("open_session")
    async def open_session(args, call):
        """Open an agent session outside nspace by the configured link (session_url: claude://..., a terminal...)."""
        tmpl = ctx.config.get("session_url") or ""
        if not tmpl:
            return {"opened": False, "no_template": True}
        x = await s.sessions.get(args["id"])
        if not x:
            raise KeyError(f"no session {args['id']}")
        d = _j(x.get("data"), {}) or {}
        url = tmpl.replace("{id}", x["id"]).replace("{app_id}", d.get("app_id") or "").replace("{cwd}", x.get("cwd") or "")
        from nspace.agent.claude import open_url
        return {"opened": open_url(url), "url": url}

    @ctx.rpc("run_action")
    async def run_action(args, call):
        """Run a button of a ticket. agent: the prompt into the ticket's session (no session: the window sends it to the
        project's session); tool / rpc: run here; command / url: the window does it (returned to it)."""
        a = next((x for x in await config_rows("actions") if x["id"] == args["id"]), None)
        if not a:
            raise KeyError(f"no action {args['id']}")
        card = await ticket({"key": args["key"]}, call)
        targs = fill_args(a.get("args") or {}, card)
        if a["kind"] == "agent":
            text = fill(a.get("target") or "{key}: {title}", card)
            r = await send({"key": args["key"], "text": text, "session": args.get("session")}, call)
            return {"kind": "agent", **r, "text": text}
        if a["kind"] == "tool":
            return {"kind": "tool", "result": await s.tools.call(a["target"], targs, call)}
        if a["kind"] == "rpc":
            plugin, _, method = (a.get("target") or "").partition(".")
            return {"kind": "rpc", "result": await s.tools.call("plugin_call", {"plugin": plugin, "method": method,
                                                                                "args": targs}, call)}
        if a["kind"] == "url":
            return {"kind": "url", "url": fill(a.get("target") or "", card)}
        return {"kind": "command", "command": a.get("target"), "args": targs}

    # ------------------------------------------------------------------ ticket candidates
    def candidate_row(r: dict) -> dict:
        r = dict(r)
        r["actions"] = [{**a, "color": a.get("color") or (AGENT_COLOR if a.get("kind") == "agent" or a.get("text") else None)}
                        for a in _j(r.get("actions"), []) or []]
        r["data"] = _j(r.get("data"), {})
        return r

    async def candidate_list(status: str = "open") -> list[dict]:
        rows = await db.aquery("SELECT id, title, source, url, project, status, created_at, updated_at FROM ticket_candidates"
                               " WHERE status = ? ORDER BY updated_at DESC, id DESC", (status,))
        return rows

    @ctx.rpc("candidates")
    async def candidates(args, call):
        return {"candidates": await candidate_list(args.get("status") or "open")}

    @ctx.rpc("candidate")
    async def candidate(args, call):
        r = await db.aone("SELECT * FROM ticket_candidates WHERE id = ?", (args["id"],))
        if not r:
            raise KeyError(f"no candidate {args['id']}")
        return candidate_row(r)

    async def candidate_add_(args: dict, source: str) -> dict:
        title = (args.get("title") or "").strip()
        if not title:
            raise ValueError("a candidate needs a title")
        now = time.time()
        vals = {"title": title, "body": args.get("body"), "source": args.get("source") or source, "url": args.get("url"),
                "project": args.get("project"), "actions": dumps(args.get("actions") or []),
                "data": dumps(args.get("data") or {}), "dedupe": args.get("dedupe") or None}

        def w(c):
            old = c.execute("SELECT id, status FROM ticket_candidates WHERE dedupe = ?", (vals["dedupe"],)).fetchone() \
                if vals["dedupe"] else None
            if old:         # the same thing again: updated; a dismissed one stays dismissed unless reopen
                st = "open" if args.get("reopen") else old[1]
                c.execute(f"UPDATE ticket_candidates SET {', '.join(f'{k} = ?' for k in vals)}, status = ?, updated_at = ?"
                          " WHERE id = ?", (*vals.values(), st, now, old[0]))
                return old[0], False
            cur = c.execute(f"INSERT INTO ticket_candidates ({', '.join(vals)}, created_at, updated_at)"
                            f" VALUES ({', '.join('?' * len(vals))}, ?, ?)", (*vals.values(), now, now))
            return cur.lastrowid, True
        cid, new = await db.awrite(w)
        await changed("candidates", {"id": cid, "added": new})
        return {"id": cid, "added": new}

    @ctx.rpc("candidate_add")
    async def candidate_add(args, call):
        """A ticket candidate from a plugin: {title, body (markdown: what happened), source?, url?, project?, actions?
        (its buttons: [{title, kind: agent|command|tool|rpc|url, target?, text?, args?, color?}]), data?, dedupe?}."""
        return await candidate_add_(args, call.session_id or "user")

    @ctx.rpc("candidate_set")
    async def candidate_set(args, call):
        """dismissed: off the list; done: a ticket was made for it (ticket_key; that ticket goes onto the board);
        open: back on the list."""
        status = args.get("status") or "dismissed"
        if status not in ("open", "dismissed", "done"):
            raise ValueError("status: open | dismissed | done")
        key = (args.get("ticket_key") or "").strip() or None
        await db.aexecute("UPDATE ticket_candidates SET status = ?, ticket_key = COALESCE(?, ticket_key), updated_at = ?"
                          " WHERE id = ?", (status, key, time.time(), args["id"]))
        if key:
            await track_(key, "candidate", f"from a candidate #{args['id']}")
        await changed("candidates", {"id": args["id"], "status": status})
        return {"id": args["id"], "status": status}

    @ctx.rpc("candidate_action")
    async def candidate_action(args, call):
        """Run a candidate's button on the backend (tool / rpc / agent); command and url are the window's."""
        c = await candidate({"id": args["id"]}, call)
        a = (c["actions"] or [])[int(args["index"])]
        card = {**c, "candidate": c}
        targs = fill_args(a.get("args") or {}, card)
        kind = a.get("kind") or ("url" if a.get("url") else "command" if a.get("command") else "tool" if a.get("tool")
                                 else "agent" if a.get("text") else "rpc" if a.get("rpc") else "command")
        target = a.get("target") or a.get(kind) or a.get("command") or ""
        if kind == "agent":
            return {"kind": "agent", "text": fill(a.get("text") or target or "{title}\n\n{body}", card)}
        if kind == "tool":
            return {"kind": "tool", "result": await s.tools.call(target, targs, call)}
        if kind == "rpc":
            plugin, _, method = target.partition(".")
            return {"kind": "rpc", "result": await s.tools.call("plugin_call", {"plugin": plugin, "method": method,
                                                                                "args": targs}, call)}
        if kind == "url":
            return {"kind": "url", "url": fill(target, card)}
        return {"kind": "command", "command": target, "args": targs}

    # ------------------------------------------------------------------ auto-fix: a failed CI of a ticket that has it
    @ctx.subscribe("entity.prs.changed")
    async def on_pr(ev):
        d = ev.get("data") or {}
        if "ci_state" not in (d.get("changed") or []):
            return
        pr = await db.aone("SELECT * FROM prs WHERE id = ?", (d.get("id"),))
        if not pr or not pr.get("ticket_key") or str(pr.get("ci_state") or "").lower() not in ctx.config["ci_failed"]:
            return
        st = await db.aone("SELECT autofix FROM ticket_state WHERE ticket_key = ?", (pr["ticket_key"],))
        if not st or not st.get("autofix"):
            return
        sess = await db.aquery("SELECT session_id FROM ticket_sessions WHERE ticket_key = ?", (pr["ticket_key"],))
        await ctx.emit("tickets.autofix.needed", {"key": pr["ticket_key"], "pr": pr["id"], "ci_state": pr["ci_state"],
                                                  "url": pr.get("url"), "sessions": [x["session_id"] for x in sess]})

    @ctx.subscribe("entity.tickets.changed")
    async def on_ticket(ev):
        await changed("board", {"key": (ev.get("data") or {}).get("id")}, emit=False)

    @ctx.subscribe("entity.ticket_sessions.changed")
    async def on_link(ev):
        await changed("board", {"key": (ev.get("data") or {}).get("ticket")}, emit=False)

    async def changed(what: str, data: dict, emit: bool = True) -> None:
        if emit:
            await ctx.emit(f"tickets.{what}.changed", data)
        await ctx.ui.emit("changed", {"what": what, **data})

    # ------------------------------------------------------------------ for agents
    @ctx.tool("tickets_queue_add", "Put a ticket into the user's attention queue ('needs a reaction' in the Tickets "
                                   "screen) with the reason; dedupe: one open item per ticket and dedupe key; actions: "
                                   "buttons [{title, command|url|tool, args}]",
              {"key": {"type": "string"}, "reason": {"type": "string"}, "dedupe": {"type": "string"},
               "actions": {"type": "array", "items": {"type": "object"}}, "top": {"type": "boolean"}},
              required=["key", "reason"])
    async def t_queue_add(args, call):
        return await queue_add_(args["key"], args["reason"], call.session_id or "agent", args.get("actions"),
                                args.get("dedupe"), bool(args.get("top")))

    @ctx.tool("tickets_track", "Put a ticket on the user's Tickets board with a reason (source: review | watch | <plugin>; "
                               "ttl seconds for a re-collected source); remove=true takes that reason away",
              {"key": {"type": "string"}, "source": {"type": "string"}, "reason": {"type": "string"},
               "ref": {"type": "string"}, "ttl": {"type": "number"}, "remove": {"type": "boolean"}},
              required=["key", "source"])
    async def t_track(args, call):
        if args.get("remove"):
            return await untrack(args, call)
        return await track(args, call)

    @ctx.tool("tickets_candidate_add", "Suggest a ticket to the user ('Ticket candidates' in the Tickets screen): something "
                                       "happened (title; body: markdown, what happened and why it may need a ticket; url; "
                                       "project). actions: the buttons the user gets in its window [{title, kind: "
                                       "agent|command|tool|rpc|url, target?, text? (to the agent), args?, color?}]; "
                                       "dedupe: the same thing again updates it",
              {"title": {"type": "string"}, "body": {"type": "string"}, "url": {"type": "string"},
               "project": {"type": "string"}, "source": {"type": "string"}, "dedupe": {"type": "string"},
               "actions": {"type": "array", "items": {"type": "object"}}, "data": {"type": "object"}},
              required=["title"])
    async def t_candidate_add(args, call):
        return await candidate_add_(args, getattr(call, "session_id", None) or "agent")

    @ctx.tool("tickets_set", "Set the user's own state of a ticket: substatus (an id from the board's sub-statuses, "
                             "'' to clear) with a note, autofix on/off. A sub-status that is not quiet puts the ticket into "
                             "'needs attention' until the user marks it seen; renew=true: new information in the same "
                             "sub-status (it comes back even if seen)",
              {"key": {"type": "string"}, "substatus": {"type": "string"}, "note": {"type": "string"},
               "renew": {"type": "boolean"}, "autofix": {"type": "boolean"}}, required=["key"])
    async def t_set(args, call):
        r = await set_state(args, call)
        return {k: r.get(k) for k in ("key", "status", "substatus", "autofix", "queue")}
