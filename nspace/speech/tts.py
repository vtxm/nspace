"""Text to speech. Engines are replaceable per language: [speech] tts_ru / tts_en = "silero" | "system" | "module:Class".

An engine: `Engine(config: dict, lang: str)` with `latin: bool` (can it read Latin letters?) and
`synth(text) -> (np.ndarray float32 mono, sample_rate)`.

Silero (torch, CPU, fast): Russian v4_ru (speakers aidar, baya, kseniya, xenia, eugene), English v3_en (en_0..en_117).
Silero's Russian models do not read Latin: Russian text with English words is transliterated first
(translit.speakable: CMUdict + IT lexicon, stress marks Silero understands).
"system": the OS voices through pyttsx3 (no torch; quality depends on the OS).
"""
from __future__ import annotations

import importlib
import logging
import re

log = logging.getLogger("nspace.speech.tts")
CYR = re.compile(r"[А-Яа-яЁё]")
LAT = re.compile(r"[A-Za-z]")


def detect_lang(text: str) -> str:
    c, l = len(CYR.findall(text)), len(LAT.findall(text))
    return "ru" if c >= l * 0.5 and c > 0 else "en"


def clean_for_speech(text: str) -> str:
    """Agents sometimes answer with markdown anyway: strip what a voice must not read."""
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"^\s*(#+|[-*•]|\d+\.)\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~#>|]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class Silero:
    MODELS = {"ru": ("v4_ru", "kseniya"), "en": ("v3_en", "en_0")}

    def __init__(self, cfg: dict, lang: str):
        import torch
        torch.set_num_threads(int(cfg.get("tts_threads", 4)))
        self.torch = torch
        model_id, speaker = self.MODELS[lang]
        self.speaker = cfg.get(f"silero_{lang}_speaker", speaker)
        self.rate = int(cfg.get("tts_rate", 48000))
        self.model, _ = torch.hub.load("snakers4/silero-models", "silero_tts", language=lang,
                                       speaker=cfg.get(f"silero_{lang}_model", model_id), trust_repo=True)
        self.latin = lang == "en"
        self.lang = lang

    def synth(self, text: str):
        import numpy as np
        out = []
        for chunk in _chunks(text, 800):
            with self.torch.no_grad():
                a = self.model.apply_tts(text=chunk, speaker=self.speaker, sample_rate=self.rate,
                                         put_accent=True, put_yo=True) if self.lang == "ru" else \
                    self.model.apply_tts(text=chunk, speaker=self.speaker, sample_rate=self.rate)
            out.append(a.numpy().astype(np.float32))
            out.append(np.zeros(int(self.rate * 0.15), dtype=np.float32))
        return (np.concatenate(out) if out else np.zeros(1, dtype=np.float32)), self.rate


class System:
    """OS voices via pyttsx3, rendered to a temporary WAV."""

    def __init__(self, cfg: dict, lang: str):
        import pyttsx3
        self.engine = pyttsx3.init()
        self.latin = True
        for v in self.engine.getProperty("voices"):
            if lang in " ".join(str(x) for x in (v.languages or [])).lower() or lang in (v.id or "").lower():
                self.engine.setProperty("voice", v.id)
                break

    def synth(self, text: str):
        import os
        import tempfile

        import soundfile as sf
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            self.engine.save_to_file(text, path)
            self.engine.runAndWait()
            a, sr = sf.read(path, dtype="float32")
            return (a if a.ndim == 1 else a.mean(axis=1)), sr
        finally:
            os.unlink(path)


ENGINES = {"silero": Silero, "system": System}


def _chunks(text: str, limit: int):
    parts = re.split(r"(?<=[.!?…])\s+", text)
    cur = ""
    for p in parts:
        if len(cur) + len(p) + 1 > limit and cur:
            yield cur
            cur = ""
        while len(p) > limit:
            yield p[:limit]
            p = p[limit:]
        cur = (cur + " " + p).strip()
    if cur:
        yield cur


class Voice:
    """Picks the engine by the text's language and transliterates for engines without Latin."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.engines: dict = {}

    def engine(self, lang: str):
        if lang not in self.engines:
            name = self.cfg.get(f"tts_{lang}", "silero")
            if name in ENGINES:
                self.engines[lang] = ENGINES[name](self.cfg, lang)
            else:
                mod, _, cls = name.partition(":")
                self.engines[lang] = getattr(importlib.import_module(mod), cls)(self.cfg, lang)
        return self.engines[lang]

    def prepare(self, text: str, lang: str | None = None) -> tuple[str, str, bool]:
        text = clean_for_speech(text)
        lang = lang or detect_lang(text)
        eng = self.engine(lang)
        translit = not eng.latin and bool(LAT.search(text)) or (not eng.latin and bool(re.search(r"\d", text)))
        if translit:
            from nspace.speech.translit import speakable
            text = speakable(text)
        return text, lang, translit

    def synth(self, text: str, lang: str | None = None):
        t, lang, _ = self.prepare(text, lang)
        return self.engine(lang).synth(t)
