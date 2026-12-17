"""Schema v1: every table and index of the first version."""
VERSION = 1
DESCRIPTION = "initial schema"

DDL = r"""
CREATE TABLE kv (
    key         TEXT PRIMARY KEY,
    value       TEXT,
    updated_at  REAL NOT NULL
);

-- ---------------------------------------------------------------- events, jobs, schedules
CREATE TABLE events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    topic       TEXT NOT NULL,
    source      TEXT,
    session_id  TEXT,
    data        TEXT,
    expires_at  REAL
);
CREATE INDEX events_topic ON events(topic, id);
CREATE INDEX events_expires ON events(expires_at);

CREATE TABLE jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    lane        TEXT NOT NULL,
    status      TEXT NOT NULL,            -- queued | running | done | failed | cancelled
    params      TEXT,
    progress    TEXT,                     -- list of stage reports
    result      TEXT,
    error       TEXT,
    owner       TEXT,
    created_at  REAL NOT NULL,
    started_at  REAL,
    finished_at REAL,
    expires_at  REAL
);
CREATE INDEX jobs_status ON jobs(status, created_at);
CREATE INDEX jobs_expires ON jobs(expires_at);

CREATE TABLE schedules (
    name        TEXT PRIMARY KEY,
    spec        TEXT NOT NULL,
    owner       TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_run    REAL,
    next_run    REAL,
    last_status TEXT,
    last_error  TEXT,
    runs        INTEGER NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------- plugins: generic storage (no schema changes)
CREATE TABLE plugins (
    name        TEXT PRIMARY KEY,
    version     TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    state       TEXT,
    updated_at  REAL NOT NULL
);

-- a plugin's documents (any JSON), keyed by (plugin, kind, key)
CREATE TABLE records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    plugin      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    data        TEXT,
    ref_entity  TEXT,                     -- optional link to a core entity: ticket / pr / build / person / session
    ref_id      TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    expires_at  REAL,
    UNIQUE (plugin, kind, key)
);
CREATE INDEX records_ref ON records(ref_entity, ref_id);
CREATE INDEX records_expires ON records(expires_at);
CREATE INDEX records_updated ON records(plugin, kind, updated_at);

-- "property" table: an additional property of any object, added by a plugin
CREATE TABLE props (
    entity      TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    plugin      TEXT NOT NULL,
    name        TEXT NOT NULL,
    value       TEXT,
    updated_at  REAL NOT NULL,
    expires_at  REAL,
    PRIMARY KEY (entity, entity_id, plugin, name)
);
CREATE INDEX props_name ON props(plugin, name);
CREATE INDEX props_expires ON props(expires_at);

-- large data (logs, artifacts) lives in files; the row describes it
CREATE TABLE blobs (
    id          TEXT PRIMARY KEY,
    plugin      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    key         TEXT,
    path        TEXT NOT NULL,            -- relative to <data_dir>/files
    size        INTEGER,
    mime        TEXT,
    ref_entity  TEXT,
    ref_id      TEXT,
    created_at  REAL NOT NULL,
    expires_at  REAL
);
CREATE INDEX blobs_ref ON blobs(ref_entity, ref_id);
CREATE INDEX blobs_key ON blobs(plugin, kind, key);
CREATE INDEX blobs_expires ON blobs(expires_at);

-- ---------------------------------------------------------------- people and work
CREATE TABLE teams (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    lead        TEXT,
    data        TEXT,
    updated_at  REAL NOT NULL
);

CREATE TABLE people (
    id          TEXT PRIMARY KEY,         -- stable login / account id
    name        TEXT,
    email       TEXT,
    team_id     TEXT REFERENCES teams(id) ON DELETE SET NULL,
    github      TEXT,
    jira        TEXT,
    is_me       INTEGER NOT NULL DEFAULT 0,
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX people_team ON people(team_id);
CREATE INDEX people_github ON people(github);
CREATE INDEX people_jira ON people(jira);

CREATE TABLE components (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    team_id     TEXT REFERENCES teams(id) ON DELETE SET NULL,
    paths       TEXT,                     -- JSON list of code path globs
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX components_team ON components(team_id);

CREATE TABLE tickets (
    key         TEXT PRIMARY KEY,         -- PROJ-123
    tracker     TEXT,
    title       TEXT,
    status      TEXT,
    type        TEXT,
    priority    TEXT,
    assignee    TEXT,
    reporter    TEXT,
    component   TEXT,
    epic        TEXT,
    url         TEXT,
    tracked     TEXT,                     -- why it is here: mine | review | watch | session | triage
    data        TEXT,
    created_at  REAL,
    updated_at  REAL NOT NULL
);
CREATE INDEX tickets_status ON tickets(status);
CREATE INDEX tickets_assignee ON tickets(assignee);

CREATE TABLE prs (
    id          TEXT PRIMARY KEY,         -- owner/repo#123
    repo        TEXT NOT NULL,
    number      INTEGER NOT NULL,
    title       TEXT,
    state       TEXT,
    author      TEXT,
    branch      TEXT,
    base        TEXT,
    head_sha    TEXT,
    url         TEXT,
    ticket_key  TEXT,
    ci_state    TEXT,
    review_state TEXT,
    mergeable   TEXT,
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX prs_ticket ON prs(ticket_key);
CREATE INDEX prs_author ON prs(author);

CREATE TABLE builds (
    id          TEXT PRIMARY KEY,         -- system:server-side id
    system      TEXT NOT NULL,            -- teamcity | jenkins | github
    job         TEXT,
    number      TEXT,
    status      TEXT,
    branch      TEXT,
    pr_id       TEXT,
    url         TEXT,
    log_blob    TEXT,
    started_at  REAL,
    finished_at REAL,
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX builds_pr ON builds(pr_id);
CREATE INDEX builds_job ON builds(system, job, started_at);

-- ---------------------------------------------------------------- agent sessions
CREATE TABLE sessions (
    id          TEXT PRIMARY KEY,         -- agent's session id (Claude Code: UUID)
    agent       TEXT NOT NULL DEFAULT 'claude',
    name        TEXT,                     -- current title; may change (renamed by a skill or by the user)
    cwd         TEXT,
    branch      TEXT,
    transcript  TEXT,
    host        TEXT,                     -- machine where the agent runs (local service id)
    status      TEXT,                     -- active | idle | ended
    started_at  REAL,
    last_seen   REAL,
    data        TEXT,
    updated_at  REAL NOT NULL
);
CREATE INDEX sessions_name ON sessions(name);
CREATE INDEX sessions_seen ON sessions(last_seen);

-- every name a session ever had: an address keeps working after a rename
CREATE TABLE session_aliases (
    alias       TEXT NOT NULL,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    created_at  REAL NOT NULL,
    PRIMARY KEY (alias, session_id)
);
CREATE INDEX session_aliases_session ON session_aliases(session_id);

CREATE TABLE ticket_sessions (
    ticket_key  TEXT NOT NULL,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role        TEXT,
    created_at  REAL NOT NULL,
    PRIMARY KEY (ticket_key, session_id)
);
CREATE INDEX ticket_sessions_session ON ticket_sessions(session_id);

-- messages from the system to an agent session
CREATE TABLE inbox (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,            -- message | voice | batch | event | ...
    text        TEXT NOT NULL,
    meta        TEXT,
    channel     TEXT NOT NULL DEFAULT 'auto',   -- auto | mcp | listen | hook | pipe
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | delivered | acked | failed
    delivered_via TEXT,
    created_at  REAL NOT NULL,
    delivered_at REAL,
    acked_at    REAL,
    error       TEXT,
    expires_at  REAL
);
CREATE INDEX inbox_pending ON inbox(session_id, status, id);
CREATE INDEX inbox_expires ON inbox(expires_at);

-- ---------------------------------------------------------------- frontends and discussion threads
CREATE TABLE frontends (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,            -- web | vscode | ...
    name        TEXT,
    capabilities TEXT,
    meta_schema TEXT,                     -- metadata the frontend attaches to its messages
    registered_at REAL NOT NULL,
    last_seen   REAL NOT NULL
);

CREATE TABLE threads (
    id          TEXT PRIMARY KEY,
    session_id  TEXT,
    frontend_id TEXT,
    title       TEXT,
    anchor      TEXT,                     -- JSON: repo, branch, rev, file, range, snippet, context
    status      TEXT NOT NULL DEFAULT 'open',
    meta        TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    expires_at  REAL
);
CREATE INDEX threads_session ON threads(session_id, updated_at);

CREATE TABLE batches (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    frontend_id TEXT,
    status      TEXT NOT NULL DEFAULT 'sent',   -- sent | partial | answered
    inbox_id    INTEGER,
    meta        TEXT,
    created_at  REAL NOT NULL,
    answered_at REAL
);
CREATE INDEX batches_session ON batches(session_id, created_at);

CREATE TABLE thread_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    batch_id    TEXT,
    role        TEXT NOT NULL,            -- user | agent | system
    text        TEXT NOT NULL,
    meta        TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX thread_messages_thread ON thread_messages(thread_id, id);
CREATE INDEX thread_messages_batch ON thread_messages(batch_id);
"""


def apply(conn):
    for stmt in DDL.split(";\n"):
        stmt = stmt.strip()
        if stmt and not all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
            conn.execute(stmt)
