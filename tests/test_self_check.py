"""Self-check playbook: daily catch-up, dedup, monthly proof of life, heartbeat, stale playbooks, doctor, AI login.

The playbook runs in-process (so core functions can be faked); time is simulated with SELF_CHECK_NOW.
Notifications go to a MockHTTP server through a real ntfy channel in a sandboxed install.
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import socket
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

SELF = os.path.join(REPO, "playbooks", "self-check")
UPTIME = os.path.join(REPO, "playbooks", "uptime")
_spec = importlib.util.spec_from_file_location("self_check_run", os.path.join(SELF, "run.py"))
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)

DAY = 86400
AI_OK = {"ok": True, "enabled": True}


def at(day_offset: int, hh: int, mm: int = 0) -> float:
    d = datetime.date.today() + datetime.timedelta(days=day_offset)
    return datetime.datetime.combine(d, datetime.time(hh, mm)).timestamp()


def closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class CronMath(unittest.TestCase):
    def test_max_gap(self):
        self.assertEqual(sc.max_gap_seconds("* * * * *"), 60)
        self.assertEqual(sc.max_gap_seconds("3-59/10 * * * *"), 600)
        self.assertEqual(sc.max_gap_seconds("23 6 * * *"), DAY)
        self.assertEqual(sc.max_gap_seconds("0 9 * * 1-5"), 3 * DAY)
        self.assertEqual(sc.max_gap_seconds("0 0 1 * *"), 31 * DAY)
        self.assertIsNone(sc.max_gap_seconds("0 0 31 2 *"))
        with self.assertRaises(ValueError):
            sc.max_gap_seconds("61 * * * *")

    def test_config_validation(self):
        with self.assertRaises(sc.ConfigError):
            sc.load_config({"CHECK_TIME": "25:00"})
        with self.assertRaises(sc.ConfigError):
            sc.load_config({"DISK_WARN_PERCENT": "10"})
        with self.assertRaises(sc.ConfigError):
            sc.load_config({"HEARTBEAT_URL": "ftp://x"})
        self.assertEqual(sc.load_config({})["check_minutes"], 6 * 60 + 23)


class SelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="self-check-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "self-check")
        self.ai_calls = 0
        self.ai_result = dict(AI_OK)

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def install(self, **kv):
        answers = dict(CHANNELS="ntfy", CHECK_TIME="00:00", AI_TEST="off")
        answers.update(kv)
        self.s.aipb("install", SELF, "--answers", self.s.answers(**answers))
        self.s.aipb("gc")  # creates logs/core.log, which the "cleanup still runs" check looks at
        self.good_crontab = self.s.crontab()

    def go(self, now, cron=True, expect_rc=0):
        """One cron tick of self-check at simulated time `now`. Returns the printed log."""
        core_log = os.path.join(self.s.root, "logs", "core.log")
        if os.path.exists(core_log):
            os.utime(core_log, (now, now))  # pretend the daily cleanup ran just now
        env = dict(self.s.env, AIPB_CONFIG=os.path.join(self.pdir, "config.env"),
                   AIPB_SECRETS=os.path.join(self.s.root, "secrets", "self-check.env"),
                   AIPB_STATE=os.path.join(self.pdir, "state.json"), SELF_CHECK_NOW=str(now))

        def fake_ai():
            self.ai_calls += 1
            return dict(self.ai_result)

        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sc, "cron_running", return_value=cron), \
                mock.patch.object(sc.ai, "ai_cli_test", side_effect=fake_ai), contextlib.redirect_stdout(out):
            rc = sc.main()
        self.assertEqual(rc, expect_rc, out.getvalue())
        return out.getvalue()

    def sent(self):
        return [r["json"] for r in self.http.requests if r["method"] == "POST" and r["path"] == "/"]

    def titles(self):
        return [m["title"] for m in self.sent()]

    def pings(self):
        return [r for r in self.http.requests if r["method"] == "GET"]

    def state(self):
        return json.loads(read(os.path.join(self.pdir, "state.json")))

    # --- first run, monthly note -----------------------------------------------------------------

    def test_first_run_confirms_and_verifies_channel(self):
        self.install()
        self.go(at(1, 7))
        titles = self.titles()
        self.assertEqual(len(titles), 2, titles)
        self.assertTrue(any("channel test" in t for t in titles), "unverified channel gets one real test message")
        self.assertTrue(any("installed and working" in t for t in titles))
        ok = [m for m in self.sent() if "installed and working" in m["title"]][0]
        self.assertIn("real test message on ntfy", ok["message"])
        self.assertIn("knowledge base", ok["message"])
        self.assertIn("disk", ok["message"])
        self.assertIn("ntfy", self.state()["verified"])

    def test_silent_when_all_good_then_monthly_ok(self):
        self.install()
        self.go(at(1, 7))
        base = len(self.sent())
        for d in range(2, 30):
            self.go(at(d, 7))
        self.assertEqual(len(self.sent()), base, "nothing to say for 4 weeks")
        self.go(at(32, 7))
        new = self.titles()[base:]
        self.assertEqual([t for t in new if "all good" in t].__len__(), 1, new)
        self.go(at(33, 7))
        self.assertEqual(len([t for t in self.titles() if "all good" in t]), 1, "once a month, not daily")

    def test_monthly_ok_can_be_switched_off(self):
        self.install(MONTHLY_OK="off")
        self.go(at(1, 7))
        base = len(self.sent())
        self.go(at(40, 7))
        self.assertFalse([t for t in self.titles()[base:] if "all good" in t])

    # --- catch-up --------------------------------------------------------------------------------

    def test_daily_check_runs_once_even_if_cron_fires_144_times(self):
        self.install(CHECK_TIME="00:00", AI_TEST="on")
        start = at(1, 0, 5)
        for i in range(144):
            self.go(start + i * 600)
        self.assertEqual(self.ai_calls, 1, "the AI login test costs a budget call: once a day")
        self.assertEqual(len(self.state()["last_daily"]), 10)
        self.go(at(2, 0, 5))
        self.assertEqual(self.ai_calls, 2, "next day, once more")

    def test_catch_up_after_server_was_off_at_check_time(self):
        self.install(CHECK_TIME="06:23", AI_TEST="on")
        self.go(at(1, 7))                      # day 1: first run
        self.go(at(1, 8))
        self.go(at(2, 6, 3))                   # before 06:23: not due
        self.assertEqual(self.ai_calls, 1)
        self.go(at(2, 9, 41))                  # server came back late: runs now
        self.assertEqual(self.ai_calls, 2)
        self.go(at(2, 23))
        self.assertEqual(self.ai_calls, 2)

    # --- problems and dedup ------------------------------------------------------------------------

    def break_crontab(self):
        self.s.set_crontab("")  # the schedules of gc and self-check vanish

    def test_core_doctor_issues_are_surfaced(self):
        self.install()
        self.go(at(1, 7))
        base = len(self.sent())
        self.break_crontab()
        self.go(at(2, 7))
        msg = self.sent()[base]
        self.assertIn("SELF-CHECK: 2 problems", msg["title"])
        self.assertIn("schedule is missing from crontab", msg["message"])
        self.assertIn("daily cleanup schedule is missing", msg["message"])
        self.assertIn("What to do:", msg["message"])

    def test_same_problem_is_not_repeated_for_three_days(self):
        self.install()
        self.go(at(1, 7))
        self.break_crontab()
        self.go(at(2, 7))
        n = len(self.sent())
        self.go(at(3, 7))
        self.go(at(4, 7))
        self.assertEqual(len(self.sent()), n, "unchanged for 2 days: silent")
        self.go(at(5, 7))
        self.assertEqual(len(self.sent()), n + 1, "3 days passed: repeated once")
        self.assertIn("SELF-CHECK", self.titles()[-1])
        self.go(at(6, 7))
        self.assertEqual(len(self.sent()), n + 1)

    def test_changed_problem_set_is_reported_at_once_and_resolution_too(self):
        self.install()
        self.go(at(1, 7))
        self.break_crontab()
        self.go(at(2, 7))
        n = len(self.sent())
        self.go(at(3, 7), cron=False)          # a new problem joins: different set
        self.assertEqual(len(self.sent()), n + 1)
        self.assertIn("3 problems", self.titles()[-1])
        self.s.set_crontab(self.good_crontab)
        self.go(at(4, 7))
        self.assertIn("problems resolved", self.titles()[-1])
        self.go(at(5, 7))
        self.assertEqual(len([t for t in self.titles() if "resolved" in t]), 1)

    def test_cron_not_running_is_critical(self):
        self.install()
        self.go(at(1, 7), cron=False)
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertEqual(msg["priority"], 5)
        self.assertIn("cron service is not running", msg["message"])

    def test_disk_full_warning(self):
        self.install(DISK_WARN_PERCENT="50")
        usage = mock.Mock(total=100 * 1024 ** 3, free=5 * 1024 ** 3)
        with mock.patch.object(sc.shutil, "disk_usage", return_value=usage):
            self.go(at(1, 7))
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("95% full", msg["message"])

    def test_oversized_logs_are_reported(self):
        self.install()
        write(os.path.join(self.pdir, "logs", "run.log"), "x" * (6 * 1024 * 1024))
        self.go(at(1, 7))
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("Logs of self-check are 6.0 MB", msg["message"])

    # --- stale playbooks ---------------------------------------------------------------------------

    def install_uptime(self):
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", CHANNELS="ntfy"))

    def write_last_run(self, finished_ts, rc=0):
        iso = datetime.datetime.fromtimestamp(finished_ts, datetime.timezone.utc).replace(microsecond=0).isoformat()
        write(os.path.join(self.s.root, "playbooks", "uptime", "last_run.json"),
              json.dumps({"started": iso, "finished": iso, "rc": rc, "timed_out": False}))

    def test_stale_playbook_is_detected(self):
        self.install()
        self.install_uptime()
        now = at(2, 7)
        self.write_last_run(now - 3 * 3600)  # every-minute playbook silent for 3 hours
        self.go(now)
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("uptime last ran 3 h ago", msg["message"])
        self.assertIn("silently broken", msg["message"])

    def _registry_edit(self, pid, **kv):
        path = os.path.join(self.s.root, "registry.json")
        reg = json.loads(read(path))
        reg["playbooks"][pid].update(kv)
        write(path, json.dumps(reg))

    def test_paused_playbook_is_not_stale(self):
        self.install()
        self.install_uptime()
        now = at(2, 7)
        self.write_last_run(now - 3 * 3600)
        self._registry_edit("uptime", paused="2026-12-09T00:00:00+00:00")
        self.go(now)
        self.assertFalse([t for t in self.titles() if "problem" in t])

    def test_schedule_override_sets_what_late_means(self):
        self.install()
        self.install_uptime()
        now = at(2, 7)
        self.write_last_run(now - 3 * 3600)  # late for an every-minute playbook, fine for an hourly one
        self._registry_edit("uptime", schedule_override={"cron": "0 * * * *", "set": "2026-12-09T00:00:00+00:00"})
        self.go(now)
        self.assertFalse([t for t in self.titles() if "problem" in t])

    def test_fresh_playbook_is_fine_and_failed_last_run_is_noticed(self):
        self.install()
        self.install_uptime()
        now = at(2, 7)
        self.write_last_run(now - 90)
        self.go(now)
        self.assertFalse([t for t in self.titles() if "problem" in t])
        self.write_last_run(now + DAY - 90, rc=2)
        self.go(now + DAY)
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("The last run of uptime ended with error code 2", msg["message"])

    def test_playbook_that_never_ran_is_detected(self):
        self.install()
        self.install_uptime()
        self.go(at(2, 7))
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("uptime has never run", msg["message"])

    def test_slow_schedule_gets_slow_tolerance(self):
        """A daily playbook that ran 2 days ago is still within 3x its schedule."""
        self.install()
        self.install_uptime()
        m = os.path.join(self.s.root, "playbooks", "uptime", "code", "playbook.json")
        data = json.loads(read(m))
        data["schedule"]["cron"] = "30 4 * * *"
        write(m, json.dumps(data))
        now = at(2, 7)
        self.write_last_run(now - 2 * DAY)
        self.go(now)
        self.assertFalse([t for t in self.titles() if "problem" in t])
        self.write_last_run(now + DAY - 4 * DAY)
        self.go(now + DAY)
        self.assertTrue([t for t in self.titles() if "problem" in t])

    # --- AI login ----------------------------------------------------------------------------------

    def test_ai_login_failure_gives_plain_remedy(self):
        self.install(AI_TEST="on")
        self.ai_result = {"ok": False, "enabled": True, "reason": "Invalid API key. Please run /login",
                          "agent": "..."}
        self.go(at(1, 7))
        msg = [m for m in self.sent() if "problem" in m["title"]][0]
        self.assertIn("login has probably expired", msg["message"])
        self.assertIn("run `claude` once", msg["message"])
        self.assertIn("claude setup-token", msg["message"])

    def test_ai_off_or_over_budget_is_not_a_problem(self):
        self.install(AI_TEST="on")
        self.ai_result = {"ok": False, "enabled": False, "reason": "AI is turned off (AI_ENABLED in config/core.env)."}
        self.go(at(1, 7))
        self.ai_result = {"ok": False, "enabled": True, "reason": "daily AI budget reached"}
        self.go(at(2, 7))
        self.assertFalse([t for t in self.titles() if "problem" in t])

    def test_ai_test_off_makes_no_call(self):
        self.install(AI_TEST="off")
        self.go(at(1, 7))
        self.assertEqual(self.ai_calls, 0)

    # --- channels ------------------------------------------------------------------------------------

    def test_channel_verified_recently_gets_no_test_message(self):
        self.install()
        self.go(at(1, 7))
        base = len(self.sent())
        self.go(at(10, 7))
        self.assertEqual(len(self.sent()), base)

    def test_channel_not_verified_for_30_days_is_tested_again(self):
        self.install()
        self.go(at(1, 7))
        self.go(at(40, 7))
        self.assertEqual(len([t for t in self.titles() if "channel test" in t]), 2)

    def test_broken_channel_is_a_problem_and_message_is_retried(self):
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url + "/status/500", NTFY_TOPIC="self-check-topic"))
        self.install()
        self.go(at(1, 7), expect_rc=2)
        st = self.state()
        self.assertTrue(st["pending"], "undelivered message is kept")
        self.assertIn("problem", st["pending"]["title"])
        self.assertIn("test message on channel ntfy failed", st["pending"]["body"])
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="self-check-topic"))
        self.go(at(1, 7, 10))                  # not a daily run: only the retry
        self.assertTrue([t for t in self.titles() if "problem" in t])
        self.assertIsNone(self.state()["pending"])

    def test_heartbeat_is_pinged_on_every_run(self):
        self.install(HEARTBEAT_URL=self.http.url + "/ping/abc-secret-key")
        for i in range(3):
            self.go(at(1, 7, i * 10))
        pings = self.pings()
        self.assertEqual(len(pings), 3)
        self.assertEqual(pings[0]["path"], "/ping/abc-secret-key")
        self.assertEqual(self.state()["heartbeat"]["last_error"], "")

    def test_heartbeat_failure_is_only_logged_and_never_leaks_the_url(self):
        url = f"http://127.0.0.1:{closed_port()}/ping/abc-secret-key"
        self.install(HEARTBEAT_URL=url)
        out = self.go(at(1, 7))
        self.assertIn("heartbeat failed (127.0.0.1)", out)
        self.assertNotIn("abc-secret-key", out)
        self.assertTrue(self.titles(), "the daily check still ran and reported")
        self.assertNotIn("abc-secret-key", json.dumps(self.sent()))

    def test_heartbeat_http_error_counts_as_failure(self):
        self.install(HEARTBEAT_URL=self.http.url + "/status/500")
        out = self.go(at(1, 7))
        self.assertIn("heartbeat failed", out)
        self.assertIn("HTTP 500", out)

    def test_heartbeat_failing_for_a_day_is_reported(self):
        url = f"http://127.0.0.1:{closed_port()}/ping/k"
        self.install(HEARTBEAT_URL=url)
        self.go(at(1, 7))
        self.go(at(2, 7, 0))
        msgs = [m for m in self.sent() if "problem" in m["title"]]
        self.assertTrue(any("heartbeat ping has failed" in m["message"] for m in msgs))

    def test_no_heartbeat_without_url(self):
        self.install()
        self.go(at(1, 7))
        self.assertEqual(self.pings(), [])

    def test_heartbeat_url_is_stored_as_secret(self):
        self.install(HEARTBEAT_URL="https://hc-ping.com/abc-secret-key")
        self.assertNotIn("abc-secret-key", read(os.path.join(self.pdir, "config.env")))
        sec = os.path.join(self.s.root, "secrets", "self-check.env")
        self.assertIn("abc-secret-key", read(sec))
        self.assertEqual(oct(os.stat(sec).st_mode & 0o777), "0o600")

    # --- end to end through aipb -------------------------------------------------------------------------

    def test_install_run_uninstall(self):
        self.s.aipb("install", SELF, "--answers",
                    self.s.answers(CHANNELS="ntfy", AI_TEST="off", HEARTBEAT_URL=self.http.url + "/ping/k"))
        self.assertIn("ai-playbook:self-check", self.s.crontab())
        self.assertIn("3-59/10 * * * *", self.s.crontab())
        r = self.s.aipb("run", "self-check", check=False)
        log = read(os.path.join(self.pdir, "logs", "run.log"))
        self.assertIn("daily check done", log)
        self.assertIn("heartbeat ok", log)
        self.assertNotIn("Traceback", log)
        self.assertIn(r.returncode, (0, 2), log)
        self.assertTrue(self.titles())
        self.assertEqual(len(self.pings()), 1)
        self.s.aipb("uninstall", "self-check", "--data", "delete")
        self.assertNotIn("self-check", self.s.crontab())
        self.assertFalse(os.path.exists(self.pdir))


class RepoFiles(unittest.TestCase):
    def test_manifest_and_docs_exist(self):
        for f in ("playbook.json", "run.py", "INSTALL.md", "SKILL.md", "README.md"):
            self.assertTrue(os.path.isfile(os.path.join(SELF, f)), f)
        self.assertTrue(os.path.isfile(os.path.join(REPO, "core", "guides", "heartbeat.md")))
        m = json.loads(read(os.path.join(SELF, "playbook.json")))
        self.assertEqual(m["autonomy_max"], 0)
        self.assertEqual(len(m["schedule"]["cron"].split()), 5)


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
