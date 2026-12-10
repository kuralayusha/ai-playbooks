"""C8 event store: what is recorded, masking, mail-content rule, attachments, rollup, size cap, clean uninstall."""
import datetime
import json
import os
import stat
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from mocks import MockHTTP  # noqa: E402
from test_core import HELLO, Sandbox, read, write  # noqa: E402
from aipb import ai, events, incidents, notify  # noqa: E402
from aipb.layout import Layout  # noqa: E402

FAKE = os.path.join(HERE, "helpers", "fake_claude")


class Inproc:
    """Run core code in this process against a sandbox root (a context manager)."""

    def __init__(self, s, when=None, **env):
        self.s, self.when, self.env = s, when, env

    def __enter__(self):
        self.saved = dict(os.environ)
        os.environ.update(AIPB_ROOT=self.s.root, AIPB_TEST="1", HOME=self.s.home,
                          AIPB_TELEGRAM_API=self.s.env.get("AIPB_TELEGRAM_API", ""), AIPB_CRONTAB=self.s.env.get("AIPB_CRONTAB", ""),
                          FAKE_CRONTAB_FILE=self.s.cronfile, **self.env)
        if self.when is not None:
            os.environ["AIPB_NOW"] = str(self.when)
        return Layout(self.s.root)

    def __exit__(self, *a):
        os.environ.clear()
        os.environ.update(self.saved)


def set_core(s, **kv):
    path = os.path.join(s.root, "config", "core.env")
    lines = [l for l in read(path).splitlines() if l.split("=")[0] not in kv]
    write(path, "\n".join(lines + [f"{k}={v}" for k, v in kv.items()]) + "\n")


def epoch(y, mo, d, h=12):
    return datetime.datetime(y, mo, d, h, tzinfo=datetime.timezone.utc).timestamp()


