"""Customization flags, update keeping user edits, and the `aipb export` support bundle (DESIGN.md §20)."""
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import unittest
from unittest import mock

from test_core import HELLO, REPO, Sandbox, read, write
from test_update import make_version

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import custom, update  # noqa: E402
from aipb.layout import Layout  # noqa: E402
from aipb.util import AipbError  # noqa: E402


class CustomBase(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.src = tempfile.mkdtemp(prefix="aipb-src-")
        self.before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        self.env = mock.patch.dict(os.environ, self.s.env, clear=True)
        self.env.start()
        self.pdir = os.path.join(self.s.root, "playbooks", "hello")
        self.code = os.path.join(self.pdir, "code")
        self.L = Layout(self.s.root)

    def tearDown(self):
        self.env.stop()
        self.s.cleanup()
        shutil.rmtree(self.src, ignore_errors=True)

    def install(self, **answers):
        self.s.aipb("install", HELLO, "--answers", self.s.answers(**answers))

    def state(self):
        return custom.state(self.L, "hello")


class StateTests(CustomBase):
    def test_fresh_install_is_unchanged(self):
        self.install()
        rec = custom.read_record(self.pdir)
        self.assertEqual(sorted(rec["files"]), ["playbook.json", "run.py"])
        self.assertEqual(rec["defaults"]["GREETING"], "hello")
        self.assertEqual(rec["secret_keys"], ["TOKEN"])
        st = self.state()
        self.assertTrue(st["tracked"])
        self.assertFalse(st["custom"] or st["tuned"])
        rows = json.loads(self.s.aipb("status", "--json").stdout)
        self.assertEqual((rows[0]["custom"], rows[0]["tuned"]), (False, False))
        self.assertNotIn("customized", self.s.aipb("status").stdout)

    def test_config_only_is_tuned_not_custom(self):
        self.install(GREETING="moin", TOKEN="Zq9-secret-tok-1234")
        st = self.state()
        self.assertTrue(st["tuned"] and not st["custom"])
        self.assertEqual([c["key"] for c in st["config_changed"]], ["GREETING"])
        self.assertEqual(st["config_changed"][0]["value"], "moin")
        self.assertIn("- tuned", self.s.aipb("list").stdout)

    def test_edit_add_remove_make_it_custom(self):
        self.install()
        write(os.path.join(self.code, "run.py"), read(os.path.join(self.code, "run.py")) + "\n# mine\n")
        write(os.path.join(self.code, "extra.py"), "print(1)\n")
        write(os.path.join(self.pdir, "notes.txt"), "x")
        for expected_ignored in ("summary.json", "incidents.json", "messages.json"):
            write(os.path.join(self.pdir, expected_ignored), "{}")
        os.makedirs(os.path.join(self.code, "messages"))
        write(os.path.join(self.code, "messages", "tr.json"), "{}")
        st = self.state()
        self.assertTrue(st["custom"])
        self.assertEqual([m["path"] for m in st["files_modified"]], ["run.py"])
        self.assertEqual(sorted(a["path"] for a in st["files_added"]), ["code/extra.py", "notes.txt"])
        self.assertEqual(st["translations"], ["tr"])
        self.assertTrue(st["custom_wording"])
        self.assertEqual(len(st["files_modified"][0]["sha256"]), 64)
        self.assertIn("- customized", self.s.aipb("status").stdout)
        self.assertIn("- customized", self.s.aipb("list").stdout)
        doc = self.s.aipb("doctor")
        self.assertEqual(doc.returncode, 0)
        self.assertIn("info: hello: customized", doc.stdout)
        self.assertTrue(json.loads(self.s.aipb("doctor", "--json").stdout)["ok"])
        os.unlink(os.path.join(self.code, "run.py"))
        self.assertEqual(self.state()["files_removed"], ["run.py"])

    def test_values_hidden_for_secrets_and_addresses(self):
        self.install(GREETING="hi", CHANNELS="telegram,email", TOKEN="Zq9-secret-tok-1234")
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg) + "NOTIFY_EMAIL=bob@private-mail.de\nWEBHOOK_URL=https://x.example.org/h\n"
                               "TOKEN_BACKUP=abc\n")
        st = self.state()
        shown = {c["key"]: c.get("value") for c in st["config_changed"]}
        self.assertEqual(shown["GREETING"], "hi")
        self.assertEqual(shown["CHANNELS"], "telegram,email")
        for k in ("NOTIFY_EMAIL", "WEBHOOK_URL", "TOKEN_BACKUP"):
            self.assertIn(k, shown)
            self.assertIsNone(shown[k], k)
        self.assertNotIn("Zq9-secret", json.dumps(st))

    def test_legacy_install_without_record(self):
        self.install()
        os.unlink(os.path.join(self.pdir, "shipped.json"))
        st = self.state()
        self.assertFalse(st["tracked"] or st["custom"])
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

    def test_uninstall_still_clean(self):
        self.install()
        write(os.path.join(self.code, "extra.py"), "x")
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)


