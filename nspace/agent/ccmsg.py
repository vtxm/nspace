"""Claude Code's own inbound channel: a message put straight into a running session, no listener needed.

Each Claude Code process opens a channel of its own when it starts (Windows: a named pipe
\\\\.\\pipe\\LOCAL\\cc-msg-<32 hex>; elsewhere a Unix socket) with a token, and passes both to its hooks as
CLAUDE_CODE_MESSAGING_SOCKET / CLAUDE_CODE_MESSAGING_TOKEN. nspace's hook sends them to the service with every hook
event (so a resumed or restarted session, whose channel has a new name, is known again at once). The service keeps them
in memory only (the token is a secret: never in the database, a log or an answer) and writes a message as two lines -
{"type": "auth", "token": ...} then {"type": "user", "message": {"role": "user", "content": ...}} - and closes. The CLI
turns it into an incoming message: an idle session starts a turn at once, a busy one takes it between tool calls.

The format is not documented (Claude Code's own hint for it is the source): if a write fails, the message stays
pending and the other channels (hooks, `nspace listen`, inbox_read) deliver it as before. Claude Code's
crossSessionInbound setting may hold or refuse such messages.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket

PIPE = re.compile(r"^\\\\\.\\pipe\\(?:LOCAL\\)?cc-msg-[0-9a-f]{32}$")


def valid(addr: str | None) -> bool:
    """A channel's address as Claude Code makes them: a cc-msg pipe on Windows; elsewhere a socket path."""
    if not addr or not isinstance(addr, str):
        return False
    if addr.startswith("\\\\.\\pipe\\"):
        return bool(PIPE.match(addr))
    return os.path.isabs(addr) and os.path.basename(addr).startswith("cc-msg-")


def frame(token: str, text: str) -> bytes:
    return (json.dumps({"type": "auth", "token": token}) + "\n"
            + json.dumps({"type": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n"
            ).encode("utf-8")


def _write(addr: str, data: bytes, timeout: float) -> None:
    if addr.startswith("\\\\.\\pipe\\"):
        with open(addr, "wb", buffering=0) as f:          # a named pipe opens as a file; not there: the session ended
            f.write(data)
        return
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined]
    try:
        s.settimeout(timeout)
        s.connect(addr)
        s.sendall(data)
    finally:
        s.close()


async def push(addr: str, token: str, text: str, timeout: float = 5) -> None:
    """Put `text` into the session behind `addr` as a user's message. Raises if it could not be written."""
    if not valid(addr) or not token:
        raise ValueError("not a Claude Code messaging channel")
    await asyncio.wait_for(asyncio.to_thread(_write, addr, frame(token, text), timeout), timeout + 1)
