"""Agent sessions and the inbox (messages from the system to one session).

Addressing a session (`resolve`): exact id -> current name -> any former name (alias) -> id prefix (6+ chars)
-> a ticket key (the session linked to it most recently). A new Claude Code session is first seen only by its id;
after a rename (by the user, a skill, or `session_rename`) the old names stay valid as aliases, so an address
that worked once keeps working.

Delivery: `send` stores the message (status pending) and wakes every channel:
  listen - `nspace listen --session X` (stream; run by the agent via Monitor / background Bash: pushes into a live session)
  mcp    - the agent calls `inbox_read` (long-poll) / it is shown with the result of any nspace tool call
  hook   - Claude Code hooks: UserPromptSubmit adds pending messages to the prompt, Stop makes the session continue
  pipe   - `claude -p --resume <id>`: when MCP is unavailable or nobody picked the message up (see agent.pipe_*)
  socket - Claude Code's own channel into a running session (agent/ccmsg.py; its hooks tell nspace where it is): the
           message goes in at once, as the user's message - first, when the channel is known; if the write fails the
           message stays pending for the others
The first channel that takes a message marks it delivered (atomic UPDATE), so it is never delivered twice.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from nspace.db import dumps, row_dict

TICKET_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")


class Sessions:
    def __init__(self, service):
        self.s = service
        self.db = service.db
        self._waiters: dict[str, asyncio.Event] = {}

    # ------------------------------------------------------------------ registry
    async def register(self, session_id: str, *, name: str | None = None, cwd: str | None = None,
                       transcript: str | None = None, branch: str | None = None, host: str | None = None,
                       agent: str = "claude", status: str = "active", data: dict | None = None,
                       seen: float | None = None) -> dict:
        now = time.time()
        seen = seen or now

        def w(c):
            old = row_dict(c.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if old is None:
                c.execute("INSERT INTO sessions (id, agent, name, cwd, branch, transcript, host, status, started_at, last_seen,"
                          " data, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (session_id, agent, name, cwd, branch, transcript, host, status, seen, seen, dumps(data or {}), now))
            else:
                d = {**(old.get("data") or {}), **(data or {})}
                c.execute("UPDATE sessions SET name = COALESCE(?, name), cwd = COALESCE(?, cwd), branch = COALESCE(?, branch),"
                          " transcript = COALESCE(?, transcript), host = COALESCE(?, host), status = ?,"
                          " last_seen = MAX(COALESCE(last_seen, 0), ?), data = ?, updated_at = ? WHERE id = ?",
                          (name, cwd, branch, transcript, host, status, seen, dumps(d), now, session_id))
            if name:
                c.execute("INSERT OR IGNORE INTO session_aliases (alias, session_id, created_at) VALUES (?,?,?)",
                          (name, session_id, now))
            renamed = old is not None and name and old.get("name") != name
            return old is None, renamed, (old or {}).get("name")
        created, renamed, old_name = await self.db.awrite(w)
        if name:
            await self._link_tickets(session_id, name)
        if created:
            await self.s.bus.emit("agent.session.new", {"id": session_id, "name": name, "cwd": cwd}, source="agent",
                                  session_id=session_id)
        elif renamed:
            await self.s.bus.emit("agent.session.renamed", {"id": session_id, "name": name, "old": old_name},
                                  source="agent", session_id=session_id)
        return await self.get(session_id)

    async def _link_tickets(self, session_id: str, name: str) -> None:
        for key in set(TICKET_RE.findall(name)):
            await self.s.store.link_ticket_session(key, session_id, "name")

    async def rename(self, ref: str, name: str) -> dict:
        sess = await self.resolve(ref)
        if not sess:
            raise KeyError(f"no session {ref!r}")
        return await self.register(sess["id"], name=name, status=sess.get("status") or "active")

    async def set_status(self, session_id: str, status: str) -> None:
        await self.db.aexecute("UPDATE sessions SET status = ?, last_seen = ?, updated_at = ? WHERE id = ?",
                               (status, time.time(), time.time(), session_id))
        await self.s.bus.emit("agent.session.status", {"id": session_id, "status": status}, source="agent",
                              session_id=session_id)

    async def get(self, session_id: str) -> dict | None:
        return await self.db.aone("SELECT * FROM sessions WHERE id = ?", (session_id,))

    async def resolve(self, ref: str | None) -> dict | None:
        if not ref:
            return None
        ref = ref.strip()

        def q(c):
            r = c.execute("SELECT * FROM sessions WHERE id = ?", (ref,)).fetchone()
            if r:
                return r
            r = c.execute("SELECT * FROM sessions WHERE name = ? ORDER BY last_seen DESC LIMIT 1", (ref,)).fetchone()
            if r:
                return r
            r = c.execute("SELECT s.* FROM session_aliases a JOIN sessions s ON s.id = a.session_id WHERE a.alias = ?"
                          " ORDER BY a.created_at DESC, s.last_seen DESC LIMIT 1", (ref,)).fetchone()
            if r:
                return r
            if len(ref) >= 6:
                rows = c.execute("SELECT * FROM sessions WHERE id LIKE ? ORDER BY last_seen DESC LIMIT 2",
                                 (ref.replace("%", "") + "%",)).fetchall()
                if len(rows) == 1:
                    return rows[0]
            if TICKET_RE.fullmatch(ref):
                return c.execute("SELECT s.* FROM ticket_sessions t JOIN sessions s ON s.id = t.session_id"
                                 " WHERE t.ticket_key = ? ORDER BY s.last_seen DESC LIMIT 1", (ref,)).fetchone()
            return None
        return row_dict(await self.db.aread(q))

    async def list(self, limit: int = 200, active_within: float | None = None, ticket: str | None = None) -> list[dict]:
        if ticket:
            return await self.db.aquery("SELECT s.* FROM ticket_sessions t JOIN sessions s ON s.id = t.session_id"
                                        " WHERE t.ticket_key = ? ORDER BY s.last_seen DESC LIMIT ?", (ticket, limit))
        if active_within:
            return await self.db.aquery("SELECT * FROM sessions WHERE last_seen > ? ORDER BY last_seen DESC LIMIT ?",
                                        (time.time() - active_within, limit))
        return await self.db.aquery("SELECT * FROM sessions ORDER BY last_seen DESC LIMIT ?", (limit,))

    async def tickets_of(self, session_id: str) -> list[str]:
        rows = await self.db.aquery("SELECT ticket_key FROM ticket_sessions WHERE session_id = ?", (session_id,))
        return [r["ticket_key"] for r in rows]

    # ------------------------------------------------------------------ inbox
    async def send(self, ref: str, text: str, kind: str = "message", meta: dict | None = None,
                   channel: str = "auto", source: str = "") -> dict:
        sess = await self.resolve(ref)
        if not sess:
            raise KeyError(f"no session {ref!r}")
        sid = sess["id"]
        fe = (meta or {}).get("frontend") or (source if source in self.s.frontends else None)
        if fe:
            self.s.session_frontend[sid] = fe          # the agent's editor tools act in this frontend
        now = time.time()
        ttl = (self.s.config.get("ttl.inbox_days", 14) or 0) * 86400
        mid = await self.db.aexecute(
            "INSERT INTO inbox (session_id, kind, text, meta, channel, status, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
            (sid, kind, text, dumps(meta or {}), channel, "pending", now, now + ttl if ttl else None))
        msg = {"id": mid, "session_id": sid, "kind": kind, "text": text, "meta": meta or {}, "channel": channel,
               "status": "pending", "created_at": now}
        ev = self._waiters.get(sid)
        if ev:
            ev.set()
        await self.s.bus.emit("agent.inbox", {"id": mid, "kind": kind, "channel": channel, "source": source},
                              source=source or "agent", session_id=sid)
        if channel == "pipe":
            await self.s.jobs.submit("agent.pipe", {"inbox_id": mid}, owner=source)
        elif channel in ("auto", "socket"):
            ch = await self.channel_of(sid)
            if ch:
                await self.push(mid, *ch)
        return msg

    async def channel_of(self, session_id: str) -> tuple[str, dict] | None:
        """The session's own inbound channel (or that of a later transcript of the same app session: Claude Code goes
        on in a new one after a compaction or a resume) -> (the session it belongs to, {socket, token})."""
        chans = getattr(self.s, "cc_channels", None) or {}
        if session_id in chans:
            return session_id, chans[session_id]
        r = await self.db.aone("SELECT json_extract(data, '$.app_id') AS app FROM sessions WHERE id = ?", (session_id,))
        if r and r.get("app"):
            for x in await self.db.aquery("SELECT id FROM sessions WHERE json_extract(data, '$.app_id') = ?"
                                          " ORDER BY last_seen DESC", (r["app"],)):
                if x["id"] in chans:
                    return x["id"], chans[x["id"]]
        return None

    async def push(self, inbox_id: int, session_id: str, ch: dict) -> bool:
        """Write one message into the session's own channel. Taken first (so no other channel delivers it too); not
        written (the session ended, the channel changed): back to pending, the channel forgotten until a hook tells it
        again."""
        from nspace.agent import ccmsg
        row = await self.take_one(inbox_id, "socket")
        if not row:
            return False
        try:
            await ccmsg.push(ch["socket"], ch["token"], format_inbox([row]))
        except Exception as e:  # noqa: BLE001 - the token is never in the message
            import logging
            logging.getLogger("nspace.agent").info("session %s: its own channel failed (%s); the message waits",
                                                   session_id[:8], type(e).__name__)
            chans = getattr(self.s, "cc_channels", {})
            if chans.get(session_id) is ch:
                chans.pop(session_id, None)
            await self.db.aexecute("UPDATE inbox SET status = 'pending', delivered_via = NULL, delivered_at = NULL"
                                   " WHERE id = ? AND delivered_via = 'socket'", (inbox_id,))
            ev = self._waiters.get(row["session_id"])
            if ev:
                ev.set()
            return False
        await self.s.bus.emit("agent.inbox.delivered", {"ids": [inbox_id], "via": "socket"}, source="agent",
                              session_id=row["session_id"])
        return True

    async def take(self, session_id: str, via: str, limit: int = 50, kinds: list[str] | None = None,
                   app_id: str | None = None) -> list[dict]:
        """Atomically move pending messages to delivered and return them. `app_id`: also the messages sent to the other
        transcripts of the same app session (Claude Code goes on in a new transcript after a compaction or a resume,
        and the IDE may have addressed one of the earlier ones)."""
        def w(c):
            ids = [session_id]
            if app_id:
                ids += [r[0] for r in c.execute("SELECT id FROM sessions WHERE json_extract(data, '$.app_id') = ?",
                                               (app_id,)).fetchall() if r[0] != session_id]
            marks = ",".join("?" * len(ids))
            rows = c.execute(f"SELECT * FROM inbox WHERE session_id IN ({marks}) AND status = 'pending'"
                             " AND channel IN ('auto', ?) ORDER BY id LIMIT ?", (*ids, via, limit)).fetchall()
            rows = [row_dict(r) for r in rows if not kinds or r["kind"] in kinds]
            if rows:
                c.executemany("UPDATE inbox SET status = 'delivered', delivered_via = ?, delivered_at = ? WHERE id = ? AND status = 'pending'",
                              [(via, time.time(), r["id"]) for r in rows])
            return rows
        rows = await self.db.awrite(w)
        if rows:
            await self.s.bus.emit("agent.inbox.delivered", {"ids": [r["id"] for r in rows], "via": via},
                                  source="agent", session_id=session_id)
        return rows

    async def take_one(self, inbox_id: int, via: str) -> dict | None:
        def w(c):
            r = c.execute("SELECT * FROM inbox WHERE id = ? AND status = 'pending'", (inbox_id,)).fetchone()
            if not r:
                return None
            c.execute("UPDATE inbox SET status = 'delivered', delivered_via = ?, delivered_at = ? WHERE id = ?",
                      (via, time.time(), inbox_id))
            return row_dict(r)
        return await self.db.awrite(w)

    async def wait_and_take(self, session_id: str, via: str, timeout: float) -> list[dict]:
        rows = await self.take(session_id, via)
        if rows or timeout <= 0:
            return rows
        ev = self._waiters.setdefault(session_id, asyncio.Event())
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=min(5, end - time.monotonic()))
            except asyncio.TimeoutError:
                pass
            rows = await self.take(session_id, via)
            if rows:
                return rows
        return []

    async def pending_count(self, session_id: str) -> int:
        r = await self.db.aone("SELECT COUNT(*) AS n FROM inbox WHERE session_id = ? AND status = 'pending'", (session_id,))
        return r["n"] if r else 0

    async def ack(self, ids: list[int]) -> None:
        await self.db.awrite(lambda c: c.executemany(
            "UPDATE inbox SET status = 'acked', acked_at = ? WHERE id = ?", [(time.time(), i) for i in ids]))

    async def mark_failed(self, inbox_id: int, error: str) -> None:
        await self.db.aexecute("UPDATE inbox SET status = 'failed', error = ? WHERE id = ?", (error, inbox_id))

    async def messages(self, session_id: str, limit: int = 100) -> list[dict]:
        return await self.db.aquery("SELECT * FROM inbox WHERE session_id = ? ORDER BY id DESC LIMIT ?", (session_id, limit))


def format_inbox(rows: list[dict]) -> str:
    """How messages look to the agent."""
    parts = []
    for r in rows:
        meta = r.get("meta") or {}
        head = f"[nspace message #{r['id']} kind={r['kind']}"
        if meta.get("batch_id"):
            head += f" batch={meta['batch_id']}"
        if meta.get("reply_with"):
            head += f" reply_with={meta['reply_with']}"
        parts.append(head + "]\n" + r["text"].rstrip())
    return "\n\n".join(parts)


def short(v: Any, n: int = 200) -> str:
    s = str(v)
    return s if len(s) <= n else s[: n - 1] + "…"
