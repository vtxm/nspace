"""Plugins as folders: backend + window part (ui.js) + skills; rpc from the window, ui events, logs, live reload."""
import asyncio
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from nspace.core.bus import Listener
from nspace.web.server import make_app
from tests.helpers import make_service


class PluginPackageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service()
        await self.s.start()
        self.client = TestClient(TestServer(make_app(self.s)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.s.stop()

    async def test_scaffold_rpc_ui_and_logs(self):
        r = await self.s.tools.call("plugin_scaffold", {"name": "hello", "parts": ["backend", "ui", "skill"],
                                                        "description": "says hello"}, None)
        self.assertTrue(r["loaded"], r)
        d = self.tmp / "plugins" / "hello"
        for f in ("plugin.toml", "__init__.py", "ui.js", "skills/hello/SKILL.md"):
            self.assertTrue((d / f).exists(), f)
        ui = (await (await self.client.get("/api/ui/plugins")).json())
        self.assertEqual([p["name"] for p in ui if not p["builtin"]], ["hello"])
        self.assertIn("visualizer", [p["name"] for p in ui])            # the system plugin with a window part
        js = await self.client.get(f"/api/ui/plugins/hello@{ui[0]['version']}/ui.js")
        self.assertEqual(js.status, 200)
        self.assertIn("javascript", js.headers["Content-Type"])
        self.assertIn("export function activate", await js.text())
        self.assertEqual((await self.client.get("/api/ui/plugins/hello/__init__.py")).status, 404)   # no Python source
        self.assertEqual((await self.client.get("/api/ui/plugins/hello/../../x")).status, 404)

        # the window calls the backend; the backend pushes to the window (an event on the bus)
        listener = self.s.bus.add_listener(Listener(["ui.hello.*"]))
        res = await (await self.client.post("/api/plugins/hello/rpc/hello", json={"args": {"who": "Ann"}})).json()
        self.assertEqual(res["result"]["text"], "Hello, Ann!")
        ev = await asyncio.wait_for(listener.queue.get(), 5)
        self.assertEqual((ev["topic"], ev["data"]["data"]), ("ui.hello.count", 1))
        self.s.bus.remove_listener(listener)
        # the agent makes the same call
        self.assertEqual((await self.s.tools.call("plugin_call", {"plugin": "hello", "method": "hello"}, None))["clicks"], 2)
        miss = await self.client.post("/api/plugins/hello/rpc/nope", json={})
        self.assertEqual(miss.status, 404)
        self.assertIn("has no rpc nope", (await miss.json())["error"])

        # an error of the window part reaches plugin_logs; so does a broken backend
        await self.client.post("/api/plugins/hello/log", json={"message": "x is undefined", "stack": "at ui.js:3"})
        (d / "__init__.py").write_text("def setup(ctx):\n    raise RuntimeError('broken on purpose')\n")
        res = await self.s.plugins.reload("hello")
        self.assertFalse(res["loaded"])
        logs = await self.s.tools.call("plugin_logs", {"name": "hello"}, None)
        msgs = " | ".join(f"{r['where']}:{r['message']} {r.get('stack', '')}" for r in logs["log"])
        self.assertIn("window:x is undefined", msgs)
        self.assertIn("broken on purpose", msgs)
        self.assertIn("broken on purpose", logs["failed"])

    async def test_window_only_plugin_and_live_reload(self):
        d = self.tmp / "plugins" / "lens"
        d.mkdir(parents=True)
        (d / "ui.js").write_text("export function activate(ide) {}\n")
        res = await self.s.plugins.reload("lens")
        self.assertTrue(res["loaded"] and res["ui"], res)
        v1 = res["version"]
        listener = self.s.bus.add_listener(Listener(["plugin.reloaded"]))
        await asyncio.sleep(0.3)
        (d / "ui.js").write_text("export function activate(ide) { /* v2 */ }\n")
        ev = await asyncio.wait_for(listener.queue.get(), 15)              # the watcher saw the save
        self.assertEqual(ev["data"]["name"], "lens")
        self.assertNotEqual(ev["data"]["version"], v1)
        # a backend appears: the plugin reloads with it
        (d / "__init__.py").write_text("def setup(ctx):\n    ctx.rpc('ping', lambda a, c: 'pong')\n")
        ev = await asyncio.wait_for(listener.queue.get(), 15)
        while ev["data"]["name"] != "lens":
            ev = await asyncio.wait_for(listener.queue.get(), 15)
        await asyncio.sleep(0.1)
        self.assertEqual(await self.s.tools.call("plugin_call", {"plugin": "lens", "method": "ping"}, None), "pong")
        self.s.bus.remove_listener(listener)

    async def test_plugin_api_reference(self):
        text = await self.s.tools.call("plugin_api", {}, None)
        self.assertIn("ide.views.register", text)
        self.assertIn("@ctx.rpc", text)


class TerminalPluginTest(unittest.IsolatedAsyncioTestCase):
    """The terminal panel's backend: output streams to the window, `cd` carries over, the exit code, Ctrl+C stops."""

    async def asyncSetUp(self):
        import importlib
        mod = importlib.import_module("nspace.plugins.terminal")
        test = self

        class Ui:
            async def emit(self, topic, data=None, frontend=None):
                test.events.append((topic, data))

        class Ctx:
            ui = Ui()
            rpcs = {}

            def rpc(self, name):
                def deco(fn):
                    self.rpcs[name] = fn
                    return fn
                return deco

            async def run(self, args, cwd=None):
                p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                out, err = await p.communicate()
                return p.returncode, out, err

            def on_unload(self, fn):
                test.unload = fn

        self.events = []
        self.ctx = Ctx()
        mod.setup(self.ctx)
        self.dir = Path(tempfile.mkdtemp(prefix="nspace-term-"))
        (self.dir / "sub").mkdir()

    async def asyncTearDown(self):
        self.unload()
        shutil.rmtree(self.dir, True)

    class Call:
        frontend_id = "f1"

    async def term(self, cmd, cwd):
        r = await self.ctx.rpcs["run"]({"cmd": cmd, "cwd": str(cwd)}, self.Call())
        for _ in range(300):
            ex = [d for t, d in self.events if t == "exit" and d["id"] == r["id"]]
            if ex:
                out = "".join(d["text"] for t, d in self.events if t == "out" and d["id"] == r["id"] and not d["err"])
                err = "".join(d["text"] for t, d in self.events if t == "out" and d["id"] == r["id"] and d["err"])
                return out, err, ex[0]
            await asyncio.sleep(0.05)
        self.fail(f"{cmd} did not finish")

    async def test_output_cd_and_exit_code(self):
        out, err, ex = await self.term("echo hello", self.dir)
        self.assertEqual(out.strip(), "hello")
        self.assertEqual(ex["code"], 0)
        self.assertEqual(os.path.realpath(ex["cwd"]), os.path.realpath(self.dir))
        _, _, ex = await self.term("cd sub", self.dir)
        self.assertEqual(os.path.realpath(ex["cwd"]), os.path.realpath(self.dir / "sub"))     # the next command starts there
        out, _, ex = await self.term("exit 3" if os.name != "nt" else "cmd /c exit 3", self.dir)
        self.assertEqual(ex["code"], 3)
        self.assertNotIn("NSPACE-CWD", out)

    async def test_kill_stops_a_running_command(self):
        slow = "Start-Sleep 30" if os.name == "nt" else "sleep 30"
        r = await self.ctx.rpcs["run"]({"cmd": slow, "cwd": str(self.dir)}, self.Call())
        await asyncio.sleep(1.0)
        t0 = time.monotonic()
        self.assertTrue((await self.ctx.rpcs["kill"]({"id": r["id"]}, self.Call()))["killed"])
        for _ in range(200):
            if any(t == "exit" and d["id"] == r["id"] for t, d in self.events):
                break
            await asyncio.sleep(0.05)
        self.assertLess(time.monotonic() - t0, 8)