class EventsBase(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        self.edir = os.path.join(self.s.root, "events")

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def list(self, *args):
        return json.loads(self.s.aipb("events", "list", "--json", *args).stdout)

    def notify(self, title="t", severity="info", body="", **kw):
        return self.s.aipb("notify", "--channels", "telegram", "--title", title, "--severity", severity,
                           "--body", body, **kw)


class RecordTests(EventsBase):
    def test_notification_is_recorded_with_modes(self):
        self.notify("Site down", "critical", "details here")
        rows = self.list("--kind", "notification")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["source"], r["channel"], r["severity"], r["result"], r["title"], r["body"]),
                         ("cli", "telegram", "critical", "ok", "Site down", "details here"))
        self.assertEqual(stat.S_IMODE(os.stat(self.edir).st_mode), 0o700)
        for f in os.listdir(self.edir):
            if f.endswith(".jsonl"):
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.edir, f)).st_mode), 0o600)

    def test_held_result(self):
        set_core(self.s, QUIET_START="00:00", QUIET_END="23:59", TIMEZONE="UTC")
        self.notify("quiet one", "info")
        held = self.list("--result", "held")
        self.assertEqual([r["title"] for r in held], ["quiet one"])

    def test_secrets_are_masked(self):
        self.notify("token is good-token ok", "info", "password=hunter22 and good-token")
        r = self.list("--kind", "notification")[0]
        self.assertNotIn("good-token", json.dumps(r))
        self.assertNotIn("hunter22", json.dumps(r))

    def test_switches(self):
        set_core(self.s, LOG_NOTIFICATIONS="off")
        self.notify("nothing")
        self.assertEqual(self.list(), [])
        set_core(self.s, LOG_NOTIFICATIONS="on", LOG_NOTIFICATION_BODIES="off")
        self.notify("title only", body="secret-ish body")
        r = self.list()[0]
        self.assertEqual(r["title"], "title only")
        self.assertNotIn("body", r)

    def test_mail_playbooks_store_titles_only_unless_allowed(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            for src in ("inbox-digest", "uptime"):
                events.notification("telegram", "ok", src, "info", "Subject line", "MAIL BODY TEXT", L=L)
            rows = {r["source"]: r for r in events.query(L, kind="notification")}
            self.assertNotIn("body", rows["inbox-digest"])
            self.assertEqual(rows["inbox-digest"]["title"], "Subject line")
            self.assertEqual(rows["uptime"]["body"], "MAIL BODY TEXT")
            set_core(self.s, LOG_BODIES_FOLLOW_UP="on")
            events.notification("telegram", "ok", "inbox-digest", "info", "t2", "BODY2", L=L)
            events.notification("telegram", "ok", "follow-up", "info", "t3", "BODY3", L=L)
            got = {r["title"]: r for r in events.query(L, kind="notification")}
            self.assertNotIn("body", got["t2"])
            self.assertEqual(got["t3"]["body"], "BODY3")
            set_core(self.s, LOG_BODIES_INBOX_DIGEST="on")
            events.notification("telegram", "ok", "inbox-digest", "info", "t4", "BODY4", L=L)
            self.assertEqual(events.query(L, source="inbox-digest", limit=1)[0]["body"], "BODY4")

    def test_attachments_keep_only_metadata(self):
        d = os.path.join(self.s.dir, "att.pdf")
        write(d, "SECRET FILE CONTENT")
        meta = events.attachment_meta([{"name": "/x/y/report.pdf", "type": "application/pdf; charset=x", "size": 12,
                                        "data": "BASE64", "body": "content"}, d, {"filename": "a.png"}])
        self.assertEqual(meta[0], {"name": "report.pdf", "type": "application/pdf", "size": 12})
        self.assertEqual(meta[1]["name"], "att.pdf")
        self.assertEqual(meta[1]["size"], len("SECRET FILE CONTENT"))
        self.assertEqual(meta[2]["type"], "image/png")
        with Inproc(self.s):
            L = Layout(self.s.root)
            events.notification("telegram", "ok", "inbox-digest", "info", "mail", "b", L=L,
                                attachments=[{"name": "f.pdf", "size": 5, "content": "LEAK", "data": "LEAK"}, d])
            raw = ""
            for f in os.listdir(self.edir):
                if f.endswith(".jsonl"):
                    raw += read(os.path.join(self.edir, f))
        self.assertNotIn("LEAK", raw)
        self.assertNotIn("SECRET FILE CONTENT", raw)
        self.assertIn("f.pdf", raw)

    def test_record_never_raises(self):
        self.assertFalse(events.record("notification", "x", L=Layout(os.devnull + "/root"), title="t"))
        self.assertFalse(events.record("bogus", "x", L=Layout(self.s.root)))

    def test_long_values_are_capped(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            events.notification("telegram", "ok", "uptime", "info", "T" * 5000, "B" * 50000, L=L)
            r = events.query(L)[0]
            self.assertLessEqual(len(r["title"]), events.TITLE_MAX)
            self.assertLessEqual(len(r["body"]), events.BODY_MAX)


class RunAiIncidentTests(EventsBase):
    def setUp(self):
        super().setUp()
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi"))

    def test_run_events(self):
        self.s.aipb("run", "hello")
        self.s.aipb("run", "hello", env={"HELLO_EXIT": "3"}, check=False)
        runs = self.list("--kind", "run", "--source", "hello")
        self.assertEqual([r["status"] for r in runs], ["failed", "ok"])
        self.assertEqual(runs[0]["rc"], 3)
        self.assertGreaterEqual(runs[0]["duration"], 0)
        texts = self.list("--kind", "text", "--source", "hello")
        self.assertIn("said hi", texts[1]["text"])

    def test_mail_playbook_run_output_not_stored(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            self.assertFalse(events.record("text", "inbox-digest", L, text="mail content"))
            self.assertTrue(events.record("text", "uptime", L, text="fine"))

    def test_ai_call_event_without_prompt_or_answer(self):
        with Inproc(self.s, AIPB_AI_CMD=FAKE, FAKE_CLAUDE_ANSWER="the answer text"):
            r = ai.ask("PROMPT-SENTINEL please", source="t-ai")
            self.assertTrue(r.ok)
            L = Layout(self.s.root)
            rec = events.query(L, kind="ai")[0]
        self.assertEqual((rec["source"], rec["ok"]), ("t-ai", True))
        raw = json.dumps(rec)
        self.assertNotIn("PROMPT-SENTINEL", raw)
        self.assertNotIn("the answer text", raw)

    def test_claude_limit_is_logged_as_limit(self):
        with Inproc(self.s, AIPB_AI_CMD=FAKE, FAKE_CLAUDE_MODE="limit"):
            r = ai.ask("x", source="lim")
            self.assertFalse(r.ok)
            L = Layout(self.s.root)
            rec = events.query(L, kind="ai")[0]
        self.assertEqual(rec["reason"], ai.LIMIT_LOG_REASON)
        self.assertIn("reason=claude usage limit", read(os.path.join(self.s.root, "logs", "ai.log")))

    def test_incident_events(self):
        sf = os.path.join(self.s.root, "playbooks", "hello", "incidents.json")
        sent = lambda *a, **k: {"telegram": "ok"}  # noqa: E731
        with Inproc(self.s):
            L = Layout(self.s.root)
            incidents.update("k", False, title="Disk full", severity="critical", channels=["telegram"],
                             source="hello", state_file=sf, send=sent, now=1000)
            incidents.update("k", True, title="Disk full", channels=["telegram"], source="hello", state_file=sf,
                             send=sent, now=1600)
            rows = events.query(L, kind="incident")
        self.assertEqual([(r["action"], r["title"]) for r in reversed(rows)],
                         [("opened", "Disk full"), ("resolved", "Disk full")])
        self.assertEqual(rows[0]["duration"], 600)

    def test_uninstall_all_leaves_nothing(self):
        # events written by notify, run and ai are inside the root: the clean-uninstall promise still holds.
        self.s.cleanup()
        self.s = Sandbox()
        before = self.s.snapshot()
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi"))
        self.s.aipb("run", "hello")
        self.notify("x")
        self.assertTrue(os.listdir(os.path.join(self.s.root, "events")))
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")
        self.assertEqual(self.s.snapshot(), before)


class RollupTests(EventsBase):
    def day(self, L, y, mo, d, n_ok=3, n_fail=1):
        """Write one day of mixed events with the test clock."""
        os.environ["AIPB_NOW"] = str(epoch(y, mo, d))
        for i in range(n_ok):
            events.record("run", "uptime", L, status="ok", rc=0, duration=1 + i)
            events.notification("telegram", "ok", "uptime", "warning", f"t{i}", "body-to-drop", L=L)
        for _ in range(n_fail):
            events.record("run", "uptime", L, status="failed", rc=2, duration=10, summary="db timeout")
            events.notification("telegram", "boom: telegram down", "uptime", "critical", "bad", L=L)
        events.record("incident", "uptime", L, action="opened", title="Site down", severity="critical")
        events.record("incident", "uptime", L, action="resolved", title="Site down", severity="critical", duration=120)
        events.record("ai", "uptime", L, ok=False, duration=2.0, reason="timeout")
        events.record("text", "uptime", L, text="raw log line to drop")

    def test_rollup_summarizes_and_deletes_detail(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            self.day(L, 2026, 10, 1)
            self.day(L, 2026, 12, 8)
            os.environ["AIPB_NOW"] = str(epoch(2026, 12, 9))
            notes = events.gc(L)
            self.assertTrue(notes)
            names = os.listdir(self.edir)
            self.assertNotIn("2026-10-01.jsonl", names)
            self.assertIn("2026-12-08.jsonl", names)
            with open(os.path.join(self.edir, "rollups", "2026-10.json")) as f:
                roll = json.load(f)
            s = roll["days"]["2026-10-01"]
            self.assertEqual(s["notifications"]["total"], 4)
            self.assertEqual(s["notifications"]["by_result"], {"failed": 1, "ok": 3})
            self.assertEqual(s["runs"], {"total": 4, "failed": 1, "by_source": {"uptime": {"total": 4, "failed": 1}},
                                         "p50_s": 2, "p95_s": 10})
            self.assertEqual((s["incidents"]["opened"], s["incidents"]["resolved"]), (1, 1))
            self.assertEqual(s["ai"], {"calls": 1, "ok": 0, "failed": 1, "duration_s": 2.0})
            self.assertEqual(s["text_lines"], 1)
            self.assertEqual({e["text"] for e in s["top_errors"]}, {"boom: telegram down", "db timeout", "ai: timeout"})
            blob = json.dumps(roll)
            self.assertNotIn("body-to-drop", blob)
            self.assertNotIn("raw log line", blob)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.edir, "rollups", "2026-10.json")).st_mode), 0o600)
            self.assertEqual(events.gc(L), [])  # idempotent
            self.assertEqual(len(events.rollups(L)), 1)

    def test_old_rollup_months_shrink_to_totals(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            self.day(L, 2024, 5, 1)
            os.environ["AIPB_NOW"] = str(epoch(2026, 12, 9))
            notes = events.gc(L)
            self.assertEqual(len(notes), 2)  # rolled into a month file, and that month is past 24 months
            m = events.rollups(L)[0]
            self.assertEqual(m["totals"]["runs"], 4)
            self.assertEqual(m["totals"]["runs_failed"], 1)
            self.assertEqual(m["days"], {})

    def test_size_cap_summarizes_oldest_first(self):
        set_core(self.s, EVENTS_MAX_MB="1")
        os.makedirs(self.edir, exist_ok=True)
        filler = "x" * 7000
        for d in ("2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"):
            lines = [json.dumps({"ts": f"{d}T10:00:00+00:00", "kind": "notification", "source": "s", "result": "ok",
                                 "title": "t", "body": filler}) for _ in range(40)]
            write(os.path.join(self.edir, f"{d}.jsonl"), "\n".join(lines) + "\n")
        with Inproc(self.s):
            L = Layout(self.s.root)
            os.environ["AIPB_NOW"] = str(epoch(2026, 12, 9))
            before = events.usage_bytes(L)
            self.assertGreater(before, 1024 * 1024)
            notes = events.gc(L)
            self.assertTrue(any("1 MB" in n for n in notes))
            self.assertLessEqual(events.usage_bytes(L), 1024 * 1024)
            names = sorted(os.listdir(self.edir))
            self.assertNotIn("2026-12-05.jsonl", names)
            self.assertIn("2026-12-08.jsonl", names)
            self.assertEqual(events.rollups(L)[0]["days"]["2026-12-05"]["notifications"]["total"], 40)

    def test_gc_command_runs_rollup_and_is_quiet_without_events(self):
        out = self.s.aipb("gc").stdout
        self.assertNotIn("Event history", out)


class QueryTests(EventsBase):
    def test_filters_limit_since(self):
        with Inproc(self.s):
            L = Layout(self.s.root)
            os.environ["AIPB_NOW"] = str(epoch(2026, 12, 1))
            events.notification("telegram", "ok", "a", "info", "old", L=L)
            os.environ["AIPB_NOW"] = str(epoch(2026, 12, 9))
            events.notification("telegram", "ok", "a", "info", "new1", L=L)
            events.notification("ntfy", "boom", "b", "critical", "new2", L=L)
            now = epoch(2026, 12, 9) + 60
            os.environ["AIPB_NOW"] = str(now)
            q = lambda **k: [r["title"] for r in events.query(L, **k)]  # noqa: E731
            self.assertEqual(q(), ["new2", "new1", "old"])
            self.assertEqual(q(since="2d"), ["new2", "new1"])
            self.assertEqual(q(source="b"), ["new2"])
            self.assertEqual(q(channel="telegram", since="2026-12-02"), ["new1"])
            self.assertEqual(q(result="failed"), ["new2"])
            self.assertEqual(q(severity="critical"), ["new2"])
            self.assertEqual(q(limit=1), ["new2"])
            self.assertEqual(q(limit=1, offset=1), ["new1"])
            self.assertEqual(events.stats(L, 24)["notifications"]["total"], 2)

    def test_cli_text_output_and_stats(self):
        self.notify("Hello there", "warning")
        out = self.s.aipb("events").stdout
        self.assertIn("notification cli warning telegram ok", out)
        self.assertEqual(json.loads(self.s.aipb("events", "stats").stdout)["notifications"]["total"], 1)
        self.assertIn("No events", self.s.aipb("events", "--source", "nobody").stdout)
        self.assertNotEqual(self.s.aipb("events", "--since", "garbage", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
