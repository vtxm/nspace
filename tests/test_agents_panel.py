"""The Agents panel's backend: a transcript read as a chat (incrementally), child sessions, the desktop app's flags."""
import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from nspace.agent.claude import app_sessions, chat_of, project_dir_name, read_chat, subagents_of, turn_progress


def line(**e):
    return json.dumps(e) + "\n"


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="nspace-chat-"))
        self.t = self.d / "s1.jsonl"

    def tearDown(self):
        shutil.rmtree(self.d, True)

    def test_messages_tools_and_what_is_left_out(self):
        self.t.write_text(
            line(type="user", message={"content": "hello"}, timestamp="2026-01-01T00:00:00Z")
            + line(type="user", isMeta=True, message={"content": "meta"})
            + line(type="user", message={"content": "<system-reminder>x</system-reminder>"})
            + line(type="assistant", message={"content": [{"type": "text", "text": "hi"},
                                                          {"type": "tool_use", "name": "Bash", "input": {"command": "ls -la"}}]})
            + line(type="user", message={"content": [{"type": "tool_result", "content": "out"}]})
            + line(type="summary", summary="s"))
        r = read_chat(self.t, 0)
        self.assertEqual([(m["role"], m["text"]) for m in r["messages"]],
                         [("user", "hello"), ("assistant", "hi"), ("tool", "Bash  ls -la")])
        self.assertEqual(r["offset"], self.t.stat().st_size)

    def test_the_turn_in_progress(self):
        """"там я хочу видеть, какие скиллы вызываются, какие тулы": the current turn, from the transcript."""
        ts = lambda s: f"2026-01-01T00:00:{s:02d}Z"  # noqa: E731
        use = lambda i, name, inp: {"type": "tool_use", "id": i, "name": name, "input": inp}  # noqa: E731
        self.t.write_text(
            line(type="user", message={"content": "old turn"}, timestamp=ts(0))
            + line(type="assistant", message={"content": [use("a0", "Skill", {"skill": "old-skill"})]}, timestamp=ts(1))
            + line(type="user", message={"content": "make the scenario"}, timestamp=ts(10))
            + line(type="assistant", message={"content": [use("a1", "Skill", {"skill": "nspace-static-scenario"})]}, timestamp=ts(11))
            + line(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "a1", "content": "ok"}]}, timestamp=ts(12))
            + line(type="user", message={"content": "<system-reminder>not a turn</system-reminder>"}, timestamp=ts(13))
            + line(type="assistant", message={"content": [use("a2", "Bash", {"command": "ls", "description": "List files"}),
                                                          use("a3", "mcp__nspace__static_analyze", {"id": "L"})]}, timestamp=ts(14))
            + line(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "a2", "content": "x", "is_error": True}]}, timestamp=ts(15)))
        p = turn_progress(self.t)
        self.assertEqual(p["skills"], ["nspace-static-scenario"])
        self.assertEqual([(x["name"], x["detail"]) for x in p["running"]], [("static_analyze", "")])
        self.assertEqual((p["done"], p["failed"], p["ended"]), (2, 1, False))
        self.assertEqual(p["started"], turn_progress(self.t)["started"])        # the cache: the same answer
        with open(self.t, "a", encoding="utf-8") as f:
            f.write(line(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "a3", "content": "{}"}]}, timestamp=ts(30))
                    + line(type="assistant", message={"content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"}, timestamp=ts(31)))
        p = turn_progress(self.t)
        self.assertEqual((p["running"], p["done"], p["ended"]), ([], 3, True))
        # "каких 27 минут? я только ему запрос отправил": the agent woke on its listener's notification (a message
        # from the IDE): a new turn from then, not from the last prompt typed in Claude
        with open(self.t, "a", encoding="utf-8") as f:
            f.write(line(type="user", message={"content": "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>"
                                                          "\n</task-notification>"}, timestamp="2026-01-01T00:27:00Z"))
        p = turn_progress(self.t)
        self.assertEqual((p["ended"], p["done"]), (False, 0))
        self.assertEqual(p["started"], turn_progress(self.t)["started"])
        self.assertGreater(p["started"], 1767225600 + 26 * 60)

    def test_goes_on_from_the_offset_and_leaves_a_line_being_written(self):
        self.t.write_text(line(type="user", message={"content": "one"}))
        r = read_chat(self.t, None)
        self.assertEqual([m["text"] for m in r["messages"]], ["one"])
        with open(self.t, "a") as f:
            f.write(line(type="assistant", message={"content": "two"}) + '{"type": "user", "mess')   # half a line
        r2 = read_chat(self.t, r["offset"])
        self.assertEqual([m["text"] for m in r2["messages"]], ["two"])
        with open(self.t, "a") as f:
            f.write('age": {"content": "three"}}\n')
        self.assertEqual([m["text"] for m in read_chat(self.t, r2["offset"])["messages"]], ["three"])

    def test_the_tail_of_a_big_transcript_starts_at_a_whole_line(self):
        self.t.write_text("".join(line(type="user", message={"content": f"m{i}"}) for i in range(2000)))
        r = read_chat(self.t, None, tail_bytes=5000)
        self.assertTrue(r["messages"])
        self.assertEqual(r["messages"][-1]["text"], "m1999")
        self.assertTrue(all(m["text"].startswith("m") for m in r["messages"]))

    def test_missing_transcript(self):
        self.assertTrue(read_chat(self.d / "none.jsonl", None)["missing"])

    def test_subagents_are_children(self):
        sub = self.d / "s1" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-a1.jsonl").write_text(line(type="user", message={"content": "find the bug"}, sessionId="s1"))
        self.t.write_text("")
        kids = subagents_of(self.t)
        self.assertEqual([(k["id"], k["title"]) for k in kids], [("agent-a1", "find the bug")])

    def test_project_dir_name(self):
        self.assertEqual(project_dir_name("E:\\projects\\nspace"), "E--projects-nspace")


