"""Weekly review playbook: week boundaries and time zone, durations, observing incident records, the quiet-week
message, AI failure keeps the facts, the masked history query (`ask`) and quiet hours.

Runs in-process in a sandboxed install; time is simulated with WEEKLY_REVIEW_NOW. Other playbooks' incident
records are fixture files (`incidents.json`); manager.status and the AI are stubbed. Messages go to a MockHTTP
server through a real ntfy channel.
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import sys
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

PB = os.path.join(REPO, "playbooks", "weekly-review")
_spec = importlib.util.spec_from_file_location("weekly_review_run", os.path.join(PB, "run.py"))
wr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wr)

BERLIN = ZoneInfo("Europe/Berlin")


def ts(y, m, d, hh=0, mm=0, tz=BERLIN) -> float:
    return dt.datetime(y, m, d, hh, mm, tzinfo=tz).timestamp()


SUN = (2026, 12, 6)          # a Sunday
SLOT = ts(*SUN, 18, 0)       # the default review time
ROW_OK = {"id": "server-watch", "summary": {"status": "ok", "line": "disk 41%, load 0.2", "stale": False},
          "last_rc": 0}


def inc(opened, title="Disk / is 96% full", detail="", status="open", severity="critical", resolved_at=None,
        announced=True):
    rec = {"opened_at": opened, "announced": announced, "status": status, "title": title, "severity": severity,
           "channels": ["ntfy"], "source": "server-watch", "reminders": 0, "last_message_at": opened,
           "attempts": 1, "detail": detail}
    if resolved_at:
        rec["resolved_at"] = resolved_at
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="weekly"))
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, "".join(ln for ln in read(core_env).splitlines(True) if not ln.startswith("TIMEZONE="))
              + "TIMEZONE=Europe/Berlin\n")
        self.core_env = core_env
        self.rows = [dict(ROW_OK)]
        self.ai_prompts = []
        self.ai_result = None
        self.pdir = None

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def install(self, **kv):
        answers = dict(CHANNELS="ntfy")
        answers.update(kv)
        self.s.aipb("install", PB, "--answers", self.s.answers(**answers))
        self.pdir = os.path.join(self.s.root, "playbooks", "weekly-review")

    def set_quiet(self, start, end):
        write(self.core_env, read(self.core_env) + f"QUIET_START={start}\nQUIET_END={end}\n")

    def write_incidents(self, pid, incs):
        d = os.path.join(self.s.root, "playbooks", pid)
        os.makedirs(d, exist_ok=True)
        write(os.path.join(d, "incidents.json"), json.dumps({"version": 1, "incidents": incs}))

    def go(self, now, *argv, expect_rc=0):
        env = dict(self.s.env, AIPB_CONFIG=os.path.join(self.pdir, "config.env"),
                   AIPB_SECRETS=os.path.join(self.s.root, "secrets", "weekly-review.env"),
                   AIPB_STATE=os.path.join(self.pdir, "state.json"), AIPB_PLAYBOOK_DIR=self.pdir,
                   AIPB_CORE_ENV=self.core_env, WEEKLY_REVIEW_NOW=str(now), AIPB_NOW=str(now),
                   REMINDERS_NOW=str(now))

        def fake_ask(prompt, **kw):
            self.ai_prompts.append(prompt)
            return self.ai_result

        out = io.StringIO()
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
            stack.enter_context(mock.patch.dict(os.environ, env))
            stack.enter_context(mock.patch.object(wr.manager, "status", side_effect=lambda: self.rows))
            stack.enter_context(mock.patch.object(wr.ai, "ask", side_effect=fake_ask))
            rc = wr.main(list(argv))
        self.assertEqual(rc, expect_rc, out.getvalue())
        self.out = out.getvalue()
        return self.out

    def sent(self):
        return [r["json"] for r in self.http.requests if r["method"] == "POST" and r["path"] == "/"]

    def state(self):
        return json.loads(read(os.path.join(self.pdir, "state.json")))

    def prime(self, when=None):
        """The first run only records that it is watching (no review for a week it did not see)."""
        self.go(when or ts(2026, 11, 30, 12, 0))


class Boundaries(unittest.TestCase):
    def conf(self, **kw):
        raw = {"CHANNELS": "ntfy", **kw}
        return wr.load_config(raw, "Europe/Berlin")

    def test_latest_slot_is_the_most_recent_sunday_evening(self):
        c = self.conf()
        self.assertEqual(wr.latest_slot(c, ts(2026, 12, 6, 18, 0)).timestamp(), SLOT)
        self.assertEqual(wr.latest_slot(c, ts(2026, 12, 6, 17, 59)).timestamp(), ts(2026, 11, 29, 18, 0))
        self.assertEqual(wr.latest_slot(c, ts(2026, 12, 9, 12, 0)).timestamp(), SLOT)

    def test_slot_follows_the_servers_zone_not_utc(self):
        c = wr.load_config({"CHANNELS": "x", "REVIEW_TIME": "00:30"}, "Pacific/Auckland")
        slot = wr.latest_slot(c, ts(2026, 12, 6, 12, 0, ZoneInfo("UTC")))     # 01:00 Monday in Auckland
        self.assertEqual((slot.weekday(), slot.hour, slot.minute), (6, 0, 30))

    def test_week_is_seven_calendar_days_across_a_dst_change(self):
        c = self.conf()
        slot = wr.latest_slot(c, ts(2026, 10, 25, 20, 0))            # Berlin ends DST on Sunday 25 Oct 2026
        start = wr.window_before(slot)
        self.assertEqual((start.month, start.day, start.hour), (10, 18, 18))
        self.assertEqual(slot.timestamp() - start.timestamp(), 7 * 86400 + 3600)

    def test_bad_config_is_reported(self):
        for bad in ({"REVIEW_DAY": "someday"}, {"REVIEW_TIME": "25:00"}, {"KEEP_WEEKS": "0"}, {"KEEP_WEEKS": "x"}):
            with self.assertRaises(wr.ConfigError):
                self.conf(**bad)

    def test_keep_weeks_never_below_two(self):
        self.assertEqual(self.conf(KEEP_WEEKS="1")["weeks"], 2)

    def test_parse_since(self):
        now = ts(*SUN, 12)
        self.assertEqual(wr.parse_since("30d", now, BERLIN), now - 30 * 86400)
        self.assertEqual(wr.parse_since("2026-12-01", now, BERLIN), ts(2026, 12, 1))
        with self.assertRaises(ValueError):
            wr.parse_since("last month", now, BERLIN)


class Review(Base):
    def test_first_run_only_watches_then_review_is_sent_once(self):
        self.install()
        self.prime()
        self.assertEqual(self.sent(), [])
        self.go(SLOT - 1)
        self.assertEqual(self.sent(), [])                             # not yet
        self.go(SLOT + 60)
        self.assertEqual(len(self.sent()), 1)
        self.go(SLOT + 3600)
        self.go(SLOT + 6 * 86400)                                     # next week is not due yet
        self.assertEqual(len(self.sent()), 1)
        self.go(SLOT + 7 * 86400 + 60)
        self.assertEqual(len(self.sent()), 2)

    def test_installed_after_this_weeks_time_waits_for_the_next(self):
        self.install()
        self.go(SLOT + 3600)
        self.assertEqual(self.sent(), [])
        self.go(SLOT + 7 * 86400 + 60)
        self.assertEqual(len(self.sent()), 1)

    def test_incidents_durations_open_and_status(self):
        self.install()
        self.prime()
        self.write_incidents("server-watch", {
            "disk:/": inc(ts(2026, 12, 2, 9, 0), detail="Disk / is 96% full (40 GB used)"),
            "svc:nginx": inc(ts(2026, 12, 5, 22, 0), title="nginx is down", severity="critical")})
        self.go(ts(2026, 12, 2, 9, 5))
        self.go(ts(2026, 12, 5, 22, 5))
        self.write_incidents("server-watch", {"svc:nginx": inc(ts(2026, 12, 5, 22, 0), title="nginx is down")})
        self.go(ts(2026, 12, 2, 11, 10))                          # the disk record is gone by 11:10
        self.go(SLOT + 60)
        m = self.sent()[0]
        body = m["message"]
        self.assertIn("Weekly review: Sunday 29 November to Sunday 6 December", m["title"])
        self.assertIn("2 opened, 1 closed", body)
        self.assertIn("Disk / is 96% full (server-watch): opened Wednesday 2 December 09:00, over after 2 h 10 min",
                      body)
        self.assertIn("From the alert: Disk / is 96% full (40 GB used)", body)
        self.assertIn("nginx is down (server-watch): opened Saturday 5 December 22:00, still open after 20 h", body)
        self.assertIn("server-watch: 2 incident(s)", body)
        self.assertIn("Now: [ok] disk 41%, load 0.2", body)
        self.assertIn("nginx is down is still open: 20 h so far.", body)
        self.assertIn("OPEN RIGHT NOW", body)

    def test_resolving_record_gives_the_exact_close_time(self):
        self.install()
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0))})
        self.go(ts(2026, 12, 3, 8, 3))
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0), status="resolving",
                                                       resolved_at=ts(2026, 12, 3, 8, 30))})
        self.go(ts(2026, 12, 3, 9, 0))
        ev = list(self.state()["events"].values())[0]
        self.assertEqual(ev["closed"], ts(2026, 12, 3, 8, 30))
        self.assertTrue(ev["exact"])

    def test_unannounced_and_unreadable_records_are_ignored_safely(self):
        self.install()
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0)),
                                              "b": inc(ts(2026, 12, 3, 8, 0), announced=False)})
        self.go(ts(2026, 12, 3, 8, 5))
        self.assertEqual(len(self.state()["events"]), 1)
        write(os.path.join(self.s.root, "playbooks", "server-watch", "incidents.json"), "{broken")
        self.go(ts(2026, 12, 3, 9, 5))
        self.assertIsNone(list(self.state()["events"].values())[0]["closed"])   # a broken file closes nothing

    def test_empty_week_is_a_quiet_week(self):
        self.install()
        self.prime()
        self.go(SLOT + 60)
        m = self.sent()[0]
        self.assertIn("a quiet week", m["title"])
        self.assertIn("A quiet week: no incident was opened or closed, and nothing is open.", m["message"])
        self.assertNotIn("INCIDENTS THIS WEEK", m["message"])
        self.assertIn("ENDING IN THE NEXT 30 DAYS", m["message"])
        self.assertEqual(self.ai_prompts, [])

    def test_reminders_in_the_next_30_days_are_listed(self):
        self.install()
        self.prime()
        with mock.patch.dict(os.environ, {"AIPB_ROOT": self.s.root, "REMINDERS_NOW": str(SLOT), "AIPB_TEST": "1"}):
            wr.reminders.add("Renew the domain", dt.datetime(2026, 12, 20, 9, 0, tzinfo=BERLIN), root=self.s.root,
                             _now=dt.datetime.fromtimestamp(SLOT, dt.timezone.utc))
            wr.reminders.add("Next year", dt.datetime(2027, 3, 1, 9, 0, tzinfo=BERLIN), root=self.s.root,
                             _now=dt.datetime.fromtimestamp(SLOT, dt.timezone.utc))
        self.go(SLOT + 60)
        body = self.sent()[0]["message"]
        self.assertIn("Sunday 20 December: Renew the domain", body)
        self.assertNotIn("Next year", body)

    def test_expiry_watch_without_a_summary_is_said_plainly(self):
        self.rows.append({"id": "expiry-watch", "summary": None, "last_rc": 0})
        self.install()
        self.prime()
        self.go(SLOT + 60)
        self.assertIn("does not share its dates", self.sent()[0]["message"])


class HistoryMerge(Base):
    """Core's resolved-incident history: short incidents, exact times, no double counting, fallback kept."""

    def write_history(self, *recs):
        d = os.path.join(self.s.root, "state")
        os.makedirs(d, exist_ok=True)
        write(os.path.join(d, "incident-history.jsonl"), "".join(json.dumps(r) + "\n" for r in recs))

    def rec(self, opened, resolved, key="svc:nginx", title="nginx is down", detail="", playbook="server-watch"):
        return {"key": key, "playbook": playbook, "title": title, "severity": "critical", "opened_at": opened,
                "resolved_at": resolved, "detail": detail}

    def test_short_incident_is_seen_with_exact_times_and_alert_text(self):
        self.install()
        self.prime()
        o = ts(2026, 12, 3, 8, 0)
        self.write_history(self.rec(o, o + 120, detail="nginx failed. AI: check the config"))
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "30d", "--json")
        d = json.loads(self.out)
        self.assertEqual(d["total_matching"], 1)
        i = d["incidents"][0]
        self.assertEqual((i["duration_seconds"], i["closed_time_exact"]), (120, True))
        self.assertIn("AI: check the config", i["alert_text"])
        self.assertFalse(any("between two 5-minute runs" in n for n in d["notes"]))

    def test_no_double_counting_with_the_observed_record(self):
        self.install()
        self.prime()
        o = ts(2026, 12, 3, 8, 0)
        self.write_incidents("server-watch", {"svc:nginx": inc(o, title="nginx is down", detail="seen open")})
        self.go(o + 300)
        self.write_incidents("server-watch", {})
        self.go(o + 600)                                   # closed by absence: inexact
        self.write_history(self.rec(o, o + 420))           # the exact record of the same incident
        self.go(o + 900)
        evs = self.state()["events"]
        self.assertEqual(len(evs), 1)
        ev = list(evs.values())[0]
        self.assertEqual((ev["closed"], ev["exact"], ev["detail"]), (o + 420, True, "seen open"))
        self.go(o + 1200)
        self.assertEqual(len(self.state()["events"]), 1)

    def test_history_before_install_and_old_records_and_masking(self):
        self.install()
        self.prime()
        o = ts(2026, 11, 1, 8, 0)
        self.write_history(self.rec(o, o + 60, detail="token=abcd1234efgh5678ijkl"),
                           self.rec(ts(2026, 12, 5, 8, 0), ts(2026, 12, 5, 9, 0), key="disk", title="Disk full"),
                           self.rec(ts(2026, 12, 5, 8, 0), ts(2026, 12, 5, 9, 0), key="x", playbook="gone"))
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "90d", "--json")
        d = json.loads(self.out)
        self.assertEqual(d["total_matching"], 3)           # no installed-filter in ask
        self.assertNotIn("abcd1234efgh5678ijkl", self.out)
        self.assertEqual(d["observing_since"] is not None, True)
        self.go(ts(2026, 12, 8, 12, 5))                    # the cron run keeps only installed playbooks
        keys = sorted(e["key"] for e in self.state()["events"].values())
        self.assertEqual(keys, ["disk", "svc:nginx"])

    def test_review_counts_short_incident_once(self):
        self.install()
        self.prime()
        o = ts(2026, 12, 3, 8, 0)
        self.write_history(self.rec(o, o + 90, title="nginx is down", detail="nginx failed. AI: bad config"))
        self.go(SLOT + 60)
        body = self.sent()[0]["message"]
        self.assertEqual(body.count("nginx is down"), 1)
        self.assertIn("From the alert: nginx failed. AI: bad config", body)


