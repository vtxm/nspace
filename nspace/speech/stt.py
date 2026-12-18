"""Speech to text. Engines are replaceable: [speech] stt = "faster-whisper" | "vosk" | "module:Class".

An engine: `Engine(config: dict)` with `transcribe(audio: np.ndarray float32 mono 16 kHz) -> (text, lang)`; with
`words=True` an engine that can also gives the time of each word: `(text, lang, [(start s, end s, word), ...])` -
the clicks made while speaking are tied to the words by it.
Default: faster-whisper (CTranslate2, int8 on CPU), multilingual - good Russian and English, mixed speech too.
Model size via [speech] stt_model: tiny / base / small (default) / medium; "small" is the balance for a CPU.
"""
from __future__ import annotations

import importlib
import logging

log = logging.getLogger("nspace.speech.stt")


class FasterWhisper:
    def __init__(self, cfg: dict):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(cfg.get("stt_model", "small"), device=cfg.get("stt_device", "cpu"),
                                  compute_type=cfg.get("stt_compute", "int8"), cpu_threads=int(cfg.get("stt_threads", 0)) or 0)
        self.langs = cfg.get("stt_languages", ["ru", "en"])
        # code words help to keep English terms in Latin script inside Russian speech
        self.prompt = cfg.get("stt_prompt", "Обсуждаем код: commit, merge, pull request, thread, lock, timeout.")

    def transcribe(self, audio, words: bool = False):
        segments, info = self.model.transcribe(audio, beam_size=5, vad_filter=True, initial_prompt=self.prompt,
                                               language=None, word_timestamps=words)
        lang = info.language if info.language in self.langs else self.langs[0]
        if info.language not in self.langs:     # detected something else: force the preferred language
            segments, info = self.model.transcribe(audio, beam_size=5, vad_filter=True, language=lang,
                                                   initial_prompt=self.prompt, word_timestamps=words)
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments).strip()
        if not words:
            return text, lang
        return text, lang, [(float(w.start), float(w.end), w.word.strip()) for s in segments for w in (s.words or []) if w.word.strip()]


class Vosk:
    """Offline Kaldi models (very fast, weaker): stt_model = path to a vosk model folder."""

    def __init__(self, cfg: dict):
        import vosk
        self.vosk = vosk
        self.model = vosk.Model(cfg["stt_model"])
        self.lang = cfg.get("stt_vosk_lang", "ru")

    def transcribe(self, audio):
        import json

        import numpy as np
        rec = self.vosk.KaldiRecognizer(self.model, 16000)
        rec.AcceptWaveform((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        return json.loads(rec.FinalResult()).get("text", ""), self.lang


ENGINES = {"faster-whisper": FasterWhisper, "vosk": Vosk}


def load(cfg: dict):
    name = cfg.get("stt", "faster-whisper")
    if name in ENGINES:
        return ENGINES[name](cfg)
    mod, _, cls = name.partition(":")
    return getattr(importlib.import_module(mod), cls)(cfg)
