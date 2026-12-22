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
    setup_in_background()
    try:
        return main(a.paths, window=a.window)
    except Exception:  # noqa: BLE001
        logging.exception("nspace ide")
        _error_box("nspace IDE could not start; see the log: " + str(_log_hint()))
        return 1


def setup_in_background() -> None:
    """What this machine lacks (language servers, TLA+ tools, a JDK...) is installed while the IDE runs: scripts/setup.py
    in a process of its own, no window, its output in the log folder's setup.log. Only the missing is installed; with
    everything there it ends at once without the network. Not from an installed package (no scripts/ beside it) and
    not with NSPACE_NO_SETUP set. Not when it finished for this code before (setup.stamp in the data folder, written
    when it ends): a start does not look around the machine again; after an update it runs once more. At a low
    priority, so it does not take the processor from the starting IDE."""
    from pathlib import Path

    from nspace import paths
    script = Path(__file__).resolve().parents[2] / "scripts" / "setup.py"
    if os.environ.get("NSPACE_NO_SETUP") or not script.is_file():
        return
    if setup_done():
        return
    try:
        log_dir = paths.log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        out = open(log_dir / "setup.log", "a", encoding="utf-8")  # noqa: SIM115 - the child keeps it
        py = sys.executable
        if py.lower().endswith("pythonw.exe"):
            py = py[:-len("pythonw.exe")] + "python.exe"
        kw = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt"
              else {"start_new_session": True, "preexec_fn": lambda: os.nice(10)})
        subprocess.Popen([py, str(script), "--quiet"], stdout=out, stderr=out, stdin=subprocess.DEVNULL, **kw)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("nspace.ide").exception("setup")


def setup_stamp():
    from nspace import paths
    return paths.data_dir() / "setup.stamp"


def setup_done() -> bool:
    """The setup finished for this code (scripts/setup.py writes the stamp when it ends): nothing to look at."""
    import json

    from nspace import build_id
    try:
        s = json.loads(setup_stamp().read_text(encoding="utf-8"))
        return s.get("build") == build_id() and bool(s.get("done"))
    except (OSError, ValueError, AttributeError):
        return False


def mark_setup_done() -> None:
    import json
    import time

    from nspace import build_id
    p = setup_stamp()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"build": build_id(), "done": True, "at": time.time()}), encoding="utf-8")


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


