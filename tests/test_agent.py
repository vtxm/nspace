import asyncio
import json
import unittest
from pathlib import Path

from nspace.agent.claude import handle_hook, new_session_url, parse_transcript
from tests.helpers import make_service


class AgentTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service()
        await self.s.start()

    async def asyncTearDown(self):
        await self.s.stop()

    async def test_addressing_after_rename(self):
        sess = self.s.sessions
        await sess.register("11112222-3333-4444", cwd="/r")
        self.assertEqual((await sess.resolve("111122"))["id"], "11112222-3333-4444")
        await sess.rename("11112222-3333-4444", "GG-7 first name")
        await sess.rename("GG-7 first name", "GG-7 renamed by skill")
        for ref in ("GG-7 first name", "GG-7 renamed by skill", "GG-7", "11112222-3333-4444"):
            self.assertEqual((await sess.resolve(ref))["id"], "11112222-3333-4444", ref)
        self.assertIsNone(await sess.resolve("nobody"))

    async def test_inbox_taken_once(self):
        sess = self.s.sessions
        await sess.register("s1")
        await sess.send("s1", "hello")
        a, b = await asyncio.gather(sess.take("s1", "mcp"), sess.take("s1", "listen"))
        self.assertEqual(len(a) + len(b), 1)
        waiter = asyncio.create_task(sess.wait_and_take("s1", "mcp", 5))
        await asyncio.sleep(0.05)
        await sess.send("s1", "later")
        rows = await asyncio.wait_for(waiter, 5)
        self.assertEqual(rows[0]["text"], "later")

    async def test_hooks(self):
        out = await handle_hook(self.s, {"hook_event_name": "SessionStart", "session_id": "h1", "cwd": "/w"})
        self.assertIn("h1", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(await handle_hook(self.s, {"hook_event_name": "Stop", "session_id": "h1"}), {})
        self.assertEqual((await self.s.sessions.get("h1"))["status"], "idle")
        await self.s.sessions.send("h1", "do X")
        out = await handle_hook(self.s, {"hook_event_name": "Stop", "session_id": "h1"})
        self.assertEqual(out["decision"], "block")
        self.assertIn("do X", out["reason"])
        await self.s.sessions.send("h1", "and Y")
        out = await handle_hook(self.s, {"hook_event_name": "UserPromptSubmit", "session_id": "h1"})
        self.assertIn("and Y", out["hookSpecificOutput"]["additionalContext"])
        # sent while the agent works: after its next tool call, not at the end of its turn
        self.assertEqual(await handle_hook(self.s, {"hook_event_name": "PostToolUse", "session_id": "h1"}), {})
        await self.s.sessions.send("h1", "now Z")
        out = await handle_hook(self.s, {"hook_event_name": "PostToolUse", "session_id": "h1"})
        self.assertIn("now Z", out["hookSpecificOutput"]["additionalContext"])

    async def test_batch_and_replies(self):
        await self.s.sessions.register("s2", name="GG-9 work")
        anchor = {"file": "src/A.java", "start": {"line": 9}, "end": {"line": 10}, "snippet": "int x;\nx++;",
                  "symbol": "A.f"}
        b = await self.s.threads.send_batch("GG-9", [{"anchor": anchor, "text": "why?", "meta": {"k": 1}},
                                                      {"anchor": {**anchor, "file": "B.py"}, "text": "and here?"}],
                                            frontend_id="fe", meta={"branch": "main"})
        self.assertEqual(len(b["threads"]), 2)
        msg = (await self.s.sessions.take("s2", "mcp"))[0]
        self.assertEqual(msg["kind"], "batch")
        for part in ("src/A.java:10-11", "A.f", "```java", "why?", "and here?", b["id"], '"branch": "main"'):
            self.assertIn(part, msg["text"])
        r = await self.s.threads.reply([{"thread_id": b["threads"][0], "text": "because"}], b["id"], "s2")
        self.assertEqual(r["status"], "partial")
        r = await self.s.threads.reply([{"thread_id": b["threads"][1], "text": "ok"}], b["id"], "s2")
        self.assertEqual(r["status"], "answered")
        t = await self.s.threads.get(b["threads"][0])
        self.assertEqual([m["role"] for m in t["messages"]], ["user", "agent"])
        # a follow-up in the same thread carries its history
        await self.s.threads.send_batch("s2", [{"thread_id": b["threads"][0], "text": "more?"}])
        text = (await self.s.sessions.take("s2", "mcp"))[0]["text"]
        self.assertIn("Earlier in this thread", text)
        self.assertIn("because", text)

    async def test_threads_are_files_per_repo_and_branch(self):
        import subprocess
        repo = self.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        await self.s.sessions.register("s4")
        b = await self.s.threads.send_batch("s4", [{"anchor": {"file": "a.py", "start": {"line": 0}}, "text": "q1"}],
                                            frontend_id="fe", meta={"workspace": str(repo), "branch": "feat/x"})
        await self.s.threads.reply([{"thread_id": b["threads"][0], "text": "a1", "status": "resolved"}], b["id"], "s4")
        files = list(self.s.config.threads_dir.glob("*/*/*.jsonl"))
        self.assertEqual(len(files), 1)
        self.assertEqual((files[0].parent.name, files[0].parent.parent.name.split("-")[0]), ("feat_x", "repo"))
        self.assertEqual([json.loads(l)["type"] for l in files[0].read_text().splitlines()],
                         ["thread", "message", "message", "status"])
        self.assertFalse(any(p.name == ".nspace" for p in repo.iterdir()))     # nothing inside the project
        # a fresh service reads the same state back from the files
        from nspace.threads import Threads
        again = Threads(self.s)
        await again.load()
        t = await again.get(b["threads"][0])
        self.assertEqual((t["status"], [m["text"] for m in t["messages"]]), ("resolved", ["q1", "a1"]))
        self.assertEqual(again.batches[b["id"]]["status"], "answered")
        # listed by repository and branch: another branch sees nothing
        self.assertEqual(len(await again.list(workspace=str(repo), branch="feat/x")), 1)
        self.assertEqual(await again.list(workspace=str(repo), branch="main"), [])

    async def test_mcp_protocol(self):
        m = self.s.mcp
        init, sid = await m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, None)
        self.assertEqual(init["result"]["serverInfo"]["name"], "nspace")
        self.assertTrue(sid)
        none, _ = await m.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
        self.assertIsNone(none)
        tools, _ = await m.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid)
        names = {t["name"] for t in tools["result"]["tools"]}
        self.assertTrue({"session_bind", "reply_threads", "inbox_read", "query", "speak", "plugin_scaffold"} <= names)
        await self.s.sessions.register("s3")
        await self.s.sessions.send("s3", "ping from nspace")
        r, _ = await m.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                               "params": {"name": "session_bind", "arguments": {"session": "s3"}}}, sid)
        texts = [c["text"] for c in r["result"]["content"]]
        self.assertIn("ping from nspace", texts[-1])            # piggyback
        r, _ = await m.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "query", "arguments": {"entity": "nope"}}}, sid)
        self.assertTrue(r["result"]["isError"])
        r, _ = await m.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"}, sid)
        self.assertEqual(r["error"]["code"], -32601)

    async def test_a_look_at_another_session_does_not_take_its_messages(self):
        """"проверка чужой сессии забирает её сообщения": session_info of another session from a bound connection
        left its message #4 marked delivered; the other session never got it."""
        m = self.s.mcp
        _, sid = await m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, None)
        await self.s.sessions.register("mine-1c03")
        await self.s.sessions.register("other-7921")
        msg = await self.s.sessions.send("other-7921", "видишь мое сообщение? это из иде")
        call = lambda i, name, args: m.handle({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                               "params": {"name": name, "arguments": args}}, sid)
        await call(2, "session_bind", {"session": "mine-1c03"})
        r, _ = await call(3, "session_info", {"session": "other-7921"})
        texts = [c["text"] for c in r["result"]["content"]]
        self.assertEqual(len(texts), 1, texts)                     # nothing rode along
        self.assertIn('"id": "other-7921"', texts[0])
        self.assertIn('"pending": 1', texts[0])
        r, _ = await call(4, "inbox_read", {"session": "other-7921"})
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(await self.s.sessions.pending_count("other-7921"), 1)
        self.assertEqual(msg["session_id"], "other-7921")

    async def test_plugin_scaffold_and_reload(self):
        r = await self.s.tools.call("plugin_scaffold", {"name": "demo"}, None)
        r["file"] = r["files"][0]
        self.assertTrue(Path(r["file"]).exists())
        res = await self.s.plugins.reload("demo")
        self.assertTrue(res["loaded"], res)
        self.assertIn("demo_status", self.s.tools.tools)
        self.assertIn("demo.poll", self.s.scheduler.specs)
        Path(r["file"]).write_text("def setup(ctx):\n    raise RuntimeError('broken')\n")
        res = await self.s.plugins.reload("demo")
        self.assertFalse(res["loaded"])
        self.assertNotIn("demo_status", self.s.tools.tools)
        self.assertIn("broken", res["error"])


