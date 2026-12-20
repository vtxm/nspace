"""The visualizer: nspace's own copy of the player, scenarios in the user's data folder, every kind of diff source."""
import json
import shutil
import subprocess
import unittest

from aiohttp.test_utils import TestClient, TestServer

from nspace.visualizer import VIEWER
from nspace.web.server import make_app
from tests.helpers import make_service

HAVE = shutil.which("git") and shutil.which("node")


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def make_repo(root):
    """main: 1 -> 3; feat (from 1): 2, then a staged and an unstaged edit."""
    r = root / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    git(r, "config", "core.autocrlf", "false")
    f = r / "f.txt"
    f.write_bytes(b"a\nb\n"); git(r, "add", "."); git(r, "commit", "-qm", "1")
    git(r, "checkout", "-qb", "feat")
    f.write_bytes(b"a\nB\n"); git(r, "commit", "-qam", "2")
    git(r, "checkout", "-q", "main")
    f.write_bytes(b"a\nb\nc\n"); git(r, "commit", "-qam", "3")
    git(r, "checkout", "-q", "feat")
    f.write_bytes(b"a\nB\nx\n"); git(r, "add", "f.txt")
    f.write_bytes(b"a\nB\nx\ny\n")
    (root / "p.diff").write_bytes(subprocess.run(["git", "-C", str(r), "diff", "HEAD"], capture_output=True, check=True).stdout)
    return r


class VisualizerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service({"plugins": {"visualizer": {"viewer": ""}}})     # nspace's own player
        await self.s.start()
        self.client = TestClient(TestServer(make_app(self.s)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.s.stop()

    async def test_the_player_is_nspaces_own_and_has_no_header(self):
        self.assertTrue((VIEWER / "index.html").exists())
        page = await self.client.get("/api/p/visualizer/viewer/index.html")
        self.assertEqual(page.status, 200)
        app = (VIEWER / "src" / "app.js").read_text(encoding="utf-8")
        tpl = app[app.index("function template"):app.index("function mount")]
        self.assertNotIn("<header", tpl)
        self.assertNotIn("ev-term", tpl)                     # no text mode in the GUI
        foot = tpl[tpl.index("<footer>"):]
        # 2D/3D first, left of the voice button; SVG last, right of the speed
        self.assertLess(foot.index("ev-mode"), foot.index("ev-voice"))
        self.assertGreater(foot.index("ev-svg"), foot.index("ev-speed"))

    async def test_a_viewer_folder_that_is_not_there_falls_back_to_nspaces_own(self):
        """The example config once named a folder of the author's machine: copied, it turned the visualizer off."""
        s, _ = make_service({"plugins": {"visualizer": {"viewer": str(self.tmp / "no-such-player")}}})
        await s.start()
        try:
            c = TestClient(TestServer(make_app(s)))
            await c.start_server()
            r = await (await c.post("/api/plugins/visualizer/rpc/scenarios", json={})).json()
            self.assertTrue(r["result"]["configured"])
            self.assertEqual(r["result"]["viewer"], str(VIEWER))
            self.assertIn("viz_add", [t["name"] for t in await s.tool_list()])
            await c.close()
        finally:
            await s.stop()

    def test_the_example_config_names_no_folder_of_a_machine(self):
        import re
        from pathlib import Path
        text = (Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8")
        live = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
        self.assertFalse([ln for ln in live if re.search(r"=\s*\"[A-Za-z]:[\\/]", ln)])

    async def test_scenarios_are_in_the_data_folder(self):
        data = self.s.config.data_dir / "visualizer" / "scenarios"
        data.mkdir(parents=True)
        (data / "X-1.json").write_text(json.dumps({"id": "X-1", "title": "t", "kind": "bug", "steps": [{}]}), encoding="utf-8")
        (data / "OLD.json").write_text(json.dumps({"id": "OLD", "title": "o", "steps": [{}]}), encoding="utf-8")
        # "там какие-то ранее существовавшие": only those made in nspace (viz_add) are listed, the newest first
        self.assertEqual(await self.s.tools.call("viz_list", {}, None), [])
        from nspace.plugins.visualizer import remember
        remember(data.parent, "X-1", "s1", 100.0)
        self.assertEqual([x["id"] for x in await self.s.tools.call("viz_list", {}, None)], ["X-1"])
        r = await self.client.get("/api/p/visualizer/data/scenarios/X-1.json")
        self.assertEqual((r.status, (await r.json())["id"]), (200, "X-1"))
        self.assertEqual((await self.client.get("/api/p/visualizer/data/../nspace.db")).status, 404)
        self.assertFalse((VIEWER / "scenarios").exists())   # nothing is written next to the player

    async def test_the_guide_tells_which_visualization_and_source(self):
        text = await self.s.tools.call("viz_dsl", {"part": "guide"}, None)
        for s in ("In nspace", '"mode": "staged"', '"mode": "commit"', '"mode": "branches"', '"mode": "patch"', "alternative"):
            self.assertIn(s, text)

    @unittest.skipUnless(HAVE, "git and node")
    async def test_every_kind_of_diff_source(self):
        r = make_repo(self.tmp)
        R = r.as_posix()
        p = (self.tmp / "p.diff").as_posix()
        cases = {
            "worktree": ({"repo": R}, "a\nB\n", "a\nB\nx\ny\n"),
            "staged": ({"repo": R}, "a\nB\n", "a\nB\nx\n"),
            "commit": ({"repo": R, "commit": "feat"}, "a\nb\n", "a\nB\n"),
            "commits": ({"repo": R, "base": "main", "head": "feat"}, "a\nb\nc\n", "a\nB\n"),
            "branches": ({"repo": R, "base": "main", "head": "feat"}, "a\nb\n", "a\nB\n"),
            "patch": ({"repo": R, "patch": p, "base": "HEAD"}, "a\nB\n", "a\nB\nx\ny\n"),
        }
        for mode, (src, before, after) in cases.items():
            with self.subTest(mode=mode):
                res = await self.s.tools.call("viz_source", {"source": {"mode": mode, **src}}, None)
                self.assertTrue(res.get("ok"), res)
                self.assertEqual([f["path"] for f in res["files"]], ["f.txt"])
                self.assertEqual(res["files"][0]["lines"], [before.count("\n"), after.count("\n")])
                self.assertTrue(res["files"][0]["blocks"])
        bad = await self.s.tools.call("viz_source", {"source": {"mode": "nope", "repo": R}}, None)
        self.assertFalse(bad["ok"])
        self.assertIn("branches", bad["error"])

    @unittest.skipUnless(HAVE, "git and node")
    def test_the_texts_of_each_side(self):
        r = make_repo(self.tmp)
        code = ("const d=require('./tools/diffsrc.js');const R=process.argv[1];const out={};"
                "for (const [m,s] of Object.entries(JSON.parse(process.argv[2]))) "
                "{const f=d.changedFiles({mode:m,repo:R,...s})[0];out[m]=[f.before,f.after];}"
                "console.log(JSON.stringify(out))")
        modes = {"commit": {"commit": "main~1"}, "staged": {}, "branches": {"base": "main", "head": "feat"}}
        out = json.loads(subprocess.run(["node", "-e", code, r.as_posix(), json.dumps(modes)], cwd=VIEWER,
                                        capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["commit"], ["", "a\nb\n"])           # the first commit: from nothing
        self.assertEqual(out["staged"], ["a\nB\n", "a\nB\nx\n"])
        self.assertEqual(out["branches"], ["a\nb\n", "a\nB\n"])   # main's own commit is not in it


@unittest.skipUnless(HAVE, "git and node")
class SourceFieldsTest(unittest.TestCase):
    def test_the_compiler_takes_the_new_source_modes(self):
        """the agent's first viz_add failed: 'source: unknown field "commit"'."""
        out = subprocess.run(["node", "-e", "console.log(JSON.stringify(require('./src/dsl.js').FIELDS.source))"], cwd=VIEWER,
                             capture_output=True, text=True, check=True).stdout
        self.assertIn("commit", json.loads(out))
        schema = json.loads((VIEWER / "schema" / "execviz.schema.json").read_text(encoding="utf-8"))
        self.assertIn("branches", json.dumps(schema))


class TitleRequiredTest(unittest.TestCase):
    """"сделаем обязательным параметром в схеме визуализации, чтобы у нее было название"."""

    def test_no_title_is_refused(self):
        sc = {"dsl": 1, "id": "T-1", "kind": "normal", "actors": [{"id": "a", "type": "node", "label": "A"}],
              "steps": [{"text": "x", "ops": []}]}
        js = "const d=require('./src/dsl.js');const r=d.compile(JSON.parse(require('fs').readFileSync(0,'utf8')));console.log(JSON.stringify(r.errors))"
        out = subprocess.run(["node", "-e", js], input=json.dumps(sc), cwd=VIEWER, capture_output=True, text=True).stdout
        self.assertIn('scenario: "title" is required', json.loads(out))
        schema = json.loads((VIEWER / "schema" / "execviz.schema.json").read_text(encoding="utf-8"))
        self.assertIn("title", schema["required"])
