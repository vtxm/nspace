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


class FakeService:
    """Just enough of the nspace service for the IDE's voice and typing features."""

    def __init__(self):
        from aiohttp import web
        self.calls: list[tuple[str, dict]] = []
        self.queues: list[asyncio.Queue] = []
        self.speaking = False
        self.query_delay = 0.0
        self.definitions: dict[str, tuple[str, int]] = {}     # name -> (path, line): what "definition" answers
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
            # second press: sent with where the user looks (0-based for the agent)
            v = await c.voice_toggle({"file": f, "line": 1, "col": 15})
            self.assertEqual(v["state"], "transcribing")
            body = dict(fake.calls)["/api/p/speech/listen/stop"]
            self.assertEqual((body["session"], body["frontend"]), ("s-mine", "fe1"))
            self.assertEqual({k: body["context"][k] for k in ("file", "line", "column", "word")},
                             {"file": "src/A.java", "line": 0, "column": 14, "word": "x"})
            fake.push("speech.transcribed", {"text": "explain this"})
            for _ in range(100):
                if c.voice["state"] == "idle":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(c.voice, {"state": "idle", "heard": "explain this"})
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

    @unittest.skipUnless(HAVE_PW, "needs playwright with chromium")
    def test_window_ready_fast(self):
        from playwright.sync_api import sync_playwright
        proc, url, _ = self._start(*[str(p) for p in self.projects], str(self.projects[0] / "README.md"))
        try:
            with sync_playwright() as p:
                b = p.chromium.launch()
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
            word = pg.locator(".cm-line", has_text="Bee bee").first
            box = await word.bounding_box()
            x, y = box["x"] + 12, box["y"] + box["height"] / 2       # on "Bee" (after 4 spaces of indent)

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
            await pg.mouse.move(x + 60, y)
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
            await pg.keyboard.press("Control+Tab")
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