class TranscriptTest(unittest.TestCase):
    def test_parse(self):
        import tempfile
        p = Path(tempfile.mkdtemp()) / "abc.jsonl"
        lines = [
            {"type": "user", "sessionId": "sid-1", "cwd": "/repo", "gitBranch": "main", "timestamp": "2026-12-15T10:00:00Z",
             "message": {"role": "user", "content": "GG-5: fix the flaky test"}},
            {"type": "assistant", "sessionId": "sid-1", "timestamp": "2026-12-15T10:01:00Z",
             "message": {"model": "m", "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}},
            {"type": "summary", "summary": "Flaky test fix"},
            {"type": "custom-title", "customTitle": "GG-5 flaky", "sessionId": "sid-1"},
        ]
        p.write_text("\n".join(json.dumps(l) for l in lines) + "\nnot json\n")
        i = parse_transcript(p)
        self.assertEqual((i["id"], i["title"], i["cwd"], i["branch"]), ("sid-1", "GG-5 flaky", "/repo", "main"))
        self.assertEqual((i["input_tokens"], i["output_tokens"], i["messages"]), (10, 5, 2))

    def test_urls(self):
        self.assertEqual(new_session_url("claude://code/new?q={q}&folder={folder}", "fix it", "C:\\r"),
                         "claude://code/new?q=fix%20it&folder=C%3A%5Cr")
        self.assertEqual(new_session_url("claude://code/new?q={q}&folder={folder}"), "claude://code/new")
