"""Code discussion threads move from the database to files (<data>/threads, see nspace/threads.py)."""
VERSION = 2
DESCRIPTION = "threads, thread messages and batches are files now"


def apply(conn):
    for t in ("thread_messages", "batches", "threads"):
        conn.execute(f"DROP TABLE IF EXISTS {t}")
