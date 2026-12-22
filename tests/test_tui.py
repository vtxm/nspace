"""The terminal IDE has what the window has (but the keys a terminal does not deliver: docs/tui-keys.md): find and
replace, comments, bookmarks, git, projects, the switcher's panels, the agents' chat, tickets, the execution graph."""
import importlib.util
import os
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

    async def test_a_tab_opened_after_one_closed_gets_its_own_widget(self):
        """Three files, the first closed, a fourth opened: its widget's id was the count of the tabs - the third's
        (DuplicateIds, the IDE's end)."""
        for n in "BCD":
            (self.repo / f"src/{n}.java").write_text(f"class {n} {{}}\n")
        app = await self.app()
        async with app.run_test(size=(120, 36)) as pilot:
            for n in "ABC":
                await self.open(app, pilot, f"src/{n}.java")
                await pilot.pause(0.1)
            await app.show_tab(str(self.repo / "src/A.java"))
            await app.action_close_tab()
            await pilot.pause(0.2)
            await self.core.open_tab(str(self.repo / "src/D.java"))
            await pilot.pause(0.5)
            self.assertTrue(app.is_running)
            self.assertIsNone(app._exception)
            ids = [w.id for w in app.query_one("#editors").children]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertTrue(app.active.endswith("D.java"))

    async def test_thousands_of_branches_show_the_newest_fifty_then_more(self):
        """"их там тысячи. Зачем юзеру они все?": the newest 50, then "… N more" (Enter: all, the picker stays); the
        filter looks through all of them."""
        refs = "".join(f"create refs/heads/b{i:03d} HEAD\n" for i in range(60))
        subprocess.run(["git", "update-ref", "--stdin"], cwd=self.repo, input=refs.encode(), check=True)
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.3)
            await app.action_branches()
            await pilot.pause(0.5)
            pk = app.screen
            self.assertEqual(type(pk).__name__, "Picker")
            self.assertEqual(len(pk.rows), 1 + 50 + 1)                       # new, 50, … more
            self.assertEqual((pk.rows[-1]["kind"], pk.rows[-1]["more"]), ("more", 11))   # 61 branches: main and 60
            from textual.widgets import OptionList
            pk.query_one(OptionList).highlighted = len(pk.rows) - 1
            await pilot.press("enter")
            await pilot.pause(0.5)
            self.assertIs(app.screen, pk)                                    # still open
            self.assertEqual(len(pk.rows), 1 + 61)
            self.assertFalse(any(r.get("kind") == "more" for r in pk.rows))
            await pilot.press(*"b059")
            await pilot.pause(0.5)
            self.assertEqual([r["name"] for r in pk.rows[1:]], ["b059"])

    async def test_the_menu_bar_before_the_projects_and_the_status_on_the_right(self):
        """"как без меню ты собираешься жить?": the window's menus on the top line, a separator, the projects; the
        microphone, the language and the cursor on the right of the status line, as in the window."""
        from textual.widgets import OptionList
        app = await self.app()
        async with app.run_test(size=(140, 36)) as pilot:
            await self.open(app, pilot)
            await pilot.pause(0.2)
            top = str(app.query_one("#top").render())
            self.assertTrue(top.lstrip().startswith("File  Edit  View  Navigate  Git  Tools  Help"), top)
            self.assertLess(top.index("│"), top.index("repo"))
            right = str(app.query_one("#status-right").render())
            self.assertTrue(right.rstrip().endswith("1:1"), right)
            self.assertIn("java", right.lower())
            self.assertGreater(app.query_one("#status-right").region.x, 70)       # on the right
            # Alt+F: File under its title; Right: Edit; Enter runs the item
            await pilot.press("alt+f")
            await pilot.pause(0.2)
            m = app.screen
            self.assertEqual(type(m).__name__, "MenuPopup")
            self.assertIn("Open File or Folder", str(m.query_one(OptionList).get_option_at_index(0).prompt))
            await pilot.press("right")
            await pilot.pause(0.3)
            m = app.screen
            self.assertEqual(str(m.query_one(OptionList).get_option_at_index(0).prompt).split()[0], "Undo")
            await pilot.press("escape")
            await pilot.pause(0.2)
            self.assertNotEqual(type(app.screen).__name__, "MenuPopup")
            # a click on Git, then Branches and Worktrees… (the second item): its picker
            await pilot.click("#top", offset=(app._menu_x["Git"] + 1, 0))
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "MenuPopup")
            await pilot.press("down", "enter")
            await pilot.pause(0.5)
            self.assertEqual(type(app.screen).__name__, "Picker")
            self.assertIn("Branches", app.screen.title_)

    async def test_a_file_mask_with_the_masks_used_before(self):
        """Ctrl+Shift+F and Ctrl+N: a file mask beside the query, as the window's; the masks used before in a list under
        it (Alt+Down), the field editable; Go to Class has its own."""
        from textual.widgets import Input, OptionList
        app = await self.app()
        sent = []

        async def code(p):
            sent.append(p)
            return {"rows": [], "source": "index"}
        self.core.code = code
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.2)
            for mask in ("*.txt", "*.java, !*Test*"):
                app.action_find_text()
                await pilot.pause(0.2)
                await pilot.press(*"int")
                app.screen.query_one("#mask", Input).value = mask
                await pilot.pause(0.3)
                self.assertEqual(sent[-1]["mask"], mask)
                await pilot.press("escape")
                await pilot.pause(0.2)
            app.action_find_text()
            await pilot.pause(0.2)
            pk = app.screen
            await pilot.press(*"int")
            self.assertEqual(pk.query_one("#mask", Input).value, "*.java, !*Test*")      # the last one stays
            pk.query_one("#mask", Input).focus()
            await pilot.press("alt+down")
            await pilot.pause(0.2)
            hl = pk.query_one("#mask-hist", OptionList)
            self.assertTrue(hl.has_class("open"))
            self.assertEqual([str(hl.get_option_at_index(i).prompt) for i in range(hl.option_count)], ["*.java, !*Test*", "*.txt"])
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIs(app.screen, pk)                                                 # a pick: the picker stays
            self.assertEqual(pk.query_one("#mask", Input).value, "*.txt")
            self.assertEqual(sent[-1]["mask"], "*.txt")
            await pilot.press("escape")
            await pilot.pause(0.2)
            # Go to Class: its own mask, sent with the query
            app.action_classes()
            await pilot.pause(0.2)
            self.assertEqual(app.screen.query_one("#mask", Input).value, "")
            app.screen.query_one("#mask", Input).value = "*.kt"
            await pilot.press(*"A")
            await pilot.pause(0.3)
            self.assertEqual((sent[-1]["kind"], sent[-1]["mask"]), ("classes", "*.kt"))

    async def test_the_agents_note_is_above_its_line_in_the_editor(self):
        """The agent's note (a walk's step): rows of its own above its line in the editor, wrapped to the width in
        sight, the line numbers stepping over them - as the window's; it was a toast in a corner."""
        long = "class A {\n    int x;\n    int y = " + " + ".join(["value"] * 60) + ";\n}\n"
        (self.repo / "src/A.java").write_text(long)
        app = await self.app()
        async with app.run_test(size=(100, 30)) as pilot:
            ta = await self.open(app, pilot)
            await pilot.pause(0.2)
            note = "Здесь y складывается из множества значений; раньше эта заметка уезжала за правый край экрана. " * 2
            await app._agent({"id": "t1", "command": "editor.show",
                              "args": {"file": str(self.repo / "src/A.java"), "line": 3, "message": note}})
            await pilot.pause(0.3)
            rows = ["".join(sg.text for sg in ta.render_line(y)) for y in range(ta.size.height)]
            at = next(i for i, r in enumerate(rows) if "Здесь y" in r)
            noted = [r for r in rows if "▌" in r]
            self.assertGreaterEqual(len(noted), 2)                                   # wrapped, not cut
            self.assertTrue(all(len(r.rstrip()) <= ta.size.width for r in noted))
            self.assertIn("2", rows[at - 1][:ta.gutter_width])                        # line 2 above it
            after = rows[at + len(noted)]
            self.assertIn("3", after[:ta.gutter_width])                               # its line under it
            self.assertIn("int y", after)
            self.assertFalse(app._notifications)                                      # no toast
            ta.scroll_to(x=60, animate=False)                                         # scrolled sideways: in sight
            await pilot.pause(0.2)
            self.assertIn("Здесь y", "".join(sg.text for sg in ta.render_line(at)))
            await app._agent({"id": "t2", "command": "editor.clear", "args": {}})
            await pilot.pause(0.2)
            self.assertFalse(any("▌" in "".join(sg.text for sg in ta.render_line(y)) for y in range(ta.size.height)))

    async def test_find_usages_tree_opens_in_two_steps_and_goes_on_a_double_click(self):
        """Find Usages: a click chooses; a double click / Enter opens a category down to the methods (or the classes),
        again - to the rows; on a row it goes to its place (a click went there and opened the groups)."""
        row = lambda n: {"path": "src/A.java", "abs_path": str(self.repo / "src/A.java"), "line": n, "col": 5, "text": f"use {n}"}  # noqa: E731
        groups = [{"category": "New instances", "count": 3, "files": [
            {"path": "src/A.java", "containers": [{"container": "A.run", "rows": [row(2), row(3)]},
                                                  {"container": "A", "rows": [row(4)]}]}]}]
        app = await self.app()
        gone = []

        async def code(kind):
            return {"groups": groups, "query": "A", "source": "refs"}, []
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot)
            app._code = code
            app._goto = lambda r: gone.append(r["line"])
            await app.action_usages()
            await pilot.pause(0.3)
            bt = app.query_one("#bottom-tree")
            cat = bt.root.children[0]
            f = cat.children[0]
            self.assertFalse(cat.is_expanded)                                   # closed, as the window's
            bt.focus()
            bt.move_cursor(cat)
            region = bt.region
            await pilot.click("#bottom-tree", offset=(8, 0))                    # a click: chosen, nothing opens
            await pilot.pause(0.2)
            self.assertFalse(cat.is_expanded)
            await pilot.double_click("#bottom-tree", offset=(8, 0))             # first: down to the methods
            await pilot.pause(0.2)
            self.assertTrue(cat.is_expanded and f.is_expanded)
            self.assertFalse(any(c.is_expanded for c in f.children))
            await pilot.press("enter")                                          # then: to the rows
            await pilot.pause(0.2)
            self.assertTrue(all(c.is_expanded for c in f.children))
            bt.move_cursor(f.children[0].children[1])                           # a row: Enter goes there
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertEqual(gone, [3])
            line = bt.cursor_line
            await pilot.click("#bottom-tree", offset=(12, line - int(bt.scroll_offset.y)))     # a click: no jump
            await pilot.pause(0.2)
            self.assertEqual(gone, [3])
            await pilot.double_click("#bottom-tree", offset=(12, line - int(bt.scroll_offset.y)))
            await pilot.pause(0.2)
            self.assertEqual(gone, [3, 3])
            bt.move_cursor(cat)
            await pilot.press("enter")                                          # all open: closed
            await pilot.pause(0.2)
            self.assertFalse(cat.is_expanded)
            self.assertTrue(region.height > 0)

    async def test_find_usages_scope_all_production_tests(self):
        """A quick filter over Find Usages, as the window's: All, Production, Tests (the service marks the test files);
        each with its count, the choice kept."""
        row = lambda n: {"path": "x", "line": n, "col": 1, "text": f"use {n}"}  # noqa: E731
        groups = [{"category": "Calls", "count": 3, "files": [
            {"path": "src/main/A.java", "test": False, "containers": [{"container": "A.run", "rows": [row(1), row(2)]}]},
            {"path": "src/test/ATest.java", "test": True, "containers": [{"container": "ATest.t", "rows": [row(3)]}]}]}]
        app = await self.app()

        async def code(kind):
            return {"groups": groups, "query": "run", "source": "refs"}, []
        async with app.run_test(size=(140, 40)) as pilot:
            app._code = code
            await app.action_usages()
            await pilot.pause(0.3)
            bar = lambda: str(app.query_one("#usages-scope").render())  # noqa: E731
            files = lambda: [str(f.label).split()[0] for g in app.query_one("#bottom-tree").root.children for f in g.children]  # noqa: E731
            self.assertIn("All 3", bar())
            self.assertIn("Production 2", bar())
            self.assertIn("Tests 1", bar())
            self.assertEqual(files(), ["A.java", "ATest.java"])
            app.action_usages_scope("test")
            await pilot.pause(0.2)
            self.assertEqual(files(), ["ATest.java"])
            self.assertEqual(self.core.state["settings"]["usages_scope"], "test")
            app.action_usages_scope("prod")
            await pilot.pause(0.2)
            self.assertEqual(files(), ["A.java"])
            self.assertTrue(app.query_one("#usages-scope").display)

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
            await pilot.press("ctrl+f", "tab")                             # Ctrl+R is the voice, as in the window: Tab
            self.assertEqual(app.focused.id, "fb-repl")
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

    async def test_recent_files_are_the_open_tabs_only(self):
        """Ctrl+E: a file whose tab was closed is not among the recent files any more."""
        (self.repo / "B.txt").write_text("b\n")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot, "B.txt")
            await self.open(app, pilot)
            await pilot.pause(0.1)
            from nspace.ide.tui import Switcher
            await pilot.press("ctrl+e")
            await pilot.pause(0.2)
            self.assertEqual(sorted(r["name"] for r in app.screen.rows), ["A.java", "B.txt"])
            await pilot.press("escape")
            await app.action_close_tab()                                        # A.java closes
            await pilot.pause(0.2)
            await pilot.press("ctrl+e")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, Switcher)
            self.assertEqual([r["name"] for r in app.screen.rows], ["B.txt"])
            await pilot.press("escape")
            # a diff's tab is a tab as any other: among them as last shown, Enter goes back to it
            (self.repo / "A.java").write_text("class A { int z; }\n")
            await app.open_diff("A.java")
            await pilot.pause(0.2)
            await app.show_tab(str(self.repo / "B.txt"))
            await pilot.press("ctrl+e")
            await pilot.pause(0.2)
            self.assertEqual([r["name"] for r in app.screen.rows], ["B.txt", "A.java (diff)"])
            await pilot.press("enter")                                          # the second: the one before
            await pilot.pause(0.2)
            self.assertEqual(app.active, "diff:work:A.java")

    async def test_markdown_preview_beside_the_editor_scrolled_together(self):
        """Ctrl+P on a .md file: the rendered text beside the editor; the editor wraps Markdown; scrolling one scrolls
        the other to the same place of the source; an edit is drawn again; Ctrl+P closes it."""
        r = self.repo
        parts = []
        for k in range(1, 41):
            parts.append(f"## Section {k}\n\n" + " ".join(["word"] * 60) + f" end{k}\n\n- item a{k}\n- item b{k}\n")
        (r / "README.md").write_text("\n".join(parts))
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot, "README.md")
            ta = app.active_editor()
            self.assertTrue(ta.soft_wrap)                                        # Markdown: wrapped
            from nspace.ide.tui_md import MdPreview
            pv = app.query_one("#md-preview", MdPreview)
            self.assertTrue(pv.has_class("hidden"))
            await pilot.press("ctrl+p")
            await pilot.pause(0.5)
            self.assertFalse(pv.has_class("hidden"))
            from textual.widgets import Markdown
            heads = [b for b in pv.query_one(Markdown).children if type(b).__name__.startswith("MarkdownH")]
            self.assertEqual(len(heads), 40)

            def top_block_line():
                y0 = pv.region.y + pv.gutter.top
                b = next(b for b in pv.query_one(Markdown).children if b.region.y + b.region.height > y0)
                return b.source_range[0]

            def editor_line():
                return ta.wrapped_document.offset_to_location((0, int(ta.scroll_y)))[0]
            # the editor scrolled: the preview shows the same part of the source
            line = next(i for i, x in enumerate(ta.text.split("\n")) if x == "## Section 20")
            ta.scroll_to(y=ta.wrapped_document.location_to_offset((line, 0)).y, animate=False)
            await pilot.pause(0.4)
            self.assertLessEqual(abs(top_block_line() - line), 3, (top_block_line(), line))
            # the preview scrolled: the editor follows
            await pilot.pause(0.3)
            target = next(b for b in heads if "Section 30" in str(b.source_range) or b.source_range[0] > 0 and
                          ta.text.split("\n")[b.source_range[0]] == "## Section 30")
            pv.scroll_to(y=pv.scroll_y + target.region.y - (pv.region.y + pv.gutter.top), animate=False)
            await pilot.pause(0.4)
            self.assertLessEqual(abs(editor_line() - target.source_range[0]), 3, (editor_line(), target.source_range))
            # an edit: drawn again
            ta.insert("# New top\n\n", (0, 0))
            await pilot.pause(2)
            self.assertEqual(pv.query_one(Markdown).children[0].source_range[0], 0)
            self.assertIn("New top", str(pv.query_one(Markdown).children[0].render()) + pv.query_one(Markdown).source)
            await pilot.press("ctrl+p")
            await pilot.pause(0.2)
            self.assertTrue(pv.has_class("hidden"))

    async def test_git_history_is_the_bottom_panel_as_in_the_window(self):
        """"история гит в текстовом интерфейсе показывается окошком, а не нижней панелью": commits and their files in
        the bottom panel; Shift+Down picks two commits, the files are those changed across both; Enter on a file: the
        diff of the range."""
        r = self.repo
        (r / "src/B.java").write_text("class B {}\n")
        sh(r, "git", "add", "src/B.java")
        sh(r, "git", "commit", "-qm", "add B")
        (r / "src/A.java").write_text("class A { int a; }\n")
        sh(r, "git", "commit", "-qam", "change A")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot, "src/A.java")
            app.action_git_history()                                          # the project's (Ctrl+Q, H)
            await pilot.pause(0.5)
            from nspace.ide.tui_history import HistoryView
            hv = app.query_one(HistoryView)
            self.assertFalse(app.query_one("#bottom").has_class("hidden"))
            self.assertIs(app.screen, app.screen_stack[0])                     # no window over the IDE
            self.assertIs(app.focused, app.query_one("#hv-commits"))
            self.assertEqual([c["subject"] for c in hv.rows][:2], ["change A", "add B"])
            files = app.query_one("#hv-files")
            def leaves():
                out, todo = [], list(files.root.children)
                while todo:
                    n = todo.pop()
                    todo += list(n.children)
                    if isinstance(n.data, dict):
                        out.append(n.data["rel"])
                return sorted(out)
            self.assertEqual(leaves(), ["src/A.java"])
            await pilot.press("shift+down")
            await pilot.pause(0.4)
            self.assertEqual(len(hv.picked), 2)
            self.assertEqual(leaves(), ["src/A.java", "src/B.java"])
            self.assertIn("2 commits", str(app.query_one("#hv-range").render()))
            await pilot.press("tab")
            self.assertIs(app.focused, files)
            node = next(n for n in files._tree_nodes.values() if isinstance(n.data, dict) and n.data["rel"] == "src/B.java")
            files.move_cursor(node)
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertTrue(app.active.startswith("diff:") and ".." in app.active and app.active.endswith("src/B.java"), app.active)
            # the history of one file: the same panel, the file's commits only
            app.action_file_history(str(r / "src/B.java"))
            await pilot.pause(0.5)
            self.assertEqual([c["subject"] for c in app.query_one(HistoryView).rows], ["add B"])
            # Ctrl+F in the panel: its search line, not the editor's find bar; Esc hides it and drops the filter
            app.action_git_history()
            await pilot.pause(0.5)
            hv = app.query_one(HistoryView)
            q = app.query_one("#hv-q")
            self.assertFalse(q.display)
            await pilot.press("ctrl+f")
            await pilot.pause(0.1)
            self.assertTrue(q.display)
            self.assertIs(app.focused, q)
            await pilot.press(*"add")
            await pilot.pause(0.5)
            self.assertEqual([c["subject"] for c in hv.rows], ["add B"])
            await pilot.press("escape")
            await pilot.pause(0.5)
            self.assertFalse(q.display)
            self.assertEqual(len(hv.rows), 3)
            self.assertIs(app.focused, app.query_one("#hv-commits"))
            # two commits, O: without the oldest one's own changes - only what changed after it
            await pilot.press("shift+down")
            await pilot.pause(0.4)
            await pilot.press("o")
            await pilot.pause(0.4)
            self.assertEqual(leaves(), ["src/A.java"])
            # the commit's menu: Compare with main, the files of the difference
            app.query_one("#hv-commits").highlighted = 2                    # "first"
            await pilot.pause(0.3)
            await pilot.press("shift+f10")
            await pilot.pause(0.5)
            await pilot.press("enter")                                      # Compare with main
            await pilot.pause(0.5)
            self.assertIn("main ↔", str(app.query_one("#hv-range").render()))
            self.assertEqual(leaves(), ["src/A.java", "src/B.java"])
            # the Terminal tab beside it: made and shown, the IDE stays ("приложение упадет")
            app.show_panel("terminal")
            await pilot.pause(0.5)
            self.assertEqual(app._area_cur().get("bottom"), "terminal")
            # another project, Ctrl+Q, H again: the panel loads that project's history ("и все вывалилось")
            other = self.tmp / "other"
            other.mkdir()
            sh(other, "git", "init", "-q", "-b", "main")
            sh(other, "git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "other's")
            await app._open_project(str(other))
            await pilot.pause(0.2)
            app.action_git_history()
            await pilot.pause(0.5)
            self.assertEqual([c["subject"] for c in app.query_one(HistoryView).rows], ["other's"])
            self.assertEqual(len(app.query(HistoryView)), 1)
            # the diff opened from the first project's history stays with that project ("остается в наборе вкладок
            # для другого проекта"): not among this one's tabs, not in front
            self.assertFalse(any(k.startswith("diff:") for k in app._tab_paths), app._tab_paths)
            self.assertFalse((app.active or "").startswith("diff:"))
            first = next(k for k, p in app.core.projects.items() if p.root.replace("\\", "/").rstrip("/").endswith("/repo"))
            await app._switch_project(first)
            await pilot.pause(0.2)
            self.assertTrue(any(k.startswith("diff:") for k in app._tab_paths), app._tab_paths)
            # "при попытке открыть визуализацию в терминале терминал вываливается": a command's own argument named id
            api = app.plugins.loaded["agents"].api
            got = {}
            api.commands.register("t.args", title="t", run=lambda **a: got.update(a))
            await api.commands.run("t.args", id="v1", step=2)
            self.assertEqual(got, {"id": "v1", "step": 2})

    async def test_commit_view_selects_several_rolls_back_and_commits(self):
        r = self.repo
        (r / "src/B.java").write_text("class B {}\n")
        sh(r, "git", "add", "src/B.java")
        sh(r, "git", "commit", "-qm", "b")
        (r / "src/B.java").write_text("class B { int b; }\n")
        (r / "src/N.java").write_text("class N {}\n")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot, "src/B.java")
            await pilot.press("ctrl+k")
            await pilot.pause(0.3)
            tree = app.query_one("#tree")
            self.assertEqual(app.left_mode, "commit")
            self.assertFalse(app.query_one("#commit-box").has_class("hidden"))
            self.assertIs(app.focused, app.query_one("#commit-msg"))       # Ctrl+K: the message
            self.assertEqual(app.picked_files(), [])                        # nothing selected until the user does
            await pilot.press("escape")                                     # Esc: the files
            rows = {n.data["rel"]: n for n in app._commit_nodes()}
            self.assertEqual(set(rows), {"src", "src/A.java", "src/B.java", "src/N.java"})
            # a click picks one row; Shift+Down makes a range
            tree.move_cursor(rows["src/A.java"])
            await pilot.pause(0.1)
            self.assertEqual(app.picked_files(), ["src/A.java"])
            await pilot.press("shift+down")
            await pilot.pause(0.1)
            self.assertEqual(app.picked_files(), ["src/A.java", "src/B.java"])
            self.assertIn("3 changed, 0 staged, 2 selected", str(app.query_one("#commit-count").render()))
            # Ctrl+click adds one more, then takes it away
            app.commit_click(type("E", (), {"ctrl": True, "shift": False, "screen_x": 1, "screen_y": 9})())
            await app.commit_selected(rows["src/N.java"])
            self.assertEqual(app.picked_files(), ["src/A.java", "src/B.java", "src/N.java"])
            app.commit_click(type("E", (), {"ctrl": True, "shift": False, "screen_x": 1, "screen_y": 9})())
            await app.commit_selected(rows["src/N.java"])
            self.assertEqual(app.picked_files(), ["src/A.java", "src/B.java"])
            # a click with no diff shown only picks; with a diff of the working tree shown, it shows that file's
            ys = iter(range(20, 40))                                     # each its own place: no double click
            plain = lambda: type("E", (), {"ctrl": False, "shift": False, "screen_x": 1, "screen_y": next(ys)})()  # noqa: E731
            active = app.active
            app.commit_click(plain())
            await app.commit_selected(rows["src/B.java"])
            self.assertEqual(app.active, active)
            await app.commit_open_diff("src/A.java")
            self.assertEqual(app.active, "diff:work:src/A.java")
            app.commit_click(plain())
            await app.commit_selected(rows["src/B.java"])
            await pilot.pause(0.1)
            self.assertEqual(app.active, "diff:work:src/B.java")
            self.assertIs(app.focused, tree)                               # the next click, the arrows: still here
            app.commit_click(plain())
            await app.commit_selected(rows["src/A.java"])
            app.commit_click(type("E", (), {"ctrl": True, "shift": False, "screen_x": 1, "screen_y": next(ys)})())
            await app.commit_selected(rows["src/B.java"])
            self.assertEqual(app.picked_files(), ["src/A.java", "src/B.java"])
            # Rollback selected: a window lists the files; Rollback puts them back to HEAD, the editor too
            await pilot.click("#commit-rollback")
            await pilot.pause(0.2)
            from nspace.ide.tui_commit import RollbackWindow
            self.assertIsInstance(app.screen, RollbackWindow)
            self.assertEqual(app.screen.files, ["src/A.java", "src/B.java"])
            await pilot.press("escape")                                   # Cancel: nothing changes
            await pilot.pause(0.1)
            self.assertIn("int z", (r / "src/A.java").read_text())
            await pilot.press("ctrl+alt+z")
            await pilot.pause(0.2)
            await pilot.click("#rb-yes")
            await pilot.pause(0.5)
            self.assertNotIn("int z", (r / "src/A.java").read_text())
            self.assertEqual((r / "src/B.java").read_text().replace("\r", ""), "class B {}\n")
            self.assertEqual(app.tabs[str(r / "src/B.java")].widget.text.replace("\r", ""), "class B {}\n")
            self.assertEqual({n.data["rel"] for n in app._commit_nodes()}, {"src", "src/N.java"})
            # a new file (red) selected: the button adds it to git
            app.commit_click(type("E", (), {"ctrl": False, "shift": False, "screen_x": 2, "screen_y": 3})())
            await app.commit_selected(next(n for n in app._commit_nodes() if n.data["rel"] == "src/N.java"))
            self.assertEqual(str(app.query_one("#commit-rollback").label), "Add selected")
            await pilot.click("#commit-rollback")
            await pilot.pause(0.3)
            self.assertIn("src/N.java", app.commit_state()["staged"])
            # the message under the tree and Commit
            tree.focus()
            await pilot.press("c")                                        # from the files: to the message
            await pilot.press(*"add N")
            await pilot.click("#commit-go")
            await pilot.pause(0.5)
            out = subprocess.run(["git", "log", "-1", "--format=%s", "--name-only"], cwd=r, capture_output=True, text=True).stdout
            self.assertIn("add N", out)
            self.assertIn("src/N.java", out)
            self.assertEqual(app.query_one("#commit-msg").text, "")
            await pilot.press("ctrl+e", "1")                              # the project tree: no commit box
            await pilot.pause(0.3)
            self.assertTrue(app.query_one("#commit-box").has_class("hidden"))

    async def test_every_text_reads_on_its_background_in_every_theme(self):
        """As themecheck does for the window: every cell drawn (code under the selection and the current line, the
        bars, the Commit view, the agent's chat) has its minimum contrast, in every theme the IDE offers."""
        from textual.widgets.text_area import Selection
        from nspace.ide.tui_theme import THEMES, low
        (self.repo / "src/A.java").write_text("package a;\n// The lease is expired.\nclass A {\n    /** doc */\n"
            "    static final int N = 42;\n    void run() {\n        if (x < y) {\n            // a comment in the selection\n"
            "            String s = \"text\";\n            continue;\n        }\n    }\n}\n")
        for st, name in (("untracked", "N.java"), ("added", "D.java")):     # every git status in the Commit view
            (self.repo / "src" / name).write_text("class X {}\n")
        sh(self.repo, "git", "add", "src/D.java")

        async def rpc(plugin, method, args=None):
            if method == "sessions":
                return {"sessions": [{"id": "s1", "title": "work", "active": True, "last_seen": 0}]}
            if method == "chat":
                return {"messages": [{"role": "user", "text": "show the lease", "ts": 0},
                                     {"role": "assistant", "text": "Here: `lease` is **checked** first.", "ts": 0},
                                     {"role": "tool", "text": "Read  A.java", "ts": 0}], "queued": [], "progress": {}, "delivery": "listen"}
            return {}
        self.core.plugin_rpc = rpc
        bad = []
        for theme in THEMES:
            app = await self.app()
            async with app.run_test(size=(140, 36)) as pilot:
                app.theme = theme
                ta = await self.open(app, pilot)
                ta.selection = Selection((6, 0), (9, 0))
                await pilot.pause(0.2)
                bad += [(theme, "editor", *x) for x in low(app.screen._compositor.render_strips())]
                await pilot.press("ctrl+k")
                await pilot.pause(0.4)
                bad += [(theme, "commit", *x) for x in low(app.screen._compositor.render_strips())]
                await pilot.press("ctrl+e", "4")
                await pilot.pause(0.5)
                bad += [(theme, "chat", *x) for x in low(app.screen._compositor.render_strips())]
        self.maxDiff = None
        self.assertEqual(bad, [])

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

    async def test_an_inline_note_far_down_a_long_file_sits_in_its_gap(self):
        """The note under line 143 of a long file: in the blank rows the editor leaves under that line, the next line
        right under the note - not shifted down over 144, 145, 146."""
        import types
        lines = [f"    int v{i} = {i};" + (" // a long comment that wraps" * 6 if i % 17 == 0 else "") for i in range(1, 301)]
        (self.repo / "src/L.java").write_text("\n".join(lines) + "\n")

        async def notes(pid):
            return {"code": [], "review": [], "branch": "main", "root": str(self.repo)}
        self.core.notes = notes
        self.core.service = types.SimpleNamespace(connected=True, status=lambda: {"state": "connected"},
                                                  open_workspace=lambda root: None)
        app = await self.app()
        async with app.run_test(size=(150, 45)) as pilot:
            ta = await self.open(app, pilot, "src/L.java")
            ta.move_cursor((142, 0))
            await pilot.pause(0.2)
            await pilot.press("ctrl+q", "w")
            await pilot.pause(0.5)
            from nspace.ide.tui_notes import NoteBox
            box = app.query_one("#note-inline", NoteBox)
            sy = int(ta.scroll_offset.y)
            row, h = ta.gap
            self.assertEqual(h, box.outer_size.height)
            self.assertEqual(box.region.y, ta.region.y + row + 1 - sy)
            under = "".join(seg.text for seg in ta.render_line(box.region.bottom - ta.region.y))
            self.assertIn("v144 ", under)
            over = "".join(seg.text for seg in ta.render_line(box.region.y - 1 - ta.region.y))
            self.assertIn("v143 ", over)

    async def test_code_notes_in_the_editor_a_diff_and_the_panel(self):
        """Ctrl+Q, W: a note on the caret's line (a draft: it waits); its mark left of the line, a click on it opens it;
        the CodeNotes panel (Ctrl+E, 5) shows it in Pending; a diff's cursor row takes a note too. The service: a fake."""
        import types
        store = {"code": [], "review": []}
        calls = []

        async def notes(pid):
            return {"code": [dict(t) for t in store["code"]], "review": [dict(t) for t in store["review"]],
                    "branch": "main", "root": str(self.repo)}

        async def note_new(pid, path, line, end_line, text, selection=None, rev=None, side=None, kind="code",
                           review_of=None):
            calls.append(("new", os.path.basename(path), line, end_line, side) + ((review_of,) if review_of else ()))
            t = {"id": f"t{len(store['code'])}", "kind": "code", "status": "open", "pending": 1, "sent": 0,
                 "anchor": {"file": os.path.relpath(path, self.repo).replace("\\", "/"), "path": path,
                            "start": {"line": line - 1}, "end": {"line": (end_line or line) - 1}, "side": side},
                 "messages": [{"id": 1, "role": "user", "text": text, "draft": True}]}
            store["code"].append(t)
            return t
        voice = []

        async def note_voice_start():
            voice.append("start")

        async def note_voice_stop(tid, place, pid):
            voice.append(("stop", tid, place and (place["line"], place["kind"])))

        async def voice_cancel():
            voice.append("cancel")
        self.core.notes, self.core.note_new = notes, note_new
        self.core.note_voice_start, self.core.note_voice_stop, self.core.voice_cancel = note_voice_start, note_voice_stop, voice_cancel
        self.core.service = types.SimpleNamespace(connected=True, status=lambda: {"state": "connected"},
                                                  open_workspace=lambda root: None)
        app = await self.app()
        async with app.run_test(size=(150, 45)) as pilot:
            ta = await self.open(app, pilot)
            ta.move_cursor((2, 0))
            await pilot.press("ctrl+q", "w")
            await pilot.pause(0.3)
            from nspace.ide.tui_notes import DiffView, NoteBox, NoteScreen, NotesView
            box = app.query_one("#note-inline", NoteBox)                   # under the line, not over the code
            self.assertNotIsInstance(app.screen, NoteScreen)
            box.query_one("#nw-new").text = "Why y? A long line of text that should wrap in the field and not run off its right edge at all, it goes on"
            await pilot.pause(0.3)
            # the lines break: 1-3 above the note, 4 right under it - none covered
            sy = int(ta.scroll_offset.y)
            self.assertEqual(box.region.y, ta.region.y + 3 - sy)
            self.assertEqual(ta.gap, (2, box.outer_size.height))
            self.assertIn("int y", "".join(seg.text for seg in ta.render_line(2 - sy)))
            self.assertIn("int z", "".join(seg.text for seg in ta.render_line(3 - sy + box.outer_size.height)))
            await pilot.press("ctrl+s")
            for _ in range(40):
                if store["code"] and app.notes_data["code"]:
                    break
                await pilot.pause(0.05)
            self.assertEqual(calls, [("new", "A.java", 3, 3, None)])
            await pilot.pause(0.2)
            self.assertFalse(app.query("#note-inline"))                     # added: the note goes away
            self.assertIsNone(ta.gap)
            # Ctrl+R in the note's field: said aloud; Esc drops the recording; Ctrl+R twice: it goes, the note closes
            await pilot.press("ctrl+q", "w")
            await pilot.pause(0.3)
            await pilot.press("ctrl+r")
            await pilot.pause(0.1)
            await pilot.press("escape")
            await pilot.pause(0.1)
            self.assertTrue(app.query("#note-inline"))                      # the recording went, the note stayed
            ta.focus()                                  # the focus out of the note, it still shown: into the note
            await pilot.pause(0.1)
            await pilot.press("ctrl+r")
            await pilot.pause(0.1)
            await pilot.press("ctrl+r")
            await pilot.pause(0.2)
            self.assertEqual(voice, ["start", "cancel", "start", ("stop", None, (3, "code"))])
            self.assertFalse(app.query("#note-inline"))
            self.assertEqual(ta.note_marks, {2: "draft"})                         # the mark on line 3
            await pilot.pause(0.1)
            self.assertIn("●", "".join(seg.text for seg in ta.render_line(2 - ta.scroll_offset.y)))
            self.assertNotIn("●", "".join(seg.text for seg in ta.render_line(1 - ta.scroll_offset.y)))
            await pilot.press("ctrl+e")
            await pilot.pause(0.3)
            await pilot.press("5")
            await pilot.pause(0.5)
            v = app._right_panels().get("code.notes")
            self.assertIsInstance(v, NotesView)
            self.assertEqual((v.tab, [t["id"] for t in v.rows]), ("pending", ["t0"]))
            self.assertEqual(v.ns_context()["selected_note"], "t0")
            # what waits is sent from any tab, the button saying what goes where; the user stays on their tab
            sent = []

            async def notes_send(pid, kind="code"):
                sent.append(kind)
                return {"sent": 1, "session": "s"}
            self.core.notes_send = notes_send
            v.set_tab("notes")
            await pilot.pause(0.1)
            b = v.query_one("#cn-send-code")
            self.assertTrue(v.query_one("#cn-bottom").display and b.display)
            self.assertEqual(str(b.label), "Send code notes (1) → agent")
            self.assertFalse(v.query_one("#cn-send-review").display)            # no review answers wait
            await pilot.click(b)
            await pilot.pause(0.3)
            self.assertEqual((sent, v.tab), (["code"], "notes"))
            v.set_tab("pending")
            await pilot.pause(0.1)
            v.query_one("#cn-list").focus()
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, NoteScreen)
            self.assertIn("Why y?", app.screen.query_one("#nw-msgs").get_option_at_index(0).prompt.renderables[1].plain)
            from nspace.ide.tui_notes import md_lines                       # a sent note's text: markdown
            out = [x.plain for x in md_lines(app.console, "**Bold** and `code`\n\n- one\n- two", 40)]
            self.assertEqual(out[0].strip(), "Bold and code")
            self.assertIn("one", out[2])
            # the note's own keys win over the IDE's while it is open: Ctrl+E edits the message not sent
            box = app.screen.query_one(NoteBox)
            self.assertEqual(str(box.query_one("#nw-add").label), "Add answer (Ctrl+S)")
            await pilot.press("ctrl+e")
            await pilot.pause(0.1)
            self.assertEqual(box.editing, 1)
            self.assertIsInstance(app.screen, NoteScreen)                   # not the Recent files list
            await pilot.press("escape")                                     # the edit goes, the note stays
            await pilot.pause(0.1)
            self.assertIsNone(box.editing)
            await pilot.press("escape")
            await pilot.pause(0.1)
            self.assertNotIsInstance(app.screen, NoteScreen)
            lst = v.query_one("#cn-list")                                   # the ✕ at the right of the row asks first
            await pilot.click(lst, offset=(lst.scrollable_content_region.width - 1, 0))
            await pilot.pause(0.2)
            from nspace.ide.tui import Confirm
            self.assertIsInstance(app.screen, Confirm)
            await pilot.press("escape")
            await pilot.pause(0.1)
            # a sent note: its number, severity and status; A - only the active ones; S - its status from a list
            set_ = []

            async def note_status(tid, st):
                set_.append((tid, st))
                store["code"][0]["status"] = st
            self.core.note_status = note_status
            store["code"][0].update(pending=0, sent=1, number=4, severity="blocker", status="fixed")
            store["code"][0]["messages"][0]["draft"] = False
            await app.notes_load()
            v.set_tab("notes")
            await pilot.pause(0.1)
            row = v.query_one("#cn-list").get_option_at_index(0).prompt.plain
            self.assertIn("#4 [Blocker] [Fixed]", row)
            self.assertEqual(ta.note_marks, {2: "resolved"})                      # settled: the grey mark
            await pilot.press("a")
            await pilot.pause(0.1)
            self.assertEqual((v.active, v.rows), (True, []))                       # fixed: not active
            await pilot.press("a")
            await pilot.pause(0.1)
            await pilot.press("s")
            await pilot.pause(0.3)
            from nspace.ide.tui import Picker
            self.assertIsInstance(app.screen, Picker)
            await pilot.press(*"withdr", "enter")
            for _ in range(40):
                if set_:
                    break
                await pilot.pause(0.05)
            self.assertEqual(set_, [("t0", "withdrawn")])
            # "добавил в тред - оно ускочило вверх": a change does not switch the tab nor move the chosen note
            other = {**store["code"][0], "id": "tx", "number": 9, "messages": [dict(store["code"][0]["messages"][0])]}
            store["code"].insert(0, other)
            await app.notes_load()
            await pilot.pause(0.1)
            v.query_one("#cn-list").highlighted = 1
            sel = v.current()["id"]
            v.picked = False
            store["code"].reverse()                                     # the order of the rows changed
            store["code"][0].update(pending=1)                         # and something waits to be sent now
            await app.notes_load()
            await pilot.pause(0.1)
            self.assertEqual((v.tab, v.current()["id"]), ("notes", sel))
            store["code"][:] = [t for t in store["code"] if t["id"] != "tx"]
            # "для review notes нажимаю кнопочку, завожу code note": D on a review note - a new code note about it, at
            # its place, the comment shown; added, it is linked
            store["review"].append({"id": "r1", "kind": "review", "number": 2, "status": "new", "pending": 0, "sent": 1,
                                    "anchor": {"file": "src/A.java", "path": str(self.repo / "src/A.java"),
                                               "start": {"line": 1}, "end": {"line": 1}},
                                    "messages": [{"id": 1, "role": "reviewer", "author": "rev", "text": "y must be final"}]})
            await app.notes_load()
            v.set_tab("review")
            await pilot.pause(0.1)
            v.query_one("#cn-list").focus()
            await pilot.press("d")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, NoteScreen)
            box = app.screen.query_one(NoteBox)
            self.assertEqual(box.place["review_of"], "r1")
            self.assertIn("New code note about a review comment", str(box.query_one("#nw-head").render()))
            self.assertIn("rev: y must be final", str(box.query_one("#nw-code").render()))
            box.query_one("#nw-new").text = "is he right?"
            await pilot.press("ctrl+s")
            for _ in range(40):
                if calls[-1][-1] == "r1":
                    break
                await pilot.pause(0.05)
            self.assertEqual(calls[-1], ("new", "A.java", 2, 2, None, "r1"))
            note = store["code"][-1]
            note["review_of"], note["review_number"] = "r1", 2
            store["review"][0]["code_notes"] = [note["id"]]
            await app.notes_load()
            await pilot.pause(0.3)
            if isinstance(app.screen, NoteScreen):
                app.screen.dismiss(None)
                await pilot.pause(0.1)
            v.set_tab("review")
            await pilot.pause(0.1)
            self.assertIn("✎1", v.query_one("#cn-list").get_option_at_index(0).prompt.plain)
            v.query_one("#cn-list").focus()
            await pilot.press("d")                                      # again: its code note, not a new one
            await pilot.pause(0.3)
            self.assertEqual(app.screen.query_one(NoteBox).thread_id, note["id"])
            self.assertIn("↳ review #2", str(app.screen.query_one("#nw-head").render()))
            app.screen.dismiss(None)
            await pilot.pause(0.1)
            store["code"][:] = store["code"][:1]
            store["review"].clear()
            await app.notes_load()
            store["code"][0].update(pending=1, sent=0, status="new")          # pending again, as the rest expects
            store["code"][0]["messages"][0]["draft"] = True
            await app.notes_load()
            app.note_go(store["code"][0])                                    # Go to the code: no error
            await pilot.pause(0.3)
            # a diff: its cursor row is where the note goes (the new side's line)
            await app.action_compare_head()
            await pilot.pause(0.3)
            dv = app.tabs[app.active].widget
            self.assertIsInstance(dv, DiffView)
            i = next(k for k, r in enumerate(dv.rows) if r[3] == 4)              # the added line 4
            dv.set_cursor(i)
            dv.focus()
            await pilot.press("ctrl+q", "w")
            await pilot.pause(0.3)
            app.query_one("#note-inline", NoteBox).query_one("#nw-new").text = "and z?"
            await pilot.press("ctrl+s")
            for _ in range(40):
                if len(app.notes_data["code"]) == 2:
                    break
                await pilot.pause(0.05)
            self.assertEqual(calls[-1], ("new", "A.java", 4, 4, "b"))
            self.assertEqual(dv.marks.get(("b", 4)), "draft")
            self.assertTrue(dv.render_rows().plain.split("\n")[i].startswith("●"))
            # F4 in the diff: the file itself at the cursor's line
            dv.set_cursor(i)
            dv.focus()
            await pilot.press("f4")
            await pilot.pause(0.3)
            self.assertEqual(os.path.basename(app.active), "A.java")
            self.assertEqual(app.active_editor().cursor_location[0], 3)

    async def test_the_word_at_the_caret_is_lit_everywhere_in_the_file(self):
        """The caret on a name: its every occurrence lit (whole words only), as the window does; off a word: none."""
        (self.repo / "src/A.java").write_text("class A {\n    int x;\n    int xy = x + x;\n}\n")
        app = await self.app()
        async with app.run_test(size=(120, 30)) as pilot:
            ta = await self.open(app, pilot)
            ta.move_cursor((1, 8))                                  # on x
            await pilot.pause(0.2)
            self.assertEqual(ta.occ_word, "x")
            read, write = ta._occ_styles()
            quiet = {read.bgcolor.triplet.hex, write.bgcolor.triplet.hex}

            def lit(row):
                sy = int(ta.scroll_offset.y)
                return "".join(sg.text for sg in ta.render_line(row - sy)
                               if sg.style and sg.style.bgcolor and sg.style.bgcolor.triplet
                               and sg.style.bgcolor.triplet.hex in quiet)
            self.assertEqual(lit(1), "x")
            self.assertEqual(lit(2), "xx")                           # x + x, not xy
            ta.move_cursor((3, 0))                                  # off a word
            await pilot.pause(0.2)
            self.assertIsNone(ta.occ_word)
            self.assertEqual(lit(2), "")
            # with a source (the code service): only that symbol's occurrences, a write in its own colour
            asked = []

            async def source(line, col):
                asked.append((line, col))
                return {"source": "lsp", "rows": [[2, 9, 2, 10, "w"], [3, 14, 3, 15, "r"]]}
            ta.occ_source, ta._occ_asked = source, None
            ta.move_cursor((1, 8))
            await pilot.pause(0.5)
            self.assertEqual(asked, [(2, 9)])
            self.assertEqual((lit(1), lit(2)), ("x", "x"))           # the second x of line 3 is another symbol
            sy = int(ta.scroll_offset.y)
            self.assertTrue(any(sg.style and sg.style.bgcolor and sg.style.bgcolor.triplet
                                and sg.style.bgcolor.triplet.hex == write.bgcolor.triplet.hex for sg in ta.render_line(1 - sy)))
            ta.move_cursor((2, 18))                                 # the other x: not in the answer - words, and asked
            await pilot.pause(0.5)
            self.assertEqual(asked[-1], (3, 19))

    async def test_tla_plus_is_highlighted(self):
        """A .tla file: TLA+ (tree-sitter-tlaplus), its definitions colored; Ctrl+/ comments with \\*."""
        try:
            import tree_sitter_tlaplus  # noqa: F401
        except ImportError:
            self.skipTest("needs tree-sitter-tlaplus")
        (self.repo / "src/Spec.tla").write_text("---- MODULE Spec ----\nVARIABLE x\nInit == x = 0\n====\n", encoding="utf-8")
        app = await self.app()
        async with app.run_test(size=(120, 30)) as pilot:
            ta = await self.open(app, pilot, "src/Spec.tla")
            await pilot.pause(0.2)
            self.assertEqual(ta.language, "tlaplus")
            styled = [seg for y in range(4) for seg in ta.render_line(y) if seg.text.strip() == "MODULE"]
            self.assertTrue(styled and styled[0].style and styled[0].style.color is not None)
            ta.move_cursor((2, 0))
            await pilot.press("ctrl+slash")
            await pilot.pause(0.1)
            self.assertTrue(ta.document.get_line(2).startswith("\\* Init"))

    async def test_code_menu_usages_ctrl_b_on_a_declaration_and_f4(self):
        """The code's menu (a right click): Find Usages runs (it was dropped); Ctrl+B on the declaration itself: its
        usages to choose from, as in the window; F4 in that list opens the chosen place, as Enter."""
        from nspace.ide.tui import Picker
        A = str(self.repo / "src/A.java")
        asked = []

        async def code(params):
            asked.append(params["kind"])
            if params["kind"] == "definition":
                return {"query": "x", "rows": [{"name": "x", "path": "src/A.java", "abs_path": A, "line": 2, "col": 9}]}
            rows = [{"path": "src/A.java", "abs_path": A, "line": n, "col": 5, "text": t, "category": "Read"}
                    for n, t in ((3, "int y = x;"), (4, "int z = x;"))]
            return {"query": "x", "rows": rows, "groups": [{"category": "Read", "count": 2, "files": [
                {"path": "src/A.java", "containers": [{"container": "", "rows": rows}]}]}]}
        self.core.code = code
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            ta.move_cursor((1, 9))
            app.note_menu()
            await pilot.pause(0.2)
            await pilot.press(*"usages", "enter")
            await pilot.pause(0.4)
            self.assertEqual(asked, ["usages"])
            self.assertIn("Usages of x", app._results_title)
            ta.focus()
            ta.move_cursor((1, 9))
            await pilot.press("ctrl+b")
            await pilot.pause(0.4)
            self.assertIsInstance(app.screen, Picker)
            self.assertEqual(asked[1:], ["definition", "usages"])
            await pilot.press("down", "f4")
            await pilot.pause(0.4)
            self.assertNotIsInstance(app.screen, Picker)
            self.assertEqual(app.active_editor().cursor_location[0], 3)

    def test_branch_rows_main_first_whole_name_worktree_and_session(self):
        from nspace.ide.tui import branch_text, main_first
        rows = [{"name": n} for n in ("zeta", "origin/zeta", "origin/main", "IGNITE-12345-a-very-long-branch-name", "master", "main")]
        self.assertEqual([r["name"] for r in main_first(rows)][:3], ["master", "main", "origin/main"])
        t = branch_text({"kind": "local", "name": "IGNITE-12345-a-very-long-branch-name", "worktree": "/r/.claude/worktrees/wt1",
                         "session": "Fix the flaky test", "subject": "x"}).plain
        for part in ("IGNITE-12345-a-very-long-branch-name", "⧉ worktree wt1", "✦ Fix the flaky test"):
            self.assertIn(part, t)

    async def test_an_open_working_diff_follows_the_file(self):
        """A working tree's diff already open shows the file as it is now: opened again, or the tree changed (a save,
        a commit, a checkout) - it was the diff of when it first opened."""
        r = self.repo
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.open_diff("src/A.java")
            await pilot.pause(0.2)
            v = app.tabs[app.active].widget
            text = lambda: "\n".join(row[0] for row in v.rows)          # noqa: E731
            self.assertNotIn("second edit", text())
            (r / "src/A.java").write_text((r / "src/A.java").read_text() + "// second edit\n")
            await app.open_diff("src/A.java")                              # opened again
            await pilot.pause(0.2)
            self.assertIn("second edit", text())
            (r / "src/A.java").write_text((r / "src/A.java").read_text() + "// third edit\n")
            app.on_core("tree.changed", {"project": app.project})         # a save, a commit, a checkout
            for _ in range(40):
                if "third edit" in text():
                    break
                await pilot.pause(0.05)
            self.assertIn("third edit", text())
            self.assertIs(app.tabs[app.active].widget, v)                  # the same view, not a new tab

    async def test_a_diff_with_a_branch_as_a_pull_request(self):
        """Ctrl+Q, D: a branch chosen, the files a pull request into it would bring - not what main changed since -
        in the left area as a tree, how many; Enter opens the file's diff; the agent sees the file chosen."""
        r = self.repo
        sh(r, "git", "checkout", "-q", "--", "src/A.java")                    # the setUp's edit: not the branch's
        sh(r, "git", "checkout", "-q", "-b", "feature")
        (r / "src/B.java").write_text("class B {}\n")
        (r / "src/C.java").write_text("class C {}\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "feature")
        sh(r, "git", "checkout", "-q", "main")
        (r / "src/A.java").write_text("class A {}\n")
        (r / "main_only.txt").write_text("m\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "main moves on")
        sh(r, "git", "checkout", "-q", "feature")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot, "src/B.java")
            await pilot.press("ctrl+q", "d")
            await pilot.pause(0.5)
            self.assertEqual(type(app.screen).__name__, "Picker")
            await pilot.press(*"main", "enter")
            for _ in range(50):
                v = app._right_panels().get("git.diff")
                if v is not None and v.rows:
                    break
                await pilot.pause(0.05)
            self.assertEqual([x["rel"] for x in v.files], ["src/B.java", "src/C.java"])    # main_only.txt is main's
            head = str(v.query_one("#bd-head").render())
            self.assertIn("feature → main", head)
            self.assertIn("2 files changed", head)
            ol = v.query_one("#bd-list")
            ol.focus()
            ol.highlighted = next(i for i, x in enumerate(v.rows) if not x["dir"])
            self.assertEqual(v.ns_context()["selected_file"], "src/B.java")
            await pilot.press("enter")
            await pilot.pause(0.5)
            self.assertTrue(app.active.startswith("diff:") and app.active.endswith("src/B.java"), app.active)
            # F7 past the last difference: said first, then the next file - and the list's row goes with it
            await pilot.press("f7")
            await pilot.pause(0.2)
            self.assertTrue(app.active.endswith("src/B.java"), app.active)
            await pilot.press("f7")
            for _ in range(40):
                if app.active.endswith("src/C.java"):
                    break
                await pilot.pause(0.05)
            self.assertTrue(app.active.startswith("diff:") and app.active.endswith("src/C.java"), app.active)
            await pilot.pause(0.2)
            self.assertEqual(v.ns_context()["selected_file"], "src/C.java")
            await pilot.press("f6")
            await pilot.pause(0.1)
            await pilot.press("f6")
            for _ in range(40):
                if app.active.endswith("src/B.java"):
                    break
                await pilot.pause(0.05)
            self.assertTrue(app.active.endswith("src/B.java"), app.active)
            await pilot.pause(0.2)
            self.assertEqual(v.ns_context()["selected_file"], "src/B.java")
            ta = await self.open(app, pilot, "src/B.java")
            ta.focus()
            await pilot.press("ctrl+d")                                         # in the text: Duplicate Line
            await pilot.pause(0.1)
            self.assertEqual(ta.text, "class B {}\nclass B {}\n")
            v.query_one("#bd-list").focus()
            await pilot.press("ctrl+d")                                         # Ctrl+D: the diff, as Enter
            await pilot.pause(0.5)
            self.assertTrue(app.active.startswith("diff:") and app.active.endswith("src/B.java"), app.active)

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
                return {"messages": [{"role": "user", "text": "why?", "ts": 0}, {"role": "assistant", "text": "because", "ts": 0},
                                     {"role": "walk", "steps": [{"file": "src/A.java", "line": 2, "say": "x is here"},
                                                                {"file": "src/A.java", "line": 3, "say": "then y"}]}],
                        "queued": [], "progress": {"working": False}, "delivery": "listen"}
            if method == "send":
                return {"id": 1}
            raise KeyError(method)
        self.core.plugin_rpc = rpc
        shown = []

        async def view_command(command, args, timeout=10):
            shown.append((command, args.get("file"), args.get("line"), args.get("message")))
        self.core.view_command = view_command
        tools = []

        async def tool_call(name, args=None):
            tools.append((name, args))
        self.core.tool_call = tool_call
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "4")                       # the Chat tab of the right area, beside the editor
            await pilot.pause(0.4)
            self.assertFalse(app.query_one("#right").has_class("hidden"))
            self.assertIsNone(getattr(app.screen, "plugin_screen", None))   # not a screen of its own: the IDE stays
            log = str(app.query_one("#cv-log").render())
            self.assertIn("because", log)
            self.assertIn("fix the race", str(app.query_one("#cv-head").render()))
            self.assertIs(app.focused, app.query_one("#cv-input"))
            # a walk through the code: a click on a step shows it again with its voice, as the window's ▶ does (the
            # one playing stops first); Play with voice - all of it; Stop
            lw = app.query_one("#cv-log")
            line = lambda y: "".join(sg.text for sg in lw.render_line(y))  # noqa: E731
            row = next(y for y in range(lw.size.height) if "then y" in line(y))
            cy = lambda y: y - int(app.query_one("#cv-chat").scroll_y)  # noqa: E731
            await pilot.click("#cv-chat", offset=(6, cy(row)))
            await pilot.pause(0.3)
            step2 = {"file": "src/A.java", "line": 3, "say": "then y"}
            self.assertEqual(tools, [("editor_show_stop", {}), ("editor_show", {"steps": [step2], "speak": True})])
            head = next(y for y in range(lw.size.height) if "Play with voice" in line(y))
            tools.clear()
            await pilot.click("#cv-chat", offset=(line(head).index("Play with voice") + 1, cy(head)))
            await pilot.pause(0.3)
            self.assertEqual([t[0] for t in tools], ["editor_show_stop", "editor_show"])
            self.assertEqual(len(tools[1][1]["steps"]), 2)
            tools.clear()
            await pilot.click("#cv-chat", offset=(line(head).index("■ Stop") + 1, cy(head)))
            await pilot.pause(0.3)
            self.assertEqual(tools, [("editor_show_stop", {})])
            app.query_one("#cv-input").focus()
            await pilot.press(*"go on", "enter")
            await pilot.pause(0.2)
            self.assertIn(("agents", "send", {"id": "s1", "text": "go on"}), calls)
            # Files: a tab beside Chat; the tab strip is clickable
            app.show_panel("agents.files")
            await pilot.pause(0.3)
            self.assertIn("Files", str(app.query_one("#right-tabs").render()))
            await pilot.click("#right-tabs", offset=(2, 0))         # the first tab: Chat
            await pilot.pause(0.2)
            self.assertEqual(app._right_current, "agents.chat")
            await pilot.press("escape")                             # Esc: back to the editor, the panel stays
            await pilot.pause(0.1)
            self.assertFalse(app.query_one("#right").has_class("hidden"))
            app.hide_right()
            self.assertTrue(app.query_one("#right").has_class("hidden"))
            # Ctrl+E, 2: the sessions in the left area in place of the project tree (as in the window), not a screen
            await pilot.press("ctrl+e", "2")
            await pilot.pause(0.4)
            self.assertIsNone(getattr(app.screen, "plugin_screen", None))
            self.assertEqual(app.query_one("#left-views").current, "rp-agents-sessions")
            self.assertEqual(app.focused.id, "sv-list")
            self.assertIn("fix the race", str(app.focused.get_option_at_index(0).prompt))
            await pilot.press("enter")                               # Enter: the chat on the right, the caret in it
            await pilot.pause(0.3)
            self.assertFalse(app.query_one("#right").has_class("hidden"))
            self.assertEqual(app.focused.id, "cv-input")
            await pilot.press("alt+1")                               # the project tree again
            await pilot.pause(0.3)
            self.assertEqual(app.query_one("#left-views").current, "tree")

    async def test_child_sessions_subagents_and_the_filter_in_agents(self):
        """"дочерние сессии ... не подгружаются", "нету поиска по названию": a session started by another is under it,
        its subagents' runs in a group of their own (closed), a filter by title shows the matches with what is above."""
        calls = []
        tree = [{"id": "s1", "title": "Main work", "last_seen": 0,
                 "sessions": [{"id": "s2", "title": "Fix the lexer", "last_seen": 0, "children": []}],
                 "children": [{"id": "ag1", "title": "Explore the parser", "last_seen": 0}]},
                {"id": "s3", "title": "Docs", "last_seen": 0}]

        async def rpc(plugin, method, args=None):
            calls.append((method, args))
            if method == "sessions":
                return {"sessions": tree}
            if method == "chat":
                return {"messages": [], "queued": [], "progress": {"working": False}, "delivery": "channel"}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "2")
            await pilot.pause(0.5)
            ol = app.query_one("#sv-list")
            names = lambda: [str(ol.get_option_at_index(i).prompt).split("\n")[0].strip(" └○●▸▾") for i in range(ol.option_count)]  # noqa: E731
            self.assertEqual(names(), ["Main work", "Fix the lexer", "Subagents (1)", "Docs"])
            ol.focus()
            ol.highlighted = 2
            await pilot.press("enter")                                   # the group opens
            await pilot.pause(0.3)
            self.assertEqual(names(), ["Main work", "Fix the lexer", "Subagents (1)", "Explore the parser", "Docs"])
            ol.highlighted = 3
            await pilot.press("enter")                                   # a subagent's run: its chat
            await pilot.pause(0.4)
            self.assertIn(("chat", {"id": "s1", "child": "ag1"}), calls)
            find = app.query_one("#sv-find")
            find.focus()
            find.value = "lexer"
            await pilot.pause(0.3)
            self.assertEqual(names(), ["Main work", "Fix the lexer"])
            find.value = "parser"
            await pilot.pause(0.3)
            self.assertEqual(names(), ["Main work", "Subagents (1)", "Explore the parser"])
            find.value = "nothing"
            await pilot.pause(0.3)
            self.assertIn("No session", str(ol.get_option_at_index(0).prompt))

    async def test_a_loud_substatus_shows_in_needs_attention_by_itself(self):
        """The service moves a ticket into a sub-status that needs a reaction (not quiet): the board shows it under
        Needs attention without F5 - also when a ticket's window was over the board at that moment."""
        board = {"columns": [{"id": "todo", "title": "To do"}],
                 "lanes": [{"id": "me", "name": "Me", "me": True, "tickets": [{"key": "A-1", "title": "first", "column": "todo"},
                                                                          {"key": "A-2", "title": "second", "column": "todo"}]}],
                 "people": [], "filters": [], "substatuses": [], "view": "board", "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            if method == "board":
                return board
            if method == "ticket":
                return {"key": args["key"], "title": "t", "prs": [], "sessions": [], "queue": [], "actions": [], "substatuses": [],
                        "history": [], "fields": []}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            host = app.plugins
            side = lambda: [c.t.get("key") for c in scr.query("#sidelist Card")]  # noqa: E731
            self.assertEqual(side(), [])

            def loud(key, reason):
                board["queue"] = board["queue"] + [{"id": len(board["queue"]) + 1, "ticket_key": key, "reason": reason, "title": key}]
                host.on_event({"topic": "ui.event", "data": {"plugin": "tickets", "topic": "changed", "data": {"what": "queue", "key": key}}})
            loud("A-1", "CI failed")
            await pilot.pause(0.5)
            self.assertEqual(side(), ["A-1"])
            # a ticket's window over the board: the change waits, shown once the window closes
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "TicketWindow")
            loud("A-2", "review asked")
            await pilot.pause(0.3)
            await pilot.press("escape")
            await pilot.pause(0.5)
            self.assertIs(app.screen, scr)
            self.assertEqual(side(), ["A-1", "A-2"])

    async def test_a_ticket_candidate_closes_and_is_removed_only_when_asked(self):
        """"Dismiss ... уничтожает кандидата": Close only closes; Remove… asks first (Keep, Esc: nothing removed); the
        candidate window has the window's buttons (Ask the agent to investigate, the plugin's own)."""
        calls = []
        cand = {"id": 7, "title": "nightly red", "source": "ci", "body": "**3** tests failed", "status": "open", "url": None,
                "actions": [{"title": "Rerun", "kind": "tool"}]}
        board = {"columns": [], "lanes": [], "people": [], "filters": [], "substatuses": [], "view": "board",
                 "configured": True, "queue": [], "candidates": [cand]}

        async def rpc(plugin, method, args=None):
            calls.append((method, args))
            if method == "board":
                return board
            if method == "candidate":
                return cand
            if method == "candidate_action":
                return {"kind": "tool"}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            scr.section = "cands"
            await scr.action_reload()
            await pilot.pause(0.3)
            sets = lambda: [a for m, a in calls if m == "candidate_set"]  # noqa: E731

            async def open_it():
                scr.query_one("#lanes .cand").focus()
                await pilot.press("enter")
                await pilot.pause(0.4)
                self.assertEqual(type(app.screen).__name__, "CandidateWindow")
            await open_it()
            labels = [str(b.label) for b in app.screen.query("#cd-btns Button")]
            self.assertEqual(labels, ["Ask the agent to investigate", "Rerun", "Remove…", "Close"])
            self.assertIn("**3** tests failed", app.screen.query_one("#cd-desc").content.markup)
            await pilot.press("enter")                                        # the focus is on Close
            await pilot.pause(0.3)
            self.assertIs(app.screen, scr)
            self.assertEqual(sets(), [])
            # Remove…: asked; Enter on the question's first focus (Keep), Esc - nothing removed
            await open_it()
            await pilot.click("#cd-remove")
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "Confirm")
            self.assertIn("nightly red", str(app.screen.query_one("#cf-text").render()))
            await pilot.press("enter")
            await pilot.pause(0.3)
            await pilot.click("#cd-remove")
            await pilot.pause(0.3)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "CandidateWindow")
            self.assertEqual(sets(), [])
            # and yes: removed, back to the board
            await pilot.click("#cd-remove")
            await pilot.pause(0.3)
            await pilot.press("y")
            await pilot.pause(0.4)
            self.assertIs(app.screen, scr)
            self.assertEqual(sets(), [{"id": 7, "status": "dismissed"}])

    async def test_scheduled_tasks_and_the_problems_light(self):
        """File -> Scheduled Tasks: the tasks, a task's runs, a run's error and traceback; a red light in the corner
        of the status line blinks while there are problems, a click lists them, one opens its run."""
        from textual.widgets import OptionList
        dismissed, ran = [], []
        tasks = [{"name": "ci.poll", "spec": "every 5m", "owner": "ci", "enabled": 1, "active": True, "running": False,
                  "handlers": ["ci"], "last_status": "error", "last_run": 1.7e9, "next_run": 1.7e9 + 300, "runs": 2},
                 {"name": "core.cleanup", "spec": "every 1h", "owner": "core", "enabled": 1, "active": True,
                  "running": False, "handlers": ["core"], "last_status": "ok", "runs": 5}]
        runs = {"ci.poll": [{"id": 7, "name": "ci.poll", "started_at": 1.7e9, "finished_at": 1.7e9 + 1.5, "status": "error",
                             "error": "ci: Traceback...\nRuntimeError: the build server said 503", "seen": 0},
                            {"id": 3, "name": "ci.poll", "started_at": 1.7e9 - 300, "finished_at": 1.7e9 - 299, "status": "ok"}],
                "core.cleanup": []}
        problems = [{"id": "run:7", "kind": "schedule.failed", "title": "Scheduled task ci.poll failed",
                     "detail": "RuntimeError: the build server said 503", "at": 1.7e9, "schedule": "ci.poll", "run": 7}]

        async def run_get(id):
            r = dict(next(x for v in runs.values() for x in v if x["id"] == id))
            r["outcomes"] = [{"owner": "ci", "ok": False, "ms": 12.0, "error": "RuntimeError: the build server said 503",
                              "traceback": "Traceback (most recent call last):\n  File poll.py\nRuntimeError: the build server said 503"}]
            return r

        async def schedules():
            return tasks

        async def schedule_runs(name, limit=50, before=None):
            return runs[name]

        async def probs():
            return list(problems)

        async def dismiss(id):
            dismissed.append(id)
            problems.clear()
            return {"dismissed": True}

        async def run_now(name):
            ran.append(name)
        self.core.schedules, self.core.schedule_runs, self.core.schedule_run_get = schedules, schedule_runs, run_get
        self.core.problems, self.core.problem_dismiss, self.core.schedule_run_now = probs, dismiss, run_now
        app = await self.app()
        async with app.run_test(size=(150, 40)) as pilot:
            await self.open(app, pilot)
            await app.refresh_problems()
            await pilot.pause(0.2)
            right = app.query_one("#status-right")
            self.assertTrue(str(right.render()).rstrip().endswith("●"))           # the light, in the very corner
            self.assertIsNotNone(app._blink_timer)                                 # it blinks
            # a click on the light: the problems; Enter: its run in the task manager
            await pilot.click("#status-right", offset=(right.region.width - 2, 0))
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "Picker")
            await pilot.press("enter")
            await pilot.pause(0.5)
            t = app.screen
            self.assertEqual(type(t).__name__, "TasksScreen")
            self.assertEqual(t.cur, "ci.poll")
            self.assertEqual(t.run_id, 7)
            self.assertIn("Handlers", str(t.query_one("#tk-head").render()))
            out = str(t.query_one("#tk-out").render())
            self.assertIn("RuntimeError: the build server said 503", out)
            self.assertIn("Traceback (most recent call last)", out)
            self.assertEqual(t.query_one("#tk-runs", OptionList).option_count, 2)
            await pilot.press("r")
            await pilot.pause(0.2)
            self.assertEqual(ran, ["ci.poll"])
            await pilot.press("d")                  # asked first; Keep (the focus starts there): nothing
            await pilot.pause(0.2)
            self.assertEqual(type(app.screen).__name__, "Confirm")
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertEqual(dismissed, [])
            await pilot.press("d", "y")
            await pilot.pause(0.3)
            self.assertEqual(dismissed, ["run:7"])
            # the service says the problems changed: the light goes out, nothing blinks any more
            app.on_core("service.event", {"topic": "problems.changed", "data": {"count": 0}})
            await pilot.pause(0.3)
            self.assertNotIn("●", str(right.render()))
            self.assertIsNone(app._blink_timer)
            await pilot.press("escape")
            await pilot.pause(0.2)
            # the menu: File -> Scheduled Tasks…
            await pilot.press("alt+f")
            await pilot.pause(0.2)
            ol = app.screen.query_one(OptionList)
            i = next(i for i in range(ol.option_count) if "Scheduled Tasks" in str(ol.get_option_at_index(i).prompt))
            ol.highlighted = i
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "TasksScreen")
            await pilot.press("escape")
            await pilot.pause(0.2)
            # a plugin's problem (auto-fix): Open (the ticket) or Dismiss…, asked first
            problems.append({"id": "autofix:4", "kind": "autofix.unanswered", "title": "Auto-fix of A-1: session x has not "
                             "taken “CI red”", "detail": "", "at": 1.7e9, "ticket": "A-1", "dismiss": True,
                             "open": {"command": "tickets.open", "args": {"key": "A-1"}}, "dismiss_text": "Dismiss it?"})
            await app.refresh_problems()
            app.action_problems()
            await pilot.pause(0.3)
            await pilot.press("enter")
            await pilot.pause(0.3)
            ol = app.screen.query_one(OptionList)
            self.assertEqual([str(ol.get_option_at_index(i).prompt) for i in range(ol.option_count)], ["Open", "Dismiss…"])
            await pilot.press("down", "enter")
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "Confirm")
            await pilot.press("y")
            await pilot.pause(0.4)
            self.assertEqual(dismissed, ["run:7", "autofix:4"])

    async def test_a_tickets_autofix_in_the_terminal_as_in_the_window(self):
        """Auto-fix had no switch in the terminal: on/off, the session it sends to, what the collectors sent."""
        calls = []
        state = {"autofix": True}
        board = {"columns": [{"id": "todo", "title": "To do"}],
                 "lanes": [{"id": "me", "name": "Me", "me": True, "tickets": [{"key": "A-1", "title": "first", "column": "todo"}]}],
                 "people": [], "filters": [], "substatuses": [], "view": "board", "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            calls.append((method, args))
            if method == "board":
                return board
            if method == "set_state":
                state.update({k: v for k, v in args.items() if k != "key"})
            if method == "ticket":
                return {"key": "A-1", "title": "first", "prs": [], "queue": [], "actions": [], "substatuses": [], "history": [],
                        "fields": [], "sessions": [{"id": "s1", "name": "fix it"}], "autofix": state["autofix"],
                        "autofix_session": state.get("autofix_session"),
                        "autofix_log": [{"kind": "ci_failed", "title": "CI failed on o/r#5", "source": "ci", "status": "delivered"}]}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            await pilot.press("enter")
            await pilot.pause(0.4)
            w = app.screen
            self.assertEqual(type(w).__name__, "TicketWindow")
            from textual.widgets import Select, Switch
            self.assertTrue(w.query_one("#af", Switch).value)
            text = " ".join(str(x.render()) for x in w.query("#ov-body Static"))
            self.assertIn("CI failed on o/r#5", text)
            self.assertIn("the latest linked session (fix it)", str(w.query_one("#afsess", Select).prompt))
            await pilot.click("#af")
            await pilot.pause(0.5)
            self.assertIn(("set_state", {"key": "A-1", "autofix": False}), calls)
            self.assertFalse(w.query_one("#af", Switch).value)
            self.assertFalse(w.query("#afsess"))

    async def test_every_window_has_a_way_out(self):
        """"окно ... не имеет кнопки закрытия и не закрывается по esc ... что если юзер передумал?": a prompt awaited
        by a window's own handler closed on nothing (its answer went through that very window); now Esc, Cancel or a
        click on the background close it and the caller gets None. Doc, the secret prompt, the task manager: a button."""
        from nspace.ide.tui_extra import Doc, SecretPrompt
        from nspace.ide.tui_tasks import TasksScreen
        from nspace.ide.tui import Prompt
        import asyncio
        app = await self.app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.open(app, pilot)
            # the answer reaches the one who awaits it, whatever the window below does (here: never passes it on)
            for how in ("escape", "cancel", "outside", "enter"):
                fut = asyncio.get_running_loop().create_future()
                app.push_screen(Prompt("Message", "", fut), lambda v: None)
                await pilot.pause(0.2)
                await pilot.press(*"typed")
                if how == "escape":
                    await pilot.press("escape")
                elif how == "cancel":
                    await pilot.click("#pr-cancel")
                elif how == "outside":
                    await pilot.click(app.screen, offset=(1, 30))
                else:
                    await pilot.press("enter")
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, Prompt, how)
                self.assertTrue(fut.done(), how)
                self.assertEqual(fut.result(), "typed" if how == "enter" else None, how)
            for scr, close in ((Doc("Doc", "text"), "#doc-close"), (SecretPrompt("Token"), "#sp-cancel"),
                               (TasksScreen(app.core), "#tk-close")):
                app.push_screen(scr)
                await pilot.pause(0.3)
                await pilot.click(close)
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, type(scr))
                app.push_screen(type(scr)(*(("Doc", "t") if isinstance(scr, Doc) else ("T",) if isinstance(scr, SecretPrompt) else (app.core,))))
                await pilot.pause(0.3)
                await pilot.press("escape")
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, type(scr))

    async def test_a_filters_groups_in_the_terminal(self):
        """A grouped list filter: a lane per group, its name on top, a gap between; G changes the grouping."""
        calls = []
        f = {"id": "lst", "title": "Everything", "view": "list", "group_by": "status"}
        t1, t2 = {"key": "A-1", "title": "one", "status": "Open"}, {"key": "A-2", "title": "two", "status": "Done"}
        board = {"columns": [], "lanes": [], "list": [t1, t2], "view": "list", "group_by": "status",
                 "groups": [{"id": "Open", "title": "Open", "tickets": [t1]}, {"id": "Done", "title": "Done", "tickets": [t2]}],
                 "people": [], "filters": [f], "substatuses": [], "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            calls.append((method, args))
            return board if method == "board" else {}
        self.core.plugin_rpc = rpc
        self.core.state.setdefault("settings", {})
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            scr.filter = "lst"
            await scr.action_reload()
            await pilot.pause(0.4)
            lanes = list(scr.query(".lane"))
            self.assertEqual([str(ln.border_title).split(" · ")[0].strip() for ln in lanes], ["Open", "Done"])
            self.assertTrue(all(ln.has_class("group") for ln in lanes))
            self.assertGreater(lanes[1].region.y, lanes[0].region.bottom)              # a gap between the groups
            self.assertGreater(lanes[0].query_one(".card").region.width, 100)          # a list: the width there is
            await pilot.press("g")
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "Picker")
            await pilot.press(*"Priority", "enter")
            await pilot.pause(0.4)
            self.assertIn(("filter_group", {"id": "lst", "group_by": "priority"}), calls)

    async def test_the_board_arrows_and_a_click_on_a_filter(self):
        """"стрелочки-то должны по плашкам ходить": a click between the cards does not take them for scrolling, PgDn
        scrolls; a click on the second quick filter turns that one on, not its neighbour."""
        from textual.widgets import OptionList
        fs = [{"id": "a", "title": "Alpha", "view": "list"}, {"id": "b", "title": "Beta", "group_by": "status"}]
        cards = [{"key": f"K-{i}", "title": f"t{i}", "status": "Open", "column": None} for i in range(30)]

        async def rpc(plugin, method, args=None):
            if method == "board":
                return {"columns": [{"id": None, "title": "All"}], "lanes": [{"id": "me", "name": "Me", "me": True,
                                                                              "tickets": cards}],
                        "view": "board", "people": [], "filters": fs, "substatuses": [], "configured": True, "queue": [],
                        "candidates": []}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            await pilot.press("down", "down")
            await pilot.pause(0.1)
            self.assertEqual(scr.focused.t["key"], "K-2")
            lanes = scr.query_one("#lanes")
            await pilot.click("#lanes", offset=(lanes.size.width - 3, 1))           # between the cards
            await pilot.pause(0.1)
            await pilot.press("down")
            await pilot.pause(0.1)
            self.assertEqual(scr.focused.t["key"], "K-3")                          # still card to card
            y = lanes.scroll_y
            await pilot.press("pagedown")
            await pilot.pause(0.2)
            self.assertGreater(lanes.scroll_y, y)
            await pilot.click(next(w for w in scr.query("#nav Item") if w.what == "filters"))
            await pilot.pause(0.4)
            await pilot.hover(OptionList, offset=(5, 0))
            await pilot.click(OptionList, offset=(5, 1))
            await pilot.pause(0.5)
            self.assertEqual(scr.filter, "b")

    async def test_a_new_quick_filter_in_the_terminal(self):
        """The window's New quick filter in the terminal: title, rules, show as, group by; Save; Esc cancels;
        Remove a filter… asks first."""
        from textual.widgets import Input, RadioButton
        calls, filters = [], []
        board = {"columns": [], "lanes": [], "view": "board", "people": [], "filters": filters, "substatuses": [],
                 "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            calls.append((method, args))
            if method == "filter_save":
                filters.append({"id": "mine", **args})
                return {"id": "mine", **args}
            return board if method == "board" else {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            scr.pick_filter()
            await pilot.pause(0.3)
            await pilot.press(*"Add a", "enter")
            await pilot.pause(0.4)
            w = app.screen
            self.assertEqual(type(w).__name__, "FilterWindow")
            await pilot.press("escape")                                   # changed their mind: nothing saved
            await pilot.pause(0.3)
            self.assertIs(app.screen, scr)
            scr.pick_filter()
            await pilot.pause(0.3)
            await pilot.press(*"Add a", "enter")
            await pilot.pause(0.4)
            w = app.screen
            w.query_one("#fw-title", Input).value = "My open"
            rf = next(x for x in w.query(Input) if (x.id or "").startswith("rf-"))
            rv = next(x for x in w.query(Input) if (x.id or "").startswith("rv-"))
            rf.value, rv.value = "assignee", "me"
            w.query_one("#v-list", RadioButton).value = True
            w.query_one("#fw-group", Input).value = "status"
            await pilot.pause(0.2)
            await pilot.click("#fw-save")
            await pilot.pause(0.5)
            self.assertIs(app.screen, scr)
            saved = next(a for m, a in calls if m == "filter_save")
            self.assertEqual(saved, {"title": "My open", "view": "list", "group_by": "status", "kind": "local",
                                     "rules": [{"field": "assignee", "op": "eq", "value": "me"}]})
            self.assertEqual(scr.filter, "mine")
            # Remove a filter…: asked first
            scr.remove_filter()
            await pilot.pause(0.3)
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "Confirm")
            await pilot.press("y")
            await pilot.pause(0.4)
            self.assertIn(("config_delete", {"table": "filters", "id": "mine"}), calls)

    async def test_the_ticket_window_is_the_windows(self):
        """"модалка тикета не соответствует": the window's layout - key, title and ✕; tabs Overview, Description,
        History; the message to the agent inside Overview (no window of its own); M on the board puts the cursor
        there; Esc closes from anywhere, whatever the user typed."""
        from textual.widgets import TabbedContent, TextArea
        sent = []
        board = {"columns": [{"id": "todo", "title": "To do"}],
                 "lanes": [{"id": "me", "name": "Me", "me": True, "tickets": [{"key": "A-1", "title": "first", "column": "todo"}]}],
                 "people": [], "filters": [], "substatuses": [], "view": "board", "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            if method == "board":
                return board
            if method == "send":
                sent.append(args)
                return {"sent": True}
            if method == "ticket":
                return {"key": "A-1", "title": "first", "prs": [], "queue": [{"id": 4, "reason": "CI failed", "actions": []}],
                        "actions": [], "substatuses": [{"id": "wait", "title": "Waiting"}], "substatus": "wait",
                        "history": [{"at": 1.7e9, "event": "set", "from_sub": None, "to_sub": "wait", "note": "blocked"}],
                        "fields": [], "sessions": [{"id": "s1", "name": "fix it"}], "autofix": False, "reasons": [],
                        "description": "# Steps\n\nrun it", "state": {},
                        "reviewers": [{"id": "ann", "name": "Ann", "sources": ["tracker"], "state": "approved", "me": False},
                                      {"id": "me", "name": "Me", "sources": ["o/r#5"], "state": None, "me": True}]}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            await pilot.press("m")                                  # M: the ticket, the cursor in its message box
            await pilot.pause(0.5)
            w = app.screen
            self.assertEqual(type(w).__name__, "TicketWindow")
            self.assertIs(app.focused, w.query_one("#msg", TextArea))
            tabs = w.query_one("#tw-tabs", TabbedContent)
            self.assertEqual([str(t.label) for t in tabs.query("Tab")], ["Overview", "Description", "History 1"])
            self.assertIn("Waiting", str(w.query_one("#hist").render()))
            ov = " ".join(str(x.render()) for x in w.query("#ov-body Static"))
            self.assertIn("Needs attention", ov)
            self.assertIn("Ann ✓ approved, Me (you)", ov)                 # the reviewers, several
            await pilot.press(*"look at it")
            await pilot.press("ctrl+s")
            await pilot.pause(0.3)
            self.assertEqual(sent, [{"key": "A-1", "text": "look at it"}])
            self.assertEqual(w.query_one("#msg", TextArea).text, "")
            await pilot.press(*"changed my mind")                   # typed, then not sent: Esc closes all the same
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertIs(app.screen, scr)
            self.assertEqual(len(sent), 1)
            # the description tab, and ✕ closes
            await pilot.press("enter")
            await pilot.pause(0.5)
            w = app.screen
            w.query_one("#tw-tabs", TabbedContent).active = "tab-description"
            await pilot.pause(0.2)
            self.assertEqual(w.query_one("#desc").content.markup, "# Steps\n\nrun it")
            await pilot.click("#b-close")
            await pilot.pause(0.3)
            self.assertIs(app.screen, scr)

    async def test_the_tickets_columns_have_one_fixed_width(self):
        """"столбцы ... слишком узкие ... не ресайзятся": a column per status, each of one width at any terminal's width
        and any card's text; more than fit - the board scrolls sideways, the titles with the cards."""
        st = ["todo", "doing", "review", "test", "blocked", "done"]
        long = "a very long title " * 12
        board = {"columns": [{"id": c, "title": c.title()} for c in st],
                 "lanes": [{"id": "me", "name": "Me", "me": True,
                            "tickets": [{"key": f"A-{i}", "title": long if i == 2 else "short", "column": c} for i, c in enumerate(st)]}],
                 "people": [], "filters": [], "substatuses": [], "view": "board", "configured": True, "queue": [], "candidates": []}

        async def rpc(plugin, method, args=None):
            return board if method == "board" else {}
        self.core.plugin_rpc = rpc
        # the IDE's right panel of a size of its own: its splitter set the board's part of the same id (narrow, fixed)
        self.core.state.setdefault("settings", {})["tui_sizes"] = {"right": 40}
        app = await self.app()
        widths = {}
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            for size in ((100, 40), (260, 40)):
                await pilot.resize_terminal(*size)
                await pilot.pause(0.3)
                ws = {c.region.width for c in scr.query(".col")} | {c.region.width for c in scr.query("#cols Static")}
                widths[size] = ws
                self.assertEqual(ws, {30}, size)
                main = scr.query_one("#tk-main") if scr.query("#tk-main") else scr.query_one("#right")
                self.assertEqual(main.region.right, size[0], size)           # the board follows the terminal
            # the last column at 100 wide: off the screen; the keys take the board there, the titles come along
            await pilot.resize_terminal(100, 40)
            await pilot.pause(0.3)
            for _ in st:
                await pilot.press("right")
            await pilot.pause(0.3)
            self.assertEqual(app.focused.t["key"], "A-5")
            self.assertTrue(app.focused.region.right <= 100)
            self.assertGreater(scr.query_one("#board-x").scroll_x, 0)
            self.assertEqual(scr.query("#cols Static").last().region.x, [c for c in scr.query(".col")][-1].region.x)

    async def test_the_tickets_board_by_keys_and_mouse(self):
        calls = []
        card = lambda k, col, title, **kw: {"key": k, "title": title, "status": col, "column": col,   # noqa: E731
                                           "fields": [{"id": "p", "title": "Priority", "value": "High", "color": "orange"}], **kw}
        board = {"columns": [{"id": "todo", "title": "To do"}, {"id": "doing", "title": "Doing"}],
                 "lanes": [{"id": "me", "name": "Me", "me": True, "tickets": [card("A-1", "todo", "first"), card("A-2", "doing", "second", queued=True)]},
                           {"id": "ann", "name": "Ann", "me": False, "tickets": [card("A-3", "doing", "third")]}],
                 "people": [{"id": "me", "name": "Me", "me": True, "count": 2}, {"id": "ann", "name": "Ann", "count": 1}],
                 "filters": [{"id": "rev", "title": "Reviews"}], "substatuses": [], "view": "board", "configured": True,
                 "queue": [{"id": 1, "ticket_key": "A-2", "reason": "CI failed", "title": "second"}], "candidates": []}

        async def rpc(plugin, method, args=None):
            calls.append((plugin, method, args))
            if method == "board":
                return board
            if method == "ticket":
                return {**card(args["key"], "todo", "the ticket"), "assignee_name": "Me", "prs": [], "queue": [],
                        "sessions": [{"id": "s1", "name": "fix it", "url": "claude://resume?session=s1"}],
                        "actions": [], "substatuses": [], "history": [], "description": "the **text**"}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "6")
            await pilot.pause(0.5)
            scr = app.screen
            self.assertEqual(scr.plugin_screen, "tickets")
            self.assertEqual(app.focused.t["key"], "A-1")
            await pilot.press("right")
            self.assertEqual(app.focused.t["key"], "A-2")
            await pilot.press("down")                                         # the next lane, the same column
            self.assertEqual(app.focused.t["key"], "A-3")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertEqual(type(app.screen).__name__, "TicketWindow")
            self.assertIn("the ticket", str(app.screen.query_one("#tw-title").render()))
            # its agent's session: in nspace, and in Claude Code (the desktop app)
            self.assertEqual(str(app.screen.query_one("#b-chat-0").label), "nspace")
            await pilot.click("#b-ext-0")
            await pilot.pause(0.2)
            self.assertIn(("tickets", "open_session", {"id": "s1"}), calls)
            await pilot.click("#b-close")                                     # the mouse: a button
            await pilot.pause(0.2)
            self.assertIs(app.screen, scr)
            cards = [c for c in scr.query("Card") if c.t.get("key") == "A-1" and c.pos]
            await pilot.click(cards[0])                                       # the mouse: a card opens its ticket
            await pilot.pause(0.3)
            self.assertEqual(app.screen.key, "A-1")
            await pilot.press("escape")
            await pilot.pause(0.1)
            await pilot.click(scr.query_one("#people").children[2])           # a person filters the board
            await pilot.pause(0.3)
            self.assertEqual(calls[-1], ("tickets", "board", {"person": "ann"}))
            # Ctrl+Q: the IDE's keys, as everywhere (the board adds none of its own)
            await pilot.press("ctrl+q")
            await pilot.pause(0.1)
            self.assertNotIn("Tickets:", str(app.screen.rows))
            await pilot.press("escape")
            await pilot.pause(0.1)
            # W: the main menu (arrows, Enter), right on the board
            await pilot.press("w")
            await pilot.pause(0.2)
            self.assertEqual(app.focused.what, "all")                         # Tickets, Quick filters ›, candidates
            self.assertEqual([i.what for i in scr.query("#nav Item")], ["all", "filters", "cands"])
            # the section shown and the place of the keys: two marks, not alike ("выделение на tickets остаётся")
            await pilot.press("down")
            await pilot.pause(0.1)
            on, foc = scr.query_one("#nav Item.on"), app.focused
            self.assertIsNot(on, foc)
            self.assertNotEqual(on.styles.background, foc.styles.background)
            await pilot.press("up")
            await pilot.pause(0.1)
            await pilot.press("down", "enter")                                # Quick filters: a list of them
            await pilot.pause(0.3)
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertEqual(scr.filter, "rev")
            # the filter shown is named on the Quick filters line, no line of its own ("эту чушь вообще уберем")
            self.assertEqual([i.what for i in scr.query("#nav Item")], ["all", "filters", "cands"])
            self.assertIn("Quick filters: ", str(scr.query_one("#nav Item.on").render()))
            # right on the board, without Ctrl+Q: W the main menu, Q (Й in the Russian layout) the queue
            scr.query_one("#nav Item").focus()
            await pilot.press("й")
            await pilot.pause(0.2)
            self.assertIn(app.focused, list(scr.query("#sidelist Card")) + [scr.query_one("#add")])
            await pilot.press("w")
            await pilot.pause(0.2)
            self.assertIn(app.focused, list(scr.query("#nav Item")))
            scr.choose("cands")                                               # the candidates in place of the board
            await pilot.pause(0.4)
            self.assertIn("No ticket candidates", str(scr.query_one("#empty").render()))
            scr.choose("all")
            await pilot.pause(0.4)
            self.assertIsNone(scr.filter)
            await pilot.press("й")                                            # Q (Russian layout): the queue
            await pilot.pause(0.2)
            self.assertEqual(app.focused.queue["ticket_key"], "A-2")
            await pilot.press("down")
            self.assertEqual(getattr(app.focused, "what", None), "queue_new")
            # Queue a ticket: Enter asks for the key; Esc closes it, back on the board (it waited in the IDE's own
            # loop before: no key reached the window)
            scr.query_one("#add").focus()
            await pilot.press("enter")
            await pilot.pause(0.3)
            from nspace.ide.tui import Prompt
            self.assertIsInstance(app.screen, Prompt, app.screen_stack)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertIs(app.screen, scr)
            # Ctrl+Q, - : the views (Code, Tickets) in a list; 0.5 s after the last press the marked one is taken
            from nspace.ide.tui_keys import PickWindow
            await pilot.press("ctrl+q")
            await pilot.pause(0.1)
            await pilot.press("minus")
            await pilot.pause(0.1)
            self.assertIsInstance(app.screen, PickWindow)
            self.assertEqual(app.screen.query_one("OptionList").highlighted, 0)   # Code, [Tickets]: Code
            await pilot.press("minus", "minus")                               # around and back: Code again
            await pilot.pause(0.8)
            self.assertIsNone(getattr(app.screen, "plugin_screen", None))
            await pilot.press("ctrl+q", "equals_sign")
            await pilot.pause(0.1)
            await pilot.press("enter")                                        # Enter: at once
            await pilot.pause(0.2)
            self.assertEqual(app.screen.plugin_screen, "tickets")

    async def test_voice_ctrl_r_the_mic_and_what_is_pointed_at(self):
        calls = []

        async def toggle(context=None, marks=None):
            calls.append((context, marks))
            st = "idle" if self.core.voice.get("state") == "recording" else "recording"
            self.core.voice = {"state": st, "since": 0, "session": {"id": "s1", "name": "fix"}} if st == "recording" else {"state": "idle"}
            return self.core.voice_status()
        self.core.voice_toggle = toggle
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            self.assertIn("🎤", str(app.query_one("#status-right").render()))     # the microphone, as in the window
            await pilot.press("ctrl+r")                                      # talk
            await pilot.pause(0.1)
            self.assertEqual(calls[0][0]["file"], app.active)
            self.assertIn("REC", str(app.query_one("#status-right").render()))
            await pilot.click("#tree", offset=(4, 0))                        # what is clicked while speaking...
            await pilot.pause(0.2)
            await pilot.press("down")                                        # ...and moved to in a list
            await pilot.pause(0.2)
            ta.focus()
            await pilot.press("ctrl+r")                                      # send: with the marks
            await pilot.pause(0.1)
            marks = calls[1][1]
            self.assertTrue(marks)
            self.assertTrue(any((m["context"].get("focus") or {}).get("panel") == "Project" for m in marks), marks)

    async def test_not_logged_in_offers_the_sign_in_in_the_terminal_panel(self):
        calls = []

        async def rpc(plugin, method, args=None):
            calls.append((plugin, method, args))
            if method == "sessions":
                return {"sessions": [{"id": "s1", "title": "new", "active": False, "last_seen": 0}]}
            if method == "chat":
                return {"messages": [{"role": "user", "text": "hi", "ts": 0}, {"role": "assistant", "text": "Not logged in · Please run /login", "ts": 0}],
                        "queued": [], "progress": {}, "delivery": "listen"}
            if method == "claude_auth":
                return {"exe": "C:/c/claude.exe", "status": {"loggedIn": False}, "login": "& 'C:/c/claude.exe' auth login"}
            if method == "run":
                return {"id": "t1"}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+e", "4")
            await pilot.pause(0.5)
            self.assertIn("Sign in", str(app.query_one("#cv-act").render()))
            await app.run_action("plugin('command:agents.login')")
            await pilot.pause(0.5)
            self.assertIn(("terminal", "run", {"cmd": "& 'C:/c/claude.exe' auth login", "cwd": str(self.repo)}),
                          [(p, m, {k: a[k] for k in ("cmd", "cwd")}) for p, m, a in calls if m == "run"])
            self.assertFalse(app.query_one("#bottom").has_class("hidden"))
            await pilot.press(*"CODE123", "enter")                  # a line typed while it runs: to its stdin
            await pilot.pause(0.2)
            self.assertIn(("terminal", "input", {"id": "t1", "text": "CODE123"}), calls)

    async def test_the_terminal_is_a_bottom_panel(self):
        calls = []

        async def rpc(plugin, method, args=None):
            calls.append((plugin, method, args))
            if (plugin, method) == ("terminal", "run"):
                return {"id": "t1", "cwd": args["cwd"]}
            if method == "kill":
                return {"killed": True}
            return {}
        self.core.plugin_rpc = rpc
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot)
            await pilot.press("ctrl+q", "t")                        # a panel of the bottom area, never the console
            await pilot.pause(0.4)
            self.assertFalse(app.query_one("#bottom").has_class("hidden"))
            self.assertEqual(app.focused.id, "tv-input")
            self.assertIn("Terminal", str(app.query_one("#bottom-title").render()))
            await pilot.press(*"git status", "enter")
            await pilot.pause(0.2)
            self.assertEqual(calls[-1][:2], ("terminal", "run"))
            self.assertEqual(calls[-1][2]["cmd"], "git status")
            host = app.plugins
            host.on_event({"topic": "ui.event", "data": {"plugin": "terminal", "topic": "out", "data": {"id": "t1", "text": "On branch main\nnothing"}}})
            await pilot.pause(0.2)
            host.on_event({"topic": "ui.event", "data": {"plugin": "terminal", "topic": "exit", "data": {"id": "t1", "code": 0, "cwd": str(self.repo / "src")}}})
            await pilot.pause(0.2)
            log = "\n".join(str(x.text) for x in app.query_one("#tv-log").lines)
            self.assertIn("On branch main", log)
            self.assertIn("nothing", log)                            # the unfinished line, flushed at the end
            self.assertIn("src>", str(app.query_one("#tv-prompt").render()))   # cd carries over
            await pilot.press("up")                                  # the history
            self.assertEqual(app.query_one("#tv-input").value, "git status")
            await pilot.press("escape")                              # Esc: the editor; Ctrl+Q, T again from there: hidden? shown
            await pilot.pause(0.1)
            self.assertIs(app.focused, app.active_editor())

    async def test_the_mouse_on_tabs_projects_and_panels(self):
        (self.repo / "B.txt").write_text("b\n")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.open(app, pilot)
            await self.core.open_tab(str(self.repo / "B.txt"))
            await pilot.pause(0.2)
            self.assertTrue(app.active.endswith("B.txt"))
            await pilot.click("#tabs", offset=(2, 0))                          # the first tab's name
            await pilot.pause(0.1)
            self.assertTrue(app.active.endswith("A.java"))
            x = len(" A.java")                                                 # its ×
            await pilot.click("#tabs", offset=(x + 1, 0))
            await pilot.pause(0.2)
            self.assertNotIn(str(self.repo / "src/A.java"), app.tabs)
            await app.ide_command("ide.command", {"id": "exec.graph.show", "args": {"graph": {
                "root": "a", "nodes": [{"id": "a", "label": "A.run", "path": "B.txt", "line": 1}], "edges": []}}})
            await pilot.pause(0.1)
            # the splitters: the left panel's right edge and the bottom panel's top edge follow the mouse
            left, bottom = app.query_one("#left"), app.query_one("#bottom")
            w, h = left.outer_size.width, bottom.outer_size.height
            sl, sb = app.query("Splitter").filter("#left Splitter").first(), app.query("Splitter").filter("#bottom Splitter").first()
            x, y = sl.region.x, sl.region.y + 5                                  # screen coordinates: the line moves
            await pilot.mouse_down(None, offset=(x, y))
            await pilot.hover(None, offset=(x + 10, y))
            await pilot.mouse_up(None, offset=(x + 10, y))
            await pilot.pause(0.1)
            self.assertEqual(left.outer_size.width, w + 10)
            x, y = sb.region.x + 20, sb.region.y
            await pilot.mouse_down(None, offset=(x, y))
            await pilot.hover(None, offset=(x, y - 4))
            await pilot.mouse_up(None, offset=(x, y - 4))
            await pilot.pause(0.1)
            self.assertEqual(bottom.outer_size.height, h + 4)
            self.assertEqual(self.core.state["settings"]["tui_sizes"], {"left": w + 10, "bottom": h + 4})
            await pilot.click("#bottom-close")
            await pilot.pause(0.1)
            self.assertTrue(app.query_one("#bottom").has_class("hidden"))

    async def test_ctrl_q_keys_any_layout_autosave_and_the_tree(self):
        from nspace.ide.tui_keys import KeyWindow
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            # Ctrl+Q: a window of keys; the next key in the Russian layout (т is N) runs Go to File and closes it
            await pilot.press("ctrl+q")
            await pilot.pause(0.1)
            self.assertIsInstance(app.screen, KeyWindow)
            await pilot.press("т")
            await pilot.pause(0.2)
            self.assertEqual(type(app.screen).__name__, "Picker")
            await pilot.press("escape")
            # Esc closes it with nothing done
            await pilot.press("ctrl+q", "escape")
            await pilot.pause(0.1)
            self.assertNotIsInstance(app.screen, KeyWindow)
            # Ctrl+Q, B, 3: a bookmark; Ctrl+Q, 3 goes there
            ta.focus()
            ta.move_cursor((2, 0))
            await pilot.press("ctrl+q", "и", "3")          # и is B
            await pilot.pause(0.1)
            self.assertEqual(app._bm()["3"]["line"], 3)
            ta.move_cursor((0, 0))
            await pilot.press("ctrl+q", "3")
            await pilot.pause(0.2)
            self.assertEqual(app.active_editor().cursor_location[0], 2)
            # Ctrl+A in the Russian layout (ф) selects all; Ctrl+Y redoes
            ta = app.active_editor()
            ta.focus()
            await pilot.press("ctrl+ф")
            self.assertEqual(ta.selected_text, ta.text)
            ta.move_cursor((0, 0))
            await pilot.press(*"ab")
            await pilot.press("ctrl+z")
            text = ta.text
            await pilot.press("ctrl+y")
            self.assertNotEqual(ta.text, text)
            # autosave: a moment after the typing stops the file is on disk
            await pilot.pause(1.6)
            self.assertTrue((self.repo / "src/A.java").read_text().startswith("ab"))
            self.assertFalse(app.tabs[app.active].dirty)
            # F1: the keys; Esc closes
            await pilot.press("f1")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, KeyWindow)
            from nspace import __version__
            self.assertTrue(app.screen.rows.plain.lstrip().startswith(f"IDE {__version__}"))   # which code runs
            await pilot.press("escape")
            # the project tree keeps its open folders and the selected row
            app.action_toggle_tree("project")
            await pilot.pause(0.3)
            tree = app.query_one("#tree")
            src = next(n for n in tree.root.children if n.data and n.data["rel"] == "src")
            src.expand()
            await pilot.pause(0.3)
            tree.move_cursor(next(n for n in src.children if n.data and n.data["rel"] == "src/A.java"))
            await pilot.pause(0.1)
            await app.render_left()
            await pilot.pause(0.2)
            src = next(n for n in tree.root.children if n.data and n.data["rel"] == "src")
            self.assertTrue(src.is_expanded)
            self.assertEqual(tree.cursor_node.data["rel"], "src/A.java")

    async def test_indent_on_enter_and_the_completion_popup(self):
        from nspace.ide.tui_edit import Completion
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            ta = await self.open(app, pilot)
            ta.text = "class A {\n    void f() {}\n}\n"
            ta.move_cursor((1, 14))                         # between { and }
            await pilot.press("enter")
            self.assertEqual(ta.text.split("\n")[1:4], ["    void f() {", "        ", "    }"])
            self.assertEqual(ta.cursor_location, (2, 8))
            await pilot.press(*"int a;", "enter")
            self.assertEqual(ta.cursor_location, (3, 8))     # the same indent as the line above
            await pilot.press("}")                           # a closing bracket on an empty line steps back
            self.assertEqual(ta.document.get_line(3), "    }")

            async def complete(path, line, col, explicit=False):
                return {"items": [{"label": "length", "detail": "int"}, {"label": "lengthOf"}, {"label": "other"}]}
            app.core.complete = complete
            ta.text = "x = s.le"
            ta.move_cursor((0, 8))
            await app.action_complete()
            await pilot.pause(0.1)
            self.assertIsInstance(app.screen, Completion)
            ol = app.screen.query_one("OptionList")
            self.assertEqual(ol.option_count, 2)               # le: length, lengthOf
            x, y = ta.cursor_screen_offset
            self.assertEqual(ol.region.y, y + 1)                # under the word, not in the middle
            self.assertLessEqual(ol.region.height, 6)
            await pilot.press("n", "g", "t", "h", "O")       # typing goes on into the editor and narrows the list
            self.assertEqual(ol.option_count, 1)
            await pilot.press("enter")
            self.assertEqual(ta.text, "x = s.lengthOf")

    async def test_a_plugins_tui_py(self):
        d = self.tmp / "plug"
        d.mkdir()
        (d / "tui.py").write_text(
            "from textual.screen import Screen\n"
            "from textual.widgets import Static\n"
            "class S(Screen):\n"
            "    def compose(self):\n"
            "        yield Static('mine', id='mine')\n"
            "def activate(tui):\n"
            "    tui.screens.register('mine', title='Mine', key='6', create=lambda api, **a: S())\n"
            "    tui.commands.register('mine.hello', title='Mine: Hello', run=lambda who='you', **a: {'hello': who})\n"
            "    async def boom(**a):\n"
            "        raise RuntimeError('boom')\n"
            "    tui.commands.register('mine.boom', title='Mine: Boom', run=boom)\n"
            "    tui.commands.register('mine.pick', title='Mine: Pick', run=lambda **a: tui.ui.pick('P', lambda q: _rows(), "
            "lambda r, q: r, lambda r: boom()))\n"
            "async def _rows():\n"
            "    return ['one']\n")
        (d / "bad.py").write_text("def activate(tui):\n    raise ValueError('broken')\n")
        app = await self.app()
        async with app.run_test(size=(140, 40)) as pilot:
            app.plugins.load("mine", str(d / "tui.py"), "1")
            app.plugins.load("bad", str(d / "bad.py"), "1")                  # its error is its own
            self.assertIn("broken", app.plugins.loaded["bad"].error)
            self.assertEqual(await app.ide_command("ide.command", {"id": "mine.hello", "args": {"who": "agent"}}), {"hello": "agent"})
            self.assertNotIn(("6", "Mine", "plugin('screen:mine')"), app.panels())   # 6 is the visualizer's: Mine is in F1
            self.assertIn(("Mine", "", "screen:mine"), app.plugins.actions())
            app.action_plugin("command:mine.boom")                            # a plugin's error is not the IDE's end
            await pilot.pause(0.3)
            self.assertTrue(app.is_running)
            self.assertIn("boom", " ".join(str(n.message) for n in app._notifications))
            app.action_plugin("command:mine.pick")                            # nor in what its picker runs
            await pilot.pause(0.3)
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertTrue(app.is_running)
            await app.plugins.do("screen:mine")
            await pilot.pause(0.2)
            self.assertEqual(str(app.screen.query_one("#mine").render()), "mine")
            app.plugins.hide_screen()
            app.plugins.unload("mine")                                         # what it registered goes with it
            self.assertNotIn("mine", app.plugins.screens)
            self.assertNotIn("mine.hello", app.plugins.commands)