class HeldIsDelivered(Base):
    def test_review_during_quiet_hours_counts_as_delivered(self):
        self.install()
        self.prime()
        self.go(ts(2026, 12, 6, 12, 0))
        self.set_quiet("00:00", "23:59")
        with mock.patch.object(wr.notify, "send", return_value={"ntfy": "held"}):
            self.assertTrue(wr.deliver({"channels": ["ntfy"]}, {"title": "t", "body": "b", "severity": "info"}))
        with mock.patch.object(wr.notify, "send", return_value={"ntfy": "boom"}):
            self.assertFalse(wr.deliver({"channels": ["ntfy"]}, {"title": "t", "body": "b", "severity": "info"}))


class AiFallback(Base):
    def facts_part(self, body):
        return body.split("\n\n", 1)[1] if body.startswith(("SHORT READ", "The AI read")) else body

    def test_ai_failure_keeps_every_fact(self):
        self.install(REVIEW_AI="on")
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0), detail="password=hunter2hunter2 failed")})
        self.go(ts(2026, 12, 3, 8, 5))
        self.ai_result = wr.ai.AiResult(False, "", "daily AI budget reached")
        self.go(SLOT + 60)
        failed = self.sent()[0]["message"]
        self.assertIn("The AI read is unavailable (daily AI budget reached). The facts below are complete.", failed)
        self.assertIn("Disk / is 96% full (server-watch)", failed)
        # the AI got masked, already-summarized facts, nothing from a raw file
        self.assertEqual(len(self.ai_prompts), 1)
        self.assertIn("Disk / is 96% full", self.ai_prompts[0])
        # the same week with a working AI: identical facts, plus the unverified read on top
        self.s.cleanup()
        self.setUp()
        self.install(REVIEW_AI="on")
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0), detail="password=hunter2hunter2 failed")})
        self.go(ts(2026, 12, 3, 8, 5))
        self.ai_result = wr.ai.AiResult(True, "A short week.\nDisk was the story.", "")
        self.go(SLOT + 60)
        ok = self.sent()[0]["message"]
        self.assertTrue(ok.startswith("SHORT READ (written by AI from the facts below, unverified)\nA short week."))
        self.assertEqual(self.facts_part(ok), self.facts_part(failed))

    def test_ai_off_makes_no_call(self):
        self.install()
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 12, 3, 8, 0))})
        self.go(ts(2026, 12, 3, 8, 5))
        self.go(SLOT + 60)
        self.assertEqual(self.ai_prompts, [])


