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

    async def test_a_message_goes_into_the_sessions_own_channel(self):
        """Claude Code's own inbound channel (its hooks tell nspace where it is): the message goes in at once, no
        listener; a channel that fails leaves the message pending for the other channels."""
        import os
        import secrets
        import sys
        import threading
        got = []
        if sys.platform == "win32":
            from multiprocessing.connection import Listener
            addr = rf"\\.\pipe\LOCAL\cc-msg-{secrets.token_hex(16)}"
            lst = Listener(addr, family="AF_PIPE")

            def serve():
                with lst.accept() as c:
                    got.append(c.recv_bytes())
        else:
            import socket
            import tempfile
            addr = os.path.join(tempfile.mkdtemp(), f"cc-msg-{secrets.token_hex(16)}")
            lst = socket.socket(socket.AF_UNIX)
            lst.bind(addr)
            lst.listen(1)

            def serve():
                c, _ = lst.accept()
                with c:
                    b = b""
                    while not b.endswith(b"\n") or b.count(b"\n") < 2:
                        b += c.recv(65536)
                    got.append(b)
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        tok = secrets.token_hex(8)
        out = await handle_hook(self.s, {"hook_event_name": "SessionStart", "session_id": "d1", "cwd": "/w",
                                         "messaging": {"socket": addr, "token": tok}})
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Do NOT start `nspace listen`", ctx)
        self.assertNotIn(tok, ctx)
        m = await self.s.sessions.send("d1", "привет из IDE")
        await asyncio.to_thread(t.join, 5)
        lst.close()
        lines = [json.loads(x) for x in got[0].decode("utf-8").splitlines()]
        self.assertEqual(lines[0], {"type": "auth", "token": tok})
        self.assertEqual(lines[1]["type"], "user")
        self.assertEqual(lines[1]["message"]["role"], "user")
        self.assertIn(f"[nspace message #{m['id']} kind=message]", lines[1]["message"]["content"])
        self.assertIn("привет из IDE", lines[1]["message"]["content"])
        r = await self.s.db.aone("SELECT status, delivered_via FROM inbox WHERE id = ?", (m["id"],))
        self.assertEqual((r["status"], r["delivered_via"]), ("delivered", "socket"))
        # the channel is gone (the session ended without SessionEnd): the message waits for the hooks
        m2 = await self.s.sessions.send("d1", "второе")
        r = await self.s.db.aone("SELECT status FROM inbox WHERE id = ?", (m2["id"],))
        self.assertEqual(r["status"], "pending")
        self.assertNotIn("d1", self.s.cc_channels)
        out = await handle_hook(self.s, {"hook_event_name": "UserPromptSubmit", "session_id": "d1"})
        self.assertIn("второе", out["hookSpecificOutput"]["additionalContext"])
        # a hook from another machine (through a remote): its channel is not reachable from here
        out = await handle_hook(self.s, {"hook_event_name": "SessionStart", "session_id": "d2", "messaging":
                                         {"socket": addr, "token": tok}}, "other-host", local=False)
        self.assertNotIn("d2", self.s.cc_channels)
        self.assertIn("listen", out["hookSpecificOutput"]["additionalContext"])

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

    async def test_code_notes_gather_as_drafts_and_go_in_one_batch(self):
        """The IDE's code notes: the user's messages wait (drafts: changed, removed) until sent all together; a note
        with nothing left goes away; the agent's own notes and messages are not drafts; review notes of a plugin."""
        import subprocess
        repo = self.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        await self.s.sessions.register("s5", cwd=str(repo))
        th = self.s.threads
        a = await th.create(anchor={"file": "a.py", "start": {"line": 3}, "end": {"line": 3}}, workspace=str(repo),
                            branch="main", frontend_id="nspace-ide")
        m1 = await th.add_message(a["id"], "user", "why?", draft=True)
        await th.edit_draft(a["id"], m1["id"], "why so?")
        b = await th.create(anchor={"file": "b.py", "start": {"line": 0}}, workspace=str(repo), branch="main")
        mb = await th.add_message(b["id"], "user", "oops", draft=True)
        await th.drop_draft(b["id"], mb["id"])                                   # nothing left: the note goes
        rows = await th.list(workspace=str(repo), branch="main")
        self.assertEqual([(r["id"], r["pending"], r["sent"]) for r in rows], [(a["id"], 1, 0)])
        self.assertIsNone(await self.s.sessions.take("s5", "mcp") or None)      # nothing sent yet
        r = await th.send_drafts("s5", workspace=str(repo), branch="main", kind="code", frontend_id="nspace-ide")
        self.assertEqual(r["threads"], [a["id"]])
        text = (await self.s.sessions.take("s5", "mcp"))[0]["text"]
        self.assertIn("why so?", text)
        t = await th.get(a["id"])
        self.assertEqual([(m["text"], bool(m.get("draft"))) for m in t["messages"]], [("why so?", False)])
        with self.assertRaises(ValueError):                                     # sent: it cannot change
            await th.edit_draft(a["id"], m1["id"], "x")
        self.assertEqual((await th.send_drafts("s5", workspace=str(repo), branch="main", kind="code"))["sent"], 0)
        # a fresh service reads the drafts' state back from the files
        from nspace.threads import Threads
        again = Threads(self.s)
        await again.load()
        self.assertEqual((again.index[a["id"]]["pending"], again.index[a["id"]]["sent"]), (0, 1))
        self.assertEqual(again.index[b["id"]]["status"], "deleted")
        # review notes: a plugin's, matched by the repository (any remote form) and the branch; answers are drafts
        from nspace.plugin import PluginContext
        ctx = PluginContext(self.s, "gh", {}, "test")
        await ctx.review_notes.put("c1", repo="Owner/Name", branch="main", file="a.py", line=4, url="https://x/1",
                                   messages=[{"id": 1, "author": "alice", "text": "Why here?"}])
        await ctx.review_notes.put("c1", repo="Owner/Name", branch="main", file="a.py", line=4,
                                   messages=[{"id": 1, "author": "alice", "text": "Why here?"},
                                             {"id": 2, "author": "bob", "text": "+1"}])
        rv = await th.list(kind="review", branch="main", repos=["git@github.com:owner/name.git"], messages=True)
        self.assertEqual([[m.get("author") for m in x["messages"]] for x in rv], [["alice", "bob"]])
        self.assertEqual(await th.list(kind="review", branch="main", repos=["https://github.com/other/name"]), [])
        await th.add_message(rv[0]["id"], "user", "will fix", draft=True)
        r = await th.send_drafts("s5", kind="review", branch="main", repos=["owner/name"])
        self.assertEqual(r["threads"], [rv[0]["id"]])
        text = (await self.s.sessions.take("s5", "mcp"))[0]["text"]
        for part in ("review comment from gh", "alice: Why here?", "will fix"):
            self.assertIn(part, text)
        # the agent drafts answers to review notes: pending until the user sends them; changed, removed
        from nspace.plugin import ToolCall
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/name.git"], cwd=repo, check=True)
        rn = await self.s.tools.call("review_notes", {}, ToolCall(service=self.s, session_id="s5"))
        self.assertEqual([x["thread_id"] for x in rn], [rv[0]["id"]])
        d = await self.s.tools.call("review_reply_draft", {"thread_id": rv[0]["id"], "text": "fixed in abc"},
                                    ToolCall(service=self.s, session_id="s5"))
        await self.s.tools.call("review_draft_edit", {"thread_id": rv[0]["id"], "message_id": d["message_id"],
                                                      "text": "fixed in abc1"}, ToolCall(service=self.s, session_id="s5"))
        rn = await self.s.tools.call("review_notes", {"pending_only": True}, ToolCall(service=self.s, session_id="s5"))
        self.assertEqual([(m["who"], m["text"]) for m in rn[0]["messages"] if m.get("pending")], [("agent", "fixed in abc1")])
        d2 = await self.s.tools.call("review_reply_draft", {"thread_id": rv[0]["id"], "text": "oops"},
                                     ToolCall(service=self.s, session_id="s5"))
        await self.s.tools.call("review_draft_delete", {"thread_id": rv[0]["id"], "message_id": d2["message_id"]},
                                ToolCall(service=self.s, session_id="s5"))
        self.assertEqual(th.index[rv[0]["id"]]["pending"], 1)
        with self.assertRaises(Exception):                                     # a code note is not a review note
            await self.s.tools.call("review_reply_draft", {"thread_id": a["id"], "text": "x"},
                                    ToolCall(service=self.s, session_id="s5"))
        # the agent's own note at lines of a file (relative or absolute), and its message: not drafts
        (repo / "a.py").write_text("x = 1\ny = 2\n")
        from nspace.plugin import ToolCall
        r = await self.s.tools.call("code_note_add", {"file": str(repo / "a.py"), "line": 2, "text": "look here"},
                                    ToolCall(service=self.s, session_id="s5"))
        self.assertEqual((r["file"], r["line"], r["branch"]), ("a.py", 2, "main"))
        t = await th.get(r["thread_id"])
        self.assertEqual((t["anchor"]["snippet"].strip(), t["messages"][0]["role"], t["pending"]), ("y = 2", "agent", 0))

    async def test_notes_have_numbers_for_good_statuses_and_severities(self):
        """"нумерация сквозная: каждое замечание остается под этим номером навсегда, даже если оно снято или удалено";
        statuses and severities set by the agent and the user; the active ones; notes from before the numbers."""
        import subprocess
        from nspace.plugin import PluginContext, ToolCall
        from nspace.threads import Threads
        repo = self.tmp / "nrepo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        (repo / "a.py").write_text("x = 1\ny = 2\n")
        await self.s.sessions.register("s6", cwd=str(repo))
        th = self.s.threads
        mk = lambda **kw: th.create(anchor={"file": "a.py", "start": {"line": 0}}, workspace=str(repo),  # noqa: E731
                                    branch="main", **kw)
        a, b = await mk(), await mk()
        self.assertEqual((a["number"], b["number"], a["status"]), (1, 2, "new"))
        m = await th.add_message(b["id"], "user", "x", draft=True)
        await th.drop_draft(b["id"], m["id"])                    # deleted before it was sent: #2 stays its own
        c = await mk()
        self.assertEqual(c["number"], 3)
        other = await th.create(anchor={"file": "a.py"}, workspace=str(repo), branch="feat")
        self.assertEqual(other["number"], 1)                     # another branch: a list of its own
        # the agent: a number of its own (a free one), a severity; a taken number is refused
        call = ToolCall(service=self.s, session_id="s6")
        r = await self.s.tools.call("code_note_add", {"file": "a.py", "line": 2, "text": "race", "number": 7,
                                                      "severity": "blocker"}, call)
        self.assertEqual(r["number"], 7)
        with self.assertRaises(ValueError):
            await self.s.tools.call("code_note_add", {"file": "a.py", "line": 1, "text": "dup", "number": 2}, call)
        self.assertEqual((await self.s.tools.call("code_note_add", {"file": "a.py", "line": 1, "text": "n"}, call))["number"], 8)
        # statuses and severities: the agent's, the user's; old names read as the new ones
        await self.s.tools.call("notes_set", {"items": [{"thread_id": a["id"], "status": "withdrawn", "severity": "minors"},
                                                        {"thread_id": c["id"], "status": "replied"}]}, call)
        await th.set_status(r["thread_id"], "resolved", "user")
        with self.assertRaises(ValueError):
            await th.set_status(a["id"], "nope")
        with self.assertRaises(ValueError):
            await th.set_severity(a["id"], "huge")
        rows = await self.s.tools.call("code_notes", {}, call)
        self.assertEqual([(x["number"], x["status"], x["severity"]) for x in rows],
                         [(1, "withdrawn", "minor"), (3, "replied", None), (7, "fixed", "blocker"), (8, "new", None)])
        act = await self.s.tools.call("code_notes", {"active_only": True}, call)
        self.assertEqual([x["number"] for x in act], [3, 8])
        # read back from the files: the same numbers, statuses, who set them
        again = Threads(self.s)
        await again.load()
        self.assertEqual((again.index[a["id"]]["number"], again.index[a["id"]]["status"], again.index[a["id"]]["severity"],
                          again.index[a["id"]]["status_by"]), (1, "withdrawn", "minor", "agent"))
        self.assertEqual((again.index[b["id"]]["number"], again.index[b["id"]]["status"]), (2, "deleted"))
        # a review comment gone from the pull request stays, removed, with its number; resolved there - fixed, open
        # again there - new; a status the agent set stays
        ctx = PluginContext(self.s, "gh", {}, "test")
        r1 = await ctx.review_notes.put("c1", repo="o/n", branch="main", file="a.py", line=1)
        r2 = await ctx.review_notes.put("c2", repo="o/n", branch="main", file="a.py", line=2, status="resolved")
        self.assertEqual((r1["number"], r2["number"], r2["status"]), (1, 2, "fixed"))
        await ctx.review_notes.put("c2", repo="o/n", branch="main", file="a.py", line=2, status="open")
        self.assertEqual(th.index[r2["id"]]["status"], "new")
        await th.set_status(r1["id"], "ignored", "agent")
        await ctx.review_notes.put("c1", repo="o/n", branch="main", file="a.py", line=1, status="open")
        self.assertEqual(th.index[r1["id"]]["status"], "ignored")
        await ctx.review_notes.remove("c1")
        self.assertEqual(th.index[r1["id"]]["status"], "removed")
        self.assertEqual([x["number"] for x in await th.list(kind="review", branch="main", repos=["o/n"], active=True)], [2])
        # the batch shows the number, the status and the severity to the agent
        await th.set_severity(c["id"], "major", "user")
        await th.add_message(c["id"], "user", "and?", draft=True)
        await th.add_message(a["id"], "user", "back?", draft=True)
        await th.send_drafts("s6", workspace=str(repo), branch="main", kind="code")
        text = (await self.s.sessions.take("s6", "mcp"))[-1]["text"]
        self.assertIn(f"### Thread {c['id']} #3 [replied major]", text)   # an active one keeps its status
        self.assertIn(f"### Thread {a['id']} #1 [new minor]", text)       # a withdrawn one asked again: new
        # a note from before the numbers gets the next one when the service reads it
        old = Path(th.index[c["id"]]["file_path"]).with_name("t-old.jsonl")
        old.write_text(json.dumps({"type": "thread", "id": "t-old", "created_at": 1, "anchor": {}, "branch": "main",
                                   "status": "open"}) + "\n", encoding="utf-8")
        again = Threads(self.s)
        await again.load()
        self.assertEqual((again.index["t-old"]["number"], again.index["t-old"]["status"]), (9, "new"))
        again2 = Threads(self.s)
        await again2.load()
        self.assertEqual(again2.index["t-old"]["number"], 9)                      # written: the same next time

    async def test_a_code_note_talks_a_review_comment_over(self):
        """"для review notes нажимаю кнопочку, завожу code note, или агент заводит сам; беседую с агентом, потом
        отправляю ему соображения по конкретному review комменту, и он делает что надо"."""
        import subprocess
        from nspace.plugin import PluginContext, ToolCall
        from nspace.threads import Threads
        repo = self.tmp / "lrepo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/n.git"], cwd=repo, check=True)
        (repo / "a.py").write_text("x = 1\ny = 2\n")
        await self.s.sessions.register("s7", cwd=str(repo))
        th, call = self.s.threads, ToolCall(service=self.s, session_id="s7")
        ctx = PluginContext(self.s, "gh", {}, "test")
        rv = await ctx.review_notes.put("c9", repo="https://github.com/o/n.git", branch="main", file="a.py", line=2,
                                        messages=[{"id": 1, "author": "rev", "text": "y must be final"}])
        # the user's: a code note about it, at its place
        c = await th.create(anchor={"file": "a.py", "start": {"line": 1}}, workspace=str(repo), branch="main",
                            extra={"review_of": rv["id"]})
        await th.add_message(c["id"], "user", "is he right? I think y changes later", draft=True)
        # the agent's: its place is the comment's
        r = await self.s.tools.call("code_note_add", {"review_note": rv["id"], "text": "y is never reassigned"}, call)
        self.assertEqual((r["file"], r["line"], r["review_note"]), ("a.py", 2, rv["id"]))
        with self.assertRaises(ValueError):                                   # only a review note is linked to
            await self.s.tools.call("code_note_add", {"review_note": c["id"], "text": "x"}, call)
        rn = await self.s.tools.call("review_notes", {}, call)
        self.assertEqual(sorted(rn[0]["code_notes"]), sorted([c["id"], r["thread_id"]]))
        rows = await self.s.tools.call("code_notes", {}, call)
        self.assertEqual({x["thread_id"]: x.get("review_note") for x in rows}, {c["id"]: rv["id"], r["thread_id"]: rv["id"]})
        # sent: the agent sees the comment the note is about, and how to answer it
        await th.send_drafts("s7", workspace=str(repo), branch="main", kind="code")
        text = (await self.s.sessions.take("s7", "mcp"))[-1]["text"]
        self.assertIn(f"This note is about review comment {rv['id']} #1", text)
        self.assertIn("> rev: y must be final", text)
        self.assertIn(f'review_reply_draft(thread_id="{rv["id"]}")', text)
        self.assertIn("User: is he right?", text)
        # unlinked, linked again; read back from the files
        await self.s.tools.call("notes_set", {"items": [{"thread_id": r["thread_id"], "review_note": None}]}, call)
        self.assertIsNone(th.index[r["thread_id"]].get("review_of"))
        with self.assertRaises(ValueError):
            await th.set_review_of(rv["id"], rv["id"])                         # a review note is not linked itself
        again = Threads(self.s)
        await again.load()
        self.assertEqual((again.index[c["id"]]["review_of"], again.index[r["thread_id"]].get("review_of")), (rv["id"], None))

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
        self.assertEqual((t["status"], [m["text"] for m in t["messages"]]), ("fixed", ["q1", "a1"]))   # old "resolved"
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