@unittest.skipUnless(HAVE_TEXTUAL, "needs textual")
class TuiPluginListTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_service_lists_the_plugins_tui_parts(self):
        from tests.helpers import make_service
        s, tmp = make_service()
        await s.start()
        try:
            names = {p["name"]: p["tui"] for p in s.plugins.tui_list()}
            for n in ("agents", "analysis", "terminal", "tickets", "visualizer"):
                self.assertTrue(names[n].endswith("tui.py"), n)
        finally:
            await s.stop()


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_TEXTUAL, "needs textual")
class SafetyNetTest(unittest.IsolatedAsyncioTestCase):
    """"сколько раз у меня это падало на элементарных операциях": an error in a handler, a callback or a worker is
    reported (tui.log, a notification) and the IDE goes on - Textual alone ends the app on any of them."""

    async def test_errors_of_handlers_and_workers_do_not_end_the_ide(self):
        import os
        from nspace.ide import tui_safety
        from nspace.ide.tui import IdeTui
        tmp = Path(tempfile.mkdtemp(prefix="nspace-tui-"))
        os.environ["NSPACE_TUI_SAFETY"] = "1"
        home = os.environ.get("NSPACE_HOME")
        os.environ["NSPACE_HOME"] = str(tmp / "home")                     # its tui.log: not the user's
        try:
            app = IdeTui(IdeCore(tmp / "ide"), [], connect=False)
            async with app.run_test(size=(100, 30)) as pilot:
                app.call_later(lambda: 1 / 0)                             # a callback of the app's own loop

                async def broken():
                    raise RuntimeError("worker broke")
                app.run_worker(broken())                                  # a worker (exit_on_error by default)
                app.query_one("#tabs").call_later(lambda: {}["missing"])  # a widget's loop
                await pilot.pause(0.3)
                self.assertTrue(app.is_running)
                self.assertIsNone(app._exception)
                said = " ".join(str(n.message) for n in app._notifications)
                for x in ("ZeroDivisionError", "worker broke", "KeyError"):
                    self.assertIn(x, said)
                app.query_one("#tabs").call_later(lambda: setattr(app, "_probe", 1))   # that loop still works
                await pilot.pause(0.1)
                self.assertEqual(getattr(app, "_probe", None), 1)
            self.assertIn("worker broke", (tmp / "home" / "logs" / "tui.log").read_text(encoding="utf-8"))
        finally:
            del os.environ["NSPACE_TUI_SAFETY"]
            if home is None:
                os.environ.pop("NSPACE_HOME", None)
            else:
                os.environ["NSPACE_HOME"] = home
            tui_safety.uninstall()
            shutil.rmtree(tmp, True)


