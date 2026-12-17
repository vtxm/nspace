"""Install what the local speech service needs and download the default models (CPU only).

    python scripts/setup_speech.py            # install missing packages, download models
    python scripts/setup_speech.py --check    # only report what is missing

torch is expected to be installed already; if it is missing, the CPU build is installed from the PyTorch index.
Models: faster-whisper "small" (multilingual, ~470 MB), Silero v4_ru and v3_en (~40 MB each, via torch.hub).
"""
from __future__ import annotations

import argparse
import importlib.util
import platform
import subprocess
import sys

PACKAGES = [("numpy", "numpy"), ("sounddevice", "sounddevice"), ("soundfile", "soundfile"),
            ("faster_whisper", "faster-whisper"), ("omegaconf", "omegaconf"), ("aiohttp", "aiohttp")]
OPTIONAL = [("cmudict", "cmudict")]   # better transliteration of English words for Russian voices
TORCH_CPU = "https://download.pytorch.org/whl/cpu"


def have(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


def pip(*args: str) -> None:
    cmd = [sys.executable, "-m", "pip", "install", *args]
    print("+", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--whisper", default="small", help="faster-whisper model to download")
    ap.add_argument("--no-models", action="store_true")
    a = ap.parse_args()
    print(f"python {sys.version.split()[0]} on {platform.system()} {platform.machine()}")
    missing = [pkg for mod, pkg in PACKAGES + OPTIONAL if not have(mod)]
    torch_missing = not have("torch")
    print("missing:", ", ".join(missing + (["torch"] if torch_missing else [])) or "nothing")
    if platform.system() == "Linux" and not have("sounddevice"):
        print("note: sounddevice needs PortAudio: sudo apt install libportaudio2")
    if a.check:
        return 1 if missing or torch_missing else 0
    if torch_missing:
        pip("torch", "--index-url", TORCH_CPU)
    if missing:
        pip(*missing)
    if a.no_models:
        return 0
    print("downloading faster-whisper", a.whisper, flush=True)
    from faster_whisper import WhisperModel
    WhisperModel(a.whisper, device="cpu", compute_type="int8")
    import torch
    for lang, speaker in (("ru", "v4_ru"), ("en", "v3_en")):
        print("downloading silero", speaker, flush=True)
        torch.hub.load("snakers4/silero-models", "silero_tts", language=lang, speaker=speaker, trust_repo=True)
    if have("cmudict"):
        import cmudict
        cmudict.dict()
    print("speech is ready: set [speech] enabled = true in the config")
    return 0


if __name__ == "__main__":
    sys.exit(main())
