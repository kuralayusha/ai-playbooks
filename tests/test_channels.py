"""Channels against mock services: delivery, formatting, limits, helpful errors, secrets never leaked."""
import email
import email.policy
import json
import os
import stat
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP, MockSMTP  # noqa: E402
from test_core import HELLO, Sandbox, read  # noqa: E402


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.s.aipb("init", "--scope", "user")

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def add(self, cid, **kv):
        return self.s.aipb("channel", "add", cid, "--answers", self.s.answers(**kv))

    def all_files_text(self):
        out = b""
        for base, _, files in os.walk(self.s.root):
            if "/secrets" in base:
                continue
            for f in files:
                out += read(os.path.join(base, f), "rb")
        return out

    # --- telegram -----------------------------------------------------------------------------

    def test_telegram_send_and_secret_storage(self):
        self.add("telegram", BOT_TOKEN="good-token", CHAT_ID="4242")
        sec = os.path.join(self.s.root, "secrets", "channel-telegram.env")
        self.assertEqual(stat.S_IMODE(os.stat(sec).st_mode), 0o600)
        self.assertNotIn("good-token", read(os.path.join(self.s.root, "config", "channel-telegram.env")))
        self.s.aipb("channel", "test", "telegram")
        req = self.http.requests[-1]
        self.assertEqual(req["path"], "/botgood-token/sendMessage")
        self.assertEqual(req["json"]["chat_id"], "4242")
        self.assertIn("Test from AI Playbooks", req["json"]["text"])
        self.assertNotIn(b"good-token", self.all_files_text())

    def test_telegram_bad_token_gives_hint_without_leaking_it(self):
        self.add("telegram", BOT_TOKEN="bad-token-123", CHAT_ID="4242")
        r = self.s.aipb("channel", "test", "telegram", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("BotFather", r.stderr)
        self.assertNotIn("bad-token-123", r.stderr + r.stdout)
        self.assertNotIn(b"bad-token-123", self.all_files_text())

    def test_telegram_chat_not_found_says_send_start(self):
        self.add("telegram", BOT_TOKEN="good-token", CHAT_ID="999")
        r = self.s.aipb("channel", "test", "telegram", check=False)
        self.assertIn("/start", r.stderr)

    def test_telegram_discover_after_secret_set(self):
        self.s.aipb("secret", "set", "channel-telegram", "BOT_TOKEN", env={"AIPB_SECRET_VALUE": "good-token"})
        out = self.s.aipb("channel", "discover", "telegram").stdout
        self.assertIn("CHAT_ID=4242", out)
        self.add("telegram", CHAT_ID="4242")  # token reused from `secret set`, never shown to the agent
        self.s.aipb("channel", "test", "telegram")

    def test_long_message_is_cut_to_telegram_limit(self):
        self.add("telegram", BOT_TOKEN="good-token", CHAT_ID="4242")
        self.s.aipb("notify", "--channels", "telegram", "--title", "Big", "--body", "x" * 9000)
        text = self.http.requests[-1]["json"]["text"]
        self.assertLessEqual(len(text), 4096)
        self.assertIn("(truncated)", text)
        self.assertTrue(text.rstrip().endswith("ai-playbooks"), "footer kept")

    # --- email ---------------------------------------------------------------------------------

    def test_email_delivery_with_utf8(self):
        smtp = MockSMTP()
        try:
            self.add("email", SMTP_HOST="127.0.0.1", SMTP_PORT=str(smtp.port), SMTP_SECURITY="none",
                     SMTP_USER="me@example.com", SMTP_PASSWORD="good-pass", MAIL_TO="you@example.com")
            self.s.aipb("notify", "--channels", "email", "--title", "Sunucu çöktü", "--body", "Disk dolu: %98",
                        "--severity", "critical")
            self.assertEqual(len(smtp.messages), 1)
            m = email.message_from_string(smtp.messages[0], policy=email.policy.default)
            self.assertIn("Sunucu çöktü", m["subject"])
            self.assertIn("🔴", m["subject"])
            self.assertEqual(m["to"], "you@example.com")
            self.assertIn("Disk dolu: %98", m.get_content())
        finally:
            smtp.close()

    def test_email_wrong_password_mentions_app_password(self):
        smtp = MockSMTP()
        try:
            self.add("email", SMTP_HOST="127.0.0.1", SMTP_PORT=str(smtp.port), SMTP_SECURITY="none",
                     SMTP_USER="me@example.com", SMTP_PASSWORD="wrong-pass-xyz", MAIL_TO="you@example.com")
            r = self.s.aipb("channel", "test", "email", check=False)
            self.assertIn("app password", r.stderr)
            self.assertNotIn("wrong-pass-xyz", r.stderr)
        finally:
            smtp.close()

    def test_email_unreachable_port_suggests_alternatives(self):
        self.add("email", SMTP_HOST="127.0.0.1", SMTP_PORT="1", SMTP_SECURITY="none",
                 SMTP_USER="me@example.com", SMTP_PASSWORD="p", MAIL_TO="you@example.com")
        r = self.s.aipb("channel", "test", "email", check=False)
        self.assertIn("587", r.stderr)

    # --- ntfy and webhooks -----------------------------------------------------------------------

    def test_ntfy_priority_and_utf8(self):
        self.add("ntfy", NTFY_SERVER=self.http.url, NTFY_TOPIC="aipb-secret-topic")
        self.s.aipb("notify", "--channels", "ntfy", "--title", "Çöktü", "--body", "ğüş", "--severity", "critical")
        j = self.http.requests[-1]["json"]
        self.assertEqual(j["topic"], "aipb-secret-topic")
        self.assertEqual(j["priority"], 5)
        self.assertIn("Çöktü", j["title"])
        self.assertEqual(j["message"], "ğüş")

    def test_webhook_formats(self):
        for fmt, key, limit in (("discord", "content", 2000), ("slack", "text", 3900)):
            self.add("webhook", WEBHOOK_URL=self.http.url + "/hook", WEBHOOK_FORMAT=fmt)
            self.s.aipb("notify", "--channels", "webhook", "--title", "T", "--body", "y" * 5000)
            self.assertLessEqual(len(self.http.requests[-1]["json"][key]), limit, fmt)
        self.add("webhook", WEBHOOK_URL=self.http.url + "/hook", WEBHOOK_FORMAT="generic")
        self.s.aipb("notify", "--channels", "webhook", "--title", "T", "--body", "b", "--severity", "resolved")
        j = self.http.requests[-1]["json"]
        self.assertEqual((j["source"], j["severity"], j["title"], j["body"]), ("ai-playbooks", "resolved", "T", "b"))

    def test_webhook_gone_gives_hint(self):
        self.add("webhook", WEBHOOK_URL=self.http.url + "/status/404")
        r = self.s.aipb("channel", "test", "webhook", check=False)
        self.assertIn("deleted", r.stderr)

    # --- sending to several channels ------------------------------------------------------------

    def test_one_broken_channel_does_not_block_the_others(self):
        self.add("telegram", BOT_TOKEN="bad-token", CHAT_ID="4242")
        self.add("ntfy", NTFY_SERVER=self.http.url, NTFY_TOPIC="t0pic-name")
        r = self.s.aipb("notify", "--channels", "telegram,ntfy", "--title", "x")
        self.assertIn("ntfy: ok", r.stdout)
        self.assertIn("telegram:", r.stdout)
        log = read(os.path.join(self.s.root, "logs", "notify.log"))
        self.assertIn("FAILED", log)
        self.assertNotIn("bad-token", log)

    def test_playbook_can_notify(self):
        self.add("telegram", BOT_TOKEN="good-token", CHAT_ID="4242")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="selam"))
        self.s.aipb("delivery", "route", "set", "hello", "--mode", "on", "--channels", "telegram")
        self.s.aipb("run", "hello")
        text = self.http.requests[-1]["json"]["text"]
        self.assertIn("Hello says selam", text)
        self.assertIn("çğüşöı", text)

    def test_validation(self):
        r = self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKN="x"), check=False)
        self.assertIn("BOT_TOKN", r.stderr)
        r = self.s.aipb("channel", "add", "email", "--answers", self.s.answers(SMTP_USER="a"), check=False)
        self.assertIn("gmail-app-password.md", r.stderr)
        r = self.s.aipb("channel", "add", "sms", check=False)
        self.assertIn("Unknown channel", r.stderr)
        r = self.s.aipb("channel", "add", "webhook", "--answers", self.s.answers(WEBHOOK_URL="ftp://x"),
                        check=False)
        self.assertIn("https://", r.stderr)

    def test_channel_files_removed_with_everything(self):
        before_root_exists = os.path.exists(self.s.root)
        self.add("telegram", BOT_TOKEN="good-token", CHAT_ID="4242")
        self.assertIn("configured", self.s.aipb("channel", "list").stdout)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertTrue(before_root_exists)
        self.assertFalse(os.path.exists(self.s.root))
        self.s.aipb("doctor", "--verify-clean")


if __name__ == "__main__":
    unittest.main()
