import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

from nspace.db import Database
from nspace.db.migrate import SchemaTooNew, current_version, migrate


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(Path(tempfile.mkdtemp()) / "t.db")

    def test_fresh_and_idempotent(self):
        self.assertEqual(migrate(self.db), (0, 7))
        self.assertEqual(migrate(self.db), (7, 7))
        tables = {r["name"] for r in self.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("events", "jobs", "schedules", "records", "props", "blobs", "tickets", "sessions", "inbox",
                  "ticket_tracks", "ticket_state", "attention_queue", "ticket_actions", "ticket_candidates", "schedule_runs"):
            self.assertIn(t, tables)

    def test_new_patch_applies_on_old_db(self):
        migrate(self.db)
        self.db.execute("INSERT INTO kv (key, value, updated_at) VALUES ('a', '1', 0)")
        pkg = types.ModuleType("fakepatches")
        pkg.__path__ = []
        sys.modules["fakepatches"] = pkg
        # a package with the real patches and a new one
        d = Path(tempfile.mkdtemp())
        (d / "fakepatches").mkdir()
        (d / "fakepatches" / "__init__.py").write_text("")
        (d / "fakepatches" / "p0001_initial.py").write_text("from nspace.db.patches.p0001_initial import *\n")
        (d / "fakepatches" / "p0002_threads_to_files.py").write_text("from nspace.db.patches.p0002_threads_to_files import *\n")
        (d / "fakepatches" / "p0003_tickets_board.py").write_text("from nspace.db.patches.p0003_tickets_board import *\n")
        (d / "fakepatches" / "p0004_ticket_autofix.py").write_text("from nspace.db.patches.p0004_ticket_autofix import *\n")
        (d / "fakepatches" / "p0005_schedule_runs.py").write_text("from nspace.db.patches.p0005_schedule_runs import *\n")
        (d / "fakepatches" / "p0006_filter_group_by.py").write_text("from nspace.db.patches.p0006_filter_group_by import *\n")
        (d / "fakepatches" / "p0007_autofix_problems.py").write_text("from nspace.db.patches.p0007_autofix_problems import *\n")
        (d / "fakepatches" / "p0008_note.py").write_text(
            "VERSION = 8\nDESCRIPTION = 'kv note'\n"
            "def apply(c):\n    c.execute('ALTER TABLE kv ADD COLUMN note TEXT')\n")
        del sys.modules["fakepatches"]
        sys.path.insert(0, str(d))
        try:
            self.assertEqual(migrate(self.db, "fakepatches"), (7, 8))
            self.assertEqual(self.db.one("SELECT value, note FROM kv WHERE key='a'"), {"value": 1, "note": None})
            self.assertEqual(current_version(self.db), 8)
            with self.assertRaises(SchemaTooNew):
                migrate(self.db)          # the real package knows only v7
        finally:
            sys.path.remove(str(d))
            for m in [m for m in sys.modules if m.startswith("fakepatches")]:
                del sys.modules[m]

    def test_concurrent_writers_and_readers(self):
        migrate(self.db)
        errors = []

        def writer(n):
            try:
                for i in range(200):
                    self.db.tx(lambda c, i=i: c.execute("INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?)",
                                                   (f"{n}-{i}", "x", time.time())))
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        def reader():
            try:
                for _ in range(200):
                    self.db.one("SELECT COUNT(*) AS n FROM kv")
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=writer, args=(n,)) for n in range(6)] + [threading.Thread(target=reader) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM kv")["n"], 1200)

    def test_rollback(self):
        migrate(self.db)
        with self.assertRaises(RuntimeError):
            def bad(c):
                c.execute("INSERT INTO kv (key, value, updated_at) VALUES ('z', '1', 0)")
                raise RuntimeError("boom")
            self.db.tx(bad)
        self.assertIsNone(self.db.one("SELECT * FROM kv WHERE key='z'"))
