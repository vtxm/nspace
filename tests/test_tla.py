"""TLA+ tools: SANY's and TLC's output read (no Java needed), and - where tla2tools.jar and Java are - the plugin end
to end: a saved spec's errors become the editor's diagnostics, TLC's verdict and trace stream to the window."""
from __future__ import annotations

import asyncio
import os
import unittest
from pathlib import Path

from nspace.plugins.tla import find_jar, find_java, parse_sany, summary
from tests.helpers import make_service

SANY_SEMANTIC = """****** SANY2 Version 2.2 created 08 July 2020

Parsing file {d}{s}Bad.tla
Parsing file C:\\Temp\\tlc-1\\Naturals.tla (jar:file:/x/tla2tools.jar!/tla2sany/StandardModules/Naturals.tla)
Semantic processing of module Naturals
Semantic processing of module Bad
Semantic errors:

*** Errors: 1

line 5, col 14 to line 5, col 14 of module Bad

Unknown operator: `y'.


"""
SANY_PARSE = """Parsing file {d}{s}Syn.tla
***Parse Error***
Was expecting "==== or more Module body"
Encountered "0" at line 3, column 15 and token "="

Residual stack trace follows:
Module definition starting at line 1, column 1.


Fatal errors while parsing TLA+ spec in file Syn.tla
"""
TLC_VIOLATED = """Error: Invariant Small is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
hr = 1

State 2: <Next line 5, col 9 to line 5, col 43 of module Clock>
hr = 2

4 states generated, 4 distinct states found, 0 states left on queue.
"""


class ReadOutputTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp(prefix="nspace-tla-")
        for n in ("Bad", "Syn"):
            Path(self.d, f"{n}.tla").write_text(f"---- MODULE {n} ----\n====\n", encoding="utf-8")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, True)

    def test_sany_errors_at_their_place(self):
        bad = os.path.join(self.d, "Bad.tla")
        r = parse_sany(SANY_SEMANTIC.format(d=self.d, s=os.sep), bad)
        self.assertEqual([(x["line"], x["col"], x["severity"], x["message"]) for x in r[bad]],
                         [(5, 14, "error", "Unknown operator: `y'.")])
        syn = os.path.join(self.d, "Syn.tla")
        r = parse_sany(SANY_PARSE.format(d=self.d, s=os.sep), syn)
        self.assertEqual([(x["line"], x["col"]) for x in r[syn]], [(3, 15)])
        self.assertIn("Was expecting", r[syn][0]["message"])

    def test_tlc_verdict(self):
        self.assertEqual(summary(TLC_VIOLATED), {"result": "violated", "message": "Invariant Small is violated.",
                                                 "generated": 4, "distinct": 4})
        self.assertEqual(summary("Model checking completed. No error has been found.\n")["result"], "ok")


class TuiPanelTest(unittest.TestCase):
    def test_places_in_tlc_output_are_clickable(self):
        try:
            from nspace.plugins.tla.tui import line_text
        except ImportError:
            self.skipTest("needs textual")
        t, locs = line_text("State 2: <Next line 5, col 9 to line 5, col 43 of module Clock>")
        self.assertEqual(locs, [("Clock", 5, 9)])
        metas = [sp.style.meta.get("tla_loc") for sp in t.spans if hasattr(sp.style, "meta") and sp.style.meta]
        self.assertEqual(metas, [("Clock", 5, 9)])


@unittest.skipUnless(find_jar({}) and find_java({}), "needs tla2tools.jar and Java (scripts/setup_lsp.py --only tla)")
class TlaPluginTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"code": {"parse_workers": 0, "poll_seconds": 3600}})
        await self.s.start()
        self.dir = self.tmp / "spec"
        self.dir.mkdir()
        self.events = []

        async def got(ev):
            self.events.append(ev)
        self.s.bus.subscribe("code.diagnostics", got)
        await self.s.code.open(str(self.dir))

    async def asyncTearDown(self):
        await self.s.stop()

    def ctx(self):
        return self.s.plugins._contexts["tla"]

    async def test_saved_spec_gets_its_errors_and_tlc_runs(self):
        f = self.dir / "Clock.tla"
        f.write_text("---- MODULE Clock ----\nEXTENDS Naturals\nVARIABLE hr\nInit == hr = 1\n"
                     "Next == hr' = IF hr = 12 THEN 1 ELSE hr + y\n====\n", encoding="utf-8")
        await self.s.code.changed([str(f)])                         # saved: SANY checks it
        for _ in range(200):
            d = await self.s.code.diagnostics(str(f))
            if d:
                break
            await asyncio.sleep(0.1)
        self.assertEqual([(x["line"], x["source"]) for x in d], [(5, "SANY")])
        self.assertTrue(any((e.get("data") or {}).get("items") for e in self.events))
        # fixed: the error goes
        f.write_text(f.read_text(encoding="utf-8").replace("hr + y", "hr + 1").replace("====", "Small == hr < 4\n===="),
                     encoding="utf-8")
        r = await self.ctx().call_rpc("check", {"file": str(f)})
        self.assertTrue(r["ok"])
        self.assertEqual(await self.s.code.diagnostics(str(f)), [])
        # TLC: no model yet - it says what to write
        with self.assertRaisesRegex(ValueError, "Clock.cfg"):
            await self.ctx().call_rpc("tlc", {"file": str(f)})
        (self.dir / "Clock.cfg").write_text("INIT Init\nNEXT Next\nINVARIANT Small\n", encoding="utf-8")
        from nspace.plugin import ToolCall
        out = await self.s.tools.call("tla_tlc", {"file": str(f), "timeout": 120}, ToolCall(service=self.s))
        self.assertEqual((out["result"], out["message"]), ("violated", "Invariant Small is violated."))
        self.assertIn("of module Clock", out["output_tail"])
        self.assertFalse(list(self.dir.glob("*TTrace*")))           # nothing of TLC's left in the project
