"""Voice link with an agent session.

The user holds push-to-talk in a frontend (VS Code: `nspace: Talk`), the frontend sends where the user is looking
(file, line, symbol, selection, cursor). Speech is recorded here, transcribed locally, and sent to the chosen
session as a `voice` message with that context and the instruction to answer briefly in plain text via `speak`.
`speak(text)` says the answer aloud (Russian text with English words is transliterated for Silero).

Runs where the microphone is ([speech] enabled = true on that machine: the local full service or the collector).
On a backend without speech, `speak` forwards the text with the event `speech.say` to the agent's machine.

HTTP (under /api/p/speech/): POST listen/start {session, context, frontend}, POST listen/stop {context?},
POST listen/cancel (drop the recording, send nothing),
POST transcribe (WAV body, ?session=...), POST say {text, lang?}, POST stop, GET status.
"""
from __future__ import annotations

import asyncio
import io
import time
import uuid

from aiohttp import web

NAME = "speech"
DESCRIPTION = "local STT/TTS: voice messages to agent sessions, speak tool"
MODES = ("full", "collector")
DEFAULTS = {"where": "any"}

VOICE_PROMPT = {
    "ru": ("Голосовое сообщение. Пользователь слушает ответ через синтез речи. Отвечай кратко и по делу, простым "
           "текстом без форматирования: без markdown, списков, кода и ссылок; идентификаторы называй словами, как их "
           "произносят. Ответ передай инструментом speak(text) — пользователь слышит только его. Если нужна долгая "
           "работа, сначала коротко скажи через speak, что делаешь. Чтобы показать код, о котором говоришь, используй "
           "editor_show: он прокрутит редактор, выделит место и только потом произнесёт фразу шага."),
    "en": ("Voice message. The user listens to your answer through text-to-speech. Answer briefly, in plain text: "
           "no markdown, lists, code or links; say identifiers the way people say them. Pass the answer to the tool "
           "speak(text): the user hears only that. For longer work, first say briefly via speak what you are doing. "
           "To show the code you talk about, use editor_show: it scrolls the editor, selects the place, then speaks."),
}


def describe_context(c: dict | None) -> str:
    if not c:
        return ""
    parts = []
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
    for k, v in (c.get("extra") or {}).items():
        parts.append(f"{k}: {v}")
    return "; ".join(parts)


def voice_message(text: str, lang: str, context: dict | None) -> str:
    out = [VOICE_PROMPT.get(lang, VOICE_PROMPT["en"])]
    where = describe_context(context)
    if where:
        out.append(("Куда смотрит пользователь: " if lang == "ru" else "Where the user is looking: ") + where)
    out.append(("Пользователь сказал: " if lang == "ru" else "The user said: ") + text)
    return "\n".join(out)


def setup(ctx):
    s = ctx.service
    cfg = dict(s.config.get("speech", {}))
    enabled = bool(cfg.get("enabled"))

    if not enabled:
        @ctx.tool("speak", "Say a short plain-text answer aloud to the user (voice conversations)",
                  {"text": {"type": "string"}, "lang": {"type": "string", "enum": ["ru", "en"]}}, required=["text"])
        async def speak_remote(args, call):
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
    voice = Voice(cfg)
    state = {"stt": None, "session": None, "context": None, "lang": None}
    audio_in: dict[str, object] = {}

    def get_stt():
        if state["stt"] is None:
            state["stt"] = stt_mod.load(cfg)
        return state["stt"]

    if cfg.get("preload", True):
        async def preload():
            try:
                await asyncio.to_thread(get_stt)
                await asyncio.to_thread(voice.engine, "ru")
                ctx.log.info("speech models loaded")
            except Exception as e:  # noqa: BLE001
                ctx.log.warning("speech preload failed: %s (run scripts/setup_speech.py)", e)
        asyncio.get_running_loop().create_task(preload())

    @ctx.job("speech.transcribe", lane="speech.in")
    async def transcribe(job):
        audio = audio_in.pop(job.params["audio"], None)
        if audio is None or len(audio) < 1600:
            return {"text": "", "skipped": "too short"}
        t0 = time.perf_counter()
        text, lang = await asyncio.to_thread(get_stt().transcribe, audio)
        await job.stage("transcribed", {"text": text, "lang": lang, "seconds": round(time.perf_counter() - t0, 2)})
        await ctx.emit("speech.transcribed", {"text": text, "lang": lang, "session": job.params.get("session")})
        if not text.strip():
            return {"text": ""}
        session = job.params.get("session")
        if session:
            msg = await s.send_to_session(session, voice_message(text, lang, job.params.get("context")), kind="voice",
                                          meta={"reply_with": "speak", "lang": lang, "transcript": text,
                                                "context": job.params.get("context"),
                                                "frontend": job.params.get("frontend")}, source="speech")
            await job.stage("sent", {"inbox": msg.get("id")})
        return {"text": text, "lang": lang, "session": session}

    @ctx.job("speech.say", lane="speech.out")
    async def say(job):
        text = job.params["text"]
        prepared, lang, translit = await asyncio.to_thread(voice.prepare, text, job.params.get("lang"))
        audio, rate = await asyncio.to_thread(voice.engine(lang).synth, prepared)
        await job.stage("synthesized", {"lang": lang, "translit": translit, "seconds": round(len(audio) / rate, 1)})
        state["speaking"] = True
        await ctx.emit("speech.speaking", {"text": text})
        try:
            await asyncio.to_thread(player.play, audio, rate)
        finally:
            state["speaking"] = False
            await ctx.emit("speech.done", {"text": text})
        return {"lang": lang, "spoken": prepared if translit else None}

    async def start_transcribe(audio, session, context) -> dict:
        key = uuid.uuid4().hex
        audio_in[key] = audio
        job = await s.jobs.submit("speech.transcribe", {"audio": key, "session": session, "context": context,
                                                        "frontend": state.get("frontend")}, owner="speech")
        return {"job": job["id"], "seconds": round(len(audio) / rec.rate, 1)}

    @ctx.tool("speak", "Say a short plain-text answer aloud to the user (voice conversations)",
              {"text": {"type": "string"}, "lang": {"type": "string", "enum": ["ru", "en"]}}, required=["text"], local=True)
    async def speak(args, call):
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
        audio = await asyncio.to_thread(rec.stop)
        ctxt = b.get("context") or state["context"]
        await ctx.emit("speech.recorded", {"seconds": round(len(audio) / rec.rate, 1)})
        return web.json_response(await start_transcribe(audio, b.get("session") or state["session"], ctxt), status=202)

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
        return {"recording": rec.active, "speaking": bool(state.get("speaking")), "stt_loaded": state["stt"] is not None,
                "tts_loaded": list(voice.engines), "session": state["session"]}
