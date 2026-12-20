"""The voice's sounds in the terminal IDE, the window's own (web/sounds): the microphone on, the recording sent, and
the wait for the agent's answer (every 3 s until it speaks, at most 3 minutes). Played by soundfile + sounddevice
(the speech packages) or ffplay; with neither the IDE stays silent."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

SOUNDS = Path(__file__).parent / "web" / "sounds"


class Cues:
    def __init__(self, app):
        self.app = app
        self.cache: dict = {}
        self.timer = None
        self.lock = threading.Lock()

    def play(self, name: str) -> None:
        f = SOUNDS / f"{name}.ogg"
        if f.is_file():
            threading.Thread(target=self._play, args=(f,), daemon=True, name="cue").start()

    def _play(self, f: Path) -> None:
        try:
            import sounddevice as sd
            import soundfile as sf
            with self.lock:
                if f not in self.cache:
                    self.cache[f] = sf.read(str(f), dtype="float32")
                data, sr = self.cache[f]
            sd.play(data, sr)
            return
        except Exception:  # noqa: BLE001 - no audio packages or device: ffplay, else silent
            pass
        ff = shutil.which("ffplay")
        if ff:
            try:
                subprocess.run([ff, "-nodisp", "-autoexit", "-loglevel", "quiet", str(f)], timeout=10,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:  # noqa: BLE001
                pass

    def wait(self) -> None:
        self.stop()
        t0 = time.monotonic()

        def tick():
            if time.monotonic() - t0 > 180:
                self.stop()
            else:
                self.play("waiting")
        self.timer = self.app.set_interval(3, tick)

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.stop()
            self.timer = None

    def voice(self, was: str | None, now: str, heard: bool, dictation: bool = False) -> None:
        """The window's voiceCues: what the change of the recording's state sounds like (a note said aloud: no
        waiting for an answer)."""
        if was is None:                                  # the first state, at the start: no sound
            return
        if now == "recording" and was != "recording":
            self.stop()
            self.play("mic-on")
        elif now in ("sending", "transcribing") and was == "recording":
            self.play("sent")
            if not dictation:
                self.wait()
        elif now == "idle" and was == "recording":       # cancelled
            self.stop()
        elif now == "idle" and was in ("sending", "transcribing") and not heard:
            self.stop()
