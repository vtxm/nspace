"""Claude Code hook command: `python -m nspace.hook` (configured by `nspace install-claude`).

Reads the hook JSON from stdin, posts it to nspace (/api/agent/hook) and prints nspace's answer (added context,
or `decision: block` on Stop when messages are pending). Never fails the agent: if nspace is down it prints
nothing and exits 0. Standard library only, so it starts fast.
"""
from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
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
