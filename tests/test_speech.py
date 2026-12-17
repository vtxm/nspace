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
        self.assertTrue(m.endswith("что тут происходит?"))
