"""A2: notification language (`aipb language`, core catalogs, `aipb i18n check`) and symbols (`aipb icons|legend`)."""
import calendar
import datetime
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))
sys.dont_write_bytecode = True

from mock_telegram import MockTelegram  # noqa: E402
from test_core import HELLO, REPO, Sandbox, read  # noqa: E402
from aipb import channels, i18n, incidents, style  # noqa: E402

APPROVER = os.path.join(HERE, "fixtures", "approver")
CORE_MESSAGES = os.path.join(REPO, "core", "messages")
T0 = 1_800_000_000


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.tg = MockTelegram()
        self.s.env["AIPB_TELEGRAM_API"] = self.tg.url
        self.s.aipb("init", "--scope", "user")
        self.core_env = os.path.join(self.s.root, "config", "core.env")

    def tearDown(self):
        self.tg.close()
        self.s.cleanup()

    def telegram(self):
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))

    def sent(self):
        return [c["text"] for c in self.tg.calls("sendMessage")]

    def inproc(self):
        outer = self

        class Ctx:
            def __enter__(c):
                c.saved = dict(os.environ)
                os.environ.update(outer.s.env)
                return c

            def __exit__(c, *a):
                os.environ.clear()
                os.environ.update(c.saved)
        return Ctx()


class LanguageCommand(Base):
    def test_show_set_auto_and_validation(self):
        self.assertIn("Language: en (setting: auto)", self.s.aipb("language", "show").stdout)
        out = self.s.aipb("language", "set", "TR").stdout
        self.assertIn("Dil: tr", out)
        self.assertIn("LANGUAGE=tr\n", read(self.core_env))
        self.assertIn("Dil: tr", self.s.aipb("language").stdout)
        self.assertIn("setting: auto", self.s.aipb("language", "auto").stdout)
        self.assertIn("LANGUAGE=auto\n", read(self.core_env))
        for bad in ("../x", "english", "t", "tr_TR", ""):
            self.assertNotEqual(self.s.aipb("language", "set", bad, check=False).returncode, 0, bad)
        self.assertNotEqual(self.s.aipb("language", "set", check=False).returncode, 0)
        self.assertIn("LANGUAGE=auto\n", read(self.core_env))
        self.s.aipb("language", "set", "pt-br")
        self.assertIn("English is used", self.s.aipb("language", "show").stdout)  # no core translation yet

    def test_uninstall_leaves_nothing(self):
        self.s.aipb("language", "set", "de")
        self.s.aipb("icons", "style", "plain")
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")
        self.assertFalse(os.path.exists(self.s.root))