class QuietHours(Base):
    def test_review_waits_for_quiet_hours_to_end_and_goes_out_once(self):
        self.install(REVIEW_TIME="23:00")
        self.set_quiet("22:00", "08:00")
        self.prime()
        slot = ts(2026, 12, 6, 23, 0)
        self.go(slot + 60)
        self.assertEqual(self.sent(), [])
        self.assertIn("quiet hours", self.out)
        self.go(ts(2026, 12, 7, 7, 59))
        self.assertEqual(self.sent(), [])
        self.go(ts(2026, 12, 7, 8, 1))
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 7, 12, 0))
        self.assertEqual(len(self.sent()), 1)

    def test_not_sent_two_days_late(self):
        self.install()
        self.prime()
        self.go(SLOT + 3 * 86400)
        self.assertEqual(self.sent(), [])
        self.assertIn("skipped", self.out)

    def test_undelivered_review_is_retried_and_not_duplicated(self):
        self.install()
        self.prime()
        with mock.patch.object(wr.notify, "send", return_value={"ntfy": "error: down"}):
            self.go(SLOT + 60, expect_rc=2)
        self.assertIsNotNone(self.state()["pending"])
        self.go(SLOT + 660)
        self.assertEqual(len(self.sent()), 1)
        self.assertIsNone(self.state()["pending"])


