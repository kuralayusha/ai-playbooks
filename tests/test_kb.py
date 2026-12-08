"""Knowledge base: add/count, find, prune, anonymized report, and clean uninstall with entries."""
import datetime
import os
import socket
import sys
import unittest
from unittest import mock

from test_core import HELLO, REPO, Sandbox, read, write

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import kb  # noqa: E402
from aipb.util import AipbError  # noqa: E402


class KbTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        self.env = mock.patch.dict(os.environ, self.s.env, clear=True)
        self.env.start()
        self.kdir = os.path.join(self.s.root, "knowledge")

    def tearDown(self):
        self.env.stop()
        self.s.cleanup()

    def index(self):
        return read(os.path.join(self.kdir, "INDEX.md"))

    def set_field(self, slug, key, value):
        p = os.path.join(self.kdir, f"{slug}.md")
        lines = [f"{key}: {value}" if l.startswith(f"{key}:") else l for l in read(p).splitlines()]
        write(p, "\n".join(lines) + "\n")

    def test_add_then_same_slug_counts(self):
        kb.kb_add("smtp-port-blocked", "SMTP connection timed out on port 587", "Hetzner VPS",
                  "provider blocks 587", "use port 465 with SSL\nthen run channel test", True)
        e = kb.entries()["smtp-port-blocked"]
        self.assertEqual((e["count"], e["verified"]), (1, True))
        self.assertEqual(e["fix"], "use port 465 with SSL\nthen run channel test")
        self.assertIn("- SMTP connection timed out on port 587 → smtp-port-blocked.md (count 1)", self.index())
        head = read(os.path.join(self.kdir, "smtp-port-blocked.md")).splitlines()
        self.assertEqual([l.split(":")[0] for l in head[1:9]], list(kb.FIELDS))

        self.set_field("smtp-port-blocked", "last_seen", "2020-01-01")
        kb.kb_add("smtp-port-blocked", "", verified=False)
        e = kb.entries()["smtp-port-blocked"]
        self.assertEqual(e["count"], 2)
        self.assertEqual(e["last_seen"], datetime.date.today().isoformat())
        self.assertTrue(e["verified"], "a verified fix stays verified")
        self.assertEqual(e["symptom"], "SMTP connection timed out on port 587", "empty fields keep old values")
        self.assertIn("(count 2)", self.index())
        self.assertEqual(self.index().count("smtp-port-blocked.md"), 1)

    def test_invalid_slug_and_missing_symptom(self):
        for bad in ("../x", "INDEX", "index", "A", "has space"):
            with self.assertRaises(AipbError):
                kb.kb_add(bad, "x")
        with self.assertRaises(AipbError):
            kb.kb_add("new-entry", "")

    def test_find_best_first(self):
        kb.kb_add("cron-stopped", "cron daemon not running, schedules never fire", fix="systemctl start cron")
        kb.kb_add("smtp-auth", "SMTP authentication failed 535 username and password not accepted")
        kb.kb_add("telegram-chat", "telegram chat not found 400")
        hits = kb.kb_find("smtplib.SMTPAuthenticationError: (535, b'5.7.8 Username and Password not accepted')")
        self.assertEqual(hits[0]["slug"], "smtp-auth")
        self.assertNotIn("telegram-chat", [h["slug"] for h in hits])
        self.assertEqual(kb.kb_find("completely unrelated words"), [])
        self.assertEqual(kb.kb_find("why is cron not running?")[0]["slug"], "cron-stopped")

    def test_prune_stale_and_cap(self):
        kb.kb_add("old-unverified", "old thing one")
        kb.kb_add("old-verified", "old thing two", verified=True)
        kb.kb_add("fresh-unverified", "fresh thing")
        for slug in ("old-unverified", "old-verified"):
            self.set_field(slug, "last_seen", "2020-01-01")
        notes = kb.kb_prune()
        self.assertEqual(sorted(kb.entries()), ["fresh-unverified", "old-verified"])
        self.assertTrue(any("old-unverified" in n for n in notes))
        self.assertNotIn("old-unverified", self.index())

        for i in range(6):
            kb.kb_add(f"e{i}", f"entry {i}")
            for _ in range(i):
                kb.kb_add(f"e{i}", "")
        kb.kb_prune(max_entries=3)
        self.assertEqual(sorted(kb.entries()), ["e3", "e4", "e5"])
        self.assertEqual(len([l for l in self.index().splitlines() if l.startswith("- ")]), 3)
        self.assertEqual(sorted(f for f in os.listdir(self.kdir) if f.endswith(".md")),
                         ["INDEX.md", "e3.md", "e4.md", "e5.md"])

    def test_hand_written_entry_is_read_and_kept(self):
        write(os.path.join(self.kdir, "manual-note.md"),
              "# Manual\nsymptom: disk full on /var\nfix: clean journal\ndate: 2026-01-02\ncount: 3\nMore text.\n")
        kb.kb_add("manual-note", "", verified=True)
        e = kb.entries()["manual-note"]
        self.assertEqual((e["count"], e["first_seen"], e["fix"]), (4, "2026-01-02", "clean journal"))
        self.assertIn("More text.", read(os.path.join(self.kdir, "manual-note.md")))

    def test_report_is_anonymized(self):
        self.s.aipb("install", HELLO, "--answers", self.s.answers(TOKEN="Zq9-very-private-value"))
        host = socket.gethostname()
        dirty = (f"On {host} (203.0.113.45, 2001:db8::7, fe80::1%eth0) mail to alice.smith@corp-mail.de failed; "
                 f"/home/alice/.ai-playbooks/playbooks/hello/config.env and /Users/bob/x. "
                 f"relay mx1.alice-family.net:587, backup.example-corp.co.uk refused. "
                 f"key sk-ant-api03-AbCdEf1234567890xyz ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "
                 f"hex 0123456789abcdef0123456789abcdef01 b64 QWxhZGRpbjpvcGVuIHNlc2FtZQ12345678Zz== "
                 f"secret Zq9-very-private-value bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw. "
                 f"Kept: smtp.gmail.com, api.telegram.org, os.path, aipb.manager, run.py, 12:30:45, v0.1.0.")
        kb.kb_add("smtp-relay", dirty, dirty, "cause " + dirty, "fix " + dirty, True)
        out = kb.report("smtp-relay")
        for leak in ("203.0.113.45", "2001:db8::7", "fe80::1", "alice", "bob", "corp-mail.de", "alice-family.net",
                     "example-corp.co.uk", "sk-ant", "ghp_", "0123456789abcdef0123", "QWxhZGRpbjpv",
                     "Zq9-very-private-value", "AAHdqTcvCH1"):
            self.assertNotIn(leak, out, leak)
        if len(host) >= 3 and host.lower() not in kb.GENERIC_USERS:
            self.assertNotIn(host, out)
        for kept in ("smtp.gmail.com", "api.telegram.org", "os.path", "aipb.manager", "run.py", "12:30:45",
                     "v0.1.0", "/home/USER/.ai-playbooks", "<ip>", "<email>", "<host>", "<token>", "<secret>"):
            self.assertIn(kept, out, kept)
        self.assertIn("aipb core: " + open(os.path.join(REPO, "core", "VERSION")).read().strip(), out)
        self.assertIn(f"Python: {sys.version.split()[0]}", out)
        self.assertIn("## Fix", out)
        with self.assertRaises(AipbError):
            kb.report("does-not-exist")

    def test_uninstall_is_clean_with_entries(self):
        kb.kb_add("a-problem", "something broke", fix="did a thing", verified=True)
        kb.kb_prune()
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)
        self.s.aipb("doctor", "--verify-clean")


if __name__ == "__main__":
    unittest.main()
