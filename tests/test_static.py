"""Scenarios of execution by static analysis (nspace.analysis.static): the semantics sets, the reduction, the
conversion into a visualization, the chat cards; end to end on a small Java project with a periodic tick, a request
and its reply, a command proposed and applied, key points and guards (needs a JDK and WALA)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import pytest

from nspace.agent.claude import chat_of
from nspace.analysis.semsets import SemSets, check, merge
from nspace.analysis.static.graph import Graph
from nspace.analysis.static.reduce import BDD, derive
from nspace.analysis.static.scenario import check_notes, to_execviz
from tests.helpers import make_service
from tests.test_analysis import find_jdk

VIEWER = Path(__file__).resolve().parents[1] / "nspace" / "visualizer"
DEMO = {
    "demo/app/Coordinator.java": "package demo.app;\n\nimport demo.net.Log;\nimport demo.net.Message;\nimport demo.net.Net;\nimport demo.net.Points;\nimport java.util.concurrent.CompletableFuture;\nimport java.util.concurrent.ScheduledExecutorService;\nimport java.util.concurrent.TimeUnit;\n\npublic class Coordinator {\n    private final Net net;\n    private final Log log;\n    private boolean leader;\n\n    public Coordinator(Net net, Log log, ScheduledExecutorService timer) {\n        this.net = net;\n        this.log = log;\n        timer.scheduleAtFixedRate(this::tick, 1, 1, TimeUnit.SECONDS);\n    }\n\n    void tick() {\n        if (!leader) {\n            return;\n        }\n        Points.pass(\"lease.tick\");\n        grant(\"replica-1\");\n    }\n\n    CompletableFuture<Void> grant(String node) {\n        return net.invoke(node, new Grant(node))\n                .thenCompose(resp -> onAck((GrantAck) resp, node));\n    }\n\n    private CompletableFuture<Void> onAck(GrantAck ack, String node) {\n        if (!ack.accepted) {\n            return CompletableFuture.completedFuture(null);\n        }\n        return log.propose(new SaveLease(node)).thenAccept(r -> Points.pass(\"lease.active\"));\n    }\n}\n",
    "demo/app/Grant.java": "package demo.app;\nimport demo.net.Message;\npublic class Grant implements Message { final String holder; public Grant(String h) { holder = h; } public boolean force() { return false; } }\n",
    "demo/app/GrantAck.java": "package demo.app;\nimport demo.net.Message;\npublic class GrantAck implements Message { public final boolean accepted; public GrantAck(boolean a) { accepted = a; } }\n",
    "demo/app/LeaseStore.java": "package demo.app;\n\nimport demo.net.Points;\n\npublic class LeaseStore {\n    public void apply(SaveLease cmd) {\n        Points.pass(\"lease.saved\");\n    }\n}\n",
    "demo/app/Replica.java": "package demo.app;\n\nimport demo.net.Message;\nimport demo.net.Net;\nimport demo.net.Points;\n\npublic class Replica {\n    private final Net net;\n\n    public Replica(Net net) {\n        this.net = net;\n        net.addHandler(Grant.class, this::onGrant);\n    }\n\n    private void onGrant(Message msg, String sender) {\n        Grant g = (Grant) msg;\n        Points.pass(\"lease.accepted\");\n        net.respond(sender, new GrantAck(true));\n    }\n}\n",
    "demo/app/SaveLease.java": "package demo.app;\npublic class SaveLease { final String holder; public SaveLease(String h) { holder = h; } }\n",
    "demo/net/Log.java": "package demo.net;\nimport java.util.concurrent.CompletableFuture;\npublic interface Log {\n    CompletableFuture<Object> propose(Object command);\n}\n",
    "demo/net/Message.java": "package demo.net;\npublic interface Message {}\n",
    "demo/net/Net.java": "package demo.net;\nimport java.util.concurrent.CompletableFuture;\npublic interface Net {\n    void send(String node, Message msg);\n    CompletableFuture<Message> invoke(String node, Message msg);\n    void respond(String node, Message msg);\n    void addHandler(Class<?> type, Handler h);\n    interface Handler { void onReceived(Message msg, String sender); }\n}\n",
    "demo/net/Points.java": "package demo.net;\npublic final class Points {\n    public static void pass(String name) {}\n}\n"
}
SET = {
    "schema": "nspace.semantics/1",
    "name": "demo",
    "extends": [
        "java.concurrent"
    ],
    "sites": [
        {
            "id": "pass",
            "kind": "sync",
            "call": "demo/net/Points\\.pass",
            "name": {
                "arg": 0
            }
        },
        {
            "id": "send",
            "kind": "send",
            "call": "demo/net/Net\\.send",
            "payload": 1
        },
        {
            "id": "invoke",
            "kind": "request",
            "call": "demo/net/Net\\.invoke",
            "payload": 1
        },
        {
            "id": "respond",
            "kind": "reply",
            "call": "demo/net/Net\\.respond",
            "payload": 1
        },
        {
            "id": "propose",
            "kind": "propose",
            "call": "demo/net/Log\\.propose",
            "payload": 0
        }
    ],
    "messages": {
        "handlers": [
            {
                "id": "reg",
                "register": "demo/net/Net\\.addHandler",
                "type": 0,
                "handler": 1
            }
        ]
    },
    "commands": {
        "types": [
            "demo/app/SaveLease"
        ],
        "apply": [
            {
                "id": "store",
                "method": "demo/app/LeaseStore\\.apply",
                "command": 0
            }
        ]
    }
}


class SemanticsSetsTest(unittest.TestCase):
    def test_the_schema_says_what_is_wrong(self):
        self.assertEqual(check(SET), [])
        bad = {**SET, "sites": [{"id": "s", "kind": "send", "call": "x/Y\\.z"}], "colour": 1}
        errs = check(bad)
        self.assertTrue(any('unknown field "colour"' in e for e in errs), errs)
        bad2 = {**SET, "sites": [{"id": "s", "kind": "send", "call": "x/Y\\.z"}]}
        self.assertTrue(any("needs \"payload\"" in e for e in check(bad2)), check(bad2))
        self.assertTrue(any("bad pattern" in e for e in check({**SET, "sites": [{"id": "s", "kind": "sync", "call": "("}]})))

    def test_sets_of_a_project_extend_packs_and_each_other(self):
        d = Path(tempfile.mkdtemp(prefix="nspace-sem-"))
        try:
            root = d / "proj"
            root.mkdir()
            ss = SemSets(d / "data")
            from nspace.plugins.analysis_java.pack import PACK
            ss.add_pack(PACK)
            ss.put(str(root), SET, "repo")
            ss.put(str(root), {"name": "lease", "extends": ["demo"], "protocols": [{"name": "lease", "keypoints": ["lease.*"]}],
                               "sites": [{"id": "pass", "kind": "sync", "call": "demo/net/Points\\.pass", "name": {"text": "x"}}]})
            r = ss.resolve(str(root), "lease")
            self.assertEqual(r["sources"], ["java.concurrent", "demo"])
            self.assertEqual([s["id"] for s in r["sites"] if s["id"] == "pass"], ["pass"])          # replaced by id
            self.assertEqual(next(s for s in r["sites"] if s["id"] == "pass")["name"], {"text": "x"})
            self.assertTrue(any(o["id"] == "cf.then" for o in r["futures"]["ops"]))
            self.assertEqual({x["name"]: x["where"] for x in ss.list(str(root))}, {"java.concurrent": "pack", "demo": "repo", "lease": "user"})
            with self.assertRaises(ValueError):
                ss.put(str(root), {"name": "loop", "extends": ["nope"]})
            self.assertEqual(merge({"analyze": {"ignore": ["a"]}}, {"analyze": {"ignore": ["b"]}})["analyze"]["ignore"], ["a", "b"])
        finally:
            shutil.rmtree(d, True)


class RulesTest(unittest.TestCase):
    def test_arguments_by_type_cover_every_overload(self):
        from nspace.analysis.static.engine import Rules
        from nspace.analysis.static.ir import param_types
        self.assertEqual(param_types("(ILjava/lang/String;[J[Lx/Y;Lx/Z;)V"), ["I", "java/lang/String", "[J", "[Lx/Y;", "x/Z"])
        r = Rules({"sites": [{"id": "s", "kind": "send", "call": "x/Net\\.send", "payload": {"type": "x/Msg"}}]})
        rule = r.of_call("x/Net.send(Lx/Node;Lx/Msg;)V")[1]
        self.assertEqual(r.for_desc(rule, "x/Net.send(Lx/Node;Lx/Msg;)V")["payload"], 1)
        self.assertEqual(r.for_desc(rule, "x/Net.send(Ljava/lang/String;ILx/Msg;)V")["payload"], 2)
        self.assertIsNone(r.for_desc(rule, "x/Net.send(Ljava/lang/String;)V"))

    def test_the_pack_threads_and_defaults(self):
        from nspace.plugins.analysis_java.pack import PACK
        self.assertEqual(check(PACK), [])
        rules = {x["id"]: x for x in PACK["tasks"] + PACK["containers"]}
        self.assertEqual(rules["jdk.thread"]["task"], {"type": "java/lang/Runnable"})
        self.assertEqual(rules["coll.getOrDefault"]["args"], [1])


class ReductionTest(unittest.TestCase):
    def test_and_or_derivation(self):
        g = Graph()
        r, a, b = g.n(("r",)), g.n(("a",)), g.n(("b",))
        both = g.AND(("both",), [a, b])
        g.cause(a, r)
        g.cause(b, r)
        self.assertEqual(derive(g, [r]), {r, a, b, both})
        self.assertNotIn(both, derive(g, [r], {b}))

    def test_bdd_clauses(self):
        x = BDD()
        a, b = x.var(0), x.var(1)
        f = x.AND(a, x.OR(x.NOT(a), b))          # a and (not a or b) = a and b
        self.assertEqual(x.cnf(f), [[(0, True)], [(1, True)]])


DOC = {"schema": "nspace.exec/1", "id": "T1", "title": "t", "vertices": [
    {"id": "request:Grant", "kind": "request", "type": "demo/app/Grant", "instances": [{"file": "src/demo/app/Coordinator.java", "line": 31, "method": "Coordinator.grant"}]},
    {"id": "handle:Grant", "kind": "handle", "type": "demo/app/Grant", "instances": [{"file": "src/demo/app/Replica.java", "line": 16, "method": "Replica.onGrant"}]},
    {"id": "kp:lease.active", "kind": "keypoint", "name": "lease.active", "instances": [{"file": "src/demo/app/Coordinator.java", "line": 39, "method": "Coordinator.onAck"}]}],
    "edges": [{"from": "request:Grant", "to": "handle:Grant", "kind": "must"}, {"from": "handle:Grant", "to": "kp:lease.active", "kind": "may"}],
    "run": ["request:Grant", "handle:Grant", "kp:lease.active"], "incomplete": []}


class ToVisualizationTest(unittest.TestCase):
    def test_steps_are_the_analysis_words_are_the_agents(self):
        self.assertEqual(check_notes(DOC, {"steps": {"handle:Grant": {"text": "Реплика принимает лиз"}}}), [])
        errs = check_notes(DOC, {"steps": {"new:step": {"text": "x"}}, "ops": []})
        self.assertTrue(any("not a step of the analysis" in e for e in errs) and any("unknown field 'ops'" in e for e in errs), errs)
        self.assertTrue(check_notes(DOC, {"steps": {"handle:Grant": {"text": "x", "ops": []}}}))
        sc, anchors = to_execviz(DOC, {"title": "Лиз", "steps": {"handle:Grant": {"text": "Реплика принимает лиз"}}})
        self.assertEqual([s["text"] for s in sc["steps"]], ["Coordinator отправляет запрос Grant", "Реплика принимает лиз",
                                                            "Coordinator: lease.active"])
        self.assertEqual(sc["kind"], "proof")
        self.assertEqual(sc["claims"][0]["before"], ["e1", "e2"])
        self.assertEqual(sc["steps"][1]["ops"], [{"op": "deliver", "id": "m1", "ev": "e2", "after": ["e1"]}])
        self.assertEqual(anchors["steps"]["2"][0]["line"], 16)
        out = subprocess.run(["node", "tools/validate.js"], input=json.dumps(sc), cwd=VIEWER, capture_output=True, text=True,
                             encoding="utf-8")
        self.assertTrue(json.loads(out.stdout)["ok"], out.stdout)

    def test_the_agents_transitions_and_selections_change_no_step(self):
        notes = {"steps": {"request:Grant": {"transition": {"line": 32, "text": "thenCompose"},
                                             "select": {"line": 31, "text": "new Grant(node)"}}}}
        self.assertEqual(check_notes(DOC, notes), [])
        self.assertTrue(check_notes(DOC, {"steps": {"request:Grant": {"transition": {"text": "x"}}}}))     # no line
        self.assertTrue(check_notes(DOC, {"steps": {"request:Grant": {"ops": []}}}))
        with tempfile.TemporaryDirectory() as root:
            for rel, text in DEMO.items():
                f = Path(root) / "src" / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf-8")
            plain, _ = to_execviz(DOC, {}, root=root)
            sc, _ = to_execviz(DOC, notes, root=root)
        self.assertEqual([x["ops"] for x in sc["steps"]], [x["ops"] for x in plain["steps"]])
        self.assertEqual(sc["steps"][0]["transition"], {"file": "src/demo/app/Coordinator.java", "line": 32, "text": "thenCompose"})
        self.assertEqual(sc["steps"][0]["select"], {"file": "src/demo/app/Coordinator.java", "line": 31, "text": "new Grant(node)"})
        out = subprocess.run(["node", "tools/validate.js"], input=json.dumps(sc), cwd=VIEWER, capture_output=True, text=True,
                             encoding="utf-8")
        self.assertTrue(json.loads(out.stdout)["ok"], out.stdout)

    def test_steps_name_their_code_in_the_project(self):
        with tempfile.TemporaryDirectory() as root:
            for rel, text in DEMO.items():
                f = Path(root) / "src" / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf-8")
            sc, _ = to_execviz(DOC, {}, root=root)
        self.assertEqual(sc["source"], {"root": root.replace("\\", "/")})
        self.assertEqual(sc["steps"][0]["code"], ["src/demo/app/Coordinator.java:31"])
        # the call on the step's line that leads on: `return net.invoke(...)` lights up `invoke`
        self.assertEqual(sc["steps"][0]["transition"], {"file": "src/demo/app/Coordinator.java", "line": 31, "text": "invoke"})
        self.assertNotIn("transition", sc["steps"][2])          # the last step leads nowhere
        out = subprocess.run(["node", "tools/validate.js"], input=json.dumps(sc), cwd=VIEWER, capture_output=True, text=True,
                             encoding="utf-8")
        self.assertTrue(json.loads(out.stdout)["ok"], out.stdout)


class ChatCardsTest(unittest.TestCase):
    """"чтобы они были раскрываемыми... что там на самом деле агент вызвал" - the call and its result, by its id."""

    def test_a_static_call_and_its_result(self):
        call = chat_of({"type": "assistant", "timestamp": "2026-12-18T10:00:00Z", "message": {"content": [
            {"type": "tool_use", "id": "tu1", "name": "mcp__nspace__static_analyze", "input": {"id": "L1", "set": "demo", "modules": ["m"]}}]}})
        self.assertEqual([(m["role"], m["tool"], m["call"], m["args"]["set"]) for m in call], [("static", "static_analyze", "tu1", "demo")])
        res = chat_of({"type": "user", "timestamp": "2026-12-18T10:00:05Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu1", "content": [{"type": "text", "text": '{"job": "j", "status": "done", "result": {"stats": {}}}'}]}]}})
        self.assertEqual(res[0]["role"], "result")
        self.assertEqual(res[0]["result"]["status"], "done")
        other = chat_of({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": "file text"}]}})
        self.assertEqual(other, [])


@pytest.mark.slow
@unittest.skipUnless(os.environ.get("NSPACE_TEST_JAVA", "1") != "0" and find_jdk(), "needs a JDK (and WALA from Maven Central)")
class StaticScenarioEndToEndTest(unittest.IsolatedAsyncioTestCase):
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

    async def test_the_lease_flow_from_the_code(self):
        await self.tool("static_set_put", set=SET)
        try:
            r = await self.tool("static_analyze", id="LEASE", title="Выдача лиза", set="demo", wait_seconds=600)
        except OSError as e:
            self.skipTest(f"WALA download failed: {e}")
        self.assertEqual(r["status"], "done", r)
        res = r["result"]
        self.assertEqual([x["id"] for x in res["run"]],
                         ["kp:lease.tick", "request:Grant", "handle:Grant", "kp:lease.accepted", "reply:Grant", "response:Grant",
                          "propose:SaveLease", "apply:SaveLease", "kp:lease.active", "kp:lease.saved"])
        for e in ["kp:lease.tick -> request:Grant", "reply:Grant -> response:Grant", "response:Grant -> propose:SaveLease",
                  "propose:SaveLease -> apply:SaveLease", "apply:SaveLease -> kp:lease.active"]:
            self.assertIn(e, res["edges"])
        self.assertEqual(res["run"][1]["at"][0], "src/demo/app/Coordinator.java:31 Coordinator.grant")
        doc = await self.tool("static_get", id="LEASE")
        pre = {v["id"]: v.get("precondition") for v in doc["vertices"]}
        self.assertIn(["Coordinator.leader@Coordinator.tick:23"], pre["kp:lease.tick"])          # if (!leader) return
        self.assertIn(["GrantAck.accepted@Coordinator.onAck:36"], pre["propose:SaveLease"])       # if (!ack.accepted) ...
        steps = await self.tool("static_steps", id="LEASE")
        self.assertIn("Points.pass(\"lease.tick\");", "\n".join(steps["steps"][0]["code"][0]["lines"]))
        with self.assertRaises(ValueError):
            await self.tool("static_annotate", id="LEASE", notes={"steps": {"kp:made.up": {"text": "x"}}})
        a = await self.tool("static_annotate", id="LEASE", notes={"title": "Лиз", "steps": {"request:Grant": {"text": "Координатор предлагает лиз"}}})
        self.assertIn("kp:lease.tick", a["not_annotated"])
        sc, _ = to_execviz(doc, {"steps": {"request:Grant": {"text": "Координатор предлагает лиз"}}})
        out = subprocess.run(["node", "tools/validate.js"], input=json.dumps(sc), cwd=VIEWER, capture_output=True, text=True,
                             encoding="utf-8")
        self.assertTrue(json.loads(out.stdout)["ok"], out.stdout)
        self.assertEqual(sc["steps"][1]["text"], "Координатор предлагает лиз")


class EntriesTest(unittest.TestCase):
    """"передал точку входа полным именем … анализатор такое имя не распознал": every spelling of a method names it,
    and a name that names nothing says so and how to write one."""

    def setUp(self):
        from types import SimpleNamespace as N
        ms = ["org/apache/x/LeaseUpdater$Updater.run()V", "org/apache/x/LeaseUpdater.activate()V",
              "org/apache/x/Other$Updater.run()V", "org/apache/x/A.m(I)V", "org/apache/x/A.m(J)V"]
        self.prog = N(methods={m: N(has_code=True, name=m.split(".")[-1].split("(")[0]) for m in ms})

    def names(self, e):
        from nspace.analysis.static.scenario import entry_methods
        hit = [id(x) for x in entry_methods(self.prog, e)]
        return sorted(k for k, v in self.prog.methods.items() if id(v) in hit)

    def test_spellings(self):
        one = ["org/apache/x/LeaseUpdater$Updater.run()V"]
        for e in ("LeaseUpdater$Updater.run", "org.apache.x.LeaseUpdater$Updater.run", "org/apache/x/LeaseUpdater$Updater.run",
                  "LeaseUpdater.Updater.run", "x.LeaseUpdater$Updater#run", "org/apache/x/LeaseUpdater$Updater.run()V"):
            self.assertEqual(self.names(e), one, e)
        self.assertEqual(len(self.names("Updater.run")), 2)
        self.assertEqual(self.names("A.m(J"), ["org/apache/x/A.m(J)V"])
        self.assertEqual(self.names("pdater.run"), [])                    # whole names only

    def test_not_found_says_what(self):
        from nspace.analysis.static.scenario import not_found
        t = not_found(self.prog, ["org.apache.y.LeaseUpdater$Updater.run", "Nope.zzz"])
        self.assertIn("'org.apache.y.LeaseUpdater$Updater.run': no such method", t)
        self.assertIn("LeaseUpdater$Updater.run", t.split("methods run:")[1])
        self.assertIn("no method 'zzz' at all", t)
        self.assertIn("Class.method", t)
