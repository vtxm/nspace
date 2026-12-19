"""The user's own ticket board (the system plugin `tickets`): what they follow and why, their own sub-status of a
ticket, the attention queue, and the board's configuration (columns, sub-statuses, card fields, quick filters).

The tracker's data stays in `tickets` / `prs` / `ticket_sessions` (collectors write it); these tables hold only what
belongs to this user and exists in no tracker. Nothing here is hard-coded: the user's agent fills the configuration
tables for the user's infrastructure (the skill `nspace-tickets`).
"""
VERSION = 3
DESCRIPTION = "ticket board: tracks, own state, sub-status log, attention queue, columns, sub-statuses, fields, filters, actions"

DDL = r"""
-- why a ticket is on the board: one row per reason (it leaves the board when no reason is left)
CREATE TABLE ticket_tracks (
    ticket_key  TEXT NOT NULL,
    source      TEXT NOT NULL,            -- mine | session | queue | review | watch | filter:<id> | <plugin>
    reason      TEXT,                     -- for the user: "reviewer", "in session X", "JQL: my team's bugs"
    ref         TEXT,                     -- what it came from: a session id, a PR id, a filter id
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    expires_at  REAL,                     -- a source that is re-collected sets a TTL: stale reasons go away
    PRIMARY KEY (ticket_key, source)
);
CREATE INDEX ticket_tracks_source ON ticket_tracks(source);
CREATE INDEX ticket_tracks_expires ON ticket_tracks(expires_at);

-- what no tracker has: the user's sub-status, auto-fix, hidden from the board.
-- The attention queue follows the sub-status (a state machine): a ticket whose sub-status is not quiet is in the queue
-- until the user marks it seen; seen holds until the sub-status changes or is renewed (new information in it).
CREATE TABLE ticket_state (
    ticket_key  TEXT PRIMARY KEY,
    substatus   TEXT,                     -- ticket_substatuses.id; NULL: quiet
    note        TEXT,                     -- why this sub-status ("the author answered the 2nd review")
    substatus_at REAL,                    -- when the sub-status was set (changed, or renewed by a collector)
    seen_at     REAL,                     -- when the user marked it seen; seen_at >= substatus_at: not in the queue
    autofix     INTEGER NOT NULL DEFAULT 0,   -- plugins act on it by themselves (a failed CI -> fix it)
    hidden      INTEGER NOT NULL DEFAULT 0,   -- the user took it off the board (comes back with a new reason)
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX ticket_state_autofix ON ticket_state(autofix);

-- the set of sub-statuses is the user's own. quiet = the white list: in a quiet sub-status the ticket is not in the
-- attention queue; in every other one it is (a new sub-status is loud by default: no reaction is missed)
CREATE TABLE ticket_substatuses (
    id          TEXT PRIMARY KEY,         -- re_review
    title       TEXT NOT NULL,            -- "Look again: fixed after review"
    color       TEXT,                     -- CSS color of its chip
    quiet       INTEGER NOT NULL DEFAULT 0,   -- 1: needs no reaction (waiting for others, in progress, done...)
    description TEXT,                     -- when a collector sets it (for the agent)
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL
);

-- every change of a ticket's sub-status and every "seen": why it came into the queue, why it left
CREATE TABLE ticket_substatus_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_key  TEXT NOT NULL,
    event       TEXT NOT NULL,            -- set | renew | seen | queued | left
    from_sub    TEXT,
    to_sub      TEXT,
    note        TEXT,
    source      TEXT,                     -- user | <plugin> | <session id>
    at          REAL NOT NULL
);
CREATE INDEX ticket_substatus_log_ticket ON ticket_substatus_log(ticket_key, id);

-- the board's columns: the tracker's statuses grouped (no rows: one column per status on the board)
CREATE TABLE ticket_columns (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    statuses    TEXT NOT NULL,            -- JSON list of tracker statuses, case ignored
    color       TEXT,
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL
);

-- fields shown on a card and in the ticket's window, as colored chips
CREATE TABLE ticket_fields (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    path        TEXT NOT NULL,            -- a tickets column (priority) or data.<path> (data.sprint), state.<col>
    on_card     INTEGER NOT NULL DEFAULT 1,
    colors      TEXT,                     -- JSON {value: color}; "*": the color of any other value
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL
);

-- quick filters: rules over the fields here (local) or a query of the tracker (tracker: a collector runs it and
-- tracks the tickets it finds with source filter:<id>)
CREATE TABLE ticket_filters (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'local',   -- local | tracker
    rules       TEXT,                     -- JSON [{field, op: eq|ne|in|contains|empty|set, value}], all must hold
    tracker     TEXT,                     -- jira | youtrack | github | ...
    query       TEXT,                     -- the tracker's query (JQL...)
    view        TEXT NOT NULL DEFAULT 'board',   -- board: the board narrowed by it | list: a list of the tickets it selects
    sort        INTEGER NOT NULL DEFAULT 0,
    last_run    REAL,
    last_error  TEXT,
    updated_at  REAL NOT NULL
);

-- buttons on a ticket's card and in its window (the user's own): ask the agent, run an IDE command, open a link...
CREATE TABLE ticket_actions (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'agent',   -- agent | command | tool | rpc | url
    target      TEXT,                     -- agent: the prompt ({key} {title} {url} {reason} {status} {substatus} ...),
                                          -- command / tool: its id; rpc: plugin.method; url: the link
    args        TEXT,                     -- JSON args of a command / tool / rpc; strings may have {key}...
    color       TEXT,                     -- CSS color; agent buttons are violet unless set
    place       TEXT NOT NULL DEFAULT 'both',    -- card | modal | both
    rules       TEXT,                     -- JSON: shown only for tickets that pass these rules (as ticket_filters)
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL
);

-- needs a reaction: the user's queue
CREATE TABLE attention_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_key  TEXT NOT NULL,
    reason      TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'manual',  -- substatus: kept by the ticket's sub-status | manual: queued by hand / a plugin
    source      TEXT,                     -- user | <plugin> | <session id>
    actions     TEXT,                     -- JSON [{title, command?, args?, url?, tool?, rpc?, plugin?}]
    dedupe      TEXT,                     -- one open item per (ticket, dedupe): a collector re-adding it is a no-op
    pos         REAL NOT NULL,            -- order: smaller first
    status      TEXT NOT NULL DEFAULT 'open',    -- open | seen | resolved (its sub-status became quiet)
    created_at  REAL NOT NULL,
    seen_at     REAL
);
CREATE INDEX attention_open ON attention_queue(status, pos);
CREATE INDEX attention_ticket ON attention_queue(ticket_key, status);
CREATE UNIQUE INDEX attention_dedupe ON attention_queue(ticket_key, dedupe) WHERE status = 'open' AND dedupe IS NOT NULL;

-- ticket candidates: something happened somewhere (an alert, a failed nightly build, a message in a chat, a log line)
-- and a plugin suggests a ticket for it; the user reads it and acts by the plugin's buttons, or dismisses it
CREATE TABLE ticket_candidates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    body        TEXT,                     -- what happened, markdown
    source      TEXT,                     -- the plugin (or session) that found it
    url         TEXT,                     -- where it happened
    project     TEXT,                     -- a suggested tracker project / component
    actions     TEXT,                     -- JSON [{title, kind: agent|command|tool|rpc|url, target?, text?, args?, color?}]
    data        TEXT,                     -- JSON: anything else of the plugin's
    dedupe      TEXT,                     -- one candidate per dedupe key: a plugin re-adding it updates it
    status      TEXT NOT NULL DEFAULT 'open',    -- open | dismissed | done (a ticket was made: ticket_key)
    ticket_key  TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX ticket_candidates_open ON ticket_candidates(status, created_at);
CREATE UNIQUE INDEX ticket_candidates_dedupe ON ticket_candidates(dedupe) WHERE dedupe IS NOT NULL
"""


def apply(conn):
    for stmt in DDL.split(";\n"):
        stmt = stmt.strip()
        if stmt and not all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
            conn.execute(stmt)