class UpdateKeepsEditsTests(CustomBase):
    def v(self, version, run_py=None):
        d = make_version(self.src, version, migrations=[])
        if run_py is not None:
            write(os.path.join(d, "run.py"), run_py)
        return d

    def test_untouched_files_are_replaced_without_noise(self):
        self.install()
        notes = update.update_playbook(self.v("0.2.0", "print('new')\n"))
        self.assertEqual(read(os.path.join(self.code, "run.py")), "print('new')\n")
        self.assertFalse([n for n in notes if "merge" in n.lower()])
        self.assertFalse(self.state()["custom"])
        self.assertEqual(custom.read_record(self.pdir)["version"], "0.2.0")

    def test_edited_file_is_kept_and_release_saved_as_new(self):
        self.install()
        mine = read(os.path.join(self.code, "run.py")) + "# my change\n"
        write(os.path.join(self.code, "run.py"), mine)
        write(os.path.join(self.code, "extra.py"), "mine\n")
        notes = update.update_playbook(self.v("0.2.0", "print('release 2')\n"))
        self.assertEqual(read(os.path.join(self.code, "run.py")), mine)
        self.assertEqual(read(os.path.join(self.code, "run.py.new")), "print('release 2')\n")
        self.assertEqual(read(os.path.join(self.code, "extra.py")), "mine\n")
        self.assertTrue(any("run.py: NEEDS A MANUAL MERGE" in n for n in notes), notes)
        st = self.state()
        self.assertTrue(st["custom"])
        self.assertEqual(st["pending_merge"], ["run.py"])
        self.assertEqual([a["path"] for a in st["files_added"]], ["code/extra.py"])
        self.assertIn("waiting to be merged", self.s.aipb("doctor").stdout)
        # a second update that does not touch run.py again keeps both the edit and the pending .new
        update.update_playbook(self.v("0.3.0", "print('release 2')\n"))
        self.assertEqual(read(os.path.join(self.code, "run.py")), mine)
        self.assertEqual(self.state()["pending_merge"], ["run.py"])

    def test_edit_kept_when_release_did_not_change_the_file(self):
        self.install()
        mine = read(os.path.join(self.code, "run.py")) + "# my change\n"
        write(os.path.join(self.code, "run.py"), mine)
        update.update_playbook(self.v("0.2.0"))  # release run.py is the fixture's, as shipped
        self.assertEqual(read(os.path.join(self.code, "run.py")), mine)
        self.assertFalse(os.path.exists(os.path.join(self.code, "run.py.new")))

    def test_edited_manifest_uses_release_and_saves_yours(self):
        self.install()
        p = os.path.join(self.code, "playbook.json")
        write(p, read(p).replace('"timeout_seconds": 5', '"timeout_seconds": 9'))
        update.update_playbook(self.v("0.2.0"))
        self.assertEqual(json.loads(read(p))["version"], "0.2.0")
        self.assertIn('"timeout_seconds": 9', read(p + ".mine"))

    def test_legacy_install_keeps_a_copy_of_old_code(self):
        self.install()
        os.unlink(os.path.join(self.pdir, "shipped.json"))
        write(os.path.join(self.code, "run.py"), "legacy edit\n")
        notes = update.update_playbook(self.v("0.2.0", "print('new')\n"))
        self.assertEqual(read(os.path.join(self.pdir, "backup-0.1.0", "code", "run.py")), "legacy edit\n")
        self.assertTrue(any("no record" in n for n in notes))
        self.assertTrue(custom.read_record(self.pdir))

    def test_failed_update_restores_record_and_edits(self):
        self.install()
        mine = read(os.path.join(self.code, "run.py")) + "# mine\n"
        write(os.path.join(self.code, "run.py"), mine)
        before = read(os.path.join(self.pdir, "shipped.json"))
        with mock.patch.dict(os.environ, {"AIPB_TEST_UPDATE_FAIL_AT": "registry"}):
            with self.assertRaises(AipbError):
                update.update_playbook(self.v("0.2.0", "print('r2')\n"))
        self.assertEqual(read(os.path.join(self.code, "run.py")), mine)
        self.assertEqual(json.loads(read(os.path.join(self.pdir, "shipped.json"))), json.loads(before))


