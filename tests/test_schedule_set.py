"""`aipb schedule set|show`: validation, journaled cron change, override kept by settings changes and updates."""
import datetime
import json
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from aipb import schedule  # noqa: E402
from aipb.util import AipbError  # noqa: E402
from test_core import HELLO, Sandbox, read, write  # noqa: E402


class CronMathTests(unittest.TestCase):
    def test_accepts_normal_expressions(self):
        for spec in ("* * * * *", "*/15 * * * *", "30 8 * * 1-5", "0 0 1 jan *", "5,35 7-9 * * mon-fri", "0 3 * * 7",
                     "10-50/20 * * * *", "0 0 29 2 *"):
            schedule.parse_cron(spec)

    def test_rejects_bad_expressions_with_a_reason(self):
        for spec in ("", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *",
                     "* * * * 8", "*/0 * * * *", "5-1 * * * *", "a * * * *", "@daily", "1,,2 * * * *", "?  * * * *",
                     "1/x * * * *"):
            with self.assertRaises(AipbError, msg=spec):
                schedule.parse_cron(spec)

    def test_next_runs(self):
        t0 = datetime.datetime(2026, 12, 9, 7, 58, 30)  # a Wednesday
        got = schedule.next_runs("30 8 * * 1-5", 3, t0)
        self.assertEqual([d.isoformat(" ", "minutes") for d in got],
                         ["2026-12-09 08:30", "2026-12-10 08:30", "2026-12-11 08:30"])
        self.assertEqual(schedule.next_runs("30 8 * * 1-5", 1, datetime.datetime(2026, 12, 11, 9, 0))[0].isoformat(" ", "minutes"),
                         "2026-12-14 08:30")  # the weekend is skipped
        self.assertEqual([d.minute for d in schedule.next_runs("*/20 * * * *", 3, t0)], [0, 20, 40])
        # day-of-month and weekday both set: either matches (cron rule)
        got = schedule.next_runs("0 0 13 * fri", 3, datetime.datetime(2026, 12, 9, 0, 0))
        self.assertEqual([d.date().isoformat() for d in got], ["2026-12-11", "2026-12-13", "2026-12-18"])
        self.assertEqual(schedule.next_runs("0 0 31 2 *", 1, t0), [])

    def test_daily_times(self):
        self.assertEqual(schedule.daily_times("30 2,4 * * *"), [150, 270])


class ScheduleCommandTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi"))

    def tearDown(self):
        self.s.cleanup()

    def reg(self):
        return json.loads(read(os.path.join(self.s.root, "registry.json")))["playbooks"]["hello"]

    def line(self):
        return [l for l in self.s.crontab().splitlines() if l.endswith("ai-playbook:hello")]

    def show(self):
        return json.loads(self.s.aipb("schedule", "show", "hello", "--json").stdout)

    def test_show_default(self):
        info = self.show()
        self.assertEqual((info["cron"], info["source"], info["default_cron"]), ("*/15 * * * *", "default", "*/15 * * * *"))
        self.assertEqual(len(info["next_runs"]), 5)
        self.assertIn("own schedule", self.s.aipb("schedule", "show", "hello").stdout)

    def test_set_changes_cron_line_registry_and_is_reported(self):
        out = self.s.aipb("schedule", "set", "hello", "30  8 * * 1-5").stdout
        self.assertIn("30 8 * * 1-5", out)
        self.assertEqual(len(self.line()), 1)
        self.assertTrue(self.line()[0].startswith("30 8 * * 1-5 "))
        self.assertEqual(self.reg()["schedule_override"]["cron"], "30 8 * * 1-5")
        info = self.show()
        self.assertEqual((info["source"], info["cron"], info["default_cron"]), ("override", "30 8 * * 1-5", "*/15 * * * *"))
        self.assertIn("your schedule", self.s.aipb("schedule", "show", "hello").stdout)
        row = json.loads(self.s.aipb("api", "playbooks").stdout)["playbooks"][0]
        self.assertEqual(row["schedule"]["source"], "override")

    def test_invalid_and_impossible_are_refused_and_change_nothing(self):
        before = self.s.crontab()
        for spec in ("61 * * * *", "* * *", "0 0 31 2 *"):
            self.assertNotEqual(self.s.aipb("schedule", "set", "hello", spec, check=False).returncode, 0, spec)
        self.assertEqual(self.s.crontab(), before)
        self.assertNotIn("schedule_override", self.reg())
        self.assertNotEqual(self.s.aipb("schedule", "set", "hello", check=False).returncode, 0)
        self.assertNotEqual(self.s.aipb("schedule", "set", "nope", "* * * * *", check=False).returncode, 0)

    def test_reset_and_setting_the_default_clear_the_override(self):
        before = self.s.crontab()
        self.s.aipb("schedule", "set", "hello", "0 * * * *")
        self.assertIn("own schedule", self.s.aipb("schedule", "set", "hello", "--reset").stdout)
        self.assertEqual(self.s.crontab(), before)
        self.assertNotIn("schedule_override", self.reg())
        self.s.aipb("schedule", "set", "hello", "0 * * * *")
        self.s.aipb("schedule", "set", "hello", "*/15 * * * *")  # the playbook's own value = no override
        self.assertNotIn("schedule_override", self.reg())
        self.assertEqual(self.s.crontab(), before)

    def test_override_survives_update_and_settings_change(self):
        self.s.aipb("schedule", "set", "hello", "0 6 * * *")
        newer = os.path.join(self.s.dir, "hello2")
        shutil.copytree(HELLO, newer)
        m = json.loads(read(os.path.join(newer, "playbook.json")))
        m["version"] = "0.2.0"
        m["schedule"]["cron"] = "*/5 * * * *"
        write(os.path.join(newer, "playbook.json"), json.dumps(m))
        self.s.aipb("update", newer)
        self.assertTrue(self.line()[0].startswith("0 6 * * * "))
        self.assertEqual(self.reg()["schedule_override"]["cron"], "0 6 * * *")
        self.assertEqual(self.show()["default_cron"], "*/5 * * * *")
        self.s.aipb("doctor")  # the cron line matches what is expected

    def test_override_survives_reconfigure(self):
        from test_events import Inproc
        self.s.aipb("schedule", "set", "hello", "0 6 * * *")
        with Inproc(self.s):
            from aipb import manager
            manager.reconfigure("hello", {"GREETING": "yo"})
        self.assertTrue(self.line()[0].startswith("0 6 * * * "))

    def test_playbook_without_schedule_cannot_be_rescheduled(self):
        d = os.path.join(self.s.dir, "nosched")
        shutil.copytree(HELLO, d)
        m = json.loads(read(os.path.join(d, "playbook.json")))
        m.update(id="nosched")
        del m["schedule"]
        write(os.path.join(d, "playbook.json"), json.dumps(m))
        self.s.aipb("install", d)
        r = self.s.aipb("schedule", "set", "nosched", "0 6 * * *", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no schedule", r.stderr)
        self.assertIn("no schedule", self.s.aipb("schedule", "show", "nosched").stdout)

    def test_warns_when_two_ai_playbooks_are_close(self):
        other = os.path.join(self.s.dir, "aiplay")
        shutil.copytree(HELLO, other)
        m = json.loads(read(os.path.join(other, "playbook.json")))
        m.update(id="aiplay", ai={"when": "daily"}, schedule={"cron": "0 2 * * *"})
        write(os.path.join(other, "playbook.json"), json.dumps(m))
        self.s.aipb("install", other)
        far = self.s.aipb("schedule", "set", "hello", "0 12 * * *").stdout
        self.assertNotIn("note:", far)
        mine = os.path.join(self.s.root, "playbooks", "hello", "code", "playbook.json")
        hm = json.loads(read(mine))
        hm["ai"] = {"when": "daily"}
        write(mine, json.dumps(hm))
        near = self.s.aipb("schedule", "set", "hello", "5 2 * * *").stdout
        self.assertIn("note:", near)
        self.assertIn("aiplay also uses the AI and runs at 02:00", near)
        self.assertEqual(len(self.line()), 1)  # still just the one line

    def test_uninstall_after_schedule_set_is_clean(self):
        self.s.cleanup()  # a real crontab is shared: no second install may be in it while this one is removed
        s2 = Sandbox()
        try:
            before = s2.snapshot()
            s2.aipb("init", "--scope", "user")
            s2.aipb("install", HELLO, "--answers", s2.answers(GREETING="hi"))
            s2.aipb("schedule", "set", "hello", "0 6 * * *")
            s2.aipb("uninstall", "--all", "--data", "delete")
            s2.aipb("doctor", "--verify-clean")
            self.assertEqual(s2.snapshot(), before)
        finally:
            s2.cleanup()


if __name__ == "__main__":
    unittest.main()