class Ask(Base):
    def setup_history(self):
        self.install()
        self.prime(ts(2026, 11, 1, 12, 0))
        for day, dur in ((10, 30), (17, 90), (24, 10)):
            o = ts(2026, 11, day, 10, 0)
            self.write_incidents("server-watch", {"site": inc(o, title="Site shop.example.com is down",
                                                              detail="HTTP 502 api_key=sk-abcdefghijklmnop1234 token=abcd1234")})
            self.go(o + 300)
            self.write_incidents("server-watch", {})
            self.go(o + dur * 60)
        self.write_incidents("server-watch", {"disk": inc(ts(2026, 12, 4, 9, 0), title="Disk / is 96% full")})
        self.go(ts(2026, 12, 4, 9, 5))

    def ask_json(self, *args, now=None):
        self.go(now or ts(2026, 12, 8, 12, 0), "ask", *args, "--json")
        return json.loads(self.out)

    def test_counts_repeats_durations_and_filters(self):
        self.setup_history()
        d = self.ask_json("--since", "30d")
        self.assertEqual(d["total_matching"], 4)
        rep = d["repeated"][0]
        self.assertEqual((rep["title"], rep["times"]), ("Site shop.example.com is down", 3))
        self.assertEqual(d["by_playbook"]["server-watch"]["incidents"], 4)
        self.assertEqual([i["still_open"] for i in d["incidents"]][0], True)       # newest first, the disk is open
        only = self.ask_json("--since", "30d", "--key", "shop", "--playbook", "server-watch")
        self.assertEqual(only["total_matching"], 3)
        self.assertEqual(self.ask_json("--since", "30d", "--playbook", "uptime")["total_matching"], 0)
        self.assertEqual(self.ask_json("--open")["total_matching"], 1)
        self.assertEqual(self.ask_json("--since", "30d", "--limit", "2")["returned"], 2)

    def test_output_is_masked(self):
        self.setup_history()
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "90d", "--json")
        text = self.out
        self.assertNotIn("sk-abcdefghijklmnop1234", text)
        self.assertNotIn("abcd1234", text)
        self.assertIn("HTTP 502", text)
        self.assertNotIn("sk-abcdefghijklmnop1234", read(os.path.join(self.pdir, "state.json")))   # masked at rest too

    def test_coverage_notes_say_what_is_missing(self):
        self.setup_history()
        d = self.ask_json("--since", "30d")
        self.assertTrue(any("uptime" in n for n in d["notes"]))
        far = self.ask_json("--since", "20w")
        self.assertTrue(any("KEEP_WEEKS" in n for n in far["notes"]))
        self.assertTrue(any("Only incidents since" in n for n in far["notes"]))

    def test_text_mode_and_bad_arguments(self):
        self.setup_history()
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "30d")
        self.assertIn("happened 3 times", self.out)
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "soon", expect_rc=2)
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--bogus", expect_rc=2)

    def test_old_incidents_are_pruned_after_keep_weeks(self):
        self.install(KEEP_WEEKS="2")
        self.prime()
        self.write_incidents("server-watch", {"a": inc(ts(2026, 11, 2, 9, 0))})
        self.go(ts(2026, 11, 2, 9, 5))
        self.write_incidents("server-watch", {})
        self.go(ts(2026, 11, 2, 10, 0))
        self.assertEqual(len(self.state()["events"]), 1)
        self.go(ts(2026, 12, 1, 10, 0))
        self.assertEqual(self.state()["events"], {})

    def test_ask_works_when_the_agent_runs_it_by_hand(self):
        import subprocess
        self.setup_history()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AIPB_", "PYTHON"))}
        env.update(HOME=self.s.home, WEEKLY_REVIEW_NOW=str(ts(2026, 12, 8, 12, 0)), TZ="UTC", AIPB_TEST="1")
        r = subprocess.run([sys.executable, "-I", os.path.join(self.pdir, "code", "run.py"), "ask", "--since", "30d",
                            "--json"], env=env, capture_output=True, text=True, timeout=60, cwd="/")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        d = json.loads(r.stdout)
        self.assertEqual(d["total_matching"], 4)
        self.assertEqual(d["timezone"], "Europe/Berlin")

    def test_ask_never_writes(self):
        self.setup_history()
        before = read(os.path.join(self.pdir, "state.json"))
        self.go(ts(2026, 12, 8, 12, 0), "ask", "--since", "30d", "--json")
        self.assertEqual(read(os.path.join(self.pdir, "state.json")), before)


