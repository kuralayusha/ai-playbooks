"""C4 shared status: summary.json helper, status rows, stale flag."""
import calendar
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from test_core import HELLO, Sandbox, read, write  # noqa: E402
from aipb import summary  # noqa: E402
from aipb.util import AipbError  # noqa: E402


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi", HISTORY="summary", TOKEN="x"))
        self.pdir = os.path.join(self.s.root, "playbooks", "hello")
        self.saved = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        self.s.cleanup()

    def row(self, **env):
        return json.loads(self.s.aipb("status", "--json", env=env).stdout)[0]

    def test_no_summary_means_none(self):
        self.assertIsNone(self.row()["summary"])
        self.assertNotIn("[", self.s.aipb("status").stdout)

    def test_write_helper(self):
        os.environ.update(AIPB_PLAYBOOK_DIR=self.pdir, AIPB_TEST="1", AIPB_NOW=str(calendar.timegm((2026, 5, 1, 12, 0, 0))))
        rec = summary.write("warn", "disk 91%\n  and  growing")
        self.assertEqual(rec, {"status": "warn", "line": "disk 91% and growing", "updated": "2026-05-01T12:00:00+00:00"})
        self.assertEqual(json.loads(read(os.path.join(self.pdir, "summary.json"))), rec)
        self.assertEqual([f for f in os.listdir(self.pdir) if f.startswith(".tmp-")], [])  # atomic, no leftovers
        long = summary.write("ok", "x" * 300)["line"]
        self.assertEqual(len(long), 120)
        self.assertTrue(long.endswith("…"))

    def test_write_validates(self):
        os.environ.update(AIPB_PLAYBOOK_DIR=self.pdir)
        with self.assertRaises(AipbError):
            summary.write("fine", "x")
        os.environ.pop("AIPB_PLAYBOOK_DIR")
        with self.assertRaises(AipbError):
            summary.write("ok", "x")
        with tempfile.TemporaryDirectory() as d:  # explicit folder works without the env var
            summary.write("problem", "x", playbook_dir=d)
            self.assertEqual(summary.read(d)["status"], "problem")

    def test_status_rows_and_text(self):
        write(os.path.join(self.pdir, "summary.json"),
              json.dumps({"status": "problem", "line": "2 of 5 sites down", "updated": "2026-05-01T12:00:00+00:00"}))
        now = calendar.timegm((2026, 5, 2, 12, 0, 0))
        r = self.row(AIPB_NOW=str(now))
        self.assertEqual(r["summary"], {"status": "problem", "line": "2 of 5 sites down",
                                        "updated": "2026-05-01T12:00:00+00:00", "stale": False})
        self.assertEqual(r["id"], "hello")
        out = self.s.aipb("status", env={"AIPB_NOW": str(now)}).stdout
        self.assertIn("[problem] 2 of 5 sites down", out)
        self.assertNotIn("stale", out)
        out = self.s.aipb("status", "hello", env={"AIPB_NOW": str(now)}).stdout
        self.assertIn("2 of 5 sites down", out)
        self.assertEqual(json.loads(self.s.aipb("list", "--json").stdout)[0]["id"], "hello")

    def test_stale_after_three_days(self):
        write(os.path.join(self.pdir, "summary.json"),
              json.dumps({"status": "ok", "line": "fine", "updated": "2026-05-01T12:00:00+00:00"}))
        edge = calendar.timegm((2026, 5, 4, 12, 0, 0))
        self.assertFalse(self.row(AIPB_NOW=str(edge))["summary"]["stale"])
        self.assertTrue(self.row(AIPB_NOW=str(edge + 1))["summary"]["stale"])
        out = self.s.aipb("status", env={"AIPB_NOW": str(edge + 86400)}).stdout
        self.assertIn("[ok] fine (stale)", out)

    def test_bad_files_are_tolerated(self):
        p = os.path.join(self.pdir, "summary.json")
        write(p, "{not json")
        self.assertIsNone(self.row()["summary"])
        write(p, json.dumps({"status": "great", "line": "a\nb", "updated": "yesterday"}))
        s = self.row()["summary"]
        self.assertEqual((s["status"], s["line"], s["stale"]), ("unknown", "a b", True))
        write(p, json.dumps(["list"]))
        self.assertIsNone(self.row()["summary"])

    def test_summary_file_goes_with_the_playbook(self):
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi", HISTORY="summary", TOKEN="x"))
        write(os.path.join(self.pdir, "summary.json"), json.dumps({"status": "ok", "line": "x", "updated": ""}))
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertFalse(os.path.exists(self.pdir))
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")


if __name__ == "__main__":
    unittest.main()
