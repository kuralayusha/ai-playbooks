"""`aipb api ...`: the read-only JSON surface. Shapes, no secrets anywhere, and it changes nothing."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from mocks import MockHTTP  # noqa: E402
from test_core import HELLO, Sandbox, read, write  # noqa: E402
from test_events import Inproc  # noqa: E402
from aipb import incidents  # noqa: E402

SECRETS = ("good-token", "sekret-value")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi", TOKEN="sekret-value", CHANNELS="telegram"))
        self.s.aipb("run", "hello")

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def api(self, *args, check=True):
        r = self.s.aipb("api", *args, check=check)
        return json.loads(r.stdout) if r.returncode == 0 else r

    def test_overview_ok_then_attention(self):
        o = self.api("overview")
        self.assertEqual((o["state"], o["attention"]), ("ok", []))
        self.assertEqual(o["playbooks"], {"total": 1, "paused": 0, "customized": 0})
        self.assertEqual(o["channels"]["configured"], ["telegram"])
        self.assertEqual(o["last_24h"]["notifications"]["total"], 1)  # hello sent one message when it ran
        self.assertEqual(o["last_24h"]["runs"], {"total": 1, "failed": 0})
        self.assertIn("used", o["ai"]["today"])
        self.s.aipb("run", "hello", env={"HELLO_EXIT": "2"}, check=False)
        o = self.api("overview")
        self.assertEqual(o["state"], "attention")
        self.assertEqual([a["kind"] for a in o["attention"]], ["run_failed"])
        self.s.aipb("pause", "hello")  # paused playbooks are the user's choice, not an alarm
        self.assertEqual(self.api("overview")["state"], "ok")
        self.assertEqual(self.api("overview")["playbooks"]["paused"], 1)

    def test_open_incident_shows_up(self):
        sf = os.path.join(self.s.root, "playbooks", "hello", "incidents.json")
        with Inproc(self.s):
            incidents.update("disk", False, title="Disk full", severity="critical", channels=["telegram"],
                             source="hello", state_file=sf, send=lambda *a, **k: {"telegram": "ok"})
        o = self.api("overview")
        self.assertEqual(o["state"], "attention")
        self.assertEqual(o["incidents_open"][0]["title"], "Disk full")
        self.assertEqual(self.api("playbooks")["playbooks"][0]["open_incidents"], 1)
        self.assertEqual(self.api("playbook", "hello")["incidents"][0]["key"], "disk")

    def test_playbooks_and_playbook(self):
        row = self.api("playbooks")["playbooks"][0]
        self.assertEqual((row["id"], row["paused"], row["last_rc"], row["route"]["mode"]), ("hello", False, 0, "on"))
        self.assertEqual(row["schedule"]["cron"], "*/15 * * * *")
        self.assertTrue(row["schedule"]["next_run"])
        d = self.api("playbook", "hello")
        by_key = {x["key"]: x for x in d["settings"]}
        self.assertEqual(by_key["GREETING"]["value"], "hi")
        self.assertEqual(by_key["TOKEN"], {"key": "TOKEN", "prompt": "", "required": False, "secret": True, "set": True})
        self.assertIn("HISTORY", by_key)
        self.assertEqual(d["schedule"]["source"], "default")
        self.assertTrue(d["events"])
        self.assertEqual(self.api("playbook", "nope", check=False).returncode, 1)

    def test_channels(self):
        ch = {c["id"]: c for c in self.api("channels")["channels"]}
        self.assertEqual(set(ch), {"email", "telegram", "ntfy", "webhook"})
        tg = ch["telegram"]
        self.assertTrue(tg["configured"])
        self.assertEqual(tg["used_by"], {"routes": ["hello"], "bundles": []})
        self.assertEqual(tg["notifications_7d"]["ok"], 1)
        self.assertTrue(tg["last_ok"])
        sett = {x["key"]: x for x in tg["settings"]}
        self.assertEqual(sett["CHAT_ID"]["value"], "4242")
        self.assertEqual(sett["BOT_TOKEN"], {"key": "BOT_TOKEN", "secret": True, "set": True})
        self.assertFalse(ch["ntfy"]["configured"])
        self.assertNotIn("settings", ch["ntfy"])

    def test_catalog_events_usage(self):
        cat = self.api("catalog")
        self.assertIn("uptime", {p["id"] for p in cat["playbooks"]})
        ev = self.api("events", "--kind", "notification", "--limit", "5")
        self.assertEqual(len(ev["events"]), 1)
        self.assertEqual(ev["settings"]["detail_days"], 30)
        self.assertGreater(ev["bytes"], 0)
        self.assertNotIn("rollups", ev)
        self.assertIn("rollups", self.api("events", "--rollups"))
        u = self.api("usage")
        self.assertIsNone(u["quota_remaining"])
        self.assertEqual(u["quota_note"], "usage.no_remaining")

    def test_no_secret_in_any_answer_and_nothing_changes(self):
        before = self.s.snapshot()
        out = ""
        for args in (["overview"], ["playbooks"], ["playbook", "hello"], ["channels"], ["catalog"], ["usage"],
                     ["events", "--limit", "500"], ["events", "--rollups"]):
            out += self.s.aipb("api", *args).stdout
        for secret in SECRETS:
            self.assertNotIn(secret, out)
        self.assertEqual(self.s.snapshot(), before)

    def test_values_that_look_like_secrets_are_masked(self):
        self.s.aipb("install", os.path.join(HERE, "fixtures", "hello"), check=False)
        cfg = os.path.join(self.s.root, "playbooks", "hello", "config.env")
        write(cfg, read(cfg) + "GREETING=password=hunter2hunter\n")
        d = self.api("playbook", "hello")
        self.assertNotIn("hunter2hunter", json.dumps(d))

    def test_bad_command(self):
        self.assertNotEqual(self.s.aipb("api", "nonsense", check=False).returncode, 0)
        self.assertNotEqual(self.s.aipb("api", "playbook", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