class ExportTests(CustomBase):
    PLANTED = {"secret": "Zq9-very-private-value", "ip": "203.0.113.45", "email": "alice.smith@corp-mail.de",
               "tok": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "chan": "chat-987654321-private"}
    HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

    def setUp(self):
        super().setUp()
        P = self.PLANTED
        self.install(GREETING="moin", TOKEN=P["secret"])
        self.s.aipb("channel", "add", "ntfy", "--answers", self.s.answers(NTFY_TOPIC=P["chan"]), check=False)
        run = os.path.join(self.code, "run.py")
        write(run, read(run) + f"\nHOST = '{P['ip']}'  # mail {P['email']} token {P['tok']}\n")
        write(os.path.join(self.code, "extra.py"), "x = 1\n")
        log = os.path.join(self.pdir, "logs", "run.log")
        write(log, "".join(f"line {i}\n" for i in range(60))
              + f"failed for {P['email']} at {P['ip']} key {self.HEX} user {P['secret']}\n")
        self.host = socket.gethostname()

    def test_bundle_contents(self):
        out = self.s.aipb("export").stdout
        self.assertTrue(out.startswith("This file was made locally by `aipb export`. Nothing was sent anywhere."))
        for want in ("aipb core: ", "OS: ", "Python: ", "Scope: user", "Claude Code CLI:",
                     "### hello 0.1.0 (customized)", "edited: run.py  sha256 ", "added: code/extra.py",
                     "setting differs from default: GREETING = moin", "+HOST = ",
                     "*/15 * * * *  aipb run hello  # hello", "## Doctor", "line 59", "## Knowledge base"):
            self.assertIn(want, out, want)
        self.assertNotIn("line 20\n", out, "only the last 30 lines")
        self.assertIn(custom.sha256_file(os.path.join(self.code, "run.py")), out, "our digests survive masking")
        self.assertNotIn(self.s.root, out)
        self.assertNotIn(self.s.home, out)

    def test_no_leaks(self):
        for args in ((), ("--json",)):
            out = self.s.aipb("export", *args).stdout
            for k, leak in self.PLANTED.items():
                self.assertNotIn(leak, out, f"{k} {args}")
            self.assertNotIn(self.HEX, out, "a foreign 64-hex string is a token, not one of our digests")
            if len(self.host) >= 3 and self.host.lower() not in ("localhost", "root", "claude"):
                self.assertNotIn(self.host, out)
            for forbidden in ("corp-mail", "private-mail", "987654321"):
                self.assertNotIn(forbidden, out)
        data = json.loads(self.s.aipb("export", "--json").stdout)
        self.assertEqual(data["playbooks"][0]["files_modified"][0]["path"], "run.py")
        self.assertIn("Nothing was sent anywhere", data["notice"])

    def test_mask_runs_as_last_pass(self):
        write(os.path.join(self.pdir, "logs", "run.log"), "api_key=plainvalue123\npassword: hunter2hunter2\n")
        out = self.s.aipb("export").stdout
        self.assertNotIn("plainvalue123", out)
        self.assertNotIn("hunter2hunter2", out)

    def test_out_file_is_private_and_playbook_filter(self):
        path = os.path.join(self.s.dir, "bundle.md")
        write(path, "old")
        os.chmod(path, 0o644)
        r = self.s.aipb("export", "--out", path, "--playbook", "hello")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertIn("Wrote", r.stdout)
        self.assertNotIn(self.PLANTED["secret"], read(path))
        self.assertTrue(read(path).startswith("This file was made locally"))
        bad = self.s.aipb("export", "--playbook", "nope", check=False)
        self.assertNotEqual(bad.returncode, 0)

    def test_diff_is_capped(self):
        write(os.path.join(self.code, "run.py"), "\n".join(f"changed {i}" for i in range(500)) + "\n")
        out = self.s.aipb("export").stdout
        self.assertIn("more diff lines cut", out)
        self.assertLess(out.count("+changed"), 210)

    def test_unchanged_playbook_and_uninstall_clean(self):
        os.unlink(os.path.join(self.code, "extra.py"))
        shutil.copy(os.path.join(HELLO, "run.py"), os.path.join(self.code, "run.py"))
        self.assertIn("### hello 0.1.0 (tuned)", self.s.aipb("export").stdout)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)


if __name__ == "__main__":
    unittest.main()
