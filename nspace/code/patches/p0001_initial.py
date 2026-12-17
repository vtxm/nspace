"""Code index v1. Content-addressed: everything parsed is keyed by the git blob id of the file's content, so all
worktrees of a repository share it. A worktree's files = the baseline snapshot overridden by its delta."""
VERSION = 1
DESCRIPTION = "code index: blobs, trigram text, symbols, baseline snapshot, worktree deltas"

DDL = [
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)",
    # one row per indexed content
    """CREATE TABLE blobs (
        oid TEXT PRIMARY KEY,
        path_hint TEXT,                -- a path it was seen at (its extension picks the grammar)
        size INTEGER,
        state TEXT NOT NULL,           -- text | binary | large | missing | error
        nsymbols INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        indexed_at REAL NOT NULL)""",
    "CREATE TABLE blob_text (id INTEGER PRIMARY KEY, oid TEXT NOT NULL UNIQUE, text TEXT NOT NULL)",
    "CREATE VIRTUAL TABLE blob_fts USING fts5(text, content='blob_text', content_rowid='id', tokenize='trigram')",
    "CREATE TRIGGER blob_text_ai AFTER INSERT ON blob_text BEGIN INSERT INTO blob_fts(rowid, text) VALUES (new.id, new.text); END",
    "CREATE TRIGGER blob_text_ad AFTER DELETE ON blob_text BEGIN INSERT INTO blob_fts(blob_fts, rowid, text) VALUES ('delete', old.id, old.text); END",
    """CREATE TABLE symbols (
        oid TEXT NOT NULL, name TEXT NOT NULL, qualified TEXT, kind TEXT, line INTEGER, col INTEGER,
        begin_line INTEGER, end_line INTEGER, depth INTEGER, owner TEXT, container TEXT, bases TEXT, types TEXT)""",
    "CREATE INDEX symbols_oid ON symbols(oid)",
    "CREATE INDEX symbols_name ON symbols(name COLLATE NOCASE)",
    "CREATE INDEX symbols_kind ON symbols(kind)",
    # the baseline (main/master) snapshot; rows of a new commit are written before the switch (meta.base_commit)
    "CREATE TABLE base_files (commit_id TEXT NOT NULL, path TEXT NOT NULL, oid TEXT NOT NULL, PRIMARY KEY (commit_id, path))",
    "CREATE INDEX base_files_oid ON base_files(oid)",
    """CREATE TABLE worktrees (
        id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, git_dir TEXT, head TEXT, branch TEXT, base_commit TEXT,
        status_sig TEXT, synced_at REAL, opened_at REAL, last_used REAL)""",
    # path -> content of this worktree where it differs from the baseline; oid NULL = the file is absent here
    """CREATE TABLE delta (
        worktree_id INTEGER NOT NULL REFERENCES worktrees(id) ON DELETE CASCADE, path TEXT NOT NULL, oid TEXT,
        source TEXT, PRIMARY KEY (worktree_id, path))""",
    "CREATE INDEX delta_oid ON delta(oid)",
]


def apply(conn):
    for stmt in DDL:
        conn.execute(stmt)
