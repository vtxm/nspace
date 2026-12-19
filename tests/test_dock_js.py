"""The window's dock (nspace/ide/web/host.js) in node, with the DOM stubbed: what stays in front of the left panel."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DockLeftChoiceTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_a_view_coming_back_after_the_start_does_not_take_the_left_panel(self):
        host = (ROOT / "nspace/ide/web/host.js").as_uri()
        r = subprocess.run(["node", str(ROOT / "tests/js/dock_left_choice.mjs"), host], capture_output=True, text=True,
                           cwd=ROOT, timeout=60)
        out = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{")]
        self.assertEqual(out[0]["chosen"], None, r.stdout + r.stderr)             # Ctrl+K before it came: Commit stays
        self.assertTrue(all(a is None for a in out[0]["renders"]))
        self.assertEqual(out[1]["unchosen"], "agents.sessions")                  # no choice yet: it comes back in front
        # spec.always (Agents): a tab from the start, the project stays in front; closed by the user: not again
        self.assertEqual((out[2]["tab"], out[2]["front"]), (["agents.sessions"], None), r.stdout + r.stderr)
        self.assertTrue(out[2]["saved"]["closed"])
        self.assertEqual(out[2]["after"], [])


if __name__ == "__main__":
    unittest.main()
