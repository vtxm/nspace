import asyncio
import datetime as dt
import time
import unittest

from nspace.core.scheduler import next_run, parse
from tests.helpers import make_service


class SchedulerSpecTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("every 15m").every, 900)
        self.assertEqual(parse("at 10:00, 18:30").at, [(10, 0), (18, 30)])
        self.assertTrue(parse("every 2h between 09:00-19:00 weekdays").weekdays)
        with self.assertRaises(ValueError):
            parse("sometimes")

    def test_next_run(self):
        base = dt.datetime(2026, 12, 16, 20, 0).timestamp()       # Wednesday 20:00
        self.assertEqual(next_run("every 30m", base), base + 1800)
        n = dt.datetime.fromtimestamp(next_run("at 10:00", base))
        self.assertEqual((n.day, n.hour), (17, 10))
        n = dt.datetime.fromtimestamp(next_run("every 2h between 09:00-19:00", base))
        self.assertEqual((n.day, n.hour, n.minute), (17, 9, 0))
        fri = dt.datetime(2026, 12, 18, 20, 0).timestamp()
        n = dt.datetime.fromtimestamp(next_run("at 10:00 weekdays", fri))
        self.assertEqual(n.weekday(), 0)


class CoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service()
        await self.s.start()

    async def asyncTearDown(self):
        await self.s.stop()

    async def test_bus_persist_wait_replay(self):
        got = []
        self.s.bus.subscribe("t.*", lambda ev: got.append(ev["topic"]), owner="test")

        def boom(ev):
            raise ValueError("nope")
        self.s.bus.subscribe("t.x", boom, owner="bad")
        ev, outcomes = await self.s.bus.emit("t.x", {"a": 1}, wait=True)
        self.assertGreater(ev["id"], 0)
        self.assertEqual(sorted(o["ok"] for o in outcomes), [False, True])
        self.assertIn("ValueError", [o for o in outcomes if not o["ok"]][0]["traceback"])
        e2 = await self.s.bus.emit("t.y")
        await asyncio.sleep(0.05)
        self.assertEqual(got, ["t.x", "t.y"])
        replay = await self.s.bus.replay(ev["id"], ["t.*"])
        self.assertEqual([e["id"] for e in replay], [e2["id"]])

    async def test_jobs(self):
        events = []
        self.s.bus.subscribe("job.*", lambda ev: events.append(ev["topic"]), owner="t")

        async def work(job):
            await job.stage("one")
            await job.stage("two", {"n": 2})
            return {"ok": job.params["x"]}

        async def fail(job):
            raise RuntimeError("bad")
        self.s.jobs.register("t.work", work)
        self.s.jobs.register("t.fail", fail)
        j = await self.s.jobs.submit("t.work", {"x": 5})
        self.assertEqual(j["status"], "queued")
        done = await self.s.jobs.wait(j["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["result"], {"ok": 5})
        self.assertEqual([p["stage"] for p in done["progress"]], ["one", "two"])
        f = await self.s.jobs.wait((await self.s.jobs.submit("t.fail"))["id"], 5)
        self.assertEqual(f["status"], "failed")
        self.assertIn("RuntimeError: bad", f["error"])
        await asyncio.sleep(0.05)
        for t in ("job.queued", "job.started", "job.progress", "job.done", "job.failed"):
            self.assertIn(t, events)

    async def test_job_dedupe_and_lane_order(self):
        order = []
        gate = asyncio.Event()

        async def slow(job):
            order.append(job.params["n"])
            await gate.wait()
        self.s.jobs.register("t.slow", slow, lane="one")
        a = await self.s.jobs.submit("t.slow", {"n": 1}, dedupe="k")
        b = await self.s.jobs.submit("t.slow", {"n": 2}, dedupe="k")
        self.assertEqual(a["id"], b["id"])
        c = await self.s.jobs.submit("t.slow", {"n": 3})
        await asyncio.sleep(0.1)
        self.assertEqual(order, [1])            # one lane, one worker: linearized
        gate.set()
        await self.s.jobs.wait(c["id"], 5)
        self.assertEqual(order, [1, 3])

    async def test_store_entities_props_records_ttl_blobs(self):
        st = self.s.store
        await st.upsert("tickets", {"key": "GG-1", "title": "a", "status": "Open", "sprint": "S1"})
        row = await st.upsert("tickets", {"key": "GG-1", "status": "Done", "points": 3})
        self.assertEqual(row["status"], "Done")
        self.assertEqual(row["data"], {"sprint": "S1", "points": 3})
        with self.assertRaises(ValueError):
            await st.upsert("not_a_table", {"id": 1})
        await st.set_prop("ext", "tickets", "GG-1", "risk", "high")
        await st.set_prop("ext", "tickets", "GG-1", "tmp", 1, ttl=-1)          # already expired
        self.assertTrue(await st.put_record("ext", "note", "k", {"v": 1}, ref=("tickets", "GG-1")))
        self.assertFalse(await st.put_record("ext", "note", "k", {"v": 1}))     # unchanged
        await st.put_record("ext", "note", "old", {"v": 0}, ttl=-1)
        bid = await st.put_blob("ext", "log", "build-1", b"line\n" * 10, ttl=-1)
        b = await st.blob(bid)
        self.assertTrue(__import__("os").path.exists(b["abspath"]))
        await asyncio.to_thread(st.cleanup_sync)     # (the core.cleanup schedule may have run first: check the state)
        self.assertIsNone(await st.get_record("ext", "note", "old"))
        self.assertIsNone(await st.blob(bid))
        self.assertFalse(__import__("os").path.exists(b["abspath"]))
        self.assertEqual(await st.props("tickets", "GG-1"), {"ext.risk": "high"})
        self.assertEqual(len(await st.records(ref=("tickets", "GG-1"))), 1)

    async def test_scheduler_missed_run_at_start(self):
        await self.s.stop()
        # a schedule whose next run was due an hour ago, as if the service had been down
        s2_cfg = self.s.config
        from nspace.service import Service
        s2 = Service(s2_cfg)
        await asyncio.to_thread(__import__("nspace.db.migrate", fromlist=["migrate"]).migrate, s2.db)
        s2.db.execute("INSERT INTO schedules (name, spec, owner, next_run) VALUES ('t.daily', 'at 03:00', 't', ?)",
                      (time.time() - 3600,))
        seen = []
        s2.bus.subscribe("schedule.t.daily", lambda ev: seen.append(ev["data"]), owner="t")
        s2.scheduler.add("t.daily", "at 03:00", owner="t")
        await s2.start()
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0]["missed"])
        await asyncio.sleep(0.05)
        row = [r for r in await s2.scheduler.rows() if r["name"] == "t.daily"][0]
        self.assertEqual(row["last_status"], "ok")
        self.assertGreater(row["next_run"], time.time())
        await s2.stop()
        self.s, _ = make_service()
        await self.s.start()

    async def test_scheduler_error_is_recorded(self):
        def bad(ev):
            raise KeyError("x")
        self.s.bus.subscribe("schedule.t.bad", bad, owner="t")
        self.s.scheduler.add("t.bad", "every 1h", owner="t")
        for _ in range(100):
            rows = {r["name"]: r for r in await self.s.scheduler.rows()}
            if rows.get("t.bad", {}).get("last_status"):
                break
            await asyncio.sleep(0.02)
        self.assertEqual(rows["t.bad"]["last_status"], "error")
        self.assertIn("KeyError", rows["t.bad"]["last_error"])

    async def test_scheduler_runs_and_problems(self):
        """The task manager's data: every run with what each handler said; a failed run is a problem until the user
        dismisses it or the task runs fine; a task nobody handles is one too."""
        state = {"fail": True}

        def job(ev):
            if state["fail"]:
                raise RuntimeError("the build server said 503")
            return {"fetched": 3}
        self.s.bus.subscribe("schedule.t.job", job, owner="collector")
        self.s.scheduler.add("t.job", "every 1h", owner="collector")
        self.s.scheduler.add("t.orphan", "every 1h", owner="gone")
        seen = []
        self.s.bus.subscribe("problems.changed", lambda ev: seen.append(ev["data"]["count"]), owner="test")

        async def runs_of(name, n):
            for _ in range(200):
                rs = await self.s.scheduler.runs(name)
                if len(rs) >= n and rs[0]["status"] != "running":
                    return rs
                await asyncio.sleep(0.02)
            self.fail(f"{name}: {rs}")
        rs = await runs_of("t.job", 1)
        self.assertEqual(rs[0]["status"], "error")
        run = await self.s.scheduler.run(rs[0]["id"])
        self.assertEqual(run["outcomes"][0]["owner"], "collector")
        self.assertIn("RuntimeError: the build server said 503", run["outcomes"][0]["traceback"])
        await runs_of("t.orphan", 1)
        probs = {p["schedule"]: p for p in await self.s.scheduler.problems()}
        self.assertEqual(probs["t.job"]["kind"], "schedule.failed")
        self.assertIn("503", probs["t.job"]["detail"])
        self.assertEqual(probs["t.job"]["run"], rs[0]["id"])
        self.assertEqual(probs["t.orphan"]["kind"], "schedule.no_handlers")
        self.assertTrue(seen and seen[-1] >= 1)
        rows = {r["name"]: r for r in await self.s.scheduler.rows()}
        self.assertEqual(rows["t.job"]["handlers"], ["collector"])
        self.assertTrue(rows["t.job"]["active"])
        # dismissed: no longer a problem; a run that is fine: none either
        self.assertTrue(await self.s.scheduler.dismiss(probs["t.orphan"]["id"]))
        self.assertNotIn("t.orphan", {p["schedule"] for p in await self.s.scheduler.problems()})
        state["fail"] = False
        await self.s.scheduler.run_now("t.job")
        rs = await runs_of("t.job", 2)
        self.assertEqual(rs[0]["status"], "ok")
        self.assertEqual((await self.s.scheduler.run(rs[0]["id"]))["outcomes"][0]["result"], '{"fetched": 3}')
        self.assertNotIn("t.job", {p["schedule"] for p in await self.s.scheduler.problems()})
        # off: not a problem, and not run
        await self.s.scheduler.set_enabled("t.job", False)
        self.assertEqual({r["name"]: r for r in await self.s.scheduler.rows()}["t.job"]["enabled"], 0)
