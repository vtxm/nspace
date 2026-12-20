"""Claude Code hook command: `python -m nspace.hook` (configured by `nspace install-claude`).

Reads the hook JSON from stdin, posts it to nspace (/api/agent/hook) and prints nspace's answer (added context,
or `decision: block` on Stop when messages are pending). Never fails the agent: if nspace is down it prints
nothing and exits 0. Standard library only, so it starts fast.
"""
from __future__ import annotations

import json
import os
import sys


def main() -> int:
    for f in (sys.stdin, sys.stdout):        # UTF-8, not the Windows pipe's cp1251 (Cyrillic came out as U+FFFD)
        try:
            f.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if payload.get("hook_event_name") == "PostToolUse":      # after every tool call: only who and where, not the data
        payload = {k: payload.get(k) for k in ("hook_event_name", "session_id", "cwd", "transcript_path")}
    # Claude Code's own channel into this session (agent/ccmsg.py): messages from nspace arrive by themselves
    sock, tok = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET"), os.environ.get("CLAUDE_CODE_MESSAGING_TOKEN")
    if sock and tok:
        payload["messaging"] = {"socket": sock, "token": tok}
    try:
        from nspace.client import base_url, request
        url, token = base_url()
        out, _ = request("POST", url + "/api/agent/hook", payload, token=token, timeout=5)
    except Exception as e:  # noqa: BLE001
        print(f"nspace hook: service unavailable ({e})", file=sys.stderr)
        return 0
    if isinstance(out, dict) and out:
        sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