class AppSessionsTest(unittest.TestCase):
    """The desktop app's session files: archived, made by the scheduler, started by another session."""

    def test_flags(self):
        d = Path(tempfile.mkdtemp(prefix="nspace-app-"))
        try:
            def put(name, **x):
                (d / f"{name}.json").write_text(json.dumps(x), encoding="utf-8")
            put("a", sessionId="local_a", cliSessionId="A", title="Main", isArchived=False, scheduledTasks=[])
            put("b", sessionId="local_b", cliSessionId="B", title="Old", isArchived=True)
            put("c", sessionId="local_c", cliSessionId="C", title="Nightly", scheduledTaskId="t1")
            put("d", sessionId="local_d", cliSessionId="D", title="Child", parentSessionId="local_a")
            # the link in a nested object, under a name not guessed: found all the same (the child stayed at the top)
            put("e", sessionId="local_e", cliSessionId="E", title="Spawned", spawnSeed={"origin": {"id": "local_d"}},
                lastAssistantCliSessionId="E")
            put("f", sessionId="local_f", cliSessionId="F", title="Linked", links=["local_a"])
            put("x", sessionId="local_x")                                   # no Claude Code session: skipped
            r = app_sessions([d])
            self.assertEqual(set(r), {"A", "B", "C", "D", "E", "F"})
            self.assertEqual((r["E"]["parent"], r["F"]["parent"]), ("D", "A"))
            self.assertIsNone(r["A"]["parent"])
            self.assertFalse(r["A"]["archived"] or r["A"]["scheduled"])
            self.assertTrue(r["B"]["archived"])
            self.assertTrue(r["C"]["scheduled"])
            self.assertEqual(r["D"]["parent"], "A")
            self.assertEqual(r["A"]["title"], "Main")
        finally:
            shutil.rmtree(d, True)


class BlameParseTest(unittest.TestCase):
    def test_line_porcelain(self):
        from nspace.ide.core import parse_blame
        h1, z = "a" * 40, "0" * 40
        out = (f"{h1} 1 1 2\nauthor Tess\nauthor-time 1700000000\nsummary first\nfilename A\n\tone\n"
               f"{h1} 2 2\nauthor Tess\nauthor-time 1700000000\nsummary first\nfilename A\n\ttwo\n"
               f"{z} 3 3 1\nauthor Not Committed Yet\nauthor-time 1800000000\nsummary Version of A from A\nfilename A\n\tthree\n")
        rows = parse_blame(out)
        self.assertEqual([(r["hash"], r["author"], r["summary"]) for r in rows],
                         [(h1, "Tess", "first"), (h1, "Tess", "first"), (None, "Not committed yet", "Version of A from A")])
        self.assertEqual(rows[0]["time"], 1700000000)


