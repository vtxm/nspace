"""Auto-fix that did not work is a problem (the IDE's red light): the send failed (its error), no session took it, the
session did not take the message in time. seen: the user dismissed it."""
VERSION = 7
DESCRIPTION = "ticket_autofix_log.error, seen"


def apply(conn):
    conn.execute("ALTER TABLE ticket_autofix_log ADD COLUMN error TEXT")
    conn.execute("ALTER TABLE ticket_autofix_log ADD COLUMN seen INTEGER NOT NULL DEFAULT 0")
