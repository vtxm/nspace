"""Voice link with an agent session.

The user holds push-to-talk in a frontend (VS Code: `nspace: Talk`), the frontend sends where the user is looking
(file, line, symbol, selection, cursor). Speech is recorded here, transcribed locally, and sent to the chosen
session as a `voice` message with that context and the instruction to answer briefly in plain text via `speak`.
`speak(text)` says the answer aloud (Russian text with English words is transliterated for Silero).

Runs where the microphone is: the local full service or the collector. [speech] enabled = "auto" (the default): on
when its packages are installed; when they are not, GET status says what is missing and POST install installs them
and downloads the models (nspace.speech.setup, in the background), then the plugin reloads and loads the models -
the IDE offers this on the first Ctrl+R. enabled = false: off. On a backend without speech, `speak` forwards
the text with the event `speech.say` to the agent's machine.

HTTP (under /api/p/speech/): POST listen/start {session, context, frontend}, POST listen/stop {context?},
POST listen/cancel (drop the recording, send nothing); listen/stop with `for` (a tag): dictation - only transcribed,
sent to no session; `speech.transcribed` carries the tag back (a code note said aloud),
POST transcribe (WAV body, ?session=...), POST say {text, lang?}, POST stop, GET status.

What was said aloud is kept in the cache (speech/, FLAC, by the text, the language and the voice) for
`keep_audio_days` (7): a walk through the code played again from the chat says it at once and the same, not
synthesized again; older files go at the start and after a new one (at most once an hour).
"""
from __future__ import annotations

import asyncio
import io
import time
import uuid

from aiohttp import web

NAME = "speech"


class AudioCache:
    """Synthesized speech on disk for some days: by a key of the text, its language and the voice."""

    def __init__(self, root, days: float):
        from pathlib import Path
        self.root, self.days, self.swept = Path(root), float(days or 0), 0.0

    @staticmethod
    def key(*parts) -> str:
        import hashlib
        return hashlib.sha256("\x00".join(map(str, parts)).encode("utf-8")).hexdigest()[:32]

    def get(self, key: str):
        if self.days <= 0:
            return None
        p = self.root / f"{key}.flac"
        try:
            import os
            import soundfile as sf
            audio, rate = sf.read(str(p), dtype="float32")
            os.utime(p)                            # played again: kept as long again
            return audio, rate
        except Exception:  # noqa: BLE001 - not there, or unreadable: synthesized again
            return None

    def put(self, key: str, audio, rate: int) -> None:
        if self.days <= 0:
            return
        import soundfile as sf
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{key}.tmp.flac"
        sf.write(str(tmp), audio, int(rate), format="FLAC", subtype="PCM_16")
        tmp.replace(self.root / f"{key}.flac")
        if time.time() - self.swept > 3600:
            self.sweep()

    def sweep(self) -> int:
        """The files older than `days` (by their last use) go."""
        self.swept = time.time()
        if not self.root.is_dir():
            return 0
        old, n = time.time() - self.days * 86400, 0
        for p in self.root.glob("*.flac"):
            try:
                if self.days <= 0 or p.stat().st_mtime < old:
                    p.unlink()
                    n += 1
            except OSError:
                pass
        return n
DESCRIPTION = "local STT/TTS: voice messages to agent sessions, speak tool"
MODES = ("full", "collector")
DEFAULTS = {"where": "any"}

SPEAK_MAX = 480        # a spoken answer: 50-70 words
VOICE_PROMPT = {
    "ru": ("Голосовое сообщение. Пользователь слушает ответ через синтез речи. Отвечай вслух не больше 50-70 слов, "
           "простым текстом без форматирования: без markdown, списков, кода и ссылок; идентификаторы называй словами, "
           "как их произносят. Ответ передай инструментом speak(text) — пользователь слышит только его. Если нужна "
           "долгая работа, сначала коротко скажи через speak, что делаешь. Если ответ не помещается в 70 слов или он про "
           "код или визуализацию, не говори длинно, а покажи: editor_show с несколькими шагами, по 30-40 слов на шаг. "
           "На каждом шаге редактор переходит к месту в коде, выделяет нужный текст (text) или строки, а в открытой "
           "визуализации обводит колечками названные части (viz.ids), и только потом звучит фраза шага. В чате такой "
           "ответ виден списком шагов с кнопкой у каждого. Сказанное через speak и editor_show чат показывает сам: не "
           "пересказывай его текстом и не описывай, что ответил голосом. Если же пользователь просит отчёт, который "
           "читают глазами (таблица, список, план, сводка, код, команды), напиши его в чат как обычно, с "
           "форматированием, а голосом коротко скажи главное и что подробности в чате."),
    "en": ("Voice message. The user listens to your answer through text-to-speech. Say at most 50-70 words, in plain "
           "text: no markdown, lists, code or links; say identifiers the way people say them. Pass the answer to the "
           "tool speak(text): the user hears only that. For longer work, first say briefly via speak what you are "
           "doing. When the answer does not fit in 70 words, or it is about code or a visualization, do not talk "
           "long: show it - editor_show with a few steps, 30-40 words each. At each step the editor goes to the place, "
           "selects the text (text) or lines, rings the parts of the open visualization you name (viz.ids), then the "
           "step is spoken. The chat shows such an answer as a list of steps, each with a button. The chat shows what "
           "you say via speak and editor_show: do not repeat it in text or describe that you answered aloud. But when "
           "the user asks for a report to be read (a table, a list, a plan, a summary, code, commands), write it in "
           "the chat as usual, formatted, and say aloud briefly the gist and that the details are in the chat."),
}


