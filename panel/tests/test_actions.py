"""Stage 3 (Kumanda): the named write actions of the panel, in process.

Covers: the allowlist and its parameters, CSRF / Origin / sign-in on every write, the password again for critical actions,
the journal and audit record of every action, undo data, secrets being write-only, and "no shell"."""
import ast
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PANEL, PanelEnv, SECRET_SETTING, SECRET_TOKEN  # noqa: E402

NEW_SECRET = "brand-new-secret-4711"
NEW_BOT = "999:NEWBOTTOKEN-abcdef"


class ActionBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        cls.env.start()
        cls.auth = cls.env.login()
        cls.pw = cls.auth["password"]

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def act(self, name, params=None, password=None, auth=None, **kw):
        body = {"params": params or {}}
        if password is not None:
            body["password"] = password
        st, h, b = self.env.post("/api/actions/" + name, body, auth or self.auth, **kw)
        try:
            return st, json.loads(b)
        except ValueError:
            return st, b

    def get(self, path):
        return self.env.jget(path, cookie=self.auth["cookie"])

    def journal(self):
        path = os.path.join(self.env.root, "journal", "core-panel.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f if x.strip()]

    def audit(self, **match):
        st, d = self.get("/api/audit?limit=100")
        self.assertEqual(st, 200)
        return [e for e in d["entries"] if all(e.get(k) == v for k, v in match.items())]

    def registry(self):
        with open(os.path.join(self.env.root, "registry.json")) as f:
            return json.load(f)["playbooks"]["hello"]


class GateTests(ActionBase):
    """Row 3 and 7 of the threat model for the write side."""

    def test_signed_out_csrf_and_origin(self):
        env = self.env
        st, h, b = env.req("POST", "/api/actions/playbook.pause", body={"params": {"id": "hello"}})
        self.assertEqual(st, 401)
        st, h, b = env.req("POST", "/api/actions/playbook.pause", body={"params": {"id": "hello"}}, cookie=self.auth["cookie"])
        self.assertEqual((st, json.loads(b)["error"]), (403, "csrf"))
        st, h, b = env.req("POST", "/api/actions/playbook.pause", body={"params": {"id": "hello"}}, cookie=self.auth["cookie"],
                           headers={"X-CSRF-Token": "0" * 64})
        self.assertEqual(st, 403)
        for origin in ("http://evil.example", "null", "http://127.0.0.1:1"):
            st, h, b = env.req("POST", "/api/actions/playbook.pause", body={"params": {"id": "hello"}}, cookie=self.auth["cookie"],
                               headers={"X-CSRF-Token": self.auth["csrf"], "Origin": origin})
            self.assertEqual((st, json.loads(b)["error"]), (403, "origin_not_allowed"), origin)
        self.assertNotIn("paused", self.registry())
        st, h, b = env.req("GET", "/api/actions/playbook.pause", cookie=self.auth["cookie"])
        self.assertEqual(st, 404)  # reads and writes never share a route

    def test_unknown_action_rejected_and_audited(self):
        for name in ("shell.run", "playbook.uninstall", "install.form", "panel.expose", "playbook.pause.x", "..", "PLAYBOOK.PAUSE"):
            st, d = self.act(name, {"id": "hello"})
            self.assertIn(st, (404,), name)
        st, d = self.act("shell.run", {"cmd": "id"})
        self.assertEqual((st, d["error"]), (404, "unknown_action"))
        self.assertTrue(self.audit(action="shell.run", ok=False))
        self.assertFalse(any(s["op"] == "action" and s.get("action") == "shell.run" for s in self.journal()))

    def test_parameters_are_fixed(self):
        bad = [
            ("playbook.pause", {}), ("playbook.pause", {"id": "hello", "cmd": "id"}), ("playbook.pause", {"id": "../etc"}),
            ("playbook.pause", {"id": "Hello"}), ("playbook.pause", {"id": ["hello"]}), ("playbook.pause", {"id": "x;id"}),
            ("schedule.set", {"id": "hello"}), ("schedule.set", {"id": "hello", "cron": "* * * * *", "reset": True}),
            ("schedule.set", {"id": "hello", "cron": 5}), ("route.set", {"id": "hello", "mode": "sideways"}),
            ("route.set", {"id": "hello", "mode": "on", "channels": "telegram"}),
            ("route.set", {"id": "hello", "mode": "on", "channels": ["a"] * 11}),
            ("settings.set", {"id": "hello", "values": {}}), ("settings.set", {"id": "hello", "values": {"lower": "x"}}),
            ("settings.set", {"id": "hello", "values": {"GREETING": 5}}), ("channel.test", {"id": "tele gram"}),
        ]
        for name, params in bad:
            st, d = self.act(name, params)
            self.assertEqual((st, d.get("error")), (400, "bad_params"), (name, params))
        for body in ([], {"params": [], "x": 1}, {"params": {"id": "hello"}, "extra": 1}, {"id": "hello"}):
            st, h, b = self.env.post("/api/actions/playbook.pause", body, self.auth)
            self.assertEqual(st, 400, body)
        st, h, b = self.env.req("POST", "/api/actions/playbook.pause", raw="not json", cookie=self.auth["cookie"],
                                headers={"X-CSRF-Token": self.auth["csrf"], "Content-Type": "application/json"})
        self.assertEqual(st, 400)
        self.assertNotIn("paused", self.registry())

    def test_wrong_target_is_refused(self):
        for name, params in (("playbook.pause", {"id": "nothere"}), ("schedule.set", {"id": "nothere", "reset": True}),
                             ("route.set", {"id": "nothere", "mode": "off"}), ("settings.set", {"id": "nothere", "values": {"A": "b"}}),
                             ("channel.test", {"id": "nochannel"})):
            st, d = self.act(name, params)
            self.assertEqual((st, d.get("error")), (404, "not_found"), name)

    def test_no_shell_in_the_action_module(self):
        src = open(os.path.join(PANEL, "server", "actions.py")).read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                for n in names:
                    self.assertNotIn(n.split(".")[0], ("subprocess", "os", "pty", "shlex", "ctypes"), n)
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, ("eval", "exec", "compile", "__import__", "open"))
        self.assertNotIn("sudo", src.replace("never calls `sudo`", ""))


