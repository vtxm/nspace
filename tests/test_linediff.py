"""The diff by lines (nspace/linediff.py, and the window's nspace/ide/web/src/linediff.js): small changes scattered
through a file stay small (the merge view's own diff by characters gave up past a few hundred changed characters and
marked everything from the first change to the last - the rest of the file blue), it is fast on big files, and the
window and the terminal find the same changes."""
import json
import random
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from nspace.linediff import line_diff, opcodes

ROOT = Path(__file__).resolve().parent.parent


def rebuild(a, b):
    out = []
    for tag, i1, i2, j1, j2 in opcodes(a, b):
        out += a[i1:i2] if tag == "equal" else b[j1:j2]
    return out


class LineDiffTest(unittest.TestCase):
    def test_scattered_insertions_stay_apart(self):
        a = [f"    int value{i} = compute({i});" for i in range(3000)]
        b = list(a)
        for k in range(60):
            b[500 + k * 30:500 + k * 30] = [f"    // inserted {k}", f"    foo{k}();", f"    bar{k}(x, y);"]
        d = line_diff(a, b)
        self.assertEqual(len(d), 60)
        self.assertTrue(all(a1 == a0 and b1 - b0 == 3 for a0, a1, b0, b1 in d), d[:3])

    def test_a_changed_line_is_one_line(self):
        a = [f"line {i}" for i in range(100)]
        b = list(a)
        b[40] = "line 40 changed"
        self.assertEqual(opcodes(a, b)[1], ("replace", 40, 41, 40, 41))

    def test_the_changes_turn_one_into_the_other(self):
        rnd = random.Random(3)
        for _ in range(3000):
            a = [f"l{rnd.randrange(6)}" for _ in range(rnd.randrange(15))]
            b = list(a)
            for _ in range(rnd.randrange(5)):
                op, i = rnd.randrange(3), rnd.randrange(len(b) + 1)
                if op == 0:
                    b.insert(i, f"n{rnd.randrange(4)}")
                elif op == 1 and b:
                    b.pop(min(i, len(b) - 1))
                elif b:
                    b[min(i, len(b) - 1)] = f"c{rnd.randrange(3)}"
            self.assertEqual(rebuild(a, b), b, (a, b))

    def test_fast_on_a_big_file(self):
        a = [f"    int value{i} = compute({i}, \"line {i}\");" for i in range(50000)]
        b = list(a)
        for k in range(2000):
            at = (k * 50000) // 2000 + 7
            b[at] = f"    changed{k}(a, b);"
        t0 = time.perf_counter()
        d = line_diff(a, b)
        ms = (time.perf_counter() - t0) * 1000
        print(f"\n  line diff: 50k lines, 2000 changes in {ms:.0f} ms")
        self.assertEqual(len(d), 2000)
        self.assertLess(ms, 1500)

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_the_window_finds_the_same(self):
        rnd = random.Random(11)
        cases = []
        for _ in range(1500):
            a = [f"l{rnd.randrange(6)}" for _ in range(rnd.randrange(20))]
            b = list(a)
            for _ in range(rnd.randrange(6)):
                i = rnd.randrange(len(b) + 1)
                if rnd.random() < 0.5:
                    b.insert(i, f"n{rnd.randrange(4)}")
                elif b:
                    b[min(i, len(b) - 1)] = f"c{rnd.randrange(3)}"
            cases.append([a, b])
        tmp = Path(tempfile.mkdtemp(prefix="nspace-linediff-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "cases.json").write_text(json.dumps(cases))
        js = (ROOT / "nspace/ide/web/src/linediff.js").as_uri()
        (tmp / "run.mjs").write_text(
            f"import {{ lineDiff }} from '{js}';\nimport {{ readFileSync }} from 'fs';\n"
            "const cases = JSON.parse(readFileSync(process.argv[2], 'utf8'));\n"
            "console.log(JSON.stringify(cases.map(([a, b]) => lineDiff(a, b))));\n")
        r = subprocess.run(["node", str(tmp / "run.mjs"), str(tmp / "cases.json")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for (a, b), w in zip(cases, got):
            self.assertEqual([list(x) for x in line_diff(a, b)], w, (a, b))


if __name__ == "__main__":
    unittest.main()
