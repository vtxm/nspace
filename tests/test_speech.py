import asyncio
import unittest

from nspace.plugins.speech import describe_context, voice_message
from nspace.speech.translit import speakable
from nspace.speech.tts import clean_for_speech, detect_lang


class SpeechTextTest(unittest.TestCase):
    def test_lang_and_cleanup(self):
        self.assertEqual(detect_lang("Проверь lock в этом методе"), "ru")
        self.assertEqual(detect_lang("Check the lock here"), "en")
        self.assertEqual(clean_for_speech("**Да**, см. `foo()`:\n- раз\n- два\n```py\nx\n```"), "Да , см. foo(): раз два")

    def test_translit(self):
        s = speakable("Метод commit вызван 2 раза")
        self.assertNotRegex(s, "[A-Za-z0-9]")
        self.assertIn("два", s)

    def test_voice_message(self):
        ctx = {"file": "src/A.java", "line": 41, "symbol": "A.run", "selection": "lock.lock()", "word": "lock"}
        self.assertEqual(describe_context(ctx), "file src/A.java:42; in A.run; selected: `lock.lock()`; cursor on `lock`")
        m = voice_message("что тут происходит?", "ru", ctx)
        self.assertIn("speak(text)", m)
        self.assertIn("src/A.java:42", m)
        self.assertTrue(m.startswith("Пользователь сказал: что тут происходит?\n"))


class SpeechInstallTest(unittest.IsolatedAsyncioTestCase):
    """"не надо было дополнительных телодвижений ... у юзера могут быть не установлены нужные модели и библиотеки":
    voice is on by itself where its packages are; where they are not, the service says what is missing and installs
    them (the IDE asks once)."""

    async def test_missing_packages_are_reported_and_installed(self):
        import sys
        from unittest import mock
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.speech import setup as speech_setup
        from nspace.web.server import make_app
        from tests.helpers import make_service
        fake = [sys.executable, "-c", "print('installing sounddevice'); print('speech is ready')"]
        s, _ = make_service({"speech": {"enabled": "auto", "install_command": fake}})
        with mock.patch.object(speech_setup, "missing", return_value=["sounddevice"]):
            await s.start()
            try:
                async with TestClient(TestServer(make_app(s))) as c:
                    st = await (await c.get("/api/p/speech/status")).json()
                    self.assertEqual((st["available"], st["missing"], st["off"]), (False, ["sounddevice"], False))
                    self.assertTrue((await (await c.post("/api/p/speech/install", json={})).json())["installing"])
                    for _ in range(100):
                        st = await (await c.get("/api/p/speech/status")).json()
                        if st["install"]["ok"] is not None and not st["installing"]:
                            break
                        await asyncio.sleep(0.1)
                    self.assertTrue(st["install"]["ok"], st)
                    self.assertIn("installing sounddevice", st["install"]["log"])
            finally:
                await s.stop()

    async def test_off_in_the_config(self):
        from aiohttp.test_utils import TestClient, TestServer
        from nspace.web.server import make_app
        from tests.helpers import make_service
        s, _ = make_service()
        await s.start()
        try:
            async with TestClient(TestServer(make_app(s))) as c:
                st = await (await c.get("/api/p/speech/status")).json()
                self.assertEqual((st["available"], st["off"]), (False, True))
                self.assertEqual((await c.post("/api/p/speech/install", json={})).status, 409)
        finally:
            await s.stop()


class VoiceMessageOrderTest(unittest.TestCase):
    """"уведомление обрезается раньше, чем доходит до реплики": the words come first, the chat shows only them."""

    def test_words_first_and_in_the_chat(self):
        from nspace.agent.claude import nspace_messages
        m = voice_message("А теперь это сообщение не видишь?", "ru", {"file": "a.py", "line": 0})
        self.assertTrue(m.startswith("Пользователь сказал: А теперь это сообщение не видишь?\n"))
        ev = "<task-notification><event>[nspace message #9 kind=voice]\\n" + m.replace("\n", "\\n") + "</event></task-notification>"
        self.assertEqual([x["text"] for x in nspace_messages(ev, 0)], ["А теперь это сообщение не видишь?"])
        old = "Голосовое сообщение. Отвечай кратко.\\nПользователь сказал: привет"        # the order before
        self.assertEqual([x["text"] for x in nspace_messages(
            f"<task-notification><event>[nspace message #3 kind=voice]\\n{old}</event></task-notification>", 0)], ["привет"])



