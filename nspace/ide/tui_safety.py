"""An error in a handler is not the end of the terminal IDE.

Textual ends the whole app on any exception that reaches a message handler, a callback (call_later, call_after_refresh,
a timer, a watcher) or a worker: `App._handle_exception` always exits, and the message loop of the widget that failed
stops for good. In an IDE one missed edge case (a panel built a moment ago, a project switched under a pending call,
a git command failing) threw the user out to the shell. Here such an error is written to tui.log with its traceback
and shown in a notification; the IDE goes on and the widget keeps handling its messages.

The cost: one try around each message's dispatch - nothing while no error happens. The log is written only on an
error, and a notification of the same error at most once in 5 s.

Tests keep the strict behaviour (an error fails the test): `install(strict=True)` or NSPACE_TUI_STRICT=1; pytest
sets it unless a test asks for the safety net itself.
"""
from __future__ import annotations

import datetime
import os
import time
import traceback

from textual.message_pump import MessagePump

_installed = False
_orig = None
_seen: dict[str, float] = {}


def strict() -> bool:
    return bool(os.environ.get("NSPACE_TUI_STRICT")) or ("PYTEST_CURRENT_TEST" in os.environ
                                                         and not os.environ.get("NSPACE_TUI_SAFETY"))


def report(app, error: BaseException, where: str = "") -> None:
    """Into tui.log (the traceback) and a notification (one line); the IDE goes on."""
    try:
        from nspace import paths as npaths
        d = npaths.log_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "tui.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} an error, the IDE goes on{f' ({where})' if where else ''}\n")
            f.write("".join(traceback.format_exception(type(error), error, error.__traceback__)) + "\n")
    except Exception:  # noqa: BLE001 - no log: the notification still tells
        pass
    key = f"{type(error).__name__}: {error}"
    now = time.monotonic()
    if now - _seen.get(key, 0) < 5:
        return
    _seen[key] = now
    if len(_seen) > 200:
        _seen.clear()
    try:
        app.notify(f"{key[:300]}\n(the IDE goes on; details in tui.log)", title="Error", severity="error", timeout=8)
    except Exception:  # noqa: BLE001
        pass


def install() -> None:
    """Every message pump (the app, the screens, the widgets): an error of a handler is reported, the loop goes on."""
    global _installed
    if _installed or strict():
        return
    global _orig
    _installed = True
    orig = _orig = MessagePump._dispatch_message

    async def dispatch(self, message):
        try:
            return await orig(self, message)
        except Exception as e:  # noqa: BLE001 - CancelledError and SystemExit are not Exception: they pass
            try:
                app = self.app
            except Exception:  # noqa: BLE001 - a pump with no app (being torn down): as Textual would
                raise e from None
            report(app, e, f"{type(self).__name__} · {type(message).__name__}")
    MessagePump._dispatch_message = dispatch


def uninstall() -> None:
    """Back to Textual's own (a test of the net)."""
    global _installed
    if _installed and _orig is not None:
        MessagePump._dispatch_message = _orig
    _installed = False


def handle_worker_error(app, error: BaseException) -> bool:
    """A worker that failed (exit_on_error): reported, True; anything else is left to Textual."""
    if strict():
        return False
    from textual.worker import WorkerFailed
    if isinstance(error, WorkerFailed):
        report(app, getattr(error, "error", error), "worker")
        return True
    return False
