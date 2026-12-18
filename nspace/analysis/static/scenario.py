"""A static scenario: the analysis run end to end (points-to -> causal graph -> reduced graph -> a run), its document
(nspace.exec/1), the deterministic conversion of that document into a visualization (execviz/1), and the agent's
annotations, which may change the words of the steps but never which steps there are.

nspace.exec/1:
  {"schema", "id", "title", "made", "request": {...what was asked...}, "semantics": {"name", "sources", "sha"},
   "stats": {...}, "vertices": [{"id", "kind", "type"?, "name"?, "never"?, "only_failures"?,
     "instances": [{"file", "line", "method", "context"}], "precondition": [[literal, ...], ...]}],
   "edges": [{"from", "to", "kind": "must" | "may"}], "guards": [{"id", "label", "kind", "file", "line"}],
   "run": [vertex id, ...], "incomplete": [{"kind", "what", "where", ...}]}

Notes (the agent's words): {"title"?, "summary"?, "initial"?, "steps": {vertex id: {"text"}}}.
"""
from __future__ import annotations

import hashlib
import os
import json
import re
import time

from nspace.analysis.static.engine import Engine
from nspace.analysis.static.graph import Builder
from nspace.analysis.static.ir import Program, label, short
from nspace.analysis.static.reduce import Reduced

VERSION = "nspace.exec/1"


def _dotted(s: str) -> str:
    """A method's name with every separator as a dot: 'org/x/A$B.m', 'org.x.A.B#m' -> 'org.x.A.B.m'."""
    return s.replace("#", ".").replace("/", ".").replace("$", ".")


def entry_methods(prog: Program, e: str) -> list:
    """The methods an entry names: an id ('pkg/A.m(desc)'), or Class.method with as much of the package as given
    ('A.m', 'org.x.A.m', 'org/x/A.m'), nested classes with $ or a dot ('A$B.run', 'A.B.run'), # for the method
    ('A#m'); '(desc)' after it picks an overload."""
    e = e.strip()
    if e in prog.methods:
        return [prog.methods[e]] if prog.methods[e].has_code else []
    base, paren, desc = e.partition("(")
    want = _dotted(base)
    out = []
    for mid, m in prog.methods.items():
        if not m.has_code:
            continue
        head, _, mdesc = mid.partition("(")
        k = _dotted(head)
        if (k == want or k.endswith("." + want)) and (not paren or mdesc.startswith(desc)):
            out.append(m)
    return out


def roots_of(prog: Program, files: list[str], entries: list[str], missing: list | None = None) -> list:
    """The methods analysis starts from: the given entry methods, else every method of the classes of the given
    source files, else every method of the analyzed code. `missing` gets the entries that name no method."""
    out = []
    if entries:
        for e in entries:
            hit = entry_methods(prog, e)
            if not hit and missing is not None:
                missing.append(e)
            out += hit
        return out
    if files:
        want = [f.replace("\\", "/") for f in files]
        for m in prog.methods.values():
            if not m.has_code:
                continue
            src = prog.source_of(m.cls)
            if any(w.endswith(src) or src.endswith(w.rsplit("/java/", 1)[-1]) for w in want):
                out.append(m)
        return out
    return [m for m in prog.methods.values() if m.has_code and m.cls in prog.classes and not prog.classes[m.cls].lib]


def not_found(prog: Program, missing: list[str]) -> str:
    """Why entries name nothing, with the methods of the same name the analyzed code has."""
    lines = []
    for e in missing:
        name = _dotted(e.partition("(")[0]).rsplit(".", 1)[-1]
        like = sorted({label(mid) for mid, m in prog.methods.items() if m.has_code and m.name == name})
        lines.append(f"{e!r}: no such method in the analyzed modules"
                     + (f" (methods {name}: {', '.join(like[:8])}{' …' if len(like) > 8 else ''})" if like else
                        f" (no method {name!r} at all: is its module among `modules`?)"))
    return ("entries not found:\n  " + "\n  ".join(lines)
            + "\nAn entry is Class.method (A.m, org.x.A.m, Outer$Inner.m or Outer.Inner.m), or a method id "
              "'org/x/A.m(desc)'; '(desc)' picks an overload.")