class CoreTexts(Base):
    def test_catalogs_are_complete_and_consistent(self):
        self.assertEqual(i18n.check(os.path.dirname(CORE_MESSAGES)), [])
        for lang in ("tr", "de", "es"):
            self.assertEqual(set(json.load(open(os.path.join(CORE_MESSAGES, f"{lang}.json"), encoding="utf-8"))),
                             set(json.load(open(os.path.join(CORE_MESSAGES, "en.json"), encoding="utf-8"))))

    def test_english_is_byte_identical(self):
        t = style.messages(None)
        self.assertEqual(t("inc.resolved.title", title="Disk", duration="5 min"), "RESOLVED: Disk (after 5 min)")
        self.assertEqual(t("inc.resolved.body", title="Disk", duration="5 min", since="X"),
                         "Disk is back to normal.\n\nOpen for: 5 min (since X)")
        self.assertEqual(t("approval.valid_until", time="12:30"), "Valid until 12:30.")
        self.assertEqual([incidents.duration_text(x, t) for x in (5, 300, 3600, 3660, 86400, 90000)],
                         ["5 s", "5 min", "1 h", "1 h 1 min", "1 d", "1 d 1 h"])
        self.assertEqual(channels.ICON, {"info": "ℹ️", "warning": "🟠", "critical": "🔴", "resolved": "🟢"})
        m = channels.Message("Disk full", "body", "critical", host="h")
        self.assertEqual(m.text(), "🔴 Disk full\n\nbody\n\n— h · ai-playbooks")

    def test_incident_messages_in_each_language(self):
        want = {"tr": ("ÇÖZÜLDÜ: Disk (5 dk sonra)", "normale döndü"),
                "de": ("GELÖST: Disk (nach 5 Min.)", "wieder normal"),
                "es": ("RESUELTO: Disk (tras 5 min)", "vuelto a la normalidad"),
                "en": ("RESOLVED: Disk (after 5 min)", "back to normal")}
        for lang, (title, body) in want.items():
            self.s.aipb("language", "set", lang)
            sent = []

            def send(chans, ti, bo, sev, src):
                sent.append((ti, bo))
                return {c: "ok" for c in chans}
            path = os.path.join(self.s.dir, f"inc-{lang}.json")
            with self.inproc():
                incidents.update("k", False, title="Disk", channels=["x"], state_file=path, send=send, now=T0)
                incidents.update("k", False, title="Disk", channels=["x"], state_file=path, send=send,
                                 now=T0 + 1800)
                incidents.update("k", True, title="Disk", channels=["x"], state_file=path, send=send,
                                 now=T0 + 300 + 1800 - 1800)
            self.assertEqual(sent[-1][0], title, lang)
            self.assertIn(body, sent[-1][1], lang)

    def test_reminder_and_escalation_are_translated(self):
        self.s.aipb("language", "set", "tr")
        sent = []
        path = os.path.join(self.s.dir, "inc.json")

        def send(chans, ti, bo, sev, src):
            sent.append((ti, bo))
            return {c: "ok" for c in chans}
        with self.inproc():
            incidents.update("k", False, title="Disk", severity="warning", channels=["x"], state_file=path,
                             send=send, now=T0)
            incidents.update("k", False, title="Disk", severity="critical", channels=["x"], state_file=path,
                             send=send, now=T0 + 60)
            incidents.update("k", False, title="Disk", severity="critical", channels=["x"], state_file=path,
                             send=send, now=T0 + 3600)
        self.assertTrue(sent[1][0].startswith("KÖTÜLEŞTİ: Disk"))
        self.assertTrue(sent[2][0].startswith("HÂLÂ AÇIK: Disk"))
        self.assertIn("bir sonraki hatırlatma", sent[2][1])

    def test_quiet_digest_and_quiet_command_in_turkish_german_spanish(self):
        self.telegram()
        core_env = read(self.core_env).replace("TIMEZONE=" + [l for l in read(self.core_env).splitlines()
                                                              if l.startswith("TIMEZONE=")][0][9:], "TIMEZONE=UTC")
        with open(self.core_env, "w") as f:
            f.write(core_env)
        expect = {"tr": ("Sessiz saatler 22:00-08:00", "2 mesaj tutuldu (22:00-08:00)", "Özet: sen yokken 2 mesaj", "uyarı"),
                  "de": ("Ruhige Stunden 22:00-08:00", "2 Nachrichten in den ruhigen Stunden", "Zusammenfassung: 2 Nachrichten", "Warnung"),
                  "es": ("Horas de silencio 22:00-08:00", "2 mensajes retenidos", "Resumen: 2 mensajes", "aviso")}
        day = [calendar.timegm((2026, 5, 1, 23, 0, 0)), calendar.timegm((2026, 5, 2, 8, 0, 0))]
        for lang, (qset, head, title, sev) in expect.items():
            self.s.aipb("language", "set", lang)
            self.assertIn(qset, self.s.aipb("quiet", "set", "22:00", "08:00").stdout)
            self.tg.requests.clear() if hasattr(self.tg, "requests") else None
            before = len(self.sent())
            for ti, sv in (("a", "warning"), ("b", "info")):
                self.s.aipb("notify", "--channels", "telegram", "--title", ti, "--severity", sv,
                            env={"AIPB_NOW": str(day[0])})
            self.s.aipb("notify-flush", env={"AIPB_NOW": str(day[1])})
            digest = self.sent()[before:]
            self.assertEqual(len(digest), 1, lang)
            self.assertIn(head, digest[0], lang)
            self.assertIn(title, digest[0], lang)
            self.assertIn(sev, digest[0], lang)

    def test_quiet_digest_english_unchanged(self):
        self.telegram()
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.s.aipb("notify", "--channels", "telegram", "--title", "a", env={"AIPB_NOW": str(calendar.timegm((2026, 5, 1, 23, 0, 0)))})
        self.s.aipb("notify-flush", env={"AIPB_NOW": str(calendar.timegm((2026, 5, 2, 8, 0, 0)))})
        text = self.sent()[0]
        self.assertTrue(text.startswith("ℹ️ Digest: 1 message while you were away"))
        self.assertIn("1 message held during quiet hours (22:00-08:00).", text)
        self.assertIn("info: a", text)

    def test_channel_test_message_and_hint(self):
        self.telegram()
        out = self.s.aipb("channel", "test", "telegram").stdout
        self.assertIn("aipb legend", out)
        self.assertIn("Test from AI Playbooks", self.sent()[0])
        self.s.aipb("language", "set", "de")
        self.s.aipb("channel", "test", "telegram")
        self.assertIn("Test von AI Playbooks", self.sent()[1])
        self.assertIn("Du musst nichts weiter tun", self.sent()[1])


