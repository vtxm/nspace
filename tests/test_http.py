import asyncio
import json
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from nspace.web.server import make_app
from tests.helpers import make_service


class HttpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"service": {"token": "secret"}})
        await self.s.start()
        self.client = TestClient(TestServer(make_app(self.s)))
        await self.client.start_server()
        self.h = {"Authorization": "Bearer secret"}

    async def asyncTearDown(self):
        await self.client.close()
        await self.s.stop()

    async def test_auth_and_status(self):
        r = await self.client.get("/api/status")
        self.assertEqual(r.status, 401)
        r = await self.client.get("/api/health")
        self.assertEqual(r.status, 200)
        from nspace import __version__
        v = (await r.json())["version"]                                     # which code runs: a bug report says it
        self.assertEqual(v["version"], __version__)
        self.assertRegex(v.get("commit", "abc1234"), r"^[0-9a-f]{7,}$")
        r = await self.client.get("/api/status", headers=self.h)
        j = await r.json()
        import nspace.db.patches as patches                              # the last patch's version, not a number
        last = max(int(f.name[1:5]) for f in Path(patches.__file__).parent.glob("p[0-9]*_*.py"))
        self.assertEqual(j["schema_version"], last)

    async def test_job_202_then_events(self):
        async def work(job):
            await job.stage("half")
            return 42
        self.s.jobs.register("t.http", work)
        r = await self.client.post("/api/jobs", json={"kind": "t.http"}, headers=self.h)
        self.assertEqual(r.status, 202)
        jid = (await r.json())["id"]
        done = await self.s.jobs.wait(jid, 5)
        self.assertEqual(done["result"], 42)
        r = await self.client.get(f"/api/jobs/{jid}", headers=self.h)
        self.assertEqual((await r.json())["status"], "done")

    async def test_sse_resume(self):
        e1 = await self.s.bus.emit("ui.click", {"n": 1})
        await self.s.bus.emit("ui.click", {"n": 2})
        resp = await self.client.get("/api/events?topics=ui.*", headers={**self.h, "Last-Event-ID": str(e1["id"])})
        buf = b""
        while b"connected" not in buf:
            buf += await asyncio.wait_for(resp.content.readany(), 3)
        datas = [json.loads(l[5:]) for l in buf.decode().splitlines() if l.startswith("data:")]
        self.assertEqual([d["data"]["n"] for d in datas], [2])
        await self.client.post("/api/events", json={"topic": "ui.click", "data": {"n": 3}}, headers=self.h)
        buf = b""
        while b'"n": 3' not in buf:
            buf += await asyncio.wait_for(resp.content.readany(), 3)
        resp.close()

    async def test_hook_listen_and_send(self):
        r = await self.client.post("/api/agent/hook", json={"hook_event_name": "SessionStart", "session_id": "L1"}, headers=self.h)
        self.assertIn("L1", (await r.json())["hookSpecificOutput"]["additionalContext"])
        resp = await self.client.get("/api/agent/listen?session=L1", headers=self.h)
        await asyncio.sleep(0.05)
        r = await self.client.post("/api/agent/sessions/L1/send", json={"text": "hi there"}, headers=self.h)
        self.assertEqual(r.status, 202)
        line = b""
        while not line.strip():
            line = await asyncio.wait_for(resp.content.readline(), 3)
        self.assertEqual(json.loads(line)["text"], "hi there")
        resp.close()
        r = await self.client.get("/api/agent/sessions/L1/inbox", headers=self.h)
        self.assertEqual((await r.json())[0]["delivered_via"], "listen")

    async def test_mcp_endpoint(self):
        r = await self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, headers=self.h)
        sid = r.headers["Mcp-Session-Id"]
        r = await self.client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                                   headers={**self.h, "Mcp-Session-Id": sid})
        self.assertEqual(r.status, 202)
        r = await self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                 "params": {"name": "nspace_status", "arguments": {}}},
                                   headers={**self.h, "Mcp-Session-Id": sid})
        self.assertIn("instance", (await r.json())["result"]["content"][0]["text"])

    async def test_a_restarted_service_binds_the_connection_again(self):
        """After a restart the service does not know the bridge's Mcp-Session-Id: the agent's session, sent with every
        request, binds it again (else its tool calls and jobs are nobody's: no progress in its chat)."""
        r = await self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": "nspace_status", "arguments": {}}},
                                   headers={**self.h, "Mcp-Session-Id": "from-before-the-restart", "X-Agent-Session": "S-9"})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.s.mcp._bound("from-before-the-restart"), "S-9")

    async def test_frontend_and_batch_flow(self):
        r = await self.client.post("/api/frontends/register", json={"kind": "vscode", "meta_schema": {"branch": "string"}}, headers=self.h)
        fe = (await r.json())["id"]
        await self.s.sessions.register("B1", name="GG-1 x")
        r = await self.client.post("/api/batches", headers=self.h, json={
            "session": "GG-1", "frontend": fe, "meta": {"branch": "main"},
            "items": [{"thread_id": "t-fixed", "anchor": {"file": "a.py", "start": {"line": 0}, "snippet": "x = 1"}, "text": "?"}]})
        b = await r.json()
        self.assertEqual(b["threads"], ["t-fixed"])
        r = await self.client.post("/api/threads/reply", headers=self.h,
                                   json={"batch_id": b["id"], "replies": [{"thread_id": "t-fixed", "text": "answer"}]})
        self.assertEqual((await r.json())["status"], "answered")


class CollectorTest(unittest.IsolatedAsyncioTestCase):
    """A collector forwards its plugins' writes and events to a real backend."""

    async def test_ingest_and_proxy(self):
        backend, _ = make_service()
        await backend.start()
        bclient = TestClient(TestServer(make_app(backend)))
        await bclient.start_server()
        url = str(bclient.make_url("")).rstrip("/")
        col, _ = make_service({"service": {"mode": "collector", "backend_url": url}})
        await col.start()
        try:
            await col.store.upsert("tickets", {"key": "C-1", "title": "from collector"})
            await col.store.put_record("x", "k", "a", {"v": 1})
            await col.bus.emit("collector.hello", {"x": 1})
            row = None
            for _ in range(100):
                row = await backend.store.get("tickets", "C-1")
                if row and await backend.store.get_record("x", "k", "a"):
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(row["title"], "from collector")
            self.assertEqual(await backend.store.get_record("x", "k", "a"), {"v": 1})
            recent = [e["topic"] for e in await backend.bus.recent("collector.*")]
            for _ in range(40):
                if "collector.hello" in recent:
                    break
                await asyncio.sleep(0.05)
                recent = [e["topic"] for e in await backend.bus.recent("collector.*")]
            self.assertIn("collector.hello", recent)
            # tools: local ones plus the backend's
            names = {t["name"] for t in await col.tool_list()}
            self.assertIn("query", names)            # backend-only tool, listed through the collector
            res = await col.tool_call("query", {"entity": "tickets"}, __import__("nspace.plugin", fromlist=["ToolCall"]).ToolCall())
            self.assertEqual(res[0]["key"], "C-1")
            # proxy: the collector's HTTP API forwards backend routes
            cclient = TestClient(TestServer(make_app(col)))
            await cclient.start_server()
            r = await cclient.get("/api/entities/tickets")
            self.assertEqual((await r.json())[0]["key"], "C-1")
            await cclient.close()
        finally:
            await col.stop()
            await bclient.close()
            await backend.stop()
