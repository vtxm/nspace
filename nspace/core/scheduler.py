"""Schedules. A schedule only emits the event `schedule.<name>`; whoever is subscribed does the work.

Spec (local time):
    every 15m | every 2h | every 30s | every 1d
    every 2h between 09:00-19:00          -- only inside the window
    at 10:00 | at 09:00,13:30             -- daily
    ... weekdays                          -- any of the above, Monday..Friday only

- The next run time is stored. If the service was down when a run was due, the schedule runs once right after
  the start (`data.missed = true`), then continues from now.
- A run's outcome is stored in `schedules` (last_status / last_error); a failing handler's full traceback goes
  to the log.
- Runs of one schedule never overlap; different schedules run concurrently.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from dataclasses import dataclass

from nspace.core.bus import Bus
from nspace.db import Database

log = logging.getLogger("nspace.scheduler")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass
class Spec:
    every: float | None = None
    at: list[tuple[int, int]] | None = None
    window: tuple[tuple[int, int], tuple[int, int]] | None = None
    weekdays: bool = False


def parse(spec: str) -> Spec:
    s = spec.strip().lower()
    out = Spec()
    if s.endswith(" weekdays"):
        out.weekdays = True
        s = s[: -len(" weekdays")].strip()
    m = re.fullmatch(r"every\s+(\d+(?:\.\d+)?)\s*([smhd])(?:\s+between\s+(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2}))?", s)
    if m:
        out.every = float(m.group(1)) * _UNITS[m.group(2)]
        if out.every <= 0:
            raise ValueError(f"bad schedule spec: {spec!r}")
        if m.group(3):
            out.window = ((int(m.group(3)), int(m.group(4))), (int(m.group(5)), int(m.group(6))))
        return out
    m = re.fullmatch(r"at\s+(\d{1,2}:\d{2}(?:\s*,\s*\d{1,2}:\d{2})*)", s)
    if m:
        out.at = sorted(tuple(int(x) for x in t.strip().split(":")) for t in m.group(1).split(","))  # type: ignore
        return out
    raise ValueError(f"bad schedule spec: {spec!r} (use 'every 15m', 'every 2h between 09:00-19:00', 'at 10:00')")


def _minutes(hm: tuple[int, int]) -> int:
    return hm[0] * 60 + hm[1]


def _ok_day(d: dt.datetime, sp: Spec) -> bool:
    return not sp.weekdays or d.weekday() < 5


def next_run(spec: str | Spec, after: float) -> float:
    """The first run time strictly after `after` (epoch seconds, local-time rules)."""
    sp = parse(spec) if isinstance(spec, str) else spec
    base = dt.datetime.fromtimestamp(after)
    if sp.at:
        for day in range(0, 9):
            d = (base + dt.timedelta(days=day)).replace(second=0, microsecond=0)
            if not _ok_day(d, sp):
                continue
            for h, m in sp.at:
                cand = d.replace(hour=h, minute=m)
                if cand.timestamp() > after:
                    return cand.timestamp()
        raise ValueError("no next run")
    assert sp.every
    cand = after + sp.every
    if not sp.window and not sp.weekdays:
        return cand
    for _ in range(0, 2000):
        d = dt.datetime.fromtimestamp(cand)
        mins = d.hour * 60 + d.minute
        lo, hi = (_minutes(sp.window[0]), _minutes(sp.window[1])) if sp.window else (0, 24 * 60)
        if _ok_day(d, sp) and lo <= mins <= hi:
            return cand
        # jump to the window start of this day or the next one
        start = d.replace(hour=lo // 60, minute=lo % 60, second=0, microsecond=0)
        if mins > hi or start.timestamp() <= cand:
            start += dt.timedelta(days=1)
        cand = start.timestamp()
    raise ValueError("no next run")


class Scheduler:
    def __init__(self, db: Database | None, bus: Bus, tick: float = 30):
        self.db = db
        self.bus = bus
        self.tick = tick
        self.specs: dict[str, tuple[str, str]] = {}      # name -> (spec, owner)
        self._mem: dict[str, dict] = {}
        self._running: set[str] = set()
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._stopping = False
        self._tasks: set[asyncio.Task] = set()

    def add(self, name: str, spec: str, owner: str = "") -> None:
        parse(spec)
        self.specs[name] = (spec, owner)
        if self._task:
            self._spawn(self._register(name))

    def remove_owner(self, owner: str) -> None:
        for n in [n for n, (_, o) in self.specs.items() if o == owner]:
            del self.specs[n]

    async def start(self) -> None:
        for name in list(self.specs):
            await self._register(name)
        self._task = asyncio.create_task(self._loop(), name="scheduler")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for t in list(self._tasks):
            t.cancel()

    async def _register(self, name: str) -> None:
        if name not in self.specs:          # removed meanwhile (a plugin reload)
            return
        spec, owner = self.specs[name]
        now = time.time()
        sp = parse(spec)
        first = now if sp.every and not sp.window and not sp.weekdays else next_run(sp, now)
        if self.db is None:
            row = self._mem.setdefault(name, {"name": name, "spec": spec, "next_run": first, "last_run": None})
            if row["spec"] != spec:
                row.update(spec=spec, next_run=first)
            self._wake.set()
            return

        def up(c):
            r = c.execute("SELECT spec, next_run FROM schedules WHERE name = ?", (name,)).fetchone()
            if r is None:
                c.execute("INSERT INTO schedules (name, spec, owner, next_run) VALUES (?,?,?,?)", (name, spec, owner, first))
            elif r[0] != spec:
                # the spec changed: keep a missed run (next_run in the past) but recompute a future one
                nr = r[1] if r[1] is not None and r[1] <= now else next_run(sp, now)
                c.execute("UPDATE schedules SET spec = ?, owner = ?, next_run = ? WHERE name = ?", (spec, owner, nr, name))
        await self.db.awrite(up)
        self._wake.set()

    async def rows(self) -> list[dict]:
        if self.db is None:
            return list(self._mem.values())
        return await self.db.aquery("SELECT * FROM schedules ORDER BY name")

    async def run_now(self, name: str) -> None:
        if name not in self.specs:
            raise KeyError(name)
        self._spawn(self._fire(name, missed=False, manual=True))

    async def _loop(self) -> None:
        # a stop flag as well as cancel(): in Python 3.11 wait_for() can swallow a cancel that lands while the
        # event is being set, and the loop would go on forever
        while not self._stopping:
            try:
                now = time.time()
                rows = await self.rows()
                soonest = now + self.tick
                for r in rows:
                    name = r["name"]
                    if name not in self.specs or not r.get("enabled", 1) or r.get("next_run") is None:
                        continue
                    if r["next_run"] <= now and name not in self._running:
                        missed = now - r["next_run"] > max(self.tick * 2, 60)
                        self._spawn(self._fire(name, missed=missed))
                    else:
                        soonest = min(soonest, r["next_run"])
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=max(0.05, soonest - time.time()))
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("scheduler loop")
                await asyncio.sleep(1)

    async def _fire(self, name: str, missed: bool, manual: bool = False) -> None:
        if name in self._running:
            return
        self._running.add(name)
        spec, _ = self.specs[name]
        started = time.time()
        # move next_run first, so a crash in the handlers does not make it fire in a loop
        nr = next_run(spec, started)
        await self._store(name, next_run=nr)
        try:
            _, outcomes = await self.bus.emit(f"schedule.{name}", {"name": name, "missed": missed, "manual": manual},
                                              source="scheduler", wait=True)
            errors = [f"{o['owner']}: {o.get('traceback') or o.get('error')}" for o in outcomes if not o["ok"]]
            status = "error" if errors else ("no-handlers" if not outcomes else "ok")
            await self._store(name, last_run=started, last_status=status, last_error="\n".join(errors) or None,
                              runs_inc=True)
            if errors:
                log.error("schedule %s failed:\n%s", name, "\n".join(errors))
        finally:
            self._running.discard(name)
            self._wake.set()

    async def _store(self, name: str, runs_inc: bool = False, **fields) -> None:
        if self.db is None:
            row = self._mem.setdefault(name, {"name": name})
            row.update(fields)
            if runs_inc:
                row["runs"] = row.get("runs", 0) + 1
            return
        cols = ", ".join(f"{k} = ?" for k in fields) + (", runs = runs + 1" if runs_inc else "")
        await self.db.aexecute(f"UPDATE schedules SET {cols} WHERE name = ?", (*fields.values(), name))

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
