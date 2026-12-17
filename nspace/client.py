"""Tiny stdlib HTTP client for the CLI, hooks and the stdio MCP bridge (they must start fast and never need aiohttp)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


def base_url(cli_url: str | None = None) -> tuple[str, str]:
    """(url, token): --url > NSPACE_URL > config (collector or full: the local service)."""
    token = os.environ.get("NSPACE_TOKEN", "")
    url = cli_url or os.environ.get("NSPACE_URL")
    if not url or not token:
        try:
            from nspace.config import Config
            cfg = Config.load()
            url = url or cfg.base_url
            token = token or cfg.get("service.token", "")
        except Exception:  # noqa: BLE001 - no config: defaults
            url = url or "http://127.0.0.1:8770"
    return url.rstrip("/"), token


def request(method: str, url: str, body=None, token: str = "", timeout: float = 10, headers: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        ctype = r.headers.get("Content-Type", "")
        return (json.loads(raw) if raw and "json" in ctype else raw.decode("utf-8")), dict(r.headers)


def get(path: str, url: str | None = None, timeout: float = 10):
    u, t = base_url(url)
    return request("GET", u + path, token=t, timeout=timeout)[0]


def post(path: str, body, url: str | None = None, timeout: float = 10):
    u, t = base_url(url)
    return request("POST", u + path, body, token=t, timeout=timeout)[0]