@unittest.skipUnless(HAVE_TEXTUAL, "needs textual")
class NoFreezeTest(unittest.IsolatedAsyncioTestCase):
    """A window that asks the user, awaited where no key could reach it, froze the IDE (Queue a ticket, Esc did
    nothing): the agent's commands and an async choice of a picker run in workers; a prompt awaited in the IDE's own
    loop is an error, not a frozen IDE."""

    async def test_a_command_that_asks_the_user_answers_keys(self):
        from nspace.ide.tui import IdeTui, Prompt
        tmp = Path(tempfile.mkdtemp(prefix="nspace-tui-"))
        try:
            core = IdeCore(tmp / "ide")
            results = []

            async def view_result(cid, result):
                results.append((cid, result))
            core.view_result = view_result
            app = IdeTui(core, [], connect=False)
            async with app.run_test(size=(100, 30)) as pilot:
                # the agent: Send to the Chat with no text - it asks for the text
                app.on_core("agent.command", {"id": "c1", "command": "ide.command", "args": {"id": "agents.chat.send"}})
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, Prompt)
                await pilot.press("escape")
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, Prompt)
                # a picker whose choice is async and asks again: the second window gets its keys too
                async def src(q):
                    return [{"t": "one"}]

                async def take(x):
                    v = await app.plugins.loaded["agents"].api.ui.prompt("again?", "")
                    results.append(("take", v))
                app._pick("pick", src, lambda x, q: x["t"], take, allow_empty=True)
                await pilot.pause(0.3)
                await pilot.press("enter")
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, Prompt)
                await pilot.press(*"yes", "enter")
                await pilot.pause(0.3)
                self.assertIn(("take", "yes"), results)
                # awaited in the IDE's own loop: an error at once, not a freeze
                async def in_app_loop():
                    try:
                        await app.plugins.loaded["agents"].api.ui.prompt("never", "")
                    except RuntimeError as e:
                        results.append(("refused", str(e)))
                app.call_later(in_app_loop)
                await pilot.pause(0.3)
                self.assertTrue(any(r[0] == "refused" for r in results))
                self.assertNotIsInstance(app.screen, Prompt)
        finally:
            shutil.rmtree(tmp, True)