class PauseTests(ActionBase):
    def test_pause_and_resume_with_undo_journal_and_audit(self):
        st, d = self.act("playbook.pause", {"id": "hello"})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["paused"])
        self.assertEqual(d["undo"], {"action": "playbook.resume", "params": {"id": "hello"}})
        self.assertIn("paused", self.registry())
        self.assertEqual(self.get("/api/playbooks/hello")[1]["paused"] is not None, True)
        steps = [s for s in self.journal() if s.get("action") == "playbook.pause"]
        self.assertEqual([s["state"] for s in steps], ["intent", "done"])
        self.assertEqual(steps[0]["target"], "hello")
        row = self.audit(action="playbook.pause", ok=True)[0]
        self.assertEqual((row["target"], row["kind"], row["mine"], row["ip"]), ("hello", "action", True, "127.0.0.1"))
        self.assertEqual(row["changes"], [{"what": "paused", "before": "no", "after": "yes"}])
        # undo = the action it names, run through the same gate
        st, d = self.act(d["undo"]["action"], d["undo"]["params"])
        self.assertEqual(st, 200)
        self.assertNotIn("paused", self.registry())
        self.assertIsNone(self.act("playbook.resume", {"id": "hello"})[1]["undo"])  # nothing changed: nothing to undo
        # pausing needs no password
        self.assertEqual(self.act("playbook.pause", {"id": "hello"})[0], 200)
        self.act("playbook.resume", {"id": "hello"})