class ChatEntriesTest(unittest.TestCase):
    """"окно чата, без чата": what the user wrote during a turn, pictures, and no compaction summary as a message."""

    def test_queued_message_image_and_compaction(self):
        self.assertEqual(chat_of({"type": "attachment", "attachment": {"type": "queued_command", "prompt": "do T too"}})[0],
                         {"role": "user", "text": "do T too", "ts": None})
        self.assertEqual(chat_of({"type": "attachment", "attachment": {"type": "file", "prompt": "x"}}), [])
        m = chat_of({"type": "user", "message": {"content": [{"type": "image", "source": {}}, {"type": "text", "text": "look"}]}})
        self.assertEqual([(x["role"], x["text"]) for x in m], [("user", "[image]\nlook")])
        s = chat_of({"type": "user", "isCompactSummary": True, "message": {"content": "This session is being continued..."}})
        self.assertEqual([x["role"] for x in s], ["note"])

    # "своего сообщения не вижу": a message from the IDE reaches the agent as a Monitor event of `nspace listen`
    def test_ide_message_from_a_monitor_event(self):
        ev = ("<task-notification>\n<task-id>b1</task-id>\n<summary>Monitor event: \"nspace messages\"</summary>\n"
              "<event>[nspace message #8 kind=message]\\nвидишь мое\\nсообщение</event>\n</task-notification>")
        m = chat_of({"type": "user", "message": {"role": "user", "content": ev}, "timestamp": "2026-12-18T18:06:09Z"})
        self.assertEqual([(x["role"], x["text"], x["inbox_id"], x["via"]) for x in m],
                         [("user", "видишь мое\nсообщение", 8, "nspace")])
        self.assertEqual(chat_of({"type": "user", "message": {"content": "<system-reminder>x</system-reminder>"}}), [])

    # "а это что": the notification of the agent's `nspace listen`, queued while it worked, showed as the user's message
    def test_a_queued_task_notification_is_not_the_users_message(self):
        n = ("<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n<summary>Background command "
             "\"Wait for next workspace message\" completed (exit code 0)</summary>\n</task-notification>")
        self.assertEqual(chat_of({"type": "attachment", "attachment": {"type": "queued_command", "prompt": n}}), [])
        self.assertEqual([x["text"] for x in chat_of({"type": "attachment", "attachment": {"type": "queued_command", "prompt": "ещё"}})], ["ещё"])
        # a voice message written into the session's own channel while it worked: queued as the user's - its words
        # and its number (the IDE's chat puts it in its place, not below the agent's answers as "delivered")
        v = "[nspace message #51 kind=voice reply_with=speak]\nПользователь сказал: а что дальше?\nОтветь голосом."
        self.assertEqual([(x["text"], x.get("inbox_id")) for x in chat_of({"type": "attachment", "attachment": {"type": "queued_command", "prompt": v}})],
                         [("а что дальше?", 51)])
        # newer Claude Code writes the queued text as a list of parts: the same (the user's words were lost from the chat)
        parts = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": v}]}}
        self.assertEqual([(x["text"], x.get("inbox_id")) for x in chat_of(parts)], [("а что дальше?", 51)])
        typed = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": "и это"}]}}
        self.assertEqual([x["text"] for x in chat_of(typed)], ["и это"])
        from nspace.agent.claude import _is_prompt
        self.assertTrue(_is_prompt(parts) and _is_prompt(typed))
        # given by a hook while the agent worked (PostToolUse): the same - not left below everything as "delivered"
        h = {"type": "attachment", "timestamp": "2026-12-22T10:00:00Z", "attachment": {
            "type": "hook_additional_context", "hookEvent": "PostToolUse", "content": [
                "New messages from nspace (sent while you work):\n" + v + "\n\n[nspace message #52 kind=message]\nи ещё"]}}
        self.assertEqual([(x["text"], x.get("inbox_id"), x["ts"] is not None) for x in chat_of(h)],
                         [("а что дальше?", 51, True), ("и ещё", 52, True)])

    def test_what_the_agent_said_aloud_is_its_message(self):
        m = chat_of({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "mcp__nspace__speak", "input": {"text": "Вижу, у тебя открыт метод name."}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}})
        self.assertEqual([(x["role"], x.get("kind"), x["text"]) for x in m],
                         [("assistant", "speak", "Вижу, у тебя открыт метод name."), ("tool", None, "Bash  ls")])


    def test_an_answer_by_showing_is_a_list_of_steps(self):
        m = chat_of({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__nspace__editor_show", "input": {"steps": [
                {"file": "src/A.java", "line": 10, "text": "x * 2", "say": "Здесь удваивается."},
                {"viz": {"ids": ["B"]}, "say": "А это получатель.", "frontend": "fe"}]}}]}})
        self.assertEqual([x["role"] for x in m], ["walk"])
        self.assertEqual(m[0]["steps"], [{"say": "Здесь удваивается.", "file": "src/A.java", "line": 10, "text": "x * 2"},
                                         {"say": "А это получатель.", "viz": {"ids": ["B"]}}])

    # the agent read what `nspace listen --once` printed (a background command's output file)
    def test_ide_messages_from_the_listen_output(self):
        res = "     1\t[nspace message #9 kind=message]\\nпривет\\nещё\n     2\t[nspace message #10 kind=message]\\nвторое\n"
        m = chat_of({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r1", "content": res}]}})
        self.assertEqual([(x["text"], x["inbox_id"]) for x in m], [("привет\nещё", 9), ("второе", 10)])

class OneRowPerAppSessionTest(unittest.IsolatedAsyncioTestCase):
    """"какие-то дубли сессий в левой панели агента": the app's session goes on in a new transcript after a compaction
    or a resume; the panel shows it once - the newest transcript."""

    async def test_transcripts_of_one_app_session_are_one_row(self):
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        try:
            root = str(tmp / "proj")
            for sid, seen in (("t-old", 100.0), ("t-new", 300.0), ("t-mid", 200.0)):
                await s.register_session(sid, name="x", cwd=root, status="seen", seen=seen,
                                         data={"app_id": "local_1", "app_title": "Same session"})
            await s.register_session("other", name="y", cwd=root, status="seen", seen=150.0,
                                     data={"app_id": "local_2", "app_title": "Another", "parent": "t-old"})
            async with TestClient(TestServer(make_app(s))) as c:
                r = await (await c.post("/api/plugins/agents/rpc/sessions", json={"args": {"root": root}})).json()
            top = r["result"]["sessions"] if "result" in r else r["sessions"]
            self.assertEqual([x["id"] for x in top], ["t-new"])
            self.assertEqual([x["id"] for x in top[0]["sessions"]], ["other"])     # its child, by the old transcript id
        finally:
            await s.stop()


class SessionsOfEveryWorktreeTest(unittest.IsolatedAsyncioTestCase):
    """"сессии помирают": the project showed another worktree, the panel listed only the sessions started in it. A
    session lives in the worktree it was started in: the panel lists those of every worktree of the repository."""

    async def test_sessions_of_the_main_checkout_and_the_other_worktrees(self):
        import subprocess
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        main, wt = tmp / "repo", tmp / "repo-wt"
        main.mkdir()
        for a in (["init", "-q", "-b", "main"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x"],
                  ["worktree", "add", "-q", "-b", "side", str(wt)]):
            subprocess.run(["git", *a], cwd=main, check=True, capture_output=True)
        await s.start()
        try:
            await s.register_session("in-main", name="m", cwd=str(main / "sub"), status="seen", seen=200.0, data={})
            await s.register_session("in-wt", name="w", cwd=str(wt), status="seen", seen=100.0, data={})
            await s.register_session("elsewhere", name="e", cwd=str(tmp / "other"), status="seen", seen=300.0, data={})
            async with TestClient(TestServer(make_app(s))) as c:
                r = await (await c.post("/api/plugins/agents/rpc/sessions", json={"args": {"root": str(wt)}})).json()
            top = r["result"]["sessions"] if "result" in r else r["sessions"]
            self.assertEqual([x["id"] for x in top], ["in-main", "in-wt"])
            from nspace.plugins.agents import worktree_name
            self.assertEqual(worktree_name(str(wt)), "repo-wt")            # the chat shows it under the title
            self.assertIsNone(worktree_name(str(main)))
        finally:
            await s.stop()


class ConnectedOnceForTheRepositoryTest(unittest.IsolatedAsyncioTestCase):
    """"опять вижу после перезапуска Connect": the connection was kept for the folder the IDE had open; the IDE open
    in another worktree of the repository asked to connect again. It is the repository's now - every worktree sees
    it; and Connect answers at once (`claude mcp add-json`, the first read of the transcripts: in the background)."""

    async def test_a_worktree_sees_the_connection_and_connect_does_not_wait(self):
        import subprocess
        import time
        from unittest import mock
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.agent import claude_mcp
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        main, wt = tmp / "repo", tmp / "repo-wt"
        main.mkdir()
        for a in (["init", "-q", "-b", "main"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x"],
                  ["worktree", "add", "-q", "-b", "side", str(wt)]):
            subprocess.run(["git", *a], cwd=main, check=True, capture_output=True)
        await s.start()

        def slow_register(root):
            time.sleep(1.5)
            return {"ok": True}
        try:
            with mock.patch.object(claude_mcp, "register", side_effect=slow_register), \
                    mock.patch.object(claude_mcp, "registered", return_value=True):
                async def rpc(c, name, args):
                    r = await (await c.post(f"/api/plugins/agents/rpc/{name}", json={"args": args})).json()
                    return r.get("result", r)
                async with TestClient(TestServer(make_app(s))) as c:
                    t = time.time()
                    a = await rpc(c, "connect", {"root": str(wt), "agent": "claude"})
                    self.assertLess(time.time() - t, 1.0)
                    self.assertEqual(a["connected"], ["claude"])
                    for root in (main, wt, main / "sub"):
                        os.makedirs(root, exist_ok=True)
                        self.assertEqual((await rpc(c, "agents", {"root": str(root)}))["connected"], ["claude"], root)
                    await asyncio.sleep(2)
        finally:
            await s.stop()


class McpRegistrationTest(unittest.TestCase):
    """Connect in the IDE registers the nspace MCP server for the project only (Claude Code's local scope)."""

    def test_file_fallback_keeps_the_rest(self):
        from unittest import mock
        from nspace.agent import claude_mcp
        tmp = Path(tempfile.mkdtemp())
        cfg = tmp / ".claude.json"
        cfg.write_text(json.dumps({"projects": {"X:/other": {"allowedTools": ["a"]}}, "numStartups": 3}))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(tmp)}), \
                mock.patch.object(claude_mcp, "claude_cli", return_value=None):
            root = str(tmp / "proj")
            self.assertTrue(claude_mcp.register(root)["ok"])
            self.assertTrue(claude_mcp.registered(root))
            d = json.loads(cfg.read_text())
            self.assertEqual(d["numStartups"], 3)
            self.assertEqual(d["projects"]["X:/other"], {"allowedTools": ["a"]})
            self.assertEqual(d["projects"][claude_mcp._key(root)]["mcpServers"]["nspace"]["args"], ["-m", "nspace", "mcp-stdio"])
            claude_mcp.unregister(root)
            self.assertFalse(claude_mcp.registered(root))
        shutil.rmtree(tmp, ignore_errors=True)


class ConnectedBeforeRegistrationTest(unittest.IsolatedAsyncioTestCase):
    """"стартанул новую сессию ... не доходит мое сообщение из IDE ... Nothing of nspace runs in this session": the
    project was connected before Connect registered the MCP server. The panel registers it itself, and the chat says
    to restart the session, not to connect what is connected."""

    async def test_registers_and_says_restart(self):
        from unittest import mock
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.agent import claude_mcp
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        cfg = tmp / "claude-config"
        cfg.mkdir()
        await s.start()
        try:
            root = str(tmp / "proj")
            os.makedirs(root)
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cfg)}), \
                    mock.patch.object(claude_mcp, "claude_cli", return_value=None):
                await s.db.aexecute("INSERT INTO props (plugin, entity, entity_id, name, value, updated_at) "
                                    "VALUES (?, 'project', ?, 'agents', ?, 0)", ("agents", os.path.realpath(root), json.dumps(["claude"])))
                self.assertFalse(claude_mcp.registered(root))
                await s.register_session("s1", name="x", cwd=root, status="seen", seen=100.0, data={"app_id": "local_9"})
                await s.sessions.send("s1", "hello from the IDE", source="nspace-ide")

                async def rpc(c, name, args):
                    r = await (await c.post(f"/api/plugins/agents/rpc/{name}", json={"args": args})).json()
                    return r.get("result", r)
                async with TestClient(TestServer(make_app(s))) as c:
                    await rpc(c, "agents", {"root": root})            # answers at once; registers in the background
                    for _ in range(100):
                        if claude_mcp.registered(root):
                            break
                        await asyncio.sleep(0.05)
                    self.assertTrue(claude_mcp.registered(root))
                    self.assertTrue((await rpc(c, "agents", {"root": root}))["mcp"])
                    ch = await rpc(c, "chat", {"id": "s1"})
                    self.assertEqual(ch["delivery"], "restart")
                    self.assertEqual([q["text"] for q in ch["queued"]], ["hello from the IDE"])
        finally:
            await s.stop()


