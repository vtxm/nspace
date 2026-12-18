"""`nspace mcp-stdio`, the bridge Claude Code runs: a real subprocess over pipes, against a test service."""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class StdioBridgeTest(unittest.IsolatedAsyncioTestCase):
    # "название сессии записано как nspace ��������� ������": on Windows a pipe is cp1251 by default, Claude Code reads UTF-8
    async def test_cyrillic_goes_both_ways_as_utf8(self):
        from aiohttp.test_utils import TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        srv = TestServer(make_app(s))
        await srv.start_server()
        try:
            await s.register_session("sess-1", name="агентская сессия", cwd=str(tmp), status="seen", seen=1.0)
            await s.sessions.send("sess-1", "видишь моё сообщение? это из IDE", source="nspace-ide")
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
            env.update(PYTHONPATH=str(ROOT), CLAUDE_CODE_SESSION_ID="sess-1", NSPACE_CHANNEL="0")
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "nspace", "mcp-stdio", "--url", str(srv.make_url("")).rstrip("/"), env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "inbox_read", "arguments": {}}}]
            raw = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs).encode("utf-8")
            out, err = await asyncio.wait_for(p.communicate(raw), 60)
            text = out.decode("utf-8")                       # strict: cp1251 bytes fail here
            self.assertNotIn("\ufffd", text)
            self.assertIn("видишь моё сообщение? это из IDE", text, err.decode("utf-8", "replace"))
            init = json.loads(text.splitlines()[0])
            self.assertIn("-m nspace listen", init["result"]["instructions"], "no channel: the agent is asked to listen")
        finally:
            await srv.close()
            await s.stop()

    # the Claude app starts sessions without channels: the session hears nspace through `nspace listen` (Monitor), which
    # knows its session from Claude Code's environment and takes messages to any transcript of the app's session
    async def test_listen_in_a_session_wakes_it_with_the_message(self):
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        srv = TestServer(make_app(s))
        await srv.start_server()
        p = None
        try:
            await s.register_session("t-old", name="x", cwd=str(tmp), status="seen", seen=1.0, data={"app_id": "local_7"})
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
            env.update(PYTHONPATH=str(ROOT), CLAUDE_CODE_SESSION_ID="t-new", CLAUDE_CODE_HOST_SESSION_ID="local_7")
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "nspace", "listen", "--url", str(srv.make_url("")).rstrip("/"), env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            for _ in range(100):                                      # until it listens
                if any((l.meta or {}).get("kind") == "listen" for l in s.bus.listeners()):
                    break
                await asyncio.sleep(0.05)
            async with TestClient(srv) as c:
                await (await c.post("/api/plugins/agents/rpc/send", json={"args": {"id": "t-old", "text": "привет из IDE"}})).json()
                line = (await asyncio.wait_for(p.stdout.readline(), 10)).decode("utf-8")
                self.assertIn("привет из IDE", line)
                self.assertIn("[nspace message", line)
                await s.sessions.send("t-old", "ещё одно", source="nspace-ide")
                ch = await (await c.post("/api/plugins/agents/rpc/chat", json={"args": {"id": "t-old"}})).json()
                self.assertEqual(ch.get("result", ch)["delivery"], "listen")
        finally:
            if p and p.returncode is None:
                p.kill()
                await p.wait()
            await srv.close()
            await s.stop()

    # `nspace listen --once` (a background command: no 30-minute limit, nothing wakes the session while it is idle):
    # it exits with every message that was waiting, none is lost between two runs of it
    async def test_listen_once_exits_with_all_waiting_messages(self):
        from aiohttp.test_utils import TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        srv = TestServer(make_app(s))
        await srv.start_server()
        try:
            await s.register_session("t-1", name="x", cwd=str(tmp), status="active")
            await s.sessions.send("t-1", "первое", source="nspace-ide")
            await s.sessions.send("t-1", "второе", source="nspace-ide")
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
            env.update(PYTHONPATH=str(ROOT))
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "nspace", "listen", "--once", "--session", "t-1", "--url", str(srv.make_url("")).rstrip("/"),
                env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, _ = await asyncio.wait_for(p.communicate(), 20)
            text = out.decode("utf-8")
            self.assertEqual(p.returncode, 0)
            self.assertIn("первое", text)
            self.assertIn("второе", text)
            self.assertEqual(await s.sessions.take("t-1", "hook"), [])     # taken: not delivered twice
        finally:
            await srv.close()
            await s.stop()