class ScheduleTests(ActionBase):
    def test_preview_validates_and_never_changes(self):
        st, d = self.get("/api/schedule/preview?id=hello&cron=30+8+*+*+1-5")
        self.assertEqual(st, 200)
        self.assertTrue(d["valid"])
        self.assertEqual(len(d["next_runs"]), 5)
        self.assertEqual(d["cron"], "30 8 * * 1-5")
        self.assertIsInstance(d["notes"], list)
        for bad in ("61+*+*+*+*", "*+*+*", "%40daily", "0+0+31+2+*"):
            st, d = self.get("/api/schedule/preview?id=hello&cron=" + bad)
            self.assertEqual((st, d["valid"]), (200, False), bad)
            self.assertTrue(d["message"])
        self.assertEqual(self.get("/api/schedule/preview?id=nothere&cron=*+*+*+*+*")[0], 404)
        self.assertEqual(self.get("/api/schedule/preview?id=hello")[0], 400)
        self.assertNotIn("schedule_override", self.registry())

    def test_set_reset_and_undo(self):
        st, d = self.act("schedule.set", {"id": "hello", "cron": "0 8 * * *"})
        self.assertEqual(st, 200, d)
        self.assertEqual(self.registry()["schedule_override"]["cron"], "0 8 * * *")
        self.assertEqual(d["schedule"]["cron"], "0 8 * * *")
        self.assertEqual(d["undo"], {"action": "schedule.set", "params": {"id": "hello", "reset": True}})
        # the cron line itself went through the playbook's own journal
        with open(os.path.join(self.env.root, "journal", "hello.jsonl")) as f:
            ops = [json.loads(x) for x in f if x.strip()]
        self.assertTrue(any(s["op"] == "schedule" and s["spec"] == "0 8 * * *" for s in ops))
        row = self.audit(action="schedule.set", ok=True)[0]
        self.assertEqual(row["changes"], [{"what": "cron", "before": "*/15 * * * *", "after": "0 8 * * *"}])
        st, d2 = self.act("schedule.set", {"id": "hello", "cron": "30 9 * * 1-5"})
        self.assertEqual(d2["undo"], {"action": "schedule.set", "params": {"id": "hello", "cron": "0 8 * * *"}})
        st, d3 = self.act("schedule.set", {"id": "hello", "reset": True})
        self.assertEqual(st, 200)
        self.assertNotIn("schedule_override", self.registry())
        self.assertEqual(d3["schedule"]["cron"], "*/15 * * * *")

    def test_invalid_schedule_refused_with_a_reason(self):
        for cron in ("61 * * * *", "* * *", "@daily", "0 0 31 2 *"):
            st, d = self.act("schedule.set", {"id": "hello", "cron": cron})
            self.assertEqual((st, d["error"]), (400, "refused"), cron)
            self.assertTrue(d["detail"])
        self.assertNotIn("schedule_override", self.registry())
        rows = self.audit(action="schedule.set", ok=False)
        self.assertTrue(rows and rows[0]["result"] == "refused")
        self.assertTrue(any(s.get("state") == "failed" and s.get("action") == "schedule.set" for s in self.journal()))