class Approvals(Base):
    def test_approval_texts_follow_the_language(self):
        os.environ.update(self.s.env)
        try:
            from aipb import approvals
            self.s.aipb("install", APPROVER)
            self.telegram()
            self.s.aipb("language", "set", "tr")
            t0 = datetime.datetime(2026, 12, 7, 12, 0, tzinfo=datetime.timezone.utc)
            rid = approvals.request("approver", "journal-vacuum", "Temizle?", "1 GB.", now=t0)
            msg = self.tg.calls("sendMessage")[0]
            self.assertIn("Geçerlilik:", msg["text"])
            labels = [b["text"] for b in msg["reply_markup"]["inline_keyboard"][0]]
            self.assertEqual(labels, ["✅ Onayla", "⏳ Sonra"])
            self.tg.press(f"{rid}.a")
            approvals.poll(now=t0 + datetime.timedelta(minutes=5))
            self.assertRegex(self.tg.messages[101]["text"], r"onaylandı")
        finally:
            for k in [k for k in os.environ if k.startswith("AIPB_")]:
                del os.environ[k]

    def test_approval_english_unchanged(self):
        os.environ.update(self.s.env)
        try:
            from aipb import approvals
            self.s.aipb("install", APPROVER)
            self.telegram()
            t0 = datetime.datetime(2026, 12, 7, 12, 0, tzinfo=datetime.timezone.utc)
            approvals.request("approver", "journal-vacuum", "Vacuum?", "", now=t0)
            msg = self.tg.calls("sendMessage")[0]
            self.assertRegex(msg["text"], r"Valid until \d\d:\d\d\.")
            self.assertEqual([b["text"] for b in msg["reply_markup"]["inline_keyboard"][0]], ["✅ Approve", "⏳ Later"])
        finally:
            for k in [k for k in os.environ if k.startswith("AIPB_")]:
                del os.environ[k]


class Icons(Base):
    def first(self):
        self.s.aipb("notify", "--channels", "telegram", "--title", "T", "--severity", "critical")
        return self.sent()[-1].splitlines()[0]

    def test_default_then_styles_and_overrides(self):
        self.telegram()
        self.assertEqual(self.first(), "🔴 T")
        self.s.aipb("icons", "style", "plain")
        self.assertEqual(self.first(), "[CRITICAL] T")
        self.s.aipb("icons", "style", "off")
        self.assertEqual(self.first(), "T")
        self.s.aipb("icons", "set", "critical", "🚨")
        self.assertEqual(self.first(), "🚨 T")
        self.s.aipb("icons", "style", "default")
        self.assertEqual(self.first(), "🚨 T")
        self.assertIn("ℹ️", self.s.aipb("icons", "show").stdout)
        self.s.aipb("icons", "reset")
        self.assertEqual(self.first(), "🔴 T")
        self.assertNotIn("ICON", read(self.core_env))

    def test_plain_tags_are_translated_and_validation(self):
        self.s.aipb("language", "set", "tr")
        self.s.aipb("icons", "style", "plain")
        with self.inproc():
            self.assertEqual(style.icon("warning"), "[UYARI]")
            self.assertEqual(style.icon("resolved"), "[TAMAM]")
        for bad in (("set", "bogus", "x"), ("set", "info", "x" * 40), ("style", "weird"), ("set", "info"),
                    ("show", "extra")):
            self.assertNotEqual(self.s.aipb("icons", *bad, check=False).returncode, 0, bad)

    def test_email_subject_uses_the_same_icon(self):
        self.s.aipb("icons", "set", "warning", "(!)")
        with self.inproc():
            import email
            from unittest import mock
            sent = []

            class FakeSMTP:
                def __init__(self, *a, **k):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                esmtp_features = {}

                def ehlo_or_helo_if_needed(self):
                    pass

                def login(self, *a):
                    pass

                def send_message(self, m):
                    sent.append(m)
            cfg = {"SMTP_HOST": "h", "SMTP_PORT": "465", "SMTP_SECURITY": "ssl", "SMTP_USER": "a@b.c",
                   "SMTP_PASSWORD": "p", "MAIL_TO": "d@e.f"}
            with mock.patch("smtplib.SMTP_SSL", FakeSMTP):
                channels.Email(cfg).send(channels.Message("Disk", "b", "warning", host="srv"))
            self.assertEqual(sent[0]["Subject"], "(!) [srv] Disk")
            self.s.aipb("icons", "style", "off")
            self.s.aipb("icons", "set", "warning", "")
            with mock.patch("smtplib.SMTP_SSL", FakeSMTP):
                channels.Email(cfg).send(channels.Message("Disk", "b", "warning", host="srv"))
            self.assertEqual(sent[1]["Subject"], "[srv] Disk")
            del email

    def test_legend_reads_current_settings_in_the_users_language(self):
        out = self.s.aipb("legend").stdout.splitlines()
        self.assertEqual(out, ["🔴 Critical: needs you now", "🟠 Warning: worth a look soon",
                               "🟢 Resolved: the problem is over", "ℹ️ Info: for your information"])
        self.s.aipb("language", "set", "tr")
        self.s.aipb("icons", "set", "critical", "🚨")
        out = self.s.aipb("legend").stdout.splitlines()
        self.assertEqual(out[0], "🚨 Kritik: şimdi ilgilenmen gerekiyor")
        self.assertEqual(len(out), 4)
        self.s.aipb("icons", "style", "plain")
        self.s.aipb("icons", "reset")
        self.s.aipb("icons", "style", "plain")
        self.assertEqual(self.s.aipb("legend").stdout.splitlines()[1], "[UYARI] Uyarı: yakında bakmaya değer")


