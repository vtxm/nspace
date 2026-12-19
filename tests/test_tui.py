"""The terminal IDE has what the window has (but the keys a terminal does not deliver: docs/tui-keys.md): find and
replace, comments, bookmarks, git, projects, the switcher's panels, the agents' chat, tickets, the execution graph."""
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from nspace.ide.core import IdeCore

HAVE_TEXTUAL = importlib.util.find_spec("textual") is not None


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@unittest.skipUnless(HAVE_TEXTUAL, "needs textual")
class TuiParityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-tui-"))
        r = self.repo = self.tmp / "repo"
        (r / "src").mkdir(parents=True)
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "Tess")
        (r / "src/A.java").write_text("class A {\n    int x;\n    int y;\n}\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first")
        (r / "src/A.java").write_text("class A {\n    int x;\n    int y;\n    int z;\n}\n")
        self.core = IdeCore(self.tmp / "ide")

    async def asyncTearDown(self):
        shutil.rmtree(self.tmp, True)

    async def app(self):
        from nspace.ide.tui import IdeTui
        app = IdeTui(self.core, [str(self.repo)], connect=False)
        return app

    async def open(self, app, pilot, rel="src/A.java"):
        await self.core.open_tab(str(self.repo / rel))
        for _ in range(100):
            if app.active_editor() is not None:
                break
            await pilot.pause(0.02)
        return app.active_editor()

    async def test_find_replace_comment_bookmarks(self):
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            # find: the bar under the editor, the matches selected one after another
            await pilot.press("ctrl+f")
            await pilot.press(*"int")
            await pilot.pause(0.1)
            self.assertEqual(ta.selected_text, "int")
            first = ta.selection.start
            await pilot.press("enter")
            self.assertNotEqual(ta.selection.start, first)
            self.assertIn("2/3", str(app.query_one("#fb-info").render()))
            await pilot.press("escape")
            self.assertIs(app.focused, ta)
            # replace all: one edit
            await pilot.press("ctrl+r")
            await pilot.press("tab")
            await pilot.press(*"long")
            await pilot.press("alt+a")
            await pilot.pause(0.05)
            self.assertNotIn("int", ta.text)
            self.assertEqual(ta.text.count("long"), 3)
            await pilot.press("escape")
            # Ctrl+/: a line comment, again: off
            ta.move_cursor((1, 0))
            await pilot.press("ctrl+underscore")
            self.assertEqual(ta.document.get_line(1), "    // long x;")
            ta.move_cursor((1, 0))
            await pilot.press("ctrl+underscore")
            self.assertEqual(ta.document.get_line(1), "    long x;")
            # a bookmark on the caret's line, kept where the window keeps them
            ta.move_cursor((2, 0))
            app.action_bookmark()
            bm = self.core.state["settings"]["bookmarks"]
            store = next(iter(bm.values()))
            self.assertEqual(store["1"]["line"], 3)
            app.action_bookmark()
            self.assertEqual(store, {})

    async def test_switcher_opens_panels_and_recent_is_the_projects(self):
        other = self.tmp / "other"
        other.mkdir()
        (other / "O.txt").write_text("o\n")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.core.open_paths([str(other)])
            await self.core.open_tab(str(other / "O.txt"))
            await pilot.pause(0.1)
            pid = self.core.project_for(str(self.repo)).id
            await app._switch_project(pid)
            await self.open(app, pilot)
            await pilot.press("ctrl+e")
            await pilot.pause(0.2)
            from nspace.ide.tui import Switcher
            sw = app.screen
            self.assertIsInstance(sw, Switcher)
            self.assertNotIn("O.txt", [r["name"] for r in sw.rows])            # each project its own recent files
            await pilot.press("0")                                               # the Commit panel
            await pilot.pause(0.2)
            self.assertEqual(app.left_mode, "commit")

    async def test_git_compare_blame_and_branches(self):
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot)
            await app.action_compare_head()
            await pilot.pause(0.1)
            self.assertTrue(app.active.startswith("diff:work:"))
            await self.open(app, pilot)
            await app.action_blame()
            await pilot.pause(0.1)
            self.assertTrue(app.active.startswith("blame:"))
            shown = str(app.tabs[app.active].widget.query_one("Shown").render())
            self.assertIn("Tess", shown)
            self.assertIn("not committed", shown)                               # the new line
            sh(self.repo, "git", "branch", "feature")
            await app.action_branches()
            await pilot.pause(0.3)
            names = [r.get("name") for r in app.screen.rows]
            self.assertIn("feature", names)
            await pilot.press("escape")

    async def test_save_all_and_an_agents_ide_command(self):
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            ta.insert("// x\n", (0, 0))
            await pilot.pause(0.05)
            await app.action_save_all()
            self.assertTrue((self.repo / "src/A.java").read_text().startswith("// x\n"))
            r = await app.ide_command("ide.command", {"id": "no.such"})
            self.assertIn("error", r)
            r = await app.ide_command("ide.command", {"id": "exec.graph.show", "args": {"graph": {
                "root": "a", "nodes": [{"id": "a", "label": "A.run", "path": str(self.repo / "src/A.java"), "line": 1},
                                       {"id": "b", "label": "B.go", "path": str(self.repo / "src/A.java"), "line": 2}],
                "edges": [{"src": "a", "dst": "b", "kind": "call", "line": 1}]}}})
            self.assertEqual(r, {"shown": True})
            bt = app.query_one("#bottom-tree")
            self.assertIn("A.run", str(bt.root.children[0].label))
            self.assertIn("B.go", str(bt.root.children[0].children[0].label))

    async def test_the_agents_chat(self):
        calls = []

        async def rpc(plugin, method, args=None):
            calls.append((plugin, method, args))
            if method == "sessions":
                return {"sessions": [{"id": "s1", "title": "fix the race", "active": True, "last_seen": 0}]}
            if method == "chat":
                return {"messages": [{"role": "user", "text": "why?", "ts": 0}, {"role": "assistant", "text": "because", "ts": 0}],
                        "queued": [], "progress": {"working": False}, "delivery": "listen"}
            if method == "send":
                return {"id": 1}
            raise KeyError(method)
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            app.action_chat()
            await pilot.pause(0.3)
            log = str(app.screen.query_one("#ag-log").render())
            self.assertIn("because", log)
            await pilot.press(*"go on", "enter")
            await pilot.pause(0.2)
            self.assertIn(("agents", "send", {"id": "s1", "text": "go on"}), calls)
            await pilot.press("escape")


if __name__ == "__main__":
    unittest.main()
