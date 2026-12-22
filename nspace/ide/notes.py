"""Code notes in the IDE (both modes): a note on the caret's line or on the selection, in the editor or in a diff; the
user's notes and answers gather as drafts (pending) until sent all together to the project's agent session; the agent
adds notes and messages of its own (code_note_add, thread_message). Review notes: threads a plugin collected (a pull
request's review comments) of this repository and branch; the user's answers to them gather the same way.

The threads live in the service (nspace/threads.py); this is the IDE core's side: the worktree's notes, the anchors
(a file relative to the repository, 0-based lines, as the service keeps them), sending."""
from __future__ import annotations

import os
import time



class NotesMixin:
    _remotes: dict

    async def _note_place(self, pid: str) -> tuple:
        """(project, the repository's root, the branch) of a project."""
        p = self.project(pid)
        root = p.git_root or p.root
        branch = await self.git_branch(pid) if p.git_root else None
        return p, root, branch or "_nobranch"

    async def _repo_remotes(self, root: str) -> list[str]:
        from nspace.ide.core import run
        if not hasattr(self, "_remotes"):
            self._remotes = {}
        hit = self._remotes.get(root)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
        code, out, _ = await run(["git", "remote", "-v"], root, 5)
        urls = sorted({ln.split()[1] for ln in out.decode(errors="replace").splitlines() if len(ln.split()) >= 2}) if code == 0 else []
        self._remotes[root] = (time.time(), urls)
        return urls

    async def notes(self, pid: str) -> dict:
        """The worktree's code notes and review notes, with their messages: {code, review, branch, root}. Each
        thread's anchor gets `path` (the file on disk) for the IDE."""
        p, root, branch = await self._note_place(pid)
        svc = self._svc()
        code = await svc.get("/api/threads", {"workspace": p.root, "branch": branch, "kind": "code", "messages": "1",
                                              "limit": 1000})
        remotes = await self._repo_remotes(root)
        review = await svc.get("/api/threads", {"branch": branch, "kind": "review", "messages": "1", "limit": 1000,
                                                "repos": ",".join(remotes)}) if remotes else []
        for t in [*(code or []), *(review or [])]:
            a = t.get("anchor") or {}
            if a.get("file"):
                a["path"] = os.path.normpath(os.path.join(root, a["file"]))
        # a code note about a review note: that one's number; a review note: its code notes (both modes show them)
        rnum = {r["id"]: r.get("number") for r in review or []}
        about: dict = {}
        for t in code or []:
            if t.get("review_of"):
                t["review_number"] = rnum.get(t["review_of"])
                about.setdefault(t["review_of"], []).append(t["id"])
        for r in review or []:
            if r["id"] in about:
                r["code_notes"] = about[r["id"]]
        from nspace.threads import severities, statuses
        num = lambda t: (t.get("number") or 1 << 30, -(t.get("updated_at") or 0))    # noqa: E731
        return {"code": sorted(code or [], key=num), "review": sorted(review or [], key=num), "branch": branch,
                "root": root, "statuses": statuses(), "severities": severities()}

    async def _origin(self, root: str) -> str | None:
        from nspace.ide.core import run
        code, out, _ = await run(["git", "remote", "get-url", "origin"], root, 5)
        if code == 0 and out.strip():
            return out.decode(errors="replace").strip()
        urls = await self._repo_remotes(root)
        return urls[0] if urls else None

    async def note_new(self, pid: str, path: str, line: int, end_line: int | None, text: str,
                       selection: str | None = None, rev: str | None = None, side: str | None = None,
                       kind: str = "code", review_of: str | None = None) -> dict:
        """A new note (a draft) at lines of a file (1-based, as the editor counts): the caret's line or the
        selection's. `rev`/`side`: a diff's (the commit, a / b). kind "review": a review note of the user's own - a
        new comment for the pull request (a plugin passes it on when sent: review.reply). review_of: a code note about
        that review note - the user talks the comment over with the agent there."""
        p, root, branch = await self._note_place(pid)
        rel = os.path.relpath(path, root).replace("\\", "/") if os.path.isabs(path) else path
        end_line = end_line or line
        snippet = ""
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                snippet = "".join(f.readlines()[line - 1:end_line])[:4000]
        except OSError:
            pass
        anchor = {"file": rel, "start": {"line": line - 1}, "end": {"line": end_line - 1}, "snippet": snippet,
                  "branch": branch, **({"selection": selection[:4000]} if selection else {}),
                  **({"rev": rev} if rev else {}), **({"side": side} if side else {})}
        svc = self._svc()
        extra = {}
        if kind == "review":
            repo = await self._origin(root)
            if not repo:
                raise RuntimeError("a review note needs the repository's remote (git remote): there is none")
            extra = {"kind": "review", "repo": repo}
        elif review_of:
            extra = {"review_of": review_of}
        t = await svc.post("/api/threads", {"anchor": anchor, "frontend": "nspace-ide", "workspace": p.root,
                                            "branch": branch, **extra})
        await svc.post(f"/api/threads/{t['id']}/messages", {"role": "user", "text": text, "draft": True})
        self.emit("notes.changed", {"id": t["id"]})
        return t

    async def note_message(self, thread_id: str, text: str) -> dict:
        """The user's answer in a thread: a draft, sent with the rest."""
        m = await self._svc().post(f"/api/threads/{thread_id}/messages", {"role": "user", "text": text, "draft": True})
        self.emit("notes.changed", {"id": thread_id})
        return m

    async def note_edit(self, thread_id: str, mid: int, text: str) -> dict:
        r = await self._svc().post(f"/api/threads/{thread_id}/messages/{int(mid)}", {"text": text})
        self.emit("notes.changed", {"id": thread_id})
        return r

    async def note_drop(self, thread_id: str, mid: int) -> dict:
        r = await self._svc().request("DELETE", f"/api/threads/{thread_id}/messages/{int(mid)}")
        self.emit("notes.changed", {"id": thread_id})
        return r

    async def note_status(self, thread_id: str, status: str) -> dict:
        """The note's status, set by the user (one of nspace.threads.STATUSES)."""
        r = await self._svc().post(f"/api/threads/{thread_id}/status", {"status": status, "by": "user"})
        self.emit("notes.changed", {"id": thread_id})
        return r

    async def note_severity(self, thread_id: str, severity: str | None) -> dict:
        """The note's severity, set by the user (one of nspace.threads.SEVERITIES, or none)."""
        r = await self._svc().post(f"/api/threads/{thread_id}/severity", {"severity": severity or None, "by": "user"})
        self.emit("notes.changed", {"id": thread_id})
        return r

    async def note_delete(self, thread_id: str) -> dict:
        """Only a note nothing of which was sent yet (a pending one) is deleted."""
        r = await self._svc().request("DELETE", f"/api/threads/{thread_id}")
        self.emit("notes.changed", {"id": thread_id})
        return r

    async def notes_send(self, pid: str, kind: str = "code") -> dict:
        """Every pending note (and answer) of the worktree - code notes or answers to review notes - to the project's
        agent session in one batch."""
        p, root, branch = await self._note_place(pid)
        sess = await self.voice_session()
        if not sess:
            raise RuntimeError("no agent session for this project: choose one (Tools → Agent Session)")
        body = {"session": sess["id"], "kind": kind, "branch": branch, "frontend": "nspace-ide",
                "meta": {"workspace": p.root, "branch": branch}}
        if kind == "review":
            body["repos"] = await self._repo_remotes(root)
        else:
            body["workspace"] = p.root
        r = await self._svc().post("/api/threads/send_drafts", body)
        self.emit("notes.changed", {})
        return {**r, "session": sess.get("name") or sess["id"]}
