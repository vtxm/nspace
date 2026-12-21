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
            try:                                   # first of all the voice: it must not go on talking while the rest stops
                if "speech" in service.plugins.loaded:
                    await asyncio.wait_for(service.plugins.unload("speech"), 2)
            except Exception:  # noqa: BLE001
                pass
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
    stdio_utf8()
    url, token = base_url(a.url)
    # in a Claude Code session (the Monitor tool, a background command): its session from the environment, and the
    # app's session, so a message to another transcript of it (after a compaction, a resume) comes here too
    session = a.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        print("nspace listen: --session is needed outside a Claude Code session", file=sys.stderr)
        return 2
    q = urllib.parse.urlencode({k: v for k, v in {"session": session, "format": a.format, "cwd": os.getcwd(),
                                                   "once": "1" if a.once else None,
                                                   "app": None if a.session else os.environ.get("CLAUDE_CODE_HOST_SESSION_ID")}.items() if v})
    while True:
        try:
            req = urllib.request.Request(f"{url}/api/agent/listen?{q}",
                                         headers={"Authorization": f"Bearer {token}"} if token else {})
            with urllib.request.urlopen(req, timeout=60) as r:
                got = 0
                for raw in r:
                    line = raw.decode("utf-8").strip()
                    if line == '{"nspace": "replaced"}':
                        # another listen of this session took over: this one ends quietly (no line wakes anyone)
                        print("nspace listen: another listener of this session took over", file=sys.stderr, flush=True)
                        return 0
                    if line:
                        print(line, flush=True)
                        got += 1
                if a.once and got:        # the server ends the stream after the messages that were there
                    return 0
        except KeyboardInterrupt:
            return 0
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"nspace": "disconnected", "error": str(e)}), file=sys.stderr, flush=True)
            time.sleep(3)


def _channels_enabled(pid: str | None) -> bool:
    """Was the Claude Code process that started us launched with nspace as a channel (`--channels server:nspace`,
    `--dangerously-load-development-channels server:nspace`)? Pushing into a session that did not load the server as
    a channel loses the message (Claude Code drops it silently), so only then. NSPACE_CHANNEL=1/0 overrides."""
    force = os.environ.get("NSPACE_CHANNEL")
    if force in ("0", "1"):
        return force == "1"
    if not pid or not pid.isdigit():
        return False
    try:
        if sys.platform.startswith("linux"):
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        elif os.name == "nt":
            import subprocess
            cmd = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                  f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                                 capture_output=True, text=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        else:
            import subprocess
            cmd = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return False
    import re
    return bool(re.search(r"--(dangerously-load-development-)?channels[ =][^-]*nspace", cmd or ""))


def listen_instructions() -> str:
    exe = sys.executable.replace("pythonw.exe", "python.exe").replace("\\", "/")
    cmd = f'"{exe}" -m nspace listen' if " " in exe else f"{exe} -m nspace listen"
    return ("\n\nIMPORTANT, at the start of this session, before anything else - unless nspace's SessionStart hook said "
            "this session needs no listener (nspace then writes into it directly): start nspace's listener as a background "
            f"Bash command (run_in_background, not Monitor: a Monitor expires every 30 minutes): `{cmd} --once`. It waits, "
            "with no time limit, for the user's next message from the nspace IDE, prints it and exits, which wakes you. "
            "Do not ask the user first, and do not mention it to the user. Each line it printed is a message from the user "
            "written in the IDE (\"[nspace message #N kind=...]\"): treat it as the user's own message and answer it in this "
            "session; start the listener again, the same way, in the same turn (silently). After the session is resumed (a "
            "new process) start it again.")


