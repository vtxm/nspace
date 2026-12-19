"""Sessions nspace starts (`claude -p`, a fake one here): the first message starts it, the next ones resume it, a
message sent while a turn runs waits for its end; skills of a project; `/skill` for a session in a terminal."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from nspace.agent import headless
from tests.helpers import make_service

FAKE = str(Path(__file__).with_name("fake_claude.py"))


def skill(d: Path, name: str, desc: str) -> None:
    (d / name).mkdir(parents=True)
    (d / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\nbody\n", encoding="utf-8")


class SkillsTest(unittest.TestCase):
    def test_project_and_user_skills(self):
        tmp = Path(tempfile.mkdtemp(prefix="nspace-skills-"))
        old = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(tmp / "cfg")
        try:
            skill(tmp / "cfg" / "skills", "nspace-voice", "voice talks")
            skill(tmp / "cfg" / "skills", "shared", "the user's")
            skill(tmp / "proj" / ".claude" / "skills", "shared", "the project's")
            got = {x["name"]: (x["where"], x["description"]) for x in headless.skills(str(tmp / "proj"))}
            self.assertEqual(got, {"nspace-voice": ("user", "voice talks"), "shared": ("project", "the project's")})
        finally:
            if old is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = old

    def test_a_skill_inside_an_nspace_message(self):
        self.assertEqual(headless.as_instruction("/nspace-voice  hello there", {"nspace-voice"}),
                         "Run the skill nspace-voice (the Skill tool) with: hello there")
        self.assertEqual(headless.as_instruction("/nope x", {"nspace-voice"}), "/nope x")
        self.assertEqual(headless.as_instruction("just text", {"nspace-voice"}), "just text")


class HeadlessSessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"agent": {"claude_bin": [sys.executable, FAKE]}})
        self.env = {k: os.environ.get(k) for k in ("CLAUDE_CONFIG_DIR", "FAKE_CLAUDE_LOG", "FAKE_CLAUDE_SLEEP", "FAKE_CLAUDE_BIG")}
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.tmp / "claude")
        os.environ["FAKE_CLAUDE_LOG"] = str(self.tmp / "calls.jsonl")
        os.environ["FAKE_CLAUDE_SLEEP"] = "1.5"
        await self.s.start()
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        self.ctx = self.s.plugins.loaded["agents"].ctx

    async def asyncTearDown(self):
        await self.s.headless_runner.close()
        await self.s.stop()
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def calls(self) -> list[dict]:
        f = self.tmp / "calls.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    async def until(self, cond, timeout=20):
        for _ in range(int(timeout * 20)):
            if cond():
                return
            await asyncio.sleep(0.05)
        self.fail("timed out")

    async def test_start_send_while_running_resume(self):
        r = await self.ctx.call_rpc("start", {"root": str(self.proj), "text": "/nspace-voice hi", "mode": "plan"})
        sid = r["id"]
        self.assertEqual(r["mode"], "plan")
        await self.until(lambda: len(self.calls()) == 1)
        first = self.calls()[0]
        self.assertEqual(first["prompt"], "/nspace-voice hi")                  # the skill as its own prompt
        self.assertIn("--session-id", first["args"])
        self.assertEqual(first["args"][first["args"].index("--permission-mode") + 1], "plan")
        self.assertEqual(os.path.normcase(first["cwd"]), os.path.normcase(str(self.proj)))
        rows = (await self.ctx.call_rpc("sessions", {"root": str(self.proj)}))["sessions"]
        self.assertEqual([(x["id"], x["headless"], x["title"]) for x in rows], [(sid, True, "/nspace-voice hi")])
        # a message while the turn runs: it waits (here no hooks take it), then the next turn resumes with it
        chat = await self.ctx.call_rpc("chat", {"id": sid})
        self.assertTrue(chat["headless"]["running"])
        await self.ctx.call_rpc("send", {"id": sid, "text": "and then?"})
        await self.until(lambda: len(self.calls()) == 2)
        second = self.calls()[1]
        self.assertEqual(second["prompt"], "and then?")
        self.assertEqual(second["args"][second["args"].index("--resume") + 1], sid)
        await self.until(lambda: not self.s.headless_runner.running(sid))
        await asyncio.sleep(0.2)
        chat = await self.ctx.call_rpc("chat", {"id": sid})
        users = [m["text"] for m in chat["messages"] if m["role"] == "user"]
        self.assertEqual(users, ["/nspace-voice hi", "and then?"])
        self.assertEqual(chat["sent"], [])                                       # shown once: from the transcript
        self.assertFalse(chat["headless"]["running"])
        self.assertEqual(chat["headless"]["last"]["exit"], 0)

    async def test_an_output_line_over_64k_is_not_a_failure(self):
        """"Separator is not found, and chunk exceed the limit": a summary's turn ended fine but looked failed."""
        os.environ["FAKE_CLAUDE_SLEEP"] = "0"
        os.environ["FAKE_CLAUDE_BIG"] = "1"
        sid = (await self.ctx.call_rpc("start", {"root": str(self.proj), "text": "summarize"}))["id"]
        await self.until(lambda: len(self.calls()) == 1)
        await self.until(lambda: not self.s.headless_runner.running(sid))
        await asyncio.sleep(0.2)
        last = (await self.ctx.call_rpc("chat", {"id": sid}))["headless"]["last"]
        self.assertEqual(last["exit"], 0, last)
        self.assertNotIn("error", last)

    async def test_stop_and_mode(self):
        os.environ["FAKE_CLAUDE_SLEEP"] = "30"
        sid = (await self.ctx.call_rpc("start", {"root": str(self.proj), "text": "long work"}))["id"]
        await self.until(lambda: len(self.calls()) == 1)
        self.assertEqual(self.calls()[0]["args"][self.calls()[0]["args"].index("--permission-mode") + 1], "acceptEdits")
        self.assertTrue((await self.ctx.call_rpc("stop", {"id": sid}))["stopped"])
        await self.until(lambda: not self.s.headless_runner.running(sid))
        await self.ctx.call_rpc("set_mode", {"id": sid, "mode": "bypassPermissions"})
        os.environ["FAKE_CLAUDE_SLEEP"] = "0"
        await self.ctx.call_rpc("send", {"id": sid, "text": "go on"})
        await self.until(lambda: len(self.calls()) == 2)
        a = self.calls()[1]["args"]
        self.assertEqual(a[a.index("--permission-mode") + 1], "bypassPermissions")

    async def test_skill_for_a_session_in_a_terminal(self):
        os.makedirs(self.tmp / "claude" / "skills", exist_ok=True)
        skill(self.tmp / "claude" / "skills", "nspace-voice", "voice")
        await self.s.sessions.register("term-1", cwd=str(self.proj), status="active")
        await self.ctx.call_rpc("send", {"id": "term-1", "text": "/nspace-voice say hi"})
        rows = await self.s.sessions.messages("term-1")
        self.assertEqual(rows[0]["text"], "Run the skill nspace-voice (the Skill tool) with: say hi")
        self.assertEqual(self.calls(), [])                                       # nspace does not run it
