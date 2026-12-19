"""The execution graph in the terminal IDE: a tree in the bottom panel (what runs after the method at the caret, what
leads to it, the graph of a method by name, the agent's exec.graph.show); Enter or a click on a node opens its code.
The window's picture of the graph needs a browser; the tree has the same nodes and edges."""
from __future__ import annotations

import os

from rich.text import Text


def tree_of(g: dict, base: str) -> list[dict]:
    nodes = {n["id"]: n for n in g.get("nodes") or []}
    out: dict = {}
    for e in g.get("edges") or []:
        a, b = (e["dst"], e["src"]) if g.get("direction") == "in" else (e["src"], e["dst"])
        out.setdefault(a, []).append((e, b))

    def where(n):
        p = n.get("path") or ""
        return os.path.join(base, p) if p and not os.path.isabs(p) and base else p

    def lab(n, e=None):
        t = Text()
        if e:
            t.append(f"{e['kind']}{'(' + e['label'] + ')' if e.get('label') else ''} ", style="dim")
        t.append(n["label"], style="bold")
        t.append(f"  {os.path.basename(n.get('path') or '')}:{n.get('line') or ''}", style="dim")
        return t
    seen: set = set()

    def kids(nid, depth):
        if nid in seen or depth > 12:
            return []
        seen.add(nid)
        res = []
        for e, b in out.get(nid, []):
            n = nodes.get(b)
            if not n:
                continue
            res.append({"label": lab(n, e), "path": where(n), "line": e.get("line") or n.get("line"),
                        "expand": depth < 2, "children": kids(b, depth + 1) if b not in seen else []})
        return res
    root = nodes.get(g.get("root"))
    if not root:
        return []
    return [{"label": lab(root), "path": where(root), "line": root.get("line"), "expand": True, "children": kids(root["id"], 0)}]


def activate(tui):
    def show(g: dict, title: str):
        nodes = g.get("nodes") or []
        root = next((n for n in nodes if n["id"] == g.get("root")), None)
        tui.ui.tree(f"{title} {root['label'] if root else ''} — {len(nodes)} nodes{' (cut)' if g.get('truncated') else ''}",
                    tree_of(g, g.get("project") or tui.project()))

    async def here(direction="out", **a):
        h = tui.editor.here()
        if not h:
            return tui.ui.notify("put the caret in a method", severity="warning")
        g = await tui.backend.call("graph", {"root": tui.project(), "start": {"file": h["file"], "line": h["line"]}, "direction": direction})
        show(g, "What leads to" if direction == "in" else "Execution graph from")

    async def find(**a):
        async def src(q):
            return await tui.backend.call("find", {"root": tui.project(), "query": q}) if len(q) >= 2 else []

        async def take(m):
            show(await tui.backend.call("graph", {"root": tui.project(), "start": m["id"]}), "Execution graph of")
        tui.ui.pick("Execution Graph of Method (Class.method)", src,
                    lambda m, q: Text.assemble((m.get("label") or m["id"], "bold"), (f"  {m.get('path') or ''}", "dim")), take,
                    allow_empty=False)

    async def graph_show(graph=None, title=None, start=None, depth=None, direction="out", **a):
        if not graph and start:
            graph = await tui.backend.call("graph", {"root": tui.project(), "start": start, "depth": depth, "direction": direction})
        if graph:
            show(graph, title or "Execution graph")
            return {"shown": True}
        return {"error": "args: {graph} | {start, depth, direction}"}

    tui.commands.register("exec.graph.here", title="Execution Graph from Here", run=here)
    tui.commands.register("exec.graph.callers", title="Execution Graph: What Leads Here", run=lambda **a: here("in"))
    tui.commands.register("exec.find", title="Execution Graph of Method…", run=find)
    tui.commands.register("exec.graph.show", title="Execution Graph: Show", run=graph_show,
                          description="args {graph} | {start, depth, direction}; the agent")
