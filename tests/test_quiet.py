"""C3 quiet hours: critical bypass, midnight crossing, held cap, digest, flush timing, clean uninstall."""
import calendar
import datetime
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from mocks import MockHTTP  # noqa: E402
from test_core import Sandbox, read, write  # noqa: E402
from aipb import notify, quiet  # noqa: E402
from aipb.layout import Layout  # noqa: E402


def at(y, mo, d, h, mi=0):
    """Epoch seconds for a UTC wall time."""
    return calendar.timegm((y, mo, d, h, mi, 0))


class QuietBase(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        self.held = os.path.join(self.s.root, "state", "held.jsonl")
        self.set_tz("UTC")

    def set_tz(self, name):
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, "".join(f"TIMEZONE={name}\n" if l.startswith("TIMEZONE=") else l
                                for l in read(core_env).splitlines(True)))

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def notify(self, when, title="t", severity="info", *extra):
        return self.s.aipb("notify", "--channels", "telegram", "--title", title, "--severity", severity, *extra,
                           env={"AIPB_NOW": str(when)})

    def flush(self, when):
        return self.s.aipb("notify-flush", env={"AIPB_NOW": str(when)}, check=False)

    def sent_texts(self):
        return [r["json"]["text"] for r in self.http.requests if r["path"].endswith("/sendMessage")]

    def held_entries(self):
        if not os.path.exists(self.held):
            return []
        return [json.loads(l) for l in read(self.held).splitlines() if l and "title" in json.loads(l)]

    def inproc(self, when=None):
        """Run core code in this process against the sandbox root."""
        outer = self

        class Ctx:
            def __enter__(c):
                c.saved = dict(os.environ)
                os.environ.update(AIPB_ROOT=outer.s.root, AIPB_TEST="1", HOME=outer.s.home,
                                  AIPB_TELEGRAM_API=outer.s.env["AIPB_TELEGRAM_API"])
                if when is not None:
                    os.environ["AIPB_NOW"] = str(when)
                return c

            def __exit__(c, *a):
                os.environ.clear()
                os.environ.update(c.saved)
        return Ctx()


