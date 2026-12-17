"""Logging: info / warning / error into daily files; files older than `keep_days` are removed."""
from __future__ import annotations

import logging
import logging.handlers
import time
from pathlib import Path

_configured = False


def setup(log_dir: Path, level: str = "INFO", keep_days: int = 30, name: str = "nspace") -> logging.Logger:
    global _configured
    log = logging.getLogger("nspace")
    if _configured:
        return log
    log_dir.mkdir(parents=True, exist_ok=True)
    log.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.TimedRotatingFileHandler(
        log_dir / f"{name}.log", when="midnight", backupCount=keep_days, encoding="utf-8", delay=True)
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.addHandler(sh)
    log.propagate = False
    _configured = True
    return log


def sweep(log_dir: Path, keep_days: int = 30) -> int:
    """Remove log files older than keep_days (also ones left by other processes/names)."""
    if not log_dir.exists():
        return 0
    cutoff = time.time() - keep_days * 86400
    n = 0
    for p in log_dir.glob("*.log*"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                n += 1
        except OSError:
            pass
    return n


def get(name: str) -> logging.Logger:
    return logging.getLogger("nspace." + name)
