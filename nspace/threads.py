"""Code discussion threads, stored as files (like Claude Code keeps its transcripts), not in the database.

    <data>/threads/<repo>/<branch>/<thread id>.jsonl     one thread; the first line describes it, then events
    <data>/threads/batches.jsonl                          the batches sent to agents and their state

<repo> is the repository (named after it, plus a hash of its shared git directory), so every worktree of the
repository sees the threads of its branch and none of other branches. Lines are only appended:

    {"type": "thread", "id", "created_at", "anchor", "title", "session_id", "frontend_id", "workspace", "branch", "meta"}
    {"type": "message", "id", "role": "user|agent", "text", "meta", "batch_id", "created_at"}
    {"type": "status", "status": "open|resolved", "at"}
    {"type": "anchor", "anchor", "at"}           (the code moved: the frontend re-anchored the thread)
    {"type": "session", "session_id", "at"}

For the frontend a thread is a conversation at a place in the code. For the agent everything happens in one session:
the frontend sends a *batch* (new messages of several threads), the agent gets one structured message and answers
each thread with the MCP tool `reply_threads`.

Anchor (from the frontend, stored as is): {file, start: {line}, end: {line}, snippet, before, after, symbol, rev,
selection}; line numbers 0-based as the VS Code API counts them. Metadata (`meta`) is declared by the frontend at
registration (`meta_schema`) and passed to the agent untouched.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _safe(s: str) -> str:
    return re.sub(r"[^\w.-]+", "_", s).strip("_")[:80] or "_"


def _lang(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"py": "python", "js": "javascript", "ts": "typescript", "java": "java", "kt": "kotlin", "go": "go",
            "rs": "rust", "cs": "csharp", "cpp": "cpp", "cc": "cpp", "h": "cpp", "c": "c", "md": "markdown",
            "json": "json", "yml": "yaml", "yaml": "yaml", "sql": "sql", "sh": "bash"}.get(ext, "")


def describe_anchor(a: dict | None) -> str:
    if not a:
        return "(no code location)"
    f = a.get("file") or "?"
    s = (a.get("start") or {}).get("line")
    e = (a.get("end") or {}).get("line")
    loc = f
    if s is not None:
        loc += f":{s + 1}" + (f"-{e + 1}" if e is not None and e != s else "")
    extra = [x for x in (a.get("symbol"), a.get("branch") and f"branch {a['branch']}",
                         a.get("rev") and f"rev {str(a['rev'])[:10]}") if x]
    return loc + (f" ({', '.join(extra)})" if extra else "")


class Threads:
    def __init__(self, service):
        self.s = service
        self.root = Path(service.config.threads_dir)
        self.index: dict[str, dict] = {}         # thread id -> header with its current state (no messages)
        self.batches: dict[str, dict] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._repo_keys: dict[str, str] = {}
        self.loaded = False

    # ------------------------------------------------------------------ files
    def _lock(self, path: Path) -> threading.Lock:
        return self._locks.setdefault(str(path), threading.Lock())

    async def _append(self, path: Path, *records: dict) -> None:
        def w():
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock(path), open(path, "a", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        await asyncio.to_thread(w)

    @staticmethod
    def _read(path: Path) -> list[dict]:
        out = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            pass                 # a torn last line after a crash: skip it
        except OSError:
            pass
        return out

    @staticmethod
    def _fold(path: Path, recs: list[dict]) -> tuple[dict | None, list[dict]]:
        head, msgs = None, []
        for r in recs:
            t = r.get("type")
            if t == "thread":
                head = {k: v for k, v in r.items() if k != "type"}
                head.setdefault("status", "open")
                head["updated_at"] = head.get("created_at")
            elif head is None:
                continue
            elif t == "message":
                msgs.append({k: v for k, v in r.items() if k != "type"} | {"thread_id": head["id"]})
                head["updated_at"] = r.get("created_at")
            elif t == "status":
                head["status"] = r["status"]
                head["updated_at"] = r.get("at")
            elif t == "anchor":
                head["anchor"] = r["anchor"]
            elif t == "session":
                head["session_id"] = r["session_id"]
        if head:
            head["file_path"] = str(path)
            head["messages_count"] = len(msgs)
        return head, msgs

    async def load(self) -> None:
        def scan():
            index = {}
            for p in self.root.glob("*/*/*.jsonl"):
                head, _ = self._fold(p, self._read(p))
                if head:
                    index[head["id"]] = head
            batches = {}
            for r in self._read(self.root / "batches.jsonl"):
                if r.get("type") == "batch":
                    batches[r["id"]] = {k: v for k, v in r.items() if k != "type"}
                elif r.get("type") == "batch_status" and r.get("id") in batches:
                    batches[r["id"]].update(status=r["status"], answered_at=r.get("at"))
            return index, batches
        self.index, self.batches = await asyncio.to_thread(scan)
        self.loaded = True

    async def repo_key(self, workspace: str | None) -> str:
        """`<repo name>-<hash of the shared git dir>`: the same for all worktrees of a repository."""
        if not workspace:
            return "_unsorted"
        if workspace in self._repo_keys:
            return self._repo_keys[workspace]
        key = None
        try:
            from nspace.code.git import worktree_info
            info = await worktree_info(workspace)
            common = Path(info.common_dir)
            name = common.parent.name if common.name == ".git" else common.name.removesuffix(".git")
            key = f"{_safe(name)}-{hashlib.sha1(info.common_dir.encode()).hexdigest()[:8]}"
        except Exception:  # noqa: BLE001 - not a git repository (or the service runs elsewhere): the folder name
            key = f"{_safe(Path(workspace).name)}-{hashlib.sha1(workspace.encode()).hexdigest()[:8]}"
        self._repo_keys[workspace] = key
        return key

    def _path(self, head: dict) -> Path:
        return Path(head["file_path"])

    # ------------------------------------------------------------------ threads
    async def create(self, *, anchor: dict | None, session: str | None = None, frontend_id: str | None = None,
                     title: str | None = None, meta: dict | None = None, thread_id: str | None = None,
                     workspace: str | None = None, branch: str | None = None) -> dict:
        if thread_id and thread_id in self.index:
            return await self.get(thread_id)
        sid = None
        if session:
            sess = await self.s.sessions.resolve(session)
            sid = sess["id"] if sess else None
        tid = thread_id or _id("t")
        branch = branch or (anchor or {}).get("branch") or "_nobranch"
        path = self.root / await self.repo_key(workspace) / _safe(branch) / f"{tid}.jsonl"
        head = {"id": tid, "created_at": time.time(), "anchor": anchor or {}, "title": title, "session_id": sid,
                "frontend_id": frontend_id, "workspace": workspace, "branch": branch, "meta": meta or {}}
        await self._append(path, {"type": "thread", **head})
        self.index[tid] = {**head, "status": "open", "updated_at": head["created_at"], "file_path": str(path),
                           "messages_count": 0}
        await self.s.bus.emit("thread.created", {"id": tid, "session_id": sid, "anchor": anchor, "branch": branch},
                              source=frontend_id or "threads")
        return await self.get(tid)

    async def get(self, thread_id: str, with_messages: bool = True) -> dict | None:
        head = self.index.get(thread_id)
        if not head:
            return None
        out = {k: v for k, v in head.items() if k != "file_path"}
        if with_messages:
            _, out["messages"] = self._fold(self._path(head), await asyncio.to_thread(self._read, self._path(head)))
        return out

    async def list(self, session: str | None = None, file: str | None = None, status: str | None = None,
                   limit: int = 200, workspace: str | None = None, branch: str | None = None,
                   messages: bool = False) -> list[dict]:
        rows = list(self.index.values())
        if session:
            sess = await self.s.sessions.resolve(session)
            sid = sess["id"] if sess else session
            rows = [r for r in rows if r.get("session_id") == sid]
        if workspace:
            key = await self.repo_key(workspace)
            rows = [r for r in rows if Path(r["file_path"]).parent.parent.name == key]
        if branch:
            rows = [r for r in rows if r.get("branch") == branch]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        if file:
            rows = [r for r in rows if (r.get("anchor") or {}).get("file") == file]
        rows.sort(key=lambda r: r.get("updated_at") or 0, reverse=True)
        out = []
        for r in rows[:limit]:
            out.append(await self.get(r["id"]) if messages else {k: v for k, v in r.items() if k != "file_path"})
        return out

    async def set_status(self, thread_id: str, status: str) -> None:
        head = self.index[thread_id]
        await self._append(self._path(head), {"type": "status", "status": status, "at": time.time()})
        head.update(status=status, updated_at=time.time())
        await self.s.bus.emit("thread.status", {"id": thread_id, "status": status}, source="threads")

    async def set_anchor(self, thread_id: str, anchor: dict) -> None:
        head = self.index[thread_id]
        await self._append(self._path(head), {"type": "anchor", "anchor": anchor, "at": time.time()})
        head["anchor"] = anchor

    async def add_message(self, thread_id: str, role: str, text: str, meta: dict | None = None,
                          batch_id: str | None = None) -> dict:
        head = self.index.get(thread_id)
        if not head:
            raise KeyError(f"no thread {thread_id}")
        now = time.time()
        head["messages_count"] = head.get("messages_count", 0) + 1
        msg = {"id": head["messages_count"], "role": role, "text": text, "meta": meta or {}, "batch_id": batch_id,
               "created_at": now}
        await self._append(self._path(head), {"type": "message", **msg})
        head["updated_at"] = now
        msg["thread_id"] = thread_id
        await self.s.bus.emit("thread.message", msg, source="threads")
        return msg

    async def gc(self, days: float) -> int:
        """Remove threads nobody touched for `days` (threads_days = 0: keep forever)."""
        if not days:
            return 0
        cutoff = time.time() - days * 86400
        n = 0
        for tid, head in list(self.index.items()):
            if (head.get("updated_at") or 0) < cutoff:
                try:
                    os.remove(head["file_path"])
                except OSError:
                    pass
                self.index.pop(tid, None)
                n += 1
        return n

    # ------------------------------------------------------------------ batches
    async def send_batch(self, session: str, items: list[dict], frontend_id: str | None = None,
                         meta: dict | None = None, history: int = 6) -> dict:
        """items: [{thread_id?, anchor?, title?, text, meta?}]; a thread is created when it does not exist yet.
        meta.workspace / meta.branch place new threads (the frontend knows them)."""
        sess = await self.s.sessions.resolve(session)
        if not sess:
            raise KeyError(f"no session {session!r}")
        meta = meta or {}
        bid = _id("b")
        entries = []
        for it in items:
            tid = it.get("thread_id")
            if not tid or tid not in self.index:
                t = await self.create(anchor=it.get("anchor"), session=sess["id"], frontend_id=frontend_id,
                                      title=it.get("title"), meta=it.get("thread_meta"), thread_id=tid,
                                      workspace=meta.get("workspace"), branch=meta.get("branch"))
                tid = t["id"]
            elif not self.index[tid].get("session_id"):
                await self._append(self._path(self.index[tid]), {"type": "session", "session_id": sess["id"], "at": time.time()})
                self.index[tid]["session_id"] = sess["id"]
            await self.add_message(tid, "user", it["text"], it.get("meta"), bid)
            entries.append(tid)
        text = await self.render_batch(bid, entries, meta, history)
        msg = await self.s.sessions.send(sess["id"], text, kind="batch",
                                         meta={"batch_id": bid, "threads": entries, "reply_with": "reply_threads",
                                               "frontend": frontend_id},
                                         source=frontend_id or "threads")
        batch = {"id": bid, "session_id": sess["id"], "frontend_id": frontend_id, "threads": entries,
                 "inbox_id": msg["id"], "status": "sent", "created_at": time.time(), "meta": meta}
        self.batches[bid] = batch
        await self._append(self.root / "batches.jsonl", {"type": "batch", **batch})
        await self.s.bus.emit("batch.sent", {"id": bid, "session_id": sess["id"], "threads": entries, "inbox_id": msg["id"]},
                              source=frontend_id or "threads", session_id=sess["id"])
        return {"id": bid, "session_id": sess["id"], "threads": entries, "inbox_id": msg["id"]}

    async def render_batch(self, bid: str, thread_ids: list[str], meta: dict | None, history: int) -> str:
        lines = [f"Code discussion batch {bid}: {len(thread_ids)} thread(s). Answer every thread with the MCP tool "
                 f"reply_threads(batch_id=\"{bid}\", replies=[{{thread_id, text}}]). Keep answers specific to the code shown."]
        if meta:
            lines.append("Batch metadata: " + json.dumps(meta, ensure_ascii=False))
        for tid in thread_ids:
            t = await self.get(tid)
            a = t.get("anchor") or {}
            lines.append("")
            lines.append(f"### Thread {tid} — {describe_anchor(a)}" + (f" — {t['title']}" if t.get("title") else ""))
            if a.get("snippet"):
                lines.append(f"```{_lang(a.get('file') or '')}\n{a['snippet'].rstrip()}\n```")
            if a.get("selection") and a.get("selection") != a.get("snippet"):
                lines.append(f"Selected: `{a['selection'][:300]}`")
            msgs = t["messages"]
            earlier = [m for m in msgs if m.get("batch_id") != bid][-history:]
            if earlier:
                lines.append("Earlier in this thread:")
                for m in earlier:
                    lines.append(f"- {m['role']}: {m['text'].strip()[:600]}")
            for m in [m for m in msgs if m.get("batch_id") == bid]:
                lines.append(f"User: {m['text'].strip()}")
                if m.get("meta"):
                    lines.append("Meta: " + json.dumps(m["meta"], ensure_ascii=False))
        return "\n".join(lines)

    async def reply(self, replies: list[dict], batch_id: str | None = None, session_id: str | None = None) -> dict:
        """The agent's answers: [{thread_id, text, meta?, status?}]."""
        stored = 0
        for r in replies:
            tid = r.get("thread_id")
            if not tid or not r.get("text") or tid not in self.index:
                continue
            await self.add_message(tid, "agent", r["text"], r.get("meta"), batch_id)
            stored += 1
            if r.get("status"):
                await self.set_status(tid, r["status"])
            await self.s.bus.emit("thread.reply", {"thread_id": tid, "batch_id": batch_id, "text": r["text"],
                                                   "meta": r.get("meta") or {}}, source="agent", session_id=session_id)
        result: dict = {"stored": stored}
        b = self.batches.get(batch_id or "")
        if b:
            want = set(b["threads"])
            got = set()
            for tid in want:
                t = await self.get(tid)
                if t and any(m["role"] == "agent" and m.get("batch_id") == batch_id for m in t["messages"]):
                    got.add(tid)
            status = "answered" if want <= got else "partial"
            b.update(status=status, answered_at=time.time())
            await self._append(self.root / "batches.jsonl", {"type": "batch_status", "id": batch_id, "status": status,
                                                              "at": time.time()})
            if b.get("inbox_id"):
                await self.s.sessions.ack([b["inbox_id"]])
            result.update(batch=batch_id, status=status, missing=sorted(want - got))
            await self.s.bus.emit(f"batch.{status}", {"id": batch_id, "missing": sorted(want - got)},
                                  source="agent", session_id=b["session_id"])
        return result
