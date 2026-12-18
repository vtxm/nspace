"""Very large files (up to gigabytes, millions of lines, lines of megabytes): read-only, read in parts.

The window never holds the file. The core keeps a sparse line index (the byte offset of every STEP-th line), built in
the background with numpy; the window asks for the lines it shows. Search runs over the whole file in the background,
in chunks: the match lines (for next / previous) and a histogram of them over the file (the marks on the scroll bar).
"""
from __future__ import annotations

import asyncio
import os
import re
import threading
import time
from typing import Callable

import numpy as np

STEP = 256                    # a mark every 256 lines: 1 GB of 50-byte lines -> 80k marks
CHUNK = 32 * 1024 * 1024      # read size of the index and the search
LINE_MAX = 200_000            # characters of one line the window gets (the rest: its length, "…")
MAX_MATCHES = 5_000_000
BINS = 1000                   # the histogram of matches over the lines (scroll bar marks)
BIG = 16 * 1024 * 1024        # bigger files open as a big file
LONG_LINE = 200_000           # and so do smaller ones with a line longer than this


def wants_big(path: str, size: int, head: bytes | None = None) -> bool:
    if size > BIG:
        return True
    return False


class BigFile:
    def __init__(self, path: str):
        self.path = path
        st = os.stat(path)
        self.size = st.st_size
        self.mtime = st.st_mtime_ns
        self.marks: list[int] = [0]          # byte offset of line k*STEP (0-based lines)
        self.lines = 0                       # lines counted so far (all of them once indexed)
        self.scanned = 0                     # bytes indexed so far
        self.indexed = self.size == 0
        self.crlf = False
        self.error: str | None = None
        self._lock = threading.Lock()
        self.search: Search | None = None

    # ------------------------------------------------------------------ the index
    def build_index(self, progress: Callable[[], None] | None = None) -> None:
        last_report = time.monotonic()
        nl_total = 0
        with open(self.path, "rb") as f:
            pos = 0
            while True:
                buf = f.read(CHUNK)
                if not buf:
                    break
                if pos == 0:
                    head = buf[:65536]
                    self.crlf = b"\r\n" in head
                a = np.frombuffer(buf, dtype=np.uint8)
                nl = np.flatnonzero(a == 10)
                if len(nl):
                    # line numbers (0-based) that start right after each newline
                    nums = nl_total + 1 + np.arange(len(nl), dtype=np.int64)
                    sel = (nums % STEP) == 0
                    if sel.any():
                        starts = (pos + nl[sel] + 1).tolist()
                        with self._lock:
                            self.marks.extend(starts)
                    nl_total += len(nl)
                pos += len(buf)
                with self._lock:
                    self.scanned = pos
                    self.lines = nl_total + 1
                if progress and time.monotonic() - last_report > 0.15:
                    last_report = time.monotonic()
                    progress()
        ends_nl = False
        if self.size:
            with open(self.path, "rb") as f:
                f.seek(self.size - 1)
                ends_nl = f.read(1) == b"\n"
        with self._lock:
            self.lines = nl_total + (0 if ends_nl else 1) if self.size else 1
            if ends_nl and self.marks and self.marks[-1] >= self.size:
                self.marks.pop()
            self.scanned = self.size
            self.indexed = True

    def info(self) -> dict:
        with self._lock:
            return {"path": self.path, "size": self.size, "lines": max(1, self.lines), "indexed": self.indexed,
                    "scanned": self.scanned, "crlf": self.crlf, "error": self.error}

    # ------------------------------------------------------------------ lines
    def read_lines(self, start: int, count: int) -> dict:
        """Lines [start, start+count) (1-based start): each {text, len} with text cut at LINE_MAX characters."""
        start = max(1, int(start))
        count = max(0, min(int(count), 5000))
        with self._lock:
            k = min((start - 1) // STEP, len(self.marks) - 1)
            off = self.marks[k]
            known = self.lines
        line = k * STEP + 1
        out: list[dict] = []
        with open(self.path, "rb") as f:
            f.seek(off)
            while line < start:                       # skip to the first line asked for
                if not self._skip_line(f):
                    return {"start": start, "lines": out, "eof": True}
                line += 1
            while len(out) < count:
                b = f.readline(LINE_MAX * 4)
                if not b:
                    break
                full = len(b)
                if not b.endswith(b"\n"):              # a longer line: skip the rest, count it
                    full += self._skip_line(f, counted=True)
                    cut = True
                else:
                    cut = False
                b = b.rstrip(b"\n").rstrip(b"\r")
                t = b.decode("utf-8", "replace")
                if len(t) > LINE_MAX:
                    t, cut = t[:LINE_MAX], True
                out.append({"text": t, "len": full, "cut": cut} if cut else {"text": t})
        return {"start": start, "lines": out, "eof": len(out) < count, "total": known}

    @staticmethod
    def _skip_line(f, counted: bool = False) -> int:
        """Read past the next newline; how many bytes (0 at the end of the file, for counted=False: falsy)."""
        n = 0
        while True:
            b = f.readline(1 << 20)
            if not b:
                return n
            n += len(b)
            if b.endswith(b"\n"):
                return n if counted else max(n, 1)

    def line_offset(self, line: int) -> int:
        """Byte offset of a line (1-based)."""
        with self._lock:
            k = min((line - 1) // STEP, len(self.marks) - 1)
            off = self.marks[k]
        cur = k * STEP + 1
        with open(self.path, "rb") as f:
            f.seek(off)
            while cur < line:
                if not self._skip_line(f):
                    break
                cur += 1
            return f.tell()

    def char_col(self, line: int, byte_col: int) -> int:
        """1-based character column of a byte position in a line."""
        with open(self.path, "rb") as f:
            f.seek(self.line_offset(line))
            return len(f.read(byte_col).decode("utf-8", "replace")) + 1


class Search:
    """A search over a big file, in the background. Literal or regex, case-sensitive or not (ASCII letters only, for
    speed); matches never span lines."""

    def __init__(self, bf: BigFile, query: str, regex: bool, case: bool, word: bool):
        self.bf, self.query, self.regex, self.case, self.word = bf, query, regex, case, word
        pat = query if regex else re.escape(query)
        if word:
            pat = rf"\b(?:{pat})\b"
        # a plain text without case: lower the chunk (bytes.lower, fast) and look for the lowered text, 4x faster than
        # re.IGNORECASE (both are ASCII-only for case)
        self.lower = not case and not regex
        if self.lower:
            pat = pat.lower()
        flags = re.MULTILINE | (0 if case or self.lower else re.IGNORECASE)
        self.rx = re.compile(pat.encode("utf-8"), flags)
        self.lines = np.zeros(0, dtype=np.int64)        # 1-based line of every match (sorted)
        self.cols = np.zeros(0, dtype=np.int64)         # its byte column (0-based) and length in bytes
        self.lens = np.zeros(0, dtype=np.int32)
        self._parts: list[tuple] = []
        self.count = 0
        self.scanned = 0
        self.done = False
        self.limited = False
        self.cancelled = False
        self.error: str | None = None
        self.started = time.monotonic()
        self.ms = 0

    def run(self, progress: Callable[[], None] | None = None) -> None:
        last = time.monotonic()
        try:
            with open(self.bf.path, "rb") as f:
                pos, line0, carry = 0, 1, b""
                while not self.cancelled:
                    buf = f.read(CHUNK)
                    data = carry + buf
                    if not data:
                        break
                    if buf:
                        cut = data.rfind(b"\n")
                        if cut < 0:                       # a line longer than the chunk: keep reading
                            carry = data
                            if len(carry) < 512 * CHUNK // 32:
                                continue
                            cut = len(data) - 1
                        part, carry = data[:cut + 1], data[cut + 1:]
                    else:
                        part, carry = data, b""
                    nl = np.flatnonzero(np.frombuffer(part, dtype=np.uint8) == 10)
                    hay = part.lower() if self.lower else part
                    starts = [m.start() for m in self.rx.finditer(hay)] if self.count < MAX_MATCHES else []
                    if starts:
                        ends = None
                        st = np.asarray(starts, dtype=np.int64)
                        idx = np.searchsorted(nl, st)              # newlines before the match
                        mlines = line0 + idx
                        line_starts = np.where(idx > 0, nl[np.maximum(idx - 1, 0)] + 1, 0)
                        cols = st - line_starts
                        lens = np.asarray([len(m.group()) for m in self.rx.finditer(hay)][:len(starts)], dtype=np.int32) \
                            if self.regex or self.word else np.full(len(starts), len(self.query.encode("utf-8")), dtype=np.int32)
                        del ends
                        self._parts.append((mlines, cols, lens))
                        self.count += len(starts)
                        if self.count >= MAX_MATCHES:
                            self.limited = True
                    line0 += len(nl)
                    pos += len(part)
                    self.scanned = pos
                    if progress and time.monotonic() - last > 0.2:
                        last = time.monotonic()
                        self._merge()
                        progress()
                    if not buf:
                        break
        except (OSError, re.error) as e:
            self.error = str(e)
        self._merge()
        self.done = True
        self.ms = round((time.monotonic() - self.started) * 1000)
        if progress:
            progress()

    def _merge(self) -> None:
        if not self._parts:
            return
        ls = [self.lines] + [p[0] for p in self._parts]
        cs = [self.cols] + [p[1] for p in self._parts]
        ns = [self.lens] + [p[2] for p in self._parts]
        self._parts = []
        self.lines, self.cols, self.lens = np.concatenate(ls), np.concatenate(cs), np.concatenate(ns)

    def histogram(self, total_lines: int, bins: int = BINS) -> list[int]:
        if not len(self.lines):
            return []
        h, _ = np.histogram(self.lines, bins=bins, range=(1, max(2, total_lines + 1)))
        return h.tolist()

    def status(self, total_lines: int) -> dict:
        return {"query": self.query, "count": int(len(self.lines)), "done": self.done, "scanned": self.scanned,
                "size": self.bf.size, "limited": self.limited, "error": self.error, "ms": self.ms,
                "hist": self.histogram(total_lines)}

    def find(self, line: int, col: int, direction: int) -> dict | None:
        """The match after (direction 1) or before (-1) the position (line 1-based, col: byte column 0-based)."""
        n = len(self.lines)
        if not n:
            return None
        key = self.lines * (1 << 32) + self.cols
        cur = line * (1 << 32) + col
        if direction >= 0:
            i = int(np.searchsorted(key, cur, side="right"))
            i = i if i < n else 0
        else:
            i = int(np.searchsorted(key, cur, side="left")) - 1
            i = i if i >= 0 else n - 1
        return self.match(i)

    def match(self, i: int) -> dict:
        i = max(0, min(int(i), len(self.lines) - 1))
        line, bcol, blen = int(self.lines[i]), int(self.cols[i]), int(self.lens[i])
        return {"index": i, "line": line, "byte_col": bcol, "byte_len": blen}


class BigFiles:
    """The big files open in the core, by path."""

    def __init__(self, emit: Callable[[str, dict], None]):
        self.emit = emit
        self.files: dict[str, BigFile] = {}

    def get(self, path: str) -> BigFile:
        bf = self.files.get(path)
        if bf:
            try:
                st = os.stat(path)
                if st.st_size != bf.size or st.st_mtime_ns != bf.mtime:
                    bf = None                               # changed on disk: index again
            except OSError:
                pass
        if bf is None:
            bf = BigFile(path)
            self.files[path] = bf
            loop = asyncio.get_running_loop()

            def progress():
                loop.call_soon_threadsafe(self.emit, "big.index", bf.info())

            async def build():
                try:
                    await asyncio.to_thread(bf.build_index, progress)
                except OSError as e:
                    bf.error = str(e)
                self.emit("big.index", bf.info())
            asyncio.ensure_future(build())
        return bf

    async def open(self, path: str) -> dict:
        return self.get(path).info()

    async def lines(self, path: str, start: int, count: int) -> dict:
        bf = self.get(path)
        return await asyncio.to_thread(bf.read_lines, start, count)

    async def search(self, path: str, query: str, regex: bool = False, case: bool = False, word: bool = False) -> dict:
        bf = self.get(path)
        if bf.search:
            bf.search.cancelled = True
            bf.search = None
        if not query:
            return {"count": 0, "done": True, "hist": []}
        try:
            s = Search(bf, query, regex, case, word)
        except re.error as e:
            return {"count": 0, "done": True, "hist": [], "error": f"regex: {e}"}
        bf.search = s
        loop = asyncio.get_running_loop()

        def progress():
            if bf.search is s:
                loop.call_soon_threadsafe(self.emit, "big.search", {"path": path, **s.status(bf.info()["lines"])})
        asyncio.ensure_future(asyncio.to_thread(s.run, progress))
        return {"started": True, "query": query}

    async def find(self, path: str, line: int, col: int = 0, direction: int = 1, index: int | None = None) -> dict | None:
        bf = self.get(path)
        s = bf.search
        if not s:
            return None
        m = s.match(index) if index is not None else s.find(int(line), int(col), int(direction))
        if m is None:
            return None
        m["col"] = await asyncio.to_thread(bf.char_col, m["line"], m["byte_col"])
        m["count"] = int(len(s.lines))
        return m

    def close(self, path: str) -> None:
        bf = self.files.pop(path, None)
        if bf and bf.search:
            bf.search.cancelled = True
