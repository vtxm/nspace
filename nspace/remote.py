"""Collector mode: talking to the backend.

- Writes from plugins are buffered and sent in batches to POST /api/ingest (one request per ~300 ms), so a
  collecting plugin never waits for the network per row. If the backend is down the buffer is kept (bounded)
  and retried.
- Local events are forwarded to the backend (POST /api/events/batch) and persisted there.
- The collector follows the backend's event stream for events addressed to it (`data.host == instance id`), e.g.
  `agent.pipe.request` (run `claude -p --resume` here, where the agent lives) and `speech.say`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger("nspace.remote")


class Backend:
    def __init__(self, url: str, token: str, instance_id: str):
        self.url = url.rstrip("/")
        self.token = token
        self.instance_id = instance_id
        self._session: aiohttp.ClientSession | None = None
        self._ops: list[dict] = []
        self._events: list[dict] = []
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.service = None
        self.connected = False

    def headers(self) -> dict:
        h = {"X-Nspace-Host": self.instance_id}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    async def start(self, service) -> None:
        self.service = service
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60, connect=10), headers=self.headers())
        self._tasks = [asyncio.create_task(self._flush_loop(), name="remote-flush"),
                       asyncio.create_task(self._follow_loop(), name="remote-follow")]

    async def stop(self) -> None:
        try:
            await asyncio.wait_for(self._flush(), 5)
        except Exception:  # noqa: BLE001
            pass
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._session:
            await self._session.close()

    # ------------------------------------------------------------------ requests
    async def get_json(self, path: str, params: dict | None = None) -> Any:
        async with self._session.get(self.url + path, params=params) as r:
            if r.status == 404:
                return None
            r.raise_for_status()
            return await r.json()

    async def post_json(self, path: str, body: Any) -> Any:
        async with self._session.post(self.url + path, json=body) as r:
            r.raise_for_status()
            return await r.json() if r.content_type == "application/json" else await r.text()

    async def tool_list(self) -> list[dict]:
        return await self.get_json("/api/tools") or []

    async def tool_call(self, name: str, args: dict, session_id: str | None) -> Any:
        r = await self.post_json(f"/api/tools/{name}", {"arguments": args, "session": session_id})
        if isinstance(r, dict) and r.get("error"):
            raise RuntimeError(r["error"])
        return r.get("result") if isinstance(r, dict) else r

    # ------------------------------------------------------------------ buffered writes
    def enqueue(self, op: dict) -> None:
        if len(self._ops) > 50000:
            self._ops = self._ops[-40000:]
            log.warning("ingest buffer overflow: dropped old operations")
        self._ops.append(op)
        self._wake.set()

    async def forward_event(self, ev: dict) -> None:
        if ev["topic"].startswith(("job.", "stream.")):
            return
        self._events.append({k: ev[k] for k in ("topic", "data", "session_id", "ts")})
        self._wake.set()

    async def _flush(self) -> None:
        if self._ops:
            ops, self._ops = self._ops, []
            try:
                await self.post_json("/api/ingest", {"ops": ops})
                self.connected = True
            except Exception as e:  # noqa: BLE001
                self._ops = ops + self._ops
                self.connected = False
                raise e
        if self._events:
            evs, self._events = self._events, []
            try:
                await self.post_json("/api/events/batch", {"events": evs, "source": self.instance_id})
            except Exception as e:  # noqa: BLE001
                self._events = (evs + self._events)[-5000:]
                raise e

    async def _flush_loop(self) -> None:
        delay = 0.3
        while True:
            await self._wake.wait()
            await asyncio.sleep(delay)
            self._wake.clear()
            try:
                await self._flush()
                delay = 0.3
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("backend unavailable (%s); retrying", e)
                delay = min(delay * 2, 30)
                self._wake.set()

    # ------------------------------------------------------------------ events from the backend
    async def _follow_loop(self) -> None:
        last = 0
        while True:
            try:
                params = {"topics": "agent.pipe.request,speech.*,collector.*", "host": self.instance_id}
                hdrs = {"Last-Event-ID": str(last)} if last else {}
                async with self._session.get(self.url + "/api/events", params=params, headers=hdrs,
                                             timeout=aiohttp.ClientTimeout(total=None, sock_read=60)) as r:
                    r.raise_for_status()
                    self.connected = True
                    data, eid = [], None
                    async for raw in r.content:
                        line = raw.decode("utf-8").rstrip("\n").rstrip("\r")
                        if line.startswith("id:"):
                            eid = line[3:].strip()
                        elif line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif line == "" and data:
                            ev = json.loads("\n".join(data))
                            data = []
                            if eid and eid.lstrip("-").isdigit() and int(eid) > 0:
                                last = int(eid)
                            target = (ev.get("data") or {}).get("host")
                            if ev.get("source") != self.instance_id and target in (None, self.instance_id):
                                await self.service.bus.emit(ev["topic"], ev.get("data"), source="backend",
                                                            session_id=ev.get("session_id"), persist=False)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.connected = False
                log.info("event stream from backend: %s; reconnecting", e)
                await asyncio.sleep(3)


class RemoteStore:
    """Same interface as LocalStore; writes are buffered to the backend, reads go to its API."""

    def __init__(self, backend: Backend):
        self.b = backend

    async def upsert(self, entity: str, row: dict, source: str = "") -> dict:
        self.b.enqueue({"op": "upsert", "entity": entity, "row": row, "source": source})
        return row

    async def upsert_many(self, entity: str, rows: list[dict], source: str = "", chunk: int = 50) -> int:
        for r in rows:
            self.b.enqueue({"op": "upsert", "entity": entity, "row": r, "source": source})
        return len(rows)

    async def get(self, entity: str, key: str) -> dict | None:
        return await self.b.get_json(f"/api/entities/{entity}/{key}")

    async def list(self, entity: str, where: dict | None = None, limit: int = 500, order: str = "") -> list[dict]:
        return await self.b.get_json(f"/api/entities/{entity}", {**(where or {}), "limit": limit}) or []

    async def put_record(self, plugin: str, kind: str, key: str, data: Any, ttl: float | None = None, ref=None) -> bool:
        self.b.enqueue({"op": "record", "plugin": plugin, "kind": kind, "key": key, "data": data, "ttl": ttl,
                        "ref": list(ref) if ref else None})
        return True

    async def get_record(self, plugin: str, kind: str, key: str) -> Any:
        rows = await self.b.get_json("/api/records", {"plugin": plugin, "kind": kind, "key": key}) or []
        return rows[0]["data"] if rows else None

    async def records(self, plugin=None, kind=None, ref=None, limit=200, since=None) -> list[dict]:
        p = {k: v for k, v in (("plugin", plugin), ("kind", kind), ("limit", limit)) if v}
        if ref:
            p.update(ref_entity=ref[0], ref_id=ref[1])
        return await self.b.get_json("/api/records", p) or []

    async def delete_record(self, plugin: str, kind: str, key: str) -> None:
        self.b.enqueue({"op": "delete_record", "plugin": plugin, "kind": kind, "key": key})

    async def set_prop(self, plugin, entity, entity_id, name, value, ttl=None) -> None:
        self.b.enqueue({"op": "prop", "plugin": plugin, "entity": entity, "entity_id": str(entity_id), "name": name,
                        "value": value, "ttl": ttl})

    async def props(self, entity: str, entity_id: str) -> dict:
        return await self.b.get_json(f"/api/props/{entity}/{entity_id}") or {}

    async def put_blob(self, plugin, kind, key, content, mime="text/plain", ttl=None, ref=None, move=False) -> str:
        await self.b._flush()     # rows the blob may refer to go first
        data = content if isinstance(content, (bytes, bytearray)) else await asyncio.to_thread(Path(content).read_bytes)
        form = aiohttp.FormData()
        meta = {"plugin": plugin, "kind": kind, "key": key, "mime": mime, "ttl": ttl, "ref": list(ref) if ref else None}
        form.add_field("meta", json.dumps(meta), content_type="application/json")
        form.add_field("file", bytes(data), filename=key or "blob", content_type=mime)
        async with self.b._session.post(self.b.url + "/api/blobs", data=form) as r:
            r.raise_for_status()
            return (await r.json())["id"]

    async def blob_by_key(self, plugin, kind, key) -> dict | None:
        return await self.b.get_json("/api/blobs", {"plugin": plugin, "kind": kind, "key": key})

    async def link_ticket_session(self, ticket_key: str, session_id: str, role: str | None = None) -> None:
        self.b.enqueue({"op": "link", "ticket": ticket_key, "session": session_id, "role": role})


async def apply_ops(service, ops: list[dict]) -> dict:
    """Backend side of /api/ingest: apply buffered collector writes in short transactions."""
    st = service.store
    n = {"ok": 0, "failed": 0}
    groups: dict[str, list[dict]] = {}
    for op in ops:
        try:
            kind = op.get("op")
            if kind == "upsert":
                groups.setdefault(op["entity"], []).append(op["row"])
                continue
            if kind == "record":
                await st.put_record(op["plugin"], op["kind"], op["key"], op.get("data"), op.get("ttl"),
                                    tuple(op["ref"]) if op.get("ref") else None)
            elif kind == "prop":
                await st.set_prop(op["plugin"], op["entity"], op["entity_id"], op["name"], op.get("value"), op.get("ttl"))
            elif kind == "delete_record":
                await st.delete_record(op["plugin"], op["kind"], op["key"])
            elif kind == "link":
                await st.link_ticket_session(op["ticket"], op["session"], op.get("role"))
            else:
                raise ValueError(f"unknown op {kind}")
            n["ok"] += 1
        except Exception as e:  # noqa: BLE001
            n["failed"] += 1
            log.warning("ingest op failed: %s (%s)", e, json.dumps(op)[:300])
    for entity, rows in groups.items():
        try:
            await st.upsert_many(entity, rows, source="collector")
            n["ok"] += len(rows)
        except Exception as e:  # noqa: BLE001
            n["failed"] += len(rows)
            log.warning("ingest upsert %s failed: %s", entity, e)
    return n
