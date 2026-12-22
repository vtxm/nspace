"""Find Usages from our own index of references (nspace.code.refs, javarefs): resolved through imports, types, their
bases and generics - code only, never comments, strings or other files; a worktree's delta and an unsaved buffer
count; a benchmark on a generated project."""
import asyncio
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path

import pytest

from tests.helpers import make_service

HAVE_TS = all(__import__("importlib").util.find_spec(m) for m in ("tree_sitter", "tree_sitter_java"))


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


FILES = {
    "src/a/Item.java": """package a;

public class Item {
    public String name() { return ""; }
    public int id() { return 0; }
    public static Item of(String s) { return new Item(); }
}
""",
    "src/a/Other.java": """package a;

public class Other {
    public String name() { return ""; }
}
""",
    "src/a/Sub.java": """package a;

public class Sub extends Item {
    @Override public String name() { return "s"; }
}
""",
    "src/a/Svc.java": """package a;

import java.util.concurrent.CompletableFuture;

public interface Svc {
    String title();
    CompletableFuture<Item> load(int id);
}
""",
    "src/a/SvcImpl.java": """package a;

import java.util.concurrent.CompletableFuture;

public class SvcImpl implements Svc {
    @Override public String title() { return ""; }
    @Override public CompletableFuture<Item> load(int id) { return null; }
}
""",
    "src/a/Tables.java": """package a;

public class Tables {
    public void table(int id) {}
    public void table(String name) {}
}
""",
    "src/b/Use.java": """package b;

import a.Item;
import a.Other;
import a.Sub;
import a.Svc;
import a.SvcImpl;
import a.Tables;
import java.util.List;
import java.util.Map;

class Use {
    Item item; Other other; List<Item> items; Map<String, Item> byName;
    // item.name() in a comment
    String s = "item.name()";

    void f(Svc svc, Tables t, SvcImpl impl) {
        item.name();
        other.name();
        items.get(0).name();
        for (Item i : items) i.name();
        items.forEach(x -> x.name());
        items.stream().map(x -> x.name()).filter(n -> n.isEmpty());
        byName.values().stream().filter(x -> x.name() != null);
        svc.load(1).thenApply(x -> x.name());
        Item.of("q").name();
        var v = new Item(); v.name();
        new Sub().name();
        t.table(1);
        t.table("x");
        t.table(item.id());
        svc.title();
        impl.title();
    }
}
""",
    "README.md": "Call item.name() to get the name.\n",
    "notes.txt": "name() everywhere\n",
}


def line_of(text: str, needle: str, nth: int = 1) -> int:
    n = 0
    for i, line in enumerate(text.split("\n"), 1):
        if needle in line:
            n += 1
            if n == nth:
                return i
    raise AssertionError(needle)


