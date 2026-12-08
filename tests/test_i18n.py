import json
import os
import shutil
import sys
import tempfile
import unittest

from test_core import REPO

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import i18n  # noqa: E402


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


class I18nTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="i18n-")
        put(os.path.join(self.d, "messages", "en.json"), {"down": "{name} is down", "up": "{name} is back after {mins} min", "plain": "Hello"})
        put(os.path.join(self.d, "messages", "tr.json"), {"down": "{name} çalışmıyor", "up": "{name} geri geldi {zzz}"})

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_language_and_fallbacks(self):
        t = i18n.load(self.d, "tr")
        self.assertEqual(t("down", name="shop"), "shop çalışmıyor")
        self.assertEqual(t("plain"), "Hello")                       # not translated -> English
        self.assertEqual(t("up", name="shop", mins=3), "shop is back after 3 min")  # bad translation -> English
        self.assertEqual(t("nope"), "nope")
        self.assertEqual(i18n.load(self.d, "de")("down", name="x"), "x is down")
        self.assertEqual(i18n.load(self.d, "tr-TR")("down", name="x"), "x çalışmıyor")  # region falls back to base

    def test_user_wording_wins_and_is_safe(self):
        put(os.path.join(self.d, "messages.json"), {"down": "🚨 {name} DOWN", "plain": "{oops"})
        t = i18n.load(self.d, "tr")
        self.assertEqual(t("down", name="a"), "🚨 a DOWN")
        self.assertEqual(t("plain"), "Hello")                       # broken custom text never breaks an alert

    def test_installed_layout_catalogs_live_under_code(self):
        d = tempfile.mkdtemp(prefix="i18n-inst-")
        try:
            put(os.path.join(d, "code", "messages", "en.json"), {"hi": "Hello {x}"})
            put(os.path.join(d, "code", "messages", "tr.json"), {"hi": "Merhaba {x}"})
            self.assertEqual(i18n.load(d, "tr")("hi", x="a"), "Merhaba a")
            put(os.path.join(d, "messages.json"), {"hi": "Hey {x}"})
            self.assertEqual(i18n.load(d, "tr")("hi", x="a"), "Hey a")
            self.assertEqual(i18n.check(d), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_language_setting(self):
        env = os.path.join(self.d, "core.env")
        for raw, want in (("LANGUAGE=tr\n", "tr"), ("LANGUAGE=auto\n", "en"), ("", "en"), ("LANGUAGE=TR-tr\n", "tr-tr"),
                          ("LANGUAGE=../x\n", "en")):
            with open(env, "w") as f:
                f.write(raw)
            self.assertEqual(i18n.language(env), want, raw)
        self.assertEqual(i18n.language(os.path.join(self.d, "missing")), "en")

    def test_check_finds_problems(self):
        out = "\n".join(i18n.check(self.d))
        self.assertIn("'up' must use exactly the placeholders", out)
        self.assertIn("1 message(s) not translated yet", out)
        self.assertEqual(i18n.check(os.path.join(self.d, "messages")), ["messages/en.json is missing or empty."])


if __name__ == "__main__":
    unittest.main()