def too_long(text: str) -> None:
    if len(text or "") > SPEAK_MAX:
        raise ValueError(f"{len(text)} characters: a spoken answer is 50-70 words ({SPEAK_MAX} characters at most). "
                         "Say less, or show it with editor_show: a few steps of 30-40 words, each at its place in the "
                         "code or the visualization")


def _focus(f: dict) -> str:
    """The focused window (git history, a diff, a plugin view), as the IDE described it."""
    parts = [f"window: {f['panel']}"] if f.get("panel") else []
    for k, v in f.items():
        if k == "panel" or v in (None, "", [], {}):
            continue
        if isinstance(v, list):
            v = "; ".join(str(x) for x in v)
        parts.append(f"{k.replace('_', ' ')}: {v}")
    return "; ".join(parts)


def describe_context(c: dict | None) -> str:
    if not c:
        return ""
    parts = []
    if c.get("focus"):        # the user looks at this window; the editor's place below is what is open beside it
        parts.append(_focus(c["focus"]))
        if c.get("file"):
            parts.append("open in the editor:")
    if c.get("file"):
        loc = c["file"]
        if c.get("line") is not None:
            loc += f":{int(c['line']) + 1}"
            if c.get("column") is not None:
                loc += f":{int(c['column']) + 1}"
        parts.append(f"file {loc}")
    if c.get("symbol"):
        parts.append(f"in {c['symbol']}")
    if c.get("line_text"):
        parts.append(f"line: `{c['line_text'].strip()[:200]}`")
    if c.get("selection"):
        parts.append(f"selected: `{c['selection'][:500]}`")
    if c.get("word"):
        parts.append(f"cursor on `{c['word']}`")
    if c.get("visible"):
        parts.append(f"visible lines {c['visible'][0] + 1}-{c['visible'][1] + 1}")
    if c.get("clicked"):
        parts.append(f"clicked on: «{c['clicked']}»")
    for k, v in (c.get("extra") or {}).items():
        parts.append(f"{k}: {v}")
    return "; ".join(parts)


def place_refs(words: list, marks: list) -> tuple[str, list[dict]]:
    """Put [1], [2]... into the recognized words: after the word that sounded when the user clicked (`marks`:
    {t: seconds from the start of the recording, context}); a click in a pause goes to the word before it. Returns
    the text and the marks that got a number, in order."""
    if not words:
        return "", []
    after: dict[int, list[int]] = {}
    refs = []
    for m in sorted(marks, key=lambda m: m["t"]):
        t = m["t"]
        i = next((k for k, (a, b, _) in enumerate(words) if a - 0.05 <= t <= b + 0.05), None)
        if i is None:                                   # between words: the last word before the click
            before = [k for k, (a, _, _) in enumerate(words) if a <= t]
            i = before[-1] if before else 0
        refs.append({**m, "n": len(refs) + 1, "word": words[i][2]})
        after.setdefault(i, []).append(len(refs))
    out = []
    for k, (_, _, w) in enumerate(words):
        out.append(w + "".join(f" [{n}]" for n in after.get(k, [])))
    return " ".join(out), refs