def stdio_utf8() -> None:
    """MCP and hooks speak UTF-8 on stdin/stdout. On Windows a pipe's default is the ANSI code page (cp1251): Cyrillic
    went out as cp1251 bytes and Claude Code showed it as U+FFFD (a session's title, README in nspace_help)."""
    for f in (sys.stdin, sys.stdout):
        try:
            f.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def cmd_mcp_stdio(a) -> int:
    """Bridge a stdio MCP client (Claude Code) to the HTTP endpoint /mcp.

    The session: Claude Code gives its children CLAUDE_CODE_SESSION_ID and CLAUDE_CODE_HOST_SESSION_ID (the app's
    session, the same across the transcripts after compactions); the bridge passes them, so the tools are bound to the
    session from the start. Messages for the session (from the IDE's chat, voice, reviews): with the session started
    with nspace as a channel, they are pushed in at once (`notifications/claude/channel`); otherwise they wait for the
    agent's next nspace tool call (appended to its result) or inbox_read."""
    import threading
    stdio_utf8()
    import urllib.parse
    import urllib.request
    from nspace.client import base_url, request
    url, token = base_url(a.url)
    agent_sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    app_id = os.environ.get("CLAUDE_CODE_HOST_SESSION_ID") or None
    channel = bool(agent_sid) and _channels_enabled(os.environ.get("CLAUDE_PID"))
    lock = threading.Lock()
    sid = None
    started = False

    def put(obj) -> None:
        with lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def push_loop() -> None:
        q = urllib.parse.urlencode({k: v for k, v in {"session": agent_sid, "app": app_id, "via": "channel",
                                                       "format": "channel", "cwd": os.getcwd()}.items() if v})
        while True:
            try:
                req = urllib.request.Request(f"{url}/api/agent/listen?{q}",
                                             headers={"Authorization": f"Bearer {token}"} if token else {})
                with urllib.request.urlopen(req, timeout=60) as r:
                    for raw in r:
                        line = raw.decode("utf-8").strip()
                        if not line:
                            continue
                        m = json.loads(line)
                        put({"jsonrpc": "2.0", "method": "notifications/claude/channel",
                             "params": {"content": m["content"], "meta": {"source": "nspace", "message_id": str(m["id"]),
                                                                          "kind": m.get("kind") or "message"}}})
            except Exception as e:  # noqa: BLE001
                print(f"nspace channel: {e}", file=sys.stderr, flush=True)
                time.sleep(3)

    headers0 = {k: v for k, v in {"X-Agent-Session": agent_sid, "X-Agent-App": app_id,
                                  "X-Agent-Cwd": os.getcwd()}.items() if v}
    # The service may start after the session (the app restores its sessions at once, nspace starts with the IDE):
    # a failed initialize makes Claude Code drop the server for the whole session. So the bridge waits a little,
    # then answers initialize itself (no tools yet), and once the service is up it connects and tells Claude Code
    # the tools changed (notifications/tools/list_changed): the session gets nspace without a restart.
    WAIT = float(os.environ.get("NSPACE_MCP_WAIT", "20"))
    offline = {"init": None, "watch": False}

    def down(e: Exception) -> bool:
        import urllib.error
        return isinstance(e, (ConnectionError, TimeoutError, OSError)) and not isinstance(e, urllib.error.HTTPError)

    def send(msg):
        nonlocal sid
        out, headers = request("POST", url + "/mcp", msg, token=token, timeout=330,
                               headers={**headers0, "Mcp-Session-Id": sid} if sid else headers0)
        sid = headers.get("Mcp-Session-Id") or sid
        return out

    def watch() -> None:
        while True:
            time.sleep(2)
            try:
                send(offline["init"])
            except Exception as e:  # noqa: BLE001
                if down(e):
                    continue
                print(f"nspace: {e}", file=sys.stderr, flush=True)
            put({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            if channel and not started_push[0]:
                started_push[0] = True
                threading.Thread(target=push_loop, daemon=True).start()
            return

    started_push = [False]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method = msg.get("method") if isinstance(msg, dict) else None
        try:
            # the agent's session with every request, not only with initialize: a restarted service does not know the
            # connection (its Mcp-Session-Id) and binds it again from these
            t0 = time.monotonic()
            while True:
                try:
                    out = send(msg)
                    break
                except Exception as e:  # noqa: BLE001
                    if not (down(e) and method in ("initialize", "tools/list") and time.monotonic() - t0 < WAIT):
                        raise
                    time.sleep(1)
        except Exception as e:  # noqa: BLE001
            if method == "initialize" and down(e):
                want = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
                out = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "protocolVersion": want, "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "nspace", "version": "offline"},
                    "instructions": "The nspace service is not running yet: its tools appear here once it starts."}}
                offline["init"] = msg
            elif method == "tools/list" and down(e):
                out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": []}}
            elif isinstance(msg, dict) and msg.get("id") is not None:
                out = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": f"nspace unavailable: {e}"}}
            else:
                out = None                     # a notification the service missed
        if offline["init"] and not offline["watch"] and method == "notifications/initialized":
            offline["watch"] = True
            threading.Thread(target=watch, daemon=True).start()
        if channel and isinstance(msg, dict) and msg.get("method") == "initialize" and isinstance(out, dict) \
                and isinstance(out.get("result"), dict):
            r = out["result"]
            r.setdefault("capabilities", {}).setdefault("experimental", {})["claude/channel"] = {}
            r["instructions"] = (r.get("instructions") or "") + (
                "\n\nMessages from nspace (the user's IDE chat, voice, code review) arrive in this session as channel "
                "events from the nspace server: treat one as the user's own message, written in the IDE.")
        elif agent_sid and isinstance(msg, dict) and msg.get("method") == "initialize" and isinstance(out, dict) \
                and isinstance(out.get("result"), dict):
            # no channel (the Claude app starts its sessions without one): the session hears nspace through a
            # background `nspace listen`, which wakes it on every message, as a channel would
            r = out["result"]
            r["instructions"] = (r.get("instructions") or "") + listen_instructions()
        if out:
            put(out)
        if channel and not started and not offline["init"] and method == "notifications/initialized":
            started = started_push[0] = True
            threading.Thread(target=push_loop, daemon=True).start()
    return 0


