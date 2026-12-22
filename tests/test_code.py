import pytest
import asyncio
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from nspace.code.languages import LanguageSpec, ServerLaunch
from nspace.web.server import make_app
from tests.helpers import make_service

HAVE_TS = all(__import__("importlib").util.find_spec(m) for m in ("tree_sitter", "tree_sitter_java", "tree_sitter_kotlin"))
FAKE = str(Path(__file__).with_name("fake_lsp.py"))


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


def make_repo(tmp: Path) -> tuple[Path, Path]:
    r = tmp / "repo"
    (r / "src").mkdir(parents=True)
    sh(r, "git", "init", "-q", "-b", "main")
    sh(r, "git", "config", "user.email", "t@t")
    sh(r, "git", "config", "user.name", "t")
    (r / "src/Base.java").write_text("class Base {\n  void run(int x) {}\n}\n")
    (r / "src/Child.java").write_text("class Child extends Base {\n  void run(int y) { helper(); }\n  void helper() {}\n}\n")
    (r / "README.md").write_text("# Title\n## Section\n")
    sh(r, "git", "add", ".")
    sh(r, "git", "commit", "-qm", "init")
    wt = tmp / "wt"
    sh(r, "git", "worktree", "add", "-q", "-b", "feat", str(wt))
    (wt / "src/Child.java").write_text("class Child extends Base {\n  void run(int y) { helper(); helper(); }\n  void helper() {}\n}\n")
    sh(wt, "git", "commit", "-qam", "feat")
    (wt / "src/Kid.kt").write_text("class Kid : Child() {\n  fun helper2() {}\n}\n")
    return r, wt