def voice_message(text: str, lang: str, context: dict | None, refs: list[dict] | None = None) -> str:
    """What the user said comes first: a notification that is cut short (a Monitor event) keeps the words, then what
    the numbers in it point at, then where the user looks, then the instruction about the spoken answer."""
    ru = lang == "ru"
    out = [("Пользователь сказал: " if ru else "The user said: ") + text]
    if refs:
        out.append("[n] в тексте: куда пользователь указал (кликнул, выделил) в момент этих слов:" if ru else
                   "[n] in the text: what the user pointed at (clicked, selected) as they said those words:")
        for r in refs:
            out.append(f"[{r['n']}] {r['t']:.1f} s: {describe_context(r.get('context')) or '?'}")
    where = describe_context(context)
    if where:
        out.append(("Куда смотрит пользователь: " if ru else "Where the user is looking: ") + where)
    out.append(VOICE_PROMPT.get(lang, VOICE_PROMPT["en"]))
    return "\n".join(out)


def _install_state(service) -> dict:
    """The installation's state, on the service: a reload of the plugin (after the installation) imports this module
    anew, a module global would start empty."""
    if not hasattr(service, "_speech_install"):
        service._speech_install = {"running": False, "log": [], "ok": None, "error": None}
    return service._speech_install


def _install_routes(ctx, lacking: list[str], off: bool) -> None:
    """Speech off: what is missing, and its installation in the background (pip + the models, a few minutes and
    about 1 GB the first time); done, the plugin reloads and is on."""
    import sys
    INSTALL = _install_state(ctx.service)

    @ctx.route("GET", "status")
    async def status_off(req):
        return {"available": False, "off": off, "missing": lacking, "installing": INSTALL["running"],
                "install": {k: (v[-12:] if k == "log" else v) for k, v in INSTALL.items()}}

    @ctx.route("POST", "install")
    async def install(req):
        if off:
            return web.json_response({"error": "speech is off in the config ([speech] enabled = false)"}, status=409)
        if INSTALL["running"]:
            return {"installing": True}
        INSTALL.update(running=True, log=[], ok=None, error=None)
        s = ctx.service

        async def run():
            try:
                cmd = s.config.get("speech.install_command") or [sys.executable, "-u", "-m", "nspace.speech.setup"]
                p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                async for raw in p.stdout:
                    line = raw.decode("utf-8", "replace").rstrip()
                    if line:
                        INSTALL["log"] = (INSTALL["log"] + [line])[-200:]
                        await s.bus.emit("speech.install", {"line": line}, source=NAME, persist=False)
                rc = await p.wait()
                INSTALL.update(ok=rc == 0, error=None if rc == 0 else f"the installation failed (exit code {rc})")
            except BaseException as e:  # noqa: BLE001 - cancelled too: say so, the installation did not finish
                INSTALL.update(ok=False, error=f"{type(e).__name__}: {e}")
                if not isinstance(e, Exception):
                    INSTALL["running"] = False
                    raise
            finally:
                INSTALL["running"] = False
            await s.bus.emit("speech.install", {"done": True, "ok": INSTALL["ok"], "error": INSTALL["error"]},
                             source=NAME, persist=False)
            if INSTALL["ok"]:
                import importlib
                importlib.invalidate_caches()             # the new packages, for this process
                await s.plugins.reload(NAME)              # on now: the models load in the background
        asyncio.get_running_loop().create_task(run())
        return {"installing": True}


_PLAYERS: list = []


def teardown(ctx) -> None:
    """The plugin is unloaded (the service stops, or it reloads): what it is saying stops at once."""
    while _PLAYERS:
        try:
            _PLAYERS.pop().close()
        except Exception:  # noqa: BLE001
            ctx.log.exception("speech: stop playing")

