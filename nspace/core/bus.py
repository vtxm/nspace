"""Event bus: everything in nspace talks through events.

- `emit(topic, data)` persists the event (batched: one short transaction for everything emitted within a few ms),
  then dispatches it to subscribers (plugins, the scheduler, SSE clients, the agent delivery).
- Topics are dotted names (`ui.click`, `schedule.github.poll`, `job.done`, `agent.inbox`); subscriptions use
  glob patterns (`job.*`, `*`).
- Handlers run as separate tasks: a slow or failing handler never blocks the emitter or other handlers. Errors are
  logged with the full traceback.
- `emit(..., wait=True)` awaits the handlers and returns their outcomes (the scheduler uses it to record a run).
- SSE clients resume with Last-Event-ID: events after that id are read back from the table.
"""
from __future__ import annotations

import asyncio
import fnmatch
import inspect
import itertools
import logging
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from nspace.db import Database, dumps, loads

log = logging.getLogger("nspace.bus")
Handler = Callable[[dict], Any | Awaitable[Any]]


@dataclass
class Subscription:
    pattern: str
    handler: Handler
    owner: str = ""
    id: int = 0

    def matches(self, topic: str) -> bool:
        return self.pattern == "*" or self.pattern == topic or fnmatch.fnmatchcase(topic, self.pattern)


@dataclass(eq=False)
class Listener:
    """A stream consumer (SSE, `nspace listen`): a bounded queue; when it overflows, the oldest events are dropped
    and the client is told to resync (`stream.overflow`)."""
    patterns: list[str]
    session_id: str | None = None
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=2000))
    meta: dict = field(default_factory=dict)

    def matches(self, ev: dict) -> bool:
        if self.session_id and ev.get("session_id") and ev["session_id"] != self.session_id:
            return False
        t = ev["topic"]
        return any(p == "*" or p == t or fnmatch.fnmatchcase(t, p) for p in self.patterns)

    def put(self, ev: dict) -> None:
        if self.queue.full():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self.queue.put_nowait({"id": ev["id"], "topic": "stream.overflow", "data": {}, "ts": ev["ts"]})
        self.queue.put_nowait(ev)


