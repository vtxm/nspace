"""LSP client (JSON-RPC over stdio) and a pool of language servers keyed by (language, worktree root).

- A server is started on the first request for its language in a worktree and stopped after `idle_minutes`.
  At most `max_per_language` servers of one language run at once (the least recently used idle one is stopped):
  Java and Kotlin servers take hundreds of MB each.
- Documents are synced on demand: before a position request the file is opened (`didOpen`) with the text of the
  editor overlay or of the disk, and changed (`didChange`, full text) when that text changes; at most 64 open
  documents per server.
- File changes found by the index sync go to the server as `workspace/didChangeWatchedFiles`.
- Progress (`$/progress`) and Java's `language/status` tell whether the server is still importing/indexing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urlparse

log = logging.getLogger("nspace.code.lsp")


def path_to_uri(p: str) -> str:
    p = str(Path(p).resolve()).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p                      # C:/x -> /C:/x
    return "file://" + quote(p, safe="/:")


def uri_to_path(uri: str) -> str | None:
    u = urlparse(uri)
    if u.scheme != "file":
        return None
    p = unquote(u.path)
    if len(p) > 2 and p[0] == "/" and p[2] == ":":
        p = p[1:]
    return os.path.normpath(p)


class LspError(RuntimeError):
    pass


class LspClient:
    def __init__(self, name: str, command: list[str], root: str, language_id: str, *, env: dict | None = None,
                 init_options: dict | None = None, settings: dict | None = None, cwd: str | None = None,
                 on_status: Callable[[str, str], Any] | None = None,
                 on_diagnostics: Callable[[str, list], Any] | None = None):
        self.name = name
        self.command = command
        self.root = root
        self.language_id = language_id
        self.env = env or {}
        self.init_options = init_options or {}
        self.settings = settings or {}
        self.cwd = cwd or root
        self.on_status = on_status
        self.on_diagnostics = on_diagnostics
        self.diagnostics: dict[str, list] = {}      # uri -> the server's latest diagnostics
        self.proc: asyncio.subprocess.Process | None = None
        self.capabilities: dict = {}
        self.state = "stopped"           # starting | ready | indexing | stopped | failed
        self.error: str | None = None
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._progress: set = set()
        self._reader: asyncio.Task | None = None
        self._stderr: asyncio.Task | None = None
        self.docs: OrderedDict[str, tuple[int, str]] = OrderedDict()     # uri -> (version, text hash)
        self.last_used = time.time()
        self.write_timeout = 10.0                  # seconds a message may wait for the server to read it
        self.started_at = 0.0
        self._ready = asyncio.Event()
        self.service_ready = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self, timeout: float = 120) -> None:
        self.state = "starting"
        self.started_at = time.time()
        self._notify_status()
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.command, cwd=self.cwd, env={**os.environ, **self.env}, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=256 * 1024 * 1024)
        except OSError as e:
            self._fail(f"cannot start {self.command[0]}: {e}")
            raise LspError(self.error)
        self._reader = asyncio.create_task(self._read_loop(), name=f"lsp:{self.name}")
        self._stderr = asyncio.create_task(self._drain_stderr(), name=f"lsp-err:{self.name}")
        root_uri = path_to_uri(self.root)
        caps = {
            "workspace": {"workspaceFolders": True, "configuration": True, "symbol": {"dynamicRegistration": False},
                          "didChangeWatchedFiles": {"dynamicRegistration": True}, "workspaceEdit": {"documentChanges": True}},
            "textDocument": {
                "synchronization": {"didSave": True, "dynamicRegistration": False},
                "definition": {"linkSupport": True}, "declaration": {"linkSupport": True},
                "implementation": {"linkSupport": True}, "typeDefinition": {"linkSupport": True},
                "references": {}, "documentHighlight": {}, "hover": {"contentFormat": ["markdown", "plaintext"]},
                "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                "typeHierarchy": {}, "callHierarchy": {},
                "completion": {"completionItem": {"snippetSupport": False, "documentationFormat": ["markdown", "plaintext"],
                                                  "labelDetailsSupport": True}, "contextSupport": True},
                "signatureHelp": {"signatureInformation": {"documentationFormat": ["markdown", "plaintext"]}},
                "publishDiagnostics": {"relatedInformation": False, "versionSupport": True},
            },
            "window": {"workDoneProgress": True},
            "general": {"positionEncodings": ["utf-16"]},
        }
        try:
            res = await self.request("initialize", {
                "processId": os.getpid(), "rootUri": root_uri, "rootPath": os.path.realpath(self.root),
                "workspaceFolders": [{"uri": root_uri, "name": Path(self.root).name}],
                "capabilities": caps, "initializationOptions": self.init_options,
                "clientInfo": {"name": "nspace"}}, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            self._fail(f"initialize failed: {e}")
            await self.stop()
            raise LspError(self.error)
        self.capabilities = (res or {}).get("capabilities", {})
        await self.notify("initialized", {})
        if self.settings:
            await self.notify("workspace/didChangeConfiguration", {"settings": self.settings})
        self.state = "indexing" if self._progress else "ready"
        self._ready.set()
        self._notify_status()

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.request("shutdown", None, timeout=5), 6)
                await self.notify("exit", None)
                await asyncio.wait_for(self.proc.wait(), 5)
            except Exception:  # noqa: BLE001
                pass
            if self.proc.returncode is None:
                self.proc.kill()
                await self.proc.wait()
        for t in (self._reader, self._stderr):
            if t:
                t.cancel()
        for f in self._pending.values():
            if not f.done():
                f.set_exception(LspError("server stopped"))
        self._pending.clear()
        if self.state != "failed":
            self.state = "stopped"
        self._notify_status()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and self.state not in ("failed", "stopped")

    def _fail(self, msg: str) -> None:
        self.state = "failed"
        self.error = msg
        log.warning("%s: %s", self.name, msg)
        self._notify_status()

    def _notify_status(self) -> None:
        if self.on_status:
            try:
                r = self.on_status(self.name, self.state)
                if asyncio.iscoroutine(r):
                    asyncio.ensure_future(r)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ protocol
    async def _send(self, msg: dict) -> None:
        if not self.proc or self.proc.returncode is not None:
            raise LspError("server is not running")
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        try:            # a server busy importing a big project may not read: the query falls back, never hangs
            await asyncio.wait_for(self.proc.stdin.drain(), float(self.write_timeout))
        except asyncio.TimeoutError:
            raise LspError("the server does not read its input (busy)") from None

    async def request(self, method: str, params: Any, timeout: float = 30) -> Any:
        self._id += 1
        mid = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        self.last_used = time.time()
        await self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(mid, None)
            try:
                await self._send({"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": mid}})
            except Exception:  # noqa: BLE001
                pass
            raise LspError(f"{method} timed out after {timeout}s")

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _read_loop(self) -> None:
        r = self.proc.stdout
        try:
            while True:
                length = None
                while True:
                    line = await r.readline()
                    if not line:
                        raise EOFError
                    line = line.strip()
                    if not line:
                        break
                    k, _, v = line.decode("ascii", "replace").partition(":")
                    if k.lower() == "content-length":
                        length = int(v.strip())
                if length is None:
                    continue
                msg = json.loads(await r.readexactly(length))
                await self._dispatch(msg)
        except (EOFError, asyncio.IncompleteReadError, ConnectionResetError):
            if self.state not in ("stopped",):
                self._fail(f"server exited (code {self.proc.returncode})")
            for f in self._pending.values():
                if not f.done():
                    f.set_exception(LspError("server exited"))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._fail(f"protocol error: {e}")

    async def _drain_stderr(self) -> None:
        try:
            while self.proc and (line := await self.proc.stderr.readline()):
                log.debug("%s stderr: %s", self.name, line.decode("utf-8", "replace").rstrip())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass

    async def _dispatch(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            fut = self._pending.pop(msg["id"], None)
            if fut and not fut.done():
                if "error" in msg and msg["error"]:
                    fut.set_exception(LspError(msg["error"].get("message", "error")))
                else:
                    fut.set_result(msg.get("result"))
            return
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if "id" in msg:                  # a request from the server
            result: Any = None
            if method == "workspace/configuration":
                result = [self._config_for(it.get("section")) for it in params.get("items", [])]
            elif method == "workspace/workspaceFolders":
                result = [{"uri": path_to_uri(self.root), "name": Path(self.root).name}]
            elif method == "workspace/applyEdit":
                result = {"applied": False, "failureReason": "nspace does not edit files"}
            await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            return
        if method == "$/progress":
            token, value = params.get("token"), params.get("value") or {}
            if value.get("kind") == "begin":
                self._progress.add(token)
            elif value.get("kind") == "end":
                self._progress.discard(token)
            self._update_busy()
        elif method == "language/status":          # Eclipse JDT LS
            if params.get("type") in ("ServiceReady", "Started"):
                self.service_ready = True
                self._update_busy()
        elif method == "textDocument/publishDiagnostics":
            uri = params.get("uri", "")
            self.diagnostics[uri] = params.get("diagnostics") or []
            if self.on_diagnostics:
                r = self.on_diagnostics(uri, self.diagnostics[uri])
                if asyncio.iscoroutine(r):
                    asyncio.ensure_future(r)
        elif method == "window/logMessage" and params.get("type", 4) <= 1:
            log.info("%s: %s", self.name, params.get("message", "")[:500])

    def _update_busy(self) -> None:
        if self.state in ("ready", "indexing"):
            new = "indexing" if self._progress else "ready"
            if new != self.state:
                self.state = new
                self._notify_status()

    def _config_for(self, section: str | None) -> Any:
        cur: Any = self.settings
        for part in (section or "").split("."):
            if not part:
                continue
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    # ------------------------------------------------------------------ documents
    async def sync_document(self, path: str, text: str) -> str:
        uri = path_to_uri(path)
        h = str(hash(text))
        cur = self.docs.get(uri)
        if cur is None:
            await self.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": self.language_id,
                                                                         "version": 1, "text": text}})
            self.docs[uri] = (1, h)
        elif cur[1] != h:
            v = cur[0] + 1
            await self.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": v},
                                                          "contentChanges": [{"text": text}]})
            self.docs[uri] = (v, h)
        self.docs.move_to_end(uri)
        while len(self.docs) > 64:
            old, _ = self.docs.popitem(last=False)
            await self.notify("textDocument/didClose", {"textDocument": {"uri": old}})
        return uri

    async def files_changed(self, changes: list[tuple[str, int]]) -> None:
        """changes: (absolute path, 1 created | 2 changed | 3 deleted)."""
        if not changes or not self.alive:
            return
        for p, _ in changes:                       # documents we hold open are re-read on the next request
            self.docs.pop(path_to_uri(p), None)
        await self.notify("workspace/didChangeWatchedFiles",
                          {"changes": [{"uri": path_to_uri(p), "type": t} for p, t in changes]})

    def supports(self, capability: str) -> bool:
        v = self.capabilities.get(capability)
        return bool(v) if not isinstance(v, dict) else True


@dataclass
class PoolEntry:
    client: LspClient
    language: str
    root: str
    starting: asyncio.Task | None = None


class LspPool:
    def __init__(self, max_per_language: int = 2, idle_minutes: float = 30, on_status: Callable | None = None):
        self.max_per_language = max_per_language
        self.idle = idle_minutes * 60
        self.on_status = on_status
        self.entries: dict[tuple[str, str], PoolEntry] = {}
        self._lock = asyncio.Lock()

    async def get(self, language: str, root: str, factory: Callable[[], LspClient | None],
                  wait: float = 0) -> LspClient | None:
        """The running server for (language, root); starts it if needed. Waits up to `wait` seconds for it to
        finish initializing (0: return None while it is still starting)."""
        key = (language, root)
        async with self._lock:
            e = self.entries.get(key)
            if e and not e.client.alive and (e.starting is None or e.starting.done()):
                if e.client.state == "failed" and time.time() - e.client.started_at < 60:
                    return None                    # do not restart a failing server in a loop
                self.entries.pop(key, None)
                e = None
            if e is None:
                client = factory()
                if client is None:
                    return None
                await self._make_room(language)
                e = PoolEntry(client, language, root)
                e.starting = asyncio.create_task(self._start(client))
                self.entries[key] = e
        if e.starting and not e.starting.done():
            if wait <= 0:
                return None
            try:
                await asyncio.wait_for(asyncio.shield(e.starting), wait)
            except asyncio.TimeoutError:
                return None
        e.client.last_used = time.time()
        return e.client if e.client.alive else None

    async def _start(self, client: LspClient) -> None:
        try:
            await client.start()
        except LspError:
            pass

    async def _make_room(self, language: str) -> None:
        same = sorted((e for e in self.entries.values() if e.language == language), key=lambda e: e.client.last_used)
        while len(same) >= self.max_per_language:
            victim = same.pop(0)
            log.info("stopping %s for %s to make room", language, victim.root)
            self.entries.pop((victim.language, victim.root), None)
            asyncio.create_task(victim.client.stop())

    async def reap(self) -> int:
        now = time.time()
        n = 0
        for key, e in list(self.entries.items()):
            if (e.starting is None or e.starting.done()) and (now - e.client.last_used > self.idle or not e.client.alive):
                self.entries.pop(key, None)
                await e.client.stop()
                n += 1
        return n

    async def stop_root(self, root: str) -> None:
        for key, e in list(self.entries.items()):
            if e.root == root:
                self.entries.pop(key, None)
                await e.client.stop()

    async def close(self) -> None:
        await asyncio.gather(*(e.client.stop() for e in self.entries.values()), return_exceptions=True)
        self.entries.clear()

    def info(self) -> list[dict]:
        return [{"language": e.language, "root": e.root, "state": e.client.state, "error": e.client.error,
                 "command": e.client.command[0], "since": e.client.started_at, "last_used": e.client.last_used,
                 "open_documents": len(e.client.docs)} for e in self.entries.values()]
