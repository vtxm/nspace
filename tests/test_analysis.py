"""Execution graphs: the rules, the graph over facts (no Java needed), and end to end on a small Java project with
CompletableFuture chains and messaging (needs a JDK; WALA is downloaded on first use - skipped when unavailable)."""
import os
import subprocess
import unittest

import pytest
from pathlib import Path

from nspace.analysis.facts import Call, Klass, Method, Program
from nspace.analysis.graph import GraphBuilder
from nspace.analysis.semantics import Rule, RuleStore, Semantics
from nspace.plugins.analysis_java import PACK
from tests.helpers import make_service

CF = "java/util/concurrent/CompletableFuture"
EX = "java/util/concurrent/Executor"


def jdk_rules():
    return [Rule.from_json(r, "java.concurrent") for r in PACK]


def M(cls, name, desc, calls, lines, static=False) -> Method:
    return Method(f"{cls}.{name}{desc}", cls, name, desc, lines, {"static"} if static else set(), [], [], calls)


def C(pc, line, target, kind, args) -> Call:
    return Call(pc, line, target, kind, args)


def K(name, src) -> Klass:
    return Klass(name, "java/lang/Object", [], src, set(), [])


def program(methods: list[Method], classes: list[Klass]) -> Program:
    p = Program()
    for k in classes:
        p.classes[k.name] = k
    for m in methods:
        p.methods[m.id] = m
        p.classes[m.cls].methods[m.name + m.desc] = m.id
    return p