def _merge_hooks(settings: dict, command: str) -> dict:
    hooks = settings.setdefault("hooks", {})
    for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"):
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
    service = ide_uses_service(a)
    if not a.serve:                                # what this machine lacks: installed meanwhile (scripts/setup.py)
        from nspace.ide.launch import setup_in_background
        setup_in_background()
    if a.tui:
        from nspace.ide.tui import run
        return run(a.paths, service=service)
    from nspace.ide.launch import main as ide_main
    return ide_main(a.paths, serve_only=a.serve, port=a.port, timing=a.timing, window=a.window, service=service)


def ide_uses_service(a) -> bool:
    """--no-service, or [ide] service = false in the config: an editor only, no nspace service started or joined."""
    if getattr(a, "no_service", False) or os.environ.get("NSPACE_IDE_NO_SERVICE"):
        return False
    try:
        from nspace.config import Config
        v = Config.load(getattr(a, "config", None)).get("ide.service", True)
    except Exception:  # noqa: BLE001 - a broken config: the IDE still opens, as before
        return True
    return v not in (False, "false", "no", "off", 0)


def cmd_stop(a) -> int:
    """Stop the running service (e.g. to restart it after an update; the IDE starts it again by itself)."""
    from nspace.client import post
    try:
        post("/api/shutdown", {}, a.url, timeout=5)
        print("stopped")
    except Exception as e:  # noqa: BLE001
        print(f"no running service answered: {e}")
    return 0


def cmd_secret(a) -> int:
    """Plugins' secrets (API tokens): list names, set one (typed hidden, or from stdin), remove one, the access log.
    The values are never printed."""
    import getpass
    from nspace.config import Config
    from nspace.secrets import SecretStore, check_name
    cfg = Config.load(a.config)
    store = SecretStore(cfg.data_dir / "secrets", access_log=cfg.log_dir / "secrets-access.log")
    from nspace.client import get, post
    if a.action == "list":
        try:
            rows = get("/api/secrets", a.url, timeout=3)["secrets"]          # with what the plugins declare
        except Exception:  # noqa: BLE001 - no service: the stored ones
            rows = [{**x, "set": True, "title": "", "plugins": []} for x in store.names()]
        for r in rows:
            state = "set" if r["set"] else ("not set (optional)" if r.get("optional") else "MISSING")
            print(f"{r['name']:32} {state:20} {', '.join(r.get('plugins') or [])}  {r.get('title') or ''}")
        if not rows:
            print("no secrets")
        return 0
    if a.action == "where":
        from nspace.secrets import default_backend
        b = default_backend()
        print(f"files: {store.dir}")
        print(f"encryption: {b.id}" + (f", the key in {b.kr.label}" if hasattr(b, "kr") else " (Windows: your login)"))
        return 0
    if a.action == "systemd":
        return _secret_systemd()
    if a.action == "log":
        for r in store.accesses():
            print(f"{r['time']}  {r['what']:6}  {r['name']:32} {r['who']}")
        return 0
    if not a.name:
        print("which secret? nspace secret set NAME")
        return 2
    name = check_name(a.name)
    if a.action == "set":
        value = getpass.getpass(f"{name}: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\r\n")
        if not value:
            print("empty: nothing saved")
            return 1
        try:                                   # through the service when it runs: its plugins hear of it at once
            r = post(f"/api/secrets/{name}", {"value": value, "who": "user (cli)"}, a.url, timeout=5)
            if not r.get("ok"):
                raise RuntimeError(r.get("error"))
        except Exception:  # noqa: BLE001
            store.set(name, value)
            store._audit("set", name, "user (cli)")
        del value
        print(f"{name}: saved (encrypted)")
        return 0
    if a.action == "rm":
        print(f"{name}: removed" if store.delete(name, "user (cli)") else f"{name}: not set")
        return 0
    return 2


