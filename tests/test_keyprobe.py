"""`nspace keys`: the window's combinations, and what a terminal passed for each."""
import shutil
import tempfile
import unittest
from pathlib import Path

from nspace.ide.keyprobe import KeyProbe, combos, norm_textual, norm_window


class KeyProbeTest(unittest.IsolatedAsyncioTestCase):
    def test_the_window_combinations_are_all_there(self):
        keys = [k for k, _ in combos()]
        for k in ("Ctrl+Shift+A", "Ctrl+Alt+]", "Ctrl+Tab", "Ctrl+1", "Alt+F7", "Ctrl+Alt+Shift+Left", "Shift+Escape"):
            self.assertIn(k, keys)
        self.assertEqual(len(keys), len({k.lower() for k in keys}))

    def test_names_compare(self):
        self.assertEqual(norm_window("Ctrl+Shift+N"), norm_textual("ctrl+shift+n"))
        self.assertEqual(norm_window("Ctrl+Shift+N"), norm_textual("ctrl+N"))
        self.assertEqual(norm_window("Shift+Tab"), norm_textual("backtab"))
        self.assertEqual(norm_window("Ctrl+="), norm_textual("ctrl+equals_sign"))
        self.assertNotEqual(norm_window("Ctrl+Shift+N"), norm_textual("ctrl+n"))

    async def test_asks_records_and_saves(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            app = KeyProbe(tmp, [("Ctrl+Shift+N", "file"), ("Ctrl+1", "bookmark"), ("Ctrl+Tab", "switcher"), ("F7", "next")])
            async with app.run_test() as pilot:
                await pilot.press("ctrl+shift+n")
                await pilot.pause(0.6)
                await pilot.press("1")                 # what a legacy terminal sends for Ctrl+1
                await pilot.pause(0.6)
                await pilot.press("x")                 # the terminal took Ctrl+Tab
                await pilot.press("q")
                await pilot.pause(0.2)
            r = app.results
            self.assertEqual([(x["combo"], x["ok"], x["got"]) for x in r],
                             [("Ctrl+Shift+N", True, ["ctrl+shift+n"]), ("Ctrl+1", False, ["1"]), ("Ctrl+Tab", False, [])])
            text = app.report.read_text(encoding="utf-8")
            self.assertIn("passed 1 of 3 asked (4 in all)", text)
            self.assertIn("taken by the terminal", text)
        finally:
            shutil.rmtree(tmp, True)