class QuietTests(QuietBase):
    def test_off_by_default(self):
        self.assertIn("off", self.s.aipb("quiet", "show").stdout)
        self.notify(at(2026, 5, 1, 3), "night")
        self.assertEqual(len(self.sent_texts()), 1)
        self.assertFalse(os.path.exists(self.held))

    def test_config_commands(self):
        core_env = os.path.join(self.s.root, "config", "core.env")
        before = read(core_env)
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.assertIn("QUIET_START=22:00", read(core_env))
        self.assertIn("22:00-08:00", self.s.aipb("quiet", "show").stdout)
        self.assertIn("OWNER=", read(core_env))  # other settings untouched
        self.assertIn("TIMEZONE=", read(core_env))
        self.assertNotEqual(self.s.aipb("quiet", "set", "25:00", "08:00", check=False).returncode, 0)
        self.assertNotEqual(self.s.aipb("quiet", "set", "22:00", check=False).returncode, 0)
        self.s.aipb("quiet", "set", "09:00", "09:00")  # equal = off
        self.assertIn("off", self.s.aipb("quiet", "show").stdout)
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.s.aipb("quiet", "off")
        self.assertIn("off", self.s.aipb("quiet", "show").stdout)
        self.assertEqual(set(l.split("=")[0] for l in read(core_env).split()),
                         set(l.split("=")[0] for l in before.split()) | {"QUIET_START", "QUIET_END"})

    def test_midnight_crossing_window(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        L = Layout(self.s.root)
        self.assertTrue(quiet.is_quiet(L, at(2026, 5, 1, 22, 0)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 5, 1, 23, 59)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 5, 2, 0, 0)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 5, 2, 7, 59)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 5, 2, 8, 0)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 5, 2, 12, 0)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 5, 2, 21, 59)))

    def test_same_day_window(self):
        self.s.aipb("quiet", "set", "13:00", "15:00")
        L = Layout(self.s.root)
        self.assertFalse(quiet.is_quiet(L, at(2026, 5, 1, 12, 59)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 5, 1, 13, 0)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 5, 1, 15, 0)))

    def test_timezone_and_dst(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.set_tz("Europe/Berlin")
        L = Layout(self.s.root)
        # Berlin is UTC+1 in January, UTC+2 in June: 21:30 UTC is 22:30 / 23:30 local (quiet);
        # 20:30 UTC is 21:30 local in January (not quiet) but 22:30 in June (quiet).
        self.assertTrue(quiet.is_quiet(L, at(2026, 1, 15, 21, 30)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 1, 15, 20, 30)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 6, 15, 20, 30)))
        self.assertTrue(quiet.is_quiet(L, at(2026, 6, 15, 5, 59)))    # 07:59 local
        self.assertFalse(quiet.is_quiet(L, at(2026, 6, 15, 6, 0)))    # 08:00 local
        # the day clocks go forward (2026-03-29 02:00 -> 03:00): 07:30 local is still quiet, 08:00 is not
        self.assertTrue(quiet.is_quiet(L, at(2026, 3, 29, 5, 30)))
        self.assertFalse(quiet.is_quiet(L, at(2026, 3, 29, 6, 0)))

    def test_unknown_timezone_falls_back_to_local_time(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.set_tz("Mars/Olympus")
        t = at(2026, 5, 1, 12)
        local = datetime.datetime.fromtimestamp(t)
        expect = local.hour >= 22 or local.hour < 8
        self.assertEqual(quiet.is_quiet(Layout(self.s.root), t), expect)

    def test_critical_bypasses_everything_else_is_held(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        night = at(2026, 5, 2, 3)
        for sev in ("info", "warning", "resolved"):
            r = self.notify(night, f"{sev} thing", sev)
            self.assertIn("telegram: held", r.stdout)
        self.assertEqual(self.sent_texts(), [])
        self.assertEqual([e["severity"] for e in self.held_entries()], ["info", "warning", "resolved"])
        r = self.notify(night, "disk full", "critical")
        self.assertIn("telegram: ok", r.stdout)
        self.assertEqual(len(self.sent_texts()), 1)
        self.assertIn("disk full", self.sent_texts()[0])
        self.assertEqual(len(self.held_entries()), 3)  # critical did not trigger a flush during quiet hours
        r = self.notify(night, "must see", "info", "--quiet-ok")
        self.assertIn("telegram: ok", r.stdout)
        self.assertEqual(len(self.held_entries()), 3)

    def test_held_file_is_private_and_notify_log_says_held(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.notify(at(2026, 5, 2, 3), "x")
        self.assertEqual(os.stat(self.held).st_mode & 0o777, 0o600)
        self.assertIn("held", read(os.path.join(self.s.root, "logs", "notify.log")))

    def test_digest_content_and_flush_timing(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        with self.inproc(at(2026, 5, 1, 23, 10)):
            notify.send(["telegram"], "Site slow", "api.example.com took 4s\nsecond line", "warning", source="uptime")
            notify.send(["telegram"], "Backup ok", "", "info", source="backup")
        with self.inproc(at(2026, 5, 2, 2, 0)):
            notify.send(["telegram"], "Site recovered", "back to normal", "resolved", source="uptime")
        self.assertEqual(len(self.held_entries()), 3)

        r = self.flush(at(2026, 5, 2, 7, 59))          # still quiet: nothing goes out
        self.assertIn("quiet", r.stdout)
        self.assertEqual(self.sent_texts(), [])
        self.assertEqual(len(self.held_entries()), 3)

        r = self.flush(at(2026, 5, 2, 8, 0))
        self.assertIn("sent: 3", r.stdout)
        texts = self.sent_texts()
        self.assertEqual(len(texts), 1)                 # ONE digest
        d = texts[0]
        self.assertIn("3 messages", d)
        self.assertIn("uptime: 2", d)
        self.assertIn("backup: 1", d)
        self.assertLess(d.index("backup: 1"), d.index("uptime: 2"))  # grouped, sorted by source
        for needle in ("Site slow", "api.example.com took 4s", "Site recovered", "Backup ok", "23:10", "02:00"):
            self.assertIn(needle, d)
        self.assertNotIn("second line", d)             # only the first line of each body
        self.assertFalse(os.path.exists(self.held))
        self.assertIn("empty", self.flush(at(2026, 5, 2, 8, 10)).stdout)
        self.assertEqual(len(self.sent_texts()), 1)

    def test_first_send_after_quiet_hours_flushes_first(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.notify(at(2026, 5, 2, 1), "night note", "warning")
        self.notify(at(2026, 5, 2, 9), "morning note", "info")
        texts = self.sent_texts()
        self.assertEqual(len(texts), 2)
        self.assertIn("night note", texts[0])
        self.assertIn("Digest", texts[0])
        self.assertIn("morning note", texts[1])
        self.assertFalse(os.path.exists(self.held))

    def test_failed_digest_keeps_held_messages(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="bad-token", CHAT_ID="4242"))
        self.notify(at(2026, 5, 2, 1), "keep me")
        r = self.flush(at(2026, 5, 2, 9))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.held_entries()), 1)

    def test_held_cap_by_count_drops_oldest_and_reports_it(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        with self.inproc(at(2026, 5, 2, 1)):
            for i in range(notify.HELD_MAX_ENTRIES + 7):
                notify.send(["telegram"], f"m{i}", "", "info", source="bulk")
        entries = self.held_entries()
        self.assertEqual(len(entries), notify.HELD_MAX_ENTRIES)
        self.assertEqual(entries[0]["title"], "m7")                   # oldest seven dropped
        self.assertEqual(json.loads(read(self.held).splitlines()[0]), {"dropped": 7})
        self.flush(at(2026, 5, 2, 9))
        d = self.sent_texts()[0]
        self.assertIn(f"{notify.HELD_MAX_ENTRIES + 7} messages", d)
        self.assertIn("7 older", d)
        self.assertFalse(os.path.exists(self.held))

    def test_held_cap_by_size(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        with self.inproc(at(2026, 5, 2, 1)):
            for i in range(450):
                notify.send(["telegram"], f"m{i}", "x" * 5000, "info", source="big")  # body is bounded per message
        self.assertLessEqual(os.path.getsize(self.held), notify.HELD_MAX_BYTES)
        self.assertLessEqual(max(len(e["body"]) for e in self.held_entries()), notify.HELD_BODY_MAX)
        self.assertTrue(json.loads(read(self.held).splitlines()[0]).get("dropped", 0) > 0)

    def test_python_api_returns_held_and_flush_held_accepts_now(self):
        self.s.aipb("quiet", "set", "22:00", "08:00")
        with self.inproc(at(2026, 5, 2, 1)):
            self.assertEqual(notify.send("telegram", "a", source="x"), {"telegram": "held"})
            self.assertEqual(notify.send("telegram", "b", severity="critical", source="x"), {"telegram": "ok"})
            self.assertEqual(notify.send("telegram", "c", source="x", quiet_ok=True), {"telegram": "ok"})
            self.assertEqual(notify.flush_held()["status"], "quiet")
            self.assertEqual(notify.held_count(), 1)
            res = notify.flush_held(now=at(2026, 5, 2, 8, 30))
            self.assertEqual((res["status"], res["count"]), ("sent", 1))
            self.assertEqual(notify.flush_held(now=at(2026, 5, 2, 8, 30))["status"], "empty")

    def test_at_ignored_without_test_flag(self):
        with self.inproc(at(2026, 5, 2, 1)):
            os.environ.pop("AIPB_TEST")
            self.assertAlmostEqual(quiet.now_utc().timestamp(), datetime.datetime.now().timestamp(), delta=5)


class QuietInstallTests(QuietBase):
    def test_core_flush_job_installed_every_ten_minutes(self):
        line = [l for l in self.s.crontab().splitlines() if l.endswith("# ai-playbook:core-flush")]
        self.assertEqual(len(line), 1)
        self.assertTrue(line[0].startswith("*/10 * * * * "))
        self.assertIn("notify-flush", line[0])
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

    def test_clean_uninstall_with_quiet_hours_and_held_messages(self):
        # fresh sandbox so the snapshot is taken before init
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.set_crontab("# mine\n0 1 * * * /usr/bin/true\n")
        before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.notify(at(2026, 5, 2, 1), "held one")
        self.assertTrue(os.path.exists(self.held))
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), before)
        self.s.aipb("doctor", "--verify-clean")

    def test_quiet_set_adds_flush_job_on_older_installs(self):
        cron = "\n".join(l for l in self.s.crontab().splitlines() if "core-flush" not in l) + "\n"
        self.s.set_crontab(cron)
        self.s.aipb("quiet", "set", "22:00", "08:00")
        self.assertIn("# ai-playbook:core-flush", self.s.crontab())
        self.s.aipb("quiet", "set", "21:00", "07:00")
        self.assertEqual(self.s.crontab().count("# ai-playbook:core-flush"), 1)
        self.assertEqual(self.s.aipb("doctor").returncode, 0)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")


if __name__ == "__main__":
    unittest.main()
