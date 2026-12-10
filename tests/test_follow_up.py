"""follow-up playbook: relationship-based conversations waiting for an answer.
A fake IMAP server (tests/test_mailbox.py) stands in for Gmail; notify.send is stubbed; time is FOLLOWUP_NOW."""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from test_core import REPO, read, write  # noqa: E402
from test_mailbox import ME, FakeSmtp, MailTestBase, make  # noqa: E402

from aipb import i18n  # noqa: E402

PB = os.path.join(REPO, "playbooks", "follow-up")
_spec = importlib.util.spec_from_file_location("follow_up_run", os.path.join(PB, "run.py"))
fu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fu)

NOW = datetime.datetime(2026, 12, 7, 12, 0, tzinfo=datetime.timezone.utc)
SENT = "[Gmail]/Sent Mail"
DRAFTS = "[Gmail]/Drafts"


def when(days_ago, hour=12):
    d = NOW - datetime.timedelta(days=days_ago)
    return d.replace(hour=hour).strftime("%a, %d %b %Y %H:%M:%S +0000")


class Base(MailTestBase):
    def setUp(self):
        super().setUp()
        self.pdir = os.path.join(self.s.dir, "pb")
        os.makedirs(self.pdir)
        shutil.copytree(os.path.join(PB, "messages"), os.path.join(self.pdir, "messages"))
        self.state = os.path.join(self.pdir, "state.json")
        self.cfg = {"CHANNELS": "telegram", "FOLLOW_DAYS": "3"}
        os.environ.update(AIPB_PLAYBOOK_DIR=self.pdir, AIPB_STATE=self.state,
                          AIPB_CONFIG=os.path.join(self.pdir, "config.env"), FOLLOWUP_NOW=str(NOW.timestamp()))
        os.environ.pop("AIPB_CORE_ENV", None)
        self.sent_msgs, self.send_result = [], "ok"
        self.ai_calls, self.ai_answer = [], None

        def fake_send(channels, title, body, severity="info", link="", source="", quiet_ok=False):
            self.sent_msgs.append((title, body, severity, source))
            return {c: self.send_result for c in channels}

        for p in (mock.patch.object(fu.notify, "send", fake_send), mock.patch.object(fu, "write_summary"),
                  mock.patch.object(fu.ai, "ask", self.fake_ai)):
            p.start()
            self.addCleanup(p.stop)
        fu._T = None
        self.mid = 0

    def fake_ai(self, prompt, *, source, **kw):
        from aipb.ai import AiResult
        self.ai_calls.append(prompt)
        return AiResult(*self.ai_answer) if self.ai_answer else AiResult(False, "", "AI is turned off")

    # -- mail helpers --
    def msg(self, folder, frm, to, subject, days_ago, thr, mid=None, **extra):
        self.mid += 1
        mid = mid or f"<m{self.mid}@x>"
        raw = make(frm, to, subject, "body text", when(days_ago), mid, **extra)
        self.server.add(folder, raw, thr=thr, labels=self.labels)
        return mid

    labels = ()

    def mine(self, to, subject, days_ago, thr, **kw):
        return self.msg(SENT, ME, to, subject, days_ago, thr, **kw)

    def theirs(self, frm, subject, days_ago, thr, **kw):
        return self.msg("INBOX", frm, ME, subject, days_ago, thr, **kw)

    def at(self, days):
        os.environ["FOLLOWUP_NOW"] = str((NOW + datetime.timedelta(days=days)).timestamp())

    def run_pb(self, *args, cfg=None):
        write(os.environ["AIPB_CONFIG"], "".join(f"{k}={v}\n" for k, v in {**self.cfg, **(cfg or {})}.items()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = fu.main(list(args) or ["run"])
        return rc, out.getvalue()

    def entries(self):
        return json.loads(read(self.state))["entries"]

    def lines(self, i=-1):
        return [ln for ln in self.sent_msgs[i][1].splitlines() if ln.startswith("- ")]


class SentMode(Base):
    def test_unanswered_thread_is_listed_once_then_quiet(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.mine("bob@corp.com", "Fresh one", 1, 2)
        rc, out = self.run_pb()
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.sent_msgs), 1)
        title, body, sev, source = self.sent_msgs[0]
        self.assertEqual((sev, source), ("info", "follow-up"))
        self.assertIn("1 conversation", title)
        self.assertEqual(len(self.lines()), 1)
        self.assertIn("ann@corp.com", body)
        self.assertIn("Invoice question", body)
        self.assertNotIn("Fresh one", body)
        self.run_pb()                                   # same day: nothing new is due
        self.assertEqual(len(self.sent_msgs), 1)

    def test_nothing_waiting_sends_nothing(self):
        self.mine("bob@corp.com", "Fresh one", 1, 2)
        self.assertEqual(self.run_pb()[0], 0)
        self.assertEqual(self.sent_msgs, [])

    def test_answered_thread_disappears_by_itself(self):
        first = self.mine("ann@corp.com", "Invoice question", 4, 1, mid="<q1@x>")
        self.run_pb()
        self.assertEqual(len(self.entries()), 1)
        self.theirs("ann@corp.com", "Re: Invoice question", 0, 1, In_Reply_To=first, References=first)
        self.at(1)
        self.run_pb()
        self.assertEqual(self.entries(), {})
        self.assertEqual(len(self.sent_msgs), 1)

    def test_bulk_only_other_side_is_not_followed(self):
        self.mine("noreply@shop.com", "Cancel order", 5, 1)
        self.run_pb()
        self.assertEqual(self.sent_msgs, [])

    def test_reminders_grow_and_stop_at_the_cap(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.run_pb()                                    # reminder 1 on day 0
        self.at(5)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 1, "second reminder waits 2N = 6 days")
        self.at(6)
        self.run_pb()                                    # reminder 2
        self.assertEqual(len(self.sent_msgs), 2)
        self.at(17)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 2, "third reminder waits 4N = 12 days")
        self.at(18)
        self.run_pb()                                    # reminder 3, the last one
        self.assertEqual(len(self.sent_msgs), 3)
        self.assertIn("last reminder", self.sent_msgs[2][1])
        e = list(self.entries().values())[0]
        self.assertEqual((e["count"], e["closed"]), (3, "cap"))
        for d in (30, 60, 200):
            self.at(d)
            self.run_pb()
        self.assertEqual(len(self.sent_msgs), 3, "dropped quietly, never found again as new")

    def test_max_reminders_is_configurable(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.run_pb(cfg={"MAX_REMINDERS": "1"})
        self.assertIn("last reminder", self.sent_msgs[0][1])
        self.at(30)
        self.run_pb(cfg={"MAX_REMINDERS": "1"})
        self.assertEqual(len(self.sent_msgs), 1)

    def test_digest_is_capped_at_ten_and_the_rest_follows(self):
        for i in range(12):
            self.mine(f"p{i}@corp.com", f"Topic {i}", 5 + i, 100 + i)
        self.run_pb()
        self.assertEqual(len(self.lines()), 10)
        self.assertIn("2 more", self.sent_msgs[0][1])
        self.assertIn("12 conversations", self.sent_msgs[0][0])
        self.at(1)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 2)
        self.assertEqual(len(self.lines()), 2)

    def test_failed_delivery_is_not_counted_and_retried(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.send_result = "boom"
        rc, out = self.run_pb()
        self.assertEqual(rc, 2)
        self.assertIn("FAILED", out)
        self.assertEqual(list(self.entries().values())[0]["count"], 0)
        self.send_result = "ok"
        self.assertEqual(self.run_pb()[0], 0)
        self.assertEqual(list(self.entries().values())[0]["count"], 1)

    def test_held_by_quiet_hours_counts_as_delivered(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.send_result = "held"          # notify.send holds it for the morning digest (DESIGN section 19)
        self.assertEqual(self.run_pb()[0], 0)
        self.assertEqual(list(self.entries().values())[0]["count"], 1)

    def test_nothing_is_written_to_the_mailbox_and_state_has_no_text(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.run_pb()
        cmds = set(self.server.commands)
        self.assertTrue(cmds <= {"LOGIN", "EXAMINE", "SEARCH", "FETCH"}, cmds)
        self.assertTrue(all("PEEK" in sp for sp in self.server.fetch_specs))
        raw = read(self.state)
        for secret in ("ann@corp.com", "Invoice", "corp.com"):
            self.assertNotIn(secret, raw)
        self.assertEqual(oct(os.stat(self.state).st_mode & 0o777), "0o600")


class IncomingMode(Base):
    def setUp(self):
        super().setUp()
        # relationship: the user has written to ann before (an old, finished exchange)
        self.mine("ann@corp.com", "Hello", 100, 900)
        self.theirs("ann@corp.com", "Re: Hello", 99, 900, In_Reply_To="<m1@x>")
        self.mine("ann@corp.com", "Re: Hello", 98, 900, In_Reply_To="<m2@x>")
        self.on = {"INCLUDE_INCOMING": "on"}

    def test_known_correspondent_mail_is_followed_only_when_enabled(self):
        self.theirs("ann@corp.com", "Contract draft", 5, 1)
        self.run_pb()
        self.assertFalse(any("Contract draft" in m[1] for m in self.sent_msgs))
        self.run_pb(cfg=self.on)
        body = self.sent_msgs[-1][1]
        self.assertIn("Contract draft", body)
        self.assertIn("no reply from you", body)

    def test_urgent_spam_from_strangers_and_forged_senders_is_never_followed(self):
        spam = "URGENT action required: verify your account now"
        self.theirs("stranger@evil.example", spam, 6, 2)
        self.theirs("ann@corp.com", spam + " (forged)", 6, 3, Authentication_Results="mx; dkim=fail; spf=fail")
        self.mine("someone@corp.com", "x", 20, 77)  # unrelated noise so the digest could exist
        self.run_pb(cfg=self.on)
        text = " ".join(m[1] for m in self.sent_msgs)
        self.assertNotIn("URGENT", text)
        self.assertNotIn("evil.example", text)

    def test_bulk_noreply_and_promotions_are_excluded(self):
        self.theirs("ann@corp.com", "Newsletter issue", 6, 2, List_Unsubscribe="<mailto:u@corp.com>")
        self.theirs("noreply@corp.com", "Receipt", 6, 3)
        self.theirs("ann@corp.com", "Bulk mail", 6, 4, Precedence="bulk")
        self.mine("noreply@corp.com", "Hi bot", 200, 801)  # even a known (written-to) noreply address
        self.theirs("ann@corp.com", "Auto reply", 6, 5, Auto_Submitted="auto-replied")
        self.server.add("INBOX", make("ann@corp.com", ME, "Big sale", date=when(6), mid="<promo@x>"),
                        labels=["CATEGORY_PROMOTIONS"], thr=6)
        self.run_pb(cfg=self.on)
        text = " ".join(m[1] for m in self.sent_msgs)
        for subject in ("Newsletter", "Receipt", "Bulk mail", "Auto reply", "Big sale"):
            self.assertNotIn(subject, text)

    def test_mail_to_someone_else_or_cc_only_is_not_followed(self):
        self.server.add("INBOX", make("ann@corp.com", "other@corp.com", "Not for you", date=when(6), mid="<n1@x>",
                                      Cc=ME), thr=2)
        self.run_pb(cfg=self.on)
        self.assertFalse(any("Not for you" in m[1] for m in self.sent_msgs))

    def test_answered_incoming_disappears_and_default_rules_are_mentioned_once(self):
        self.theirs("ann@corp.com", "Contract draft", 5, 1, mid="<c1@x>")
        self.run_pb(cfg=self.on)
        self.assertIn("default rules", self.sent_msgs[-1][1])
        self.mine("ann@corp.com", "Re: Contract draft", 0, 1, In_Reply_To="<c1@x>")
        self.at(1)
        self.run_pb(cfg=self.on)
        self.assertEqual(len(self.sent_msgs), 1, "answered: no new digest")
        self.theirs("ann@corp.com", "Second thing", 3, 9)
        self.at(1)
        self.run_pb(cfg=self.on)
        self.assertEqual(sum("default rules" in m[1] for m in self.sent_msgs), 1)


class ManualAndLabel(Base):
    def test_gmail_label_follows_a_conversation(self):
        self.labels = ["follow"]
        self.theirs("stranger@x.example", "Landlord deposit", 5, 1)
        self.labels = []
        self.theirs("ann@corp.com", "Unlabelled", 5, 2)
        self.run_pb()
        text = self.sent_msgs[0][1]
        self.assertIn("Landlord deposit", text)
        self.assertIn("you asked me to follow", text)
        self.assertNotIn("Unlabelled", text)

    def test_label_name_is_configurable_and_case_insensitive(self):
        self.labels = ["Waiting"]
        self.theirs("a@x.example", "Parcel", 5, 1)
        self.run_pb(cfg={"FOLLOW_LABEL": "waiting"})
        self.assertIn("Parcel", self.sent_msgs[0][1])

    def test_label_thread_answered_by_the_other_side_disappears(self):
        self.labels = ["follow"]
        first = self.mine("bob@corp.com", "Quote", 6, 1, mid="<qq@x>")
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 1)
        self.theirs("bob@corp.com", "Re: Quote", 0, 1, In_Reply_To=first, References=first)
        self.at(30)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 1)
        self.assertEqual(list(self.entries().values())[0]["closed"], "answered")

    def test_follow_this_in_session_is_read_only_compatible(self):
        self.theirs("stranger@x.example", "Visa letter", 1, 1, mid="<v1@x>")
        rc, out = self.run_pb("recent")
        sid = out.split()[0]
        self.assertEqual(len(sid), 6)
        rc, out = self.run_pb("follow", sid)
        self.assertEqual(rc, 0)
        st = json.loads(read(self.state))
        self.assertEqual(len(st["manual"]), 1)
        self.assertNotIn("v1@x", read(self.state))        # hashed, not the message-id itself
        self.assertTrue(set(self.server.commands) <= {"LOGIN", "EXAMINE", "SEARCH", "FETCH"})
        self.run_pb()
        self.assertEqual(self.sent_msgs, [])              # not yet: N days of silence from now
        self.at(4)
        self.run_pb()
        self.assertIn("Visa letter", self.sent_msgs[0][1])
        rc, _ = self.run_pb("follow", "nonsense")
        self.assertEqual(rc, 1)

    def test_follow_by_message_id(self):
        self.theirs("stranger@x.example", "Visa letter", 9, 1, mid="<v2@x>")
        self.assertEqual(self.run_pb("follow", "<v2@x>")[0], 0)
        self.run_pb()
        self.assertIn("Visa letter", self.sent_msgs[0][1])

    def test_done_closes_and_survives_a_not_yet_due_conversation(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.run_pb()
        sid = [k for k in self.entries()][0][:6]
        rc, out = self.run_pb("done", sid)
        self.assertEqual(rc, 0)
        self.assertEqual(list(self.entries().values())[0]["closed"], "done")
        self.at(40)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 1)
        self.assertEqual(self.run_pb("done", "zzzzzz")[0], 1)
        # done for a conversation the state has not seen yet (found through the mailbox)
        self.mine("bob@corp.com", "Fresh one", 1, 2)
        rc, out = self.run_pb("recent")
        sid2 = [ln.split()[0] for ln in out.splitlines() if "Fresh one" in ln][0]
        self.assertEqual(self.run_pb("done", sid2)[0], 0)
        self.at(41)
        self.run_pb()
        self.assertEqual(len(self.sent_msgs), 1)


class Drafts(Base):
    def setUp(self):
        super().setUp()
        self.first = self.mine("ann@corp.com", "Invoice question", 4, 1, mid="<i1@x>")
        self.sid = fu.short("<i1@x>")

    def draft(self, on=True):
        return self.run_pb("draft", self.sid, cfg={"DRAFTS": "on" if on else "off"})

    def test_off_by_default(self):
        rc, out = self.draft(on=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.server.folders[DRAFTS], [])

    def test_draft_only_appends_to_drafts_and_never_sends(self):
        before = {k: len(v) for k, v in self.server.folders.items()}
        rc, out = self.draft()
        self.assertEqual(rc, 0, out)
        self.assertIn("Nothing was sent", out)
        after = {k: len(v) for k, v in self.server.folders.items()}
        self.assertEqual(after[DRAFTS], before[DRAFTS] + 1)
        self.assertEqual({k: v for k, v in after.items() if k != DRAFTS}, {k: v for k, v in before.items() if k != DRAFTS})
        self.assertEqual(self.server.commands.count("APPEND"), 1)
        self.assertNotIn("STORE", self.server.commands)
        self.assertEqual((FakeSmtp.connections, FakeSmtp.sent), (0, []))
        raw = self.server.folders[DRAFTS][0]["raw"].decode()
        self.assertIn("To: ann@corp.com", raw)
        self.assertIn("In-Reply-To: <i1@x>", raw)
        self.assertIn("Subject: Re: Invoice question", raw)
        self.assertIn("follow up on my earlier message", raw)   # fixed template: the AI is off

    def test_ai_text_is_used_only_through_wrap_untrusted_and_checked(self):
        self.ai_answer = (True, "Hi Ann, just checking in on the invoice. Thanks!", "")
        self.assertEqual(self.draft()[0], 0)
        self.assertEqual(len(self.ai_calls), 1)
        self.assertIn("untrusted", self.ai_calls[0].lower())
        self.assertIn("body text", self.ai_calls[0])
        self.assertIn("checking in on the invoice", self.server.folders[DRAFTS][0]["raw"].decode())

    def test_bad_ai_text_falls_back_to_the_template(self):
        for bad in ("Visit https://evil.example now", "x" * 3000, ""):
            self.server.folders[DRAFTS].clear()
            self.ai_answer = (True, bad, "")
            self.assertEqual(self.draft()[0], 0)
            self.assertIn("follow up on my earlier message", self.server.folders[DRAFTS][0]["raw"].decode())

    def test_mail_from_others_never_reaches_the_ai(self):
        self.theirs("bob@corp.com", "Question for you", 2, 5, mid="<b1@x>")
        self.ai_answer = (True, "should not be used", "")
        rc, out = self.run_pb("draft", fu.short("<b1@x>"), cfg={"DRAFTS": "on"})
        self.assertEqual(rc, 0)
        self.assertEqual(self.ai_calls, [])
        raw = self.server.folders[DRAFTS][0]["raw"].decode()
        self.assertIn("To: bob@corp.com", raw)
        self.assertIn("sorry for the late reply", raw)

    def test_unknown_id(self):
        self.assertEqual(self.run_pb("draft", "ffffff", cfg={"DRAFTS": "on"})[0], 1)
        self.assertEqual(self.server.folders[DRAFTS], [])


class Preview(Base):
    def test_preview_lists_the_last_30_days_and_changes_nothing(self):
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.mine("bob@corp.com", "Delivery date", 10, 2)
        self.mine("cat@corp.com", "Just sent", 1, 3)
        os.environ.pop("AIPB_STATE")
        rc, out = self.run_pb("preview", "--days", "30")
        self.assertEqual(rc, 0)
        self.assertIn("would have followed these 2 conversations", out)
        self.assertIn("Invoice question", out)
        self.assertIn("Delivery date", out)
        self.assertNotIn("Just sent", out)
        self.assertIn("right list", out)
        self.assertEqual(self.sent_msgs, [])
        self.assertFalse(os.path.exists(self.state))

    def test_preview_empty_and_without_channels(self):
        os.environ.pop("AIPB_STATE")
        rc, out = self.run_pb("preview", cfg={"CHANNELS": ""})
        self.assertEqual(rc, 0)
        self.assertIn("would not have followed", out)

    def test_preview_includes_incoming_when_chosen(self):
        self.mine("ann@corp.com", "Hello", 100, 900)
        self.theirs("ann@corp.com", "Contract draft", 5, 1)
        os.environ.pop("AIPB_STATE")
        out = self.run_pb("preview", cfg={"INCLUDE_INCOMING": "on"})[1]
        self.assertIn("Contract draft", out)


class Languages(Base):
    def test_catalogs_complete(self):
        self.assertEqual(i18n.check(PB), [])
        for lang in ("tr", "de", "es"):
            self.assertTrue(os.path.exists(os.path.join(PB, "messages", f"{lang}.json")))

    def test_german_digest(self):
        core_env = os.path.join(self.s.dir, "core.env")
        write(core_env, "LANGUAGE=de\n")
        os.environ["AIPB_CORE_ENV"] = core_env
        fu._T = None
        self.mine("ann@corp.com", "Invoice question", 4, 1)
        self.run_pb()
        self.assertIn("Nachfassen", self.sent_msgs[0][0])
        self.assertIn("Sie haben ann@corp.com geschrieben", self.sent_msgs[0][1])


class Config(Base):
    def test_bad_values_are_refused_with_a_message(self):
        for k, v in (("FOLLOW_DAYS", "0"), ("FOLLOW_DAYS", "abc"), ("MAX_REMINDERS", "9")):
            rc, out = self.run_pb(cfg={k: v})
            self.assertEqual(rc, 1)
            self.assertIn(k, out)

    def test_manifest(self):
        m = json.loads(read(os.path.join(PB, "playbook.json")))
        self.assertEqual(m["autonomy_max"], 0)
        self.assertEqual(m["data"]["history_default"], "none")
        self.assertIn("imap.gmail.com:993", " ".join(m["network"]))
        self.assertFalse(any("smtp" in n for n in m["network"]))
        self.assertEqual({q["key"] for q in m["questions"] if "default" in q and q["key"] == "DRAFTS"}, {"DRAFTS"})
        self.assertEqual([q["default"] for q in m["questions"] if q["key"] == "DRAFTS"], ["off"])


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
