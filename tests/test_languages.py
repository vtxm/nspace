"""Several providers for a language: the user's choice (Settings -> Languages) and custom servers (lang_custom)."""
import json
import unittest

from aiohttp.test_utils import TestClient, TestServer

from nspace.code.languages import LanguageSpec, Registry
from tests.helpers import make_service


class RegistryTest(unittest.TestCase):
    def test_choice_and_fallbacks(self):
        r, changed = Registry(), []
        r.on_change = changed.append
        r.register(LanguageSpec("java", (".java",), tree_sitter=("tree_sitter_java", "language"), title="JDT"), "lang_java")
        r.register(LanguageSpec("java", (".java",), title="mine"), "custom:mine")
        self.assertEqual(r.for_path("A.java").owner, "lang_java")          # a plugin's server before a custom one
        r.choose("java", "custom:mine")
        self.assertEqual(r.for_path("A.java").owner, "custom:mine")
        self.assertEqual(changed, ["java"])
        self.assertEqual(r.grammars()[".java"], ("tree_sitter_java", "language"))   # the index keeps a grammar
        r.unregister_owner("custom:mine")
        self.assertEqual(r.for_path("A.java").owner, "lang_java")
        info = r.info()[0]
        self.assertEqual([p["title"] for p in info["providers"]], ["JDT"])


class ServiceLanguagesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.svc, self.tmp = make_service()
        await self.svc.start()

    async def asyncTearDown(self):
        await self.svc.stop()

    async def test_custom_server_and_choice_persist(self):
        from nspace.web.server import make_app
        async with TestClient(TestServer(make_app(self.svc))) as c:
            r = await c.post("/api/languages/custom", json={"servers": [
                {"id": "fake", "language": "java", "title": "Fake Java", "command": ["fake-lsp", "--root", "{root}"]}]})
            self.assertEqual(r.status, 200, await r.text())
            java = next(l for l in (await r.json())["languages"] if l["name"] == "java")
            self.assertIn("custom:fake", [p["owner"] for p in java["providers"]])
            r = await c.post("/api/languages/choose", json={"language": "java", "provider": "custom:fake"})
            self.assertEqual(r.status, 200)
            spec = self.svc.languages.for_path("x/A.java")
            self.assertEqual(spec.title, "Fake Java")
            self.assertEqual(spec.server("/p", "/d").command[1:], ["--root", "/p"])
            prefs = json.loads((self.svc.config.data_dir / "languages.json").read_text())
            self.assertEqual(prefs["choice"], {"java": "custom:fake"})
            r = await c.post("/api/languages/choose", json={"language": "java", "provider": "nope"})
            self.assertEqual(r.status, 400)