class DiffViewScrollTest(unittest.IsolatedAsyncioTestCase):
    async def test_long_lines_scroll_sideways(self):
        """"в режиме дифа отсутствует нижний скролл": a long line - a horizontal scrollbar, Left / Right move along it."""
        from textual.app import App

        from nspace.ide.tui_notes import DiffView, diff_rows

        class A(App):
            def compose(self):
                rows, h = diff_rows("a\n" + "x " * 200 + "\nb\n", "a\n" + "x " * 200 + "END\nb\n", "old", "new")
                yield DiffView(rows, h, id="d")
        app = A()
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause(0.2)
            d = app.query_one("#d", DiffView)
            d.focus()
            self.assertGreater(d.max_scroll_x, 300)
            self.assertTrue(d.show_horizontal_scrollbar)
            await pilot.press("right", "right")
            await pilot.pause(0.1)
            self.assertEqual(d.scroll_x, 16)
            await pilot.press("left")
            await pilot.pause(0.1)
            self.assertEqual(d.scroll_x, 8)


class DiffRulerTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_changes_are_on_the_vertical_scrollbar(self):
        """"на скролл-баре вертикальном цветом должны быть отражены места изменений": a change near the top (blue), an
        added line near the end (green) - their colors on the scrollbar's track at their places, the thumb on top."""
        from textual.app import App

        from nspace.ide.tui_notes import RULER, DiffView, diff_rows

        old = [f"line {i}" for i in range(200)]
        new = list(old)
        new[5] = "changed"
        new.insert(190, "added")

        class A(App):
            def compose(self):
                rows, h = diff_rows("\n".join(old), "\n".join(new), "old", "new")
                yield DiffView(rows, h, id="d")
        app = A()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.pause(0.2)
            d = app.query_one("#d", DiffView)
            bar = d.vertical_scrollbar
            self.assertTrue(d.show_vertical_scrollbar)
            from rich.console import Console

            def colors():
                con = Console(width=1, height=bar.size.height, color_system="truecolor")
                segs = list(con.render(bar.render(), con.options.update(height=bar.size.height, width=1)))
                return [x.style.bgcolor.get_truecolor().hex if x.style and x.style.bgcolor else None
                        for x in segs if x.text and x.text != "\n"]
            # at the top the thumb is over the change: the addition below is seen; at the end, the other way
            top = colors()
            self.assertIn(RULER["add"], top)
            self.assertIsNone(top[0])                                     # the thumb, not painted over
            d.scroll_to(y=d.max_scroll_y, animate=False)
            await pilot.pause(0.1)
            end = colors()
            self.assertIn(RULER["mod"], end)
            self.assertNotIn(RULER["add"], end[:3])
