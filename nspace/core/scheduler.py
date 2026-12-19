"""Schedules. A schedule only emits the event `schedule.<name>`; whoever is subscribed does the work.

Spec (local time):
    every 15m | every 2h | every 30s | every 1d
    every 2h between 09:00-19:00          -- only inside the window
    at 10:00 | at 09:00,13:30             -- daily
    ... weekdays                          -- any of the above, Monday..Friday only

- The next run time is stored. If the service was down when a run was due, the schedule runs once right after
  the start (`data.missed = true`), then continues from now.
- A run's outcome is stored in `schedules` (last_status / last_error), and every run in `schedule_runs`: each
  handler's result, error and traceback (the task manager shows them). The last KEEP runs of a schedule are kept.
- Problems (the status line's red light): a task whose last run failed (until the user dismisses that run or the
  task runs fine), nobody handles it, or it is overdue (it should have run and did not). `scheduler.run` and
  `problems.changed` tell the frontends.
- Runs of one schedule never overlap; different schedules run concurrently.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from dataclasses import dataclass

from nspace.core.bus import Bus
from nspace.db import Database

log = logging.getLogger("nspace.scheduler")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
KEEP = 200


def _short(v, n: int = 2000):
    """A handler's result, for the run's record: JSON if it is, cut to n characters."""
    if v is None:
        return None
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= n else s[:n] + "…"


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
        self._mem_runs: list[dict] = []
        self._started = time.time()
        # problems of others (plugins): name -> (list(): [problem], dismiss(rest of the id) | None); ids "name:..."
        self.sources: dict[str, tuple] = {}
        self._count = None
        self._checked = 0.0

    def add(self, name: str, spec: str, owner: str = "") -> None:
        parse(spec)
        self.specs[name] = (spec, owner)
        if self._task:
            self._spawn(self._register(name))

    def remove_owner(self, owner: str) -> None:
        for n in [n for n, (_, o) in self.specs.items() if o == owner]:
            del self.specs[n]

    async def start(self) -> None:
        self._started = time.time()
        if self.db is not None:                   # runs the last service left unfinished
            await self.db.aexecute("UPDATE schedule_runs SET status = 'interrupted', finished_at = started_at, "
                                   "error = 'the service stopped during the run' WHERE status = 'running'")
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
            rows = [dict(r) for r in self._mem.values()]
        else:
            rows = await self.db.aquery("SELECT * FROM schedules ORDER BY name")
        for r in rows:
            spec, owner = self.specs.get(r["name"], (r.get("spec"), r.get("owner")))
            r["active"] = r["name"] in self.specs      # a plugin that declared it is loaded
            r["running"] = r["name"] in self._running
            r["owner"] = owner or r.get("owner")
            r["handlers"] = [s.owner for s in self.bus._subs if s.pattern != "*" and s.matches(f"schedule.{r['name']}")] \
                if hasattr(self.bus, "_subs") else []
        return rows

    async def runs(self, name: str | None = None, limit: int = 50, before: int | None = None) -> list[dict]:
        """The runs, newest first (without the handlers' outcomes: run() has them)."""
        if self.db is None:
            rs = [r for r in reversed(self._mem_runs) if (name is None or r["name"] == name)
                  and (before is None or r["id"] < before)]
            return [{k: v for k, v in r.items() if k != "outcomes"} for r in rs[:limit]]
        where, args = [], []
        if name:
            where.append("name = ?"); args.append(name)
        if before:
            where.append("id < ?"); args.append(before)
        return await self.db.aquery(
            "SELECT id, name, started_at, finished_at, status, manual, missed, error, seen FROM schedule_runs"
            + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?", (*args, limit))

    async def run(self, run_id: int) -> dict | None:
        """One run with what each handler said."""
        if self.db is None:
            r = next((dict(r) for r in self._mem_runs if r["id"] == run_id), None)
        else:
            r = await self.db.aone("SELECT * FROM schedule_runs WHERE id = ?", (run_id,))
        if r and isinstance(r.get("outcomes"), str):
            try:
                r["outcomes"] = json.loads(r["outcomes"])
            except ValueError:
                pass
        return r

    async def set_enabled(self, name: str, enabled: bool) -> None:
        if self.db is None:
            self._mem.setdefault(name, {"name": name})["enabled"] = int(enabled)
        else:
            await self.db.aexecute("UPDATE schedules SET enabled = ? WHERE name = ?", (int(enabled), name))
        self._wake.set()
        await self._changed()

    def add_problems(self, name: str, list_fn, dismiss_fn=None) -> None:
        """A plugin's problems on the red light too: list_fn() -> [{id: "<name>:..", kind, title, detail, at, open?:
        {command, args} (what Open does), dismiss_text? (asked before Dismiss)}], dismiss_fn(the id after "<name>:").
        Call problems_changed() when they change; time-made ones (a message nobody took) are noticed each tick."""
        self.sources[name] = (list_fn, dismiss_fn)

    def remove_problems(self, name: str) -> None:
        self.sources.pop(name, None)

    async def problems_changed(self) -> None:
        await self._changed()

    async def problems(self) -> list[dict]:
        """What needs the user: failed tasks, tasks nobody handles, tasks that should have run and did not; and the
        problems plugins add (add_problems)."""
        out = []
        for name, (fn, dfn) in list(self.sources.items()):
            try:
                for p in await fn() or []:
                    out.append({"severity": "error", **p, "dismiss": dfn is not None})
            except Exception:  # noqa: BLE001 - a plugin's bad source: logged, the light goes on
                log.exception("problems of %s", name)
        now = time.time()
        for r in await self.rows():
            name = r["name"]
            if not r["active"] or not r.get("enabled", 1):
                continue
            last = (await self.runs(name, limit=1) or [None])[0]
            if last and last["status"] in ("error", "interrupted") and not last.get("seen"):
                out.append({"id": f"run:{last['id']}", "kind": "schedule.failed", "severity": "error", "dismiss": True,
                            "title": f"Scheduled task {name} failed" if last["status"] == "error"
                            else f"Scheduled task {name} was interrupted",
                            "detail": (last.get("error") or "").strip().splitlines()[-1:][0] if last.get("error") else "",
                            "at": last.get("finished_at") or last["started_at"], "schedule": name, "run": last["id"]})
            elif last and last["status"] == "no-handlers" and not last.get("seen"):
                out.append({"id": f"run:{last['id']}", "kind": "schedule.no_handlers", "severity": "error",
                            "title": f"Scheduled task {name}: nobody handles it",
                            "detail": f"no handler of schedule.{name} is loaded (its plugin is off or failed)",
                            "at": last["started_at"], "schedule": name, "run": last["id"]})
            nr = r.get("next_run")
            late = max(self.tick * 3, 120)
            if nr and not r["running"] and now - nr > late and now - self._started > late:
                out.append({"id": f"overdue:{name}", "kind": "schedule.overdue", "severity": "error",
                            "title": f"Scheduled task {name} has not run",
                            "detail": f"it was due {dt.datetime.fromtimestamp(nr):%Y-%m-%d %H:%M}",
                            "at": nr, "schedule": name, "run": (last or {}).get("id")})
        return sorted(out, key=lambda p: -(p.get("at") or 0))

    async def dismiss(self, problem_id: str) -> bool:
        """The user has looked at a failed run: it is no longer a problem (the next failure is)."""
        name, _, rest = problem_id.partition(":")
        if name in self.sources and self.sources[name][1]:
            await self.sources[name][1](rest)
            await self._changed()
            return True
        if not problem_id.startswith("run:"):
            return False
        rid = int(problem_id[4:])
        if self.db is None:
            for r in self._mem_runs:
                if r["id"] == rid:
                    r["seen"] = 1
        else:
            await self.db.aexecute("UPDATE schedule_runs SET seen = 1 WHERE id = ?", (rid,))
        await self._changed()
        return True

    async def _changed(self, run: dict | None = None) -> None:
        if run is not None:
            await self.bus.emit("scheduler.run", {k: v for k, v in run.items() if k != "outcomes"},
                                source="scheduler", persist=False)
        self._count = len(await self.problems())
        await self.bus.emit("problems.changed", {"count": self._count}, source="scheduler", persist=False)

    async def _check_problems(self) -> None:
        """Each tick: problems time makes (a task overdue, a message nobody took) light the light without an event."""
        n = len(await self.problems())
        if n != self._count:
            self._count = n
            await self.bus.emit("problems.changed", {"count": n}, source="scheduler", persist=False)

    async def _run_start(self, name: str, started: float, manual: bool, missed: bool) -> dict:
        row = {"name": name, "started_at": started, "finished_at": None, "status": "running", "manual": int(manual),
               "missed": int(missed), "outcomes": None, "error": None, "seen": 0}
        if self.db is None:
            row["id"] = len(self._mem_runs) + 1
            self._mem_runs.append(row)
            del self._mem_runs[:-KEEP]
            return row

        def ins(c):
            cur = c.execute("INSERT INTO schedule_runs (name, started_at, status, manual, missed) VALUES (?,?,?,?,?)",
                            (name, started, "running", int(manual), int(missed)))
            c.execute(
                "DELETE FROM schedule_runs WHERE name = ? AND id NOT IN "
                "(SELECT id FROM schedule_runs WHERE name = ? ORDER BY id DESC LIMIT ?)", (name, name, KEEP))
            return cur.lastrowid
        row["id"] = await self.db.awrite(ins)
        return row

    async def _run_end(self, row: dict, status: str, outcomes: list[dict], error: str | None) -> None:
        row.update(finished_at=time.time(), status=status, error=error,
                   outcomes=[{"owner": o.get("owner"), "ok": o.get("ok"), "ms": round(o.get("ms") or 0, 1),
                              **({"result": _short(o.get("result"))} if o.get("ok") else
                                 {"error": o.get("error"), "traceback": o.get("traceback")})} for o in outcomes])
        if self.db is not None:
            await self.db.aexecute("UPDATE schedule_runs SET finished_at = ?, status = ?, outcomes = ?, error = ? "
                                   "WHERE id = ?", (row["finished_at"], status,
                                                    json.dumps(row["outcomes"], ensure_ascii=False, default=str),
                                                    error, row["id"]))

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
                if now - self._checked >= self.tick:
                    self._checked = now
                    await self._check_problems()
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
        run = None
        try:
            run = await self._run_start(name, started, manual, missed)
            await self.bus.emit("scheduler.run", {k: v for k, v in run.items() if k != "outcomes"},
                                source="scheduler", persist=False)
            outcomes = []
            try:
                _, outcomes = await self.bus.emit(f"schedule.{name}", {"name": name, "missed": missed, "manual": manual},
                                                  source="scheduler", wait=True)
                errors = [f"{o['owner']}: {o.get('traceback') or o.get('error')}" for o in outcomes if not o["ok"]]
            except Exception as e:  # noqa: BLE001 - the bus itself failed: still a run that failed, not a lost one
                errors = [f"scheduler: {type(e).__name__}: {e}"]
            status = "error" if errors else ("no-handlers" if not outcomes else "ok")
            await self._store(name, last_run=started, last_status=status, last_error="\n".join(errors) or None,
                              runs_inc=True)
            await self._run_end(run, status, outcomes, "\n".join(errors) or None)
            if errors:
                log.error("schedule %s failed:\n%s", name, "\n".join(errors))
            await self._changed(run)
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
