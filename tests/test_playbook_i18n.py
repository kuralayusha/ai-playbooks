"""Translations of self-check and expiry-watch: catalogs are complete, and the real `aipb run` uses them.

The real run goes through a sandbox install and MockHTTP (ntfy). LANGUAGE lives in config/core.env.
"""
import datetime
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import i18n  # noqa: E402

EXPIRY = os.path.join(REPO, "playbooks", "expiry-watch")
SELF = os.path.join(REPO, "playbooks", "self-check")
T0 = 1_800_000_000  # 2027-01-15 08:00 UTC


class Catalogs(unittest.TestCase):
    def test_catalogs_are_complete_and_consistent(self):
        for pdir in (EXPIRY, SELF):
            self.assertEqual(i18n.check(pdir), [], pdir)

    def test_every_playbook_has_pitch_and_customize(self):
        for pdir in (EXPIRY, SELF):
            m = json.loads(read(os.path.join(pdir, "playbook.json")))
            self.assertTrue(m["pitch"].strip(), pdir)
            self.assertTrue(4 <= len(m["customize"]) <= 6, pdir)


class RealRun(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["TZ"] = "UTC"
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="i18n-topic"))
        day = (datetime.datetime.fromtimestamp(T0, datetime.timezone.utc).date() + datetime.timedelta(days=5)).isoformat()
        self.s.aipb("install", EXPIRY, "--answers", self.s.answers(CHANNELS="ntfy", MANUAL=f"passport={day}"))
        self.pdir = os.path.join(self.s.root, "playbooks", "expiry-watch")
        self.core_env = os.path.join(self.s.root, "config", "core.env")

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def language(self, code):
        lines = [x for x in read(self.core_env).splitlines() if not x.startswith("LANGUAGE=")]
        write(self.core_env, "\n".join(lines + [f"LANGUAGE={code}"]) + "\n")

    def run_once(self):
        self.http.requests.clear()
        self.s.aipb("run", "expiry-watch", env={"EXPIRY_NOW": str(T0)})
        # a second run on the same day never repeats a warning, so each test makes its own sandbox
        return [r["json"] for r in self.http.requests if r["path"] == "/"]

    def test_english_by_default(self):
        sent = self.run_once()
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["title"].endswith("passport: 5 days left"), sent[0]["title"])
        self.assertIn("What to do:", sent[0]["message"])

    def test_turkish_through_core_env(self):
        self.language("tr")
        sent = self.run_once()
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["title"].endswith("passport: 5 gün kaldı"), sent[0]["title"])
        self.assertIn("Ne yapmalı:", sent[0]["message"])
        self.assertNotIn("What to do", sent[0]["message"])

    def test_broken_translation_falls_back_to_english(self):
        self.language("tr")
        path = os.path.join(self.pdir, "code", "messages", "tr.json")
        cat = json.loads(read(path))
        cat["band.title.left"] = "{what}: {gone} kaldı"        # placeholder that does not exist
        write(path, json.dumps(cat, ensure_ascii=False))
        sent = self.run_once()
        self.assertTrue(sent[0]["title"].endswith(" left"), sent[0]["title"])   # English template for that message
        self.assertIn("Ne yapmalı:", sent[0]["message"])                 # the rest stays Turkish

    def test_user_wording_wins(self):
        self.language("tr")
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"band.title.left": "{what} -> {left}"}))
        sent = self.run_once()
        self.assertTrue(sent[0]["title"].endswith("passport -> 5 gün"), sent[0]["title"])


if __name__ == "__main__":
    unittest.main()
