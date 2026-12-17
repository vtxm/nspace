"""`nspace ide [paths]`: open folders as projects and files as tabs.

One instance per user: the first call starts the core and a window; a later call hands its paths to the running
instance over HTTP (standard library only, a few tens of milliseconds) and exits.

The window: pywebview (the system webview: WebView2 on Windows, WebKit on macOS / Linux) when it is installed,
else Edge or Chrome in app mode (no browser chrome, own profile), else the default browser. The core stops by
itself when its window has been closed.

    nspace ide E:\\projects\\nspace           open a project (in a running IDE if there is one)
    nspace ide --serve                       only the core, print the URL (tests, a browser of your choice)
    nspace ide --timing                      print how long the start took
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

T0 = time.perf_counter()
import logging  # noqa: E402

log = logging.getLogger("nspace.ide")
WEB = Path(__file__).with_name("web")
ICON_PNG = WEB / "icon.png"
ICON_ICO = WEB / "icon.ico"
APP_ID = "nspace.ide"           # Windows: the window and the pinned shortcut share it, so they are one taskbar button


def gui_main(argv: list[str] | None = None) -> int:
    """The start from a shortcut or the taskbar (`pythonw -m nspace.ide`, `nspace-ide`): no console window, output
    to the log, a second click brings the running window forward."""
    import argparse
    if sys.stdout is None or sys.stderr is None:          # pythonw: no console
        from nspace import paths
        log_dir = paths.log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        f = open(log_dir / "ide.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    from nspace.winproc import hide_console_windows
    hide_console_windows()
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(prog="nspace-ide")
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--window", default="auto", choices=["auto", "webview", "browser"])
    a = ap.parse_args(argv)
    try:
        return main(a.paths, window=a.window)
    except Exception:  # noqa: BLE001
        logging.exception("nspace ide")
        _error_box("nspace IDE could not start; see the log: " + str(_log_hint()))
        return 1


def _log_hint():
    from nspace import paths
    return paths.log_dir() / "ide.log"


def _error_box(text: str) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, "nspace IDE", 0x10)
            return
        except Exception:  # noqa: BLE001
            pass
    print(text, file=sys.stderr)


def _dir() -> Path:
    from nspace import paths
    return paths.data_dir() / "ide"


def _instance_file() -> Path:
    return _dir() / "instance.json"


def hand_over(paths: list[str]) -> bool:
    """Give the paths to a running instance. True if one answered."""
    f = _instance_file()
    try:
        inst = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    url = f"http://127.0.0.1:{inst['port']}"
    try:
        req = urllib.request.Request(f"{url}/api/ping", headers={"X-Ide-Token": inst["token"]})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            ping = json.loads(r.read())
    except (OSError, ValueError):
        return False
    if not ping.get("windows") and not inst.get("serve") and time.time() - float(inst.get("started", 0)) > 20:
        # running but without a window for a while: stuck (e.g. its window failed to open); replace it
        log.warning("the running IDE (pid %s) has no window: stopping it", inst.get("pid"))
        _kill(int(inst.get("pid") or 0))
        return False
    try:
        body = json.dumps({"paths": [os.path.abspath(p) for p in paths]}).encode()
        req = urllib.request.Request(f"{url}/api/open", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Ide-Token": inst["token"]})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            res = json.loads(r.read())
        return bool(res.get("windows")) or bool(paths) or True
    except OSError:
        return False


def _kill(pid: int) -> None:
    if not pid or pid == os.getpid():
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
        else:
            import signal
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    time.sleep(0.3)


def find_browser() -> str | None:
    cands = ["msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser"]
    for c in cands:
        p = shutil.which(c)
        if p:
            return p
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                p = Path(base) / rel
                if p.exists():
                    return str(p)
    if sys.platform == "darwin":
        for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
            if os.path.exists(p):
                return p
    return None


async def start_core(paths: list[str], port: int = 0, idle_exit: float | None = None, service: bool = True,
                     serve_only: bool = False):
    from nspace.ide.core import IdeCore
    from nspace.ide.server import serve
    core = IdeCore()
    core.restore()
    if paths:
        await core.open_paths(paths)
    token = secrets.token_urlsafe(16)
    server, runner, real_port = await serve(core, port=port, token=token, idle_exit=idle_exit)
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    _instance_file().write_text(json.dumps({"port": real_port, "token": token, "pid": os.getpid(), "started": time.time(),
                                            "serve": serve_only}),
                                encoding="utf-8")
    log.info("core ready on port %s (pid %s)", real_port, os.getpid())
    if service:
        core.connect_service()           # in the background: the window does not wait for it
    return core, server, runner, f"http://127.0.0.1:{real_port}/?token={token}"


async def stop_core(core, runner) -> None:
    try:
        inst = json.loads(_instance_file().read_text(encoding="utf-8"))
        if inst.get("pid") == os.getpid():
            _instance_file().unlink()
    except (OSError, ValueError):
        pass
    await core.close()
    await runner.cleanup()


def main(paths: list[str], serve_only: bool = False, port: int = 0, timing: bool = False, window: str = "auto",
         service: bool = True) -> int:
    if not serve_only and hand_over(paths):
        if timing:
            print(f"handed over to the running IDE in {(time.perf_counter() - T0) * 1000:.0f} ms")
        return 0
    if serve_only:
        return asyncio.run(_serve_forever(paths, port, timing, service))
    webview = None
    if window in ("auto", "webview"):
        try:
            import webview  # type: ignore  # pywebview
        except ImportError:
            if window == "webview":
                print("pywebview is not installed: pip install pywebview", file=sys.stderr)
                return 1
    if webview is not None:
        return _run_webview(webview, paths, port, timing, service)
    return asyncio.run(_run_browser(paths, port, timing, service))


async def _serve_forever(paths, port, timing, service) -> int:
    core, server, runner, url = await start_core(paths, port, service=service, serve_only=True)
    print(url, flush=True)
    if timing:
        print(f"core ready in {(time.perf_counter() - T0) * 1000:.0f} ms", flush=True)
    try:
        await server.stop_event.wait()
    finally:
        await stop_core(core, runner)
    return 0


async def _run_browser(paths, port, timing, service) -> int:
    core, server, runner, url = await start_core(paths, port, idle_exit=8, service=service)
    browser = find_browser()
    if browser:
        from nspace import paths as P
        profile = P.cache_dir() / "ide-window"
        subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                          "--no-default-browser-check", "--window-size=1500,950", "--disable-features=Translate"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import webbrowser
        webbrowser.open(url)
    if timing:
        print(f"core ready, window launched in {(time.perf_counter() - T0) * 1000:.0f} ms", flush=True)
    asyncio.ensure_future(server.watch_idle())
    try:
        await server.stop_event.wait()
    finally:
        await stop_core(core, runner)
    return 0


def _run_webview(webview, paths, port, timing, service) -> int:
    """pywebview needs the main thread for the window; the core runs its event loop in a second thread."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    box: dict = {}

    def core_thread():
        asyncio.set_event_loop(loop)
        box.update(zip(("core", "server", "runner", "url"), loop.run_until_complete(start_core(paths, port, service=service))))
        ready.set()
        loop.run_forever()

    threading.Thread(target=core_thread, daemon=True, name="ide-core").start()
    ready.wait()
    win = webview.create_window("nspace", box["url"], width=1500, height=950, background_color="#1e1f22",
                                text_select=True)

    server = box["server"]

    def dialog(kind, start):
        ft = getattr(webview, "FileDialog", None)          # pywebview 5; older versions have constants
        folder = ft.FOLDER if ft else webview.FOLDER_DIALOG
        opn = ft.OPEN if ft else webview.OPEN_DIALOG
        r = win.create_file_dialog(folder if kind == "folder" else opn, directory=start or "",
                                   allow_multiple=kind != "folder")
        return list(r) if r else None

    def window_cmd(cmd):
        if cmd == "fullscreen":
            win.toggle_fullscreen()
        elif cmd == "minimize":
            win.minimize()
        elif cmd == "close":
            win.destroy()
        return cmd
    server.dialog, server.window_cmd = dialog, window_cmd

    def watchdog():
        time.sleep(12)
        if server.sockets:
            log.info("window connected")
            return
        log.error("the webview window did not open in 12 s: opening a browser window instead")
        server.dialog = server.window_cmd = None
        browser = find_browser()
        url = box["url"]
        if browser:
            from nspace import paths as P
            subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={P.cache_dir() / 'ide-window'}", "--no-first-run",
                              "--no-default-browser-check", "--window-size=1500,950"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            import webbrowser
            webbrowser.open(url)
        server.idle_exit = 20                      # the process ends when that window closes
        server._last_client = time.monotonic()
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(server.watch_idle()))

        def exit_when_done():
            asyncio.run_coroutine_threadsafe(server.stop_event.wait(), loop).result()
            asyncio.run_coroutine_threadsafe(stop_core(box["core"], box["runner"]), loop).result(5)
            os._exit(0)
        threading.Thread(target=exit_when_done, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True, name="ide-watchdog").start()
    log.info("opening the webview window")

    def on_core_event(ev, data):
        if ev == "focus":
            try:
                win.restore()
                win.show()
            except Exception:  # noqa: BLE001
                pass
    box["core"].listen(on_core_event)
    if timing:
        print(f"core ready, opening the window at {(time.perf_counter() - T0) * 1000:.0f} ms", flush=True)
    kw = {"private_mode": False, "storage_path": str(_dir() / "webview")}
    try:                                                    # the window icon (GTK / Qt; Windows takes the shortcut's)
        webview.start(icon=str(ICON_ICO if os.name == "nt" else ICON_PNG), **kw)   # WinForms reads .ico only
    except TypeError:                                       # an older pywebview
        webview.start(**kw)
    asyncio.run_coroutine_threadsafe(stop_core(box["core"], box["runner"]), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    return 0
