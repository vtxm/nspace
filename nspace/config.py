"""Configuration: defaults merged with a user TOML file (tokens live there; never print them)."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore

DEFAULTS: dict[str, Any] = {
    "service": {
        # full: backend with the database. collector: local background service without a database that
        # collects data on this machine and sends it to `backend_url`.
        "mode": "full",
        "host": "127.0.0.1",
        "port": 8770,
        "data_dir": "",          # empty: the OS per-user data folder (nspace/paths.py)
        "backend_url": "",
        # shared secret for the HTTP API; empty: no auth (fine on 127.0.0.1, set it in the cloud)
        "token": "",
    },
    "db": {"path": "", "busy_timeout_ms": 5000, "slow_write_ms": 1000},
    "logs": {"dir": "", "level": "INFO", "keep_days": 30},
    "ttl": {"events_days": 7, "jobs_days": 7, "inbox_days": 14, "threads_days": 0},
    "agent": {
        "kind": "claude",
        "claude_bin": "claude",
        "projects_dir": "~/.claude/projects",
        # claude:// links open Claude Desktop (Claude Code tab); claude-cli:// opens the CLI in a terminal
        "new_session_url": "claude://code/new?q={q}&folder={folder}",
        "new_cli_session_url": "claude-cli://open?q={q}&cwd={folder}",
        # if > 0: a message nobody picked up for this long is pushed through `claude -p --resume`
        "pipe_fallback_seconds": 0,
        "pipe_timeout_seconds": 900,
        "listen_alive_seconds": 90,
    },
    "plugins": {
        "dirs": [],              # empty: <config folder>/plugins (nspace/paths.py)
        "disabled": [],
    },
    "code": {
        "enabled": True,
        "index_dir": "",                # empty: <OS cache folder>/nspace/code (nspace/paths.py)
        "baseline": "",                 # branch to compare worktrees with; empty: origin/HEAD, main, master
        "all_worktrees": True,          # opening one worktree registers all worktrees of its repository
        "poll_seconds": 60,             # without watchfiles: how often worktrees are checked for commits, checkouts, edits
        "poll_seconds_watched": 300,    # with watchfiles: the safety-net check (changes themselves come from the watcher)
        "watch": True,                  # react to file changes at once (needs `pip install watchfiles`)
        "parse_workers": 2,             # tree-sitter worker processes (0: in a thread)
        "lsp": True,
        "lsp_worktrees": "all",         # all | main (only the main checkout gets language servers)
        "lsp_max_per_language": 2,
        "lsp_idle_minutes": 180,        # a big project's server takes minutes to start: kept through a break
        "lsp_wait": 0.3,                # seconds a query waits for a starting server before using the index (fast)
        "lsp_timeout": 20,
        "gc_grace_hours": 6,
    },
    "ide": {
        # false: an editor only (a VPS) - the IDE neither starts nor connects to the nspace service: no agents,
        # tickets, voice; the editor, git, search, the terminal panel work as they are
        "service": True,
    },
    "speech": {
        "enabled": "auto",          # auto: on when its packages are installed (the IDE offers to install them)
        "stt": "faster-whisper",
        "stt_model": "small",
        "stt_device": "cpu",
        "tts_ru": "silero",
        "tts_en": "silero",
        "silero_ru_speaker": "kseniya",
        "silero_en_speaker": "en_0",
        "translit_path": "",
        "sample_rate": 16000,
        "max_record_seconds": 120,
        "keep_audio_days": 7,       # what was said aloud kept (the cache) to play a walk again with its voice; 0: none
    },
}


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def cache_dir() -> Path:
    from nspace import paths
    return paths.cache_dir()


def expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p))).resolve()


class Config:
    def __init__(self, data: dict | None = None, path: Path | None = None):
        self.data = deep_merge(DEFAULTS, data or {})
        self.path = path
        from nspace import paths
        svc = self.data["service"]
        self.data_dir = expand(svc["data_dir"]) if svc["data_dir"] else paths.data_dir()
        self.db_path = expand(self.data["db"]["path"]) if self.data["db"]["path"] else self.data_dir / "nspace.db"
        self.log_dir = expand(self.data["logs"]["dir"]) if self.data["logs"]["dir"] else \
            (self.data_dir / "logs" if svc["data_dir"] else paths.log_dir())
        self.files_dir = self.data_dir / "files"          # plugins' files (build logs, artifacts)
        self.threads_dir = self.data_dir / "threads"      # code discussions, one JSONL file per thread
        self.cache_dir = self.data_dir / "cache" if svc["data_dir"] else paths.cache_dir()
        if not self.data["plugins"].get("dirs"):
            self.data["plugins"]["dirs"] = [str(paths.config_dir() / "plugins")]

    @classmethod
    def load(cls, path: str | os.PathLike | None = None, overrides: dict | None = None) -> "Config":
        """--config > $NSPACE_CONFIG > <config folder>/config.toml. Never a file of the current directory: the service
        started from inside some project must not pick up that project's settings."""
        from nspace import paths
        paths.migrate_legacy()
        cand = path or os.environ.get("NSPACE_CONFIG")
        data: dict = {}
        p = expand(str(cand)) if cand else paths.config_dir() / "config.toml"
        if cand or p.exists():
            with open(p, "rb") as f:
                data = tomllib.load(f)
        else:
            p = None
        return cls(deep_merge(data, overrides or {}), p)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def plugin(self, name: str) -> dict:
        return dict(self.data.get("plugins", {}).get(name, {}) or {})

    @property
    def mode(self) -> str:
        return self.data["service"]["mode"]

    @property
    def base_url(self) -> str:
        s = self.data["service"]
        host = "127.0.0.1" if s["host"] in ("0.0.0.0", "::") else s["host"]
        return f"http://{host}:{s['port']}"