@unittest.skipUnless(HAVE_TS and shutil.which("git"), "needs git and the Java grammar")
class RefsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"code": {"parse_workers": 0, "poll_seconds": 3600, "first_sync_wait": 10}})
        await self.s.start()
        self.code = self.s.code
        r = self.repo = self.tmp / "repo"
        r.mkdir()
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "t")
        for p, text in FILES.items():
            (r / p).parent.mkdir(parents=True, exist_ok=True)
            (r / p).write_text(text)
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "init")

    async def asyncTearDown(self):
        await self.s.stop()

    async def ready(self, *roots):
        for _ in range(400):
            st = await self.code.status()
            byroot = {w["root"]: w for w in st["workspaces"]}
            if all(byroot.get(os.path.normcase(os.path.realpath(r)), {}).get("ready") for r in roots):
                return
            await asyncio.sleep(0.05)
        self.fail("not indexed")

    async def usages(self, root, rel, needle, word, nth=1):
        text = (Path(root) / rel).read_text()
        line = line_of(text, needle, nth)
        col = text.split("\n")[line - 1].index(word) + 1
        r = await self.code.query({"workspace": str(root), "kind": "usages", "file": str(Path(root) / rel),
                                   "line": line, "col": col})
        return r, {(x["path"], x["line"], x["category"]) for x in r["rows"]}

    async def test_usages_are_resolved_references_only(self):
        await self.code.open(str(self.repo))
        await self.ready(self.repo)
        use = FILES["src/b/Use.java"]
        U = "src/b/Use.java"

        def at(needle, cat="Calls", nth=1):
            return (U, line_of(use, needle, nth), cat)
        r, got = await self.usages(self.repo, "src/a/Item.java", "public String name()", "name")
        self.assertEqual(r["source"], "refs")
        calls = {x for x in got if x[2] == "Calls"}
        self.assertEqual(calls, {at("item.name();"), at("items.get(0).name()"), at("i.name();"), at("x -> x.name());"),
                                 at("map(x -> x.name())"), at("filter(x -> x.name()"), at("thenApply(x -> x.name())"),
                                 at('Item.of("q").name()'), at("v.name();")})
        self.assertIn(at("new Sub().name()", "Calls of overriding methods"), got)
        self.assertIn(("src/a/Item.java", 4, "Declaration"), got)
        paths = {x[0] for x in got}
        self.assertFalse(paths & {"README.md", "notes.txt", "src/a/Other.java"})          # text, another class's name()
        self.assertNotIn(line_of(use, "other.name();"), {x[1] for x in got if x[0] == U})
        self.assertNotIn(line_of(use, "in a comment"), {x[1] for x in got if x[0] == U})
        self.assertNotIn(line_of(use, 'String s = "'), {x[1] for x in got if x[0] == U})
        self.assertFalse([x for x in got if x[2].startswith("Not resolved")])

        # overloads of the same arity: by the arguments' types
        _, got = await self.usages(self.repo, "src/a/Tables.java", "table(int id)", "table")
        self.assertEqual({x for x in got if x[2] == "Calls"}, {at("t.table(1);"), at("t.table(item.id());")})
        _, got = await self.usages(self.repo, "src/a/Tables.java", "table(String name)", "table")
        self.assertEqual({x for x in got if x[2] == "Calls"}, {at('t.table("x");')})

        # an implementation's method: its calls, and those through the interface it implements
        _, got = await self.usages(self.repo, "src/a/SvcImpl.java", "public String title()", "title")
        self.assertEqual({x for x in got if x[0] == U}, {at("impl.title();"), at("svc.title();", "Calls through a base type")})

        # a class: types, imports, new
        _, got = await self.usages(self.repo, "src/a/Item.java", "public class Item", "Item")
        cats = {x[2] for x in got if x[0] == U}
        self.assertTrue({"Imports and packages", "Type references", "New instances"} <= cats, cats)
        self.assertIn(("src/a/Sub.java", 3, "Type references"), got)
        self.assertIn(at("Item item; Other other;", "Type references"), got)          # a field's type
        self.assertIn(at("for (Item i : items)", "Type references"), got)             # a local's type

        # from a reference, not the declaration: the same
        _, got2 = await self.usages(self.repo, U, "items.get(0).name()", "name")
        self.assertEqual({x for x in got2 if x[2] == "Calls"}, calls)

    async def test_a_worktree_and_an_unsaved_buffer(self):
        wt = self.tmp / "wt"
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "feat", str(wt))
        extra = "package b;\n\nimport a.Item;\n\nclass More {\n    void g(Item it) { it.name(); }\n}\n"
        (wt / "src/b/More.java").write_text(extra)
        await self.code.open(str(self.repo))
        await self.ready(self.repo, wt)
        _, main = await self.usages(self.repo, "src/a/Item.java", "public String name()", "name")
        _, feat = await self.usages(wt, "src/a/Item.java", "public String name()", "name")
        self.assertNotIn(("src/b/More.java", 6, "Calls"), main)
        self.assertIn(("src/b/More.java", 6, "Calls"), feat)
        # typed, not saved: the buffer counts
        f = str(wt / "src/b/More.java")
        await self.code.overlay(f, extra.replace("it.name(); }", "it.name(); it.name(); }\n    void h(Item x) { x.name(); }"))
        _, feat = await self.usages(wt, "src/a/Item.java", "public String name()", "name")
        self.assertIn(("src/b/More.java", 7, "Calls"), feat)


