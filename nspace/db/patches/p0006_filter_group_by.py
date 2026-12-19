"""A quick filter groups what it shows: by a field of the ticket (status, sub-status, assignee, priority, data.<x>...).
On the board the lanes are its groups instead of the people; a list shows each group under its name, a gap between."""
VERSION = 6
DESCRIPTION = "ticket_filters.group_by"


def apply(conn):
    conn.execute("ALTER TABLE ticket_filters ADD COLUMN group_by TEXT")