def entry_like(m) -> bool:
    """A method the code outside may call: not private, not a lambda body or a synthetic one."""
    return not ({"private", "synthetic", "bridge"} & m.flags) and not m.name.startswith("lambda$") and m.name != "<clinit>"


def analyze(prog: Program, sem: dict, request: dict, locate=lambda rel: None, log=lambda s: None) -> dict:
    t0 = time.time()
    eng = Engine(prog, sem, log)
    missing: list = []
    roots = roots_of(prog, request.get("files") or [], request.get("entries") or [], missing)
    if missing:
        raise LookupError(not_found(prog, missing))
    if not request.get("entries"):
        roots = [m for m in roots if entry_like(m)]
    if not roots:
        raise LookupError("nothing to start from: no compiled methods in the given files"
                          if request.get("files") else "nothing to start from: the modules have no compiled code")
    eng.run(roots)
    b = Builder(eng)
    b.build()
    protocol = None
    if request.get("protocol"):
        protocol = next((p for p in sem.get("protocols", []) if p["name"] == request["protocol"]), None)
        if protocol is None:
            raise LookupError(f"no protocol {request['protocol']!r} in the set (protocols: "
                              f"{', '.join(p['name'] for p in sem.get('protocols', [])) or 'none'})")
    red = Reduced(b.g, b.roots, b.vertices, protocol, eng.L, b.guards)
    red.compute()
    run = red.run(request.get("start"), request.get("target"))

    def anchor(a):
        if not a:
            return None
        path = locate(a["file"]) or a["file"]
        return {"file": path, "line": a["line"], "method": label(a["method"]), "context": a.get("context") or ""}
    vertices = []
    for vid in sorted(red.vertices):
        v = red.vertices[vid]
        d = {"id": vid, "kind": v["kind"], **({"type": v["type"]} if v.get("type") else {}),
             **({"message": v["message"]} if v.get("message") else {}),
             **({"name": v["name"]} if v.get("name") else {}),
             "instances": [x for x in (anchor(a) for _, a in v["instances"]) if x]}
        if vid in red.never:
            d["never"] = True
        if vid in red.only_failures:
            d["only_failures"] = True
        if red.pre.get(vid):
            d["precondition"] = red.pre[vid]
        vertices.append(d)
    happens: dict[tuple, bool] = {}
    for f in eng.facts:
        if f[0] == "site" and f[3]["kind"] != "meta":
            mc = eng.mcs[f[1]]
            node = b.site_nodes.get((f[1], f[2]))
            k = (mc.method.id, f[2], f[3]["kind"], f[3]["id"])
            happens[k] = happens.get(k, False) or (node is not None and node in red.full)
    for (mid, ix, kind, rid), ok in sorted(happens.items(), key=lambda x: str(x[0])):
        if not ok:
            ln = prog.methods[mid].blocks[ix[0]].ins[ix[1]].get("ln")
            eng.report("never", f"the {kind} point {rid} at {label(mid)}:{ln} never happens from the roots", mid, line=ln)
    for a in sem.get("assumptions", []):
        if a["id"] not in eng.used_assumptions:
            eng.report("stale", f"the assumption {a['id']} covers nothing in the analyzed code", a.get("call") or a.get("field", ""))
    nodes, edges = b.g.size()
    sem_text = json.dumps(sem, sort_keys=True, ensure_ascii=False)
    doc = {
        "schema": VERSION,
        "id": request.get("id") or "",
        "title": request.get("title") or "",
        "made": round(time.time()),
        "request": {k: request[k] for k in ("language", "set", "modules", "files", "entries", "protocol", "start", "target")
                    if request.get(k)},
        "semantics": {"name": sem.get("name"), "sources": sem.get("sources", []),
                      "sha": hashlib.sha1(sem_text.encode()).hexdigest()[:12]},
        "stats": {"roots": len(roots), "method_contexts": len(eng.mcs), "graph_nodes": nodes, "graph_edges": edges,
                  "messages": sorted(short(t) for t in eng.sent_types), "commands": sorted(short(t) for t in eng.proposed_types),
                  "seconds": round(time.time() - t0, 1)},
        "vertices": vertices,
        "edges": [{"from": a, "to": z, "kind": "must"} for a, z in sorted(red.must)]
                 + [{"from": a, "to": z, "kind": "may"} for a, z in sorted(red.may)],
        "guards": [{k: g[k] for k in ("id", "label", "kind", "file", "line")} | {"file": locate(g["file"]) or g["file"]}
                   for g in sorted(b.guards.values(), key=lambda x: x["id"])],
        "run": run,
        "incomplete": eng.incomplete + red.notes,
    }
    return doc


