"""Code discussion threads, stored as files (like Claude Code keeps its transcripts), not in the database.

    <data>/threads/<repo>/<branch>/<thread id>.jsonl     one thread; the first line describes it, then events
    <data>/threads/batches.jsonl                          the batches sent to agents and their state

<repo> is the repository (named after it, plus a hash of its shared git directory), so every worktree of the
repository sees the threads of its branch and none of other branches. Lines are only appended:

    {"type": "thread", "id", "created_at", "anchor", "title", "session_id", "frontend_id", "workspace", "branch", "meta"}
    {"type": "message", "id", "role": "user|agent", "text", "meta", "batch_id", "created_at"}
    {"type": "status", "status": <one of STATUSES | deleted>, "by", "at"}
    {"type": "number", "number", "by", "at"}    (a number given to a note from before the numbers)
    {"type": "severity", "severity", "by", "at"}
    {"type": "anchor", "anchor", "at"}           (the code moved: the frontend re-anchored the thread)
    {"type": "session", "session_id", "at"}
    {"type": "edit", "msg", "text", "at"}        (a draft changed)
    {"type": "drop", "msg", "at"}                (a draft removed)
    {"type": "sent", "ids", "batch_id", "at"}    (drafts sent to the agent in a batch: no longer drafts)

Code notes (the IDE): the user's messages are drafts ("draft": true) until sent - they gather, the IDE shows them as
pending, and "send" puts all of them in one batch to the project's agent session. A thread with no sent message
yet is a pending note; status "deleted" hides a thread. The agent adds notes and messages of its own
(code_note_add, thread_message): those are not drafts.

Review notes ("kind": "review"): threads a plugin collects (a pull request's review comments), stored under
_review/<plugin>/, matched to a worktree by the repository ("owner/name" or a remote URL) and the branch; the
plugin writes them with ctx.review_notes.put(...) and the user's answers to them gather as drafts the same way.

Every note has a number (#1, #2, ...) running through its list - the code notes of a repository's branch, the review
notes of a repository's branch - given when it is made (the next one, or the one the agent asks for if it is free) and
kept for good: a note withdrawn, removed or deleted keeps it, and no other note gets it. A status (STATUSES) and a
severity (SEVERITIES) are set by the agent or the user; ACTIVE statuses are the ones still to deal with.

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


# a note's status: id -> (short label, what it means); the old open / resolved read as new / fixed
STATUSES = {
    "new": ("New", "new: nothing done about it yet"),
    "fixed": ("Fixed", "fixed in the code"),
    "removed": ("Removed", "was in the pull request, is not there any more"),
    "outdated": ("Outdated", "its code was removed or reworked: it does not apply any more"),
    "withdrawn": ("Withdrawn", "withdrawn: no longer asked for"),
    "replied": ("Replied", "not fixed, but the author answered or reacted"),
    "ignored": ("Ignored", "not fixed, and no reaction from the author"),
}
ALIASES = {"open": "new", "resolved": "fixed"}
ACTIVE = ("new", "replied", "ignored")      # still to deal with: not fixed, removed, outdated or withdrawn


# a note's severity: id -> (short label, what it means)
SEVERITIES = {
    "critical": ("Critical", "critical blocker: irreversible harm - data corruption, broken transaction consistency, "
                             "nodes going down, the failure handler firing where it should not"),
    "blocker": ("Blocker", "a potential significant bug: major and above by Impact-Likelihood-Workaround (ILW)"),
    "major": ("Major", "a significant note: a bug, an architectural flaw and the like"),
    "minor": ("Minor", "small: comments or javadocs, cosmetics of the code, a TODO (architecture is never minor); "
                       "a commit suggestion fits these"),
    "question": ("Question", "a clarifying question to the author about an ambiguity the code, the ticket or the design "
                             "does not answer; never a serious note phrased as a question"),
}


def norm_severity(s: str | None) -> str | None:
    s = (s or "").strip().lower().rstrip("s") or None      # "majors" / "blockers" as the user writes them
    if s is not None and s not in SEVERITIES:
        raise ValueError(f"severity {s!r}: one of {', '.join(SEVERITIES)}")
    return s


def severities() -> list[dict]:
    return [{"id": k, "label": v[0], "title": v[1]} for k, v in SEVERITIES.items()]


def norm_status(s: str | None) -> str:
    s = ALIASES.get(s or "new", s or "new")
    if s not in STATUSES and s != "deleted":
        raise ValueError(f"status {s!r}: one of {', '.join(STATUSES)}")
    return s


def statuses() -> list[dict]:
    return [{"id": k, "label": v[0], "title": v[1], "active": k in ACTIVE} for k, v in STATUSES.items()]


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _safe(s: str) -> str:
    return re.sub(r"[^\w.-]+", "_", s).strip("_")[:80] or "_"


def _lang(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"py": "python", "js": "javascript", "ts": "typescript", "java": "java", "kt": "kotlin", "go": "go",
            "rs": "rust", "cs": "csharp", "cpp": "cpp", "cc": "cpp", "h": "cpp", "c": "c", "md": "markdown",
            "json": "json", "yml": "yaml", "yaml": "yaml", "sql": "sql", "sh": "bash"}.get(ext, "")


def _repo_name(r: str) -> str:
    """'owner/name' of a repository from a remote URL (https, ssh, git@host:) or 'owner/name' itself."""
    r = (r or "").strip().rstrip("/").removesuffix(".git")
    parts = [p for p in re.split(r"[/:]", r) if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else r.lower()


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
                head["status"] = ALIASES.get(head.get("status") or "new", head.get("status") or "new")
                head.setdefault("kind", "code")
                head["updated_at"] = head.get("created_at")
            elif head is None:
                continue
            elif t == "message":
                msgs.append({k: v for k, v in r.items() if k != "type"} | {"thread_id": head["id"]})
                head["updated_at"] = r.get("created_at")
            elif t == "edit":
                for m in msgs:
                    if m["id"] == r["msg"]:
                        m.update(text=r["text"], edited_at=r.get("at"))
            elif t == "drop":
                msgs = [m for m in msgs if m["id"] != r["msg"]]
            elif t == "sent":
                ids = set(r["ids"])
                for m in msgs:
                    if m["id"] in ids:
                        m.update(draft=False, batch_id=r.get("batch_id"), sent_at=r.get("at"))
            elif t == "status":
                head["status"] = ALIASES.get(r["status"], r["status"])
                head["status_by"] = r.get("by")
                head["updated_at"] = r.get("at")
            elif t == "number":
                head["number"] = r["number"]
            elif t == "severity":
                head["severity"] = r.get("severity")
            elif t == "anchor":
                head["anchor"] = r["anchor"]
            elif t == "link":
                head["review_of"] = r.get("review_of")
            elif t == "session":
                head["session_id"] = r["session_id"]
        if head:
            head["file_path"] = str(path)
            head["messages_count"] = len(msgs)
            head["last_msg"] = max([m["id"] for m in msgs if isinstance(m.get("id"), int)] + [head.get("last_msg") or 0])
            head["pending"] = sum(1 for m in msgs if m.get("draft"))
            head["sent"] = len(msgs) - head["pending"]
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
        # notes from before the numbers: numbered in their lists by the time they were made
        for head in sorted(self.index.values(), key=lambda h: h.get("created_at") or 0):
            if head.get("number") is None:
                await self._number(head, self._next_number(head), "nspace")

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

    # ------------------------------------------------------------------ numbers and statuses
    @staticmethod
    def _scope(head: dict) -> tuple:
        """The list a note is numbered in: code notes of a repository's branch; review notes of a repository's branch."""
        if head.get("kind") == "review":
            return "review", _repo_name(head.get("repo") or ""), head.get("branch")
        return "code", Path(head["file_path"]).parent.parent.name, head.get("branch")

    def _taken(self, head: dict) -> set:
        """The numbers of the notes numbered together with this one: all of them, deleted ones too (kept for good)."""
        sc = self._scope(head)
        return {h.get("number") for h in self.index.values() if h is not head and self._scope(h) == sc} - {None}

    def _next_number(self, head: dict) -> int:
        return max(self._taken(head) | {0}) + 1

    async def _number(self, head: dict, n: int, by: str | None) -> None:
        await self._append(self._path(head), {"type": "number", "number": n, "by": by, "at": time.time()})
        head["number"] = n

    async def set_severity(self, thread_id: str, severity: str | None, by: str | None = None) -> None:
        """severity: one of SEVERITIES, or none (empty)."""
        head = self.index.get(thread_id)
        if not head:
            raise KeyError(f"no thread {thread_id}")
        sev = norm_severity(severity)
        await self._append(self._path(head), {"type": "severity", "severity": sev, "by": by, "at": time.time()})
        head["severity"] = sev
        await self.s.bus.emit("thread.changed", {"id": thread_id}, source=by or "threads")

    # ------------------------------------------------------------------ threads
    async def create(self, *, anchor: dict | None, session: str | None = None, frontend_id: str | None = None,
                     title: str | None = None, meta: dict | None = None, thread_id: str | None = None,
                     workspace: str | None = None, branch: str | None = None, kind: str = "code",
                     extra: dict | None = None, path: Path | None = None, number: int | None = None,
                     severity: str | None = None) -> dict:
        if thread_id and thread_id in self.index:
            return await self.get(thread_id)
        sid = None
        if session:
            sess = await self.s.sessions.resolve(session)
            sid = sess["id"] if sess else None
        tid = thread_id or _id("t")
        branch = branch or (anchor or {}).get("branch") or "_nobranch"
        path = path or self.root / await self.repo_key(workspace) / _safe(branch) / f"{tid}.jsonl"
        head = {"id": tid, "created_at": time.time(), "anchor": anchor or {}, "title": title, "session_id": sid,
                "frontend_id": frontend_id, "workspace": workspace, "branch": branch, "meta": meta or {}, "kind": kind,
                **(extra or {})}
        probe = {**head, "file_path": str(path)}
        if number is not None:
            number = int(number)
            if number < 1 or number in self._taken(probe):
                raise ValueError(f"#{number} is taken in this list (numbers stay with their notes for good): "
                                 f"the next free one is #{self._next_number(probe)}")
        head["number"] = number or self._next_number(probe)
        if severity:
            head["severity"] = norm_severity(severity)
        await self._append(path, {"type": "thread", **head})
        self.index[tid] = {**head, "status": "new", "updated_at": head["created_at"], "file_path": str(path),
                           "messages_count": 0, "last_msg": 0, "pending": 0, "sent": 0}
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
                   messages: bool = False, kind: str | None = None, repos: list[str] | None = None,
                   deleted: bool = False, active: bool = False) -> list[dict]:
        rows = [r for r in self.index.values() if deleted or r.get("status") != "deleted"]
        if active:
            rows = [r for r in rows if r.get("status") in ACTIVE]
        if kind:
            rows = [r for r in rows if r.get("kind", "code") == kind]
        if repos is not None:                       # review notes: of this repository (its remotes)
            want = {_repo_name(x) for x in repos} - {""}
            rows = [r for r in rows if _repo_name(r.get("repo") or "") in want]
        if session:
            sess = await self.s.sessions.resolve(session)
            sid = sess["id"] if sess else session
            rows = [r for r in rows if r.get("session_id") == sid]
        if workspace and kind != "review":
            key = await self.repo_key(workspace)
            rows = [r for r in rows if Path(r["file_path"]).parent.parent.name == key]
        if branch:
            rows = [r for r in rows if r.get("branch") == branch]
        if status:
            want = {ALIASES.get(x, x) for x in status.split(",")}
            rows = [r for r in rows if r.get("status") in want]
        if file:
            rows = [r for r in rows if (r.get("anchor") or {}).get("file") == file]
        rows.sort(key=lambda r: r.get("updated_at") or 0, reverse=True)
        out = []
        for r in rows[:limit]:
            out.append(await self.get(r["id"]) if messages else {k: v for k, v in r.items() if k != "file_path"})
        return out

    async def set_status(self, thread_id: str, status: str, by: str | None = None) -> None:
        """status: one of STATUSES (open / resolved: new / fixed) or deleted; by: who set it (agent, user, a plugin)."""
        head = self.index.get(thread_id)
        if not head:
            raise KeyError(f"no thread {thread_id}")
        status = norm_status(status)
        await self._append(self._path(head), {"type": "status", "status": status, "by": by, "at": time.time()})
        head.update(status=status, status_by=by, updated_at=time.time())
        await self.s.bus.emit("thread.status", {"id": thread_id, "status": status, "by": by}, source=by or "threads")

    async def set_review_of(self, thread_id: str, review_id: str | None) -> None:
        """A code note about a review note (a pull request's comment): the user and the agent talk it over there, the
        agent then answers the comment (review_reply_draft) or changes the code. None: no longer linked."""
        h = self.index.get(thread_id)
        if not h:
            raise KeyError("no such thread")
        if h.get("kind") == "review":
            raise ValueError("a review note itself is not linked: a code note is, to a review note")
        if review_id is not None:
            r = self.index.get(review_id)
            if not r or r.get("kind") != "review":
                raise ValueError(f"{review_id} is not a review note")
        await self._append(self._path(h), {"type": "link", "review_of": review_id, "at": time.time()})
        h["review_of"] = review_id
        await self.s.bus.emit("thread.updated", {"id": thread_id, "review_of": review_id}, source="threads")

    async def set_anchor(self, thread_id: str, anchor: dict) -> None:
        head = self.index[thread_id]
        await self._append(self._path(head), {"type": "anchor", "anchor": anchor, "at": time.time()})
        head["anchor"] = anchor

    async def add_message(self, thread_id: str, role: str, text: str, meta: dict | None = None,
                          batch_id: str | None = None, draft: bool = False, author: str | None = None,
                          created_at: float | None = None) -> dict:
        head = self.index.get(thread_id)
        if not head:
            raise KeyError(f"no thread {thread_id}")
        now = created_at or time.time()
        head["messages_count"] = head.get("messages_count", 0) + 1
        head["last_msg"] = (head.get("last_msg") or 0) + 1
        msg = {"id": head["last_msg"], "role": role, "text": text, "meta": meta or {}, "batch_id": batch_id,
               "created_at": now, **({"draft": True} if draft else {}), **({"author": author} if author else {})}
        await self._append(self._path(head), {"type": "message", **msg})
        head["pending" if draft else "sent"] = head.get("pending" if draft else "sent", 0) + 1
        if head.get("status") == "deleted" and not draft:
            await self.set_status(thread_id, "new", role)
        head["updated_at"] = max(now, head.get("updated_at") or 0)
        msg["thread_id"] = thread_id
        await self.s.bus.emit("thread.message", msg, source="threads")
        return msg

    # ------------------------------------------------------------------ drafts (code notes the user gathers)
    def _draft(self, msgs: list[dict], mid: int) -> dict:
        m = next((m for m in msgs if m["id"] == mid), None)
        if not m:
            raise KeyError(f"no message {mid}")
        if not m.get("draft"):
            raise ValueError("this message was sent: it cannot change")
        return m

    async def edit_draft(self, thread_id: str, mid: int, text: str) -> None:
        head = self.index[thread_id]
        _, msgs = self._fold(self._path(head), await asyncio.to_thread(self._read, self._path(head)))
        self._draft(msgs, mid)
        await self._append(self._path(head), {"type": "edit", "msg": mid, "text": text, "at": time.time()})
        await self.s.bus.emit("thread.changed", {"id": thread_id}, source="threads")

    async def drop_draft(self, thread_id: str, mid: int) -> None:
        """A draft removed; a note with nothing sent and no draft left goes away (deleted)."""
        head = self.index[thread_id]
        _, msgs = self._fold(self._path(head), await asyncio.to_thread(self._read, self._path(head)))
        self._draft(msgs, mid)
        await self._append(self._path(head), {"type": "drop", "msg": mid, "at": time.time()})
        head["pending"] = max(0, head.get("pending", 1) - 1)
        head["messages_count"] = max(0, head.get("messages_count", 1) - 1)
        if not head["messages_count"]:
            await self.set_status(thread_id, "deleted")
        await self.s.bus.emit("thread.changed", {"id": thread_id}, source="threads")

    async def delete(self, thread_id: str) -> None:
        """A note removed from the lists (its file stays: the lines are only appended)."""
        if thread_id not in self.index:
            raise KeyError(f"no thread {thread_id}")
        await self.set_status(thread_id, "deleted")

    async def send_drafts(self, session: str, thread_ids: list[str] | None = None, frontend_id: str | None = None,
                          meta: dict | None = None, kind: str | None = None, workspace: str | None = None,
                          branch: str | None = None, repos: list[str] | None = None, history: int = 6) -> dict:
        """Every draft of these threads (or of the worktree: workspace + branch, of the kind) to the agent session in
        one batch; it answers each thread with reply_threads."""
        sess = await self.s.sessions.resolve(session)
        if not sess:
            raise KeyError(f"no session {session!r}")
        if thread_ids is None:
            rows = await self.list(None, None, None, 10000, workspace, branch, False, kind,
                                   repos if kind == "review" else None)
            thread_ids = [r["id"] for r in rows if r.get("pending")]
        bid = _id("b")
        entries = []
        for tid in thread_ids:
            head = self.index.get(tid)
            if not head:
                continue
            _, msgs = self._fold(self._path(head), await asyncio.to_thread(self._read, self._path(head)))
            ids = [m["id"] for m in msgs if m.get("draft")]
            if not ids:
                continue
            recs = [{"type": "sent", "ids": ids, "batch_id": bid, "at": time.time()}]
            if not head.get("session_id"):
                recs.append({"type": "session", "session_id": sess["id"], "at": time.time()})
                head["session_id"] = sess["id"]
            await self._append(self._path(head), *recs)
            head["pending"] = 0
            head["sent"] = head.get("messages_count", 0)
            if head.get("kind") != "review" and head.get("status") not in ACTIVE:   # asked again: a new question
                await self.set_status(tid, "new", "user")
            entries.append(tid)
        if not entries:
            return {"id": None, "threads": [], "sent": 0}
        out = await self._dispatch(bid, sess, entries, frontend_id, meta or {}, history)
        for tid in entries:
            h = self.index[tid]
            if h.get("kind") == "review":           # a plugin may pass the answer on (to the pull request)
                await self.s.bus.emit("review.reply", {"thread_id": tid, "source": h.get("source"),
                                                       "external_id": h.get("external_id"), "repo": h.get("repo"),
                                                       # the user's own new review comment (no pull request's yet)
                                                       "new": not h.get("external_id"),
                                                       "anchor": h.get("anchor")}, source="threads")
        await self.s.bus.emit("thread.changed", {"ids": entries}, source="threads")
        return {**out, "sent": len(entries)}

    # ------------------------------------------------------------------ review notes (plugins)
    async def put_review(self, source: str, external_id: str, *, repo: str, branch: str | None, anchor: dict | None,
                         title: str | None = None, url: str | None = None, status: str | None = None,
                         messages: list[dict] | None = None) -> dict:
        """A review thread a plugin collected: made once, then its new messages (by their own id) and its status.
        messages: [{id, author, text, created_at?, url?}]."""
        tid = "r-" + hashlib.sha1(f"{source}\0{external_id}".encode()).hexdigest()[:14]
        if tid not in self.index:
            await self.create(anchor=anchor, title=title, thread_id=tid, branch=branch or "_nobranch", kind="review",
                              frontend_id=source, extra={"source": source, "external_id": str(external_id),
                                                         "repo": repo, "url": url},
                              path=self.root / "_review" / _safe(source) / f"{tid}.jsonl")
        head = self.index[tid]
        if anchor and anchor != head.get("anchor"):
            await self.set_anchor(tid, anchor)
        _, msgs = self._fold(self._path(head), await asyncio.to_thread(self._read, self._path(head)))
        have = {str((m.get("meta") or {}).get("external_id")) for m in msgs}
        for m in messages or []:
            if str(m.get("id")) in have:
                continue
            await self.add_message(tid, "reviewer", m.get("text") or "", {"external_id": str(m.get("id")),
                                                                          "url": m.get("url")},
                                   author=m.get("author"), created_at=m.get("created_at"))
        # the pull request's own state: resolved there - fixed; open again there - new, if it was the plugin that
        # closed it (a status the agent or the user set stays)
        st = ALIASES.get(status or "", status)
        if st == "new" and not (head.get("status") == "fixed" and head.get("status_by") == source):
            st = None
        if st and st != head.get("status"):
            await self.set_status(tid, st, source)
        return await self.get(tid, with_messages=False)

    async def remove_review(self, source: str, external_id: str) -> bool:
        """The comment is not in the pull request any more: the note stays, as removed."""
        tid = "r-" + hashlib.sha1(f"{source}\0{external_id}".encode()).hexdigest()[:14]
        if tid not in self.index:
            return False
        if self.index[tid].get("status") != "removed":
            await self.set_status(tid, "removed", source)
        return True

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
        return await self._dispatch(bid, sess, entries, frontend_id, meta, history)

    async def _dispatch(self, bid: str, sess: dict, entries: list[str], frontend_id: str | None, meta: dict,
                        history: int) -> dict:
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
                 f"reply_threads(batch_id=\"{bid}\", replies=[{{thread_id, text, status?}}]). Keep answers specific to the code shown. "
                 f"Statuses: {', '.join(STATUSES)}; severities: {', '.join(SEVERITIES)} (notes_set changes them)."]
        if meta:
            lines.append("Batch metadata: " + json.dumps(meta, ensure_ascii=False))
        for tid in thread_ids:
            t = await self.get(tid)
            a = t.get("anchor") or {}
            lines.append("")
            kind = " (a review comment" + (f" from {t['source']}" if t.get("source") else "") + \
                   (f", {t['url']}" if t.get("url") else "") + ")" if t.get("kind") == "review" else ""
            num = f" #{t['number']}" if t.get("number") else ""
            sev = f" {t['severity']}" if t.get("severity") else ""
            lines.append(f"### Thread {tid}{num} [{t.get('status')}{sev}]{kind} — {describe_anchor(a)}"
                         + (f" — {t['title']}" if t.get("title") else ""))
            if a.get("snippet"):
                lines.append(f"```{_lang(a.get('file') or '')}\n{a['snippet'].rstrip()}\n```")
            if a.get("selection") and a.get("selection") != a.get("snippet"):
                lines.append(f"Selected: `{a['selection'][:300]}`")
            lines.extend(await self._review_context(t))
            msgs = t["messages"]
            earlier = [m for m in msgs if m.get("batch_id") != bid][-history:]
            if earlier:
                lines.append("Earlier in this thread:")
                for m in earlier:
                    who = m.get("author") or m["role"]
                    lines.append(f"- {who}: {m['text'].strip()[:600]}")
            for m in [m for m in msgs if m.get("batch_id") == bid]:
                if m.get("role") == "agent":          # an answer the agent drafted, the user read and sent
                    lines.append(f"Your drafted answer, sent by the user: {m['text'].strip()}")
                else:
                    lines.append(f"User: {m['text'].strip()}")
                if m.get("meta"):
                    lines.append("Meta: " + json.dumps(m["meta"], ensure_ascii=False))
        return "\n".join(lines)

    async def _review_context(self, t: dict) -> list[str]:
        """A code note about a review note: the comment it is about, for the agent - the user's thoughts in the note
        are about that comment; the answer to it goes there (review_reply_draft), or a change in the code."""
        rid = t.get("review_of")
        r = await self.get(rid) if rid and t.get("kind") != "review" else None
        if not r:
            return []
        num = f" #{r['number']}" if r.get("number") else ""
        out = [f"This note is about review comment {rid}{num} [{r.get('status')}]"
               + (f" from {r['source']}" if r.get("source") else "") + (f", {r['url']}" if r.get("url") else "")
               + f" — {describe_anchor(r.get('anchor'))}. The user talks it over with you here; when they ask, answer the "
               f"comment with review_reply_draft(thread_id=\"{rid}\") (it waits for them to send it) or change the code:"]
        for m in r.get("messages") or []:
            who = m.get("author") or m["role"]
            out.append(f"> {who}{' (not sent yet)' if m.get('draft') else ''}: {m['text'].strip()[:1500]}")
        return out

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
                await self.set_status(tid, r["status"], "agent")
            if "severity" in r:
                await self.set_severity(tid, r["severity"], "agent")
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