@unittest.skipUnless(HAVE_TS and shutil.which("git"), "needs git and tree-sitter grammars")
class CodeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"code": {"parse_workers": 0, "poll_seconds": 3600, "first_sync_wait": 10}})
        await self.s.start()
        self.code = self.s.code
        self.repo, self.wt = make_repo(self.tmp)

    async def asyncTearDown(self):
        await self.s.stop()

    async def ready(self, *roots):
        for _ in range(400):
            st = await self.code.status()
            byroot = {w["root"]: w for w in st["workspaces"]}
            if all(byroot.get(os.path.normcase(os.path.realpath(r)), {}).get("ready") for r in roots):
                return st
            await asyncio.sleep(0.05)
        self.fail(f"not indexed: {st}")

    async def q(self, **p):
        return await self.code.query(p)

    async def test_shared_index_and_worktree_delta(self):
        res = await self.code.open(str(self.repo))
        self.assertTrue(res["main"])
        st = await self.ready(self.repo, self.wt)            # the other worktree was registered too
        ws = {Path(w["root"]).name: w for w in st["workspaces"]}
        self.assertEqual(ws["repo"]["delta"], 0)
        self.assertEqual(ws["wt"]["delta"], 2)               # Child.java changed by a commit, Kid.kt untracked
        self.assertEqual(ws["wt"]["blobs"], 5)               # 3 baseline contents + 2 of the delta, shared
        main_hits = await self.q(workspace=str(self.repo), kind="text", query="helper()")
        wt_hits = await self.q(workspace=str(self.wt), kind="text", query="helper()")
        self.assertEqual((main_hits["source"], len(main_hits["rows"])), ("index", 2))
        self.assertEqual(len(wt_hits["rows"]), 3)
        self.assertEqual((await self.q(workspace=str(self.repo), kind="classes", query="Kid"))["rows"], [])
        kid = await self.q(workspace=str(self.wt), kind="classes", query="Kid")
        self.assertEqual(kid["rows"][0]["path"], "src/Kid.kt")
        # positions: the word under the cursor, an index-based hierarchy (no language server for java here)
        self.s.languages.languages["java"].server = None
        h = await self.q(file=str(self.wt / "src/Child.java"), kind="hierarchy", line=1, col=8)
        self.assertEqual(h["query"], "Child")
        self.assertEqual({(r["name"], r["direction"]) for r in h["rows"]}, {("Base", "Parents"), ("Kid", "Children")})
        par = await self.q(file=str(self.wt / "src/Child.java"), kind="parent", line=2, col=9)
        self.assertEqual([(r["name"], r["path"]) for r in par["rows"]], [("run", "src/Base.java")])   # overridden method
        u = await self.q(file=str(self.wt / "src/Child.java"), kind="usages", line=3, col=9)
        cats = {g["category"]: g["count"] for g in u["groups"]}
        self.assertEqual(cats, {"Declaration": 1, "Calls": 2})
        self.assertEqual(u["groups"][1]["files"][0]["containers"][0]["container"], "Child.run")
        s = await self.q(file=str(self.wt / "src/Child.java"), kind="structure")
        self.assertEqual([r["name"] for r in s["rows"]], ["Child", "run", "helper"])
        # File Structure shows visibility (as IDEA): Java's default is package-private
        self.assertEqual([(r["name"], r.get("vis"), r.get("sub")) for r in s["rows"]],
                         [("Child", "package", "class"), ("run", "package", "method"), ("helper", "package", "method")])
        nxt = await self.q(file=str(self.wt / "src/Child.java"), kind="next", line=2)
        self.assertEqual(nxt["rows"][0]["name"], "helper")
        # a side of a diff (the file at HEAD, at a commit): the members of the given text, not of the file on disk
        old = "class Child {\n\n  void before() {}\n  void run() {}\n}\n"
        s = await self.q(file=str(self.wt / "src/Child.java"), kind="structure", text=old)
        self.assertEqual([(r["name"], r["line"]) for r in s["rows"]], [("Child", 1), ("before", 3), ("run", 4)])
        nxt = await self.q(file=str(self.wt / "src/Child.java"), kind="next", line=3, text=old)
        self.assertEqual(nxt["rows"][0]["name"], "run")
        md = await self.q(file=str(self.repo / "README.md"), kind="structure")
        self.assertEqual([r["name"] for r in md["rows"]], ["Title", "Section"])
        files = await self.q(workspace=str(self.wt), kind="files", query="kid")
        self.assertEqual(files["rows"][0]["path"], "src/Kid.kt")

    async def test_incremental_edits_overlay_baseline_move_and_gc(self):
        self.code.cfg["watch"] = False        # the explicit `changed` / `poll` paths, without the watcher racing them
        await self.code.open(str(self.repo))
        await self.ready(self.repo, self.wt)
        # an unsaved editor buffer
        f = str(self.repo / "src/Base.java")
        await self.code.overlay(f, "class Base {\n  void run(int x) {}\n  void unsaved() {}\n}\n")
        self.assertEqual([r["name"] for r in (await self.q(file=f, kind="structure"))["rows"]], ["Base", "run", "unsaved"])
        self.assertEqual(len((await self.q(workspace=str(self.repo), kind="text", query="unsaved"))["rows"]), 1)
        await self.code.overlay(f, None)
        # saved edit -> incremental sync of that path only
        Path(f).write_text("class Base {\n  void run(int x) {}\n  void saved() {}\n}\n")
        res = await self.code.changed([f])
        self.assertEqual(res[0]["changed"], ["src/Base.java"])
        await self.ready(self.repo)
        self.assertEqual(len((await self.q(workspace=str(self.repo), kind="symbols", query="saved"))["rows"]), 1)
        self.assertEqual((await self.q(workspace=str(self.wt), kind="symbols", query="saved"))["rows"], [])
        # the baseline moves: main commits; the old-branch worktree keeps its own Base.java through its delta
        sh(self.repo, "git", "commit", "-qam", "saved")
        await self.code.poll()
        await self.ready(self.repo, self.wt)
        st = {Path(w["root"]).name: w for w in (await self.code.status())["workspaces"]}
        self.assertEqual(st["repo"]["delta"], 0)
        self.assertEqual(st["wt"]["delta"], 3)
        self.assertEqual((await self.q(workspace=str(self.wt), kind="symbols", query="saved"))["rows"], [])
        # the worktree is removed: its delta and blobs nobody uses go away
        sh(self.repo, "git", "worktree", "remove", "--force", str(self.wt))
        self.code.cfg["gc_grace_hours"] = 0
        await self.code.gc()
        st = await self.code.status()
        self.assertEqual([Path(w["root"]).name for w in st["workspaces"]], ["repo"])
        self.assertEqual(st["workspaces"][0]["blobs"], 3)

    async def test_a_declaration_and_a_private_members_usages_need_no_server(self):
        """"no definition for" on a constructor's own declaration, Find Usages of a private field in seconds: the caret on
        a declaration - the declaration itself (the IDE shows its usages); a private member - its file only."""
        (self.repo / "src/Box.java").write_text(
            "class Box {\n  private int size;\n  Box(int s) { size = s; }\n  int get() { return this.size + size; }\n}\n"
            "class Other { int size; int f(Box b) { return size; } }\n")
        await self.code.open(str(self.repo))
        await self.ready(self.repo)
        f = str(self.repo / "src/Box.java")
        d = await self.q(file=f, kind="definition", line=3, col=4)              # on the constructor's name
        self.assertEqual([(r["line"], r["col"], r["kind"]) for r in d["rows"]], [(3, 3, "method")])
        self.assertEqual(d["source"], "index")
        u = await self.q(file=f, kind="usages", line=2, col=16)                 # the private field's declaration
        self.assertEqual(u["source"], "refs")                                    # our index of references
        self.assertEqual([r["line"] for r in u["rows"]], [2, 3, 4, 4])           # not Other.size on line 6
        self.assertEqual(u["rows"][0]["category"], "Declaration")
        # a member others see (Other.size is not private): not the file-local shortcut
        o = await self.q(file=f, kind="usages", line=6, col=21, lsp=False)
        self.assertNotIn("private", str(o.get("timing")))

    async def test_rg_fallback_before_the_index(self):
        # a workspace that is registered but not synced yet: text search goes to rg / git grep
        await self.code.open(str(self.repo), sync=False)
        res = await self.q(workspace=str(self.repo), kind="text", query="helper", index_only=False)
        self.assertIn(res["source"], ("rg", "git grep"))
        self.assertFalse(res["ready"])
        self.assertEqual(len(res["rows"]), 2)
        self.assertEqual(res["rows"][0]["col"], 21)

    async def test_lsp_language_plugin(self):
        self.s.languages.register(LanguageSpec("java", (".java",), "java", ("tree_sitter_java", "language"),
                                               lambda root, data: ServerLaunch([sys.executable, FAKE])), "test")
        await self.code.open(str(self.repo))
        await self.ready(self.repo)
        f = str(self.repo / "src/Child.java")
        d = await self.q(file=f, kind="definition", line=1, col=22)           # Base in "extends Base"
        self.assertEqual(d["source"], "lsp")
        self.assertEqual((d["rows"][0]["path"], d["rows"][0]["line"], d["rows"][0]["text"]), ("src/Base.java", 1, "class Base {"))
        u = await self.q(file=f, kind="usages", line=3, col=9)
        self.assertEqual(u["source"], "refs")            # Java's usages: our index of references, not the server
        self.assertEqual({g["category"] for g in u["groups"]}, {"Declaration", "Calls"})
        h = await self.q(file=f, kind="hierarchy", line=1, col=8)
        self.assertEqual(h["source"], "lsp")
        self.assertEqual([(r["name"], r["direction"]) for r in h["rows"]], [("Base", "Parents")])
        c = await self.q(file=f, kind="calls", line=3, col=9)
        self.assertEqual(c["rows"][0]["direction"], "Incoming")
        # an unsaved change goes to the server before the request
        await self.code.overlay(f, "class Child extends Base {\n  void brandNew() {}\n}\n")
        s = await self.q(file=f, kind="structure")
        self.assertEqual((s["source"], [r["name"] for r in s["rows"]]), ("lsp", ["Child", "brandNew"]))
        st = await self.code.status()
        self.assertEqual(st["lsp"][0]["state"], "ready")
        # the server dies: the index answers
        for e in list(self.code.pool.entries.values()):
            e.client.proc.kill()
        await asyncio.sleep(0.2)
        await self.code.overlay(f, None)
        d = await self.q(file=f, kind="definition", line=1, col=22)
        self.assertEqual(d["source"], "index")
        self.assertEqual(d["rows"][0]["path"], "src/Base.java")

    async def test_files_outside_git_do_not_run_git_on_every_request(self):
        loose = self.tmp / "loose"
        loose.mkdir()
        (loose / "a.txt0").write_text("x\n")
        f = str(loose / "a.txt0")
        from nspace.code import git as G
        calls = []
        orig = G.worktree_info

        async def counted(p):
            calls.append(p)
            return await orig(p)
        G.worktree_info = counted
        try:
            for _ in range(5):
                with self.assertRaises(ValueError):
                    await self.code.hover({"file": f, "line": 1, "col": 1})
        finally:
            G.worktree_info = orig
        self.assertEqual(len(calls), 1)
        msg = G.explain("fatal: detected dubious ownership in repository at 'G:/p/x'\n'G:/p/x' is owned by: ...")
        self.assertIn("git config --global --add safe.directory G:/p/x", msg)

    async def test_completion_hover_diagnostics(self):
        f = str(self.repo / "src/Child.java")
        await self.code.open(str(self.repo))
        await self.ready(self.repo)
        # no language server: names from the index, the declaration line as documentation
        c = await self.code.complete({"file": f, "line": 2, "col": 25})        # "  void run(int y) { help|er"
        self.assertEqual(c["source"], "index")
        await self.code.overlay(f, "class Child extends Base {\n  void run(int y) { hel }\n  void helper() {}\n}\n")
        c = await self.code.complete({"file": f, "line": 2, "col": 24})
        self.assertEqual((c["source"], c["prefix"]), ("index", "hel"))
        self.assertEqual([i["label"] for i in c["items"]], ["helper"])
        h = await self.code.hover({"file": f, "line": 1, "col": 22})
        self.assertIn("class Base", h["markdown"])
        # occurrences without a server: a local in its method only (another method's same name is not it), a field
        # in the whole file
        await self.code.overlay(f, "class Child extends Base {\n  int n;\n  void a() { int k = n; k++; }\n"
                                   "  void b() { int k = 0; n = k; }\n}\n")
        o = await self.code.highlight({"file": f, "line": 3, "col": 18})            # k in a()
        self.assertEqual((o["source"], o["word"], [r[:2] for r in o["rows"]]), ("scope", "k", [[3, 18], [3, 25]]))
        o = await self.code.highlight({"file": f, "line": 3, "col": 22})            # n: the field
        self.assertEqual([r[:2] for r in o["rows"]], [[2, 7], [3, 22], [4, 25]])
        self.assertEqual((await self.code.highlight({"file": f, "line": 4, "col": 22}))["rows"], [])   # on 0
        await self.code.overlay(f, "class Child extends Base {\n  void run(int y) { hel }\n  void helper() {}\n}\n")
        # with the server: its items, its hover, its diagnostics as events
        self.s.languages.register(LanguageSpec("java", (".java",), "java", ("tree_sitter_java", "language"),
                                               lambda root, data: ServerLaunch([sys.executable, FAKE])), "test")
        got = []
        self.s.bus.subscribe("code.diagnostics", lambda ev: got.append(ev["data"]))
        c = await self.code.complete({"file": f, "line": 2, "col": 24, "explicit": True})
        self.assertEqual(c["source"], "lsp")
        self.assertIn("helper", [i["label"] for i in c["items"]])
        self.assertEqual(c["items"][0]["kind"], "method")
        h = await self.code.hover({"file": f, "line": 1, "col": 22})
        self.assertEqual(h, {"source": "lsp", "markdown": "**Base** hover"})
        o = await self.code.highlight({"file": f, "line": 1, "col": 22})            # the server's, its kinds
        self.assertEqual(o, {"source": "lsp", "word": "Base", "rows": [[1, 22, 1, 23, "w"]]})
        await self.code.overlay(f, "class Child extends Base {\n  void oops() {}\n}\n")   # typing reaches the server
        for _ in range(100):
            if got and got[-1]["items"]:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(os.path.normcase(os.path.realpath(got[-1]["path"])), os.path.normcase(os.path.realpath(f)))
        self.assertEqual({k: got[-1]["items"][0][k] for k in ("line", "col", "end_col", "severity")},
                         {"line": 2, "col": 8, "end_col": 12, "severity": "error"})
        self.assertEqual((await self.code.diagnostics(f))[0]["message"], "oops is not allowed")

    @unittest.skipUnless(__import__("importlib").util.find_spec("watchfiles"), "needs watchfiles")
    async def test_file_watching(self):
        await self.code.open(str(self.repo))
        await self.ready(self.repo, self.wt)
        (self.repo / "src/Watched.java").write_text("class Watched {}\n")      # no `changed` call: the watcher sees it
        for _ in range(100):
            if (await self.q(workspace=str(self.repo), kind="classes", query="Watched"))["rows"]:
                break
            await asyncio.sleep(0.1)
        else:
            self.fail("the new file was not picked up")
        sh(self.repo, "git", "add", ".")
        sh(self.repo, "git", "commit", "-qm", "watched")                       # the baseline moves
        for _ in range(100):
            st = {Path(w["root"]).name: w for w in (await self.code.status())["workspaces"]}
            if st["repo"]["delta"] == 0 and st["wt"]["delta"] == 3:
                break
            await asyncio.sleep(0.1)
        else:
            self.fail(f"baseline move not picked up: {st}")

    async def test_http_api(self):
        client = TestClient(TestServer(make_app(self.s)))
        await client.start_server()
        try:
            r = await client.post("/api/code/workspaces", json={"path": str(self.repo)})
            self.assertEqual(r.status, 202)
            await self.ready(self.repo)
            r = await client.get("/api/code/query", params={"workspace": str(self.repo), "kind": "classes", "query": "chi"})
            j = await r.json()
            self.assertEqual(j["rows"][0]["name"], "Child")
            r = await client.post("/api/code/query", json={"file": str(self.repo / "src/Child.java"), "kind": "usages",
                                                           "line": 3, "col": 9})
            self.assertIn("groups", await r.json())
            r = await client.get("/api/code/status")
            self.assertEqual(len((await r.json())["workspaces"]), 2)
            r = await client.post("/api/tools/code_query", json={"arguments": {"workspace": str(self.repo), "kind": "text", "query": "Base"}})
            self.assertGreater(len((await r.json())["result"]["rows"]), 0)
        finally:
            await client.close()


