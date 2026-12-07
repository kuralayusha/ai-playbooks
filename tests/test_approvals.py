"""Approve from the phone (DESIGN.md §18): one test per security rule, plus the poll schedule lifecycle."""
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

from mock_telegram import MockTelegram  # noqa: E402
from test_core import HELLO, Sandbox, read  # noqa: E402

APPROVER = os.path.join(HERE, "fixtures", "approver")
T0 = datetime.datetime(2026, 12, 7, 12, 0, tzinfo=datetime.timezone.utc)


def minutes(n):
    return T0 + datetime.timedelta(minutes=n)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.tg = MockTelegram()
        self.s.env["AIPB_TELEGRAM_API"] = self.tg.url
        self._saved = dict(os.environ)  # approvals is called in-process: give it the sandbox environment
        os.environ.update(self.s.env)
        from aipb import approvals
        self.ap = approvals
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", APPROVER)
        self.statefile = os.path.join(self.s.root, "state", "approvals.json")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved)
        self.tg.close()
        self.s.cleanup()

    def telegram(self, chat="4242"):
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID=chat))

    def ask(self, **kw):
        kw.setdefault("now", T0)
        return self.ap.request("approver", "journal-vacuum", "Vacuum the journal?", "Frees 1 GB.", **kw)

    def state(self):
        return json.loads(read(self.statefile))

    # --- the flow ----------------------------------------------------------------------------

    def test_request_sends_buttons_that_carry_only_a_token(self):
        self.telegram()
        rid = self.ask()
        self.assertTrue(rid)
        sent = self.tg.calls("sendMessage")[0]
        self.assertIn("Vacuum the journal?", sent["text"])
        buttons = sent["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(len(buttons), 2)
        for b in buttons:
            self.assertTrue(b["callback_data"].startswith(rid + "."))
            self.assertNotIn("journal-vacuum", b["callback_data"])  # the action id never leaves the server
            self.assertLessEqual(len(b["callback_data"].encode()), 64)
        self.assertNotIn("journal-vacuum", json.dumps(sent))

    def test_approve_flow(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a")
        self.assertEqual(self.ap.poll(now=minutes(5)), 1)
        self.assertRegex(self.tg.messages[101]["text"], r"Approved at \d\d:\d\d")
        self.assertEqual(self.tg.messages[101]["reply_markup"], {"inline_keyboard": []})
        self.assertEqual(len(self.tg.answers), 1)
        got = self.ap.take_decided("approver", now=minutes(6))
        self.assertEqual([(d["id"], d["action_id"], d["decision"]) for d in got],
                         [(rid, "journal-vacuum", "approved")])
        self.assertEqual(got[0]["decided_at"], minutes(5).isoformat())
        self.assertEqual(self.ap.take_decided("approver", now=minutes(7)), [])  # exactly once

    def test_dismiss_flow(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.d")
        self.assertEqual(self.ap.poll(now=minutes(1)), 1)
        self.assertIn("Dismissed", self.tg.messages[101]["text"])
        self.assertEqual([d["decision"] for d in self.ap.take_decided("approver", now=minutes(2))], ["dismissed"])

    def test_decisions_are_per_playbook(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a")
        self.ap.poll(now=minutes(1))
        self.assertEqual(self.ap.take_decided("hello", now=minutes(2)), [])
        self.assertEqual(len(self.ap.take_decided("approver", now=minutes(2))), 1)

    # --- expiry and single use -----------------------------------------------------------------

    def test_expired_request_is_reported_and_button_is_dead(self):
        self.telegram()
        rid = self.ask(ttl_minutes=10)
        self.tg.press(f"{rid}.a")
        self.assertEqual(self.ap.poll(now=minutes(11)), 0)  # pressed too late
        self.assertIn("Expired", self.tg.messages[101]["text"])
        self.assertEqual(self.tg.answers[-1]["text"], "Expired or already used")
        got = self.ap.take_decided("approver", now=minutes(12))
        self.assertEqual([d["decision"] for d in got], ["expired"])
        self.assertEqual(got[0]["decided_at"], minutes(10).isoformat())
        self.assertEqual(self.ap.take_decided("approver", now=minutes(13)), [])

    def test_default_ttl_is_30_minutes(self):
        self.telegram()
        self.ask()
        self.assertEqual(self.ap.take_decided("approver", now=minutes(29)), [])
        self.assertEqual([d["decision"] for d in self.ap.take_decided("approver", now=minutes(31))], ["expired"])

    def test_single_use(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a")
        self.assertEqual(self.ap.poll(now=minutes(1)), 1)
        self.tg.press(f"{rid}.a")
        self.tg.press(f"{rid}.d")
        self.assertEqual(self.ap.poll(now=minutes(2)), 0)
        self.assertEqual(self.tg.answers[-1]["text"], "Expired or already used")
        self.assertEqual([d["decision"] for d in self.ap.take_decided("approver", now=minutes(3))], ["approved"])

    # --- who may press -------------------------------------------------------------------------

    def test_wrong_chat_or_user_is_ignored(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a", chat=777)               # right user, wrong chat
        self.tg.press(f"{rid}.a", user=777)               # wrong user in the right chat
        self.tg.press(f"{rid}.a", user=777, chat=777)
        self.assertEqual(self.ap.poll(now=minutes(1)), 0)
        self.assertEqual(self.tg.answers, [])             # strangers get no reaction at all
        self.assertEqual(self.ap.take_decided("approver", now=minutes(2)), [])
        self.assertEqual(self.state()["requests"][rid]["status"], "pending")
        self.tg.press(f"{rid}.a")                         # the real owner still can
        self.assertEqual(self.ap.poll(now=minutes(3)), 1)

    def test_button_of_another_message_is_ignored(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a", message_id=555)
        self.assertEqual(self.ap.poll(now=minutes(1)), 0)

    def test_free_text_is_ignored(self):
        self.telegram()
        rid = self.ask()
        for text in ("approve", f"{rid}.a", "/approve journal-vacuum", "rm -rf /"):
            self.tg.text(text)
        self.assertEqual(self.ap.poll(now=minutes(1)), 0)
        self.assertEqual(self.tg.answers, [])
        self.assertEqual(len(self.tg.calls("sendMessage")), 1)  # no reply to free text either
        self.assertEqual(self.state()["requests"][rid]["status"], "pending")
        log = read(os.path.join(self.s.root, "logs", "notify.log"))
        self.assertNotIn("rm -rf", log)

    def test_forged_and_malformed_tokens_are_ignored(self):
        self.telegram()
        rid = self.ask()
        for data in ("forged.a", f"{rid}x.a", f"{rid}.x", f"{rid}", "", "journal-vacuum", f"{rid}.a.a", "rm -rf /"):
            self.tg.press(data)
        self.assertEqual(self.ap.poll(now=minutes(1)), 0)
        self.assertEqual(len(self.tg.answers), 8)  # authorized chat: answered with the "expired" toast
        self.assertTrue(all(a["text"] == "Expired or already used" for a in self.tg.answers))
        self.assertEqual(self.state()["requests"][rid]["status"], "pending")
        self.assertIn("ignored: unknown", read(os.path.join(self.s.root, "logs", "notify.log")))

    def test_request_validates_action_id(self):
        self.telegram()
        for bad in ("", "Journal Vacuum", "a;rm -rf /", "x" * 80, None):
            self.assertEqual(self.ap.request("approver", bad, "t", "d", now=T0), "")
        self.assertEqual(self.ap.request("not-installed", "journal-vacuum", "t", "d", now=T0), "")
        self.assertEqual(self.tg.calls("sendMessage"), [])

    # --- degraded modes ------------------------------------------------------------------------

    def test_no_telegram_returns_empty_and_does_not_raise(self):
        self.assertEqual(self.ask(), "")
        self.assertEqual(self.ap.poll(now=T0), 0)
        self.assertEqual(self.ap.take_decided("approver", now=T0), [])
        self.assertFalse(os.path.exists(self.statefile))
        self.assertEqual(self.tg.requests, [])

    def test_telegram_down_returns_empty(self):
        self.telegram()
        self.tg.close()
        self.assertEqual(self.ask(), "")
        self.assertEqual(self.ap.poll(now=T0), 0)
        self.tg = MockTelegram()  # so tearDown can close something

    def test_other_channels_only_returns_empty(self):
        self.telegram()
        self.assertEqual(self.ask(channels=["email"]), "")
        self.assertTrue(self.ask(channels=["telegram", "email"]))

    # --- polling -------------------------------------------------------------------------------

    def test_poll_offset_prevents_reprocessing(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.d")
        self.assertEqual(self.ap.poll(now=minutes(1)), 1)
        self.assertEqual(self.state()["offset"], 2)
        self.assertEqual(self.tg.calls("getUpdates")[-1]["offset"], 0)
        # Telegram resends unconfirmed updates; ours were confirmed by the offset
        self.assertEqual(self.ap.poll(now=minutes(2)), 0)
        self.assertEqual(self.tg.calls("getUpdates")[-1]["offset"], 2)
        self.assertEqual(self.tg.updates, [])
        self.assertEqual(len(self.tg.answers), 1)
        self.assertEqual(self.tg.calls("getUpdates")[-1]["timeout"], 0)  # short polling only

    def test_poll_does_not_apply_a_replayed_update_twice(self):
        self.telegram()
        rid = self.ask()
        self.tg.press(f"{rid}.a")
        replay = json.loads(json.dumps(self.tg.updates))
        self.ap.poll(now=minutes(1))
        self.tg.updates = replay  # a misbehaving server sends the same update again
        self.assertEqual(self.ap.poll(now=minutes(2)), 0)
        self.assertEqual(len(self.ap.take_decided("approver", now=minutes(3))), 1)

    def test_state_file_is_private_and_prunes_after_seven_days(self):
        self.telegram()
        rid = self.ask()
        self.assertEqual(stat.S_IMODE(os.stat(self.statefile).st_mode), 0o600)
        self.tg.press(f"{rid}.a")
        self.ap.poll(now=minutes(1))
        self.ap.take_decided("approver", now=minutes(2))
        self.ap.poll(now=T0 + datetime.timedelta(days=6))
        self.assertIn(rid, self.state()["requests"])
        self.ap.poll(now=T0 + datetime.timedelta(days=8))
        self.assertNotIn(rid, self.state()["requests"])
        self.assertEqual(stat.S_IMODE(os.stat(self.statefile).st_mode), 0o600)
        self.assertNotIn("good-token", read(self.statefile))

    def test_aipb_poll_command_and_playbook_run(self):
        self.telegram()
        self.s.aipb("run", "approver")  # the fixture asks once
        token = self.tg.buttons()[0]["callback_data"].rsplit(".", 1)[0]
        self.tg.press(f"{token}.a")
        self.assertIn("processed 1", self.s.aipb("poll").stdout)
        self.s.aipb("run", "approver")
        st = json.loads(read(os.path.join(self.s.root, "playbooks", "approver", "state.json")))
        self.assertEqual([(d["action_id"], d["decision"]) for d in st["decided"]], [("journal-vacuum", "approved")])

    # --- poll schedule lifecycle ---------------------------------------------------------------

    def test_poll_schedule_follows_playbooks_that_declare_approvals(self):
        self.assertIn("# ai-playbook:core-poll", self.s.crontab())
        self.assertIn("* * * * * ", self.s.crontab())
        self.assertEqual(self.s.aipb("doctor").returncode, 0)
        self.s.aipb("install", HELLO)  # does not declare approvals
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertIn("core-poll", self.s.crontab())
        self.s.aipb("uninstall", "approver", "--data", "delete")
        self.assertNotIn("core-poll", self.s.crontab())

    def test_poll_schedule_stays_until_last_approvals_playbook_is_gone(self):
        second = os.path.join(self.s.dir, "approver2")
        os.makedirs(second)
        for f in ("run.py", "playbook.json"):
            text = read(os.path.join(APPROVER, f)).replace('"approver"', '"approver2"')
            with open(os.path.join(second, f), "w") as fh:
                fh.write(text)
        self.s.aipb("install", second)
        self.s.aipb("uninstall", "approver", "--data", "delete")
        self.assertIn("core-poll", self.s.crontab())
        self.assertEqual(self.s.crontab().count("core-poll"), 1)
        self.s.aipb("uninstall", "approver2", "--data", "delete")
        self.assertNotIn("core-poll", self.s.crontab())

    def test_playbook_without_approvals_never_gets_a_poll_schedule(self):
        self.s.aipb("uninstall", "approver", "--data", "delete")
        self.s.aipb("install", HELLO)
        self.assertNotIn("core-poll", self.s.crontab())

    def test_manifest_approvals_must_be_boolean(self):
        from aipb import manager
        bad = os.path.join(self.s.dir, "bad")
        os.makedirs(bad)
        m = json.loads(read(os.path.join(APPROVER, "playbook.json")))
        m["approvals"] = "yes"
        with open(os.path.join(bad, "playbook.json"), "w") as f:
            json.dump(m, f)
        with open(os.path.join(bad, "run.py"), "w") as f:
            f.write("")
        with self.assertRaises(Exception):
            manager.load_manifest(bad)


class CleanUninstall(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.tg = MockTelegram()
        self.s.env["AIPB_TELEGRAM_API"] = self.tg.url

    def tearDown(self):
        self.tg.close()
        self.s.cleanup()

    def test_install_run_uninstall_returns_to_the_initial_state(self):
        self.s.set_crontab("# mine\n0 1 * * * /usr/bin/true\n")
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "telegram", "--answers", self.s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        after_init = self.s.snapshot()
        self.s.aipb("install", APPROVER)
        self.s.aipb("run", "approver")  # asks on the phone, creates state/approvals.json
        self.assertTrue(os.path.exists(os.path.join(self.s.root, "state", "approvals.json")))
        self.s.aipb("poll")
        self.s.aipb("uninstall", "approver", "--data", "delete")
        after = self.s.snapshot()
        # notify.log legitimately records that messages were sent; everything else must be as before
        for snap in (after, after_init):
            snap.pop("opt/ai-playbooks/logs/notify.log", None)
            snap.pop("opt/ai-playbooks/logs/notify.log.1", None)
        self.assertEqual(sorted(set(after) ^ set(after_init)), [])
        self.assertEqual(after, after_init)

    def test_uninstall_all_leaves_no_trace(self):
        self.s.set_crontab("# mine\n0 1 * * * /usr/bin/true\n")
        before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", APPROVER)
        self.s.aipb("run", "approver")
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), before)
        self.s.aipb("doctor", "--verify-clean")

    def test_uninstall_single_without_telegram_is_exactly_clean(self):
        self.s.set_crontab("# mine\n")
        self.s.aipb("init", "--scope", "user")
        after_init = self.s.snapshot()
        self.s.aipb("install", APPROVER)
        self.s.aipb("run", "approver")  # no telegram: asks nothing, writes nothing
        self.s.aipb("poll")
        self.s.aipb("uninstall", "approver", "--data", "delete")
        self.assertEqual(self.s.snapshot(), after_init)


if __name__ == "__main__":
    unittest.main()
