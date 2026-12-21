"""A tiny language server for tests: answers from a regex scan of the workspace's .java files."""
import json
import os
import re
import sys
from urllib.parse import quote, unquote, urlparse

root = None
docs = {}


def send(msg):
    body = json.dumps(msg).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def read():
    length = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        line = line.strip()
        if not line:
            break
        k, _, v = line.decode().partition(":")
        if k.lower() == "content-length":
            length = int(v)
    return json.loads(sys.stdin.buffer.read(length))


def uri(p):
    p = os.path.abspath(p).replace("\\", "/")
    return "file://" + quote(p if p.startswith("/") else "/" + p, safe="/:")


def path(u):
    p = unquote(urlparse(u).path)
    return p[1:] if len(p) > 2 and p[2] == ":" else p


def files():
    for d, _, fs in os.walk(root):
        if ".git" in d:
            continue
        for f in fs:
            if f.endswith(".java"):
                p = os.path.join(d, f)
                yield p, docs.get(uri(p)) or open(p, encoding="utf-8").read()


def word_at(u, pos):
    text = docs.get(u) or open(path(u), encoding="utf-8").read()
    line = text.split("\n")[pos["line"]]
    for m in re.finditer(r"\w+", line):
        if m.start() <= pos["character"] <= m.end():
            return m.group(0)
    return ""


def rng(line, col, n):
    return {"start": {"line": line, "character": col}, "end": {"line": line, "character": col + n}}


def decls(word=None):
    for p, text in files():
        for i, line in enumerate(text.split("\n")):
            for m in re.finditer(r"\b(class|interface|void|int|String)\s+(\w+)\s*[({]?", line):
                if word is None or m.group(2) == word:
                    yield p, i, m.start(2), m.group(2), (5 if m.group(1) in ("class", "interface") else 6)


while True:
    msg = read()
    m, mid, prm = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if m == "initialize":
        root = prm["rootPath"]
        send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {
            "definitionProvider": True, "referencesProvider": True, "documentSymbolProvider": True,
            "typeHierarchyProvider": True, "callHierarchyProvider": True, "implementationProvider": True,
            "completionProvider": {"triggerCharacters": ["."]}, "hoverProvider": True, "documentHighlightProvider": True}}})
    elif m == "initialized":
        send({"jsonrpc": "2.0", "id": 900, "method": "workspace/configuration", "params": {"items": [{"section": "java"}]}})
        send({"jsonrpc": "2.0", "method": "$/progress", "params": {"token": "t", "value": {"kind": "begin", "title": "Indexing"}}})
        send({"jsonrpc": "2.0", "method": "$/progress", "params": {"token": "t", "value": {"kind": "end"}}})
    elif m in ("textDocument/didOpen", "textDocument/didChange"):
        u = prm["textDocument"]["uri"]
        docs[u] = prm["textDocument"]["text"] if m.endswith("didOpen") else prm["contentChanges"][-1]["text"]
        # a "diagnostic" for every line that has "oops"
        diags = [{"range": rng(i, line.index("oops"), 4), "severity": 1, "message": "oops is not allowed", "source": "fake"}
                 for i, line in enumerate(docs[u].split("\n")) if "oops" in line]
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": u, "diagnostics": diags}})
    elif m == "textDocument/completion":
        names = sorted({n for _, _, _, n, _ in decls()})
        send({"jsonrpc": "2.0", "id": mid, "result": {"isIncomplete": False, "items": [
            {"label": n, "kind": 2, "detail": "fake", "documentation": {"kind": "markdown", "value": f"doc of {n}"}} for n in names]}})
    elif m == "textDocument/documentHighlight":         # the word's first occurrence only, written: told from the parse's
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        p0 = prm["position"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{"range": {"start": p0, "end": {**p0, "character": p0["character"] + 1}},
                                                       "kind": 3}] if w else []})
    elif m == "textDocument/hover":
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        send({"jsonrpc": "2.0", "id": mid, "result": {"contents": {"kind": "markdown", "value": f"**{w}** hover"}} if w else None})
    elif m == "textDocument/definition":
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        send({"jsonrpc": "2.0", "id": mid, "result": [{"uri": uri(p), "range": rng(i, c, len(n))} for p, i, c, n, _ in decls(w)]})
    elif m == "textDocument/references":
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        out = []
        for p, text in files():
            for i, line in enumerate(text.split("\n")):
                for mm in re.finditer(r"\b%s\b" % re.escape(w), line):
                    out.append({"uri": uri(p), "range": rng(i, mm.start(), len(w))})
        send({"jsonrpc": "2.0", "id": mid, "result": out})
    elif m == "textDocument/documentSymbol":
        p = path(prm["textDocument"]["uri"])
        res = [{"name": n, "kind": k, "range": rng(i, 0, 1), "selectionRange": rng(i, c, len(n)), "children": []}
               for pp, i, c, n, k in decls() if os.path.samefile(pp, p)]
        send({"jsonrpc": "2.0", "id": mid, "result": res})
    elif m == "textDocument/prepareTypeHierarchy":
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        res = [{"name": n, "kind": 5, "uri": uri(p), "range": rng(i, c, len(n)), "selectionRange": rng(i, c, len(n))}
               for p, i, c, n, k in decls(w) if k == 5]
        send({"jsonrpc": "2.0", "id": mid, "result": res})
    elif m in ("typeHierarchy/supertypes", "typeHierarchy/subtypes"):
        item = prm["item"]
        out = []
        for p, text in files():
            for i, line in enumerate(text.split("\n")):
                mm = re.search(r"class (\w+) extends (\w+)", line)
                if not mm:
                    continue
                sub, sup = mm.group(1), mm.group(2)
                if m.endswith("supertypes") and sub == item["name"]:
                    out += [{"name": n, "kind": 5, "uri": uri(pp), "range": rng(ii, c, len(n)), "selectionRange": rng(ii, c, len(n))}
                            for pp, ii, c, n, k in decls(sup) if k == 5]
                if m.endswith("subtypes") and sup == item["name"]:
                    out.append({"name": sub, "kind": 5, "uri": uri(p), "range": rng(i, mm.start(1), len(sub)),
                                "selectionRange": rng(i, mm.start(1), len(sub))})
        send({"jsonrpc": "2.0", "id": mid, "result": out})
    elif m == "textDocument/prepareCallHierarchy":
        w = word_at(prm["textDocument"]["uri"], prm["position"])
        send({"jsonrpc": "2.0", "id": mid, "result": [{"name": w, "kind": 6, "uri": prm["textDocument"]["uri"],
                                                        "range": rng(prm["position"]["line"], 0, 1),
                                                        "selectionRange": rng(prm["position"]["line"], 0, 1)}]})
    elif m == "callHierarchy/incomingCalls":
        send({"jsonrpc": "2.0", "id": mid, "result": [{"from": {"name": "caller", "kind": 6, "uri": prm["item"]["uri"],
                                                                "range": rng(0, 0, 1), "selectionRange": rng(0, 0, 1)},
                                                       "fromRanges": []}]})
    elif m == "callHierarchy/outgoingCalls":
        send({"jsonrpc": "2.0", "id": mid, "result": []})
    elif m == "shutdown":
        send({"jsonrpc": "2.0", "id": mid, "result": None})
    elif m == "exit":
        sys.exit(0)
    elif mid is not None and "result" in msg:
        pass                                   # the client's answer to workspace/configuration
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "result": None})