@unittest.skipUnless(HAVE_TS, "needs tree-sitter grammars")
class PlainFolderTest(unittest.IsolatedAsyncioTestCase):
    """A folder without git is a project too: indexed from disk, edits and new files picked up."""

    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"code": {"parse_workers": 0, "poll_seconds": 3600, "first_sync_wait": 10}})
        await self.s.start()
        self.code = self.s.code
        self.dir = self.tmp / "Plain Folder"
        (self.dir / "src").mkdir(parents=True)
        (self.dir / "src/Base.java").write_text("class Base {\n  void run(int x) {}\n}\n")
        (self.dir / "src/Child.java").write_text("class Child extends Base {\n  void helper() {}\n}\n")
        (self.dir / "build").mkdir()
        (self.dir / "build/Gen.java").write_text("class Generated {}\n")          # build output: not indexed

    async def asyncTearDown(self):
        await self.s.stop()

    async def wait_for(self, kind, query, n=1):
        for _ in range(100):
            rows = (await self.code.query({"workspace": str(self.dir), "kind": kind, "query": query}))["rows"]
            if len(rows) >= n and (kind != "classes" or all("name" in r for r in rows)):   # not the files' fallback
                return rows
            await asyncio.sleep(0.1)
        self.fail(f"{kind} {query!r}: not found")

    async def test_tla_plus(self):
        """TLA+ without a grammar or a server: its definitions in the index - Ctrl+B, usages, structure, Go to Symbol;
        PlusCal in its comment too."""
        spec = (self.dir / "spec")
        spec.mkdir()
        (spec / "Counter.tla").write_text(
            "---- MODULE Counter ----\nEXTENDS Naturals\nCONSTANT N\nVARIABLES x\n"
            "(* --algorithm counter\nvariables y = 0;\nbegin\n  inc: y := y + 1;\nend algorithm; *)\n"
            "Helper(a) == a + 1\nInit == x = 0\nNext == x' = Helper(x) /\\ x < N\n====\n", encoding="utf-8")
        await self.code.open(str(self.dir))
        rows = await self.wait_for("symbols", "Helper")
        self.assertEqual((rows[0]["path"], rows[0]["line"], rows[0]["kind"]), ("spec/Counter.tla", 10, "method"))
        f = str(spec / "Counter.tla")
        d = await self.code.query({"file": f, "kind": "definition", "line": 12, "col": 15})         # Helper(x) in Next
        self.assertEqual([(r["path"], r["line"]) for r in d["rows"]], [("spec/Counter.tla", 10)])
        u = await self.code.query({"file": f, "kind": "usages", "line": 4, "col": 11})               # the variable x
        cats = {(r["line"], r["col"]): r.get("category") for r in u["rows"]}
        self.assertEqual(cats.get((12, 9)), "Writes")                                                # x' = ...
        self.assertEqual(cats.get((4, 11)), "Declaration")
        s = await self.code.query({"file": f, "kind": "structure"})
        self.assertEqual([r["name"] for r in s["rows"]], ["Counter", "N", "x", "counter", "y", "inc", "Helper", "Init", "Next"])

    async def test_plain_folder(self):
        res = await self.code.open(str(self.dir))
        self.assertTrue(res["main"])
        rows = await self.wait_for("classes", "Chi")
        self.assertEqual((rows[0]["name"], rows[0]["path"]), ("Child", "src/Child.java"))   # the file's real letter case
        # names as IDEA matches them (CamelHumps): capitals go to word starts
        for n in ("RaftManager", "ClusterManagementApi"):
            (self.dir / f"src/{n}.java").write_text(f"class {n} {{}}\n")
        await self.code.changed([str(self.dir / "src/RaftManager.java"), str(self.dir / "src/ClusterManagementApi.java")])
        rows = await self.wait_for("classes", "CMA")
        self.assertEqual([r["name"] for r in rows], ["ClusterManagementApi"])
        rows = await self.wait_for("classes", "RMana")
        self.assertEqual([r["name"] for r in rows], ["RaftManager"])
        self.assertEqual((await self.code.query({"workspace": str(self.dir), "kind": "classes", "query": "Generated"}))["rows"], [])
        s = await self.code.query({"file": str(self.dir / "src/Child.java"), "kind": "structure"})
        self.assertEqual([r["name"] for r in s["rows"]], ["Child", "helper"])
        # a saved edit through the frontend
        (self.dir / "src/Base.java").write_text("class Base {\n  void renamed() {}\n}\n")
        await self.code.changed([str(self.dir / "src/Base.java")])
        await self.wait_for("symbols", "renamed")
        # a new file nobody reported: the watcher (or the poll) finds it
        (self.dir / "src/Fresh.java").write_text("class Fresh {}\n")
        if not self.code.watching():
            await self.code.poll()
        await self.wait_for("classes", "Fresh")
        # a file opened on the fly outside any project does not make its folder a project
        other = self.tmp / "loose"
        other.mkdir()
        (other / "x.java").write_text("class X {}\n")
        with self.assertRaises(ValueError):
            await self.code.query({"file": str(other / "x.java"), "kind": "structure", "lsp": False})