class Bus:
    def __init__(self, db: Database | None, ttl_days: float = 7, forward: Callable[[dict], Awaitable[None]] | None = None):
        self.db = db
        self.ttl = ttl_days * 86400 if ttl_days else None
        self.forward = forward          # collector mode: send events to the backend
        self._subs: list[Subscription] = []
        self._listeners: set[Listener] = set()
        self._ids = itertools.count(1)
        self._local_ids = itertools.count(1)
        self._queue: asyncio.Queue | None = None
        self._writer: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._queue = asyncio.Queue()
        self._writer = asyncio.create_task(self._write_loop(), name="bus-writer")

    async def stop(self) -> None:
        if self._writer:
            # let the writer finish what it has: cancelling it while its transaction runs in a worker thread
            # would leave that thread writing while the database is being closed
            await self._queue.put((None, None))
            try:
                await asyncio.wait_for(self._writer, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._writer.cancel()
        # events emitted from now on (e.g. by plugins being unloaded) are not persisted; the ones still queued
        # get an answer instead of waiting for a writer that is gone (a stop must never hang)
        q, self._queue = self._queue, None
        while q is not None and not q.empty():
            ev, fut = q.get_nowait()
            if fut is not None and not fut.done():
                fut.set_result(-next(self._local_ids))
        for t in list(self._tasks):
            t.cancel()

    # ------------------------------------------------------------------ subscriptions
    def subscribe(self, pattern: str, handler: Handler, owner: str = "") -> int:
        s = Subscription(pattern, handler, owner, next(self._ids))
        self._subs.append(s)
        return s.id

    def unsubscribe(self, sub_id: int) -> None:
        self._subs = [s for s in self._subs if s.id != sub_id]

    def unsubscribe_owner(self, owner: str) -> None:
        self._subs = [s for s in self._subs if s.owner != owner]

    def add_listener(self, listener: Listener) -> Listener:
        self._listeners.add(listener)
        return listener

    def remove_listener(self, listener: Listener) -> None:
        self._listeners.discard(listener)

    def listeners(self, session_id: str | None = None) -> list[Listener]:
        return [l for l in self._listeners if session_id is None or l.session_id == session_id]

    # ------------------------------------------------------------------ emit
    async def emit(self, topic: str, data: Any = None, *, source: str = "", session_id: str | None = None,
                   persist: bool = True, wait: bool = False) -> dict | tuple[dict, list[dict]]:
        ev = {"id": 0, "ts": time.time(), "topic": topic, "source": source, "session_id": session_id,
              "data": data if data is not None else {}}
        if persist and self.db is not None and self._queue is not None:
            fut = asyncio.get_running_loop().create_future()
            await self._queue.put((ev, fut))
            await fut
        else:
            ev["id"] = -next(self._local_ids)     # not persisted: negative ids, never used for resume
        if self.forward and source != "backend":
            self._spawn(self.forward(ev), "forward")
        outcomes = self._dispatch(ev, wait)
        if wait:
            return ev, await outcomes
        return ev

    def emit_nowait(self, topic: str, data: Any = None, **kw) -> None:
        """Fire and forget from sync code running on the loop."""
        self._spawn(self.emit(topic, data, **kw), "emit")

    def _dispatch(self, ev: dict, wait: bool):
        for l in list(self._listeners):
            if l.matches(ev):
                l.put(ev)
        subs = [s for s in self._subs if s.matches(ev["topic"])]
        if not wait:
            for s in subs:
                self._spawn(self._run(s, ev), f"handler:{s.owner}:{s.pattern}")
            return None

        async def all_():
            return list(await asyncio.gather(*(self._run(s, ev) for s in subs)))
        return all_()

    async def _run(self, s: Subscription, ev: dict) -> dict:
        t0 = time.perf_counter()
        try:
            r = s.handler(ev)
            if inspect.isawaitable(r):
                r = await r
            return {"owner": s.owner, "ok": True, "result": r, "ms": (time.perf_counter() - t0) * 1000}
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a handler must never break the bus
            tb = traceback.format_exc()
            log.error("handler %s for %s failed: %s\n%s", s.owner or s.pattern, ev["topic"], e, tb)
            return {"owner": s.owner, "ok": False, "error": f"{type(e).__name__}: {e}", "traceback": tb,
                    "ms": (time.perf_counter() - t0) * 1000}

    def _spawn(self, coro, name: str) -> asyncio.Task:
        t = asyncio.create_task(coro, name=name)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # ------------------------------------------------------------------ persistence
    async def _write_loop(self) -> None:
        assert self._queue is not None
        while True:
            first = await self._queue.get()
            batch = [first]
            while len(batch) < 500:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            stopping = any(ev is None for ev, _ in batch)
            batch = [(ev, fut) for ev, fut in batch if ev is not None]
            if not batch:
                return
            try:
                ids = await asyncio.to_thread(self.db.tx, lambda c, b=batch: self._insert(c, b))
                for (ev, fut), i in zip(batch, ids):
                    ev["id"] = i
                    if not fut.done():
                        fut.set_result(i)
            except Exception as e:  # noqa: BLE001
                log.exception("cannot persist %d events", len(batch))
                for ev, fut in batch:
                    ev["id"] = -next(self._local_ids)
                    if not fut.done():
                        fut.set_result(ev["id"])
            if stopping:
                return

    def _insert(self, c, batch) -> list[int]:
        out = []
        for ev, _ in batch:
            exp = ev["ts"] + self.ttl if self.ttl else None
            cur = c.execute("INSERT INTO events (ts, topic, source, session_id, data, expires_at) VALUES (?,?,?,?,?,?)",
                            (ev["ts"], ev["topic"], ev["source"], ev["session_id"], dumps(ev["data"]), exp))
            out.append(cur.lastrowid)
        return out

    async def replay(self, after_id: int, patterns: list[str], session_id: str | None = None, limit: int = 1000) -> list[dict]:
        if self.db is None:
            return []

        def q(c):
            rows = c.execute("SELECT id, ts, topic, source, session_id, data FROM events WHERE id > ? ORDER BY id LIMIT ?",
                             (after_id, limit)).fetchall()
            return [{"id": r[0], "ts": r[1], "topic": r[2], "source": r[3], "session_id": r[4], "data": loads(r[5], {})}
                    for r in rows]
        evs = await self.db.aread(q)
        l = Listener(patterns, session_id)
        return [e for e in evs if l.matches(e)]

    async def recent(self, pattern: str = "*", limit: int = 100) -> list[dict]:
        if self.db is None:
            return []

        def q(c):
            rows = c.execute("SELECT id, ts, topic, source, session_id, data FROM events ORDER BY id DESC LIMIT ?",
                             (limit * 5,)).fetchall()
            out = []
            for r in rows:
                if pattern == "*" or fnmatch.fnmatchcase(r[2], pattern):
                    out.append({"id": r[0], "ts": r[1], "topic": r[2], "source": r[3], "session_id": r[4],
                                "data": loads(r[5], {})})
                if len(out) >= limit:
                    break
            return out
        return await self.db.aread(q)
