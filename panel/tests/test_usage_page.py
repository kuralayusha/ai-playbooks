"""AI usage page API: three layers, never a remaining quota, no message text, provider cards only when a provider answers."""
import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv  # noqa: E402
from test_health_support import transcripts  # noqa: E402
from server import usagepage  # noqa: E402


class UsagePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        cls.p = cls.env.start()
        cls.auth = cls.env.login()
        cls.proj = tempfile.mkdtemp(prefix="cc-")
        transcripts(cls.proj)
        os.environ["AIPB_CLAUDE_PROJECTS"] = cls.proj
        now = datetime.datetime.now(datetime.timezone.utc)
        log = os.path.join(cls.env.root, "logs")
        os.makedirs(log, exist_ok=True)
        ts = lambda m: (now - datetime.timedelta(minutes=m)).isoformat(timespec="seconds")  # noqa: E731
        with open(os.path.join(log, "ai.log"), "w") as f:
            f.write(f"{ts(30)} source=uptime ok=1 duration=2.0s in=10 out=20 reason=ok\n"
                    f"{ts(20)} source=uptime ok=0 duration=4.0s in=10 out=0 reason=daily AI budget reached\n"
                    f"{ts(10)} source=server-watch ok=1 duration=3.0s in=10 out=20 reason=ok\n")
        os.makedirs(os.path.join(cls.env.root, "state"), exist_ok=True)
        with open(os.path.join(cls.env.root, "state", "ai-budget.json"), "w") as f:
            json.dump({"date": datetime.date.today().isoformat(), "calls": 7}, f)

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("AIPB_CLAUDE_PROJECTS", None)
        shutil.rmtree(cls.proj, ignore_errors=True)
        cls.env.close()

    def setUp(self):
        self.p.__dict__.pop("_usage_cache", None)

    def get(self):
        return self.env.jget("/api/usage", cookie=self.auth["cookie"])

    def test_needs_a_session(self):
        self.assertEqual(self.env.jget("/api/usage")[0], 401)

    def test_three_layers(self):
        st, u = self.get()
        self.assertEqual(st, 200)
        a = u["aipb"]
        self.assertEqual((a["today"]["used"], a["today"]["limit"]), (7, 200))
        self.assertEqual((a["last_7d"]["calls"], a["last_7d"]["failed"], a["last_7d"]["budget_reached"]), (3, 1, 1))
        self.assertEqual(a["last_7d"]["by_source"]["uptime"]["calls"], 2)
        c = u["claude_code"]
        self.assertTrue(c["available"])
        self.assertEqual(c["last_5h"]["output_tokens"], 1000)          # only the message from 1 h ago
        self.assertEqual(c["last_7d"]["output_tokens"], 1000 + 2000 + 3000 + 4000)
        self.assertEqual(len(u["limit_events"]), 1)
        self.assertAlmostEqual(u["limit_events"][0]["lasted_seconds"], 3 * 3600 + 40 * 60, delta=5)

    def test_never_a_remaining_quota_and_never_message_text(self):
        st, h, body = self.env.req("GET", "/api/usage", cookie=self.auth["cookie"])
        text = body.decode()
        self.assertNotIn("SECRET-PROMPT-TEXT", text)
        self.assertNotIn("alert('tx')", text)
        u = json.loads(text)
        self.assertIsNone(u["quota_remaining"])
        self.assertTrue(u["quota_note"])
        self.assertFalse([k for k in u if "remaining" in k and k != "quota_remaining"])

    def test_no_transcripts_means_a_plain_not_available(self):
        old = os.environ["AIPB_CLAUDE_PROJECTS"]
        os.environ["AIPB_CLAUDE_PROJECTS"] = os.path.join(self.proj, "does-not-exist")
        try:
            self.assertEqual(self.get()[1]["claude_code"], {"available": False})
        finally:
            os.environ["AIPB_CLAUDE_PROJECTS"] = old

    def test_provider_cards_only_when_a_provider_answers(self):
        from aipb import usage
        self.assertEqual(self.get()[1]["providers"], {})
        usage.PROVIDERS["dead"] = lambda L, now: {"available": False}
        usage.PROVIDERS["boom"] = lambda L, now: 1 / 0
        usage.PROVIDERS["org"] = lambda L, now: {"available": True, "spend": 12}
        try:
            self.p.__dict__.pop("_usage_cache", None)
            self.assertEqual(self.get()[1]["providers"], {"org": {"available": True, "spend": 12}})
        finally:
            for k in ("dead", "boom", "org"):
                usage.PROVIDERS.pop(k, None)

    def test_the_scan_is_cached_for_a_minute(self):
        from aipb import api
        calls = []
        real = api.usage_info
        api.usage_info = lambda L: (calls.append(1), real(L))[1]
        try:
            self.get(); self.get(); self.get()
            self.assertEqual(len(calls), 1)
            self.assertEqual(usagepage.TTL, 60.0)
        finally:
            api.usage_info = real


if __name__ == "__main__":
    unittest.main()