class I18nCheckAndDoctor(Base):
    def put(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_check_core_playbook_and_all(self):
        r = self.s.aipb("i18n", "check")
        self.assertIn("All messages are translated", r.stdout)
        self.s.aipb("install", HELLO)
        pid = json.loads(read(os.path.join(self.s.root, "registry.json")))["playbooks"]
        pid = sorted(pid)[0]
        r = self.s.aipb("i18n", "check", pid, check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("messages/en.json is missing", r.stdout)
        cat = os.path.join(self.s.root, "playbooks", pid, "code", "messages")
        self.put(os.path.join(cat, "en.json"), {"a": "Hi {name}", "b": "Bye"})
        self.assertEqual(self.s.aipb("i18n", "check", pid).returncode, 0)  # English only is fine
        self.put(os.path.join(cat, "tr.json"), {"a": "Merhaba {ad}", "b": "Hoşça kal"})
        r = self.s.aipb("i18n", "check", pid, check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("must use exactly the placeholders", r.stdout)
        self.put(os.path.join(cat, "tr.json"), {"a": "Merhaba {name}", "b": "Hoşça kal"})
        r = self.s.aipb("i18n", "check", pid)
        self.assertIn("All messages are translated", r.stdout)
        self.assertEqual(self.s.aipb("i18n", "check", "--all").returncode, 0)
        self.assertNotEqual(self.s.aipb("i18n", "check", "nope", check=False).returncode, 0)

    def test_doctor_note_is_not_blocking(self):
        self.s.aipb("install", HELLO)
        pid = sorted(json.loads(read(os.path.join(self.s.root, "registry.json")))["playbooks"])[0]
        self.put(os.path.join(self.s.root, "playbooks", pid, "code", "messages", "en.json"), {"a": "x", "b": "y"})
        self.assertNotIn("not translated", self.s.aipb("doctor").stdout)       # English: nothing to translate
        self.s.aipb("language", "set", "tr")
        r = self.s.aipb("doctor")                                      # exit code 0 although a note is printed
        self.assertIn("info: 2 message(s) are not translated to 'tr' yet; English is used", r.stdout)
        self.assertIn("All good.", r.stdout)
        self.put(os.path.join(self.s.root, "playbooks", pid, "code", "messages", "tr.json"), {"a": "x", "b": "y"})
        self.assertNotIn("not translated", self.s.aipb("doctor").stdout)
        info = json.loads(self.s.aipb("doctor", "--json").stdout)["info"]
        self.assertFalse([i for i in info if "not translated" in i])


FAKE = os.path.join(HERE, "helpers", "fake_claude")
ORIG_T, ORIG_B = "Disk 95% full", "See https://x.example/a at 10:30"
GOOD = "Disk %95 dolu\n-----\nhttps://x.example/a adresine bak, 10:30"


class AiTranslate(Base):
    def setUp(self):
        super().setUp()
        self.telegram()
        self.s.env.update(AIPB_AI_CMD=FAKE, FAKE_CLAUDE_ANSWER=GOOD)
        self.s.aipb("language", "set", "tr")
        self.s.aipb("language", "translate", "on")
        self.ai_log = os.path.join(self.s.root, "logs", "ai.log")

    def calls(self):
        return len(read(self.ai_log).splitlines()) if os.path.exists(self.ai_log) else 0

    def notify(self, severity="warning", env=None):
        return self.s.aipb("notify", "--channels", "telegram", "--title", ORIG_T, "--body", ORIG_B,
                           "--severity", severity, env=env)

    def test_toggle_and_hint(self):
        self.assertIn("AI_TRANSLATE=on", read(self.core_env))
        self.assertIn("translate off", self.s.aipb("language", "show").stdout)
        self.s.aipb("language", "translate", "off")
        self.assertIn("AI_TRANSLATE=off", read(self.core_env))
        self.assertIn("translate on", self.s.aipb("language", "show").stdout)
        self.assertNotEqual(self.s.aipb("language", "translate", "maybe", check=False).returncode, 0)

    def test_translated_and_cached(self):
        self.notify()
        self.assertIn("Disk %95 dolu", self.sent()[0])
        self.assertIn("adresine bak", self.sent()[0])
        self.assertEqual(self.calls(), 1)
        self.notify(env={"FAKE_CLAUDE_MODE": "fail"})       # same text: cache, the AI is not asked again
        self.assertEqual(self.calls(), 1)
        self.assertEqual(self.sent()[1], self.sent()[0])
        cache = json.loads(read(os.path.join(self.s.root, "state", "translate-cache.json")))
        self.assertEqual(len(cache), 1)

    def test_every_failure_sends_the_original(self):
        bad = {"fail": {"FAKE_CLAUDE_MODE": "fail"}, "empty": {"FAKE_CLAUDE_MODE": "empty"},
               "lost url": {"FAKE_CLAUDE_ANSWER": "Disk %95 dolu\n-----\nadrese bak, 10:30"},
               "lost number": {"FAKE_CLAUDE_ANSWER": "Disk dolu\n-----\nhttps://x.example/a 10:30"},
               "too long": {"FAKE_CLAUDE_ANSWER": GOOD + " " + "x" * 500},
               "no body": {"FAKE_CLAUDE_ANSWER": "Disk %95 dolu https://x.example/a 10:30"}}
        for name, env in bad.items():
            self.notify(env=env)
            self.assertIn("Disk 95% full", self.sent()[-1], name)
            self.assertIn("See https://x.example/a", self.sent()[-1], name)
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "state", "translate-cache.json")))

    def hang(self, severity, **cfg):
        import time
        with open(self.core_env, "a") as f:
            f.write("".join(f"{k}={v}\n" for k, v in cfg.items()))
        t0 = time.time()
        self.s.aipb("notify", "--channels", "telegram", "--title", ORIG_T, "--severity", severity,
                    env={"FAKE_CLAUDE_MODE": "sleep", "FAKE_CLAUDE_SLEEP": "60"})
        self.assertLess(time.time() - t0, 30)
        self.assertIn(ORIG_T, self.sent()[-1])
        self.assertIn("reason=timeout", read(self.ai_log))
        return read(self.ai_log)

    def test_hang_is_cut_and_critical_still_goes_out(self):
        self.hang("critical", AI_TRANSLATE_TIMEOUT_CRITICAL="2", AI_TRANSLATE_TIMEOUT="50")
        self.assertIn("🔴 Disk 95% full", self.sent()[-1])

    def test_normal_timeout_is_its_own_setting(self):
        self.hang("warning", AI_TRANSLATE_TIMEOUT="2", AI_TRANSLATE_TIMEOUT_CRITICAL="50")

    def test_timeout_defaults_and_limits(self):
        from aipb import translate
        L = type("L", (), {"core_env": self.core_env})()
        with open(self.core_env, "a") as f:
            f.write("AI_TRANSLATE_TIMEOUT=999\nAI_TRANSLATE_TIMEOUT_CRITICAL=abc\n")
        saved = os.environ.pop("AIPB_TEST", None)
        try:
            self.assertEqual(translate._timeout(L, False), 60)   # out of range -> default
            self.assertEqual(translate._timeout(L, True), 30)
        finally:
            if saved:
                os.environ["AIPB_TEST"] = saved

    def test_off_and_english_never_call_the_ai(self):
        self.s.aipb("language", "translate", "off")
        self.notify()
        self.assertIn("Disk 95% full", self.sent()[-1])
        self.s.aipb("language", "translate", "on")
        self.s.aipb("language", "set", "en")
        self.notify()
        self.assertEqual(self.calls(), 0)
        self.s.aipb("language", "set", "tr")
        self.s.aipb("channel", "test", "telegram")           # core test texts are never sent to the AI
        self.assertEqual(self.calls(), 0)


if __name__ == "__main__":
    unittest.main()
