"""Code hygiene: ruff with the mild rules of pyproject.toml, and the window's JavaScript parses (a syntax error in a
plugin's ui.js turned the whole plugin off in the window; `node --check` does not see it in these ES modules)."""
import importlib.util
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HygieneTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("ruff"), "ruff is not installed (pip install ruff)")
    def test_ruff(self):
        r = subprocess.run([sys.executable, "-m", "ruff", "check", "--output-format", "concise", str(ROOT)],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_window_javascript_parses(self):
        files = [ROOT / "nspace/ide/web" / f for f in ("app.js", "host.js", "bigview.js")]
        files += sorted((ROOT / "nspace/plugins").glob("*/ui.js"))
        # a module is parsed in full when it is imported; what fails after parsing (no DOM in node) is not a syntax error
        script = ("const fs=[" + ",".join(repr(p.resolve().as_uri()) for p in files if p.exists()) + "];"
                  "(async()=>{let bad=[];for(const f of fs){try{await import(f)}catch(e){"
                  "if(e instanceof SyntaxError)bad.push(f+': '+e.message)}}console.log(JSON.stringify(bad))})()")
        r = subprocess.run(["node", "-e", script], capture_output=True, text=True, cwd=ROOT, timeout=60)
        out = [ln for ln in r.stdout.splitlines() if ln.startswith("[")]
        self.assertTrue(out, r.stdout + r.stderr)
        self.assertEqual(out[-1], "[]")
