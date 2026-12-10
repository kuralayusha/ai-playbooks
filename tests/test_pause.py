"""`aipb pause|resume`: a registry flag; runs are skipped, the cron line stays, status shows it, nothing is left behind."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_core import HELLO, Sandbox, read  # noqa: E402


class PauseTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi"))
        self.state = os.path.join(self.s.root, "playbooks", "hello", "state.json")

    def tearDown(self):
        self.s.cleanup()

    def reg(self):
        return json.loads(read(os.path.join(self.s.root, "registry.json")))["playbooks"]["hello"]

    def row(self):
        return json.loads(self.s.aipb("status", "hello", "--json").stdout)[0]

    def events(self, **kw):
        args = [x for k, v in kw.items() for x in (f"--{k}", v)]
        return json.loads(self.s.aipb("events", "--json", *args).stdout)

    def test_pause_skips_runs_and_keeps_cron(self):
        cron_before = self.s.crontab()
        out = self.s.aipb("pause", "hello").stdout
        self.assertIn("hello is paused", out)
        self.assertTrue(self.reg()["paused"])
        self.assertEqual(self.s.aipb("run", "hello").returncode, 0)
        self.assertFalse(os.path.exists(self.state))  # the entry file did not run
        self.assertEqual(self.s.crontab(), cron_before)
        row = self.row()
        self.assertTrue(row["paused"])
        self.assertEqual(row["summary"]["status"], "unknown")
        self.assertIn("Paused since", row["summary"]["line"])
        self.assertNotIn("(stale)", self.s.aipb("status", "hello").stdout)

    def test_manual_run_says_it_was_skipped(self):
        self.s.aipb("pause", "hello")
        self.assertIn("this run is skipped", self.s.aipb("run", "hello").stdout)

    def test_resume_runs_again_and_clears_the_line(self):
        self.s.aipb("pause", "hello")
        self.s.aipb("run", "hello")
        self.assertIn("runs again", self.s.aipb("resume", "hello").stdout)
        self.assertNotIn("paused", self.reg())
        self.assertIsNone(self.row()["summary"])  # the "paused" line is gone
        self.s.aipb("run", "hello")
        self.assertTrue(os.path.exists(self.state))
        self.assertFalse(self.row()["paused"])

    def test_idempotent_and_errors(self):
        self.s.aipb("pause", "hello")
        since = self.reg()["paused"]
        self.assertIn("already paused", self.s.aipb("pause", "hello").stdout)
        self.assertEqual(self.reg()["paused"], since)
        self.s.aipb("resume", "hello")
        self.assertIn("was not paused", self.s.aipb("resume", "hello").stdout)
        self.assertNotEqual(self.s.aipb("pause", "nope", check=False).returncode, 0)
        self.assertNotEqual(self.s.aipb("pause", "core-x", check=False).returncode, 0)

    def test_doctor_does_not_count_pause_as_a_problem_and_mentions_it(self):
        self.s.aipb("pause", "hello")
        r = self.s.aipb("doctor", "--json")
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"], data)
        self.assertTrue(any("paused since" in i for i in data["info"]))

    def test_events_record_pause_and_skipped_runs(self):
        self.s.aipb("pause", "hello")
        self.s.aipb("run", "hello")
        self.s.aipb("resume", "hello")
        statuses = [r["status"] for r in self.events(kind="run", source="hello")]
        self.assertEqual(statuses, ["resumed", "paused", "paused"])

    def test_uninstall_is_clean_while_paused(self):
        self.s.cleanup()  # a real crontab is shared: no second install may be in it while this one is removed
        s2 = Sandbox()
        try:
            before = s2.snapshot()
            s2.aipb("init", "--scope", "user")
            s2.aipb("install", HELLO, "--answers", s2.answers(GREETING="hi"))
            s2.aipb("pause", "hello")
            s2.aipb("uninstall", "--all", "--data", "delete")
            s2.aipb("doctor", "--verify-clean")
            self.assertEqual(s2.snapshot(), before)
        finally:
            s2.cleanup()


if __name__ == "__main__":
    unittest.main()