def setup(ctx):
    s = ctx.service
    cfg = dict(s.config.get("speech", {}))
    from nspace.speech import setup as speech_setup
    want = cfg.get("enabled", "auto")
    lacking = speech_setup.missing() if want not in (False, "false", "off") else []
    enabled = want not in (False, "false", "off") and not lacking

    if not enabled:
        _install_routes(ctx, lacking, off=want in (False, "false", "off"))
        @ctx.tool("speak", "Say a short plain-text answer aloud to the user (voice conversations): 50-70 words at most; a longer answer, or one about code or a visualization, goes as editor_show steps",
                  {"text": {"type": "string", "maxLength": SPEAK_MAX, "description": "50-70 words of plain spoken text"},
                   "lang": {"type": "string", "enum": ["ru", "en"]}}, required=["text"])
        async def speak_remote(args, call):
            too_long(args["text"])
            sess = await s.resolve_session(call.session_id) if call.session_id else None
            await ctx.emit("speech.say", {"text": args["text"], "lang": args.get("lang"),
                                          "host": (sess or {}).get("host")}, session_id=call.session_id)
            return "sent to the speech service"
        return

    from nspace.speech.audio import Player, Recorder
    from nspace.speech import stt as stt_mod
    from nspace.speech.tts import Voice

    rec = Recorder(int(cfg.get("sample_rate", 16000)), float(cfg.get("max_record_seconds", 120)))
    player = Player()
    _PLAYERS.append(player)               # teardown() silences it: the service stops, the voice stops with it
    voice = Voice(cfg)
    from nspace.paths import cache_dir
    cache = AudioCache(cache_dir() / "speech", cfg.get("keep_audio_days", 7))
    asyncio.get_running_loop().run_in_executor(None, cache.sweep)
    state = {"stt": None, "session": None, "context": None, "lang": None}
    audio_in: dict[str, object] = {}

    import threading
    stt_lock = threading.Lock()

    def get_stt():
        # loaded once: the preload at the start and a first recording that ends before it are the same load (the
        # recording waits for it - the microphone itself starts at once, the model is needed only to transcribe)
        with stt_lock:
            if state["stt"] is None:
                try:
                    state["stt"] = stt_mod.load(cfg)
                    state["stt_error"] = None
                except Exception as e:
                    state["stt_error"] = str(e)
                    raise
            return state["stt"]

    if cfg.get("preload", True):
        async def preload():
            try:
                await asyncio.to_thread(get_stt)
                await asyncio.to_thread(voice.engine, "ru")
                ctx.log.info("speech models loaded")
            except Exception as e:  # noqa: BLE001
                ctx.log.warning("speech preload failed: %s (python -m nspace.speech.setup)", e)
        asyncio.get_running_loop().create_task(preload())

    @ctx.job("speech.transcribe", lane="speech.in")
    async def transcribe(job):
        audio = audio_in.pop(job.params["audio"], None)
        if audio is None or len(audio) < 1600:
            await ctx.emit("speech.transcribed", {"text": "", "skipped": "too short", "session": job.params.get("session"),
                                                  "for": job.params.get("for")})
            return {"text": "", "skipped": "too short"}
        t0 = time.perf_counter()
        marks = job.params.get("marks") or []
        refs = []
        if marks:                          # clicks while speaking: the time of each word places them
            try:
                text, lang, words = await asyncio.to_thread(get_stt().transcribe, audio, words=True)
                text_refs, refs = place_refs(words, marks)
                text = text_refs or text
            except TypeError:              # an engine without word times: the marks go under the text, in order
                text, lang = await asyncio.to_thread(get_stt().transcribe, audio)
                refs = [{**m, "n": i + 1} for i, m in enumerate(sorted(marks, key=lambda m: m["t"]))]
                if text.strip() and refs:
                    text += " " + " ".join(f"[{r['n']}]" for r in refs)
        else:
            text, lang = await asyncio.to_thread(get_stt().transcribe, audio)
        await job.stage("transcribed", {"text": text, "lang": lang, "refs": len(refs),
                                        "seconds": round(time.perf_counter() - t0, 2)})
        await ctx.emit("speech.transcribed", {"text": text, "lang": lang, "session": job.params.get("session"),
                                              "for": job.params.get("for"),
                                              **({"skipped": "no speech"} if not text.strip() else {})})
        if not text.strip():
            return {"text": ""}
        session = job.params.get("session")
        if session:
            msg = await s.send_to_session(session, voice_message(text, lang, job.params.get("context"), refs), kind="voice",
                                          meta={"reply_with": "speak", "lang": lang, "transcript": text,
                                                "context": job.params.get("context"),
                                                "frontend": job.params.get("frontend")}, source="speech")
            await job.stage("sent", {"inbox": msg.get("id")})
        return {"text": text, "lang": lang, "session": session}

    @ctx.job("speech.say", lane="speech.out")
    async def say(job):
        text = job.params["text"]
        prepared, lang, translit = await asyncio.to_thread(voice.prepare, text, job.params.get("lang"))
        eng = await asyncio.to_thread(voice.engine, lang)
        key = cache.key(lang, type(eng).__name__, getattr(eng, "speaker", ""), prepared)
        hit = await asyncio.to_thread(cache.get, key)
        if hit is not None:                       # said before (a walk played again): the same voice, at once
            audio, rate = hit
        else:
            audio, rate = await asyncio.to_thread(eng.synth, prepared)
            try:
                await asyncio.to_thread(cache.put, key, audio, rate)
            except Exception as e:  # noqa: BLE001 - not kept: said all the same
                ctx.log.warning("speech: not cached: %s", e)
        await job.stage("synthesized", {"lang": lang, "translit": translit, "seconds": round(len(audio) / rate, 1),
                                        "cached": hit is not None})
        state["speaking"] = True
        await ctx.emit("speech.speaking", {"text": text, "seconds": round(len(audio) / rate, 1)})
        try:
            await asyncio.to_thread(player.play, audio, rate)
        finally:
            state["speaking"] = False
            await ctx.emit("speech.done", {"text": text})
        return {"lang": lang, "spoken": prepared if translit else None}

    async def start_transcribe(audio, session, context, marks=None, for_=None) -> dict:
        key = uuid.uuid4().hex
        audio_in[key] = audio
        job = await s.jobs.submit("speech.transcribe", {"audio": key, "session": session, "context": context,
                                                        "marks": marks or [], "for": for_,
                                                        "frontend": state.get("frontend")}, owner="speech")
        return {"job": job["id"], "seconds": round(len(audio) / rec.rate, 1)}

    @ctx.tool("speak", "Say a short plain-text answer aloud to the user (voice conversations): 50-70 words at most; a longer answer, or one about code or a visualization, goes as editor_show steps",
              {"text": {"type": "string", "maxLength": SPEAK_MAX, "description": "50-70 words of plain spoken text"},
                   "lang": {"type": "string", "enum": ["ru", "en"]}}, required=["text"], local=True)
    async def speak(args, call):
        too_long(args["text"])
        job = await s.jobs.submit("speech.say", {"text": args["text"], "lang": args.get("lang")}, owner=call.session_id or "agent")
        return {"speaking": True, "job": job["id"]}

    @ctx.tool("speech_stop", "Stop speaking", {}, local=True)
    async def speech_stop(args, call):
        await asyncio.to_thread(player.stop)
        return "stopped"

    @ctx.subscribe("speech.say")
    async def on_say(ev):
        d = ev["data"]
        if ev.get("source") == NAME or d.get("host") not in (None, s.instance_id):
            return
        await s.jobs.submit("speech.say", {"text": d["text"], "lang": d.get("lang")}, owner="event")

    @ctx.route("POST", "listen/start")
    async def listen_start(req):
        b = await req.json() if req.can_read_body else {}
        await asyncio.to_thread(player.stop)
        state.update(session=b.get("session"), context=b.get("context"), frontend=b.get("frontend"))
        await asyncio.to_thread(rec.start)
        await ctx.emit("speech.listening", {"session": b.get("session")})
        return {"recording": True}

    @ctx.route("POST", "listen/stop")
    async def listen_stop(req):
        b = await req.json() if req.can_read_body else {}
        started = rec.started
        audio = await asyncio.to_thread(rec.stop)
        ctxt = b.get("context") or state["context"]
        # the clicks while speaking (epoch seconds, the same clock: the IDE runs where the microphone is) -> seconds
        # into the recording
        dur = len(audio) / rec.rate
        marks = [{"t": round(min(max(float(m["at"]) - started, 0), dur), 2), "context": m.get("context")}
                 for m in (b.get("marks") or []) if m.get("at")]
        await ctx.emit("speech.recorded", {"seconds": round(dur, 1)})
        if b.get("for"):                  # dictation: the text goes back to the IDE (a code note), to no session
            return web.json_response(await start_transcribe(audio, None, ctxt, marks, for_=str(b["for"])), status=202)
        return web.json_response(await start_transcribe(audio, b.get("session") or state["session"], ctxt, marks), status=202)

    @ctx.route("POST", "listen/cancel")
    async def listen_cancel(req):
        await asyncio.to_thread(rec.stop)
        await ctx.emit("speech.cancelled", {})
        return {"cancelled": True}

    @ctx.route("POST", "transcribe")
    async def transcribe_upload(req):
        import numpy as np
        import soundfile as sf
        data, sr = sf.read(io.BytesIO(await req.read()), dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != 16000:
            idx = np.linspace(0, len(data) - 1, int(len(data) * 16000 / sr))
            data = np.interp(idx, np.arange(len(data)), data).astype("float32")
        return web.json_response(await start_transcribe(data, req.query.get("session"), None), status=202)

    @ctx.route("POST", "say")
    async def say_route(req):
        b = await req.json()
        job = await s.jobs.submit("speech.say", {"text": b["text"], "lang": b.get("lang")}, owner="api")
        return web.json_response({"job": job["id"]}, status=202)

    @ctx.route("POST", "stop")
    async def stop_route(req):
        await asyncio.to_thread(player.stop)
        return {"stopped": True}

    @ctx.route("GET", "status")
    async def status_route(req):
        return {"available": True, "install": _install_state(s), "recording": rec.active, "speaking": bool(state.get("speaking")),
                "stt_loaded": state["stt"] is not None, "stt_error": state.get("stt_error"),
                "tts_loaded": list(voice.engines), "session": state["session"]}
