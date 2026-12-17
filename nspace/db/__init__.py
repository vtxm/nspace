"""SQLite access without global locks.

Rules (see README, "Конкурентный доступ"):
- every thread has its own connection (WAL, busy_timeout); there is no shared connection and no process-wide lock;
- a write is one short `BEGIN IMMEDIATE` transaction (`Database.tx`); no network or file IO inside it;
- async code never touches SQLite on the event loop: `aread` / `awrite` run the function in a worker thread;
- long work is split into several short transactions (cleanup deletes in chunks, imports write per item).
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")
log = logging.getLogger("nspace.db")


def now() -> float:
    return time.time()


def dumps(v: Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(s: str | None, default: Any = None) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


def row_dict(row: sqlite3.Row | None, json_cols: tuple[str, ...] = ("data", "meta", "params", "result",
                                                                       "progress", "anchor", "value",
                                                                       "capabilities", "meta_schema", "state")) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for c in json_cols:
        if c in d and isinstance(d[c], str):
            d[c] = loads(d[c], d[c])
    return d


class Database:
    def __init__(self, path: str | Path, busy_timeout_ms: int = 5000, slow_write_ms: int = 1000):
        self.path = str(path)
        self.busy_timeout_ms = busy_timeout_ms
        self.slow_write_ms = slow_write_ms
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()   # guards only the list of connections and a counter, never a query
        self._active = 0                     # operations running now (close() waits for them)
        self._idle = threading.Condition(self._all_lock)
        self._closing = False
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ connections
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
            with self._all_lock:
                self._all.append(c)
        return c

    def close(self, timeout: float = 10) -> None:
        """Wait until no operation runs (another thread may still be finishing one), then close every connection.
        Closing a connection while another thread uses it is unsafe in sqlite3; new operations are refused."""
        with self._idle:
            self._closing = True
            self._idle.wait_for(lambda: self._active == 0, timeout)
            for c in self._all:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._all.clear()
        self._local = threading.local()

    def _enter(self) -> None:
        with self._all_lock:
            if self._closing:
                raise sqlite3.ProgrammingError("the database is closed")
            self._active += 1

    def _leave(self) -> None:
        with self._idle:
            self._active -= 1
            if self._active == 0:
                self._idle.notify_all()

    # ------------------------------------------------------------------ sync API
    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Read without an explicit transaction (each statement sees a consistent WAL snapshot)."""
        self._enter()
        try:
            return fn(self.conn())
        finally:
            self._leave()

    def tx(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """One short write transaction. Keep `fn` free of IO and waiting."""
        self._enter()
        try:
            return self._tx(fn)
        finally:
            self._leave()

    def _tx(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        c = self.conn()
        if c.in_transaction:          # nested call from inside another tx: join it
            return fn(c)
        t0 = time.perf_counter()
        c.execute("BEGIN IMMEDIATE")
        waited = (time.perf_counter() - t0) * 1000
        if waited > self.slow_write_ms:
            log.warning("write waited %.0f ms for the write lock", waited)
        try:
            out = fn(c)
            c.execute("COMMIT")
            return out
        except BaseException:
            try:
                c.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def query(self, sql: str, args: tuple | list = ()) -> list[dict]:
        return self.read(lambda c: [row_dict(r) for r in c.execute(sql, args).fetchall()])

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        return self.read(lambda c: row_dict(c.execute(sql, args).fetchone()))

    def execute(self, sql: str, args: tuple | list = ()) -> int:
        """A single write statement in its own transaction; returns lastrowid."""
        return self.tx(lambda c: c.execute(sql, args).lastrowid)

    # ------------------------------------------------------------------ async API
    async def aread(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self.read, fn)

    async def awrite(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self.tx, fn)

    async def aquery(self, sql: str, args: tuple | list = ()) -> list[dict]:
        return await asyncio.to_thread(self.query, sql, args)

    async def aone(self, sql: str, args: tuple | list = ()) -> dict | None:
        return await asyncio.to_thread(self.one, sql, args)

    async def aexecute(self, sql: str, args: tuple | list = ()) -> int:
        return await asyncio.to_thread(self.execute, sql, args)
