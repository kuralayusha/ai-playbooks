"""Schedule calendar API: every cron line, AI overlap / night / limit notes as attention-level information only."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv, REPO  # noqa: E402


def pb(name):
    return os.path.join(REPO, "playbooks", name)


class CalendarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        s = cls.env.s
        for pid in ("bills-deadlines", "expiry-watch", "follow-up"):
            s.aipb("install", pb(pid), "--answers", s.answers(CHANNELS="telegram"))
        s.aipb("schedule", "set", "bills-deadlines", "30 2 * * 1-5")
        s.aipb("schedule", "set", "expiry-watch", "23 2 * * *")
        s.aipb("schedule", "set", "follow-up", "0 13 * * *")
        cls.p = cls.env.start()
        cls.auth = cls.env.login()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def get(self):
        st, d = self.env.jget("/api/schedule", cookie=self.auth["cookie"])
        self.assertEqual(st, 200)
        return d

    def row(self, d, pid):
        return next(r for r in d["playbooks"] if r["id"] == pid)

    def test_needs_a_session_and_is_read_only(self):
        self.assertEqual(self.env.jget("/api/schedule")[0], 401)
        st = self.env.req("POST", "/api/schedule", body={}, cookie=self.auth["cookie"], headers={"X-CSRF-Token": self.auth["csrf"]})[0]
        self.assertIn(st, (404, 405))

    def test_every_cron_line_and_its_days(self):
        d = self.get()
        self.assertEqual(len(d["dates"]), 7)
        self.assertEqual({r["id"] for r in d["playbooks"]}, {"hello", "bills-deadlines", "expiry-watch", "follow-up"})
        b = self.row(d, "bills-deadlines")
        self.assertEqual((b["cron"], b["times"], b["runs_per_day"], b["source"]), ("30 2 * * 1-5", ["02:30"], 1, "override"))
        self.assertEqual(b["per_hour"][2], 1)
        weekdays = [1 if dow <= 5 else 0 for dow in d["dow"]]
        self.assertEqual([1 if x else 0 for x in b["days"]], weekdays)
        h = self.row(d, "hello")
        self.assertTrue(h["frequent"])
        self.assertEqual(h["times"], [])
        self.assertEqual(sum(h["per_hour"]), h["runs_per_day"])

    def test_overlap_and_night_notes_are_attention_level_only(self):
        d = self.get()
        kinds = {n["kind"] for n in d["notes"]}
        self.assertIn("ai_overlap", kinds)
        self.assertIn("night_crowded", kinds)
        ov = next(n for n in d["notes"] if n["kind"] == "ai_overlap")
        self.assertEqual({ov["playbook"], ov["other"]}, {"bills-deadlines", "expiry-watch"})
        self.assertEqual(len([n for n in d["notes"] if n["kind"] == "ai_overlap"]), 1)   # one note per pair, not two
        self.assertTrue(all(n["level"] == "warn" for n in d["notes"]))
        self.assertNotIn("follow-up", next(n for n in d["notes"] if n["kind"] == "night_crowded")["ids"])

    def test_pause_removes_a_playbook_from_the_notes(self):
        self.env.s.aipb("pause", "expiry-watch")
        try:
            d = self.get()
            self.assertEqual([n for n in d["notes"] if n["kind"] in ("ai_overlap", "night_crowded")], [])
            self.assertTrue(self.row(d, "expiry-watch")["paused"])
        finally:
            self.env.s.aipb("resume", "expiry-watch")

    def test_limit_note(self):
        core = os.path.join(self.env.root, "config", "core.env")
        text = open(core).read()
        try:
            open(core, "w").write(text.rstrip("\n") + "\nAI_DAILY_CALLS=1\n")
            d = self.get()
            n = next(n for n in d["notes"] if n["kind"] == "over_limit")
            self.assertEqual((n["limit"], n["level"]), (1, "warn"))
            self.assertGreater(n["runs"], 1)
        finally:
            open(core, "w").write(text)
        self.assertFalse([n for n in self.get()["notes"] if n["kind"] == "over_limit"])

    def test_nothing_is_changed_by_looking(self):
        reg = os.path.join(self.env.root, "registry.json")
        cron = lambda: self.env.s.aipb("schedule", "show", "bills-deadlines").stdout  # noqa: E731
        before = (open(reg).read(), cron())
        self.get()
        self.assertEqual((open(reg).read(), cron()), before)


if __name__ == "__main__":
    unittest.main()