@pytest.mark.slow
@unittest.skipUnless(HAVE_TS and shutil.which("git"), "needs git and the Java grammar")
class RefsBenchmark(unittest.IsolatedAsyncioTestCase):
    """A generated project of 3000 files, each calling a common method and its own: a usages query in milliseconds."""

    async def test_usages_of_a_common_name_in_a_big_project(self):
        s, tmp = make_service({"code": {"parse_workers": 4, "poll_seconds": 3600, "first_sync_wait": 10}})
        await s.start()
        try:
            r = tmp / "big"
            (r / "src/p").mkdir(parents=True)
            sh(r, "git", "init", "-q", "-b", "main")
            sh(r, "git", "config", "user.email", "t@t")
            sh(r, "git", "config", "user.name", "t")
            (r / "src/p/Node.java").write_text("package p;\n\npublic class Node {\n    public String name() { return \"\"; }\n}\n")
            n = 3000
            for i in range(n):
                (r / f"src/p/C{i}.java").write_text(
                    f"package p;\n\nimport java.util.List;\n\npublic class C{i} {{\n    List<Node> nodes; C{(i + 1) % n} next;\n"
                    f"    public String name() {{ return nodes.get(0).name() + next.name(); }}\n"
                    f"    void f() {{ nodes.forEach(x -> x.name()); name(); }}\n}}\n")
            sh(r, "git", "add", ".")
            sh(r, "git", "commit", "-qm", "init")
            t0 = time.perf_counter()
            await s.code.open(str(r))
            for _ in range(2400):
                st = await s.code.status()
                if st["workspaces"] and all(w.get("ready") for w in st["workspaces"]):
                    break
                await asyncio.sleep(0.05)
            indexed = time.perf_counter() - t0
            times = []
            for _ in range(3):
                q = await s.code.query({"workspace": str(r), "kind": "usages", "file": str(r / "src/p/Node.java"),
                                        "line": 4, "col": 19, "limit": 100000})
                times.append(q["ms"])
            ws = await s.code.workspace_for(str(r))                # all of them, past what a list shows
            full = await ws.repo.ref_usages(ws.wt, "src/p/Node.java", 4, 19, "name", limit=100000)
            calls = [x for x in full["rows"] if x["category"] == "Calls"]
            print(f"\nrefs benchmark: {n} files indexed in {indexed:.1f} s; usages of Node.name: {len(calls)} in {times} ms", q.get("timing"), q.get("limited"))
            self.assertEqual(q["source"], "refs")
            self.assertEqual(len(calls), 2 * n)                    # nodes.get(0).name(), x.name() - not C*.name()
            self.assertLess(min(times), 300)
        finally:
            await s.stop()


class TestPathTest(unittest.TestCase):
    """Find Usages' Production / Tests filter: which files are tests."""

    def test_test_files(self):
        from nspace.code.service import is_test_path
        for p in ("m/src/test/java/a/B.java", "m/src/integrationTest/java/A.java", "m/src/testFixtures/java/A.java",
                  "a/FooTest.java", "a/FooIT.java", "tests/test_refs.py", "pkg/x_test.go", "web/a.spec.ts", "x/__tests__/a.js"):
            self.assertTrue(is_test_path(p), p)
        for p in ("m/src/main/java/TestUtils.java", "nspace/code/service.py", "a/Contest.java", "src/main/java/Latest.java"):
            self.assertFalse(is_test_path(p), p)
