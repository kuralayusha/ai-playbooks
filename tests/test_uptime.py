"""Uptime playbook: thresholds, reminders, recovery, readable errors, history, AI fallback, clean uninstall.

Time is simulated with UPTIME_NOW (epoch seconds), so a 'one hour later' check runs instantly.
"""
import importlib.util
import json
import os
import socket
import ssl
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

UPTIME = os.path.join(REPO, "playbooks", "uptime")
T0 = 1_800_000_000  # a fixed "now" for simulated time
MIN = 60

sys.dont_write_bytecode = True  # keep playbooks/uptime free of __pycache__
_spec = importlib.util.spec_from_file_location("uptime_run", os.path.join(UPTIME, "run.py"))
up = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(up)


class Target:
    """A website we can switch up and down: paths map to (status, body)."""

    def __init__(self):
        self.pages = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                code, body = outer.pages.get(self.path.split("?")[0], (200, "Welcome to the shop"))
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def set(self, path, code, body="error"):
        self.pages[path] = (code, body)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


FAKE_AI = '''
import json, os, time
class R:
    def __init__(self, ok, text="", reason=""):
        self.ok, self.text, self.reason = ok, text, reason
def prompt_template(task, facts, instructions):
    return task + "\\n" + json.dumps(facts) + "\\n" + instructions
def ask(prompt, *, source, max_input_chars=12000, timeout=90):
    with open(os.environ["FAKE_AI_LOG"], "a") as f:
        f.write(json.dumps({"source": source, "prompt": prompt, "timeout": timeout}) + "\\n")
    mode = os.environ.get("FAKE_AI_MODE", "ok")
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        return R(False, reason="over daily cap")
    return R(True, "Most likely the web app process stopped. Check that it is running.")
'''


class UptimeUnit(unittest.TestCase):
    def test_status_range_parsing(self):
        self.assertEqual(up.parse_status_ranges("200-399"), [(200, 399)])
        self.assertEqual(up.parse_status_ranges("200, 204,301-302"), [(200, 200), (204, 204), (301, 302)])
        for bad in ("", "abc", "500-200", "200-", "99", "200-700"):
            with self.assertRaises(up.ConfigError, msg=bad):
                up.parse_status_ranges(bad)
        r = up.parse_status_ranges("200-299,401")
        self.assertTrue(up.status_ok(401, r))
        self.assertFalse(up.status_ok(302, r))

    def test_targets_and_safe_url(self):
        self.assertEqual(up.parse_targets("example.com, https://a.b/x ,example.com"),
                         ["https://example.com", "https://a.b/x"])
        with self.assertRaises(up.ConfigError):
            up.parse_targets("ftp://x")
        self.assertEqual(up.safe_url("https://u:pw@api.x.com:8443/v1?key=SECRET&a"),
                         "https://api.x.com:8443/v1?key=…&a")

    def test_durations(self):
        self.assertEqual(up.duration(42), "42 s")
        self.assertEqual(up.duration(600), "10 min")
        self.assertEqual(up.duration(3 * 3600 + 5 * 60), "3 h 5 min")
        self.assertEqual(up.duration(2 * 86400 + 3600), "2 d 1 h")

    def test_errors_are_plain_words(self):
        import urllib.error
        url = "https://shop.example.com"
        e = ssl.SSLCertVerificationError(1, "x")
        e.verify_message = "certificate has expired"
        self.assertIn("has expired", up.describe_error(urllib.error.URLError(e), url, 10))
        g = socket.gaierror(-2, "Name or service not known")
        self.assertIn("DNS lookup failed", up.describe_error(urllib.error.URLError(g), url, 10))
        self.assertIn("refused the connection on port 443",
                      up.describe_error(urllib.error.URLError(ConnectionRefusedError(111, "x")), url, 10))
        self.assertIn("within 7 seconds", up.describe_error(socket.timeout("timed out"), url, 7))


class UptimeTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()       # receives the notifications (ntfy)
        self.site = Target()         # the thing being watched
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="uptime-test-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "uptime")
        self.ai_log = os.path.join(self.s.dir, "ai.jsonl")
        self.s.env["FAKE_AI_LOG"] = self.ai_log

    def tearDown(self):
        self.http.close()
        self.site.close()
        self.s.cleanup()

    def install(self, **kv):
        answers = dict(TARGETS=self.site.url + "/", CHANNELS="ntfy", AI_DIAGNOSIS="off")
        answers.update(kv)
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(**answers))

    def run_at(self, t, env=None, rc=0):
        r = self.s.aipb("run", "uptime", env=dict({"UPTIME_NOW": str(t)}, **(env or {})), check=False)
        self.assertEqual(r.returncode, rc, read(os.path.join(self.pdir, "logs", "run.log")))
        return r

    def sent(self):
        return [r["json"] for r in self.http.requests if r["path"] == "/"]

    def state(self):
        return json.loads(read(os.path.join(self.pdir, "state.json")))["targets"]

    def incidents(self):
        path = os.path.join(self.pdir, "incidents.json")
        return json.loads(read(path))["incidents"] if os.path.exists(path) else {}

    def summary(self):
        return json.loads(read(os.path.join(self.pdir, "summary.json")))

    def use_fake_ai(self, mode="ok"):
        write(os.path.join(self.s.root, "core", "lib", "aipb", "ai.py"), FAKE_AI)
        self.s.env["FAKE_AI_MODE"] = mode

    # --- language ---------------------------------------------------------------------------------

    def set_language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        old = read(core_env) if os.path.exists(core_env) else ""
        write(core_env, "".join(ln + "\n" for ln in old.splitlines() if not ln.startswith("LANGUAGE=")) + f"LANGUAGE={code}\n")

    def go_down(self):
        self.install(FAILURES_BEFORE_ALERT="1")
        self.site.set("/", 503)
        self.run_at(T0)
        return self.sent()

    def test_catalogs_are_complete(self):
        from aipb import i18n
        self.assertEqual(i18n.check(UPTIME), [])

    def test_turkish_language_sends_turkish(self):
        self.set_language("tr")
        msgs = self.go_down()
        self.assertEqual(len(msgs), 1)
        self.assertRegex(msgs[0]["title"], r"127\.0\.0\.1:\d+ kapalı")
        self.assertIn("çalışmıyor", msgs[0]["message"])
        self.assertIn("HTTP 503 (Service Unavailable) yanıtı verdi", msgs[0]["message"])
        self.site.set("/", 200, "ok")
        self.run_at(T0 + 5 * MIN)
        self.assertIn("ÇÖZÜLDÜ", self.sent()[1]["title"])
        self.assertIn("5 dk", self.sent()[1]["title"])

    def test_broken_translation_falls_back_to_english(self):
        self.set_language("tr")
        self.install(FAILURES_BEFORE_ALERT="1")
        path = os.path.join(self.pdir, "code", "messages", "tr.json")
        cat = json.loads(read(path))
        cat["down.title"] = "KAPALI: {isim}"          # wrong placeholder
        write(path, json.dumps(cat, ensure_ascii=False))
        self.site.set("/", 503)
        self.run_at(T0)
        msg = self.sent()[0]
        self.assertRegex(msg["title"], r"127\.0\.0\.1:\d+ is down")    # this one message is English
        self.assertIn("çalışmıyor", msg["message"])       # the rest stays Turkish

    def test_user_wording_wins_over_every_language(self):
        self.set_language("tr")
        self.install(FAILURES_BEFORE_ALERT="1")
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"down.title": "The shop is dead: {name}"}))
        self.site.set("/", 503)
        self.run_at(T0)
        self.assertIn("The shop is dead: 127.0.0.1", self.sent()[0]["title"])

    def test_english_is_the_default(self):
        msgs = self.go_down()
        self.assertRegex(msgs[0]["title"], r"127\.0\.0\.1:\d+ is down")

    # --- alerting ------------------------------------------------------------------------------

    def test_alert_only_at_threshold_and_only_once(self):
        self.install()
        self.site.set("/", 503)
        self.run_at(T0)
        self.run_at(T0 + MIN)
        self.assertEqual(self.sent(), [], "no alert before 3 failures")
        self.run_at(T0 + 2 * MIN)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["priority"], 5)  # critical
        self.assertRegex(msgs[0]["title"], r"127\.0\.0\.1:\d+ is down")
        self.assertIn("HTTP 503 (Service Unavailable)", msgs[0]["message"])
        self.assertIn("3 failed checks in a row", msgs[0]["message"])
        self.assertIn("Response time:", msgs[0]["message"])
        for i in range(3, 8):
            self.run_at(T0 + i * MIN)
        self.assertEqual(len(self.sent()), 1, "no repeat within the reminder interval")
        st = list(self.state().values())[0]
        self.assertEqual((st["consecutive_failures"], st["down_since"]), (8, T0))
        inc = list(self.incidents().values())
        self.assertEqual(len(inc), 1)
        self.assertTrue(inc[0]["announced"])

    def test_short_blip_is_not_reported(self):
        self.install()
        self.site.set("/", 500)
        self.run_at(T0)
        self.run_at(T0 + MIN)
        self.site.set("/", 200, "ok")
        self.run_at(T0 + 2 * MIN)
        self.assertEqual(self.sent(), [], "2 failures then success: no alert, no recovery")
        self.assertEqual(list(self.state().values())[0]["consecutive_failures"], 0)

    def test_reminder_timing(self):
        """Core lifecycle: first reminder after REMIND_EVERY_MINUTES, then growing (x2 since the last message)."""
        self.install(FAILURES_BEFORE_ALERT="1", REMIND_EVERY_MINUTES="60")
        self.site.set("/", 502)
        self.run_at(T0)
        self.run_at(T0 + 59 * MIN)
        self.assertEqual(len(self.sent()), 1)
        self.run_at(T0 + 60 * MIN)
        msgs = self.sent()
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["priority"], 4)  # warning
        self.assertIn("STILL OPEN", msgs[1]["title"])
        self.assertIn("1 h", msgs[1]["title"])
        self.assertIn("Current error: Answered with HTTP 502", msgs[1]["message"])
        self.run_at(T0 + 61 * MIN)
        self.run_at(T0 + 179 * MIN)
        self.assertEqual(len(self.sent()), 2)
        self.run_at(T0 + 180 * MIN)   # 120 min after the previous reminder
        self.assertEqual(len(self.sent()), 3)

    def test_reminders_off(self):
        self.install(FAILURES_BEFORE_ALERT="1", REMIND_EVERY_MINUTES="0")
        self.site.set("/", 502)
        self.run_at(T0)
        self.run_at(T0 + 300 * MIN)
        self.assertEqual(len(self.sent()), 1)

    def test_recovery_message_with_duration(self):
        self.install()
        self.site.set("/", 503)
        for i in range(3):
            self.run_at(T0 + i * MIN)
        self.site.set("/", 200, "fine")
        self.run_at(T0 + 10 * MIN)
        msgs = self.sent()
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["tags"], ["white_check_mark"])  # resolved
        self.assertRegex(msgs[1]["title"], r"RESOLVED: 127\.0\.0\.1:\d+ is down")
        self.assertIn("after 8 min", msgs[1]["title"])   # the incident opened at the 3rd failed check
        self.assertIn("Open for: 8 min", msgs[1]["message"])
        self.assertIn("HTTP 503", msgs[1]["message"])
        self.run_at(T0 + 11 * MIN)
        self.assertEqual(len(self.sent()), 2, "one recovery message only")
        self.assertEqual(self.incidents(), {})

    def test_keyword_mismatch_is_a_failure(self):
        self.install(FAILURES_BEFORE_ALERT="1", KEYWORD="Welcome")
        self.run_at(T0)
        self.assertEqual(self.sent(), [])
        self.site.set("/", 200, "Database connection error")
        self.run_at(T0 + MIN)
        msg = self.sent()[0]["message"]
        self.assertIn('does not contain the text "Welcome"', msg)

    def test_expected_status_range(self):
        self.site.set("/gone", 404)
        self.install(TARGETS=self.site.url + "/gone", FAILURES_BEFORE_ALERT="1", EXPECT_STATUS="200,404")
        self.run_at(T0)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.incidents(), {})

    def test_dns_and_refused_errors_are_readable(self):
        refused = f"http://127.0.0.1:{closed_port()}/health"
        self.install(TARGETS=f"http://does-not-exist.invalid,{refused}", FAILURES_BEFORE_ALERT="1")
        self.run_at(T0)
        msgs = {m["title"]: m["message"] for m in self.sent()}
        self.assertEqual(len(msgs), 2)
        text = "\n".join(msgs.values())
        self.assertIn("Could not find the address of does-not-exist.invalid (DNS lookup failed)", text)
        self.assertIn("refused the connection", text)
        self.assertIn("no response", text)

    def test_multiple_targets_are_independent(self):
        self.site.set("/a", 500)
        self.install(TARGETS=f"{self.site.url}/a,{self.site.url}/b", FAILURES_BEFORE_ALERT="2")
        self.run_at(T0)
        self.site.set("/b", 500)
        self.run_at(T0 + MIN)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("/a", msgs[0]["title"])
        st = self.state()
        self.assertEqual(len(self.incidents()), 1)
        self.assertIn("/a", list(self.incidents())[0])
        self.assertEqual(st[self.site.url + "/b"]["consecutive_failures"], 1)

    def test_query_values_never_leave_the_server(self):
        self.use_fake_ai("ok")
        self.site.set("/s", 500)
        self.install(TARGETS=self.site.url + "/s?key=SECRET-KEY-123", FAILURES_BEFORE_ALERT="1", AI_DIAGNOSIS="on",
                     HISTORY="full")
        self.run_at(T0)
        everything = json.dumps(self.sent()) + read(self.ai_log)
        everything += read(os.path.join(self.pdir, "logs", "run.log"))
        for f in os.listdir(os.path.join(self.pdir, "data")):
            everything += read(os.path.join(self.pdir, "data", f))
        self.assertNotIn("SECRET-KEY-123", everything)
        self.assertIn("key=…", everything)

    def test_failed_delivery_is_retried(self):
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url + "/status/500", NTFY_TOPIC="uptime-test-topic"))
        self.install(FAILURES_BEFORE_ALERT="1")
        self.site.set("/", 503)
        self.run_at(T0, rc=2)
        inc = list(self.incidents().values())
        self.assertEqual((len(inc), inc[0]["announced"]), (1, False))   # pending until a channel accepts it
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="uptime-test-topic"))
        self.run_at(T0 + MIN)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("is down", self.sent()[0]["title"])
        self.assertIn("delivered late", self.sent()[0]["message"])
        self.run_at(T0 + 2 * MIN)
        self.assertEqual(len(self.sent()), 1)

    def test_pause_until(self):
        self.install(FAILURES_BEFORE_ALERT="1")
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace("PAUSED_UNTIL=", "PAUSED_UNTIL=2027-01-16 10:00"))
        self.site.set("/", 503)
        self.run_at(T0)  # T0 is 2027-01-15 08:00 UTC, before the pause ends
        self.assertEqual(self.sent(), [])
        self.assertFalse(os.path.exists(os.path.join(self.pdir, "state.json")))
        self.assertEqual(self.summary()["status"], "unknown")
        self.assertIn("paused until", self.summary()["line"])
        self.run_at(T0 + 30 * 86400)  # after the pause
        self.assertEqual(len(self.sent()), 1)

    def test_bad_config_is_reported(self):
        self.install(EXPECT_STATUS="two hundred")
        self.run_at(T0, rc=1)
        self.assertIn("EXPECT_STATUS", read(os.path.join(self.pdir, "logs", "run.log")))

    # --- summary, held, migration ------------------------------------------------------------------

    def test_summary_line_ok_warn_problem(self):
        self.install(FAILURES_BEFORE_ALERT="2")
        self.run_at(T0)
        sm = self.summary()
        self.assertEqual(sm["status"], "ok")
        self.assertRegex(sm["line"], r"^1 up, slowest \d+ ms$")
        self.site.set("/", 503)
        self.run_at(T0 + MIN)
        self.assertEqual(self.summary()["status"], "warn")
        self.assertEqual(self.summary()["line"], "1 of 1 failing, alert after 2 checks in a row")
        self.run_at(T0 + 2 * MIN)
        sm = self.summary()
        self.assertEqual(sm["status"], "problem")
        self.assertRegex(sm["line"], r"^1 of 1 down: 127\.0\.0\.1:\d+$")
        self.site.set("/", 200, "ok")
        self.run_at(T0 + 3 * MIN)
        self.assertEqual(self.summary()["status"], "ok")

    def test_held_counts_as_delivered(self):
        self.assertTrue(up._delivered("ok"))
        self.assertTrue(up._delivered("held"))
        self.assertFalse(up._delivered("HTTP 500"))
        import aipb.notify as notify
        old = notify.send
        notify.send = lambda *a, **k: {"ntfy": "held", "email": "boom"}
        try:
            res = up.make_sender("https://x")(["ntfy", "email"], "t", "b", "critical", "uptime")
        finally:
            notify.send = old
        self.assertEqual(res, {"ntfy": "ok", "email": "boom"})   # incidents.update sees an accepted message

    def old_state(self, down_since, **extra):
        url = self.site.url + "/"
        t = {"status": "down", "consecutive_failures": 9, "down_since": down_since, "last_alert_at": down_since,
             "last_error": "Answered with HTTP 503 (Service Unavailable); expected 200-399.",
             "last_check_at": down_since + 480, "last_ok_at": down_since - 60, "alert_pending": False}
        t.update(extra)
        write(os.path.join(self.pdir, "state.json"), json.dumps({"version": 1, "targets": {url: t}}))

    def test_migration_open_outage_no_duplicate_down_and_recovery_comes(self):
        self.install(FAILURES_BEFORE_ALERT="1")
        self.old_state(T0)                      # v0.1 state: announced DOWN, outage still running
        self.site.set("/", 503)
        self.run_at(T0 + 10 * MIN)
        self.assertEqual(self.sent(), [], "the user already got the DOWN message from v0.1")
        st = json.loads(read(os.path.join(self.pdir, "state.json")))
        self.assertEqual(st["version"], 2)
        t = list(st["targets"].values())[0]
        self.assertTrue({"status", "last_alert_at", "alert_pending"}.isdisjoint(t))
        inc = list(self.incidents().values())
        self.assertEqual((len(inc), inc[0]["announced"], inc[0]["opened_at"]), (1, True, T0))
        self.run_at(T0 + 11 * MIN)
        self.assertEqual(self.sent(), [], "migration happens once and stays quiet")
        self.site.set("/", 200, "ok")
        self.run_at(T0 + 20 * MIN)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("RESOLVED", msgs[0]["title"])
        self.assertIn("after 20 min", msgs[0]["title"])   # duration counts from the original outage start
        self.assertEqual(self.incidents(), {})

    def test_migration_reminders_continue(self):
        self.install(FAILURES_BEFORE_ALERT="1", REMIND_EVERY_MINUTES="60")
        self.old_state(T0)
        self.site.set("/", 503)
        self.run_at(T0 + 61 * MIN)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("STILL OPEN", self.sent()[0]["title"])

    def test_migration_undelivered_down_is_announced_once(self):
        self.install(FAILURES_BEFORE_ALERT="1")
        self.old_state(T0, alert_pending=True, last_alert_at=None)
        self.site.set("/", 503)
        self.run_at(T0 + 2 * MIN)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("is down", self.sent()[0]["title"])
        self.run_at(T0 + 3 * MIN)
        self.assertEqual(len(self.sent()), 1)

    def test_migration_old_outage_that_ended_while_upgrading(self):
        self.install(FAILURES_BEFORE_ALERT="1")
        self.old_state(T0)
        self.run_at(T0 + 10 * MIN)              # the site is up again at the first v0.2 run
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("RESOLVED", msgs[0]["title"])

    # --- history -------------------------------------------------------------------------------

    def test_history_none_writes_nothing(self):
        self.install()
        self.run_at(T0)
        self.assertEqual(os.listdir(os.path.join(self.pdir, "data")), [])

    def test_history_summary_writes_jsonl(self):
        self.install(HISTORY="summary", TARGETS=f"{self.site.url}/a,{self.site.url}/b")
        self.site.set("/b", 500)
        self.run_at(T0)
        self.run_at(T0 + MIN)
        files = os.listdir(os.path.join(self.pdir, "data"))
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^\d{4}-\d\d-\d\d\.jsonl$")
        rows = [json.loads(l) for l in read(os.path.join(self.pdir, "data", files[0])).splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["ok"] for r in rows}, {True, False})
        self.assertEqual(set(rows[0]), {"at", "target", "ok", "status", "ms"})
        self.assertEqual(rows[1]["status"], 500)

    # --- AI diagnosis ----------------------------------------------------------------------------

    def test_ai_missing_alert_still_sent(self):
        ai_path = os.path.join(self.s.root, "core", "lib", "aipb", "ai.py")
        if os.path.exists(ai_path):
            os.unlink(ai_path)
        self.install(FAILURES_BEFORE_ALERT="1", AI_DIAGNOSIS="on")
        self.site.set("/", 503)
        self.run_at(T0)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("AI diagnosis", msgs[0]["message"])

    def test_ai_diagnosis_added_once_on_down_alert(self):
        self.use_fake_ai("ok")
        self.install(FAILURES_BEFORE_ALERT="1", REMIND_EVERY_MINUTES="1", AI_DIAGNOSIS="on")
        self.site.set("/", 503)
        self.run_at(T0)
        self.run_at(T0 + MIN)  # reminder: no AI call
        self.site.set("/", 200)
        self.run_at(T0 + 2 * MIN)  # recovery: no AI call
        msgs = self.sent()
        self.assertEqual(len(msgs), 3)
        self.assertIn("AI diagnosis (unverified):\nMost likely the web app process stopped", msgs[0]["message"])
        self.assertNotIn("AI diagnosis", msgs[1]["message"] + msgs[2]["message"])
        calls = [json.loads(l) for l in read(self.ai_log).splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["source"], "uptime")
        self.assertIn("HTTP 503", calls[0]["prompt"])

    def test_ai_failure_or_hang_does_not_block_alert(self):
        self.use_fake_ai("fail")
        self.install(FAILURES_BEFORE_ALERT="1", AI_DIAGNOSIS="on")
        self.site.set("/", 503)
        self.run_at(T0)
        self.assertNotIn("AI diagnosis", self.sent()[0]["message"])

        self.s.env["FAKE_AI_MODE"] = "hang"
        self.site.set("/", 200)
        self.run_at(T0 + MIN)
        self.site.set("/", 503)
        t = time.monotonic()
        self.run_at(T0 + 2 * MIN, env={"UPTIME_AI_MAX_WAIT": "1"})
        self.assertLess(time.monotonic() - t, 15)
        self.assertEqual(len(self.sent()), 3)
        self.assertIn("is down", self.sent()[2]["title"])
        self.assertNotIn("AI diagnosis", self.sent()[2]["message"])

    def test_ai_off_never_calls_ai(self):
        self.use_fake_ai("ok")
        self.install(FAILURES_BEFORE_ALERT="1")
        self.site.set("/", 503)
        self.run_at(T0)
        self.assertEqual(len(self.sent()), 1)
        self.assertFalse(os.path.exists(self.ai_log))


class UptimeCleanUninstall(unittest.TestCase):
    def test_install_run_uninstall_leaves_no_trace(self):
        s = Sandbox()
        http, site = MockHTTP(), Target()
        try:
            before = s.snapshot()
            s.aipb("init", "--scope", "user")
            s.aipb("channel", "add", "ntfy", "--answers", s.answers(NTFY_SERVER=http.url, NTFY_TOPIC="clean-topic"))
            s.aipb("install", UPTIME, "--answers",
                   s.answers(TARGETS=site.url, CHANNELS="ntfy", HISTORY="summary", AI_DIAGNOSIS="off",
                             FAILURES_BEFORE_ALERT="1"))
            self.assertIn("* * * * * ", s.crontab())
            self.assertIn("# ai-playbook:uptime", s.crontab())
            site.set("/", 500)
            s.aipb("run", "uptime")
            self.assertTrue(os.listdir(os.path.join(s.root, "playbooks", "uptime", "data")))
            self.assertEqual(s.aipb("doctor").returncode, 0)
            s.aipb("uninstall", "--all", "--data", "delete")
            after = s.snapshot()
            self.assertEqual(after, before)
            s.aipb("doctor", "--verify-clean")
        finally:
            http.close()
            site.close()
            s.cleanup()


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
