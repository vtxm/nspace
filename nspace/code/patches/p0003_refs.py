"""References, our own index (as IDEA's), for every language that has a reader of them (nspace.code.refs): what each
file declares and what each name in its code refers to - code only, never comments, strings or other files.

  facts(oid, lang, version, data)   a file's declarations as its language's resolver needs them (JSON)
  qnames(qname, oid, idx)           a declared type by its qualified name -> the file and its index in facts
  refs(oid, name, refs)             the references of a file to a name: [[line, col, role, argc, recv, scope], ...]

Roles are common to all languages: call, read, write, type, new, mref (a method reference), import, case; recv is the
language's own description of what the name is looked up in, read by its resolver at query time (so a file's rows
depend on its content only: content-addressed as the rest of the index)."""
VERSION = 3
DESCRIPTION = "references: facts, qualified names, references by name"


def apply(conn):
    conn.execute("CREATE TABLE facts (oid TEXT PRIMARY KEY, lang TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL)")
    conn.execute("CREATE TABLE qnames (qname TEXT NOT NULL, oid TEXT NOT NULL, idx INTEGER NOT NULL)")
    conn.execute("CREATE INDEX qnames_qname ON qnames(qname)")
    conn.execute("CREATE INDEX qnames_oid ON qnames(oid)")
    conn.execute("CREATE TABLE refs (oid TEXT NOT NULL, name TEXT NOT NULL, refs TEXT NOT NULL)")
    conn.execute("CREATE INDEX refs_name ON refs(name)")
    conn.execute("CREATE INDEX refs_oid ON refs(oid)")
