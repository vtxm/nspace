import asyncio
import json
import unittest

from aiohttp.test_utils import TestClient, TestServer

from nspace.plugin import Tool, ToolCall
from nspace.web.server import make_app
from tests.helpers import make_service


class EditorControlTest(unittest.IsolatedAsyncioTestCase):
    """The agent drives a frontend: commands go out as events, results come back over HTTP, in order."""

    async def asyncSetUp(self):
        self.s, _ = make_service()
        await self.s.start()
        self.client = TestClient(TestServer(make_app(self.s)))
        await self.client.start_server()
        self.log = []

    async def asyncTearDown(self):
        for t in getattr(self, "tasks", []):
            t.cancel()
        await self.client.close()
        await self.s.stop()

    async def frontend(self, name, focused=False, fail=None):
        r = await self.client.post("/api/frontends/register", json={"kind": "vscode", "name": name, "focused": focused,
                                                                    "commands": ["editor.state", "editor.show", "editor.clear"]})
        fid = (await r.json())["id"]
        resp = await self.client.get(f"/api/events?frontend={fid}&topics=frontend.command")

        async def serve():
            buf = b""
            while True:
                buf += await resp.content.readany()
                while b"\n\n" in buf:
                    block, buf = buf.split(b"\n\n", 1)
                    data = [l[5:] for l in block.decode().splitlines() if l.startswith("data:")]
                    if not data:
                        continue
                    d = json.loads("".join(data))["data"]
                    if d["frontend"] != fid:
                        continue
                    a = d["args"]
                    self.log.append(f"{name}:{d['command']}:{a.get('line', '')}")
                    await asyncio.sleep(0.05)                    # the editor takes a moment
                    if fail:
                        body = {"id": d["id"], "ok": False, "error": fail}
                    elif d["command"] == "editor.state":
                        body = {"id": d["id"], "ok": True, "result": {"file": "src/A.java", "line": 3}}
                    else:
                        body = {"id": d["id"], "ok": True, "result": {"file": a.get("file"), "line": a.get("line")}}
                    await self.client.post(f"/api/frontends/{fid}/result", json=body)
        self.tasks = getattr(self, "tasks", []) + [asyncio.create_task(serve())]
        for _ in range(50):
            if self.s.frontend_alive(fid):
                break
            await asyncio.sleep(0.02)
        return fid

    def fake_speech(self):
        async def say(job):
            self.log.append("say-start:" + job.params["text"])
            await asyncio.sleep(0.2)
            self.log.append("say-end")
        self.s.jobs.register("t.say", say, lane="t.say")

        async def speak(args, call):
            job = await self.s.jobs.submit("t.say", {"text": args["text"]})
            return {"job": job["id"]}
        self.s.tools.add(Tool("speak", "", {}, speak, "test"))

    async def test_walkthrough_is_sequential(self):
        self.fake_speech()
        await self.frontend("A", focused=True)
        res = await self.s.tools.call("editor_show", {"steps": [
            {"file": "src/A.java", "line": 10, "end_line": 12, "say": "first"},
            {"file": "src/A.java", "line": 30, "say": "second"}]}, ToolCall(service=self.s))
        self.assertEqual(self.log, ["A:editor.show:10", "say-start:first", "say-end",
                                    "A:editor.show:30", "say-start:second", "say-end"])
        self.assertEqual([st["voice"] for st in res["steps"]], ["done", "done"])

    async def test_a_walk_stops(self):
        """Stop in the chat (or a walk played again from it): the walk being shown ends after the step it is at."""
        self.fake_speech()
        await self.frontend("A", focused=True)
        steps = [{"file": "src/A.java", "line": n, "say": f"s{n}"} for n in (1, 2, 3)]
        run = asyncio.create_task(self.s.tools.call("editor_show", {"steps": steps}, ToolCall(service=self.s)))
        for _ in range(100):
            if "say-start:s1" in self.log:
                break
            await asyncio.sleep(0.02)
        await self.s.tools.call("editor_show_stop", {}, ToolCall(service=self.s))
        res = await run
        self.assertTrue(res["stopped"])
        self.assertEqual([x for x in self.log if x.startswith("say-start")], ["say-start:s1"])

    async def test_a_walk_step_is_short_and_may_point_at_the_visualization(self):
        await self.frontend("A", focused=True)
        with self.assertRaisesRegex(ValueError, "300 characters"):
            await self.s.tools.call("editor_show", {"steps": [{"file": "src/A.java", "line": 1, "say": "слово " * 80}]},
                                    ToolCall(service=self.s))
        self.assertEqual(self.log, [])                       # refused before anything was shown
        res = await self.s.tools.call("editor_show", {"steps": [{"viz": {"ids": ["LeaseUpdater"]}, "say": "вот он"}],
                                                      "speak": False}, ToolCall(service=self.s))
        self.assertEqual(len(res["steps"]), 1)

    async def test_target_frontend(self):
        a = await self.frontend("A", focused=True)
        b = await self.frontend("B")
        # no session link: the focused window
        await self.s.tools.call("editor_open", {"file": "x.py", "line": 2}, ToolCall(service=self.s))
        self.assertEqual(self.log[-1], "A:editor.show:2")
        # the session's user wrote from B (a code review batch): its editor tools act in B
        await self.s.sessions.register("S1")
        await self.s.threads.send_batch("S1", [{"anchor": {"file": "x.py"}, "text": "?"}], frontend_id=b)
        res = await self.s.tools.call("editor_highlight", {"file": "x.py", "line": 5, "message": "here"},
                                      ToolCall(session_id="S1", service=self.s))
        self.assertEqual((res["frontend"], self.log[-1]), (b, "B:editor.show:5"))
        st = await self.s.tools.call("editor_state", {}, ToolCall(session_id="S1", service=self.s))
        self.assertEqual(st["line"], 3)
        # focus moves to B over the heartbeat: unlinked calls follow it
        await self.client.post(f"/api/frontends/{b}/heartbeat", json={"focused": True})
        self.assertFalse(self.s.frontends[a]["focused"])
        self.assertEqual(self.s.pick_frontend()["id"], b)

    async def test_errors(self):
        with self.assertRaisesRegex(RuntimeError, "no editor"):
            await self.s.tools.call("editor_open", {"file": "x"}, ToolCall(service=self.s))
        await self.frontend("A", fail="file not found: x")
        with self.assertRaisesRegex(RuntimeError, "file not found"):
            await self.s.tools.call("editor_open", {"file": "x"}, ToolCall(service=self.s))