@unittest.skipUnless(__import__("importlib").util.find_spec("playwright") is not None, "needs playwright")
class ActivityTest(unittest.IsolatedAsyncioTestCase):
    """"видеть прогресс инструментов, которые вызывает nspace ... визуализация готова, ее можно проиграть": the chat
    gets the session's tool calls and the jobs they started, with their stages; a ready visualization can be played."""

    async def test_tools_and_jobs_of_the_session(self):
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        try:
            await s.register_session("t-2", name="x", cwd=str(tmp), data={"app_id": "local_9"})
            m = s.mcp
            _, sid = await m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, None)
            m.bind_agent(sid, "t-1", "local_9")            # an older transcript of the same app session calls
            await m.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "sessions_list", "arguments": {"limit": 3}}}, sid)
            bus = s.bus
            await bus.emit("job.started", {"id": "j1", "kind": "viz.add", "owner": "t-1"}, source="jobs")
            await bus.emit("job.progress", {"id": "j1", "kind": "viz.add", "owner": "t-1", "stage": "voice 3/9"}, source="jobs")
            async with TestClient(TestServer(make_app(s))) as c:
                async def chat():
                    r = await (await c.post("/api/plugins/agents/rpc/chat", json={"args": {"id": "t-2"}})).json()
                    return (r.get("result") or r)["activity"]
                act = await chat()
                self.assertEqual([(x["kind"], x["name"], x["state"]) for x in act],
                                 [("tool", "sessions_list", "done"), ("job", "visualization", "running")])
                self.assertEqual(act[0]["args"], "limit=3")
                self.assertEqual(act[1]["stage"], "voice 3/9")
                await bus.emit("job.done", {"id": "j1", "kind": "viz.add", "owner": "t-1", "result": {"ok": True, "id": "raft"}},
                               source="jobs")
                act = await chat()
                self.assertEqual((act[1]["state"], act[1]["play"]), ("done", {"command": "viz", "args": {"id": "raft"}}))
        finally:
            await s.stop()