# ---------------------------------------------------------------------------------------------- notes
NOTE_KEYS = {"title", "summary", "initial", "steps"}


def check_notes(doc: dict, notes: dict) -> list[str]:
    """The agent may set words and how the code is walked, not steps: unknown fields or vertices are errors. A step's
    note: {"text"} (what the narrator says), {"transition": {"line", "text"?, "file"?}} (the call on the step's code
    that leads to the next step), {"select": {"line", "text"?, "end_line"?, "file"?}} (text selected on the step)."""
    errs = []
    for k in notes:
        if k not in NOTE_KEYS:
            errs.append(f"notes: unknown field {k!r} (allowed: {', '.join(sorted(NOTE_KEYS))})")
    ids = {v["id"] for v in doc["vertices"]}
    for vid, s in (notes.get("steps") or {}).items():
        if vid not in ids:
            errs.append(f"notes.steps: {vid!r} is not a step of the analysis (steps: {', '.join(doc['run'])})")
        elif not isinstance(s, dict) or set(s) - {"text", "transition", "select"} or not isinstance(s.get("text", ""), str):
            errs.append(f"notes.steps.{vid}: {{\"text\", \"transition\", \"select\"}} only (the steps are the analysis')")
        else:
            for k, extra in (("transition", {"line", "text", "file"}), ("select", {"line", "text", "end_line", "file"})):
                x = s.get(k)
                if x is None:
                    continue
                if not isinstance(x, dict) or set(x) - extra or not isinstance(x.get("line"), int) or x["line"] < 1 \
                        or any(not isinstance(x[f], str) for f in ("text", "file") if f in x):
                    errs.append(f"notes.steps.{vid}.{k}: {{\"line\": N (1-based), {', '.join(sorted(extra - {'line'}))} optional}}")
    for k in ("title", "summary", "initial"):
        if k in notes and not isinstance(notes[k], str):
            errs.append(f"notes.{k}: a string")
    return errs


# ---------------------------------------------------------------------------------------------- to execviz
TEMPLATES = {
    "ru": {"send": "{a} отправляет сообщение {t}", "request": "{a} отправляет запрос {t}", "handle": "{a} обрабатывает {t}",
           "reply": "{a} отвечает на {t}", "response": "{a} получает ответ на {t}", "propose": "{a} предлагает команду {t}",
           "apply": "{a} применяет команду {t}", "keypoint": "{a}: {n}", "claim": "{x} всегда раньше, чем {y}",
           "answer": "ответ на {t}", "n_send": "отправка {t}", "n_request": "запрос {t}", "n_handle": "обработка {t}",
           "n_reply": "ответ на {t}", "n_response": "получение ответа на {t}", "n_propose": "предложение {t}",
           "n_apply": "применение {t}", "n_keypoint": "{t}",
           "done": "Так выполнение идёт по коду: шаги и их порядок нашёл статический анализ",
           "title": "Статический сценарий {id}"},
    "en": {"send": "{a} sends {t}", "request": "{a} sends the request {t}", "handle": "{a} handles {t}",
           "reply": "{a} replies to {t}", "response": "{a} gets the response to {t}", "propose": "{a} proposes {t}",
           "apply": "{a} applies {t}", "keypoint": "{a}: {n}", "claim": "{x} always comes before {y}",
           "answer": "the response to {t}", "n_send": "sending {t}", "n_request": "the request {t}", "n_handle": "handling {t}",
           "n_reply": "the reply to {t}", "n_response": "the response to {t}", "n_propose": "proposing {t}",
           "n_apply": "applying {t}", "n_keypoint": "{t}",
           "done": "This is how the code runs: the static analysis found these steps and their order",
           "title": "Static scenario {id}"},
}


