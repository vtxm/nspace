"""The IDE: the core's behaviour, and its startup speed (a hard requirement: a fraction of a second, whatever the
projects). The browser test runs when Playwright with Chromium is installed."""
import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import pytest
from pathlib import Path

from nspace.ide.core import IdeCore

ROOT = Path(__file__).resolve().parent.parent
HAVE_PW = importlib.util.find_spec("playwright") is not None
_BIG: list[Path] = []


def big_projects(n_projects: int = 3, files: int = 30000) -> list[Path]:
    """Large projects (30k files each, deep folders), made once per test run."""
    if _BIG:
        return _BIG
    base = Path(tempfile.mkdtemp(prefix="nspace-big-"))
    for k in range(n_projects):
        root = base / f"proj{k}"
        for i in range(files):
            d = root / "src" / f"m{i % 40}" / f"p{(i // 40) % 25}"
            if i % 40 == 0 or not d.exists():
                d.mkdir(parents=True, exist_ok=True)
            (d / f"C{i}.java").write_text(f"class C{i} {{ void run() {{}} }}\n")
        (root / "README.md").write_text("# big\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        _BIG.append(root)
    import atexit
    atexit.register(shutil.rmtree, base, True)
    return _BIG


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


class CoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-ide-"))
        self.core = IdeCore(self.tmp / "ide", max_tabs=4)
        r = self.repo = self.tmp / "repo"
        (r / "src").mkdir(parents=True)
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "Tess")
        (r / "src/A.java").write_text("class A {}\n")
        (r / "src/B.java").write_text("class B {}\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first: A and B (GG-1)")
        (r / "src/A.java").write_text("class A { int x; }\n")
        sh(r, "git", "commit", "-qam", "second: a field")
        (r / "src/A.java").write_text("class A { int x; int y; }\n")      # modified
        (r / "src/N.java").write_text("class N {}\n")                     # untracked
        self.other = self.tmp / "other"
        self.other.mkdir()
        (self.other / "x.txt").write_text("x\n")

    async def asyncTearDown(self):
        await self.core.close()
        shutil.rmtree(self.tmp, True)

    @unittest.skipUnless(os.name == "nt", "letter case of paths: Windows")
    async def test_one_tab_per_file_whatever_the_letter_case(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        a = str(self.repo / "src/A.java")
        await c.open_tab(a)
        ev = await c.open_tab(a.lower(), 1, 1)             # as a navigation result may spell it
        self.assertEqual(ev["path"], a)
        self.assertEqual([t["path"] for t in c.tabs], [a])

    async def test_projects_tabs_history_recent(self):
        c = self.core
        await c.open_paths([str(self.repo), str(self.other)])
        self.assertEqual([p["name"] for p in c.snapshot()["projects"]], ["repo", "other"])
        a, b = str(self.repo / "src/A.java"), str(self.repo / "src/B.java")
        await c.open_tab(a, 1, 1)
        await c.open_tab(b, 1, 3)
        await c.open_tab(str(self.other / "x.txt"))
        # each project keeps its tabs: switching back shows the last file of that project
        snap = c.set_active_project(next(p.id for p in c.projects.values() if p.name == "repo"))
        self.assertEqual(snap["active_tab"], b)
        # back / forward (Alt+Left / Alt+Right)
        self.assertTrue((await c.navigate(-1))["path"].endswith("B.java"))
        self.assertTrue((await c.navigate(-1))["path"].endswith("A.java"))
        self.assertIsNone(await c.navigate(-1))
        self.assertTrue((await c.navigate(1))["path"].endswith("B.java"))
        # at most max_tabs tabs: the oldest goes
        for n in ("C1", "C2", "C3"):
            (self.repo / f"src/{n}.java").write_text(f"class {n} {{}}\n")
            await c.open_tab(str(self.repo / f"src/{n}.java"))
        self.assertEqual(len(c.tabs), 4)
        self.assertEqual(c.recent()[0]["name"], "C3.java")
        # the session comes back, names only
        c.save_now()
        again = IdeCore(self.tmp / "ide")
        snap = again.restore()
        self.assertEqual(len(snap["projects"]), 2)
        self.assertEqual(len(snap["tabs"]), 4)

    async def test_files_and_save_conflicts(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        p = str(self.repo / "src/B.java")
        f = await c.read_file(p)
        self.assertEqual((f["text"], f["language"], f["rel"]), ("class B {}\n", "java", "src/B.java"))
        r = await c.save_file(p, "class B { }\n", f["version"])
        self.assertTrue(r["saved"])
        time.sleep(0.01)
        Path(p).write_text("changed by another program\n")
        r2 = await c.save_file(p, "mine\n", r["version"])
        self.assertTrue(r2["conflict"])                  # the view asks the user before overwriting
        self.assertTrue((await c.save_file(p, "mine\n", r["version"], force=True))["saved"])
        crlf = str(self.repo / "src/W.txt")
        Path(crlf).write_bytes(b"a\r\nb\r\n")
        f = await c.read_file(crlf)
        self.assertEqual((f["text"], f["eol"]), ("a\nb\n", "\r\n"))
        await c.save_file(crlf, "a\nb\nc\n", f["version"], eol=f["eol"])
        self.assertEqual(Path(crlf).read_bytes(), b"a\r\nb\r\nc\r\n")    # line endings are kept

    async def test_the_branch_diff_against_a_main_behind_its_origin(self):
        """"показывал 34 файла, а в GitHub было 12; сделал pull на main - 12": a branch made from a newer origin/main
        than the local main - the diff is what the branch changed, not what main got since."""
        up = self.tmp / "up"
        sh(self.tmp, "git", "clone", "-q", str(self.repo), str(up))
        for n in ("U1", "U2"):                                    # origin's main moves on
            (self.repo / f"src/{n}.java").write_text(f"class {n} {{}}\n")
            sh(self.repo, "git", "add", ".")
            sh(self.repo, "git", "commit", "-qm", n)
        sh(up, "git", "config", "user.email", "t@t")
        sh(up, "git", "config", "user.name", "Tess")
        sh(up, "git", "fetch", "-q")
        sh(up, "git", "checkout", "-q", "-b", "feat", "origin/main")    # the local main stays behind
        (up / "src/F.java").write_text("class F {}\n")
        sh(up, "git", "add", ".")
        sh(up, "git", "commit", "-qm", "F")
        c = self.core
        await c.open_paths([str(up)])
        pid = c.active_project
        for other in ("main", "origin/main"):
            base = await c.git_merge_base(pid, other, "HEAD")
            files = await c.git_commit_files(pid, "HEAD", base)
            self.assertEqual([f["rel"] if "rel" in f else f.get("path") for f in files], ["src/F.java"], other)

    async def test_tree_and_git(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        pid = c.active_project
        root = await c.list_dir(pid)
        self.assertEqual([x["name"] for x in root], ["src"])          # .git is hidden, folders first
        st = (await c.tree_status(pid))["status"]
        self.assertEqual(st, {"src/A.java": "modified", "src/N.java": "untracked"})
        items = await c.list_dir(pid, "src")
        self.assertEqual({x["name"]: x.get("status") for x in items}, {"A.java": "modified", "B.java": None, "N.java": "untracked"})
        tree = await c.commit_tree(pid)
        self.assertEqual([n["name"] for n in tree["tree"][0]["children"]], ["A.java", "N.java"])
        tree = await c.git_stage(pid, ["src/N.java"])
        self.assertEqual(tree["staged"], ["src/N.java"])
        log = await c.git_log(pid, "gg-1")
        self.assertEqual([x["subject"] for x in log], ["first: A and B (GG-1)"])
        self.assertEqual(len(await c.git_log(pid, "tess")), 2)
        self.assertEqual(len(await c.git_log(pid, log[0]["short"])), 1)                 # by hash
        files = await c.git_commit_files(pid, log[0]["hash"])
        self.assertEqual(sorted(f["rel"] for f in files), ["src/A.java", "src/B.java"])
        d = await c.git_diff(pid, "src/A.java")
        self.assertEqual((d["left"], d["right"]), ("class A { int x; }\n", "class A { int x; int y; }\n"))
        res = await c.git_commit(pid, "third")
        self.assertTrue(res["committed"])
        self.assertEqual(await c.git_branch(pid), "main")

    async def test_local_search_without_the_service(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        r = await c.code({"kind": "text", "query": "class B"})
        self.assertEqual([x["path"] for x in r["rows"]], ["src/B.java"])
        r = await c.code({"kind": "files", "query": "n.java"})
        self.assertEqual(r["rows"][0]["path"], "src/N.java")
        r = await c.code({"kind": "definition", "file": str(self.repo / "src/A.java"), "line": 1, "col": 7})
        self.assertIn("service", r["error"])

    async def test_agent_command_waits_for_the_view(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        seen = []

        def view(ev, data):
            if ev == "agent.command":
                seen.append(data["command"])
                asyncio.get_running_loop().call_later(0.05, c.view_result, data["id"], {"done": data["args"]["line"]})
        c.listen(view)
        res = await c.view_command("editor.show", {"file": "src/A.java", "line": 3, "highlight": True})
        self.assertEqual((seen, res), (["editor.show"], {"done": 3}))
        self.assertTrue(c.active_tab.endswith("A.java"))                        # the relative path was resolved
        c.set_view_state({"file": c.active_tab, "line": 1, "col": 2})
        self.assertEqual((await c.view_command("editor.state", {}))["col"], 2)

    # "опять переключаешь на nspace и вижу в свитчере вкладки Ignite": a closed project's files are still its own,
    # not loose files every project offers
    async def test_a_closed_projects_files_stay_out_of_another_projects_recent(self):
        other = self.tmp / "other2"
        other.mkdir()
        (other / "Other.txt").write_text("o\n")
        loose = self.tmp / "loose.txt"
        loose.write_text("l\n")
        await self.core.open_paths([str(self.repo), str(other)])
        await self.core.open_tab(str(other / "Other.txt"))
        await self.core.open_tab(str(loose))
        oid = self.core.project_for(str(other)).id
        rid = self.core.project_for(str(self.repo)).id
        self.core.close_project(oid)
        names = [r["name"] for r in self.core.recent(rid)]
        self.assertNotIn("Other.txt", names)
        self.assertIn("loose.txt", names)                    # a file of no project is offered everywhere

    async def test_recent_projects_and_browse(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        await c.open_paths([str(self.other)])
        self.assertEqual([r["name"] for r in c.recent_projects()], ["other", "repo"])
        c.close_project(next(p.id for p in c.projects.values() if p.name == "repo"))
        self.assertEqual([(r["name"], r["open"]) for r in c.recent_projects()], [("other", True), ("repo", False)])
        b = c.browse(str(self.tmp))
        self.assertEqual([(r["name"], r["dir"]) for r in b["rows"]][:2], [("other", True), ("repo", True)])
        self.assertTrue(next(r for r in b["rows"] if r["name"] == "repo")["git"])
        self.assertEqual(c.browse(str(self.repo / "src/A.java"))["path"], str(self.repo / "src"))
        self.assertIn("error", c.browse(str(self.tmp / "missing")))
        self.assertEqual(c.forget_recent(), [])

    @unittest.skipIf(os.name == "nt" or sys.platform == "darwin", "the Linux launcher")
    def test_linux_launcher(self):
        from nspace.ide import shortcut
        old = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "xdg")
        try:
            made = shortcut.install()
            text = Path(made[0]).read_text()
            self.assertIn("-m nspace.ide", text)
            self.assertIn("icon.png", text)
            self.assertTrue(shortcut.ICON_PNG.exists() and shortcut.ICON_ICO.exists())
            self.assertEqual(shortcut.remove(), made)
        finally:
            if old is None:
                os.environ.pop("XDG_DATA_HOME", None)
            else:
                os.environ["XDG_DATA_HOME"] = old

    async def test_no_per_project_folder_until_needed(self):
        c = self.core
        await c.open_paths([str(self.repo)])
        await c.open_tab(str(self.repo / "src/A.java"))
        c.save_now()
        self.assertFalse((self.tmp / "ide" / "projects").exists())
        p = c.project(None)
        c.save_project_state(p, {"x": 1})
        self.assertEqual(c.project_state(p), {"x": 1})


async def word_point(pg, line_text: str, word: str, nth: int = 0) -> tuple[float, float]:
    """The middle of `word` (its nth occurrence) in the first editor line of the active tab that contains line_text."""
    r = await pg.evaluate("""([lt, w, n]) => {
        const line = [...document.querySelectorAll('.pane.on .cm-line')].find((l) => l.textContent.includes(lt));
        if (!line) return null;
        const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
        let seen = 0;
        for (let t = walker.nextNode(); t; t = walker.nextNode()) {
            let i = -1;
            while ((i = t.textContent.indexOf(w, i + 1)) >= 0) {
                if (seen++ < n) continue;
                const range = document.createRange(); range.setStart(t, i); range.setEnd(t, i + w.length);
                const b = range.getBoundingClientRect();
                return [b.x + b.width / 2, b.y + b.height / 2];
            }
        }
        return null;
    }""", [line_text, word, nth])
    assert r, f"no {word!r} in a line with {line_text!r}"
    return r[0], r[1]


class FakeService:
    """Just enough of the nspace service for the IDE's voice and typing features."""

    def __init__(self):
        from aiohttp import web
        self.calls: list[tuple[str, dict]] = []
        self.queues: list[asyncio.Queue] = []
        self.speaking = False
        self.query_delay = 0.0
        self.definitions: dict[str, tuple[str, int]] = {}     # name -> (path, line): what "definition" answers
        self.usages: dict[str, list[tuple[str, int, int]]] = {}  # name -> [(path, line, col)]: what "usages" answers
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.app = app

    async def handle(self, req):
        from aiohttp import web
        path = req.path
        body = await req.json() if req.can_read_body else {}
        self.calls.append((path, body))
        if path == "/api/frontends/register":
            return web.json_response({"id": "fe1"})
        if path == "/api/events":
            r = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await r.prepare(req)
            q: asyncio.Queue = asyncio.Queue()
            self.queues.append(q)
            while True:
                ev = await q.get()
                await r.write(f"data: {json.dumps(ev)}\n\n".encode())
        if path == "/api/agent/sessions":
            return web.json_response([
                {"id": "s-other", "name": "elsewhere", "cwd": "/nowhere", "last_seen": 20},
                {"id": "s-mine", "name": "mine", "cwd": self.project, "last_seen": 10}])
        if path.startswith("/api/agent/sessions/"):
            return web.json_response({"id": path.rsplit("/", 1)[1], "name": "chosen"})
        if path == "/api/p/speech/status":
            return web.json_response({"recording": False, "speaking": self.speaking})
        if path == "/api/p/speech/listen/stop":
            return web.json_response({"job": "j1", "seconds": 1.5}, status=202)
        if path == "/api/code/query" and body.get("kind") == "definition":
            await asyncio.sleep(self.query_delay)
            line = Path(body["file"]).read_text().split("\n")[int(body["line"]) - 1]
            col = int(body["col"]) - 1
            import re as _re
            word = next((m.group() for m in _re.finditer(r"\w+", line) if m.start() <= col <= m.end()), "")
            target = self.definitions.get(word)
            rows = [{"path": target[0], "abs_path": str(Path(self.project) / target[0]), "line": target[1], "col": 7}] if target else []
            return web.json_response({"kind": "definition", "source": "lsp", "rows": rows, "ms": int(self.query_delay * 1000),
                                      "query": word})
        if path == "/api/code/query" and body.get("kind") == "usages":
            line = Path(body["file"]).read_text().split("\n")[int(body["line"]) - 1]
            col = int(body["col"]) - 1
            import re as _re
            word = next((m.group() for m in _re.finditer(r"\w+", line) if m.start() <= col <= m.end()), "")
            rows = [{"path": f, "abs_path": str(Path(self.project) / f), "line": ln, "col": c, "category": "References",
                     "text": Path(self.project, f).read_text().split("\n")[ln - 1]} for f, ln, c in self.usages.get(word, [])]
            from nspace.code.service import group_usages
            for r in rows:
                r["container"] = "A"
            return web.json_response({"kind": "usages", "source": "lsp", "rows": rows, "groups": group_usages(rows),
                                      "ms": 1, "query": word})
        if path == "/api/code/complete":
            return web.json_response({"source": "lsp", "items": [{"label": "helper"}]})
        return web.json_response({"ok": True})

    def push(self, topic, data):
        for q in self.queues:
            q.put_nowait({"topic": topic, "data": data})


class _Voice:  # voice and typing through the service: run as part of CoreTest (its project fixture)
    async def test_voice_toggle_context_and_cancel(self):
        from aiohttp.test_utils import TestServer
        fake = FakeService()
        fake.project = str(self.repo)
        srv = TestServer(fake.app)
        await srv.start_server()
        c = IdeCore(self.tmp / "ide2", service_url=str(srv.make_url("")).rstrip("/"))
        try:
            await c.open_paths([str(self.repo)])
            events = []
            c.listen(lambda e, d: events.append((e, d)) if e in ("voice", "diagnostics") else None)
            link = c.connect_service(start_if_down=False)
            for _ in range(100):
                if link.connected and fake.queues:
                    break
                await asyncio.sleep(0.02)
            f = str(self.repo / "src/A.java")
            await c.open_tab(f)
            # first press: the agent stops talking, the microphone starts, for the session started in this project
            fake.speaking = True
            v = await c.voice_toggle({"file": f, "line": 1, "col": 15})
            self.assertEqual((v["state"], v["session"]["id"]), ("recording", "s-mine"))
            paths = [p for p, _ in fake.calls]
            self.assertLess(paths.index("/api/p/speech/stop"), paths.index("/api/p/speech/listen/start"))
            # second press: sent with where the user looks (0-based for the agent), and what was clicked meanwhile
            marks = [{"at": 1000.5, "context": {"focus": {"panel": "Git history", "commits": ["abc first"]}}},
                     {"at": 1002.0, "context": {"file": f, "line": 1, "col": 15}},
                     # a click on the visualizer's scene: what it hit goes on with the editor's place
                     {"at": 1003.0, "context": {"file": f, "line": 1, "col": 1, "focus": {"panel": "visualizer.player"},
                                                "clicked": "actor LeaseUpdater (component)",
                                                "extra": {"visualizer scene": "scenario L, 3d view, actor id LeaseUpdater"}}}]
            v = await c.voice_toggle({"file": f, "line": 1, "col": 15}, marks)
            self.assertEqual(v["state"], "transcribing")
            body = dict(fake.calls)["/api/p/speech/listen/stop"]
            self.assertEqual((body["session"], body["frontend"]), ("s-mine", "fe1"))
            self.assertEqual({k: body["context"][k] for k in ("file", "line", "column", "word")},
                             {"file": "src/A.java", "line": 0, "column": 14, "word": "x"})
            self.assertEqual([m["at"] for m in body["marks"]], [1000.5, 1002.0, 1003.0])
            scene = body["marks"][2]["context"]
            self.assertEqual(scene["clicked"], "actor LeaseUpdater (component)")
            self.assertEqual(scene["extra"]["visualizer scene"], "scenario L, 3d view, actor id LeaseUpdater")
            self.assertEqual(body["marks"][0]["context"]["focus"]["commits"], ["abc first"])
            self.assertEqual(body["marks"][1]["context"]["file"], "src/A.java")
            fake.push("speech.transcribed", {"text": "explain this"})
            for _ in range(100):
                if c.voice["state"] == "idle":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(c.voice, {"state": "idle", "heard": "explain this"})
            # a code note said aloud (Ctrl+R in its field): no session hears it; the text goes into the note by itself
            made = []

            async def note_new(*a):
                made.append(a)
                return {"id": "t5"}
            c.note_new = note_new
            await c.note_voice_start()
            self.assertIsNone(dict(fake.calls)["/api/p/speech/listen/start"]["session"])
            await c.note_voice_stop(None, {"path": f, "line": 2, "end_line": 2, "kind": "review"}, "p1")
            tag = dict(fake.calls)["/api/p/speech/listen/stop"]["for"]
            fake.push("speech.transcribed", {"text": "why x", "for": tag})
            for _ in range(100):
                if made:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(made[0][1:5] + made[0][-2:], (f, 2, 2, "why x", "review", None))   # kind, review_of
            self.assertEqual(c.voice["state"], "idle")
            self.assertEqual((await c.complete(f, 1, 1))["items"][0]["label"], "helper")    # typing help passes through
            fake.push("code.diagnostics", {"path": f, "items": [{"line": 1, "message": "m"}]})
            for _ in range(50):
                if any(e == "diagnostics" for e, _ in events):
                    break
                await asyncio.sleep(0.02)
            self.assertIn(("diagnostics", {"path": f, "items": [{"line": 1, "message": "m"}]}), events)
            # a chosen session wins; Esc cancels; closing the IDE cancels a recording
            c.set_agent_session("s-x")
            v = await c.voice_toggle()
            self.assertEqual(v["session"]["id"], "s-x")
            await c.voice_cancel()
            self.assertIn("/api/p/speech/listen/cancel", [p for p, _ in fake.calls])
            await c.voice_toggle()
            n = len([p for p, _ in fake.calls if p == "/api/p/speech/listen/cancel"])
            await c.close()
            self.assertEqual(len([p for p, _ in fake.calls if p == "/api/p/speech/listen/cancel"]), n + 1)
        finally:
            await c.close()
            await srv.close()

    async def test_voice_without_a_session_says_so(self):
        with self.assertRaises(RuntimeError):
            await self.core.voice_toggle()


for _n in ("test_voice_toggle_context_and_cancel", "test_voice_without_a_session_says_so"):
    setattr(CoreTest, _n, _Voice.__dict__[_n])


HAVE_TEXTUAL = importlib.util.find_spec("textual") is not None


@pytest.mark.slow
@unittest.skipUnless(HAVE_TEXTUAL, "needs textual")
class TuiTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_fast_open_and_search(self):
        from nspace.ide.tui import IdeTui
        projects = big_projects()
        tmp = Path(tempfile.mkdtemp(prefix="nspace-tui-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        core = IdeCore(tmp / "ide")
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        app = IdeTui(core, [str(p) for p in projects], connect=False)
        async with app.run_test(size=(140, 40)) as pilot:
            while app.ready_at is None:
                await pilot.pause(0.01)
            ms = (app.ready_at - t0) * 1000
            print(f"\n  terminal: 3 projects x 30k files, tree and editor ready in {ms:.0f} ms")
            self.assertLess(ms, 1000)
            tree = app.query_one("#tree")
            self.assertEqual([str(n.label) for n in tree.root.children], ["src", "README.md"])
            tree.focus()
            await pilot.press("down", "enter")
            await pilot.pause(0.3)
            self.assertTrue(app.active.endswith("README.md"))
            await pilot.press("f2", *"C17 ")
            await pilot.pause(1.0)
            picker = app.screen
            self.assertGreaterEqual(len(picker.rows), 1)
            await pilot.press("escape", "ctrl+q")


class StartupSpeedTest(unittest.TestCase):
    """However big the projects, the start does not depend on their size."""

    @classmethod
    def setUpClass(cls):
        cls.projects = big_projects()
        cls.home = Path(tempfile.mkdtemp(prefix="nspace-home-"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, True)

    def test_core_restores_big_projects_fast(self):
        async def run():
            ide = self.home / "core"
            c = IdeCore(ide)
            await c.open_paths([str(p) for p in self.projects])
            for p in self.projects:
                await c.open_tab(str(p / "README.md"))
            c.save_now()
            t0 = time.perf_counter()
            c2 = IdeCore(ide)
            c2.restore()
            pid = c2.active_project
            await c2.list_dir(pid)
            await c2.read_file(c2.active_tab)
            return (time.perf_counter() - t0) * 1000
        ms = asyncio.run(run())
        print(f"\n  core: restore 3 projects x 30k files + list the root + read the active file: {ms:.1f} ms")
        self.assertLess(ms, 150, f"core restore took {ms:.0f} ms")

    def _start(self, *args):
        env = {**os.environ, "NSPACE_HOME": str(self.home / "proc"), "NSPACE_IDE_NO_SERVICE": "1"}
        t0 = time.perf_counter()
        proc = subprocess.Popen([sys.executable, "-m", "nspace", "ide", "--serve", "--no-service", *args], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(proc.stdout.close)
        url = proc.stdout.readline().strip()
        return proc, url, (time.perf_counter() - t0) * 1000

    def test_process_start_and_hand_over(self):
        proc, url, ms = self._start(*[str(p) for p in self.projects])
        try:
            self.assertTrue(url.startswith("http://127.0.0.1:"), url)
            self.assertLess(ms, 1000, f"the IDE process was ready after {ms:.0f} ms")
            env = {**os.environ, "NSPACE_HOME": str(self.home / "proc")}
            t0 = time.perf_counter()
            r = subprocess.run([sys.executable, "-m", "nspace", "ide", "--timing", str(self.projects[0] / "README.md")],
                               cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
            ho = (time.perf_counter() - t0) * 1000
            self.assertIn("handed over", r.stdout)
            print(f"\n  process: ready after {ms:.0f} ms; a second `nspace ide <file>` handed over in {ho:.0f} ms")
            self.assertLess(ho, 1000, f"handing a file to the running IDE took {ho:.0f} ms")
        finally:
            proc.terminate()
            proc.wait(5)

    @pytest.mark.slow
    @unittest.skipUnless(HAVE_PW, "needs playwright with chromium")
    def test_window_ready_fast(self):
        from playwright.sync_api import sync_playwright
        proc, url, _ = self._start(*[str(p) for p in self.projects], str(self.projects[0] / "README.md"))
        try:
            with sync_playwright() as p:
                try:
                    b = p.chromium.launch()
                except Exception:  # noqa: BLE001 - no bundled chromium: the system Edge (Windows has it)
                    b = p.chromium.launch(channel="msedge")
                pg = b.new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                times = []
                for _ in range(3):                      # the first load includes Chromium's own warm-up
                    t0 = time.perf_counter()
                    pg.goto(url)
                    pg.wait_for_selector('body[data-ready="1"]')
                    pg.wait_for_selector('body[data-tree="1"]')
                    times.append((time.perf_counter() - t0) * 1000)
                self.assertEqual(pg.locator("#projects .proj").count(), 3)
                self.assertIn("README.md", pg.inner_text(".tab.on"))
                self.assertEqual(errors, [])
                b.close()
            print(f"\n  window: page loaded, editor and tree ready in {[round(t) for t in times]} ms")
            self.assertLess(min(times), 800, f"window ready + tree: {[round(t) for t in times]} ms")
        finally:
            proc.terminate()
            proc.wait(5)


class RealRestartTest(unittest.TestCase):
    """A restart as the user's: the setup step on (the other tests turn it off) and the service started by the IDE
    (the other tests run an editor only). The window's page is served at once; the service answers soon after; the
    setup (language servers, ripgrep, a JDK...) does not run again - it ran for this code already."""

    def test_restart_is_fast_and_does_not_install_again(self):
        import socket
        import urllib.request

        from nspace import build_id
        home = Path(tempfile.mkdtemp(prefix="nspace-restart-"))
        self.addCleanup(shutil.rmtree, home, True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        (home / "config.toml").write_text(f"[service]\nport = {port}\n")
        (home / "data").mkdir()
        (home / "data" / "setup.stamp").write_text(json.dumps({"build": build_id(), "done": True}))
        proj = home / "proj"
        proj.mkdir()
        (proj / "README.md").write_text("hi\n")
        env = {k: v for k, v in os.environ.items() if k not in ("NSPACE_NO_SETUP", "NSPACE_IDE_NO_SERVICE")}
        env.update(NSPACE_HOME=str(home), NSPACE_CONFIG=str(home / "config.toml"),
                   CLAUDE_CONFIG_DIR=str(home / "claude"))
        t0 = time.perf_counter()
        proc = subprocess.Popen([sys.executable, "-m", "nspace", "ide", "--serve", str(proj)], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(proc.stdout.close)
        pid = None
        try:
            url = proc.stdout.readline().strip()
            ready = (time.perf_counter() - t0) * 1000
            self.assertTrue(url.startswith("http://127.0.0.1:"), url)
            svc = None
            while time.perf_counter() - t0 < 15:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
                        pid = json.load(r).get("pid")
                    svc = (time.perf_counter() - t0) * 1000
                    break
                except OSError:
                    time.sleep(0.02)
            print(f"\n  restart: the window's page after {ready:.0f} ms, the service it started answers after "
                  f"{svc and round(svc)} ms")
            self.assertLess(ready, 1000, f"the IDE served its page after {ready:.0f} ms")
            self.assertIsNotNone(svc, "the service did not answer in 15 s")
            self.assertLess(svc, 3000, f"the service answered after {svc:.0f} ms")
            self.assertFalse((home / "logs" / "setup.log").exists(), "the setup ran again at a restart")
        finally:
            proc.terminate()
            proc.wait(5)
            if pid:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)] if os.name == "nt" else ["kill", str(pid)],
                               capture_output=True)

    @pytest.mark.slow
    @unittest.skipUnless(HAVE_PW, "needs playwright with chromium")
    def test_the_window_does_not_move_at_a_cold_restart(self):
        """IDE and service both stopped, then started: the window shows the last layout - the plugins' panels, menus
        and tabs in place from the first frame shown (kept from the last start), nothing moves when the service comes."""
        import socket
        import urllib.request

        from playwright.sync_api import sync_playwright

        from nspace import build_id
        home = Path(tempfile.mkdtemp(prefix="nspace-cold-"))
        self.addCleanup(shutil.rmtree, home, True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        (home / "config.toml").write_text(f"[service]\nport = {port}\n")
        (home / "data").mkdir()
        (home / "data" / "setup.stamp").write_text(json.dumps({"build": build_id(), "done": True}))
        proj = home / "proj"
        proj.mkdir()
        (proj / "README.md").write_text("# A project\n\n" + "Words that wrap in a narrow editor, " * 12 + "\n" * 2 + "## More\n")
        env = {k: v for k, v in os.environ.items() if k != "NSPACE_IDE_NO_SERVICE"}
        env.update(NSPACE_HOME=str(home), NSPACE_CONFIG=str(home / "config.toml"), CLAUDE_CONFIG_DIR=str(home / "claude"))

        def stop(proc):
            proc.terminate()
            proc.wait(5)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                    pid = json.load(r).get("pid")
            except OSError:
                return
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)] if os.name == "nt" else ["kill", str(pid)],
                           capture_output=True)
            for _ in range(100):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.2)
                    time.sleep(0.05)
                except OSError:
                    return

        def start(*args):
            proc = subprocess.Popen([sys.executable, "-m", "nspace", "ide", "--serve", *args], cwd=ROOT, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            self.addCleanup(proc.stdout.close)
            self.addCleanup(stop, proc)
            return proc, proc.stdout.readline().strip()

        probe = """() => new Promise((res) => {
            const shifts = [], srcs = []; new PerformanceObserver((l) => { for (const e of l.getEntries()) { shifts.push(e.value); srcs.push(Math.round(e.startTime) + ' ' + (e.sources || []).map((x) => (x.node && (x.node.id || x.node.className || x.node.nodeName)) + ' ' + [x.previousRect.x, x.previousRect.y, x.previousRect.width, x.previousRect.height].map(Math.round) + '>' + [x.currentRect.x, x.currentRect.y, x.currentRect.width, x.currentRect.height].map(Math.round) + ' ' + (x.node && x.node.textContent || '').slice(0, 30)).join(' ; ')); } })
              .observe({ type: 'layout-shift', buffered: true });
            setTimeout(() => res({ shift: shifts.reduce((a, b) => a + b, 0), what: srcs, right: !!document.querySelector('#right:not(.hidden) .dock-tab'),
                                   menus: document.querySelector('#menubar').textContent }), 200);
        })"""
        with sync_playwright() as p:
            try:
                b = p.chromium.launch()
            except Exception:  # noqa: BLE001
                b = p.chromium.launch(channel="msedge")
            pg = b.new_page(viewport={"width": 1400, "height": 900})
            proc, url = start(str(proj), str(proj / "README.md"))
            pg.goto(url)
            pg.wait_for_function("document.querySelector('#menubar').textContent.includes('Analysis')", timeout=15000)
            pg.wait_for_selector("#right:not(.hidden) .dock-tab", timeout=15000)   # the agents' chat, a plugin's panel
            time.sleep(1.5)                                                       # the layout saved
            stop(proc)
            proc, url = start(str(proj))                                          # cold: the service down as well
            pg.goto(url)
            pg.wait_for_selector('body[data-ready="1"]')
            first = pg.evaluate("document.querySelector('.cm-editor').getBoundingClientRect().width")
            ok = False
            for _ in range(100):                                                  # until the service is there
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.2)
                    ok = True
                    break
                except OSError:
                    time.sleep(0.1)
            time.sleep(1.5)
            got = pg.evaluate(probe)
            last = pg.evaluate("document.querySelector('.cm-editor').getBoundingClientRect().width")
            b.close()
        print(f"\n  cold restart: layout shift {got['shift']:.4f}, the editor {first:.0f} -> {last:.0f} px wide")
        self.assertTrue(ok, "the service did not start")
        self.assertTrue(got["right"] and "Analysis" in got["menus"], got)
        self.assertEqual(first, last, "the editor changed its width after the window showed")
        self.assertLess(got["shift"], 0.001, f"the window moved under the user: {got}")

    def test_the_setup_runs_until_it_finishes_for_this_code(self):
        from unittest import mock

        from nspace.ide import launch
        home = Path(tempfile.mkdtemp(prefix="nspace-stamp-"))
        self.addCleanup(shutil.rmtree, home, True)
        with mock.patch.dict(os.environ, {"NSPACE_HOME": str(home)}):
            self.assertFalse(launch.setup_done())           # never ran (or did not finish): it runs
            launch.mark_setup_done()                        # scripts/setup.py at its end
            self.assertTrue(launch.setup_done())            # the next starts: nothing to look at
            stamp = home / "data" / "setup.stamp"
            stamp.write_text(json.dumps({**json.loads(stamp.read_text()), "build": "older"}))
            self.assertFalse(launch.setup_done())           # an update: once more

    @unittest.skipUnless(os.name == "nt" and shutil.which("rg"), "Windows with ripgrep")
    def test_ripgrep_installed_but_not_on_this_process_path_is_found(self):
        from unittest import mock

        from nspace import paths
        rg = Path(shutil.which("rg")).parent
        path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d and Path(d) != rg)
        with mock.patch.dict(os.environ, {"PATH": path}), mock.patch.dict(paths._TOOLS, clear=True):
            self.assertIsNone(shutil.which("rg"))
            found = paths.tool("rg")
        self.assertTrue(found and Path(found).is_file(), found)


@pytest.mark.slow
@unittest.skipUnless(HAVE_PW, "needs playwright with chromium (pip install playwright; playwright install chromium)")
class ResponsivenessTest(unittest.IsolatedAsyncioTestCase):
    """Navigation feels instant: Ctrl+hover marks a name as a link while the mouse rests (asking the service), and the
    Ctrl+click then jumps without waiting for it again; the window's own part of a jump stays well under a frame budget."""

    SERVICE_MS = 60

    async def asyncSetUp(self):
        from aiohttp.test_utils import TestServer
        from nspace.ide.server import serve
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-resp-"))
        r = self.repo = self.tmp / "repo"
        (r / "src").mkdir(parents=True)
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "Tess")
        (r / "src/A.java").write_text("class A {\n    Bee bee = new Bee();\n    int x;\n}\n" + "// filler\n" * 3000)
        (r / "src/Bee.java").write_text("\n\nclass Bee {\n}\n" + "// filler\n" * 3000)
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first")
        (r / "src/Bee.java").write_text("\n\nclass Bee {\n    int changed;\n}\n")
        self.fake = FakeService()
        self.fake.project = str(r)
        self.fake.query_delay = self.SERVICE_MS / 1000
        self.fake.definitions = {"Bee": ("src/Bee.java", 3)}
        self.fake.usages = {"Bee": [("src/A.java", 2, 5), ("src/A.java", 2, 19)]}
        self.fsrv = TestServer(self.fake.app)
        await self.fsrv.start_server()
        self.core = IdeCore(self.tmp / "ide", service_url=str(self.fsrv.make_url("")).rstrip("/"))
        await self.core.open_paths([str(r)])
        await self.core.open_tab(str(r / "src/A.java"))
        link = self.core.connect_service(start_if_down=False)
        for _ in range(100):
            if link.connected:
                break
            await asyncio.sleep(0.05)
        self.server, self.runner, port = await serve(self.core, token="t")
        self.url = f"http://127.0.0.1:{port}/?token=t"

    async def asyncTearDown(self):
        await self.runner.cleanup()
        await self.core.close()
        await self.fsrv.close()
        shutil.rmtree(self.tmp, True)

    async def test_ctrl_hover_link_and_jump(self):
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            try:
                b = await p.chromium.launch()
            except Exception:  # noqa: BLE001 - no bundled chromium: Edge (Windows has it) or Chrome
                b = await p.chromium.launch(channel="msedge")
            pg = await b.new_page(viewport={"width": 1200, "height": 800})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(self.url)
            await pg.wait_for_selector('body[data-ready="1"]')
            await pg.wait_for_function("document.querySelector('#service').textContent.includes('● nspace')")
            x, y = await word_point(pg, "Bee bee", "Bee")

            # 1. Ctrl+hover: the name becomes a link (underline, hand cursor) once the service says it leads somewhere
            await pg.mouse.move(x, y)
            await pg.keyboard.down("Control")
            t0 = time.perf_counter()
            await pg.mouse.move(x + 1, y)
            await pg.wait_for_selector(".cm-ctrl-link", timeout=3000)
            hover_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(await pg.inner_text(".cm-ctrl-link"), "Bee")
            self.assertEqual(await pg.eval_on_selector(".cm-ctrl-link", "e => getComputedStyle(e).cursor"), "pointer")
            # over a word that leads nowhere: no link
            x2, _ = await word_point(pg, "Bee bee", "new")
            await pg.mouse.move(x2, y)
            await pg.wait_for_timeout(250)
            self.assertEqual(await pg.locator(".cm-ctrl-link").count(), 0)
            await pg.mouse.move(x, y)
            await pg.wait_for_selector(".cm-ctrl-link", timeout=3000)
            queries = sum(1 for c in self.fake.calls if c[0] == "/api/code/query")

            # 2. Ctrl+click on the link: no second query, the target file shows at once
            await pg.mouse.click(x, y)
            await pg.keyboard.up("Control")
            await pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('Bee.java')")
            await pg.wait_for_function("window.nspacePerf.length > 0")
            warm = (await pg.evaluate("window.nspacePerf"))[-1]
            self.assertEqual(sum(1 for c in self.fake.calls if c[0] == "/api/code/query"), queries,
                             "the click asked the service again instead of using the hover's answer")
            self.assertEqual(await pg.locator(".cm-ctrl-link").count(), 0)

            # 3. a cold jump (Ctrl+B, nothing asked before): the service's time plus the window's own part
            await pg.click('.tab:has-text("A.java")')
            await pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('A.java')")
            await pg.evaluate("window.nspacePerf.length = 0")
            await pg.mouse.click(x, y)
            await pg.keyboard.press("Control+B")
            await pg.wait_for_function("window.nspacePerf.length > 0")
            cold = (await pg.evaluate("window.nspacePerf"))[-1]
            self.assertEqual(errors, [])
            await b.close()
        print(f"\n  Ctrl+hover link in {hover_ms:.0f} ms (service {self.SERVICE_MS} ms); Ctrl+click jump {warm['total']} ms "
              f"(hovered first), Ctrl+B {cold['total']} ms (cold: query {cold['query']} ms, open+paint {cold['open']}+{cold['paint']} ms)")
        self.assertLess(hover_ms, self.SERVICE_MS + 300)
        self.assertLess(warm["total"], 150, f"Ctrl+click after hover took {warm}")
        self.assertLess(cold["total"], self.SERVICE_MS + 200, f"Ctrl+B took {cold}")


    async def test_ctrl_b_on_a_declaration_shows_its_usages(self):
        """ctrl-b на элементе это переход к определению, а на самом определении - выпадающее меню использований"""
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            try:
                b = await p.chromium.launch()
            except Exception:  # noqa: BLE001
                b = await p.chromium.launch(channel="msedge")
            pg = await b.new_page(viewport={"width": 1200, "height": 800})
            await pg.goto(self.url)
            await pg.wait_for_selector('body[data-ready="1"]')
            await pg.wait_for_function("document.querySelector('#service').textContent.includes('● nspace')")
            await pg.mouse.click(*await word_point(pg, "Bee bee", "Bee"))         # Ctrl+B on a use: to the declaration
            await pg.keyboard.press("Control+B")
            await pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('Bee.java')")
            await pg.wait_for_timeout(200)
            await pg.mouse.click(*await word_point(pg, "class Bee", "Bee"))
            await pg.keyboard.press("Control+B")
            await pg.wait_for_selector('.popup .row')
            self.assertIn("Usages of Bee", await pg.inner_text(".popup"))
            self.assertEqual(await pg.locator(".popup .row").count(), 2)
            await pg.keyboard.press("Enter")
            await pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('A.java')")
            await b.close()

    async def test_find_usages_panel(self):
        """Find Usages: groups collapsed at first, plain (not bold) group names, a click shows the place and keeps the
        focus in the list, Enter goes there, the code of the selected usage beside the list."""
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            try:
                b = await p.chromium.launch()
            except Exception:  # noqa: BLE001
                b = await p.chromium.launch(channel="msedge")
            pg = await b.new_page(viewport={"width": 1200, "height": 800})
            await pg.goto(self.url)
            await pg.wait_for_selector('body[data-ready="1"]')
            await pg.wait_for_function("document.querySelector('#service').textContent.includes('● nspace')")
            await pg.mouse.click(*await word_point(pg, "Bee bee", "Bee"))
            await pg.keyboard.press("Alt+F7")
            await pg.wait_for_selector("#bottom .tree .row.grp")
            self.assertEqual(await pg.locator("#bottom .tree .row").count(), 1, "the groups start collapsed")
            self.assertLess(int(await pg.eval_on_selector("#bottom .tree .row.grp", "e => getComputedStyle(e).fontWeight")), 600)
            for _ in range(3):                                  # category -> file -> container
                await pg.keyboard.press("ArrowRight")
                await pg.keyboard.press("ArrowDown")
            await pg.wait_for_selector("#bottom .tree .row:not(.grp)")
            await pg.wait_for_selector("#bottom .tree-preview .cm-editor")
            self.assertIn("Bee bee", await pg.inner_text("#bottom .tree-preview"))
            await pg.click("#bottom .tree .row:not(.grp) >> nth=1")
            await pg.wait_for_timeout(300)
            self.assertTrue(await pg.evaluate("!!document.activeElement.closest('#bottom')"), "a click took the focus away")
            await pg.keyboard.press("Enter")
            await pg.wait_for_function("!document.activeElement.closest('#bottom')")
            await b.close()


class BigFileTest(unittest.TestCase):
    """Files of any size open read in parts: a sparse line index, lines by number, search with a histogram."""

    def setUp(self):
        import nspace.ide.bigfile as B
        self.B = B
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-big-"))
        self.path = self.tmp / "big.log"
        lines = []
        for i in range(1, 20001):
            if i % 5000 == 0:
                lines.append("L" + "x" * (B.LINE_MAX + 50) + " needle")      # longer than the window gets
            elif i % 1000 == 7:
                lines.append(f"line {i} Needle here, and needle again")
            else:
                lines.append(f"line {i} ünïcode")
        self.path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    def tearDown(self):
        shutil.rmtree(self.tmp, True)

    def test_index_lines_search(self):
        B = self.B
        bf = B.BigFile(str(self.path))
        bf.build_index()
        self.assertEqual(bf.info()["lines"], 20000)
        r = bf.read_lines(1, 3)
        self.assertEqual([x["text"] for x in r["lines"]], ["line 1 ünïcode", "line 2 ünïcode", "line 3 ünïcode"])
        r = bf.read_lines(4999, 3)                                  # across a mark, and a cut line
        self.assertEqual(r["lines"][0]["text"], "line 4999 ünïcode")
        self.assertTrue(r["lines"][1]["cut"])
        self.assertEqual(len(r["lines"][1]["text"]), B.LINE_MAX)
        self.assertEqual(r["lines"][2]["text"], "line 5001 ünïcode")
        self.assertEqual(bf.read_lines(20000, 5)["lines"][0]["text"][:1], "L")
        self.assertTrue(bf.read_lines(20000, 5)["eof"])

        s = B.Search(bf, "needle", regex=False, case=False, word=False)
        s.run()
        self.assertEqual(s.count, 20 * 2 + 4)                       # 20 lines with two, 4 long lines with one
        m = s.find(1, 0, 1)
        self.assertEqual((m["line"], m["byte_col"]), (7, 7))
        self.assertEqual(bf.char_col(7, 7), 8)
        self.assertEqual(s.find(7, 7, 1)["byte_col"], 24)           # next on the same line
        self.assertEqual(s.find(1, 0, -1)["line"], 20000)           # wraps around
        self.assertEqual(sum(s.histogram(20000)), s.count)
        cs = B.Search(bf, "Needle", regex=False, case=True, word=False)
        cs.run()
        self.assertEqual(cs.count, 20)
        rx = B.Search(bf, r"line \d*7 Needle", regex=True, case=True, word=False)
        rx.run()
        self.assertEqual(rx.count, 20)

    def test_core_opens_big_and_long_line_files_in_parts(self):
        async def run():
            c = IdeCore(self.tmp / "ide")
            old = sys.modules["nspace.ide.core"].MAX_FILE
            sys.modules["nspace.ide.core"].MAX_FILE = 100_000
            try:
                f = await c.read_file(str(self.path))
                self.assertTrue(f["big"])
                self.assertTrue(f["readonly"])
                await c.big_open(str(self.path))
                for _ in range(100):
                    if (await c.big_open(str(self.path)))["indexed"]:
                        break
                    await asyncio.sleep(0.02)
                r = await c.big_lines(str(self.path), 7, 1)
                self.assertTrue(r["lines"][0]["text"].startswith("line 7 Needle"))
                await c.big_search(str(self.path), "needle")
                for _ in range(200):
                    s = next(iter(c.big.files.values()))
                    if s.search and s.search.done:
                        break
                    await asyncio.sleep(0.02)
                m = await c.big_find(str(self.path), 1, 0, 1)
                self.assertEqual((m["line"], m["col"], m["count"]), (7, 8, 44))
            finally:
                sys.modules["nspace.ide.core"].MAX_FILE = old
            # a small file with one huge line is read in parts too
            long = self.tmp / "one.json"
            long.write_text("[" + ",".join(["1"] * 150_000) + "]\n")
            f = await c.read_file(str(long))
            self.assertTrue(f.get("big"), "a 300k-character line must not go to CodeMirror")
            await c.close()
        asyncio.run(run())


class ThemeContrastTest(unittest.TestCase):
    """Every color scheme: each text readable on each background it is drawn on (nspace/ide/themecheck.py)."""

    def test_schemes_pass(self):
        from nspace.ide import themecheck
        bad = themecheck.check()
        self.assertEqual(bad, [], "\n" + "\n".join(f"{b['scheme']}: --{b['text']} on --{b['back']} {b['ratio']} {b['what']}" for b in bad))

    def test_the_occurrences_stay_quiet(self):
        """The occurrences of the name at the caret are always on: lit as quietly as IntelliJ's - a loud tint fails."""
        from nspace.ide import themecheck
        css = themecheck.CSS.read_text(encoding="utf-8") + '\n[data-theme="darcula"] { --occ: #3e4b3c; }\n'
        self.assertIn(("darcula", "occ", "too loud"), {(b["scheme"], b["back"], b["what"]) for b in themecheck.check(css)})
        css = themecheck.CSS.read_text(encoding="utf-8") + '\n[data-theme="light"] { --occ-w: #fefefe; }\n'
        self.assertIn(("light", "occ-w", "too faint"), {(b["scheme"], b["back"], b["what"]) for b in themecheck.check(css)})

    def test_catches_the_diff_comment_case(self):
        from nspace.ide import themecheck
        css = themecheck.CSS.read_text(encoding="utf-8") + '\n[data-theme="darcula"] { --d-mod: #385570; }\n'
        bad = themecheck.check(css)
        self.assertTrue(any(b["scheme"] == "darcula" and b["text"] == "c" and b["back"] == "d-mod" for b in bad))


@pytest.mark.slow
@unittest.skipUnless(HAVE_PW, "needs playwright (pip install playwright): runs in the system Edge, or a bundled chromium")
class UiRegressionTest(unittest.IsolatedAsyncioTestCase):
    """The bugs found in the window, one test each, in a real browser against a real core (no service)."""

    async def asyncSetUp(self):
        from nspace.ide.server import serve
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-ui-"))
        r = self.repo = self.tmp / "repo"
        (r / "src").mkdir(parents=True)
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "Tess")
        (r / "src/A.java").write_text("".join(f"line {i}\n" for i in range(1, 121)))
        (r / "src/B.java").write_text("/**\n * State machine command.\n */\nclass B {\n}\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first")
        a = (r / "src/A.java").read_text().replace("line 10\n", "line ten\n").replace("line 110\n", "line 110 changed\n")
        (r / "src/A.java").write_text(a)
        (r / "src/B.java").write_text("/**\n * State machine command for a batch.\n */\nclass B {\n    int x;\n}\n")
        (r / "src/deep/er").mkdir(parents=True)
        (r / "src/deep/er/N.txt").write_text("new\n")
        os.environ["NSPACE_HOME"] = str(self.tmp / "home")
        self.core = IdeCore(self.tmp / "ide")
        await self.core.open_paths([str(r)])
        self.server, self.runner, port = await serve(self.core, token="t")
        self.url = f"http://127.0.0.1:{port}/?token=t"
        from playwright.async_api import async_playwright
        self.pw = await async_playwright().start()
        try:
            self.browser = await self.pw.chromium.launch()
        except Exception:  # noqa: BLE001 - no bundled chromium: the system Edge (Windows has it)
            self.browser = await self.pw.chromium.launch(channel="msedge")
        self.pg = await self.browser.new_page(viewport={"width": 1280, "height": 860})
        self.errors = []
        self.pg.on("pageerror", lambda e: self.errors.append(str(e)))
        await self.pg.goto(self.url)
        await self.pg.wait_for_selector('body[data-ready="1"]')

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [], "errors in the page")
        await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()
        await self.core.close()
        shutil.rmtree(self.tmp, True)

    async def js(self, expr):
        return await self.pg.evaluate(expr)

    async def open(self, rel):
        await self.pg.keyboard.press("Control+Shift+N")
        await self.pg.keyboard.type(rel.rsplit("/", 1)[-1])
        await self.pg.wait_for_selector(".popup .row")
        await self.pg.keyboard.press("Enter")
        await self.pg.wait_for_function(f"document.querySelector('.tab.on')?.textContent.includes('{rel.rsplit('/', 1)[-1]}')")
        await self.pg.wait_for_selector(".pane.on .cm-content")

    async def active_line(self, side=".pane.on"):
        return await self.js(f"""(() => {{ const v = document.querySelector('{side} .cm-merge-b') || document.querySelector('{side}');
            const s = getSelection(); return s.anchorNode && (s.anchorNode.nodeType === 3 ? s.anchorNode.parentElement : s.anchorNode).closest('.cm-line')?.textContent; }})()""")

    async def commit_diff(self, name):
        await self.pg.click('#left .tb[data-mode="commit"]')
        await self.pg.wait_for_selector(f'#left-body .row:has-text("{name}")')
        await self.pg.dblclick(f'#left-body .row:has-text("{name}")')
        await self.pg.wait_for_function(f"document.querySelector('.tab.on')?.textContent.includes('{name}') && !!document.querySelector('.tab.on .badge')")
        await self.pg.wait_for_selector(".pane.on .cm-mergeView")
        await self.pg.wait_for_timeout(150)

    # "в диффе ... не переходят к след/предыдущему файлу": F7 past the last difference goes on to the next file
    async def test_f7_f6_go_across_the_files_of_the_change_list(self):
        await self.commit_diff("A.java")
        k = self.pg.keyboard
        await k.press("F7")
        self.assertEqual(await self.active_line(), "line 110 changed")
        await k.press("F7")                                     # the first press past the end only says where it goes
        self.assertIn("Press F7 again", await self.js("document.querySelector('#status').innerText"))
        await k.press("F7")
        await self.pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('B.java')")
        await k.press("F6")
        await k.press("F6")
        await self.pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('A.java')")
        await self.pg.wait_for_timeout(200)
        self.assertEqual(await self.active_line(), "line 110 changed")   # back on A's last difference
        self.assertEqual(await self.js("document.querySelectorAll('.tab').length"), 1, "the diff tabs pile up")

    # "unchanged lines по умолчанию должны быть развернуты"; the colors of the diff as in IDEA
    async def test_diff_shows_unchanged_lines_and_kind_colors(self):
        await self.commit_diff("B.java")
        self.assertEqual(await self.js("document.querySelectorAll('.cm-collapsedLines').length"), 0)
        self.assertGreater(await self.js("document.querySelectorAll('.cm-merge-b .cm-ch-mod').length"), 0)
        self.assertGreater(await self.js("document.querySelectorAll('.cm-merge-b .cm-ch-add').length"), 0)

    # "F4 в диффах до сих пор не работает" (a diff of an old commit too)
    async def test_f4_in_a_diff_opens_the_file(self):
        await self.commit_diff("A.java")
        await self.pg.keyboard.press("F7")
        await self.pg.keyboard.press("F4")
        await self.pg.wait_for_function("(() => { const t = document.querySelector('.tab.on'); return t && t.textContent.includes('A.java') && !t.querySelector('.badge'); })()")
        await self.pg.keyboard.press("Control+Alt+H")
        await self.pg.wait_for_selector("#bottom .crow")
        await self.pg.click("#bottom .crow >> nth=0")
        await self.pg.wait_for_selector('#bottom .files .row:has-text("A.java")')
        await self.pg.dblclick('#bottom .files .row:has-text("A.java")')
        await self.pg.wait_for_function("!!document.querySelector('.tab.on .badge')")
        await self.pg.wait_for_timeout(150)
        await self.pg.keyboard.press("F4")
        await self.pg.wait_for_function("(() => { const t = document.querySelector('.tab.on'); return t && t.textContent.includes('A.java') && !t.querySelector('.badge'); })()")

    # "в окне диффа тоже должны работать поиск, go to line, ctrl-f12, альт-стрелки вверх вниз": on the side of the caret;
    # the structure of the left side (the file at HEAD) is of its own text
    async def test_find_goto_line_structure_and_methods_in_a_diff(self):
        asked = []

        async def fake_code(params):
            asked.append(params)
            rows = [{"name": "m5", "kind": "method", "line": 5, "col": 1}, {"name": "m40", "kind": "method", "line": 40, "col": 1}]
            if params["kind"] == "next":
                rows = [r for r in rows if r["line"] > params["line"]][:1]
            if params["kind"] == "previous":
                rows = [r for r in rows if r["line"] < params["line"]][-1:]
            return {"kind": params["kind"], "rows": rows, "source": "parse"}
        self.core.code = fake_code
        await self.commit_diff("A.java")
        k = self.pg.keyboard
        await self.pg.click(".pane.on .cm-merge-a .cm-line >> nth=0")       # the left side: the file at HEAD
        await k.press("Control+f")
        await self.pg.wait_for_selector(".pane.on .cm-merge-a .cm-search input[name=search]")
        await k.type("line 110")
        await k.press("Enter")
        self.assertEqual(await self.js("document.activeElement.name"), "search")
        await k.press("Escape")
        await k.press("Control+g")
        await self.pg.wait_for_selector(".popup input")
        self.assertIn("left side", await self.js("document.querySelector('.popup').innerText"))
        await self.pg.fill(".popup input", "30")
        await k.press("Enter")
        await self.pg.wait_for_timeout(100)
        self.assertEqual(await self.js("document.querySelector('.pane.on .cm-merge-a .cm-activeLine')?.textContent"), "line 30")
        await k.press("Alt+ArrowDown")
        await self.pg.wait_for_function("document.querySelector('.pane.on .cm-merge-a .cm-activeLine')?.textContent === 'line 40'")
        self.assertEqual(asked[-1]["kind"], "next")
        self.assertIn("line 110\n", asked[-1]["text"], "the left side's own text goes to the service")
        await k.press("Alt+ArrowUp")
        await self.pg.wait_for_function("document.querySelector('.pane.on .cm-merge-a .cm-activeLine')?.textContent === 'line 5'")
        await k.press("Control+F12")
        await self.pg.wait_for_selector('.popup .row:has-text("m40")')
        await self.pg.dblclick('.popup .row:has-text("m40")')
        await self.pg.wait_for_function("document.querySelector('.pane.on .cm-merge-a .cm-activeLine')?.textContent === 'line 40'")
        self.assertTrue(await self.js("!!document.querySelector('.tab.on .badge')"), "the structure left the diff")
        # the right side of uncommitted changes is the working copy: no text is sent, the file on disk answers
        await self.pg.click(".pane.on .cm-merge-b .cm-line >> nth=0")
        await k.press("Alt+ArrowDown")
        await self.pg.wait_for_function("document.querySelector('.pane.on .cm-merge-b .cm-activeLine')?.textContent === 'line 5'")
        self.assertIsNone(asked[-1].get("text"))

    # F7 / F6 in the editor: the changes against HEAD, with bars in the gutter
    async def test_editor_change_bars_and_f7(self):
        await self.open("src/A.java")
        # the gutter's spacer is a hidden marker too: count the shown ones
        await self.pg.wait_for_function("[...document.querySelectorAll('.cm-chg-mod')].some(e => e.offsetParent && getComputedStyle(e.parentElement).visibility !== 'hidden')")
        await self.pg.keyboard.press("F7")
        self.assertEqual(await self.active_line(), "line ten")

    # "выделение текста не видно ... если через ктрл-шифт-стрелки выделяешь"
    async def test_keyboard_selection_is_visible(self):
        await self.open("src/A.java")
        await self.pg.click(".pane.on .cm-line >> nth=2")
        await self.pg.keyboard.press("Home")
        await self.pg.keyboard.press("Control+Shift+ArrowRight")
        bg = await self.js("getComputedStyle(document.querySelector('.pane.on .cm-activeLine')).backgroundColor")
        self.assertIn(bg, ("rgba(0, 0, 0, 0)", "transparent"), "the active line hides the selection")

    # "в окошке F12 надо чтоб дабл клик работал": the pickers (Ctrl+F12, Ctrl+E, ...) open on a double click
    async def test_double_click_in_a_picker(self):
        await self.open("src/A.java")
        await self.open("src/B.java")
        await self.pg.keyboard.press("Control+E")
        await self.pg.wait_for_selector('.popup .row:has-text("A.java")')
        await self.pg.dblclick('.popup .row:has-text("A.java")')
        await self.pg.wait_for_function("document.querySelector('#overlay').classList.contains('hidden')")
        self.assertIn("A.java", await self.js("document.querySelector('.tab.on').textContent"))

    # "в дереве файлов нету корня": the root row, its history; the arrows of folders are clickable
    async def test_tree_root_history_and_arrows(self):
        rows = await self.js("[...document.querySelectorAll('#left-body .row')].map(r => r.textContent)")
        self.assertTrue(rows[0].strip().startswith("⌄repo"), rows[:3])
        await self.pg.click('#left-body .row:has-text("src") .tw')
        await self.pg.wait_for_selector('#left-body .row:has-text("deep")')
        await self.pg.click('#left-body .row >> nth=0')
        await self.pg.keyboard.press("Control+Alt+H")
        await self.pg.wait_for_selector('#bottom .dock-tab.on:has-text("Git history")')
        await self.pg.click('#left-body .row:has-text("src") .nm')
        await self.pg.keyboard.press("Control+Alt+H")
        await self.pg.wait_for_selector('#bottom .dock-tab.on:has-text("History of src")')

    # "поле поиска в истории ... пусть показывается по ctrl-f в этой панели"
    async def test_history_search_on_ctrl_f(self):
        await self.pg.keyboard.press("Control+Alt+H")
        await self.pg.wait_for_selector("#bottom .crow")
        self.assertTrue(await self.js("document.querySelector('.log-search').classList.contains('hidden')"))
        await self.pg.keyboard.press("Control+F")
        self.assertEqual(await self.js("document.activeElement.tagName"), "INPUT")
        await self.pg.keyboard.press("Escape")
        self.assertTrue(await self.js("document.querySelector('.log-search').classList.contains('hidden')"))
        self.assertTrue(await self.js("!!document.querySelector('.log')?.offsetParent"), "Esc in the field closed the panel")

    # "шрифт заголовка вкладок ... цветной соответственно статусу файла в гите"
    async def test_tab_name_colored_by_git_status(self):
        await self.open("src/A.java")
        await self.pg.wait_for_selector(".tab.st-modified")

    # "[...] от свернутого кода - белая, в темной теме"; "нижняя линия ... очень уж тонкая"
    async def test_fold_placeholder_dark_and_status_bar_height(self):
        await self.open("src/B.java")
        await self.pg.click(".pane.on .cm-foldGutter span[title] >> visible=true >> nth=0")
        await self.pg.wait_for_selector(".cm-foldPlaceholder")
        bg = await self.js("getComputedStyle(document.querySelector('.cm-foldPlaceholder')).backgroundColor")
        import re as _re
        lum = sum(int(x) for x in _re.findall(r"\d+", bg)[:3]) / 3
        self.assertLess(lum, 100, bg)
        self.assertGreaterEqual(await self.js("document.querySelector('#status').getBoundingClientRect().height"), 34)          # "давай еще увеличим": 28 was not enough


    # "при нажатом ctrl после ctrl-tab ... цифре можно переключиться на панель": 1 project, 2 agents, 3 usages, 9 history
    async def test_switcher_digits_open_panels(self):
        k = self.pg.keyboard
        await k.press("Control+Alt+H")
        await self.pg.wait_for_selector("#bottom .crow")
        await self.pg.click('#left-body .row >> nth=0')
        await k.press("Shift+Escape")
        await k.down("Control")
        await k.press("Tab")
        await self.pg.wait_for_selector(".popup .side .pn")
        self.assertIn("Git history", await self.pg.inner_text(".popup .side"))
        await k.press("9")
        await k.up("Control")
        await self.pg.wait_for_function("document.querySelector('#overlay').classList.contains('hidden')")
        await self.pg.wait_for_selector('#bottom .dock-tab.on:has-text("Git history")')
        self.assertTrue(await self.js("!!document.querySelector('.log')?.offsetParent"))
        await k.down("Control")
        await k.press("Tab")
        await self.pg.wait_for_selector(".popup .side .pn")
        # 2 (Agents) and 4 (Chat) are the agents plugin's: without the service there are none
        self.assertNotIn("2", await self.js("[...document.querySelectorAll('.popup .side .pn')].map(e => e.dataset.d).join('')"))
        await k.press("Tab")
        await self.pg.wait_for_selector(".popup .side .pn")
        await k.press("1")
        await k.up("Control")
        await self.pg.wait_for_function("document.activeElement === document.querySelector('#left-body')")

    # "свитчер работает по ctrl-e ... держит окно активным даже если отжать ctrl. окно закрывается по esc"
    async def test_ctrl_e_switcher_stays_and_takes_digits(self):
        k = self.pg.keyboard
        await k.press("Control+E")
        await self.pg.wait_for_selector(".popup.switcher .side .pn")
        await self.pg.wait_for_timeout(200)                       # Ctrl is up: it stays open
        self.assertFalse(await self.js("document.querySelector('#overlay').classList.contains('hidden')"))
        await k.press("Control+9")
        await self.pg.wait_for_selector('#bottom .dock-tab.on:has-text("Git history")')
        self.assertTrue(await self.js("document.querySelector('#overlay').classList.contains('hidden')"))
        await k.press("Control+E")
        await self.pg.wait_for_selector(".popup.switcher")
        await k.press("Escape")
        await self.pg.wait_for_function("document.querySelector('#overlay').classList.contains('hidden')")

    # "панель find usages тоже не скрывается при переключении проекта... панели относятся к проекту": the bottom
    # panel shows the active project's results; switching back brings them back, the switcher (Ctrl+Tab 9) too
    async def test_panels_belong_to_their_project(self):
        r2 = self.tmp / "other"
        r2.mkdir()
        sh(r2, "git", "init", "-q", "-b", "main")
        sh(r2, "git", "config", "user.email", "t@t")
        sh(r2, "git", "config", "user.name", "Tess")
        (r2 / "O.java").write_text("class O {}\n")
        sh(r2, "git", "add", ".")
        sh(r2, "git", "commit", "-qm", "other first")
        pg = self.pg
        bottom = "(document.querySelector('#bottom')?.innerText || '')"
        # the history of `repo` in its bottom panel
        await pg.click("#left-body .row >> nth=0")
        await pg.keyboard.press("Control+Alt+H")
        await pg.wait_for_selector("#bottom .crow")
        self.assertIn("first", await self.js(bottom))
        # another project opens and becomes the active one: repo's history is not its panel
        await self.core.open_paths([str(r2)])
        await pg.wait_for_function("document.querySelector('.proj.on')?.textContent === 'other'")
        await pg.wait_for_function(f"!{bottom}.includes('Git history')")
        # its own history
        await pg.click("#left-body .row >> nth=0")
        await pg.keyboard.press("Control+Alt+H")
        await pg.wait_for_function(f"{bottom}.includes('other first')")
        # back to repo: repo's history again (not other's)
        await pg.click('.proj:has-text("repo")')
        await pg.wait_for_function(f"{bottom}.includes('Git history') && !{bottom}.includes('other first')")
        # the switcher's 9 brings the active project's history
        await pg.click('.proj:has-text("other")')
        await pg.wait_for_function(f"{bottom}.includes('other first')")
        await pg.keyboard.press("Shift+Escape")
        await pg.click('.proj:has-text("repo")')
        await pg.wait_for_timeout(300)
        await pg.click('.proj:has-text("other")')
        await pg.wait_for_timeout(300)
        self.assertNotIn("Git history", await self.js(bottom), "a panel closed in a project stays closed there")
        await pg.keyboard.down("Control")
        await pg.keyboard.press("Tab")
        await pg.keyboard.press("9")
        await pg.keyboard.up("Control")
        await pg.wait_for_function(f"{bottom}.includes('other first')")

    # "ctrl-цифра в редакторе - переход к закладке, ctrl-shift-цифра - установка": the digit in the gutter, it moves
    # with its line, Ctrl+digit goes there from another file, the same keys on the same line remove it
    async def test_bookmarks(self):
        pg = self.pg
        await self.open("src/A.java")
        await pg.keyboard.press("Control+G")
        await pg.keyboard.type("30")
        await pg.keyboard.press("Enter")
        await pg.keyboard.press("Control+Shift+5")
        await pg.wait_for_selector(".pane.on .cm-bm")
        self.assertEqual(await self.js("document.querySelector('.pane.on .cm-bm').textContent"), "5")
        marked = await self.js("(() => { const b = document.querySelector('.pane.on .cm-bm'); if (!b) return null; const y = b.getBoundingClientRect().y; return [...document.querySelectorAll('.pane.on .cm-line')].find(x => Math.abs(x.getBoundingClientRect().y - y) < 6)?.textContent; })()")
        await pg.keyboard.press("Control+Home")
        await pg.keyboard.type("inserted")
        await pg.keyboard.press("Escape")                         # not the completion's Enter
        await pg.keyboard.press("Enter")                          # the bookmark moves down with its line
        await self.open("src/B.java")
        await pg.keyboard.press("Control+5")
        await pg.wait_for_function("document.querySelector('.tab.on')?.textContent.includes('A.java')")
        await pg.wait_for_timeout(300)
        self.assertEqual(await self.js("(() => { const b = document.querySelector('.pane.on .cm-bm'); if (!b) return null; const y = b.getBoundingClientRect().y; return [...document.querySelectorAll('.pane.on .cm-line')].find(x => Math.abs(x.getBoundingClientRect().y - y) < 6)?.textContent; })()"), marked)   # still beside its line
        pos = await self.js("document.querySelector('#st-pos')?.textContent || ''")
        line_no = await self.js("(() => { const b = document.querySelector('.pane.on .cm-bm'); const y = b.getBoundingClientRect().y; return [...document.querySelectorAll('.pane.on .cm-gutter.cm-lineNumbers .cm-gutterElement')].find(x => Math.abs(x.getBoundingClientRect().y - y) < 6)?.textContent; })()")
        self.assertTrue(pos.startswith(f"{line_no}:"), (pos, line_no))     # the caret is on the bookmark's line
        await pg.keyboard.press("Control+Shift+5")                # again on the same line: removed
        await pg.wait_for_function("!document.querySelector('.pane.on .cm-bm')")

    # "блейм - правый клик ... справа от номеров строк - annotate with blame ... через меню их можно убрать"
    async def test_blame_from_the_gutter_menu(self):
        pg = self.pg
        await self.open("src/B.java")
        await pg.click(".pane.on .cm-vcs-gutter", button="right", position={"x": 3, "y": 10})
        await pg.click('.mi:has-text("Annotate with Git Blame")')
        await pg.wait_for_selector(".pane.on .cm-blame")
        texts = await self.js("[...document.querySelectorAll('.pane.on .cm-blame')].map(e => e.textContent)")
        self.assertTrue(any("Tess" in t for t in texts), texts)              # committed lines: date and author
        self.assertTrue(any("not committed" in t for t in texts), texts)     # B.java has a new line
        await pg.click(".pane.on .cm-blame-gutter", button="right", position={"x": 10, "y": 10})
        await pg.click('.mi:has-text("Close Annotations")')
        await pg.wait_for_function("!document.querySelector('.pane.on .cm-blame')")

    # "чат появился но пропало все остальное... скролл не показывался у редактора, правая панель должна сдвигать
    # редактор": a tall panel and a very long line never grow the window's grid - the menu and the status bar stay
    # on the screen, the editor (and its scrollbar) ends where the panels begin
    async def test_long_content_keeps_the_layout(self):
        pg = self.pg
        (self.repo / "src/Wide.java").write_text("class Wide { String s = \"" + "x" * 4000 + "\"; }\n" * 3)
        await self.open("src/Wide.java")
        await pg.keyboard.press("Control+Alt+H")                       # a panel, moved to the right, with tall content
        await pg.wait_for_selector("#bottom .crow")
        await pg.click('#bottom .tb:has-text("⋯")')
        await pg.click('.mi:has-text("Move to Right")')
        await pg.wait_for_selector("#right .crow")
        await self.js("""(() => { const d = document.createElement('div'); d.style.height = '6000px'; d.style.minHeight = '6000px';
            d.tabIndex = 0; document.querySelector('#right .log').appendChild(d); d.focus(); })()""")
        await pg.wait_for_timeout(200)
        vh = await self.js("innerHeight")
        box = lambda s: self.js(f"(() => {{ const b = document.querySelector('{s}').getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; }})()")
        self.assertEqual((await box("#menubar"))[1], 0)
        self.assertLessEqual((await box("#status"))[3], vh + 1)
        self.assertEqual(await self.js("document.scrollingElement.scrollTop + document.querySelector('#app').scrollTop"), 0)
        ed = await box(".pane.on .cm-scroller")
        self.assertLessEqual(ed[2], await self.js("innerWidth"))            # the editor's right edge (its scrollbar) is visible

    # "надо сделать переключатель бранчей... если бранч в ворктри, то гит не даст переключиться": one switcher -
    # a branch checks out here, a branch of another worktree opens that worktree as a project of this window
    async def test_branch_switcher_and_worktrees(self):
        pg = self.pg
        sh(self.repo, "git", "stash", "-q", "--include-untracked")          # a clean tree: checkout without asking
        sh(self.repo, "git", "branch", "feature")
        sh(self.repo, "git", "branch", "other")
        sh(self.repo, "git", "worktree", "add", "-q", str(self.tmp / "wt"), "other")
        await pg.click("#branch")
        await pg.wait_for_selector(".popup .row")
        rows = await self.js("[...document.querySelectorAll('.popup .row')].map(r => r.innerText)")
        self.assertIn("New branch", rows[0])
        self.assertIn("✓", rows[1])                                          # the current one first
        self.assertTrue(any("⧉" in r and "other" in r and "worktree" in r for r in rows), rows)
        await pg.keyboard.type("feature")
        await pg.keyboard.press("ArrowDown")
        await pg.keyboard.press("Enter")
        await pg.wait_for_function("document.querySelector('#branch').textContent.includes('feature')")
        await pg.keyboard.press("Control+Shift+Backquote")
        await pg.wait_for_selector(".popup .row")
        await pg.keyboard.type("other")
        await pg.keyboard.press("ArrowDown")
        await pg.keyboard.press("Enter")
        # "ворктри открывается как новый проект. не стоит - проект это проект, и ворктри - внутри него"
        await pg.wait_for_function("document.querySelector('#branch').textContent.includes('other')")
        self.assertIn("⧉ wt", await self.js("document.querySelector('#branch').textContent"))
        self.assertEqual(await self.js("[...document.querySelectorAll('.proj')].map(e => e.textContent)"), ["repo"])
        # and back: feature is held by the main checkout (switched to it above) - choosing it shows the main checkout again
        await pg.keyboard.press("Control+Shift+Backquote")
        await pg.wait_for_selector(".popup .row")
        await pg.keyboard.type("feature")
        await pg.wait_for_function("[...document.querySelectorAll('.popup .row')].some(r => r.innerText.includes('worktree repo'))")
        await pg.keyboard.press("ArrowDown")
        await pg.keyboard.press("Enter")
        await pg.wait_for_function("document.querySelector('#branch').textContent.trim() === '⎇ feature'")
        self.assertEqual(await self.js("document.querySelectorAll('.proj').length"), 1)

    # "хочу как в идее... вводишь заглавные буквы кэмел кейса - и они учитываются": RMana found cluste[rMana]gement
    async def test_camel_humps_in_go_to_file_and_structure(self):
        pg = self.pg
        for n in ("RaftManager", "RaftGroupManager", "ClusterManagementApi", "BaseItClusterManagementTest"):
            (self.repo / f"src/{n}.java").write_text(f"class {n} {{\n}}\n")
        await pg.keyboard.press("Control+Shift+N")
        await pg.wait_for_selector(".popup input")
        await pg.keyboard.type("RMana")
        await pg.wait_for_function("document.querySelectorAll('.popup .row').length > 0 && "
                                   "[...document.querySelectorAll('.popup .row')].every(r => !r.innerText.includes('Cluster'))")
        rows = await self.js("[...document.querySelectorAll('.popup .row .nm')].map(r => r.innerText)")
        self.assertEqual(rows, ["RaftManager.java", "RaftGroupManager.java"])
        marked = await self.js("[...document.querySelectorAll('.popup .row')][1].querySelectorAll('mark').length")
        self.assertEqual(marked, 2)                                   # R and Mana marked apart: R·aftGroup·Mana
        await pg.keyboard.press("Escape")

    # "find in files должен иметь маску файла которую он будет запоминать"
    async def test_find_in_files_file_mask(self):
        pg = self.pg
        await pg.keyboard.press("Control+Shift+F")
        await pg.wait_for_selector(".popup input.field")
        await pg.keyboard.type("new")
        await pg.click(".popup input.field")
        await pg.keyboard.type("*.txt")
        await pg.wait_for_function("document.querySelectorAll('.popup .row').length > 0 && "
                                   "[...document.querySelectorAll('.popup .row .ln')].every(e => e.textContent.startsWith('N.txt'))")
        await pg.keyboard.press("Escape")
        await asyncio.sleep(0.6)                                       # the mask is saved (debounced)
        await pg.reload()
        await pg.wait_for_selector("#projects .proj")
        await pg.keyboard.press("Control+Shift+F")
        await pg.wait_for_selector(".popup input.field")
        self.assertEqual(await self.js("document.querySelector('.popup input.field').value"), "*.txt")   # remembered

    # "выделять контролом или шифтом несколько коммитов в истории и посмотреть diff между ними" and "div коммита с
    # мейном ... с любым другим бранчом ... в контекстном меню коммита"
    async def test_history_several_commits_and_compare_with_a_branch(self):
        pg, r = self.pg, self.repo
        sh(r, "git", "stash", "-q", "--include-untracked")
        sh(r, "git", "switch", "-q", "-c", "feat")
        for n in ("f1", "f2", "f3"):
            (r / f"{n}.txt").write_text(n + "\n")
            sh(r, "git", "add", ".")
            sh(r, "git", "commit", "-qm", f"add {n}")
        await pg.keyboard.press("Control+Alt+H")
        await pg.wait_for_function("document.querySelectorAll('.commits .crow').length >= 4")
        files = "[...document.querySelectorAll('.log .files .row .nm')].map(e => e.textContent).sort().join(',')"
        await pg.wait_for_function(f"{files} === 'f3.txt'")
        rows = pg.locator(".commits .crow")
        await rows.nth(2).click(modifiers=["Shift"])                    # add f3, f2, f1: a range
        await pg.wait_for_function(f"{files} === 'f1.txt,f2.txt,f3.txt'")
        self.assertIn("3 commits", await self.js("document.querySelector('.log .range').textContent"))
        await pg.locator(".log .range input").uncheck()                # between them: f1's own change left out
        await pg.wait_for_function(f"{files} === 'f2.txt,f3.txt'")
        await rows.nth(1).click(modifiers=["Control"])                  # Ctrl: f2 out of the selection
        await pg.locator(".log .range input").check()
        await pg.wait_for_function(f"{files} === 'f1.txt,f2.txt,f3.txt'")   # f3 and f1: f1^ .. f3
        # a diff of the range opens with the base on the left
        await pg.locator(".log .files .row", has_text="f1.txt").dblclick()
        await pg.wait_for_function("[...document.querySelectorAll('#tabs .tab')].some(t => t.textContent.includes('f1.txt'))")
        # the commit's menu: compare with main
        await rows.nth(0).click(button="right")
        await pg.locator(".menu .mi", has_text="Changes since main").click()
        await pg.wait_for_function("document.querySelector('.log .range').textContent.includes('changes since main')")
        await pg.wait_for_function(f"{files} === 'f1.txt,f2.txt,f3.txt'")
        await rows.nth(1).click(button="right")
        await pg.locator(".menu .mi", has_text="Compare with main").click()
        await pg.wait_for_function("document.querySelector('.log .range').textContent.includes('main ↔')")
        await pg.wait_for_function(f"{files} === 'f1.txt,f2.txt'")
        # any branch: the picker
        await rows.nth(0).click(button="right")
        await pg.locator(".menu .mi", has_text="Compare with Branch").click()
        await pg.wait_for_selector(".popup .row")
        await pg.keyboard.type("main")
        await pg.keyboard.press("Enter")
        await pg.wait_for_function(f"{files} === 'f1.txt,f2.txt,f3.txt'")

    # "settings давай сделаем единым пунктом меню, а там будут разделы внутри"
    async def test_settings_one_dialog_with_sections(self):
        pg = self.pg
        await pg.keyboard.press("Control+Alt+S")
        await pg.wait_for_selector(".popup.settings .set-tab.sel")
        tabs = await self.js("[...document.querySelectorAll('.set-tab')].map(t => t.textContent)")
        self.assertEqual(tabs, ["Appearance", "Languages & Servers", "Secrets"])
        await pg.wait_for_selector(".set-body select[data-k=theme]")
        await pg.locator(".set-tab", has_text="Languages").click()
        await pg.wait_for_function("document.querySelector('.set-body').textContent.includes('nspace service')")  # no service here
        await pg.locator(".set-tab", has_text="Appearance").click()
        await pg.wait_for_selector(".set-body select[data-k=theme]")
        await pg.locator(".popup [data-a=ok]").click()
        # the File menu has one Settings item
        await pg.locator("#menubar >> text=File").first.click()
        items = await self.js("[...document.querySelectorAll('.menu .mi .nm')].map(e => e.textContent).filter(t => t.startsWith('Settings'))")
        self.assertEqual(items, ["Settings…"])

    # "При переключении проекта нижняя панель становится просто черной ... Давай будет просто скрытая"
    async def test_switch_project_hides_panels_it_does_not_have(self):
        pg = self.pg
        other = self.tmp / "other"
        other.mkdir()
        (other / "x.txt").write_text("x\n")
        await self.core.open_paths([str(other)])
        await pg.wait_for_function("document.querySelectorAll('.proj').length === 2")
        await pg.locator(".proj", has_text="repo").click()
        await pg.keyboard.press("Control+Alt+H")
        await pg.wait_for_selector("#bottom .commits .crow")
        state = ("(() => { const b = document.querySelector('#bottom'); const r = b.getBoundingClientRect();"
                 " return {hidden: b.classList.contains('hidden') || r.height < 2, h: r.height,"
                 " text: b.innerText.trim().slice(0, 40), split: !document.querySelector('#split-bottom').classList.contains('hidden'),"
                 " gap: document.querySelector('#status').getBoundingClientRect().top - document.querySelector('#editors').getBoundingClientRect().bottom,"
                 " bh: getComputedStyle(document.querySelector('#app')).getPropertyValue('--bottom-h')}; })()")
        await pg.locator(".proj", has_text="other").click()
        await pg.wait_for_timeout(500)
        st = await self.js(state)
        self.assertTrue(st["hidden"] and not st["split"] and st["gap"] < 12, st)
        await pg.locator(".proj", has_text="repo").click()
        await pg.wait_for_selector("#bottom .commits .crow")
        await pg.locator(".proj", has_text="other").click()
        await pg.wait_for_timeout(500)
        st = await self.js(state)
        self.assertTrue(st["hidden"] and not st["split"] and st["gap"] < 12, st)

    # "список последних вкладок должен быть свой у каждого проекта ... там все вперемешку"
    async def test_recent_files_are_the_projects_own(self):
        pg = self.pg
        other = self.tmp / "other"
        other.mkdir()
        (other / "Other.txt").write_text("o\n")
        await self.core.open_paths([str(other)])
        await self.core.open_tab(str(other / "Other.txt"))
        await self.core.open_tab(str(self.repo / "src/B.java"))
        await pg.wait_for_function("document.querySelectorAll('.proj').length === 2")
        await pg.locator(".proj", has_text="repo").click()
        names = "[...document.querySelectorAll('.popup .row .nm')].map(e => e.textContent)"
        await pg.keyboard.press("Control+E")
        await pg.wait_for_selector(".popup .row")
        self.assertNotIn("Other.txt", await self.js(names))
        self.assertIn("B.java", await self.js(names))
        await pg.keyboard.press("Escape")
        await pg.locator(".proj", has_text="other").click()
        await pg.wait_for_function("document.querySelector('.proj.on')?.textContent.includes('other')")
        await pg.keyboard.press("Control+E")
        await pg.wait_for_selector(".popup .row")
        self.assertEqual(await self.js(names), ["Other.txt"])

    # "слайдеры панелек очень тонкие ... прыгнет сам куда-то"
    async def test_splitter_grab_zone_and_no_jump(self):
        pg = self.pg
        await pg.keyboard.press("Control+Alt+H")
        await pg.wait_for_selector("#bottom .commits .crow")
        await pg.evaluate("document.getElementById('app').style.setProperty('--bottom-h', '34vh')")   # as a saved layout has it
        box = await pg.locator("#split-bottom").bounding_box()
        h0 = (await pg.locator("#bottom").bounding_box())["height"]
        y = box["y"] + box["height"] / 2 - 5                     # 5px above the 4px line: still the splitter
        x = box["x"] + 200
        self.assertEqual(await pg.evaluate(f"document.elementFromPoint({x}, {y}).id"), "split-bottom")
        await pg.mouse.move(x, y)
        await pg.mouse.down()
        await pg.mouse.move(x, y - 30, steps=3)
        await pg.mouse.up()
        h1 = (await pg.locator("#bottom").bounding_box())["height"]
        self.assertAlmostEqual(h1 - h0, 30, delta=3)


class WindowStateTest(unittest.TestCase):
    """"чтобы nspace запоминал состояние окна ... развернул на весь экран, он потом при запуске тоже разворачивался"."""

    def test_maximized_and_the_normal_place_are_kept(self):
        from types import SimpleNamespace as NS
        from nspace.ide.launch import WindowState
        tmp = Path(tempfile.mkdtemp())
        try:
            p = tmp / "window.json"
            w = WindowState(p)
            self.assertEqual(w.window_args(), {"width": 1500, "height": 950, "x": None, "y": None, "maximized": False})
            w.resized(1100, 720)
            w.moved(150, 120)
            time.sleep(0.7)
            w.moved(-8, -8)                     # what Windows does just before "maximized"
            w.resized(2576, 1408)
            w.maximized()
            w.minimized_()
            w.moved(-32000, -32000)
            w.restored()                        # back from the taskbar: still maximized
            w.save()
            a = WindowState(p).window_args([NS(x=0, y=0, width=2560, height=1440)])
            self.assertEqual(a, {"width": 1100, "height": 720, "x": 150, "y": 120, "maximized": True})
            # a place on a monitor that is gone: the system places the window
            self.assertEqual(WindowState(p).window_args([NS(x=3000, y=0, width=1920, height=1080)])["x"], None)
            w.restored()
            self.assertFalse(WindowState(p).window_args()["maximized"])
        finally:
            shutil.rmtree(tmp, True)
