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

    # "я все перезапустил и новую сессию завел": the app started the session before the service; the bridge must not
    # fail initialize (Claude Code drops the server for the session), and gets the tools once the service is up
    async def test_a_session_started_before_the_service_gets_nspace_when_it_starts(self):
        import socket
        from aiohttp.test_utils import TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            port = so.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        env.update(PYTHONPATH=str(ROOT), CLAUDE_CODE_SESSION_ID="late-1", NSPACE_CHANNEL="0", NSPACE_MCP_WAIT="1")
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "nspace", "mcp-stdio", "--url", f"http://127.0.0.1:{port}", env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        s = srv = None

        async def say(m):
            p.stdin.write((json.dumps(m) + "\n").encode("utf-8"))
            await p.stdin.drain()

        async def read():
            return json.loads(await asyncio.wait_for(p.stdout.readline(), 20))
        try:
            await say({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
                       "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
            init = await read()
            self.assertTrue(init["result"]["capabilities"]["tools"]["listChanged"])
            await say({"jsonrpc": "2.0", "method": "notifications/initialized"})
            await say({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual((await read())["result"]["tools"], [])
            s, tmp = make_service()
            await s.start()
            srv = TestServer(make_app(s), port=port)
            await srv.start_server()
            self.assertEqual((await read())["method"], "notifications/tools/list_changed")
            await say({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            self.assertIn("speak", {t["name"] for t in (await read())["result"]["tools"]})
            self.assertTrue(any(m.get("session_id") == "late-1" for m in s.mcp.sessions.values()))
        finally:
            p.kill()
            await p.wait()
            if srv:
                await srv.close()
            if s:
                await s.stop()

    # "отправил сообщение и оно зависло": the agent started a stray `listen --once` (in a foreground command, its
    # output to a file) and then its real background one; the stray one took the message and woke no one
    async def test_a_newer_listener_of_a_session_replaces_the_older(self):
        from aiohttp.test_utils import TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        srv = TestServer(make_app(s))
        await srv.start_server()
        procs = []
        try:
            await s.register_session("two-1", name="x", cwd=str(tmp), status="seen", seen=1.0)
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8", "CLAUDE_CODE_SESSION_ID")}
            env.update(PYTHONPATH=str(ROOT))

            async def listen():
                p = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "nspace", "listen", "--session", "two-1", "--once", "--url",
                    str(srv.make_url("")).rstrip("/"), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                procs.append(p)
                for _ in range(200):                                  # until it listens
                    if any((l.meta or {}).get("kind") == "listen" for l in s.bus.listeners()):
                        break
                    await asyncio.sleep(0.05)
                return p
            stray = await listen()
            await asyncio.sleep(1.5)
            real = await listen()
            out, err = await asyncio.wait_for(stray.communicate(), 20)       # replaced: it ends, takes nothing
            self.assertEqual(out.decode("utf-8").strip(), "", err.decode("utf-8", "replace"))
            self.assertIn("took over", err.decode("utf-8", "replace"))
            await s.sessions.send("two-1", "до агента", source="nspace-ide")
            out, err = await asyncio.wait_for(real.communicate(), 20)
            self.assertIn("до агента", out.decode("utf-8"), err.decode("utf-8", "replace"))
        finally:
            for p in procs:
                if p.returncode is None:
                    p.kill()
                    await p.wait()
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
