"""Asynchronous jobs: the request only confirms that the job was started (202 + id); completion is reported
separately: `GET /api/jobs/<id>`, the `job.*` events over SSE, or the MCP tool `job_status`.

- Every job kind runs in a *lane*. A lane is a queue with its own workers (default: 1 worker = jobs of that lane
  are linearized). Use one lane per external system or per resource that must not be used concurrently.
- A job may report stages: `await job.stage("downloaded log", {...})` emits `job.progress` (several messages per
  job are normal), and stores the stage in the job row.
- Submitting the same kind with the same `dedupe` key while one is queued/running returns the existing job.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
import traceback
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from nspace.core.bus import Bus
from nspace.db import Database, dumps, row_dict

log = logging.getLogger("nspace.jobs")


@dataclass
class JobKind:
    kind: str
    func: Callable[["Job"], Awaitable[Any]]
    lane: str
    owner: str = ""
    description: str = ""


class Job:
    def __init__(self, mgr: "JobManager", row: dict):
        self.mgr = mgr
        self.id: str = row["id"]
        self.kind: str = row["kind"]
        self.params: dict = row.get("params") or {}
        self.owner = row.get("owner")
        self.stages: list[dict] = list(row.get("progress") or [])

    async def stage(self, name: str, data: Any = None) -> None:
        st = {"stage": name, "ts": time.time(), "data": data}
        self.stages.append(st)
        await self.mgr._update(self.id, progress=self.stages)
        await self.mgr.bus.emit("job.progress", {"id": self.id, "kind": self.kind, "owner": self.owner, **st}, source="jobs",
                                persist=False)


class JobManager:
    def __init__(self, db: Database | None, bus: Bus, ttl_days: float = 7, lane_workers: dict[str, int] | None = None):
        self.db = db
        self.bus = bus
        self.ttl = ttl_days * 86400
        self.kinds: dict[str, JobKind] = {}
        self.lane_workers = {"default": 2, **(lane_workers or {})}
        self._queues: dict[str, asyncio.Queue] = {}
        self._workers: list[asyncio.Task] = []
        self._mem: dict[str, dict] = {}          # collector mode (no db)
        self._active: dict[tuple, str] = {}      # (kind, dedupe) -> job id
        self._running = False

    def register(self, kind: str, func: Callable[[Job], Awaitable[Any]], lane: str | None = None, owner: str = "",
                 description: str = "") -> None:
        self.kinds[kind] = JobKind(kind, func, lane or kind.split(".")[0], owner, description)
        if self._running:
            self._ensure_lane(self.kinds[kind].lane)

    def unregister_owner(self, owner: str) -> None:
        for k in [k for k, v in self.kinds.items() if v.owner == owner]:
            del self.kinds[k]

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._running = True
        if self.db is not None:
            def recover(c):
                c.execute("UPDATE jobs SET status='failed', error='interrupted by a restart', finished_at=? "
                          "WHERE status='running'", (time.time(),))
                return [row_dict(r) for r in c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at")]
            queued = await self.db.awrite(recover)
        else:
            queued = []
        for lane in {k.lane for k in self.kinds.values()}:
            self._ensure_lane(lane)
        for row in queued:
            kind = self.kinds.get(row["kind"])
            if kind:
                self._ensure_lane(kind.lane).put_nowait(row["id"])
            else:
                await self._update(row["id"], status="failed", error=f"unknown job kind {row['kind']}", finished_at=time.time())

    async def stop(self) -> None:
        self._running = False
        for w in self._workers:
            w.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()

    def _ensure_lane(self, lane: str) -> asyncio.Queue:
        q = self._queues.get(lane)
        if q is None:
            q = self._queues[lane] = asyncio.Queue()
            for i in range(self.lane_workers.get(lane, 1)):
                self._workers.append(asyncio.create_task(self._worker(lane, q), name=f"jobs:{lane}:{i}"))
        return q

    # ------------------------------------------------------------------ API
    async def submit(self, kind: str, params: dict | None = None, owner: str = "", dedupe: str | None = None) -> dict:
        k = self.kinds.get(kind)
        if not k:
            raise KeyError(f"unknown job kind: {kind}")
        if dedupe is not None and (kind, dedupe) in self._active:
            existing = await self.get(self._active[(kind, dedupe)])
            if existing and existing["status"] in ("queued", "running"):
                return {**existing, "deduplicated": True}
        now = time.time()
        row = {"id": uuid.uuid4().hex[:16], "kind": kind, "lane": k.lane, "status": "queued", "params": params or {},
               "progress": [], "owner": owner, "created_at": now, "expires_at": now + self.ttl}
        if self.db is not None:
            await self.db.aexecute(
                "INSERT INTO jobs (id, kind, lane, status, params, progress, owner, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (row["id"], kind, k.lane, "queued", dumps(row["params"]), "[]", owner, now, row["expires_at"]))
        else:
            self._mem[row["id"]] = row
        if dedupe is not None:
            self._active[(kind, dedupe)] = row["id"]
        self._ensure_lane(k.lane).put_nowait(row["id"])
        await self.bus.emit("job.queued", {"id": row["id"], "kind": kind, "owner": owner}, source="jobs")
        return row

    async def get(self, job_id: str) -> dict | None:
        if self.db is None:
            return self._mem.get(job_id)
        return await self.db.aone("SELECT * FROM jobs WHERE id = ?", (job_id,))

    async def list(self, status: str | None = None, limit: int = 100) -> list[dict]:
        if self.db is None:
            rows = list(self._mem.values())
            return [r for r in rows if not status or r["status"] == status][-limit:]
        if status:
            return await self.db.aquery("SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?", (status, limit))
        return await self.db.aquery("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))

    async def cancel(self, job_id: str) -> bool:
        row = await self.get(job_id)
        if not row or row["status"] != "queued":
            return False
        await self._update(job_id, status="cancelled", finished_at=time.time())
        await self.bus.emit("job.cancelled", {"id": job_id, "kind": row["kind"]}, source="jobs")
        return True

    async def wait(self, job_id: str, timeout: float = 30) -> dict | None:
        """For tests and the CLI: wait until the job finishes (polls the row)."""
        end = time.time() + timeout
        while time.time() < end:
            row = await self.get(job_id)
            if row and row["status"] in ("done", "failed", "cancelled"):
                return row
            await asyncio.sleep(0.02)
        return await self.get(job_id)

    # ------------------------------------------------------------------ internals
    async def _update(self, job_id: str, **fields) -> None:
        if self.db is None:
            if job_id in self._mem:
                self._mem[job_id].update(fields)
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = [dumps(v) if k in ("progress", "result", "params") else v for k, v in fields.items()]
        await self.db.aexecute(f"UPDATE jobs SET {cols} WHERE id = ?", (*vals, job_id))

    async def _worker(self, lane: str, q: asyncio.Queue) -> None:
        while True:
            job_id = await q.get()
            try:
                await self._run(job_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("job worker %s", lane)

    async def _run(self, job_id: str) -> None:
        row = await self.get(job_id)
        if not row or row["status"] != "queued":
            return
        k = self.kinds.get(row["kind"])
        if not k:
            await self._update(job_id, status="failed", error=f"unknown job kind {row['kind']}", finished_at=time.time())
            return
        await self._update(job_id, status="running", started_at=time.time())
        await self.bus.emit("job.started", {"id": job_id, "kind": row["kind"], "owner": row.get("owner")}, source="jobs")
        job = Job(self, row)
        try:
            r = k.func(job)
            result = await r if inspect.isawaitable(r) else r
            await self._update(job_id, status="done", result=result, finished_at=time.time())
            await self.bus.emit("job.done", {"id": job_id, "kind": row["kind"], "owner": row.get("owner"), "result": result},
                                source="jobs")
        except asyncio.CancelledError:
            await self._update(job_id, status="failed", error="cancelled by shutdown", finished_at=time.time())
            raise
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc()
            log.error("job %s (%s) failed: %s\n%s", job_id, row["kind"], e, tb)
            await self._update(job_id, status="failed", error=tb, finished_at=time.time())
            await self.bus.emit("job.failed", {"id": job_id, "kind": row["kind"], "owner": row.get("owner"),
                                               "error": f"{type(e).__name__}: {e}"},
                                source="jobs")
        finally:
            for key, jid in list(self._active.items()):
                if jid == job_id:
                    del self._active[key]