class ChatCopyButtonTest(unittest.IsolatedAsyncioTestCase):
    """"в чатике IDE кнопку копирования для сообщения": the plugin's ui.js in a page, with a stand-in for the IDE."""

    async def test_copy_a_message_as_written(self):
        from playwright.async_api import async_playwright
        src = (Path(__file__).resolve().parents[1] / "nspace/plugins/agents/ui.js").read_text(encoding="utf-8")
        mock = """
        const noop = () => {}, views = {};
        const chat = { messages: [{ role: 'user', text: 'привет' }, { role: 'assistant', text: 'вот:\\n```\\nls -la\\n```' }],
                       offset: 10, queued: [{ id: 1, text: 'в очереди' }], delivery: 'mcp',
                       activity: [{ kind: 'job', name: 'visualization', state: 'running', stage: 'voice 3/9', ts: Date.now() / 1000 - 4 },
                                  { kind: 'job', name: 'visualization', title: 'visualization raft is ready', state: 'done', ts: 1,
                                    ended: Date.now() / 1000, play: { command: 'viz', args: { id: 'raft' } } }] };
        window.ide = {
          project: () => ({ root: 'R' }), storage: { get: (k, d) => (k.startsWith('sel:') ? { id: 's1', title: 'T' } : d), set: noop },
          views: { register: (id, spec) => { views[id] = spec; }, show: noop },
          backend: { on: noop, call: async (name) => name === 'chat' ? (window.calls = (window.calls || 0) + 1) === 1 ? chat
                       : { ...chat, messages: [] } : name === 'agents' ? { connected: ['claude'], available: {} } : { sessions: [] } },
          commands: { register: noop, run: (id, args) => (window.__ran = [id, args]) }, menus: { add: noop }, events: { on: noop }, onDispose: noop,
          ui: { toast: noop, input: noop, menu: noop }, agent: { send: noop, use: noop },
        };
        window.__views = views;"""
        async with async_playwright() as pw:
            try:
                b = await pw.chromium.launch()
            except Exception:  # noqa: BLE001
                b = await pw.chromium.launch(channel="msedge")
            ctx = await b.new_context()
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.set_content("<body><div id=c style='height:400px;display:flex'></div></body>")
            await pg.add_script_tag(content=mock)
            await pg.add_script_tag(content=src + "\nactivate(window.ide); window.__done = true;", type="module")
            await pg.wait_for_function("window.__done")
            await pg.evaluate("window.__views['agents.chat'].create(document.querySelector('#c'))")
            await pg.wait_for_selector(".ag-w.assistant .ag-cp", state="visible")    # always shown, under the message
            # no clipboard permission in a test browser: catch what is written
            await pg.evaluate("window.__copied = []; Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (t) => { window.__copied.push(t); } } })")
            await pg.click(".ag-w.assistant .ag-cp")
            await pg.click(".ag-w:has(.ag-m.queued) .ag-cp")
            self.assertEqual(await pg.evaluate("window.__copied"), ["вот:\n```\nls -la\n```", "в очереди"])
            self.assertEqual(await pg.get_attribute(".ag-w.assistant .ag-cp", "title"), "Copied")
            # what the agent runs now, over the input; no Play there ("ничего не делает": the chat has its card)
            self.assertIn("voice 3/9", await pg.text_content(".ag-act .it.running"))
            self.assertEqual(await pg.query_selector(".ag-act .play"), None)
            self.assertEqual(errors, [])
            await b.close()