def _aid(cls_file: str) -> str:
    name = cls_file.rsplit("/", 1)[-1]
    name = re.sub(r"\.\w+$", "", name)
    return re.sub(r"[^A-Za-z0-9_]", "_", name) or "code"


CALL_RE = re.compile(r"\.\s*([A-Za-z_$][\w$]*)\s*\(")


def _rel(path: str, root: str | None) -> str:
    p = path.replace("\\", "/")
    if root:
        r = root.replace("\\", "/").rstrip("/") + "/"
        if p.lower().startswith(r.lower()):
            return p[len(r):]
    return p


def _call_on(root: str | None, rel: str, line: int) -> str | None:
    """The call written on a line of the project's file (the first `.name(`): what lights up when the step leads on."""
    if not root:
        return None
    try:
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
            for n, text in enumerate(f, 1):
                if n == line:
                    m = CALL_RE.search(text)
                    return m.group(1) if m else None
    except OSError:
        return None
    return None


def to_execviz(doc: dict, notes: dict | None = None, lang: str = "ru", root: str | None = None) -> tuple[dict, dict]:
    """The visualization of a static scenario and its code anchors ({"steps": {"<n>": [anchor, ...]}}): the steps are
    the run's vertices in order; the agent's notes change only their words. With the project's `root`, every step
    names its code ("code": its places; "transition": the call on it that leads to the next step) and the scenario
    its "source" root: the player walks the code as it goes (the IDE's editor)."""
    notes = notes or {}
    T = TEMPLATES.get(lang, TEMPLATES["ru"])
    V = {v["id"]: v for v in doc["vertices"]}
    run = [v for v in doc["run"] if v in V]
    if not run:
        raise ValueError("the analysis found no steps to show (see its 'incomplete' report)")

    def actor_of(vid):
        inst = V[vid]["instances"]
        return _aid(inst[0]["file"]) if inst else "code"
    actors = []
    for vid in run:
        a = actor_of(vid)
        if a not in actors:
            actors.append(a)
    handler_actor = {}
    for v in doc["vertices"]:
        if v["kind"] in ("handle", "apply") and v.get("type") and v["instances"]:
            handler_actor.setdefault(v["type"], _aid(v["instances"][0]["file"]))
    preds = {}
    for e in doc["edges"]:
        preds.setdefault(e["to"], []).append(e["from"])
    ev = {vid: f"e{i + 1}" for i, vid in enumerate(run)}
    steps, anchors, objects = [], {}, []
    in_flight: dict[str, str] = {}         # message type -> the id of its message in flight
    requests: dict[str, str] = {}
    answers: dict[str, str] = {}           # request type -> its response in flight
    state_of = {}

    def state_obj(a):
        if a not in state_of:
            state_of[a] = f"{a}_state"
            objects.append({"id": state_of[a], "type": "state", "at": a, "state": "…"})
        return state_of[a]
    for i, vid in enumerate(run):
        v = V[vid]
        a = actor_of(vid)
        kind = v["kind"]
        t = short(v.get("type", "")) if v.get("type") else ""
        after = [ev[p] for p in preds.get(vid, []) if p in ev and run.index(p) < i]
        base = {"ev": ev[vid], **({"after": after} if after else {})}
        later = run[i + 1:]
        if kind in ("send", "request", "propose"):
            to = handler_actor.get(v.get("type", ""), a)
            mid = f"m{i + 1}"
            handled = any(V[w]["kind"] in ("handle", "apply") and V[w].get("type") == v.get("type") for w in later)
            op = {"op": "request" if kind == "request" else "send", "id": mid, "from": a, "to": to, "label": t, **base}
            if handled:
                op["arrive"] = False
                in_flight[v["type"]] = mid
            if kind == "request":
                requests[v["type"]] = mid
            ops = [op]
        elif kind in ("handle", "apply") and v.get("type") in in_flight:
            ops = [{"op": "deliver", "id": in_flight.pop(v["type"]), **base}]
        elif kind == "reply" and v.get("type") in requests:
            # the answer flies back to the requester; it arrives with the response step, if there is one
            op = {"op": "response", "re": requests[v["type"]], "label": short(v["message"]) if v.get("message") else
                  T["answer"].format(t=t), **base}
            if any(V[w]["kind"] == "response" and V[w].get("type") == v.get("type") for w in later):
                op["arrive"] = False
                answers[v["type"]] = f"{requests[v['type']]}.response"
            ops = [op]
        elif kind == "response" and v.get("type") in answers:
            ops = [{"op": "deliver", "id": answers.pop(v["type"]), **base}]
        elif kind == "response" and v.get("type") in requests:
            ops = [{"op": "response", "re": requests[v["type"]], "label": T["answer"].format(t=t), **base}]
        else:
            ops = [{"op": "set", "id": state_obj(a), "state": v.get("name") or f"{kind} {t}".strip(), **base}]
        text = ((notes.get("steps") or {}).get(vid) or {}).get("text") or \
            T.get(kind, T["keypoint"]).format(a=a, t=t, n=v.get("name", ""))
        step = {"at": f"t{i + 1}", "text": text, "ops": ops}
        places = [(_rel(x["file"], root), x["line"]) for x in v["instances"][:4] if x.get("file") and x.get("line")]
        places = list(dict.fromkeys(places))
        note = (notes.get("steps") or {}).get(vid) or {}
        if root and places:
            step["code"] = [f"{f}:{ln}" for f, ln in places]
            if i + 1 < len(run):
                if note.get("transition"):             # the agent's: the call it read in the code
                    tr = note["transition"]
                    step["transition"] = {"file": _rel(tr.get("file") or places[0][0], root), "line": tr["line"],
                                          **({"text": tr["text"]} if tr.get("text") else {})}
                else:                                  # a guess: the first call on the step's line
                    call = _call_on(root, places[0][0], places[0][1])
                    step["transition"] = {"file": places[0][0], "line": places[0][1], **({"text": call} if call else {})}
            if note.get("select"):
                sel = note["select"]
                step["select"] = {"file": _rel(sel.get("file") or places[0][0], root), "line": sel["line"],
                                  **{k: sel[k] for k in ("text", "end_line") if sel.get(k)}}
        steps.append(step)
        anchors[str(i + 1)] = v["instances"][:4]
    must = [(e["from"], e["to"]) for e in doc["edges"] if e["kind"] == "must" and e["from"] in ev and e["to"] in ev]
    def name(vid):
        v = V[vid]
        return v.get("name") or T["n_" + v["kind"]].format(t=short(v.get("type", "")))
    claims = [{"id": f"C{k + 1}", "text": T["claim"].format(x=name(x), y=name(y)), "before": [ev[x], ev[y]]}
              for k, (x, y) in enumerate(sorted(must, key=lambda xy: run.index(xy[0]))[:16])]
    sc = {
        "dsl": "execviz/1",
        "id": doc["id"],
        "kind": "proof" if claims else "normal",
        "title": notes.get("title") or doc.get("title") or T["title"].format(id=doc["id"]),
        "summary": notes.get("summary") or "",
        "actors": [{"id": a, "type": "component", "name": a} for a in actors],
        "objects": objects,
        "steps": steps,
    }
    if root and any(x.get("code") for x in steps):
        sc["source"] = {"root": root.replace("\\", "/")}
    if notes.get("initial"):
        sc["initial"] = notes["initial"]
    if claims:
        sc["claims"] = claims
    else:
        steps.append({"at": f"t{len(steps) + 1}", "text": T["done"], "result": True,
                      "ops": [{"op": "success", "text": T["done"], "at": actors}]})
    if not sc["summary"]:
        del sc["summary"]
    return sc, {"exec": doc["id"], "steps": anchors}


# ---------------------------------------------------------------------------------------------- what a call was
def describe_request(req: dict) -> list[tuple[str, str]]:
    """A static analysis call in a few lines, for the chat: what went in."""
    out = []
    for k, name in (("language", "language"), ("set", "semantics"), ("protocol", "protocol"), ("modules", "modules"),
                    ("files", "files"), ("entries", "entries"), ("start", "from"), ("target", "to")):
        v = req.get(k)
        if v:
            out.append((name, ", ".join(v) if isinstance(v, list) else str(v)))
    return out
