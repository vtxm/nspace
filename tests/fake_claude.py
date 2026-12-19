"""A stand-in for `claude -p` in tests: records its arguments and prompt, writes a transcript the way Claude Code
does (CLAUDE_CONFIG_DIR/projects/<cwd>/<id>.jsonl) and prints a stream-json result. FAKE_CLAUDE_SLEEP: seconds
before it answers."""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

a = sys.argv[1:]
sid = a[a.index("--session-id") + 1] if "--session-id" in a else a[a.index("--resume") + 1]
prompt = sys.stdin.read()
log = Path(os.environ["FAKE_CLAUDE_LOG"])
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": a, "prompt": prompt, "cwd": os.getcwd()}) + "\n")
d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd().rstrip("\\/"))
d.mkdir(parents=True, exist_ok=True)
ts = lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")  # noqa: E731
with open(d / f"{sid}.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"type": "user", "message": {"content": prompt}, "timestamp": ts(), "sessionId": sid, "cwd": os.getcwd()}) + "\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid}), flush=True)
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
with open(d / f"{sid}.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": f"done: {prompt[:40]}"}],
                                                         "stop_reason": "end_turn"}, "timestamp": ts()}) + "\n")
if os.environ.get("FAKE_CLAUDE_BIG"):          # one stream-json line over asyncio's 64 KiB (a long summary)
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 200_000}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "done", "session_id": sid,
                  "total_cost_usd": 0}), flush=True)