class RouteTests(ActionBase):
    def test_route_off_on_and_undo(self):
        st, d = self.act("route.set", {"id": "hello", "mode": "off"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["route"]["mode"], "off")
        self.assertTrue(any("will not notify you" in w for w in d["warnings"]))
        self.assertEqual(self.get("/api/playbooks/hello")[1]["route"]["mode"], "off")
        self.assertEqual(d["undo"]["params"]["mode"], "on")
        st, d = self.act("route.set", {"id": "hello", "mode": "on", "channels": ["telegram"]})
        self.assertEqual((st, d["route"]["channels"]), (200, ["telegram"]))
        row = self.audit(action="route.set", ok=True)[0]
        self.assertEqual(row["changes"][0]["what"], "route")
        self.assertEqual(row["changes"][0]["after"], "on: telegram")

    def test_route_refuses_unconfigured_channel_and_empty_on(self):
        st, d = self.act("route.set", {"id": "hello", "mode": "on", "channels": ["ntfy"]})
        self.assertEqual((st, d["error"]), (400, "refused"))
        st, d = self.act("route.set", {"id": "hello", "mode": "on", "channels": []})
        self.assertEqual((st, d["error"]), (400, "refused"))
        st, d = self.act("route.set", {"id": "hello", "mode": "on", "channels": ["telegram;id"]})
        self.assertEqual((st, d["error"]), (400, "bad_params"))


class SettingsTests(ActionBase):
    def test_set_a_setting_and_undo(self):
        st, d = self.act("settings.set", {"id": "hello", "values": {"GREETING": "good morning"}})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["changed"], ["GREETING"])
        self.assertEqual({s["key"]: s for s in self.get("/api/playbooks/hello")[1]["settings"]}["GREETING"]["value"], "good morning")
        row = self.audit(action="settings.set", ok=True)[0]
        self.assertEqual(row["changes"], [{"what": "GREETING", "before": "hi", "after": "good morning"}])
        st, d = self.act(d["undo"]["action"], d["undo"]["params"])
        self.assertEqual(st, 200)
        self.assertEqual({s["key"]: s for s in self.get("/api/playbooks/hello")[1]["settings"]}["GREETING"]["value"], "hi")

    def test_secrets_history_unknown_and_bad_values_cannot_go_through_settings(self):
        for values, field, code in (({"TOKEN": "x"}, "TOKEN", "unknown_setting"), ({"HISTORY": "full"}, "HISTORY", "unknown_setting"),
                                    ({"NOPE": "x"}, "NOPE", "unknown_setting"), ({"GREETING": "a\nb"}, "GREETING", "bad_value"),
                                    ({"GREETING": "x" * 501}, "GREETING", "bad_value"), ({"GREETING": "***"}, "GREETING", "masked_value")):
            st, d = self.act("settings.set", {"id": "hello", "values": values})
            self.assertEqual((st, d["error"], d["fields"].get(field)), (400, "invalid_settings", code), values)
        self.assertEqual({s["key"]: s for s in self.get("/api/playbooks/hello")[1]["settings"]}["GREETING"]["value"], "hi")


class ChannelTests(ActionBase):
    def test_channel_test_sends_once_then_waits(self):
        before = len(self.env.http.requests) if hasattr(self.env.http, "requests") else None
        st, d = self.act("channel.test", {"id": "telegram"})
        self.assertEqual((st, d["message"]), (200, "test_sent"), d)
        st, d = self.act("channel.test", {"id": "telegram"})
        self.assertEqual((st, d["error"]), (429, "wait"))
        self.assertGreaterEqual(d["retry_after"], 1)
        self.assertTrue(self.audit(action="channel.test", ok=True))
        self.assertTrue(self.audit(action="channel.test", ok=False, result="wait"))
        if before is not None:
            self.assertEqual(len(self.env.http.requests), before + 1)

    def test_channel_that_is_not_set_up(self):
        self.assertEqual(self.act("channel.test", {"id": "ntfy"})[1]["error"], "channel_not_set_up")


