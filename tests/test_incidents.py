"""Incident lifecycle (core/lib/aipb/incidents.py): one open message, growing reminders, resolve with duration,
delivery retry, never raises. Unit tests use a fake sender; one sandbox test goes through the real notify path."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))
sys.dont_write_bytecode = True

from aipb import incidents  # noqa: E402
from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox  # noqa: E402

T0 = 1_800_000_000
MIN = 60


class Sender:
    def __init__(self):
        self.sent = []
        self.accept = True

    def __call__(self, channels, title, body, severity, source):
        self.sent.append({"channels": list(channels), "title": title, "body": body, "severity": severity,
                          "source": source})
        return {c: "ok" if self.accept else "boom" for c in channels}


class IncidentUnit(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="inc-test-")
        self.path = os.path.join(self.dir, "incidents.json")
        self.tx = Sender()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def up(self, ok, t, key="disk:/", **kw):
        kw.setdefault("title", "Disk / is 96% full")
        kw.setdefault("detail", "96% used")
        kw.setdefault("channels", ["ntfy"])
        return incidents.update(key, ok, now=T0 + t * MIN, state_file=self.path, send=self.tx, **kw)

    def test_healthy_is_silent_and_writes_nothing(self):
        self.assertEqual(self.up(True, 0).kind, "none")
        self.assertEqual(self.tx.sent, [])
        self.assertFalse(os.path.exists(self.path))

    def test_one_message_on_open_then_reminders_grow(self):
        a = self.up(False, 0, severity="critical")
        self.assertEqual((a.kind, a.delivered), ("opened", True))
        self.assertEqual(len(self.tx.sent), 1)
        self.assertEqual(self.tx.sent[0]["severity"], "critical")
        self.assertIn("Disk / is 96% full", self.tx.sent[0]["title"])
        # nothing more for 29 minutes, however often we are called
        for t in range(1, 30):
            self.assertEqual(self.up(False, t).kind, "ongoing")
        self.assertEqual(len(self.tx.sent), 1)
        # reminder 1 at 30 min, then 120 min after that, then 360, then 1440, then 1440 again
        expected = [30, 150, 510, 1950, 3390]
        got = []
        for t in range(30, 3500, 5):
            if self.up(False, t).kind == "reminder":
                got.append(t)
        self.assertEqual(got, expected)
        rem = [m for m in self.tx.sent if m["title"].startswith("STILL OPEN")]
        self.assertEqual(len(rem), 5)
        self.assertTrue(all(m["severity"] == "warning" for m in rem))
        self.assertIn("(30 min)", rem[0]["title"])

    def test_resolved_message_has_duration_and_state_is_cleared(self):
        self.up(False, 0)
        a = self.up(True, 95, resolved_detail="Now 71% used")
        self.assertEqual((a.kind, a.delivered), ("resolved", True))
        self.assertAlmostEqual(a.duration, 95 * 60)
        m = self.tx.sent[-1]
        self.assertEqual(m["severity"], "resolved")
        self.assertIn("RESOLVED: Disk / is 96% full (after 1 h 35 min)", m["title"])
        self.assertIn("Now 71% used", m["body"])
        self.assertFalse(incidents.is_open("disk:/", state_file=self.path))
        self.assertEqual(self.up(True, 96).kind, "none")
        self.assertEqual(len(self.tx.sent), 2)

    def test_reopen_after_resolve_is_a_new_incident(self):
        self.up(False, 0)
        self.up(True, 5)
        self.assertEqual(self.up(False, 10).kind, "opened")
        self.assertEqual(len(self.tx.sent), 3)

    def test_open_stays_pending_until_a_channel_accepts(self):
        self.tx.accept = False
        a = self.up(False, 0)
        self.assertEqual((a.kind, a.delivered), ("open_pending", False))
        self.assertEqual(self.up(False, 5).kind, "open_pending")
        self.assertEqual(len(self.tx.sent), 2, "retried on every call")
        self.tx.accept = True
        a = self.up(False, 10)
        self.assertEqual(a.kind, "open_retry")
        self.assertIn("delivered late", self.tx.sent[-1]["body"])
        n = len(self.tx.sent)
        self.assertEqual(self.up(False, 11).kind, "ongoing")
        self.assertEqual(len(self.tx.sent), n)
        # reminders count from the moment it was really delivered
        self.assertEqual(self.up(False, 39).kind, "ongoing")
        self.assertEqual(self.up(False, 40).kind, "reminder")

    def test_one_of_several_channels_is_enough(self):
        def send(channels, *a):
            return {"telegram": "bad token", "email": "ok"}
        a = incidents.update("k", False, title="T", channels="telegram,email", now=T0, state_file=self.path,
                             send=send)
        self.assertEqual((a.kind, a.delivered), ("opened", True))

    def test_resolve_stays_pending_until_delivered(self):
        self.up(False, 0)
        self.tx.accept = False
        a = self.up(True, 10)
        self.assertEqual((a.kind, a.delivered), ("resolve_retry", False))
        self.assertTrue(incidents.is_open("disk:/", state_file=self.path))
        self.tx.accept = True
        a = self.up(True, 15)
        self.assertEqual(a.kind, "resolved")
        self.assertAlmostEqual(a.duration, 10 * MIN, msg="duration ends when it first cleared, not at retry")
        self.assertFalse(incidents.is_open("disk:/", state_file=self.path))

    def test_failure_returning_during_pending_resolve_reopens_quietly(self):
        self.up(False, 0)
        self.tx.accept = False
        self.up(True, 10)
        self.tx.accept = True
        n = len(self.tx.sent)
        self.assertEqual(self.up(False, 11).kind, "ongoing")
        self.assertEqual(len(self.tx.sent), n)
        self.assertEqual(incidents.get("disk:/", state_file=self.path)["status"], "open")

    def test_clearing_before_the_user_was_ever_told_is_dropped(self):
        self.tx.accept = False
        self.up(False, 0)
        self.tx.accept = True
        a = self.up(True, 5)
        self.assertEqual(a.kind, "cancelled")
        self.assertEqual([m for m in self.tx.sent if m["severity"] == "resolved"], [])
        self.assertFalse(incidents.is_open("disk:/", state_file=self.path))

    def test_escalation_sends_one_message(self):
        self.up(False, 0, severity="warning")
        self.assertEqual(self.up(False, 5, severity="warning").kind, "ongoing")
        a = self.up(False, 10, severity="critical", title="Disk / is 98% full")
        self.assertEqual(a.kind, "escalated")
        self.assertEqual(self.tx.sent[-1]["severity"], "critical")
        self.assertEqual(self.up(False, 11, severity="critical").kind, "ongoing")
        self.assertEqual(self.up(False, 12, severity="warning").kind, "ongoing", "lower severity: no message")

    def test_detail_callable_runs_only_when_a_message_is_sent(self):
        calls = []

        def detail(kind):
            calls.append(kind)
            return f"extra for {kind}"
        self.up(False, 0, detail=detail)
        for t in range(1, 30):
            self.up(False, t, detail=detail)
        self.up(False, 30, detail=detail)
        self.up(True, 31, detail=detail)
        self.assertEqual(calls, ["open", "reminder", "resolved"])
        self.assertIn("extra for open", self.tx.sent[0]["body"])

    def test_keys_are_independent_and_state_is_one_file(self):
        self.up(False, 0, key="a")
        self.up(False, 0, key="b")
        self.up(True, 5, key="a")
        self.assertEqual(incidents.open_keys(state_file=self.path), ["b"])
        data = json.load(open(self.path))
        self.assertEqual(list(data["incidents"]), ["b"])
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith(".tmp")], [])

    def test_custom_and_disabled_reminders(self):
        self.up(False, 0, remind_after_minutes=(10,))
        got = [t for t in range(1, 50) if self.up(False, t, remind_after_minutes=(10,)).kind == "reminder"]
        self.assertEqual(got, [10, 20, 30, 40])
        self.tx.sent.clear()
        self.up(False, 0, key="q", remind_after_minutes=())
        self.assertEqual(self.up(False, 5000, key="q", remind_after_minutes=()).kind, "ongoing")
        self.assertEqual(len(self.tx.sent), 1)

    def test_state_location_from_aipb_state_env(self):
        old = os.environ.get("AIPB_STATE")
        os.environ["AIPB_STATE"] = os.path.join(self.dir, "state.json")
        try:
            incidents.update("k", False, title="T", channels=["x"], now=T0, send=self.tx)
        finally:
            if old is None:
                del os.environ["AIPB_STATE"]
            else:
                os.environ["AIPB_STATE"] = old
        self.assertTrue(os.path.exists(os.path.join(self.dir, "incidents.json")))

    def test_never_raises(self):
        # no state location at all
        old = os.environ.pop("AIPB_STATE", None)
        try:
            a = incidents.update("k", False, title="T", channels=["x"], send=self.tx)
        finally:
            if old is not None:
                os.environ["AIPB_STATE"] = old
        self.assertEqual(a.kind, "error")
        # sender explodes
        def boom(*a):
            raise RuntimeError("kaboom")
        a = incidents.update("k", False, title="T", channels=["x"], now=T0, state_file=self.path, send=boom)
        self.assertEqual((a.kind, a.delivered), ("open_pending", False))
        # unwritable state folder, no channels, corrupt state, garbage detail
        self.assertEqual(incidents.update("new", False, title="T", channels=[], state_file=self.path).kind, "error")
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.up(False, 0, key="z").kind, "opened")
        self.assertEqual(incidents.update("k", False, title="T", channels=["x"], now="soon",
                                          state_file=self.path, send=self.tx).kind, "error")
        a = incidents.update("k", False, title="T", channels=["x"], now=T0,
                             state_file="/proc/definitely/not/writable/i.json", send=self.tx)
        self.assertEqual(a.kind, "error")
        self.assertEqual(incidents.is_open("k", state_file="/nonexistent/x.json"), False)


class IncidentSandbox(unittest.TestCase):
    """Through the real notify path: a playbook-like script calls update() and an ntfy mock receives it."""

    SCRIPT = (
        "import sys, os\n"
        "from aipb import incidents\n"
        "ok = sys.argv[1] == 'ok'\n"
        "a = incidents.update('svc:nginx', ok, title='nginx is not running', detail='inactive (dead)',\n"
        "                     channels=['ntfy'], source='demo', now=float(sys.argv[2]))\n"
        "print(a.kind, a.delivered)\n"
    )

    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="inc-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "demo")
        os.makedirs(self.pdir)

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def call(self, what, t):
        env = dict(self.s.env, PYTHONPATH=os.path.join(self.s.root, "core", "lib"),
                   AIPB_STATE=os.path.join(self.pdir, "state.json"))
        r = subprocess.run([sys.executable, "-c", self.SCRIPT, what, str(T0 + t * MIN)], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def sent(self):
        return [r["json"] for r in self.http.requests if r["path"] == "/"]

    def test_open_remind_resolve_through_ntfy_and_state_stays_in_playbook_dir(self):
        self.assertEqual(self.call("bad", 0), "opened True")
        self.assertEqual(self.call("bad", 10), "ongoing None")
        self.assertEqual(self.call("bad", 30), "reminder True")
        self.assertEqual(self.call("ok", 45), "resolved True")
        msgs = self.sent()
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[0]["priority"], 5)
        self.assertIn("STILL OPEN", msgs[1]["title"])
        self.assertIn("RESOLVED", msgs[2]["title"])
        self.assertIn("45 min", msgs[2]["title"])
        self.assertEqual(os.listdir(self.pdir), ["incidents.json"])
        self.assertEqual(json.load(open(os.path.join(self.pdir, "incidents.json")))["incidents"], {})

    def test_broken_channel_keeps_open_pending_then_delivers(self):
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url + "/status/500", NTFY_TOPIC="inc-topic"))
        self.assertEqual(self.call("bad", 0), "open_pending False")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="inc-topic"))
        self.assertEqual(self.call("bad", 5), "open_retry True")
        self.assertEqual(self.call("bad", 6), "ongoing None")


if __name__ == "__main__":
    unittest.main()
