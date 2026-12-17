"""Storage API used by plugins and the service. Plugins never change the schema; they write:

- core entities (`tickets`, `prs`, `builds`, `people`, `teams`, `components`, `sessions`) through `upsert`:
  known columns go to columns, everything else is merged into the row's `data` JSON;
- documents: `put_record(kind, key, data, ttl=...)` - any JSON, optionally linked to an entity;
- properties: `set_prop(entity, id, name, value, ttl=...)` - an extra property of any object ("property" tables);
- blobs: `put_blob(kind, key, bytes|path, ttl=...)` - large data (logs) in files under <data_dir>/files.

Everything with a TTL is removed by the `core.cleanup` schedule (rows in chunks, files after their rows).

`LocalStore` writes to SQLite (backend). `nspace.remote.RemoteStore` has the same async interface and sends the
writes to the backend over HTTP (collector mode). Plugins get a `PluginStore` bound to their name.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from nspace.db import Database, dumps, loads, row_dict

log = logging.getLogger("nspace.store")

ENTITIES: dict[str, tuple[str, tuple[str, ...]]] = {
    # entity: (primary key, columns other than data/updated_at)
    "teams": ("id", ("name", "lead")),
    "people": ("id", ("name", "email", "team_id", "github", "jira", "is_me")),
    "components": ("id", ("name", "team_id", "paths")),
    "tickets": ("key", ("tracker", "title", "status", "type", "priority", "assignee", "reporter", "component", "epic",
                        "url", "tracked", "created_at")),
    "prs": ("id", ("repo", "number", "title", "state", "author", "branch", "base", "head_sha", "url", "ticket_key",
                   "ci_state", "review_state", "mergeable")),
    "builds": ("id", ("system", "job", "number", "status", "branch", "pr_id", "url", "log_blob", "started_at",
                      "finished_at")),
    "sessions": ("id", ("agent", "name", "cwd", "branch", "transcript", "host", "status", "started_at", "last_seen")),
}
JSON_COLS = {"paths"}


def _ttl(ttl: float | None) -> float | None:
    return time.time() + ttl if ttl else None


def upsert_sync(c, entity: str, row: dict) -> tuple[dict, dict]:
    """Insert or update one entity row. Returns (new row, changed fields)."""
    if entity not in ENTITIES:
        raise ValueError(f"unknown entity {entity!r}; plugins use records/props for their own data")
    pk, cols = ENTITIES[entity]
    if pk not in row or row[pk] in (None, ""):
        raise ValueError(f"{entity}: '{pk}' is required")
    old = row_dict(c.execute(f"SELECT * FROM {entity} WHERE {pk} = ?", (row[pk],)).fetchone())
    data = dict((old or {}).get("data") or {})
    new: dict[str, Any] = {pk: row[pk]}
    for k, v in row.items():
        if k == pk:
            continue
        if k in cols:
            new[k] = dumps(v) if k in JSON_COLS and not isinstance(v, str) else v
        elif k == "data" and isinstance(v, dict):
            data.update(v)
        else:
            data[k] = v
    changed = {}
    if old is None:
        changed = {k: v for k, v in new.items() if k != pk}
        if data:
            changed["data"] = data
    else:
        for k, v in new.items():
            if k != pk and old.get(k) != v:
                changed[k] = v
        if data != (old.get("data") or {}):
            changed["data"] = {k: v for k, v in data.items() if (old.get("data") or {}).get(k) != v}
    now = time.time()
    if old is None:
        names = list(new) + ["data", "updated_at"]
        c.execute(f"INSERT INTO {entity} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                  (*new.values(), dumps(data), now))
    elif changed:
        sets = [k for k in new if k != pk]
        c.execute(f"UPDATE {entity} SET {', '.join(f'{k} = ?' for k in sets)}, data = ?, updated_at = ? WHERE {pk} = ?",
                  (*(new[k] for k in sets), dumps(data), now, row[pk]))
    merged = {**(old or {}), **{k: v for k, v in new.items()}, "data": data, "updated_at": now}
    return merged, changed


class LocalStore:
    def __init__(self, db: Database, files_dir: Path, bus=None):
        self.db = db
        self.files_dir = Path(files_dir)
        self.bus = bus

    async def _emit(self, topic: str, data: dict, source: str) -> None:
        if self.bus is not None:
            await self.bus.emit(topic, data, source=source)

    # ------------------------------------------------------------------ entities
    async def upsert(self, entity: str, row: dict, source: str = "") -> dict:
        new, changed = await self.db.awrite(lambda c: upsert_sync(c, entity, row))
        if changed:
            pk = ENTITIES[entity][0]
            await self._emit(f"entity.{entity}.changed", {"id": row[pk], "changed": list(changed)}, source)
        return new

    async def upsert_many(self, entity: str, rows: list[dict], source: str = "", chunk: int = 50) -> int:
        """Many rows in several short transactions (never one long one)."""
        n = 0
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            res = await self.db.awrite(lambda c, part=part: [upsert_sync(c, entity, r) for r in part])
            pk = ENTITIES[entity][0]
            for r, (_, changed) in zip(part, res):
                if changed:
                    n += 1
                    await self._emit(f"entity.{entity}.changed", {"id": r[pk], "changed": list(changed)}, source)
        return n

    async def get(self, entity: str, key: str) -> dict | None:
        pk = ENTITIES[entity][0]
        return await self.db.aone(f"SELECT * FROM {entity} WHERE {pk} = ?", (key,))

    async def list(self, entity: str, where: dict | None = None, limit: int = 500, order: str = "updated_at DESC") -> list[dict]:
        if entity not in ENTITIES:
            raise ValueError(entity)
        pk, cols = ENTITIES[entity]
        conds, args = [], []
        for k, v in (where or {}).items():
            if k not in cols and k != pk:
                raise ValueError(f"cannot filter {entity} by {k}")
            conds.append(f"{k} = ?")
            args.append(v)
        sql = f"SELECT * FROM {entity}" + (" WHERE " + " AND ".join(conds) if conds else "")
        return await self.db.aquery(sql + f" ORDER BY {order} LIMIT ?", (*args, limit))

    async def delete(self, entity: str, key: str) -> None:
        pk = ENTITIES[entity][0]
        await self.db.aexecute(f"DELETE FROM {entity} WHERE {pk} = ?", (key,))

    # ------------------------------------------------------------------ records
    async def put_record(self, plugin: str, kind: str, key: str, data: Any, ttl: float | None = None,
                         ref: tuple[str, str] | None = None) -> bool:
        """Returns True if the record is new or its data changed (then `record.<plugin>.<kind>` is emitted)."""
        now = time.time()

        def w(c):
            old = c.execute("SELECT data FROM records WHERE plugin=? AND kind=? AND key=?", (plugin, kind, key)).fetchone()
            js = dumps(data)
            if old is not None and old[0] == js:
                c.execute("UPDATE records SET expires_at = ? WHERE plugin=? AND kind=? AND key=?", (_ttl(ttl), plugin, kind, key))
                return False
            c.execute("INSERT INTO records (plugin, kind, key, data, ref_entity, ref_id, created_at, updated_at, expires_at)"
                      " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(plugin, kind, key) DO UPDATE SET data=excluded.data,"
                      " ref_entity=excluded.ref_entity, ref_id=excluded.ref_id, updated_at=excluded.updated_at,"
                      " expires_at=excluded.expires_at",
                      (plugin, kind, key, js, ref[0] if ref else None, ref[1] if ref else None, now, now, _ttl(ttl)))
            return True
        changed = await self.db.awrite(w)
        if changed:
            await self._emit(f"record.{plugin}.{kind}", {"key": key, "ref": list(ref) if ref else None}, plugin)
        return changed

    async def get_record(self, plugin: str, kind: str, key: str) -> Any:
        r = await self.db.aone("SELECT data FROM records WHERE plugin=? AND kind=? AND key=?", (plugin, kind, key))
        return r["data"] if r else None

    async def records(self, plugin: str | None = None, kind: str | None = None, ref: tuple[str, str] | None = None,
                      limit: int = 200, since: float | None = None) -> list[dict]:
        conds, args = [], []
        for col, v in (("plugin", plugin), ("kind", kind)):
            if v:
                conds.append(f"{col} = ?")
                args.append(v)
        if ref:
            conds += ["ref_entity = ?", "ref_id = ?"]
            args += list(ref)
        if since:
            conds.append("updated_at > ?")
            args.append(since)
        sql = "SELECT * FROM records" + (" WHERE " + " AND ".join(conds) if conds else "") + " ORDER BY updated_at DESC LIMIT ?"
        return await self.db.aquery(sql, (*args, limit))

    async def delete_record(self, plugin: str, kind: str, key: str) -> None:
        await self.db.aexecute("DELETE FROM records WHERE plugin=? AND kind=? AND key=?", (plugin, kind, key))

    # ------------------------------------------------------------------ props
    async def set_prop(self, plugin: str, entity: str, entity_id: str, name: str, value: Any, ttl: float | None = None) -> None:
        await self.db.aexecute(
            "INSERT INTO props (entity, entity_id, plugin, name, value, updated_at, expires_at) VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(entity, entity_id, plugin, name) DO UPDATE SET value=excluded.value,"
            " updated_at=excluded.updated_at, expires_at=excluded.expires_at",
            (entity, str(entity_id), plugin, name, dumps(value), time.time(), _ttl(ttl)))
        await self._emit(f"prop.{entity}.changed", {"id": str(entity_id), "plugin": plugin, "name": name}, plugin)

    async def props(self, entity: str, entity_id: str) -> dict[str, Any]:
        rows = await self.db.aquery("SELECT plugin, name, value FROM props WHERE entity=? AND entity_id=?",
                                    (entity, str(entity_id)))
        return {f"{r['plugin']}.{r['name']}": r["value"] for r in rows}

    async def props_many(self, entity: str, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            rows = await self.db.aquery(
                f"SELECT entity_id, plugin, name, value FROM props WHERE entity=? AND entity_id IN ({','.join('?' * len(part))})",
                (entity, *part))
            for r in rows:
                out.setdefault(r["entity_id"], {})[f"{r['plugin']}.{r['name']}"] = r["value"]
        return out

    async def del_prop(self, plugin: str, entity: str, entity_id: str, name: str) -> None:
        await self.db.aexecute("DELETE FROM props WHERE entity=? AND entity_id=? AND plugin=? AND name=?",
                               (entity, str(entity_id), plugin, name))

    # ------------------------------------------------------------------ blobs
    async def put_blob(self, plugin: str, kind: str, key: str | None, content: bytes | str | Path, mime: str = "text/plain",
                       ttl: float | None = None, ref: tuple[str, str] | None = None, move: bool = False) -> str:
        """Store a file. `content` is bytes or a path to a file (copied, or moved with move=True).
        The file is written before the row: a crash leaves at most an orphan file, never a row without a file."""
        bid = uuid.uuid4().hex
        sub = Path(plugin) / kind / bid[:2] / bid
        dst = self.files_dir / sub
        dst.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (bytes, bytearray)):
            await asyncio.to_thread(dst.write_bytes, bytes(content))
        else:
            src = Path(content)
            await asyncio.to_thread(shutil.move if move else shutil.copyfile, str(src), str(dst))
        size = dst.stat().st_size
        now = time.time()

        def w(c):
            old = []
            if key is not None:   # one blob per (plugin, kind, key): replace the previous one
                old = [r[0] for r in c.execute("SELECT path FROM blobs WHERE plugin=? AND kind=? AND key=?", (plugin, kind, key))]
                c.execute("DELETE FROM blobs WHERE plugin=? AND kind=? AND key=?", (plugin, kind, key))
            c.execute("INSERT INTO blobs (id, plugin, kind, key, path, size, mime, ref_entity, ref_id, created_at, expires_at)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (bid, plugin, kind, key, sub.as_posix(), size, mime, ref[0] if ref else None,
                       ref[1] if ref else None, now, _ttl(ttl)))
            return old
        for p in await self.db.awrite(w):
            self._unlink(p)
        await self._emit(f"blob.{plugin}.{kind}", {"id": bid, "key": key, "size": size}, plugin)
        return bid

    async def blob(self, blob_id: str) -> dict | None:
        r = await self.db.aone("SELECT * FROM blobs WHERE id = ?", (blob_id,))
        if r:
            r["abspath"] = str(self.files_dir / r["path"])
        return r

    async def blob_by_key(self, plugin: str, kind: str, key: str) -> dict | None:
        r = await self.db.aone("SELECT * FROM blobs WHERE plugin=? AND kind=? AND key=? ORDER BY created_at DESC LIMIT 1",
                               (plugin, kind, key))
        if r:
            r["abspath"] = str(self.files_dir / r["path"])
        return r

    def _unlink(self, rel: str) -> None:
        try:
            (self.files_dir / rel).unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("cannot remove %s: %s", rel, e)

    # ------------------------------------------------------------------ links
    async def link_ticket_session(self, ticket_key: str, session_id: str, role: str | None = None) -> None:
        await self.db.aexecute("INSERT OR IGNORE INTO ticket_sessions (ticket_key, session_id, role, created_at) VALUES (?,?,?,?)",
                               (ticket_key, session_id, role, time.time()))
        await self._emit("entity.ticket_sessions.changed", {"ticket": ticket_key, "session": session_id}, "store")

    # ------------------------------------------------------------------ cleanup
    def cleanup_sync(self, now: float | None = None, chunk: int = 500) -> dict[str, int]:
        """Delete expired rows in chunks: each chunk is its own short transaction."""
        now = now or time.time()
        stats: dict[str, int] = {}
        for table in ("events", "jobs", "records", "props", "inbox"):
            total = 0
            while True:
                n = self.db.tx(lambda c, t=table: c.execute(
                    f"DELETE FROM {t} WHERE rowid IN (SELECT rowid FROM {t} WHERE expires_at IS NOT NULL AND expires_at < ? LIMIT ?)",
                    (now, chunk)).rowcount)
                total += n
                if n < chunk:
                    break
            stats[table] = total
        total = 0
        while True:
            def take(c):
                rows = c.execute("SELECT id, path FROM blobs WHERE expires_at IS NOT NULL AND expires_at < ? LIMIT ?",
                                 (now, chunk)).fetchall()
                c.executemany("DELETE FROM blobs WHERE id = ?", [(r[0],) for r in rows])
                return [r[1] for r in rows]
            paths = self.db.tx(take)
            for p in paths:            # files are removed after the rows, outside the transaction
                self._unlink(p)
            total += len(paths)
            if len(paths) < chunk:
                break
        stats["blobs"] = total
        return stats


class PluginStore:
    """The store as a plugin sees it: bound to the plugin's name."""

    def __init__(self, store, plugin: str):
        self._s = store
        self.plugin = plugin

    async def upsert(self, entity: str, row: dict) -> dict:
        return await self._s.upsert(entity, row, source=self.plugin)

    async def upsert_many(self, entity: str, rows: list[dict]) -> int:
        return await self._s.upsert_many(entity, rows, source=self.plugin)

    async def get(self, entity: str, key: str) -> dict | None:
        return await self._s.get(entity, key)

    async def list(self, entity: str, where: dict | None = None, limit: int = 500) -> list[dict]:
        return await self._s.list(entity, where, limit)

    async def put_record(self, kind: str, key: str, data: Any, ttl: float | None = None, ref: tuple[str, str] | None = None) -> bool:
        return await self._s.put_record(self.plugin, kind, key, data, ttl, ref)

    async def get_record(self, kind: str, key: str) -> Any:
        return await self._s.get_record(self.plugin, kind, key)

    async def records(self, kind: str | None = None, ref: tuple[str, str] | None = None, limit: int = 200) -> list[dict]:
        return await self._s.records(self.plugin, kind, ref, limit)

    async def delete_record(self, kind: str, key: str) -> None:
        await self._s.delete_record(self.plugin, kind, key)

    async def set_prop(self, entity: str, entity_id: str, name: str, value: Any, ttl: float | None = None) -> None:
        await self._s.set_prop(self.plugin, entity, entity_id, name, value, ttl)

    async def props(self, entity: str, entity_id: str) -> dict:
        return await self._s.props(entity, entity_id)

    async def put_blob(self, kind: str, key: str | None, content, mime: str = "text/plain", ttl: float | None = None,
                       ref: tuple[str, str] | None = None) -> str:
        return await self._s.put_blob(self.plugin, kind, key, content, mime, ttl, ref)

    async def blob_by_key(self, kind: str, key: str) -> dict | None:
        return await self._s.blob_by_key(self.plugin, kind, key)

    async def link_ticket_session(self, ticket_key: str, session_id: str, role: str | None = None) -> None:
        await self._s.link_ticket_session(ticket_key, session_id, role)


def content_hash(*parts: str) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update(p.encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()[:16]
