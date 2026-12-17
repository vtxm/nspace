"""Versioned database patches.

The schema version lives in the table `schema_version` (one row). Each patch is a module
`nspace/db/patches/pNNNN_<name>.py` with:

    VERSION = N               # the schema version after this patch; patches go 1, 2, 3...
    DESCRIPTION = "..."
    def apply(conn): ...      # DDL / data changes relative to version N-1

Patch 1 (`p0001_initial.py`) creates every table and index of the first version. A new service on an old
database applies the patches it has not seen, each in its own transaction, in order. A database newer than
the code is refused (the code would not know its schema).

Two processes may start at once: the version is read again inside the patch's write transaction, so a patch
another process already applied is skipped.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
import re
import sqlite3
import time
from types import ModuleType

from nspace.db import Database

log = logging.getLogger("nspace.db")
_NAME = re.compile(r"^p(\d{4})_\w+$")


class SchemaTooNew(RuntimeError):
    pass


def discover(package: str = "nspace.db.patches") -> list[ModuleType]:
    pkg = importlib.import_module(package)
    mods = []
    for info in pkgutil.iter_modules(pkg.__path__):
        m = _NAME.match(info.name)
        if not m:
            continue
        mod = importlib.import_module(f"{package}.{info.name}")
        if getattr(mod, "VERSION", None) != int(m.group(1)):
            raise RuntimeError(f"patch {info.name}: VERSION must be {int(m.group(1))}")
        mods.append(mod)
    mods.sort(key=lambda x: x.VERSION)
    for i, mod in enumerate(mods, 1):
        if mod.VERSION != i:
            raise RuntimeError(f"database patches must be numbered 1..N without gaps; got {mod.__name__}")
    return mods


def _ensure_version_table(c: sqlite3.Connection) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS schema_version (id INTEGER PRIMARY KEY CHECK (id = 1),"
              " version INTEGER NOT NULL, updated_at REAL NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS schema_history (version INTEGER PRIMARY KEY, description TEXT,"
              " applied_at REAL NOT NULL)")
    c.execute("INSERT OR IGNORE INTO schema_version (id, version, updated_at) VALUES (1, 0, ?)", (time.time(),))


def current_version(db: Database) -> int:
    def q(c):
        try:
            r = c.execute("SELECT version FROM schema_version WHERE id = 1").fetchone()
        except sqlite3.OperationalError:
            return 0
        return r[0] if r else 0
    return db.read(q)


def migrate(db: Database, package: str = "nspace.db.patches") -> tuple[int, int]:
    """Bring the schema up to date. Returns (version before, version after)."""
    patches = discover(package)
    target = patches[-1].VERSION if patches else 0
    db.tx(_ensure_version_table)
    before = current_version(db)
    if before > target:
        raise SchemaTooNew(f"database schema v{before} is newer than this code (v{target}); update the service")
    for p in patches:
        if p.VERSION <= before:
            continue

        def step(c, p=p):
            cur = c.execute("SELECT version FROM schema_version WHERE id = 1").fetchone()[0]
            if cur >= p.VERSION:
                return False
            if cur != p.VERSION - 1:
                raise RuntimeError(f"cannot apply patch {p.VERSION} on schema v{cur}")
            p.apply(c)
            c.execute("UPDATE schema_version SET version = ?, updated_at = ? WHERE id = 1", (p.VERSION, time.time()))
            c.execute("INSERT OR REPLACE INTO schema_history (version, description, applied_at) VALUES (?, ?, ?)",
                      (p.VERSION, getattr(p, "DESCRIPTION", ""), time.time()))
            return True

        if db.tx(step):
            log.info("database patch %s applied: %s", p.VERSION, getattr(p, "DESCRIPTION", ""))
    return before, current_version(db)
