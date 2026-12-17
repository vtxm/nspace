"""Command line: `python -m nspace <command>` (or `nspace <command>` after `pip install -e .`)."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def cmd_serve(a) -> int:
    from aiohttp import web

    from nspace.config import Config
    from nspace.service import build
    from nspace.web.server import make_app
    over: dict = {"service": {}}
    if a.mode:
        over["service"]["mode"] = a.mode
    if a.port:
        over["service"]["port"] = a.port
    if a.host:
        over["service"]["host"] = a.host
    if a.backend:
        over["service"]["backend_url"] = a.backend
    cfg = Config.load(a.config, over)
    service = build(cfg)

    host, port = cfg.get("service.host"), cfg.get("service.port")
    busy = _port_busy(host, port)
    if busy:      # another service runs: starting plugins here would only duplicate its work (and never exit)
        print(f"nspace: {host}:{port} is in use ({busy}); is a service already running? (nspace status)", file=sys.stderr)
        import logging
        logging.getLogger("nspace").warning("not started: %s:%s is in use (%s)", host, port, busy)
        return 1

    async def run():
        await service.start()
        app = make_app(service)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, cfg.get("service.host"), cfg.get("service.port"))
        await site.start()
        print(f"nspace ({cfg.mode}) on {cfg.base_url}  data: {cfg.data_dir}", flush=True)
        stop = asyncio.Event()
        app["stop"] = stop                         # POST /api/shutdown (`nspace stop`)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):   # Windows: Ctrl+C raises KeyboardInterrupt instead
                pass
        try:
            await stop.wait()
        finally:
            # open event streams (frontends), a long git run or a worker would otherwise keep the process alive
            # after `nspace stop`: a clean stop gets a few seconds, then the process ends anyway
            _exit_after(15)
            try:
                await asyncio.wait_for(runner.cleanup(), 5)
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(service.stop(), 8)
            except Exception:  # noqa: BLE001
                pass
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except BaseException:  # noqa: BLE001
        import logging
        logging.getLogger("nspace").exception("the service failed")
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)      # nothing may outlive the stop (threads, executors, child processes' pipes)


def _port_busy(host: str, port: int) -> str | None:
    import socket
    try:
        with socket.socket(socket.AF_INET6 if ":" in (host or "") else socket.AF_INET) as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
            sock.bind((host or "0.0.0.0", int(port)))
        return None
    except OSError as e:
        return str(e)


def _exit_after(seconds: float) -> None:
    import threading

    def bye():
        time.sleep(seconds)
        os._exit(0)
    threading.Thread(target=bye, daemon=True, name="exit-watchdog").start()


def cmd_migrate(a) -> int:
    from nspace.config import Config
    from nspace.db import Database
    from nspace.db.migrate import migrate
    cfg = Config.load(a.config)
    before, after = migrate(Database(cfg.db_path))
    print(f"{cfg.db_path}: schema v{before} -> v{after}")
    return 0


def cmd_status(a) -> int:
    from nspace.client import get
    print(json.dumps(get("/api/status", a.url), ensure_ascii=False, indent=1))
    return 0


def cmd_send(a) -> int:
    from nspace.client import post
    text = a.text if a.text != "-" else sys.stdin.read()
    print(json.dumps(post(f"/api/agent/sessions/{a.to}/send", {"text": text, "kind": a.kind, "channel": a.channel,
                                                               "source": "cli"}, a.url), ensure_ascii=False))
    return 0


def cmd_listen(a) -> int:
    """Stream inbox messages of a session to stdout, one line each. Meant for Claude Code's Monitor tool
    (or a background Bash): every line wakes the agent. Reconnects by itself."""
    import urllib.parse
    import urllib.request
    from nspace.client import base_url
    url, token = base_url(a.url)
    q = urllib.parse.urlencode({"session": a.session, "format": a.format})
    while True:
        try:
            req = urllib.request.Request(f"{url}/api/agent/listen?{q}",
                                         headers={"Authorization": f"Bearer {token}"} if token else {})
            with urllib.request.urlopen(req, timeout=60) as r:
                for raw in r:
                    line = raw.decode("utf-8").strip()
                    if line:
                        print(line, flush=True)
                        if a.once:
                            return 0
        except KeyboardInterrupt:
            return 0
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"nspace": "disconnected", "error": str(e)}), file=sys.stderr, flush=True)
            time.sleep(3)


def cmd_mcp_stdio(a) -> int:
    """Bridge a stdio MCP client to the HTTP endpoint /mcp."""
    from nspace.client import base_url, request
    url, token = base_url(a.url)
    sid = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            out, headers = request("POST", url + "/mcp", msg, token=token, timeout=330,
                                   headers={"Mcp-Session-Id": sid} if sid else None)
            sid = headers.get("Mcp-Session-Id") or sid
        except Exception as e:  # noqa: BLE001
            if isinstance(msg, dict) and msg.get("id") is not None:
                out = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": f"nspace unavailable: {e}"}}
            else:
                continue
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def _merge_hooks(settings: dict, command: str) -> dict:
    hooks = settings.setdefault("hooks", {})
    for ev in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"):
        lst = hooks.setdefault(ev, [])
        if any(command in json.dumps(h) for h in lst):
            continue
        lst.append({"hooks": [{"type": "command", "command": command, "timeout": 10}]})
    return settings


def cmd_install_claude(a) -> int:
    """Hooks + MCP server + skills for Claude Code. --project DIR: into that project; default: user-level (~/.claude)."""
    from nspace.client import base_url
    url, token = base_url(a.url)
    py = sys.executable.replace("\\", "/")
    env_prefix = ""
    command = f'"{py}" -m nspace.hook' if " " in py else f"{py} -m nspace.hook"
    if ROOT not in [Path(p).resolve() for p in sys.path if p]:
        env_prefix = f"PYTHONPATH={ROOT.as_posix()} "
    if os.name == "nt":
        # Claude Code runs hook commands through a shell; set PYTHONPATH via the interpreter's -c instead
        command = f'"{py}" -c "import sys; sys.path.insert(0, r\'{ROOT}\'); from nspace.hook import main; sys.exit(main())"'
    else:
        command = env_prefix + command
    if a.project:
        base = Path(a.project).resolve()
        settings_p = base / ".claude" / "settings.local.json"
        mcp_p = base / ".mcp.json"
        skills_dir = base / ".claude" / "skills"
    else:
        home = Path.home() / ".claude"
        settings_p = home / "settings.json"
        mcp_p = Path.home() / ".claude.json"
        skills_dir = home / "skills"
    settings = json.loads(settings_p.read_text(encoding="utf-8")) if settings_p.exists() else {}
    settings = _merge_hooks(settings, command)
    mcp = json.loads(mcp_p.read_text(encoding="utf-8")) if mcp_p.exists() else {}
    server = {"type": "http", "url": url + "/mcp"}
    if token:
        server["headers"] = {"Authorization": f"Bearer {token}"}
    mcp.setdefault("mcpServers", {})["nspace"] = server
    src_skills = ROOT / "claude" / "skills"
    from nspace.config import Config
    from nspace.plugin import plugin_skill_dirs
    skill_dirs = [p for p in src_skills.iterdir() if p.is_dir()] + plugin_skill_dirs(Config.load())
    plan = [f"hooks  -> {settings_p}", f"mcp    -> {mcp_p} (nspace: {url}/mcp)",
            f"skills -> {skills_dir}: " + ", ".join(p.name for p in skill_dirs)]
    print("\n".join(plan))
    if a.dry_run:
        print(json.dumps({"settings": settings, "mcp": mcp}, indent=1))
        return 0
    settings_p.parent.mkdir(parents=True, exist_ok=True)
    for p, data in ((settings_p, settings), (mcp_p, mcp)):
        if p.exists():
            shutil.copyfile(p, p.with_suffix(p.suffix + ".bak"))
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for d in skill_dirs:
        shutil.copytree(d, skills_dir / d.name, dirs_exist_ok=True)
    print("done; restart Claude Code sessions to pick up the hooks")
    return 0


def cmd_say(a) -> int:
    from nspace.client import post
    print(post("/api/p/speech/say", {"text": a.text, "lang": a.lang}, a.url, timeout=120))
    return 0


def cmd_ide(a) -> int:
    if a.associate or a.unassociate:
        from nspace.ide import shortcut
        if a.unassociate:
            print("removed:", " ".join(shortcut.unassociate(a.unassociate)))
            return 0
        print("python:", sys.executable)
        print("open with nspace IDE:", " ".join(shortcut.associate(a.associate)))
        print("If a file type already had a program you chose, Windows keeps it: right click a file → Open with →\n"
              "Choose another app → nspace IDE → Always.")
        return 0
    if a.install_shortcut or a.remove_shortcut:
        from nspace.ide import shortcut
        if a.remove_shortcut:
            print("\n".join(shortcut.remove()) or "no shortcut")
            return 0
        print(f"python: {sys.executable}")
        for p in shortcut.install(desktop=a.desktop):
            print(f"created {p}")
        if os.name == "nt":
            print('Pin it: Start → "nspace IDE" → right click → Pin to taskbar (Windows does not let programs pin themselves).')
        return 0
    if a.tui:
        from nspace.ide.tui import run
        return run(a.paths)
    from nspace.ide.launch import main as ide_main
    return ide_main(a.paths, serve_only=a.serve, port=a.port, timing=a.timing, window=a.window, service=not a.no_service)


def cmd_stop(a) -> int:
    """Stop the running service (e.g. to restart it after an update; the IDE starts it again by itself)."""
    from nspace.client import post
    try:
        post("/api/shutdown", {}, a.url, timeout=5)
        print("stopped")
    except Exception as e:  # noqa: BLE001
        print(f"no running service answered: {e}")
    return 0


def cmd_paths(a) -> int:
    from nspace import paths
    from nspace.config import Config
    cfg = Config.load(a.config)
    rows = [("config", cfg.path or paths.config_dir() / "config.toml"), ("plugins", ", ".join(cfg.get("plugins.dirs"))),
            ("data", cfg.data_dir), ("database", cfg.db_path), ("plugin files", cfg.files_dir),
            ("threads", cfg.threads_dir), ("logs", cfg.log_dir), ("cache", cfg.cache_dir),
            ("code index", cfg.get("code.index_dir") or cfg.cache_dir / "code"), ("language servers", paths.data_dir() / "lsp")]
    for k, v in rows:
        print(f"{k:17} {v}")
    return 0


def main(argv: list[str] | None = None) -> None:
    from nspace.winproc import hide_console_windows
    hide_console_windows()
    ap = argparse.ArgumentParser(prog="nspace", description="workspace service for an engineer and many agent sessions")
    ap.add_argument("--config", help="config TOML (default: $NSPACE_CONFIG, else <config folder>/config.toml: "
                                     "%%APPDATA%%\\nspace on Windows, ~/.config/nspace on Linux)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="run the service")
    p.add_argument("--mode", choices=["full", "collector"])
    p.add_argument("--port", type=int)
    p.add_argument("--host")
    p.add_argument("--backend", help="collector: backend URL")
    p.set_defaults(fn=cmd_serve)
    sub.add_parser("migrate", help="apply database patches").set_defaults(fn=cmd_migrate)
    for name, fn, hlp in (("status", cmd_status, "service status"),):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--url")
        p.set_defaults(fn=fn)
    p = sub.add_parser("send", help="send a message to an agent session")
    p.add_argument("--to", required=True, help="session id, name, former name or ticket key")
    p.add_argument("--kind", default="message")
    p.add_argument("--channel", default="auto", choices=["auto", "mcp", "listen", "hook", "pipe"])
    p.add_argument("--url")
    p.add_argument("text", help="text, or - for stdin")
    p.set_defaults(fn=cmd_send)
    p = sub.add_parser("listen", help="stream a session's messages (for the Monitor tool)")
    p.add_argument("--session", required=True)
    p.add_argument("--format", default="json", choices=["json", "text"])
    p.add_argument("--once", action="store_true", help="exit after the first message")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_listen)
    p = sub.add_parser("mcp-stdio", help="stdio MCP bridge to the HTTP endpoint")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_mcp_stdio)
    p = sub.add_parser("install-claude", help="configure Claude Code: hooks, MCP server, skills")
    p.add_argument("--project", help="project directory (default: user-level ~/.claude)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_install_claude)
    p = sub.add_parser("say", help="speak a text with the local speech service")
    p.add_argument("text")
    p.add_argument("--lang")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_say)
    p = sub.add_parser("stop", help="stop the running service (the IDE starts it again when needed)")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_stop)
    sub.add_parser("paths", help="where nspace keeps config, data, logs and caches").set_defaults(fn=cmd_paths)
    p = sub.add_parser("ide", help="the nspace IDE: open folders as projects and files as tabs")
    p.add_argument("paths", nargs="*")
    p.add_argument("--serve", action="store_true", help="only the core: print its URL, no window")
    p.add_argument("--tui", action="store_true", help="the terminal view (Textual) instead of the window")
    p.add_argument("--install-shortcut", action="store_true",
                   help="add 'nspace IDE' to the Start menu / applications (to pin to the taskbar)")
    p.add_argument("--desktop", action="store_true", help="with --install-shortcut: also on the desktop")
    p.add_argument("--remove-shortcut", action="store_true", help="remove the shortcuts")
    p.add_argument("--associate", nargs="+", metavar="EXT",
                   help="Windows: open files with these extensions in the IDE, e.g. --associate txt0 log")
    p.add_argument("--unassociate", nargs="+", metavar="EXT", help="undo --associate")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--window", choices=["auto", "webview", "browser"], default="auto")
    p.add_argument("--timing", action="store_true", help="print how long the start took")
    p.add_argument("--no-service", action="store_true", help="do not connect to (or start) the nspace service")
    p.set_defaults(fn=cmd_ide)
    a = ap.parse_args(argv)
    if a.config:
        os.environ["NSPACE_CONFIG"] = a.config
    sys.exit(a.fn(a))
