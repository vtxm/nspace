#!/usr/bin/env python3
"""
Voice-over for execviz scenarios with Silero TTS, on CPU, fully offline after the first model download.

First an intro: one short phrase per top-level actor (src/dsl.js introOf: scenario.intro, else the actor's part of
`initial`, else a phrase from its type and contents; needs Node.js), written as audio/<ID>/intro-NN.ogg.
Then for every step it reads the step `text` itself (the same words as on screen), writes audio/<ID>/step-NN.ogg (Opus) and
audio/<ID>/voice.js. index.html picks voice.js up by itself: each step then lasts as long as its
audio plus a pause, and the audio plays in sync with the animation.

Setup (once, Windows, from the viewer folder):
    py -m venv .venv
    .venv\\Scripts\\activate
    pip install torch --index-url https://download.pytorch.org/whl/cpu
    pip install silero numpy omegaconf cmudict soundfile

Run:
    python tools\\voice.py BUG-1                       # speaker and effect from voice.ini (kseniya, no effect)
    python tools\\voice.py BUG-1 --speaker eugene --effect ghost
    python tools\\voice.py --all                          # every scenario
    python tools\\voice.py BUG-1 --listen 3            # only step 3, to try voices quickly
    python tools\\voice.py BUG-1 --print              # just show what will be read (English -> Cyrillic)
    python tools\\voice.py BUG-1 --rescan             # own recordings: audio/BUG-1/step-NN.ogg|mp3|wav -> voice.js

Second engine, Kokoro-82M (24 kHz; pip install kokoro ruaccent phonemizer):
    python tools\\voice.py BUG-1 --engine kokoro --voice sveta --variant kokoro   # -> audio/BUG-1.kokoro/, play with ?voice=kokoro
    python tools\\voice.py --list-voices

Speakers of the Russian Silero models: aidar, eugene (male), baya, kseniya, xenia (female).
Effects (post-processing here, Silero itself has no character voices): none, undead (low doubled voice, no echo), crypt (the same with a crypt echo), ghost, robot.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from translit import speakable  # noqa: E402  (deterministic English -> Russian-accent Cyrillic)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# the scenarios and their voice-over: EXECVIZ_DATA (nspace: the user's data folder), else next to the player
DATA = os.path.abspath(os.environ.get('EXECVIZ_DATA') or ROOT)
SPEAKERS = ['aidar', 'eugene', 'baya', 'kseniya', 'xenia']
EFFECTS = ['none', 'undead', 'crypt', 'ghost', 'robot']


# ---------------------------------------------------------------- scenarios
def load_config():
    """voice.ini next to index.html: speaker, effect, model, rate. Missing file or keys fall back to the defaults."""
    import configparser
    cfg = {'engine': 'silero', 'speaker': 'kseniya', 'voice': 'sveta', 'effect': 'none', 'model': 'v4_ru', 'rate': 48000,
           'format': 'opus', 'translit': 'yes'}
    cp = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    cp.read(os.path.join(ROOT, 'voice.ini'), encoding='utf-8')
    if cp.has_section('voice'):
        for k in cfg:
            if cp.has_option('voice', k):
                cfg[k] = int(cp.get('voice', k)) if k == 'rate' else cp.get('voice', k).strip()
    if cfg['speaker'] not in SPEAKERS:
        raise SystemExit(f"voice.ini: unknown speaker {cfg['speaker']!r} (one of {', '.join(SPEAKERS)})")
    if cfg['engine'] not in ('silero', 'kokoro'):
        raise SystemExit(f"voice.ini: engine must be silero or kokoro, not {cfg['engine']!r}")
    if cfg['voice'] not in KOKORO_ALL:
        raise SystemExit(f"voice.ini: unknown kokoro voice {cfg['voice']!r} (python tools/voice.py --list-voices)")
    if cfg['effect'] not in EFFECTS:
        raise SystemExit(f"voice.ini: unknown effect {cfg['effect']!r} (one of {', '.join(EFFECTS)})")
    if cfg['translit'].lower() not in ('yes', 'no', 'true', 'false', '1', '0', 'on', 'off'):
        raise SystemExit(f"voice.ini: translit must be yes or no, not {cfg['translit']!r}")
    cfg['translit'] = cfg['translit'].lower() in ('yes', 'true', '1', 'on')
    if cfg['format'] not in ('opus', 'wav'):
        raise SystemExit(f"voice.ini: format must be opus or wav, not {cfg['format']!r}")
    return cfg


def load_scenarios():
    out = {}
    for f in sorted(glob.glob(os.path.join(DATA, 'scenarios', '*.json'))):
        with open(f, encoding='utf-8') as fh:
            sc = json.load(fh)
        out[sc.get('id') or os.path.splitext(os.path.basename(f))[0]] = sc
    return out


TRANSLIT = True   # off (--no-translit, or translit = no in voice.ini): English words go to Silero as written


def narration(step, pronounce=None):
    """What the voice reads: exactly the step `text`, with every English word, letter and digit turned into
    Russian-accent Cyrillic by tools/translit.py (no LLM, same input -> same output). The scenario's
    `pronounce` map can fix single words: {"queue": "кью"}."""
    text = (step.get('text') or '').strip()
    for word, say in sorted((pronounce or {}).items(), key=lambda kv: -len(kv[0])):
        text = re.sub(r'(?<![A-Za-z0-9])' + re.escape(word) + r'(?![A-Za-z0-9])', say, text, flags=re.IGNORECASE)
    return speakable(text) if TRANSLIT else text


def split_sentences(text, limit=700):
    """Silero takes up to ~1000 characters per call; split on sentence ends and keep chunks short."""
    parts = [p.strip() for p in re.split(r'(?<=[.!?…])\s+', text) if p.strip()]
    chunks, cur = [], ''
    for p in parts:
        if cur and len(cur) + 1 + len(p) > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = (cur + ' ' + p).strip()
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- TTS
class Silero:
    def __init__(self, model_id, threads):
        import torch
        torch.set_num_threads(threads)
        self.torch = torch
        try:
            from silero import silero_tts  # pip install silero
            self.model, _ = silero_tts(language='ru', speaker=model_id)
        except ImportError:
            self.model, _ = torch.hub.load(repo_or_dir='snakers4/silero-models', model='silero_tts',
                                           language='ru', speaker=model_id, trust_repo=True)
        self.model.to(torch.device('cpu'))

    def say(self, text, speaker, sr):
        with self.torch.no_grad():
            audio = self.model.apply_tts(text=text, speaker=speaker, sample_rate=sr, put_accent=True, put_yo=True)
        return audio.numpy().astype(np.float32)


KOKORO_RU_REPO = 'zaakirio/kokoro-ru'      # Russian fine-tune of Kokoro-82M (OpenRAIL weights, Apache-2.0 code)
KOKORO_RU = {'sveta': 'kokoro-ru-v2-base.pth', 'masha': 'kokoro-ru-v2-base.pth', 'dima': 'kokoro-ru-v2-dima.pth'}
# hexgrad/Kokoro-82M v1.0 (Apache-2.0); the first letter is the language, the second the gender (f/m)
KOKORO_VOICES = {
    'a': ('American English', 'af_alloy af_aoede af_bella af_heart af_jessica af_kore af_nicole af_nova af_river af_sarah af_sky '
                              'am_adam am_echo am_eric am_fenrir am_liam am_michael am_onyx am_puck am_santa'),
    'b': ('British English', 'bf_alice bf_emma bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis'),
    'e': ('Spanish', 'ef_dora em_alex em_santa'),
    'f': ('French', 'ff_siwis'),
    'h': ('Hindi', 'hf_alpha hf_beta hm_omega hm_psi'),
    'i': ('Italian', 'if_sara im_nicola'),
    'j': ('Japanese', 'jf_alpha jf_gongitsune jf_nezumi jf_tebukuro jm_kumo'),
    'p': ('Brazilian Portuguese', 'pf_dora pm_alex pm_santa'),
    'z': ('Mandarin Chinese', 'zf_xiaobei zf_xiaoni zf_xiaoxiao zf_xiaoyi zm_yunjian zm_yunxi zm_yunxia zm_yunyang'),
}
KOKORO_ALL = list(KOKORO_RU) + [v for _, vs in KOKORO_VOICES.values() for v in vs.split()]


def list_voices():
    print('silero (Russian, model v4_ru): ' + ', '.join(SPEAKERS))
    print(f'kokoro, Russian ({KOKORO_RU_REPO}): sveta (f), masha (f), dima (m)')
    for _, (lang, vs) in KOKORO_VOICES.items():
        print(f'kokoro, {lang} (hexgrad/Kokoro-82M): {vs.replace(" ", ", ")}')


_CYR_WORD = re.compile(r'[А-Яа-яЁё+]+')


class _TypeIdsTokenizer:
    """Adds zero token_type_ids when the tokenizer leaves them out (the ONNX models of RUAccent need them).
    kokoro-ru's own shim stores the tokenizer as `_tokenizer`, which hides the Rust tokenizer RUAccent reads
    (`tokenizer._tokenizer.model`): AttributeError. This one keeps it under another name and passes the rest through."""

    def __init__(self, tok):
        self.__dict__['_inner'] = tok

    def __call__(self, *a, **k):
        enc = self._inner(*a, **k)
        if 'token_type_ids' not in enc:
            enc['token_type_ids'] = np.zeros_like(enc['input_ids'])
        return enc

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __setattr__(self, name, value):
        setattr(self._inner, name, value)


def fix_ruaccent_tokenizers(accent):
    for attr in ('accent_model', 'omograph_model', 'stress_usage_predictor'):
        model = getattr(accent, attr, None)
        tok = getattr(model, 'tokenizer', None)
        if tok is None or isinstance(tok, _TypeIdsTokenizer):
            continue
        # a wrapper like kokoro-ru's (the real tokenizer under _tokenizer, not a Rust one): take the tokenizer out of it
        inner = getattr(tok, '__dict__', {}).get('_tokenizer')
        if inner is not None and hasattr(inner, 'convert_ids_to_tokens'):
            tok = inner
        session = getattr(model, 'session', None)
        wants = session is not None and 'token_type_ids' in {i.name for i in session.get_inputs()}
        model.tokenizer = _TypeIdsTokenizer(tok) if wants else tok


class Kokoro:
    """Kokoro-82M (24 kHz). Russian voices come from the kokoro-ru fine-tune with its own G2P (RUAccent stress +
    espeak-ng); the other voices go through the stock kokoro pipeline. pip install kokoro ruaccent phonemizer."""
    rate = 24000

    def __init__(self, voice, threads):
        import torch
        torch.set_num_threads(threads)
        self.torch, self.voice = torch, voice
        if voice in KOKORO_RU:
            from huggingface_hub import snapshot_download
            from kokoro import KModel
            d = snapshot_download(KOKORO_RU_REPO, allow_patterns=['*.py', '*.json', 'espeak-data/**', KOKORO_RU[voice], f'voices/{voice}.pt'])
            sys.path.insert(0, d)
            from ru_g2p import RuG2P
            self.g2p = RuG2P()
            fix_ruaccent_tokenizers(self.g2p._accent)
            self.model = KModel(repo_id=KOKORO_RU_REPO, model=os.path.join(d, KOKORO_RU[voice])).eval()
            self.pack = torch.load(os.path.join(d, 'voices', f'{voice}.pt'), map_location='cpu', weights_only=False)
            self.vocab = self.g2p.vocab
        else:
            from kokoro import KPipeline
            self.pipe = KPipeline(lang_code=voice[0], repo_id='hexgrad/Kokoro-82M')

    def phonemes(self, text):
        """Russian text -> IPA. Words that already carry a '+' (tools/translit.py marks the stress of English words
        it spells in Cyrillic) keep that stress; the rest get theirs from RUAccent."""
        marked = [w for w in _CYR_WORD.findall(text)]
        if not any('+' in w for w in marked):
            return self.g2p.phonemize(text)
        acc = self.g2p._accent.process_all(text.replace('+', ''))
        it = iter(marked)

        def keep(m):
            orig = next(it, None)
            if orig and '+' in orig and orig.replace('+', '').lower() == m.group(0).replace('+', '').lower():
                return orig
            return m.group(0)
        return self.g2p.phonemize_accented(_CYR_WORD.sub(keep, acc))

    def say(self, text, speaker, sr):
        if self.voice not in KOKORO_RU:
            parts = [r.audio.numpy() for r in self.pipe(text, voice=self.voice) if r.audio is not None]
            return np.concatenate(parts).astype(np.float32) if parts else np.zeros(sr // 4, dtype=np.float32)
        out = []
        for piece in re.split(r'(?<=[,;:—])\s+', text) if len(text) > 180 else [text]:  # 510 phonemes at most per call
            ipa, oov = self.phonemes(piece)
            ipa = ''.join(c for c in ipa if c in self.vocab or c == ' ')[:500]
            if oov:
                print(f'    note: dropped symbols {"".join(sorted(oov))!r} in {piece[:50]!r}', file=sys.stderr)
            if not ipa.strip():
                continue
            with self.torch.no_grad():
                if out:
                    out.append(np.zeros(int(sr * 0.1), dtype=np.float32))
                out.append(self.model(ipa, self.pack[len(ipa) - 1], 1.0, return_output=True).audio.cpu().numpy())
        return np.concatenate(out).astype(np.float32) if out else np.zeros(sr // 4, dtype=np.float32)


class DryTone:
    """Stand-in without torch, for testing the pipeline: a hum ~ as long as speech would be."""
    def say(self, text, speaker, sr):
        dur = 0.075 * len(text) + 0.2
        t = np.arange(int(dur * sr)) / sr
        env = 0.5 + 0.5 * np.sin(2 * np.pi * 3.5 * t) ** 2
        return (0.3 * env * np.sin(2 * np.pi * 140 * t)).astype(np.float32)


# ---------------------------------------------------------------- effects
def resample(x, factor):
    """factor < 1: lower and slower (tape-style), > 1: higher and faster."""
    n = int(len(x) / factor)
    return np.interp(np.arange(n) * factor, np.arange(len(x)), x).astype(np.float32)


def taps(x, sr, delays_ms, gains):
    y = np.copy(x)
    for d, g in zip(delays_ms, gains):
        k = int(sr * d / 1000)
        y[k:] += g * x[:len(x) - k] if k < len(x) else 0
    return y


def pad(x, sr, sec):
    return np.concatenate([x, np.zeros(int(sr * sec), dtype=np.float32)])


def effect(x, sr, name):
    if name == 'none':
        return x
    t = lambda n: np.arange(n) / sr
    if name == 'undead':
        # the first-run sound (low, slow, doubled by an even lower voice, metallic shimmer) without the
        # long echo: only very short reflections that thicken the voice instead of repeating it
        v = resample(x, 0.86)
        under = resample(x, 0.74)[:len(v)]
        under = np.pad(under, (0, len(v) - len(under)))
        v = v + 0.45 * under
        v = v * (0.78 + 0.22 * np.sin(2 * np.pi * 37 * t(len(v))))
        return taps(v, sr, [9, 17], [0.22, 0.12])
    if name == 'crypt':
        # the heavy version: lower, doubled voice, ring-mod shimmer and a crypt echo
        v = resample(x, 0.86)
        under = resample(x, 0.74)[:len(v)]
        under = np.pad(under, (0, len(v) - len(under)))
        v = v + 0.45 * under
        v = v * (0.78 + 0.22 * np.sin(2 * np.pi * 37 * t(len(v))))        # ring-mod shimmer
        v = pad(v, sr, 0.45)
        return taps(v, sr, [23, 41, 67, 97, 149, 211], [0.32, 0.26, 0.2, 0.15, 0.1, 0.07])
    if name == 'ghost':
        v = resample(x, 0.95)
        up = resample(x, 1.04)
        v[:len(up)] += 0.3 * up[:len(v)]
        v = v * (0.85 + 0.15 * np.sin(2 * np.pi * 5.5 * t(len(v))))       # slow wobble
        v = pad(v, sr, 0.9)
        return taps(v, sr, [53, 89, 131, 193, 277, 389, 521], [0.45, 0.38, 0.31, 0.25, 0.2, 0.15, 0.1])
    if name == 'robot':
        v = x * np.sin(2 * np.pi * 62 * t(len(x)))
        return pad(0.6 * v + 0.4 * x, sr, 0.1)
    raise ValueError(name)


def normalize(x, peak=0.89):
    m = float(np.max(np.abs(x))) if len(x) else 0
    return x * (peak / m) if m > 0 else x


def write_wav(path, x, sr):
    pcm = (np.clip(x, -1, 1) * 32767).astype('<i2')
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def write_opus(path, x, sr):
    """Opus in .ogg (about 12x smaller than WAV); needs `pip install soundfile` (libsndfile 1.2+, in its wheels)."""
    import soundfile as sf
    if sr not in (8000, 12000, 16000, 24000, 48000):
        raise ValueError(f'Opus needs 8/12/16/24/48 kHz, not {sr}')
    sf.write(path, np.clip(x, -1, 1).astype(np.float32), sr, format='OGG', subtype='OPUS')


def audio_format(want):
    """'opus' when soundfile can write it, else 'wav' (with a note on stderr)."""
    if want != 'opus':
        return 'wav'
    try:
        import soundfile as sf
        if 'OPUS' in sf.available_subtypes('OGG'):
            return 'opus'
        print('  note: this libsndfile has no Opus; writing WAV (pip install -U soundfile)', file=sys.stderr)
    except ImportError:
        print('  note: soundfile is not installed; writing WAV (pip install soundfile for 12x smaller .ogg)', file=sys.stderr)
    return 'wav'


AUDIO_EXT = ('ogg', 'opus', 'mp3', 'wav', 'm4a', 'webm', 'flac')


def duration(path):
    """Seconds of an audio file: WAV with the standard library, the rest with soundfile (libsndfile 1.1+ reads mp3)."""
    if path.lower().endswith('.wav'):
        with wave.open(path) as w:
            return w.getnframes() / w.getframerate()
    import soundfile as sf
    return sf.info(path).duration


def rescan(sc):
    """Recordings made elsewhere (another voice, a bot, a microphone): put intro-01.ogg|mp3|wav..., step-01.ogg|mp3|wav...
    into audio/<ID>/ and this writes voice.js with their real durations, so each part lasts as long as its file."""
    sid = sc['id']
    out_dir = os.path.join(DATA, 'audio', sid)

    def pick(stem, src, label, extra=None):
        found = [f'{stem}.{e}' for e in AUDIO_EXT if os.path.exists(os.path.join(out_dir, f'{stem}.{e}'))]
        item = dict(extra or {}, file='', dur=0, text='', src=src)
        if not found:
            return item, False
        found.sort(key=lambda f: os.path.getmtime(os.path.join(out_dir, f)), reverse=True)
        name = found[0]                              # the newest file wins: the old .ogg can stay next to your .mp3
        dur = duration(os.path.join(out_dir, name))
        print(f'  {label}: {dur:5.1f}s  {name}' + (f'   (also {", ".join(found[1:])}: ignored)' if len(found) > 1 else ''))
        item.update(file=f'audio/{sid}/{name}', dur=round(dur, 3), text='(own recording)')
        return item, True

    intro, steps, missing = [], [], []
    for i, it in enumerate(intro_items(sc), 1):
        item, ok = pick(f'intro-{i:02d}', it['text'], f'intro {i}', {'id': it['id']})
        intro.append(item)
        if not ok:
            missing.append(f'intro {i}')
    for i, step in enumerate(sc['steps'], 1):
        item, ok = pick(f'step-{i:02d}', step.get('text', ''), f'step {i}')
        steps.append(item)
        if not ok:
            missing.append(f'step {i}')
    if missing:
        print(f'  no file for {", ".join(missing)}: those stay silent')
    meta = {'id': sid, 'speaker': 'own recording', 'effect': 'none', 'model': '', 'rate': 0, 'intro': intro, 'steps': steps}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, 'voice.js'), 'w', encoding='utf-8') as fh:
        fh.write('// Generated by tools/voice.py --rescan. Do not edit.\n'
                 f'(window.EXECVIZ_VOICE = window.EXECVIZ_VOICE || {{}})[{json.dumps(sid)}] = '
                 + json.dumps(meta, ensure_ascii=False, indent=1) + ';\n')
    print(f'  -> audio/{sid}/voice.js ({sum(s["dur"] for s in steps + intro):.0f}s in total)')


# ---------------------------------------------------------------- main
def intro_items(sc):
    """The intro (one phrase per top-level actor) exactly as the viewer builds it: src/dsl.js introOf, run by Node."""
    import subprocess
    code = ('let r="";process.stdin.on("data",d=>r+=d).on("end",()=>{const d=require("./src/dsl.js");'
            'process.stdout.write(JSON.stringify(d.introOf(JSON.parse(r))))})')
    try:
        p = subprocess.run(['node', '-e', code], input=json.dumps(sc, ensure_ascii=False), capture_output=True,
                           text=True, encoding='utf-8', cwd=ROOT,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))  # nspace: no console window
        if p.returncode == 0:
            return json.loads(p.stdout)
        print('  note: no intro (node failed: ' + p.stderr.strip()[:200] + ')', file=sys.stderr)
    except (OSError, ValueError) as e:
        print(f'  note: no intro (Node.js is needed for it: {e})', file=sys.stderr)
    return []


def synth(tts, text, args):
    parts = []
    for chunk in split_sentences(text):
        parts.append(tts.say(chunk, args.speaker, args.rate))
        parts.append(np.zeros(int(args.rate * 0.18), dtype=np.float32))
    x = np.concatenate(parts) if parts else np.zeros(args.rate // 2, dtype=np.float32)
    x = normalize(effect(x, args.rate, args.effect))
    return np.concatenate([np.zeros(int(args.rate * 0.12), dtype=np.float32), x])  # lead-in: players may clip the first ms


def runs_of_scenario(sc):
    """The runs of a scenario with alternatives: 'baseline' and the alternatives' ids (a diff's old form: now / after)."""
    alts = sc.get('alternatives')
    if isinstance(alts, list) and alts:
        return ['baseline'] + [a.get('id') for a in alts if isinstance(a, dict) and a.get('id')]
    if sc.get('kind') == 'diff' or isinstance(sc.get('runs'), dict):
        return ['baseline', 'after']
    return None


def voice_items(sc):
    """(stem, step) for every recording, and the runs each one plays in.
    With alternatives: one list of steps; a step common to all runs is step-NN, a variant <run>-NN (NN: its row; a run
    without its own variant plays the baseline's). The narration's phrases: narr-NN-intro / narr-NN-outro."""
    runs = runs_of_scenario(sc)
    items = []
    runs_of = {}   # stem -> the runs it plays in ('narration' for a phrase)
    for i, row in enumerate(sc['steps'], 1):
        keys = (runs or []) + ['now']
        split = runs and isinstance(row, dict) and not isinstance(row.get('ops'), list) and any(k in row for k in keys)
        if not split:
            items.append((f'step-{i:02d}', row)); runs_of[f'step-{i:02d}'] = tuple(runs or ())
            continue
        base = row.get('baseline', row.get('now'))
        val = {r: (base if r == 'baseline' else row.get(r, base) if r in row else base) for r in runs}
        groups = {}   # one recording per distinct variant
        for r in runs:
            v = val[r]
            if v is None:
                continue
            k = json.dumps(v, sort_keys=True, ensure_ascii=False)
            groups.setdefault(k, []).append(r)
        if len(groups) == 1 and len(next(iter(groups.values()))) == len(runs):
            items.append((f'step-{i:02d}', base)); runs_of[f'step-{i:02d}'] = tuple(runs)
            continue
        for rs in groups.values():
            stem = f'{rs[0]}-{i:02d}'
            items.append((stem, val[rs[0]])); runs_of[stem] = tuple(rs)
    narr = sc.get('narration')
    blocks = narr if isinstance(narr, list) else (narr or {}).get('blocks') if isinstance(narr, dict) else None
    for i, b in enumerate(blocks or [], 1):
        for part in ('intro', 'outro'):
            if isinstance(b, dict) and isinstance(b.get(part), str) and b[part].strip():
                stem = f'narr-{i:02d}-{part}'
                items.append((stem, {'text': b[part].strip()})); runs_of[stem] = ('narration',)
    return items, runs_of


def voice_scenario(tts, sc, args):
    sid = sc['id']
    folder = sid + ('.' + args.variant if getattr(args, 'variant', None) else '')   # --variant: a second take next to the main one
    out_dir = os.path.join(DATA, 'audio', folder)
    os.makedirs(out_dir, exist_ok=True)
    steps = []
    only = set(args.listen or [])
    fmt = audio_format(getattr(args, 'format', 'opus'))
    ext = 'ogg' if fmt == 'opus' else 'wav'
    items, runs_of = voice_items(sc)   # --listen counts all in a row
    for i, (stem, step) in enumerate(items, 1):
        text = narration(step, sc.get('pronounce'))
        name = f'{stem}.{ext}'
        if only and i not in only:
            continue
        t0 = time.time()
        x = synth(tts, text, args)
        (write_opus if fmt == 'opus' else write_wav)(os.path.join(out_dir, name), x, args.rate)
        dur = len(x) / args.rate
        steps.append({'file': f'audio/{folder}/{name}', 'dur': round(dur, 3), 'text': text, 'src': step.get('text', ''), 'stem': stem})
        print(f'  {stem}: {dur:5.1f}s audio in {time.time() - t0:4.1f}s  {text[:70]}')
    if only:
        print(f'  wrote only steps {sorted(only)}; voice.js not changed')
        return
    # intro: one phrase per actor before step 1 (the viewer shows that actor with a ring meanwhile)
    intro = []
    for i, it in enumerate(intro_items(sc), 1):
        text = narration({'text': it['text']}, sc.get('pronounce'))
        name = f'intro-{i:02d}.{ext}'
        t0 = time.time()
        x = synth(tts, text, args)
        (write_opus if fmt == 'opus' else write_wav)(os.path.join(out_dir, name), x, args.rate)
        dur = len(x) / args.rate
        intro.append({'id': it['id'], 'file': f'audio/{folder}/{name}', 'dur': round(dur, 3), 'text': text, 'src': it['text']})
        print(f'  intro {i}: {dur:5.1f}s audio in {time.time() - t0:4.1f}s  {text[:70]}')
    keep = {os.path.basename(st['file']) for st in steps + intro}
    stems = {'step', 'intro', 'before', 'now', 'after', 'baseline', 'narr'} | set(runs_of_scenario(sc) or [])
    for f in [g for pat in stems for g in glob.glob(os.path.join(out_dir, pat + '-*.*'))]:  # old text / format
        if os.path.basename(f) not in keep and f.rsplit('.', 1)[-1] in ('wav', 'ogg'):
            os.remove(f)
    meta = {'id': sid, 'speaker': args.speaker if args.engine == 'silero' else 'kokoro:' + args.voice, 'effect': args.effect, 'model': args.model if args.engine == 'silero' else 'kokoro-82m', 'rate': args.rate, 'intro': intro, 'steps': steps}
    runs = runs_of_scenario(sc)
    if runs:  # each run as the viewer plays it: its steps in order, common or its own; the narration's phrases apart
        meta['runs'] = {r: {'steps': [st for st in steps if r in runs_of[st['stem']]]} for r in runs}
        meta['narration'] = {st['stem']: st for st in steps if runs_of[st['stem']] == ('narration',)}
        meta['steps'] = meta['runs']['baseline']['steps']
    js = ('// Generated by tools/voice.py. Do not edit.\n'
          f'(window.EXECVIZ_VOICE = window.EXECVIZ_VOICE || {{}})[{json.dumps(sid)}] = '
          + json.dumps(meta, ensure_ascii=False, indent=1) + ';\n')
    with open(os.path.join(out_dir, 'voice.js'), 'w', encoding='utf-8') as fh:
        fh.write(js)
    print(f'  -> audio/{folder}/voice.js ({sum(s["dur"] for s in steps + intro):.0f}s in total)')
    return meta


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description='Silero voice-over for execviz scenarios (CPU). Defaults come from voice.ini.')
    ap.add_argument('ids', nargs='*', help='scenario ids, e.g. BUG-1')
    ap.add_argument('--all', action='store_true', help='every scenario')
    ap.add_argument('--speaker', default=cfg['speaker'], choices=SPEAKERS)
    ap.add_argument('--effect', default=cfg['effect'], choices=EFFECTS, help='post-processing; none = the plain Silero voice')
    ap.add_argument('--model', default=cfg['model'], help='Silero model id: v4_ru (default, fast on CPU), v5_ru, v3_1_ru')
    ap.add_argument('--rate', type=int, default=cfg['rate'], choices=[8000, 24000, 48000])
    ap.add_argument('--format', default=cfg['format'], choices=['opus', 'wav'], help='opus: .ogg, ~12x smaller (needs soundfile); wav: no extra package')
    ap.add_argument('--threads', type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument('--listen', type=int, nargs='*', help='only these step numbers (does not touch voice.js)')
    ap.add_argument('--rescan', action='store_true', help='use the recordings already in audio/<ID>/ (step-NN.ogg/mp3/wav...): only write voice.js with their durations')
    ap.add_argument('--print', action='store_true', help='only print what the voice would read (no TTS, no torch needed)')
    ap.add_argument('--translit', dest='translit', action='store_true', default=cfg['translit'], help='turn English words into Russian-accent Cyrillic (default from voice.ini: on)')
    ap.add_argument('--no-translit', dest='translit', action='store_false', help='send English words to Silero as written')
    ap.add_argument('--engine', default=cfg['engine'], choices=['silero', 'kokoro'], help='TTS engine (default from voice.ini: silero)')
    ap.add_argument('--voice', default=cfg['voice'], choices=KOKORO_ALL, metavar='NAME', help='kokoro voice: sveta, masha, dima (Russian) or e.g. af_heart; see --list-voices')
    ap.add_argument('--list-voices', action='store_true', help='print the voices of each engine and exit')
    ap.add_argument('--variant', metavar='NAME', help='write to audio/<ID>.NAME/ instead of audio/<ID>/ (a second take to compare; the viewer plays it with ?voice=NAME)')
    ap.add_argument('--dry-tone', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.list_voices:
        list_voices()
        return
    if args.variant and not re.fullmatch(r'[A-Za-z0-9_-]+', args.variant):
        ap.error('--variant: letters, digits, _ and - only')
    if args.engine == 'kokoro':
        args.rate = Kokoro.rate
        if not sys.flags.utf8_mode and not os.environ.get('EXECVIZ_UTF8'):
            # kokoro-ru's ru_g2p.py reads its JSON with the locale codepage (cp1251 on a Russian Windows) and fails:
            # run again in Python's UTF-8 mode, where files default to UTF-8
            import subprocess
            env = dict(os.environ, EXECVIZ_UTF8='1', PYTHONIOENCODING='utf-8')
            sys.exit(subprocess.call([sys.executable, '-X', 'utf8', os.path.abspath(__file__)] + sys.argv[1:], env=env,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))  # nspace: no console window
    global TRANSLIT
    TRANSLIT = args.translit

    scenarios = load_scenarios()
    ids = list(args.ids)
    if args.all:
        ids += [k for k in scenarios if k not in ids]
    if not ids:
        ap.error('name a scenario id (e.g. BUG-1) or use --all')
    missing = [i for i in ids if i not in scenarios]
    if missing:
        ap.error('unknown scenario: ' + ', '.join(missing))

    if args.rescan:
        for sid in ids:
            print(sid)
            rescan(scenarios[sid])
        return

    if args.print:
        for sid in ids:
            print(sid)
            for i, it in enumerate(intro_items(scenarios[sid]), 1):
                print(f'  intro {i}. {narration({"text": it["text"]}, scenarios[sid].get("pronounce"))}')
            for stem, step in voice_items(scenarios[sid])[0]:
                print(f'  {stem}. {narration(step, scenarios[sid].get("pronounce"))}')
        return

    t0 = time.time()
    if args.dry_tone:
        tts = DryTone()
    elif args.engine == 'kokoro':
        tts = Kokoro(args.voice, args.threads)
    else:
        tts = Silero(args.model, args.threads)
    who = f'kokoro {args.voice}' if args.engine == 'kokoro' else f'model {args.model}, speaker {args.speaker}'
    print(f'{who} ready in {time.time() - t0:.1f}s; effect {args.effect}, translit {"on" if TRANSLIT else "off"}')
    for sid in ids:
        print(sid)
        voice_scenario(tts, scenarios[sid], args)


if __name__ == '__main__':
    main()