def _my_windows() -> list[int]:
    """The visible top-level windows of this process (Windows)."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    out: list[int] = []
    me = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me and u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd) > 0:
            out.append(hwnd)
        return True
    u.EnumWindows(each, 0)
    return out


def bring_to_front() -> bool:
    """The IDE window to the foreground (a file opened with nspace from Explorer while the IDE runs). Windows refuses
    a background process unless the launcher allowed it (hand_over); a tap of Alt is the usual fallback that Windows
    accepts as user input."""
    try:
        import ctypes
        u = ctypes.windll.user32
        for hwnd in _my_windows():
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, 9)                               # SW_RESTORE
            if not u.SetForegroundWindow(hwnd):
                u.keybd_event(0x12, 0, 0, 0)                        # Alt down, up: the foreground lock lets go
                u.keybd_event(0x12, 0, 2, 0)
                u.SetForegroundWindow(hwnd)
            u.BringWindowToTop(hwnd)
            return u.GetForegroundWindow() == hwnd
    except Exception as e:  # noqa: BLE001
        log.info("bring to front: %s", e)
    return False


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
    if os.name == "nt":
        # Windows lets only the foreground process (this one: the user just opened a file with it) bring a window
        # forward; it passes that right on, so the running IDE's window comes up instead of blinking in the taskbar
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)       # ASFW_ANY
        except Exception:  # noqa: BLE001
            pass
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


class WindowState:
    """The window as it was closed: maximized or not, and its normal size and place (kept while maximized, so
    un-maximizing after a start goes back to them). In <data>/ide/window.json; a place off every screen (a monitor
    unplugged since) is dropped, the window then opens where the system puts it."""

    DEFAULT = {"width": 1500, "height": 950, "x": None, "y": None, "maximized": False}

    def __init__(self, path: Path):
        self.path = path
        self.st = dict(self.DEFAULT)
        try:
            got = json.loads(path.read_text(encoding="utf-8"))
            self.st.update({k: got[k] for k in self.DEFAULT if k in got})
        except (OSError, ValueError):
            pass
        self.minimized = False
        self.changes: list = []             # (when, key, the value before): what maximizing moved just before saying so

    def window_args(self, screens=()) -> dict:
        st = self.st
        w, h = max(400, int(st["width"] or 1500)), max(300, int(st["height"] or 950))
        x, y = st["x"], st["y"]
        if x is not None and y is not None and screens:
            # at least a corner of the title bar on some screen
            on = any(sc.x <= x + 40 < sc.x + sc.width and sc.y <= y + 10 < sc.y + sc.height for sc in screens)
            if not on:
                x = y = None
        return {"width": w, "height": h, "x": x, "y": y, "maximized": bool(st["maximized"])}

    def maximized(self) -> None:
        # Windows moves the window to (-8, -8) and sizes it to the screen first, then says it is maximized: undo that
        now = time.monotonic()
        for t, k, v in reversed(self.changes):
            if now - t < 0.6:
                self.st[k] = v
        self.changes.clear()
        self.minimized = False
        self.st["maximized"] = True
        self.save()

    def restored(self) -> None:
        if self.minimized:                  # back from the taskbar: as it was before (maximized or not)
            self.minimized = False
            return
        self.st["maximized"] = False
        self.save()

    def minimized_(self) -> None:
        self.minimized = True

    def resized(self, width, height) -> None:
        if not (self.st["maximized"] or self.minimized) and width and height:
            self._set("width", int(width))
            self._set("height", int(height))

    def moved(self, x, y) -> None:
        if not (self.st["maximized"] or self.minimized) and x is not None and x > -10000:
            self._set("x", int(x))
            self._set("y", int(y))

    def _set(self, k, v) -> None:
        if self.st[k] != v:
            self.changes.append((time.monotonic(), k, self.st[k]))
            del self.changes[:-20]
            self.st[k] = v

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.st), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.info("window state not saved: %s", e)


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
    state = WindowState(_dir() / "window.json")
    try:
        screens = list(webview.screens or [])
    except Exception:  # noqa: BLE001
        screens = []
    win = webview.create_window("nspace", box["url"], background_color="#1e1f22", text_select=True,
                                **state.window_args(screens))
    win.events.maximized += state.maximized
    win.events.restored += state.restored
    win.events.minimized += state.minimized_
    win.events.resized += state.resized
    win.events.moved += state.moved
    win.events.closing += state.save
    if state.st["maximized"]:
        # Windows gives the first window of a process the show state its starter asked for: started from a console
        # (nspace ide in a terminal) that is "normal", and the window came up small. Maximize it once it is shown.
        def shown():
            try:
                win.maximize()
            except Exception as e:  # noqa: BLE001
                log.info("maximize: %s", e)
        win.events.shown += shown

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

    # minimized or not, as the window last said: restore() of a maximized window makes it a small one ("опять
    # сворачивается в маленькое окошко" on opening a file with nspace) - only a minimized one is restored
    shown = {"minimized": False}
    try:
        win.events.minimized += lambda *a: shown.update(minimized=True)
        win.events.restored += lambda *a: shown.update(minimized=False)
        win.events.maximized += lambda *a: shown.update(minimized=False)
    except Exception:  # noqa: BLE001 - an older pywebview: no events
        pass

    def on_core_event(ev, data):
        if ev == "focus":
            if os.name == "nt":
                try:
                    win.show()                              # Show + Activate: its size and state stay
                except Exception:  # noqa: BLE001
                    pass
                bring_to_front()                            # SW_RESTORE only when iconic: a maximized one stays so
                return
            try:
                if shown["minimized"]:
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