class CriticalTests(ActionBase):
    def secret_file(self):
        return os.path.join(self.env.root, "secrets")

    def test_secret_set_needs_the_password_and_never_returns_it(self):
        params = {"scope": "playbook", "id": "hello", "key": "TOKEN", "value": NEW_SECRET}
        for pw in (None, "", "wrong password!!", 5):
            st, d = self.act("secret.set", params, password=pw)
            self.assertEqual((st, d["error"]), (403, "reauth_required"), pw)
        self.assertNotIn(NEW_SECRET, open(os.path.join(self.env.root, "secrets", "hello.env")).read())
        self.assertTrue(self.audit(action="secret.set", ok=False, critical=True, result="reauth_required"))
        self.env.panel.auth.succeeded(f"ip:127.0.0.1", "account")
        st, d = self.act("secret.set", params, password=self.pw)
        self.assertEqual((st, d), (200, {"ok": True, "action": "secret.set", "message": "secret_saved", "set": True}))
        self.assertIn(NEW_SECRET, open(os.path.join(self.env.root, "secrets", "hello.env")).read())
        self.assertEqual(oct(os.stat(os.path.join(self.env.root, "secrets", "hello.env")).st_mode & 0o777), "0o600")
        st, pb = self.get("/api/playbooks/hello")
        self.assertTrue({s["key"]: s for s in pb["settings"]}["TOKEN"]["set"])
        self.assertNotIn(NEW_SECRET, json.dumps(pb))
        # not in any journal line, audit row, or panel.log
        blob = json.dumps(self.journal()) + json.dumps(self.get("/api/audit?limit=100")[1])
        for name in ("panel.log", "panel.log.1"):
            p = os.path.join(self.env.root, "panel-data", name)
            if os.path.exists(p):
                blob += open(p).read()
        self.assertNotIn(NEW_SECRET, blob)
        self.assertNotIn(SECRET_SETTING, json.dumps(self.get("/api/audit?limit=100")[1]))
        row = self.audit(action="secret.set", ok=True)[0]
        self.assertTrue(row["critical"])
        self.assertIn("not recorded", row["changes"][0]["after"])
        self.env.s.aipb("secret", "set", "hello", "TOKEN", env={"AIPB_SECRET_VALUE": SECRET_SETTING}, check=False)

    def test_secret_set_only_for_secret_questions(self):
        self.env.panel.auth.succeeded("ip:127.0.0.1", "account")
        for params in ({"scope": "playbook", "id": "hello", "key": "GREETING", "value": "x"},
                       {"scope": "playbook", "id": "hello", "key": "NOPE", "value": "x"},
                       {"scope": "channel", "id": "telegram", "key": "CHAT_ID", "value": "1"}):
            st, d = self.act("secret.set", params, password=self.pw)
            self.assertEqual((st, d["error"]), (400, "unknown_setting"), params)
        for value in ("a\nb", "", "x" * 2001):
            st, d = self.act("secret.set", {"scope": "playbook", "id": "hello", "key": "TOKEN", "value": value}, password=self.pw)
            self.assertEqual((st, d["error"]), (400, "bad_secret"), repr(value[:5]))

    def test_channel_secret_write_only(self):
        self.env.panel.auth.succeeded("ip:127.0.0.1", "account")
        st, d = self.act("secret.set", {"scope": "channel", "id": "telegram", "key": "BOT_TOKEN", "value": NEW_BOT}, password=self.pw)
        self.assertEqual(st, 200, d)
        self.assertIn(NEW_BOT, open(os.path.join(self.env.root, "secrets", "channel-telegram.env")).read())
        st, ch = self.get("/api/channels")
        self.assertNotIn(NEW_BOT, json.dumps(ch))
        self.assertNotIn(NEW_BOT, json.dumps(self.get("/api/audit?limit=100")[1]) + json.dumps(self.journal()))
        st, d = self.act("secret.set", {"scope": "channel", "id": "telegram", "key": "BOT_TOKEN", "value": SECRET_TOKEN}, password=self.pw)
        self.assertEqual(st, 200)

    def test_reauth_backs_off_like_sign_in(self):
        a = self.env.panel.auth
        a.succeeded("ip:127.0.0.1", "account")
        params = {"scope": "playbook", "id": "hello", "key": "TOKEN", "value": NEW_SECRET}
        codes = [self.act("secret.set", params, password="nope nope nope")[0] for _ in range(5)]
        self.assertEqual(codes[:3], [403, 403, 403])
        self.assertIn(429, codes)
        st, d = self.act("secret.set", params, password=self.pw)  # even the right one waits while backed off
        self.assertEqual(st, 429)
        a.succeeded("ip:127.0.0.1", "account")


