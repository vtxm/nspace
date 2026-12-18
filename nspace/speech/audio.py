"""Microphone and speakers (sounddevice). Recording is push-to-talk: start() ... stop() -> audio."""
from __future__ import annotations

import threading
import time


class Recorder:
    def __init__(self, rate: int = 16000, max_seconds: float = 120):
        self.rate = rate
        self.max_seconds = max_seconds
        self._chunks: list = []
        self._stream = None
        self._lock = threading.Lock()
        self.started = 0.0

    @property
    def active(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        import sounddevice as sd
        with self._lock:
            if self._stream is not None:
                return
            self._chunks = []
            self.started = time.time()

            def cb(indata, frames, t, status):
                if time.time() - self.started < self.max_seconds:
                    self._chunks.append(indata[:, 0].copy())
            self._stream = sd.InputStream(samplerate=self.rate, channels=1, dtype="float32", callback=cb)
            self._stream.start()

    def stop(self):
        import numpy as np
        with self._lock:
            if self._stream is None:
                return np.zeros(0, dtype="float32")
            self._stream.stop()
            self._stream.close()
            self._stream = None
            return np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype="float32")


class Player:
    """Plays one utterance at a time; a new one or stop() interrupts the current."""

    def __init__(self):
        self._lock = threading.Lock()
        self.closed = False

    def play(self, audio, rate: int) -> None:
        import sounddevice as sd
        with self._lock:
            if self.closed:                 # the service is stopping: nothing more is said
                return
            sd.stop()
            sd.play(audio, rate)
        sd.wait()

    def stop(self) -> None:
        import sounddevice as sd
        sd.stop()

    def close(self) -> None:
        """For good (the service stops): what is playing stops, and nothing plays after it."""
        with self._lock:
            self.closed = True
        self.stop()
