"""The trigram index keeps no positions (detail=none): ~8x smaller, same results and speed for LIKE / GLOB
substring queries (matches are re-checked against the stored text anyway)."""
VERSION = 2
DESCRIPTION = "trigram FTS without positions (detail=none)"


def apply(conn):
    conn.execute("DROP TRIGGER IF EXISTS blob_text_ai")
    conn.execute("DROP TRIGGER IF EXISTS blob_text_ad")
    conn.execute("DROP TABLE IF EXISTS blob_fts")
    conn.execute("CREATE VIRTUAL TABLE blob_fts USING fts5(text, content='blob_text', content_rowid='id',"
                 " tokenize='trigram', detail=none)")
    conn.execute("CREATE TRIGGER blob_text_ai AFTER INSERT ON blob_text BEGIN"
                 " INSERT INTO blob_fts(rowid, text) VALUES (new.id, new.text); END")
    conn.execute("CREATE TRIGGER blob_text_ad AFTER DELETE ON blob_text BEGIN"
                 " INSERT INTO blob_fts(blob_fts, rowid, text) VALUES ('delete', old.id, old.text); END")
    conn.execute("INSERT INTO blob_fts(blob_fts) VALUES ('rebuild')")