class RulesTest(unittest.TestCase):
    def test_validation_and_matching(self):
        with self.assertRaises(ValueError):
            Rule.from_json({"id": "x", "kind": "nope", "call": "a"})
        with self.assertRaises(ValueError):
            Rule.from_json({"id": "x", "kind": "send", "call": "("})
        sem = Semantics(jdk_rules())
        self.assertEqual([r.id for r in sem.for_call(f"{CF}.thenApply(Ljava/util/function/Function;)L{CF};")], ["jdk.cf.then"])
        self.assertEqual([r.id for r in sem.for_call(f"{EX}.execute(Ljava/lang/Runnable;)V")], ["jdk.executor"])
        self.assertEqual(sem.for_call("java/util/List.add(Ljava/lang/Object;)Z"), [])

    def test_store_merges_repo_and_user_rules(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "proj"
            (root / ".nspace").mkdir(parents=True)
            (root / ".nspace" / "semantics.json").write_text(
                '{"rules": [{"id": "repo.send", "kind": "send", "call": "x/Net\\\\.send", "message": 1}]}', encoding="utf-8")
            st = RuleStore(Path(d) / "data")
            st.add_pack("java.concurrent", PACK)
            st.write(str(root), None, [{"id": "mine", "kind": "async", "call": "x/Pool\\.go", "callback": 0}])
            sem = st.semantics(str(root))
            ids = {r.id for r in sem.rules}
            self.assertTrue({"repo.send", "mine", "jdk.cf.then"} <= ids, ids)
            with self.assertRaises(ValueError):
                st.write(str(root), None, [{"id": "bad", "kind": "send"}])


class GraphOverFactsTest(unittest.TestCase):
    """A hand-made program: A.run() submits a task to an executor, the task completes a future in a field, a
    continuation attached in A.<init> runs B.done()."""

    def setUp(self):
        a, b = "app/A", "app/B"
        run = M(a, "run", "()V", [
            C(10, 5, f"{EX}.execute(Ljava/lang/Runnable;)V", "interface", ["F:app/A.pool", "L:app/A.lambda$run$0()V|java/lang/Runnable"]),
        ], (5, 6))
        lam = M(a, "lambda$run$0", "()V", [
            C(3, 5, f"{CF}.complete(Ljava/lang/Object;)Z", "virtual", ["F:app/A.f", "0"]),
        ], (5, 5), static=True)
        init = M(a, "<init>", "()V", [
            C(7, 3, f"{CF}.thenRun(Ljava/lang/Runnable;)L{CF};", "virtual", ["F:app/A.f", "L:app/B.done()V|java/lang/Runnable"]),
        ], (3, 3))
        done = M(b, "done", "()V", [C(1, 9, "app/B.log()V", "virtual", ["P:0"])], (9, 10))
        log = M(b, "log", "()V", [C(1, 13, "app/B.done()V", "virtual", ["P:0"])], (12, 14))
        self.p = program([run, lam, init, done, log], [K(a, "A.java"), K(b, "B.java")])
        self.b = GraphBuilder(self.p, Semantics(jdk_rules()))

    def test_async_then_continuation(self):
        g = self.b.slice("app/A.run()V", 4)
        es = {(e["src"].split("(")[0], e["kind"], e["dst"].split("(")[0]) for e in g["edges"]}
        self.assertIn(("app/A.run", "async", "app/A.lambda$run$0"), es)
        self.assertIn(("app/A.lambda$run$0", "continuation", "app/B.done"), es)
        self.assertIn(("app/B.done", "call", "app/B.log"), es)
        n = {x["id"]: x for x in g["nodes"]}
        self.assertEqual(n["app/A.run()V"]["path"], "app/A.java")
        self.assertEqual(n["app/B.done()V"]["line"], 9)

    def test_paths_and_callers(self):
        g = self.b.paths("app/A.run()V", "app/B.log()V")
        self.assertTrue(g["found"])
        self.assertEqual(g["length"], 3)
        g = self.b.slice("app/B.done()V", 2, direction="in")
        self.assertIn("app/A.lambda$run$0()V", {x["id"] for x in g["nodes"]})


DEMO = {
    "demo/net/Message.java": "package demo.net;\npublic interface Message {}\n",
    "demo/net/Messaging.java": """package demo.net;
import java.util.concurrent.CompletableFuture;
public interface Messaging {
    void send(String node, Message msg);
    CompletableFuture<Message> invoke(String node, Message msg);
    void addHandler(Class<?> group, Handler handler);
    interface Handler { void onReceived(Message msg, String sender); }
}
""",
    "demo/app/Ping.java": "package demo.app;\nimport demo.net.Message;\npublic class Ping implements Message {\n    final int n;\n    public Ping(int n) { this.n = n; }\n}\n",
    "demo/app/Pong.java": "package demo.app;\nimport demo.net.Message;\npublic class Pong implements Message {}\n",
    "demo/app/Node.java": """package demo.app;

import demo.net.Message;
import demo.net.Messaging;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;

public class Node {
    private final Messaging net;
    private final Executor pool;
    private final CompletableFuture<Void> stopped = new CompletableFuture<>();

    public Node(Messaging net, Executor pool) {
        this.net = net;
        this.pool = pool;
        net.addHandler(Ping.class, this::onPing);
    }

    public CompletableFuture<Integer> start() {
        stopped.thenRun(this::cleanup);
        return CompletableFuture.supplyAsync(this::load, pool)
                .thenCompose(n -> net.invoke("peer", new Ping(n)))
                .thenApply(reply -> handleReply(reply));
    }

    private int load() {
        return 42;
    }

    private void onPing(Message msg, String sender) {
        pool.execute(() -> net.send(sender, new Pong()));
    }

    private int handleReply(Message reply) {
        return reply instanceof Pong ? 1 : 0;
    }

    public void stop() {
        stopped.complete(null);
    }

    private void cleanup() {
        System.out.println("bye");
    }
}
""",
}
RULES = [
    {"id": "demo.send", "kind": "send", "call": r"demo/net/Messaging\.send", "message": 1},
    {"id": "demo.invoke", "kind": "send", "call": r"demo/net/Messaging\.invoke", "message": 1, "reply": True},
    {"id": "demo.register", "kind": "register", "call": r"demo/net/Messaging\.addHandler", "key": 0, "handler": 1},
]


def find_jdk() -> str | None:
    from nspace.plugins.analysis_java import find_java
    try:
        java = find_java({})
    except RuntimeError:
        return None
    javac = Path(java).with_name("javac.exe" if os.name == "nt" else "javac")
    return str(javac) if javac.exists() else None


@pytest.mark.slow
@unittest.skipUnless(os.environ.get("NSPACE_TEST_JAVA", "1") != "0" and find_jdk(), "needs a JDK (and WALA from Maven Central)")
class JavaEndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service()
        await self.s.start()
        self.root = self.tmp / "demo"
        src, out = self.root / "src", self.root / "build" / "classes" / "java" / "main"
        for rel, text in DEMO.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text, encoding="utf-8")
        out.mkdir(parents=True)
        r = subprocess.run([find_jdk(), "-g", "-d", str(out), *[str(src / k) for k in DEMO]], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    async def asyncTearDown(self):
        await self.s.stop()

    async def tool(self, name, **args):
        return await self.s.tools.call(name, {"root": str(self.root), **args}, None)

    async def test_graph_through_futures_and_messages(self):
        try:
            r = await self.tool("exec_build")
        except OSError as e:
            self.skipTest(f"WALA download failed: {e}")
        self.assertFalse(r["errors"], r)
        await self.tool("exec_semantics_set", rules=RULES)
        g = await self.tool("exec_graph", start={"method": "Node.start"}, depth=5)
        lab = {n["n"]: n["label"] for n in g["nodes"]}
        es = set()
        for e in g["edges"]:
            a, rest = e.split(" -", 1)
            kind = rest.split("(", 1)[0].split("->")[0]
            b = rest.split("-> ", 1)[1].split()[0]
            es.add((lab[int(a)], kind, lab[int(b)]))
        for want in [("Node.start", "async", "Node.load"),
                     ("Node.load", "continuation", "Node.start λ0"),
                     ("Node.start λ0", "message", "Node.onPing"),
                     ("Node.onPing", "continuation", "Node.start λ1"),        # the reply completes invoke's future
                     ("Node.start λ1", "call", "Node.handleReply"),
                     ("Node.onPing", "async", "Node.onPing λ0"),
                     ("Node.stop", "continuation", "Node.cleanup")]:
            self.assertIn(want, es)
        start = next(n for n in g["nodes"] if n["label"] == "Node.start")
        self.assertEqual(start["at"], "src/demo/app/Node.java:20-23")

        at = await self.tool("exec_graph", start={"file": "src/demo/app/Node.java", "line": 30}, depth=1, direction="in")
        self.assertIn("Node.onPing", [n["label"] for n in at["nodes"]])
        self.assertTrue(any("register(handles Ping)" in e for e in at["edges"]), at["edges"])

        p = await self.tool("exec_paths", **{"from": {"method": "Node.start"}, "to": {"method": "Node.handleReply"}})
        self.assertTrue(p["found"])
        self.assertEqual(p["length"], 5)