@unittest.skipUnless(HAVE_TS, "needs tree-sitter grammars")
class ModifiersTest(unittest.TestCase):
    """The visibility marks of File Structure: explicit modifiers and the implicit ones of each language."""

    def test_java_and_kotlin(self):
        from nspace.code import treesitter as T
        T._grammars.setdefault(".java", ("tree_sitter_java", "language"))
        T._grammars.setdefault(".kt", ("tree_sitter_kotlin", "language"))
        java = ("public class A {\n  private int x; protected static final String Y = \"\"; int z;\n  public A() {}\n"
                "  @Override private static void f() {}\n  interface I { void g(); }\n  enum E { Q }\n}\n")
        rows = T.symbols("A.java", java)
        got = {r["name"]: (r["vis"], r["sub"], r["mods"]) for r in reversed(rows)}       # the first of a name wins
        self.assertEqual(got["A"][:2], ("public", "class"))
        self.assertEqual([r["sub"] for r in rows if r["name"] == "A"], ["class", "constructor"])
        self.assertEqual(got["x"][0], "private")
        self.assertEqual(got["Y"], ("protected", "field", ["protected", "static", "final"]))
        self.assertEqual(got["z"][0], "package")
        self.assertEqual(got["f"], ("private", "method", ["private", "static"]))      # no annotations among them
        self.assertEqual(got["I"][1], "interface")
        self.assertEqual(got["g"][0], "public")                                       # a member of an interface
        self.assertEqual(got["E"][1], "enum")
        kt = {r["name"]: r["vis"] for r in T.symbols("K.kt", "class K { private val a = 1\n internal fun b() {}\n fun c() {} }")}
        self.assertEqual(kt, {"K": "public", "a": "private", "b": "internal", "c": "public"})


