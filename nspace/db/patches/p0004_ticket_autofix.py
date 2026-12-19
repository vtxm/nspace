"""Auto-fix as a subscription: a ticket with auto-fix on is subscribed to its agent session. Collectors (the user's
plugins) send it events - what happened (a failed CI, a review, a conflict with main...), the details (where the logs
are, which tests failed...) and a prompt for the agent; nspace sends them into the ticket's session, which wakes up and
works on it. Every event is logged here: delivered, waiting for a session, or skipped (auto-fix off, seen already).
"""
VERSION = 4
DESCRIPTION = "ticket auto-fix: the subscribed session, the log of the collectors' events"

DDL = r"""
-- the session auto-fix sends to; NULL: the ticket's latest linked session at the time of the event
ALTER TABLE ticket_state ADD COLUMN autofix_session TEXT;

CREATE TABLE ticket_autofix_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_key  TEXT NOT NULL,
    kind        TEXT NOT NULL,            -- what happened: ci_failed | review | conflict | <the collector's own>
    source      TEXT,                     -- the collector
    title       TEXT,                     -- one line for the user and the agent
    prompt      TEXT,                     -- what the agent is asked to do
    meta        TEXT,                     -- JSON: the details as the collector found them (logs, tests, comments)
    dedupe      TEXT,                     -- the same event again (a collector polls): not sent twice
    status      TEXT NOT NULL,            -- delivered | no_session (queued for the user) | off | duplicate
    session_id  TEXT,
    message_id  INTEGER,                  -- the inbox message it became
    at          REAL NOT NULL
);
CREATE INDEX ticket_autofix_log_ticket ON ticket_autofix_log(ticket_key, at);
CREATE INDEX ticket_autofix_log_dedupe ON ticket_autofix_log(ticket_key, dedupe)
"""


def apply(conn):
    for stmt in DDL.split(";\n"):
        stmt = stmt.strip()
        if stmt and not all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
            conn.execute(stmt)