@unittest.skipUnless(__import__("importlib").util.find_spec("playwright") is not None, "needs playwright")
class ChatVoiceTest(unittest.IsolatedAsyncioTestCase):
    """"сообщение появилось только после ответа агента... в чате белиберда": the voice message shows while it is
    recognized, the spoken answer is the agent's message, its text account after it is folded."""

    async def test_voice_message_at_once_and_the_spoken_answer(self):
        from playwright.async_api import async_playwright
        src = (Path(__file__).resolve().parents[1] / "nspace/plugins/agents/ui.js").read_text(encoding="utf-8")
        mock = """
        const noop = () => {}, views = {}, handlers = {};
        window.reply = { messages: [{ role: 'user', text: 'привет' }, { role: 'assistant', text: 'слушаю' }], offset: 1,
                         queued: [], sent: [], delivery: 'listen', activity: [] };
        window.ide = {
          project: () => ({ root: 'R' }), storage: { get: (k, d) => (k.startsWith('sel:') ? { id: 's1', title: 'T' } : d), set: noop },
          views: { register: (id, spec) => { views[id] = spec; }, show: noop },
          backend: { on: noop, call: async (name, a) => { if (name !== 'chat') return name === 'agents' ? { connected: ['claude'] } : { sessions: [] };
                       window.reads = (window.reads || 0) + 1; const r = window.reply; window.reply = { ...r, messages: [] }; return r; } },
          commands: { register: noop, run: noop }, menus: { add: noop }, onDispose: noop,
          events: { on: (ev, fn) => { handlers[ev] = fn; } },
          ui: { toast: noop, input: noop, menu: noop }, agent: { send: noop, use: noop },
        };
        window.__views = views; window.__handlers = handlers;"""
        async with async_playwright() as pw:
            try:
                b = await pw.chromium.launch()
            except Exception:  # noqa: BLE001
                b = await pw.chromium.launch(channel="msedge")
            pg = await (await b.new_context()).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.set_content("<body><div id=c style='height:400px;display:flex'></div></body>")
            await pg.add_script_tag(content=mock)
            await pg.add_script_tag(content=src + "\nactivate(window.ide); window.__done = true;", type="module")
            await pg.wait_for_function("window.__done")
            await pg.evaluate("window.__views['agents.chat'].create(document.querySelector('#c'))")
            await pg.wait_for_selector(".ag-m.assistant")
            # recording, then recognizing: the message is in the chat at once
            await pg.evaluate("window.__handlers.voice({ state: 'recording', session: { id: 's1' } })")
            self.assertIn("recording", await pg.text_content(".ag-m.voicing"))
            await pg.evaluate("window.__handlers.voice({ state: 'transcribing', session: { id: 's1' } })")
            self.assertIn("recognizing", await pg.text_content(".ag-m.voicing"))
            # another session's recording is not this chat's
            await pg.evaluate("window.__handlers.voice({ state: 'recording', session: { id: 's2' } })")
            self.assertEqual(await pg.locator(".ag-m.voicing").count(), 0)
            # recognized: read at once (not at the next tick): the message, then the agent's spoken answer
            await pg.evaluate("""window.reply = { messages: [{ role: 'user', text: 'видишь?', via: 'nspace', inbox_id: 10 },
                { role: 'assistant', kind: 'speak', text: 'Вижу.' },
                { role: 'assistant', text: 'Your voice message arrived and I answered it aloud' }], offset: 2,
                queued: [], sent: [], delivery: 'listen', activity: [] };
                window.__handlers.voice({ state: 'transcribing', session: { id: 's1' } });
                window.reads = 0; window.__handlers.voice({ state: 'idle', heard: 'видишь?' })""")
            await pg.wait_for_function("window.reads >= 1", timeout=1000)
            await pg.wait_for_selector(".ag-m.speak")
            self.assertEqual(await pg.locator(".ag-m.voicing").count(), 0)
            self.assertIn("Вижу.", await pg.text_content(".ag-m.assistant.speak"))
            # the account of the spoken answer: folded, not a message of its own
            self.assertEqual(await pg.text_content("details.ag-tools:last-of-type summary"), "text reply")
            self.assertFalse(await pg.is_visible(".ag-m.after-speak"))
            self.assertEqual(errors, [])
            await b.close()