class FocusContextTest(unittest.TestCase):
    """"юзер смотрит не в код, а на историю коммитов ... сделай визуализацию вот этого коммита": the agent learns
    which window has the focus and what is selected there."""

    def test_git_history_focus(self):
        c = {"focus": {"panel": "Git history", "project": "E:/p", "commits": ["a1b2c3 Fix lock (vortexm, 2026-12-01 10:00)"],
                       "selected_file": "src/A.java"}, "file": "src/B.java", "line": 4}
        d = describe_context(c)
        self.assertTrue(d.startswith("window: Git history; project: E:/p; commits: a1b2c3 Fix lock"), d)
        self.assertIn("selected file: src/A.java", d)
        self.assertIn("open in the editor:; file src/B.java:5", d)
        self.assertIn("window: Git history", voice_message("визуализируй этот коммит", "ru", c))


class PointingRefsTest(unittest.TestCase):
    """"тыкнул в один коммит на 3.2 с, на 7.5 с в другой ... сматчить таймстампы со словами": [n] after the word that
    sounded at the click, its description under the text."""

    def test_refs_go_after_the_words_said_at_the_clicks(self):
        from nspace.plugins.speech import place_refs
        words = [(0.0, 0.4, "Сравни"), (0.5, 0.8, "вот"), (0.9, 1.2, "этот"), (1.3, 1.8, "коммит"),
                 (2.6, 2.8, "и"), (2.9, 3.1, "вот"), (3.2, 3.5, "этот")]
        c1 = {"focus": {"panel": "Git history", "commits": ["aaa111 first"]}}
        c2 = {"focus": {"panel": "Git history", "commits": ["bbb222 second"]}}
        text, refs = place_refs(words, [{"t": 3.3, "context": c2}, {"t": 1.0, "context": c1}])
        self.assertEqual(text, "Сравни вот этот [1] коммит и вот этот [2]")
        self.assertEqual([(r["n"], r["word"]) for r in refs], [(1, "этот"), (2, "этот")])
        text, _ = place_refs(words, [{"t": 2.2, "context": c1}])        # in a pause: after the word before it
        self.assertEqual(text, "Сравни вот этот коммит [1] и вот этот")
        m = voice_message(text, "ru", None, [{"n": 1, "t": 2.2, "context": c1}])
        self.assertTrue(m.startswith("Пользователь сказал: Сравни вот этот коммит [1] и вот этот\n"))
        self.assertIn("[1] 2.2 s: window: Git history; commits: aaa111 first", m)


class SpeechStopsWithTheServiceTest(unittest.TestCase):
    """"сделал exit and stop service во время речи агента, окно закрылось а он еще секунд 10 вещал"."""

    def test_teardown_silences_and_nothing_plays_after(self):
        from nspace.plugins import speech
        from nspace.speech.audio import Player

        class Fake(Player):
            stopped = 0

            def stop(self):
                self.stopped += 1

        p = Fake()
        speech._PLAYERS.append(p)
        speech.teardown(None)
        self.assertEqual((p.closed, p.stopped, speech._PLAYERS), (True, 1, []))
        import sys
        import types
        played = []
        sys.modules["sounddevice"], old = types.SimpleNamespace(stop=lambda: None, play=lambda *a: played.append(a),
                                                                wait=lambda: None), sys.modules.get("sounddevice")
        try:
            p.play([0.0], 16000)
        finally:
            if old is not None:
                sys.modules["sounddevice"] = old
            else:
                del sys.modules["sounddevice"]
        self.assertEqual(played, [])


class AudioCacheTest(unittest.TestCase):
    """What was said aloud is kept a week: a walk played again says it at once and the same; older files go."""

    def test_kept_found_and_swept(self):
        import os
        import tempfile
        import time

        import numpy as np

        from nspace.plugins.speech import AudioCache
        with tempfile.TemporaryDirectory() as d:
            c = AudioCache(d, 7)
            k = c.key("ru", "Silero", "kseniya", "привет")
            self.assertIsNone(c.get(k))
            a = (np.sin(np.arange(4800) / 10) * 0.5).astype("float32")
            c.put(k, a, 48000)
            got, rate = c.get(k)
            self.assertEqual((rate, len(got)), (48000, 4800))
            self.assertLess(float(np.abs(got - a).max()), 1e-3)
            self.assertNotEqual(k, c.key("ru", "Silero", "aidar", "привет"))      # another voice: another file
            old = os.path.join(d, f"{k}.flac")
            t = time.time() - 8 * 86400
            os.utime(old, (t, t))
            self.assertEqual(c.sweep(), 1)
            self.assertIsNone(c.get(k))
            self.assertIsNone(AudioCache(d, 0).get(k))                             # 0 days: nothing kept
