"""Reminders: the store (core/lib/aipb/reminders.py), `aipb remind`, the delivery playbook and uninstall.

Time is simulated with REMINDERS_NOW; the user's timezone is Europe/Berlin (written into core.env).
The playbook runs in-process; its channel is a fake `notify.send` (or a real ntfy channel on a mock server).
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import stat
import sys
import tarfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

from aipb import reminders  # noqa: E402
from aipb.util import AipbError  # noqa: E402

PB = os.path.join(REPO, "playbooks", "reminders")
_spec = importlib.util.spec_from_file_location("reminders_run", os.path.join(PB, "run.py"))
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)

BERLIN = "Europe/Berlin"


def utc(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc) if "+" not in s[10:] else \
        dt.datetime.fromisoformat(s)


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        core_env = os.path.join(self.s.root, "config", "core.env")
        lines = [l for l in read(core_env).splitlines() if not l.startswith("TIMEZONE=")]
        write(core_env, "\n".join(lines + [f"TIMEZONE={BERLIN}"]) + "\n")
        self.now = "2026-12-07T08:00:00+01:00"  # Monday 08:00 Berlin
        self.patch = mock.patch.dict(os.environ, {"AIPB_ROOT": self.s.root, "REMINDERS_NOW": self.now})
        self.patch.start()
        self.file = os.path.join(self.s.root, "state", "reminders.json")

    def tearDown(self):
        self.patch.stop()
        self.s.cleanup()

    def at(self, now: str):
        os.environ["REMINDERS_NOW"] = now

    def stored(self):
        return json.loads(read(self.file))


class Store(Base):
    def test_add_list_remove(self):
        a = reminders.add("Call the dentist", "2026-12-08 09:00")
        b = reminders.add("Rent", "2026-12-07 12:00")
        self.assertEqual(a["due"], "2026-12-08T09:00:00+01:00")
        self.assertIsNone(a["repeat"])
        self.assertIsNone(a["snoozed_until"])
        self.assertEqual([r["text"] for r in reminders.list()], ["Rent", "Call the dentist"], "soonest first")
        self.assertEqual(len({a["id"], b["id"]}), 2)
        self.assertEqual(reminders.remove(a["id"])["text"], "Call the dentist")
        self.assertEqual([r["id"] for r in reminders.list()], [b["id"]])
        with self.assertRaises(AipbError):
            reminders.remove("nope")

    def test_file_is_private_and_atomic(self):
        reminders.add("x", "2026-12-08 09:00")
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.file)).st_mode), 0o700)
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.file)) if f.startswith(".tmp")], [])

    def test_list_upcoming_vs_all(self):
        reminders.add("later", "2026-12-08 09:00")
        reminders.add("soon", "2026-12-07 08:01")
        self.at("2026-12-07T08:30:00+01:00")  # "soon" is now overdue
        self.assertEqual([r["text"] for r in reminders.list(upcoming=True)], ["later"])
        self.assertEqual([r["text"] for r in reminders.list(upcoming=False)], ["soon", "later"])

    def test_snooze_moves_delivery_not_due(self):
        r = reminders.add("x", "2026-12-07 08:10")
        self.at("2026-12-07T08:10:00+01:00")
        self.assertEqual([d["id"] for d in reminders.due(reminders.now())], [r["id"]])
        snoozed = reminders.snooze(r["id"], 60)
        self.assertEqual(snoozed["snoozed_until"], "2026-12-07T09:10:00+01:00")
        self.assertEqual(snoozed["due"], r["due"])
        self.assertEqual(reminders.due(reminders.now()), [])
        self.at("2026-12-07T09:10:00+01:00")
        self.assertEqual(len(reminders.due(reminders.now())), 1)
        for bad in (0, -5, "x", 10 ** 9):
            with self.assertRaises(AipbError):
                reminders.snooze(r["id"], bad)

    def test_validation(self):
        for text in ("", "   ", "x" * 301):
            with self.assertRaises(AipbError):
                reminders.add(text, "2026-12-08 09:00")
        with self.assertRaises(AipbError):
            reminders.add("x", "2026-12-06 09:00")                    # the past
        with self.assertRaises(AipbError):
            reminders.add("x", "2040-01-01 09:00")                    # > 5 years
        with self.assertRaises(AipbError):
            reminders.add("x", "tomorrow 9am")                        # no natural language in code
        with self.assertRaises(AipbError):
            reminders.add("x", "2026-12-08 09:00", repeat="hourly")
        with self.assertRaises(AipbError):
            reminders.add("x", "2026-12-08 09:00", repeat="every:1m")  # too chatty
        with self.assertRaises(AipbError):
            reminders.add("x", "2026-12-12 09:00", repeat="weekdays")   # a Saturday
        self.assertEqual(reminders.add("a\n b\t c", "2026-12-08 09:00")["text"], "a b c")
        self.assertFalse(os.path.exists(self.file) and len(self.stored()) != 1)

    def test_size_cap(self):
        with mock.patch.object(reminders, "MAX_REMINDERS", 3):
            for i in range(3):
                reminders.add(f"r{i}", "2026-12-08 09:00")
            with self.assertRaises(AipbError) as cm:
                reminders.add("one too many", "2026-12-08 09:00")
        self.assertIn("3 reminders", cm.exception.message)
        self.assertEqual(len(self.stored()), 3)

    def test_damaged_file_is_never_overwritten(self):
        os.makedirs(os.path.dirname(self.file))
        write(self.file, "{not json")
        with self.assertRaises(AipbError):
            reminders.add("x", "2026-12-08 09:00")
        self.assertEqual(read(self.file), "{not json")

    def test_time_hook_and_forms(self):
        self.assertEqual(reminders.now().isoformat(), "2026-12-07T07:00:00+00:00")
        os.environ["REMINDERS_NOW"] = "1796630400"
        self.assertEqual(reminders.now(), dt.datetime(2026, 12, 7, 8, 0, tzinfo=dt.timezone.utc))
        self.at(self.now)
        a = reminders.add("iso", "2026-12-08T09:00:00+00:00")          # explicit offset is kept as the instant
        self.assertEqual(a["due"], "2026-12-08T10:00:00+01:00")
        zone = reminders.tz()
        self.assertEqual(reminders.parse_in("90m", zone).isoformat(), "2026-12-07T09:30:00+01:00")
        self.assertEqual(reminders.parse_in("1h30m", zone).isoformat(), "2026-12-07T09:30:00+01:00")
        self.assertEqual(reminders.parse_in("1d", zone).isoformat(), "2026-12-08T08:00:00+01:00")
        for bad in ("", "soon", "5", "2x"):
            with self.assertRaises(AipbError):
                reminders.parse_in(bad, zone)


class Dst(Base):
    def test_spring_gap_moves_forward(self):
        r = reminders.add("gap", "2027-03-28 02:30")                   # does not exist in Berlin
        self.assertEqual(r["due"], "2027-03-28T03:30:00+02:00")

    def test_autumn_ambiguous_is_first_occurrence(self):
        r = reminders.add("twice", "2027-10-31 02:30")
        self.assertEqual(r["due"], "2027-10-31T02:30:00+02:00")

    def test_daily_keeps_wall_clock_across_spring(self):
        r = reminders.add("pill", "2027-03-27 09:00", repeat="daily")
        self.assertEqual(r["due"], "2027-03-27T09:00:00+01:00")
        self.at("2027-03-27T09:00:05+01:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-28T09:00:00+02:00")
        self.at("2027-03-28T09:00:05+02:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-29T09:00:00+02:00")

    def test_daily_keeps_wall_clock_across_autumn(self):
        r = reminders.add("pill", "2027-10-30 09:00", repeat="daily")
        self.at("2027-10-30T09:00:05+02:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-10-31T09:00:00+01:00")

    def test_gap_time_returns_to_its_real_hour_afterwards(self):
        r = reminders.add("night", "2027-03-27 02:30", repeat="daily")
        self.at("2027-03-27T02:31:00+01:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-28T03:30:00+02:00")  # the 02:30 that isn't
        self.at("2027-03-28T03:31:00+02:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-29T02:30:00+02:00")

    def test_elapsed_time_repeats_are_exact(self):
        r = reminders.add("e", "2027-03-27 23:00", repeat="every:3h")
        self.at("2027-03-27T23:00:05+01:00")
        # 23:00 CET + 3 h = 01:00 UTC+... = 03:00 CEST (clocks jumped): exact elapsed time
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-28T03:00:00+02:00")

    def test_every_n_days_is_wall_clock(self):
        r = reminders.add("e", "2027-03-27 09:00", repeat="every:2d")
        self.at("2027-03-27T09:00:05+01:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-03-29T09:00:00+02:00")

    def test_weekly_across_autumn(self):
        r = reminders.add("w", "2027-10-26 08:00", repeat="weekly")   # Tuesday
        self.at("2027-10-26T08:00:05+02:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2027-11-02T08:00:00+01:00")


class Repeats(Base):
    def advance(self, text, first, repeat, now):
        r = reminders.add(text, first, repeat=repeat)
        self.at(now)
        return reminders.mark_sent(r["id"])

    def test_one_off_is_removed(self):
        r = reminders.add("once", "2026-12-07 08:00")
        self.assertIsNone(reminders.mark_sent(r["id"]))
        self.assertEqual(self.stored(), [])
        self.assertIsNone(reminders.mark_sent(r["id"]), "already gone is not an error")

    def test_weekdays_skip_weekend(self):
        r = self.advance("w", "2026-12-11 07:00", "weekdays", "2026-12-11T07:00:10+01:00")  # Friday
        self.assertEqual(r["due"], "2026-12-14T07:00:00+01:00")                              # Monday
        self.at("2026-12-14T07:00:10+01:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"], "2026-12-15T07:00:00+01:00")

    def test_weekdays_catch_up_after_long_downtime(self):
        r = self.advance("w", "2026-12-08 07:00", "weekdays", "2027-01-20T12:00:00+01:00")  # Wednesday noon
        self.assertEqual(r["due"], "2027-01-21T07:00:00+01:00")

    def test_monthly_day_31_clamps_and_comes_back(self):
        self.at("2026-12-07T08:00:00+01:00")
        r = reminders.add("rent", "2026-12-31 09:00", repeat="monthly")
        seen = []
        for _ in range(4):
            self.at(reminders.effective(r).isoformat())
            r = reminders.mark_sent(r["id"])
            seen.append(r["due"][:10])
        self.assertEqual(seen, ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"])

    def test_monthly_leap_year(self):
        os.environ["REMINDERS_NOW"] = "2027-12-07T08:00:00+01:00"
        r = reminders.add("l", "2028-01-31 09:00", repeat="monthly")
        self.at("2028-01-31T09:00:01+01:00")
        self.assertEqual(reminders.mark_sent(r["id"])["due"][:10], "2028-02-29")

    def test_every_minutes_skips_missed_slots(self):
        r = self.advance("m", "2026-12-07 08:00", "every:10m", "2026-12-07T10:07:00+01:00")
        self.assertEqual(r["due"], "2026-12-07T10:10:00+01:00", "one message for the missed ones, then on grid")

    def test_every_hours_and_daily_and_weekly(self):
        self.assertEqual(self.advance("h", "2026-12-07 08:00", "every:2h", "2026-12-07T08:00:10+01:00")["due"],
                         "2026-12-07T10:00:00+01:00")
        self.at(self.now)
        self.assertEqual(self.advance("d", "2026-12-07 09:00", "daily", "2026-12-07T09:00:10+01:00")["due"],
                         "2026-12-08T09:00:00+01:00")
        self.at(self.now)
        self.assertEqual(self.advance("w", "2026-12-07 10:00", "weekly", "2026-12-07T10:00:10+01:00")["due"],
                         "2026-12-14T10:00:00+01:00")

    def test_repeat_clears_snooze(self):
        r = reminders.add("s", "2026-12-07 09:00", repeat="daily")
        reminders.snooze(r["id"], 30)
        self.at("2026-12-07T09:31:00+01:00")
        out = reminders.mark_sent(r["id"])
        self.assertIsNone(out["snoozed_until"])
        self.assertEqual(out["due"], "2026-12-08T09:00:00+01:00")


class Cli(Base):
    def run_cli(self, *args, check=True):
        return self.s.aipb("remind", *args, env={"REMINDERS_NOW": os.environ["REMINDERS_NOW"]}, check=check)

    def test_add_list_snooze_rm(self):
        out = self.run_cli("add", "Call the dentist", "--at", "2026-12-08 09:00").stdout
        self.assertIn("Tue 8 Dec 2026, 09:00 CET", out)
        self.assertIn(BERLIN, out)
        rid = json.loads(self.run_cli("list", "--json").stdout)[0]["id"]
        self.assertIn(rid, out)
        self.run_cli("add", "Laundry", "--in", "90m")
        listing = self.run_cli("list").stdout
        self.assertLess(listing.index("Laundry"), listing.index("dentist"))
        self.assertIn("Mon 7 Dec 2026, 09:30 CET", listing)
        self.assertIn("Snoozed", self.run_cli("snooze", rid, "60").stdout)
        self.assertIn("(snoozed)", self.run_cli("list").stdout)
        self.assertIn("Removed", self.run_cli("rm", rid).stdout)
        self.assertNotIn("dentist", self.run_cli("list").stdout)

    def test_repeat_and_errors(self):
        out = self.run_cli("add", "Pills", "--at", "2026-12-08 07:00", "--repeat", "weekdays").stdout
        self.assertIn("Monday to Friday", out)
        for args in (["add", "x", "--at", "2020-01-01 09:00"], ["add", "x", "--at", "tomorrow"],
                     ["add", "x", "--in", "soon"], ["add", "x"], ["rm", "zzz"], ["snooze", "zzz", "5"],
                     ["add", "x", "--at", "2026-12-08 09:00", "--in", "5m"]):
            r = self.run_cli(*args, check=False)
            self.assertNotEqual(r.returncode, 0, args)
        self.assertEqual(self.run_cli("list").stdout.count("Pills"), 1)

    def test_empty_list(self):
        self.assertIn("No reminders", self.run_cli("list").stdout)
        self.assertEqual(json.loads(self.run_cli("list", "--json").stdout), [])


class Delivery(Base):
    """The playbook, run in-process with a fake channel (so failures can be scripted)."""

    def setUp(self):
        super().setUp()
        self.pdir = os.path.join(self.s.root, "playbooks", "reminders")
        os.makedirs(self.pdir)
        self.cfg = os.path.join(self.pdir, "config.env")
        write(self.cfg, "SNOOZE_HINT=on\n")
        self.s.set_route("reminders", "fake")
        self.calls = []
        self.down = False

    def fake_send(self, channels, title, body="", severity="info", link="", source=""):
        self.calls.append({"channels": channels, "title": title, "body": body, "severity": severity, "source": source})
        return {"fake": "Could not connect: refused"} if self.down else {"fake": "ok"}

    def tick(self, now, expect_rc=0):
        self.at(now)
        out = io.StringIO()
        env = {"AIPB_CONFIG": self.cfg, "AIPB_PLAYBOOK_DIR": self.pdir}
        with mock.patch.dict(os.environ, env), mock.patch.object(rr.notify, "send", side_effect=self.fake_send), \
                contextlib.redirect_stdout(out):
            rc = rr.main()
        self.assertEqual(rc, expect_rc, out.getvalue())
        return out.getvalue()

    def summary(self):
        return json.loads(read(os.path.join(self.pdir, "summary.json")))

    def test_sends_on_time_with_info_severity_and_text_as_title(self):
        reminders.add("Call the dentist", "2026-12-08 09:00")
        self.tick("2026-12-08T08:59:00+01:00")
        self.assertEqual(self.calls, [])
        self.tick("2026-12-08T09:00:00+01:00")
        c = self.calls[0]
        self.assertEqual((c["title"], c["severity"], c["source"]), ("Call the dentist", "info", "reminders"))
        self.assertEqual(c["channels"], ["fake"])
        self.assertIn("Due Tue 8 Dec 2026, 09:00 CET.", c["body"])
        self.assertNotIn("overdue", c["body"])
        self.assertIn("aipb remind snooze", c["body"])
        self.assertEqual(self.stored(), [], "a one-off is gone after delivery")
        self.tick("2026-12-08T09:01:00+01:00")
        self.assertEqual(len(self.calls), 1, "never twice")

    def test_snooze_hint_can_be_off(self):
        write(self.cfg, "SNOOZE_HINT=off\n")
        self.s.set_route("reminders", "fake")
        reminders.add("x", "2026-12-07 08:00")
        self.tick("2026-12-07T08:00:00+01:00")
        self.assertNotIn("snooze", self.calls[0]["body"])

    def test_catch_up_after_downtime_says_overdue(self):
        reminders.add("Laundry", "2026-12-08 09:00")
        reminders.add("Later", "2026-12-08 17:00")
        self.tick("2026-12-08T11:00:00+01:00")  # server was off for two hours
        self.assertEqual([c["title"] for c in self.calls], ["Laundry"])
        self.assertIn("It was due Tue 8 Dec 2026, 09:00 CET (overdue by 2 h).", self.calls[0]["body"])
        self.tick("2026-12-10T09:00:00+01:00")
        self.assertIn("overdue by 40 h", self.calls[1]["body"])
        reminders.add("Old", "2026-12-10 09:30")
        self.tick("2026-12-14T09:30:00+01:00")
        self.assertIn("overdue by 4 days", self.calls[2]["body"])

    def test_small_delay_is_not_overdue(self):
        reminders.add("x", "2026-12-08 09:00")
        self.tick("2026-12-08T09:02:00+01:00")
        self.assertNotIn("overdue", self.calls[0]["body"])

    def test_retries_until_a_channel_accepts(self):
        reminders.add("Important", "2026-12-08 09:00")
        self.down = True
        self.tick("2026-12-08T09:00:00+01:00", expect_rc=2)
        self.assertEqual(len(self.stored()), 1, "not marked sent")
        self.assertEqual(self.summary()["status"], "warn")
        self.tick("2026-12-08T09:01:00+01:00", expect_rc=2)
        self.assertEqual(len(self.calls), 2, "retried every minute")
        self.down = False
        self.tick("2026-12-08T09:30:00+01:00")
        self.assertIn("overdue by 30 min", self.calls[-1]["body"])
        self.assertEqual(self.stored(), [])
        self.assertEqual(self.summary()["status"], "ok")

    def test_failing_channel_is_not_hammered_for_every_reminder(self):
        for i in range(5):
            reminders.add(f"r{i}", "2026-12-08 09:00")
        self.down = True
        self.tick("2026-12-08T09:00:00+01:00", expect_rc=2)
        self.assertEqual(len(self.calls), 1)

    def test_at_most_20_per_run(self):
        for i in range(25):
            reminders.add(f"r{i:02d}", "2026-12-08 09:00")
        out = self.tick("2026-12-08T09:00:00+01:00")
        self.assertEqual(len(self.calls), 20)
        self.assertIn("5 more due", out)
        self.assertEqual(len(self.stored()), 5)
        self.tick("2026-12-08T09:01:00+01:00")
        self.assertEqual(len(self.calls), 25)
        self.assertEqual(len({c["title"] for c in self.calls}), 25)
        self.assertEqual(self.stored(), [])

    def test_repeat_is_delivered_and_advanced_once_after_downtime(self):
        reminders.add("Pills", "2026-12-08 07:00", repeat="daily")
        self.tick("2026-12-10T12:00:00+01:00")  # three missed days
        self.assertEqual(len(self.calls), 1)
        self.assertIn("overdue by 2 days", self.calls[0]["body"])
        self.assertIn("Repeats every day; next: Fri 11 Dec 2026, 07:00 CET.", self.calls[0]["body"])
        self.assertEqual(self.stored()[0]["due"], "2026-12-11T07:00:00+01:00")

    def test_snoozing_a_future_reminder_never_makes_it_earlier(self):
        r = reminders.add("x", "2026-12-08 09:00")
        self.assertEqual(reminders.snooze(r["id"], 60)["snoozed_until"], "2026-12-08T10:00:00+01:00")
        self.tick("2026-12-08T09:30:00+01:00")
        self.assertEqual(self.calls, [])
        self.tick("2026-12-08T10:00:00+01:00")
        self.assertEqual(len(self.calls), 1)

    def test_snooze_delays_delivery(self):
        r = reminders.add("x", "2026-12-08 09:00")
        self.at("2026-12-08T09:00:00+01:00")
        reminders.snooze(r["id"], 30)
        self.tick("2026-12-08T09:20:00+01:00")
        self.assertEqual(self.calls, [])
        self.tick("2026-12-08T09:30:00+01:00")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("Due Tue 8 Dec 2026, 09:30 CET.", self.calls[0]["body"], "snooze time, not the old one")

    def test_summary_has_counts_not_texts(self):
        reminders.add("secret dentist visit", "2026-12-09 09:00")
        self.tick("2026-12-08T08:00:00+01:00")
        s = self.summary()
        self.assertEqual(set(s), {"status", "line", "updated"})
        self.assertEqual(s["status"], "ok")
        self.assertIn("1 pending", s["line"])
        self.assertNotIn("dentist", s["line"])
        reminders.remove(self.stored()[0]["id"])
        self.tick("2026-12-08T08:01:00+01:00")
        self.assertEqual(self.summary()["line"], "no reminders pending")

    def test_bad_config_and_damaged_file_are_errors_not_crashes(self):
        write(self.cfg, "SNOOZE_HINT=on\n")
        self.s.set_route("reminders", "")
        self.tick("2026-12-08T08:00:00+01:00", expect_rc=1)
        self.assertEqual(self.summary()["status"], "problem")
        write(self.cfg, "SNOOZE_HINT=on\n")
        self.s.set_route("reminders", "fake")
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        write(self.file, "garbage")
        self.tick("2026-12-08T08:00:00+01:00", expect_rc=1)
        self.assertEqual(read(self.file), "garbage")

    def test_no_channel_configured_is_a_failure_not_a_loss(self):
        reminders.add("x", "2026-12-07 08:00")
        with mock.patch.object(rr.notify, "send", side_effect=AipbError("No channel given.")):
            self.at("2026-12-07T08:00:00+01:00")
            with mock.patch.dict(os.environ, {"AIPB_CONFIG": self.cfg, "AIPB_PLAYBOOK_DIR": self.pdir}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rr.main(), 2)
        self.assertEqual(len(self.stored()), 1)


class EndToEnd(Base):
    """A real ntfy channel on a mock server, installed through aipb, run by `aipb run`."""

    def test_install_run_delivers_through_a_real_channel(self):
        http = MockHTTP()
        try:
            self.s.aipb("channel", "add", "ntfy", "--answers",
                        self.s.answers(NTFY_SERVER=http.url, NTFY_TOPIC="rem-topic"))
            self.s.aipb("install", PB, "--answers", self.s.answers(CHANNELS="ntfy"))
            self.assertIn("* * * * *", self.s.crontab())
            env = {"REMINDERS_NOW": "2026-12-08T09:00:00+01:00"}
            self.s.aipb("remind", "add", "Call the dentist", "--at", "2026-12-08 09:00", env={"REMINDERS_NOW": self.now})
            self.s.aipb("run", "reminders", env=env)
            posts = [r["json"] for r in http.requests if r["method"] == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertIn("Call the dentist", posts[0]["title"])
            self.assertEqual(posts[0]["priority"], 3)  # info
            self.assertEqual(self.stored(), [])
            self.assertEqual(json.loads(read(os.path.join(self.s.root, "playbooks", "reminders", "summary.json")))["status"], "ok")
            self.s.aipb("run", "reminders", env=env)
            self.assertEqual(len([r for r in http.requests if r["method"] == "POST"]), 1)
        finally:
            http.close()


class Language(Base):
    """Wording follows LANGUAGE in core.env, through the installed playbook's catalog."""

    def setUp(self):
        super().setUp()
        self.http = MockHTTP()
        self.s.aipb("channel", "add", "ntfy", "--answers", self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="t1"))
        self.s.aipb("install", PB, "--answers", self.s.answers(CHANNELS="ntfy"))
        self.pdir = os.path.join(self.s.root, "playbooks", "reminders")
        self.later = {"REMINDERS_NOW": "2026-12-08T11:00:00+01:00"}

    def tearDown(self):
        self.http.close()
        super().tearDown()

    def language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, "".join(ln for ln in read(core_env).splitlines(True) if not ln.startswith("LANGUAGE="))
              + f"LANGUAGE={code}\n")

    def body(self):
        self.s.aipb("remind", "add", "Disleri fircala", "--at", "2026-12-08 09:00", "--repeat", "daily",
                    env={"REMINDERS_NOW": self.now})
        self.s.aipb("run", "reminders", env=self.later)
        return [r["json"] for r in self.http.requests if r["method"] == "POST"][-1]["message"]

    def test_english_is_unchanged(self):
        b = self.body()
        self.assertIn("It was due Tue 8 Dec 2026, 09:00 CET (overdue by 2 h).", b)
        self.assertIn("Repeats every day; next: Wed 9 Dec 2026, 09:00 CET.", b)

    def test_turkish(self):
        self.language("tr")
        b = self.body()
        self.assertIn("Zamanı 8 Ara 2026 Sal, 09:00 CET idi (2 sa gecikti).", b)
        self.assertIn("Tekrar: her gün; sıradaki: 9 Ara 2026 Çar, 09:00 CET.", b)
        self.assertIn("aipb remind snooze", b)
        out = self.s.aipb("remind", "list", env=self.later).stdout
        self.assertIn("9 Ara 2026 Çar, 09:00 CET", out)
        self.assertIn("her gün", out)
        self.assertEqual(json.loads(read(os.path.join(self.pdir, "summary.json")))["line"],
                         "1 bekliyor, sıradaki: 9 Ara 2026 Çar, 09:00 CET")

    def test_broken_translation_falls_back_to_english(self):
        self.language("tr")
        path = os.path.join(self.pdir, "code", "messages", "tr.json")
        cat = json.loads(read(path))
        cat["msg.overdue"] = "{zaman} gecikti"                 # wrong placeholders
        cat["repeat.day"] = "{x}"
        write(path, json.dumps(cat, ensure_ascii=False))
        b = self.body()
        self.assertIn("It was due 8 Ara 2026 Sal, 09:00 CET (overdue by 2 sa).", b)   # English line, Turkish pieces
        self.assertIn("Tekrar: her gün;", b)

    def test_users_own_wording_wins(self):
        self.language("tr")
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"msg.due": "NOW: {time}", "msg.overdue": "late {time}"}))
        b = self.body()
        self.assertIn("late 8 Ara 2026 Sal, 09:00 CET", b)
        self.assertNotIn("Zamanı", b)

    def test_unknown_language_is_english(self):
        self.language("xx")
        self.assertIn("It was due Tue 8 Dec 2026", self.body())

    def test_catalogs_match_and_english_fallback_matches_the_catalog(self):
        from aipb import i18n
        self.assertEqual(i18n.check(PB), [])
        en = json.loads(read(os.path.join(PB, "messages", "en.json")))
        self.assertEqual(en, reminders._EN)

    def test_every_listed_channel_gets_the_reminder(self):
        sent = []

        def fake(channels, title, body="", severity="info", link="", source=""):
            sent.append(list(channels))
            return {c: "ok" for c in channels}

        reminders.add("Water the plants", "2026-12-07 09:00")
        pdir = os.path.join(self.s.root, "playbooks", "reminders")
        write(os.path.join(pdir, "config.env"), "SNOOZE_HINT=on\n")
        self.s.set_route("reminders", "telegram,ntfy")
        env = {"AIPB_CONFIG": os.path.join(pdir, "config.env"), "AIPB_PLAYBOOK_DIR": pdir, "REMINDERS_NOW": "2026-12-07T09:00:00+01:00"}
        with mock.patch.dict(os.environ, env), mock.patch.object(rr.notify, "send", side_effect=fake), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rr.main(), 0)
        self.assertEqual(sent, [["telegram", "ntfy"]])