class VisualizationsOfTheSessionTest(unittest.TestCase):
    """"не вижу в чате ссылку на визуализацию... список всех визуализаций, которые он присылал"."""

    def test_links_and_the_list(self):
        from nspace.agent.claude import visualizations_of
        d = Path(tempfile.mkdtemp(prefix="nspace-viz-"))
        try:
            t = d / "s.jsonl"
            use = lambda name, inp, ts: line(type="assistant", timestamp=ts,  # noqa: E731
                                             message={"content": [{"type": "tool_use", "name": name, "input": inp}]})
            t.write_text(use("mcp__nspace__viz_add", {"scenario": {"id": "A-1", "title": "Гонка при остановке"}}, "2026-12-18T10:00:00Z")
                         + use("mcp__nspace__viz_add", {"scenario": {"id": "B-2", "title": "Корректный путь"}}, "2026-12-18T10:05:00Z")
                         + use("mcp__nspace__viz_open", {"id": "A-1"}, "2026-12-18T10:09:00Z")
                         + use("Bash", {"command": "ls"}, "2026-12-18T10:10:00Z"), encoding="utf-8")
            m = read_chat(t, 0)["messages"]
            self.assertEqual([(x["role"], x.get("id")) for x in m], [("viz", "A-1"), ("viz", "B-2"), ("viz", "A-1"), ("tool", None)])
            v = visualizations_of(t)
            # each once, the latest shown first; the title from viz_add stays when viz_open has none
            self.assertEqual([(x["id"], x["title"]) for x in v], [("A-1", "Гонка при остановке"), ("B-2", "Корректный путь")])
        finally:
            shutil.rmtree(d, True)