@unittest.skipUnless(shutil.which("pyright-langserver") or shutil.which("basedpyright-langserver"), "no Pyright")
@pytest.mark.slow
class PythonLanguageTest(unittest.IsolatedAsyncioTestCase):
    """"давай установим lsp сервер для питона и сделаем языковой плагин": the index and Pyright for .py files."""

    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"code": {"parse_workers": 0, "poll_seconds": 3600, "first_sync_wait": 10},
                                         "plugins": {"lang_python": {"server": True}}})
        await self.s.start()
        self.code = self.s.code
        self.dir = self.tmp / "py"
        (self.dir / "pkg").mkdir(parents=True)
        (self.dir / "pkg/__init__.py").write_text("")
        (self.dir / "pkg/base.py").write_text("class RaftManager:\n    def start(self, n: int) -> int:\n        return n\n")
        (self.dir / "pkg/use.py").write_text("from pkg.base import RaftManager\n\n\ndef go():\n    return RaftManager().start(1)\n")

    async def asyncTearDown(self):
        await self.s.stop()

    async def test_index_and_pyright(self):
        await self.code.open(str(self.dir))
        for _ in range(200):
            rows = (await self.code.query({"workspace": str(self.dir), "kind": "classes", "query": "RMana"}))["rows"]
            if rows and "name" in rows[0]:
                break
            await asyncio.sleep(0.1)
        self.assertEqual((rows[0]["name"], rows[0]["path"]), ("RaftManager", "pkg/base.py"))
        f = str(self.dir / "pkg/use.py")
        d = {}
        for _ in range(120):                                       # the server starts and analyses the folder
            d = await self.code.query({"file": f, "kind": "definition", "line": 5, "col": 30})   # start
            if d.get("source") == "lsp" and d.get("rows"):
                break
            await asyncio.sleep(0.5)
        self.assertEqual(d["source"], "lsp")
        self.assertEqual((d["rows"][0]["path"], d["rows"][0]["line"]), ("pkg/base.py", 2))
        u = await self.code.query({"file": str(self.dir / "pkg/base.py"), "kind": "usages", "line": 1, "col": 7})
        self.assertEqual(u["source"], "lsp")
        self.assertEqual({(r["path"], r["line"], r["category"]) for r in u["rows"] if r["path"] == "pkg/use.py"},
                         {("pkg/use.py", 1, "Imports and packages"), ("pkg/use.py", 5, "Calls")})