class Uninstall(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.env = {"REMINDERS_NOW": "2026-12-07T08:00:00+01:00"}

    def tearDown(self):
        self.s.cleanup()

    def prepare(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", PB, "--answers", self.s.answers(CHANNELS="ntfy"))

    def add(self, text="Call the dentist"):
        self.s.aipb("remind", "add", text, "--at", "2026-12-08 09:00", env=self.env)

    def test_pending_reminders_require_a_decision(self):
        self.prepare()
        self.add()
        r = self.s.aipb("uninstall", "reminders", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("state/reminders.json", r.stderr)
        self.assertIn("--data delete", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.s.root, "state", "reminders.json")), "nothing removed")
        self.assertIn("reminders", self.s.aipb("list").stdout, "still installed")
        self.assertIn("# ai-playbook:reminders", self.s.crontab())

    def test_no_pending_reminders_needs_no_question_and_leaves_no_trace(self):
        self.prepare()
        before = self.s.snapshot()
        self.s.aipb("remind", "add", "x", "--in", "5m", env=self.env)
        self.s.aipb("remind", "rm", json.loads(self.s.aipb("remind", "list", "--json").stdout)[0]["id"])
        self.s.aipb("uninstall", "reminders")
        self.assertNotIn("reminders", self.s.crontab())
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "state", "reminders.json")))
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "playbooks", "reminders")))

    def test_delete_removes_reminders_and_leaves_core_as_it_was(self):
        self.s.aipb("init", "--scope", "user")
        after_init = self.s.snapshot()
        self.s.aipb("install", PB, "--answers", self.s.answers(CHANNELS="ntfy"))
        self.add()
        self.s.aipb("run", "reminders", env=self.env)  # nothing due yet
        self.s.aipb("uninstall", "reminders", "--data", "delete")
        self.assertEqual(self.s.snapshot(), after_init)

    def test_archive_keeps_a_copy(self):
        self.prepare()
        self.add("Secret thing")
        out = self.s.aipb("uninstall", "reminders", "--data", "archive").stdout
        self.assertIn("archived", out)
        tars = [f for f in os.listdir(self.s.home) if f.endswith(".tar.gz")]
        self.assertEqual(len(tars), 1)
        with tarfile.open(os.path.join(self.s.home, tars[0])) as t:
            names = t.getnames()
            self.assertIn("reminders/root/state/reminders.json", names)
            body = t.extractfile("reminders/root/state/reminders.json").read().decode()
        self.assertIn("Secret thing", body)
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "state", "reminders.json")))

    def test_uninstall_all_asks_and_then_removes_everything(self):
        self.s.set_crontab("# mine\n0 1 * * * /usr/bin/true\n")
        before = self.s.snapshot()
        self.prepare()
        self.add()
        r = self.s.aipb("uninstall", "--all", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--data", r.stderr)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), before)
        self.s.aipb("doctor", "--verify-clean")


class RepoFiles(unittest.TestCase):
    def test_manifest_and_docs(self):
        for f in ("playbook.json", "run.py", "INSTALL.md", "SKILL.md", "README.md"):
            self.assertTrue(os.path.isfile(os.path.join(PB, f)), f)
        m = json.loads(read(os.path.join(PB, "playbook.json")))
        self.assertEqual(m["autonomy_max"], 0)
        self.assertEqual(m["schedule"]["cron"], "* * * * *")
        self.assertEqual(m["root_data"], ["state/reminders.json"])
        self.assertEqual(m["data"]["history_default"], "none")

    def test_skill_teaches_confirmation_before_adding(self):
        text = read(os.path.join(PB, "SKILL.md"))
        self.assertIn("Say it back", text)
        self.assertIn("wait for a yes", text)
        self.assertLessEqual(len(text.splitlines()), 150)
        self.assertLessEqual(len(read(os.path.join(PB, "INSTALL.md")).splitlines()), 200)


if __name__ == "__main__":
    unittest.main()