@unittest.skipUnless(__import__("importlib").util.find_spec("playwright") is not None, "needs playwright")
class ChatVisualizationLinksTest(unittest.IsolatedAsyncioTestCase):
    async def test_open_from_the_chat_and_from_files(self):
        from playwright.async_api import async_playwright
        src = (Path(__file__).resolve().parents[1] / "nspace/plugins/agents/ui.js").read_text(encoding="utf-8")
        mock = """
        const noop = () => {}, views = {};
        window.ran = [];
        window.ide = {
          project: () => ({ root: 'R' }), storage: { get: (k, d) => (k.startsWith('sel:') ? { id: 's1', title: 'T' } : d), set: noop },
          views: { register: (id, spec) => { views[id] = spec; }, show: noop },
          backend: { on: noop, call: async (name) => name === 'chat' ? { messages: [
              { role: 'viz', id: 'A-1', title: 'Гонка при остановке', exists: true },
              { role: 'viz', id: 'X-0', title: '', exists: false }], offset: 1, queued: [], sent: [], delivery: 'listen', activity: [] }
            : name === 'files' ? { visualizations: [{ id: 'A-1', title: 'Гонка при остановке', exists: true, saved: 1797600000 },
                                                     { id: 'B-2', title: 'Корректный путь', exists: true, saved: 1797500000 }] }
            : name === 'agents' ? { connected: ['claude'] } : { sessions: [] } },
          commands: { register: noop, run: (id, args) => window.ran.push([id, args]) }, menus: { add: noop }, events: { on: noop },
          onDispose: noop, ui: { toast: noop, input: noop, menu: noop }, agent: { send: noop, use: noop },
        };
        window.__views = views;"""
        async with async_playwright() as pw:
            try:
                b = await pw.chromium.launch()
            except Exception:  # noqa: BLE001
                b = await pw.chromium.launch(channel="msedge")
            pg = await (await b.new_context()).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.set_content("<body><div id=c style='height:500px;display:flex'></div></body>")
            await pg.add_script_tag(content=mock)
            await pg.add_script_tag(content=src + "\nactivate(window.ide); window.__done = true;", type="module")
            await pg.wait_for_function("window.__done")
            await pg.evaluate("window.__views['agents.chat'].create(document.querySelector('#c'))")
            await pg.wait_for_selector(".ag-vbtn")
            self.assertIn("Гонка при остановке", await pg.text_content(".ag-vbtn"))
            self.assertTrue(await pg.is_disabled(".ag-viz:nth-of-type(2) .ag-vbtn, .ag-vbtn[data-viz='X-0']"))
            await pg.click(".ag-vbtn[data-viz='A-1']")
            # Files: a view of its own next to Chat (not a button under the input, which looked like attaching)
            self.assertEqual(await pg.query_selector("[data-a=files]"), None)
            self.assertEqual(await pg.evaluate("window.__views['agents.files'].title"), "Files")
            await pg.evaluate("document.body.insertAdjacentHTML('beforeend', '<div id=f style=\"height:400px;display:flex\"></div>');"
                              "window.__views['agents.files'].create(document.querySelector('#f'))")
            await pg.wait_for_selector("#f .ag-files .it")
            self.assertEqual(await pg.text_content("#f .tabs .on"), "Visualizations")
            self.assertIn("Гонка при остановке", await pg.text_content("#f .it[data-viz='A-1']"))
            await pg.click("#f .it[data-viz='B-2']")
            self.assertEqual(await pg.evaluate("window.ran"), [["viz", {"id": "A-1"}], ["viz", {"id": "B-2"}]])
            self.assertEqual(errors, [])
            await b.close()