class Misc(Base):
    def test_preview_sends_nothing_and_send_now_sends(self):
        self.install()
        self.prime()
        self.go(SLOT + 3600, "preview")
        self.assertIn("Weekly review:", self.out)
        self.assertEqual(self.sent(), [])
        self.go(SLOT + 3600, "send-now")
        self.assertEqual(len(self.sent()), 1)

    def test_catalogs_are_complete_in_four_languages(self):
        from aipb import i18n
        self.assertEqual(i18n.check(PB), [])
        for code in ("tr", "de", "es"):
            self.assertTrue(os.path.isfile(os.path.join(PB, "messages", f"{code}.json")))

    def test_turkish_message(self):
        self.install()
        write(self.core_env, read(self.core_env) + "LANGUAGE=tr\n")
        self.prime()
        self.go(SLOT + 60)
        self.assertTrue(self.sent()[0]["title"].endswith("sakin bir hafta (29 Kasım Pazar - 6 Aralık Pazar)"),
                        self.sent()[0]["title"])

    def test_uninstall_removes_the_folder_and_the_schedule(self):
        self.install()
        self.prime()
        self.assertIn("ai-playbook:weekly-review", self.s.crontab())
        self.s.aipb("uninstall", "weekly-review", "--data", "delete")
        self.assertFalse(os.path.exists(self.pdir))
        self.assertNotIn("ai-playbook:weekly-review", self.s.crontab())


# v0.4: in-process load_config()/main() ask the delivery layer for the channels (DESIGN.md §25); tests that run
# the playbook through `aipb run` set a real route instead (Sandbox.set_route / the CHANNELS install shortcut).
from route import use_route  # noqa: E402

_ROUTE = use_route("ntfy")


def setUpModule():
    _ROUTE.start()


def tearDownModule():
    _ROUTE.stop()


if __name__ == "__main__":
    unittest.main()