class ChannelRemoveTests(unittest.TestCase):
    """Removing a channel changes what is sent where, so this one has its own sandbox."""

    def setUp(self):
        self.env = PanelEnv()
        self.env.start()
        self.auth = self.env.login()

    def tearDown(self):
        self.env.close()

    def act(self, params, password=None):
        body = {"params": params}
        if password is not None:
            body["password"] = password
        st, h, b = self.env.post("/api/actions/channel.remove", body, self.auth)
        return st, json.loads(b)

    def test_needs_password_names_the_users_and_detaches_on_request(self):
        pw = self.auth["password"]
        self.assertEqual(self.act({"id": "telegram"})[1]["error"], "reauth_required")
        self.env.panel.auth.succeeded("ip:127.0.0.1", "account")
        st, d = self.act({"id": "telegram"}, pw)
        self.assertEqual((st, d["error"]), (409, "channel_in_use"))
        self.assertIn("hello", " ".join(d["users"]))
        self.assertTrue(os.path.exists(os.path.join(self.env.root, "config", "channel-telegram.env")))
        st, d = self.act({"id": "telegram", "detach": True}, pw)
        self.assertEqual((st, d["message"]), (200, "channel_removed"), d)
        self.assertFalse(os.path.exists(os.path.join(self.env.root, "config", "channel-telegram.env")))
        route = json.load(open(os.path.join(self.env.root, "config", "delivery.json")))["routes"]["hello"]
        self.assertEqual(route["mode"], "off")
        st, d2 = self.act({"id": "telegram"}, pw)
        self.assertEqual((st, d2["error"]), (409, "channel_not_set_up"))
        st, a = self.env.jget("/api/audit?limit=50", cookie=self.auth["cookie"])
        rem = [e for e in a["entries"] if e["action"] == "channel.remove" and e["ok"]]
        self.assertEqual(len(rem), 1)
        self.assertTrue(rem[0]["critical"])


class EveryActionIsRecorded(ActionBase):
    def test_each_successful_action_is_in_the_journal_and_the_audit_record(self):
        self.env.panel.auth.succeeded("ip:127.0.0.1", "account")
        calls = [("playbook.pause", {"id": "hello"}, None), ("playbook.resume", {"id": "hello"}, None),
                 ("schedule.set", {"id": "hello", "cron": "5 5 * * *"}, None), ("schedule.set", {"id": "hello", "reset": True}, None),
                 ("route.set", {"id": "hello", "mode": "ask"}, None), ("settings.set", {"id": "hello", "values": {"GREETING": "zz"}}, None),
                 ("secret.set", {"scope": "playbook", "id": "hello", "key": "TOKEN", "value": NEW_SECRET}, self.pw)]
        if os.environ.get("PANEL_NO_TEST_SEND") != "1":
            calls.append(("channel.test", {"id": "telegram"}, None))
            self.env.panel.test_times = {}
        before = len(self.journal())
        for name, params, pw in calls:
            st, d = self.act(name, params, password=pw)
            self.assertEqual(st, 200, (name, d))
        steps = self.journal()[before:]
        done = [s["action"] for s in steps if s["state"] == "done" and s["op"] == "action"]
        self.assertEqual(done, [c[0] for c in calls])
        recorded = [e["action"] for e in self.audit(ok=True, kind="action")]
        for name, _, _ in calls:
            self.assertIn(name, recorded)
        for s in steps:
            self.assertNotIn(NEW_SECRET, json.dumps(s))
        self.act("secret.set", {"scope": "playbook", "id": "hello", "key": "TOKEN", "value": SECRET_SETTING}, password=self.pw)
        self.act("route.set", {"id": "hello", "mode": "on", "channels": ["telegram"]})
        self.act("settings.set", {"id": "hello", "values": {"GREETING": "hi"}})


if __name__ == "__main__":
    unittest.main()