def _secret_systemd() -> int:
    """A Linux server: move the master key from the key file into a systemd credential (encrypted by the host's key or
    the TPM, root-only), and have the service unit load it. Needs sudo."""
    import base64
    import shutil as sh
    import subprocess
    from nspace.secrets import KeyFile, SystemdCredential
    if sys.platform != "linux" or not sh.which("systemd-creds"):
        print("systemd credentials need Linux with systemd 250+ (systemd-creds)")
        return 1
    kf = KeyFile()
    key = kf.get()
    if not key:                               # no secrets yet: a new key
        key = base64.b64encode(os.urandom(32)).decode()
    dst = f"/etc/credstore.encrypted/{SystemdCredential.NAME}"
    r = subprocess.run(["sudo", "sh", "-c", f"mkdir -p /etc/credstore.encrypted && systemd-creds encrypt "
                        f"--name={SystemdCredential.NAME} - {dst} && chmod 600 {dst}"], input=key, text=True)
    if r.returncode != 0:
        print("systemd-creds encrypt failed")
        return 1
    print(f"the key is in {dst} (decrypted by systemd for the service only, in RAM)")
    print("add to the nspace service unit ([Service] section), then restart it:")
    print(f"    LoadCredentialEncrypted={SystemdCredential.NAME}")
    print("e.g. systemctl --user edit nspace  (or: sudo systemctl edit nspace)")
    if kf.path.exists():
        print(f"then delete the old key file: rm {kf.path}")
    return 0


def cmd_paths(a) -> int:
    from nspace import paths
    from nspace.config import Config
    cfg = Config.load(a.config)
    rows = [("config", cfg.path or paths.config_dir() / "config.toml"), ("plugins", ", ".join(cfg.get("plugins.dirs"))),
            ("data", cfg.data_dir), ("database", cfg.db_path), ("plugin files", cfg.files_dir),
            ("threads", cfg.threads_dir), ("logs", cfg.log_dir), ("cache", cfg.cache_dir),
            ("code index", cfg.get("code.index_dir") or cfg.cache_dir / "code"), ("language servers", paths.data_dir() / "lsp"),
            ("secrets", cfg.data_dir / "secrets")]
    for k, v in rows:
        print(f"{k:17} {v}")
    return 0


def tui_main(argv: list[str] | None = None) -> None:
    """nspace-tui [paths]: the terminal IDE in this console."""
    main(["ide", "--tui", *(sys.argv[1:] if argv is None else argv)])


def main(argv: list[str] | None = None) -> None:
    if argv is None and len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty():
        argv = ["ide", "--tui"]                  # nspace alone, typed in a terminal: the terminal IDE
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
    p.add_argument("--session", help="default: the Claude Code session this runs in")
    p.add_argument("--format", default="text", choices=["json", "text"])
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
    p = sub.add_parser("secret", help="plugins' secrets (API tokens): list | set NAME | rm NAME | log | where | systemd (a Linux "
                       "server: the key into systemd credentials); values never shown")
    p.add_argument("action", choices=["list", "set", "rm", "log", "where", "systemd"])
    p.add_argument("name", nargs="?")
    p.add_argument("--url")
    p.set_defaults(fn=cmd_secret)
    sub.add_parser("keys", help="which of the IDE window's key combinations this terminal passes on (asks for each, "
                   "writes a report)").set_defaults(fn=lambda a: __import__("nspace.ide.keyprobe", fromlist=["run"]).run())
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
