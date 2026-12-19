"""Every run of a scheduled task: when, how long, how it ended and what each handler said (the error, the traceback).
The task manager (File -> Scheduled Tasks) lists them; a failed run is a problem in the status line's corner until the
user has looked at it (seen) or the task runs fine again.
"""
VERSION = 5
DESCRIPTION = "schedule_runs: the history of the scheduled tasks' runs"

DDL = r"""
CREATE TABLE schedule_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    started_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,            -- running | ok | error | no-handlers | interrupted (the service stopped)
    manual      INTEGER NOT NULL DEFAULT 0,
    missed      INTEGER NOT NULL DEFAULT 0,
    outcomes    TEXT,                     -- JSON: [{owner, ok, ms, result | error, traceback}]
    error       TEXT,
    seen        INTEGER NOT NULL DEFAULT 0  -- the user dismissed it as a problem
);
CREATE INDEX schedule_runs_name ON schedule_runs(name, id)
"""


def apply(conn):
    for stmt in DDL.split(";\n"):
        stmt = stmt.strip()
        if stmt and not all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
            conn.execute(stmt)
