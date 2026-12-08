"""Playbook and core updates: config kept, migrations applied, failures restored, downgrades refused,
and the clean-uninstall promise still holds after an update."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from test_core import HELLO, REPO, Sandbox, read, write

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import update  # noqa: E402
from aipb.util import AipbError  # noqa: E402

MIGRATION = {"from": "0.1.0", "rename": {"OLD_KEY": "NEW_KEY"}, "set_defaults": {"LANGUAGE": "en"},
             "remove": ["OBSOLETE"]}


def make_version(base_dir, version, cron="*/30 * * * *", migrations=None):
    """A copy of the hello fixture with another version, schedule and migrations."""
    d = os.path.join(base_dir, f"hello-{version}")
    shutil.copytree(HELLO, d)
    m = json.loads(read(os.path.join(HELLO, "playbook.json")))
    m["version"] = version
    if cron:
        m["schedule"] = {"cron": cron}
    else:
        m.pop("schedule", None)
    if migrations is not None:
        m["migrations"] = migrations
    write(os.path.join(d, "playbook.json"), json.dumps(m, indent=2))
    return d


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.src = tempfile.mkdtemp(prefix="aipb-src-")  # outside the snapshot
        self.before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        self.env = mock.patch.dict(os.environ, self.s.env, clear=True)
        self.env.start()
        self.pdir = os.path.join(self.s.root, "playbooks", "hello")
        self.v2 = make_version(self.src, "0.2.0", migrations=[MIGRATION])

    def tearDown(self):
        self.env.stop()
        self.s.cleanup()
        shutil.rmtree(self.src, ignore_errors=True)

    def install_old(self):
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi", HISTORY="summary", TOKEN="tok-1234"))
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg) + "OLD_KEY=kept-value\nOBSOLETE=1\n")  # the 0.1.0 schema in this test
        write(os.path.join(self.pdir, "RULES.md"), "my rules\n")
        self.s.aipb("run", "hello")

    def version(self):
        return json.loads(read(os.path.join(self.pdir, "code", "playbook.json")))["version"]

    def registry_version(self):
        return json.loads(read(os.path.join(self.s.root, "registry.json")))["playbooks"]["hello"]["version"]

    def cron_lines(self):
        return [l for l in self.s.crontab().splitlines() if l.endswith("# ai-playbook:hello")]

    def assertUninstallClean(self):
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")
        after = self.s.snapshot()
        self.assertEqual(sorted(set(after) ^ set(self.before)), [], "files added or removed")
        self.assertEqual(after, self.before)

    # --- happy path -----------------------------------------------------------------------------

    def test_update_keeps_config_migrates_and_uninstalls_cleanly(self):
        self.install_old()
        old_cfg = read(os.path.join(self.pdir, "config.env"))
        state = read(os.path.join(self.pdir, "state.json"))

        notes = update.update_playbook(self.v2)
        self.assertIn("updated hello 0.1.0 → 0.2.0", notes)
        cfg = dict(l.split("=", 1) for l in read(os.path.join(self.pdir, "config.env")).splitlines())
        self.assertEqual(cfg["GREETING"], "hi", "user setting kept")
        self.assertEqual(cfg["HISTORY"], "summary")
        self.assertEqual(cfg["NEW_KEY"], "kept-value", "renamed")
        self.assertEqual(cfg["LANGUAGE"], "en", "default added")
        self.assertNotIn("OLD_KEY", cfg)
        self.assertNotIn("OBSOLETE", cfg)
        self.assertEqual(read(os.path.join(self.pdir, "RULES.md")), "my rules\n")
        self.assertEqual(read(os.path.join(self.pdir, "state.json")), state)
        bdir = os.path.join(self.pdir, "backup-0.1.0")
        self.assertEqual(read(os.path.join(bdir, "config.env")), old_cfg)
        self.assertEqual(sorted(os.listdir(bdir)), ["RULES.md", "config.env", "state.json"])
        self.assertFalse(os.path.exists(os.path.join(self.pdir, ".code-old")))

        self.assertEqual((self.version(), self.registry_version()), ("0.2.0", "0.2.0"))
        lines = self.cron_lines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("*/30 * * * * "))
        self.assertIn("All good.", self.s.aipb("doctor").stdout)
        self.s.aipb("run", "hello")
        self.assertIn("already installed", update.update_playbook(self.v2)[0])

        self.assertUninstallClean()

    def test_update_that_removes_schedule_and_core_update_still_uninstall_cleanly(self):
        self.install_old()
        update.update_playbook(make_version(self.src, "0.3.0", cron=None))
        self.assertEqual(self.cron_lines(), [])
        self.assertIn("All good.", self.s.aipb("doctor").stdout)

        core2 = os.path.join(self.src, "core")
        shutil.copytree(os.path.join(REPO, "core"), core2)
        with open(os.path.join(REPO, "core", "VERSION")) as f:
            current = f.read().strip()
        major, minor, patch = (int(x) for x in current.split("."))
        newer = f"{major}.{minor + 1}.{patch}"
        write(os.path.join(core2, "VERSION"), newer + "\n")
        self.assertEqual(update.update_core(core2), [f"updated core {current} → {newer}"])
        self.assertEqual(read(os.path.join(self.s.root, "core", "VERSION")).strip(), newer)
        self.assertEqual(json.loads(read(os.path.join(self.s.root, "registry.json")))["core_version"], newer)
        self.assertIn("All good.", self.s.aipb("doctor").stdout)
        self.assertIn("hello", self.s.aipb("list").stdout)

        with self.assertRaises(AipbError):  # back to the repo version is a downgrade
            update.update_core(os.path.join(REPO, "core"))
        self.assertUninstallClean()

    # --- failures -------------------------------------------------------------------------------

    def test_failed_update_restores_everything(self):
        self.install_old()
        files = {f: read(os.path.join(self.pdir, f)) for f in ("config.env", "RULES.md", "state.json")}
        cron = self.s.crontab()
        for step in ("code", "migrate", "schedule", "registry"):
            with mock.patch.dict(os.environ, {"AIPB_TEST_UPDATE_FAIL_AT": step}):
                with self.assertRaises(AipbError) as cm:
                    update.update_playbook(self.v2)
            self.assertIn("Restored 0.1.0", cm.exception.message, step)
            self.assertEqual((self.version(), self.registry_version()), ("0.1.0", "0.1.0"), step)
            self.assertEqual({f: read(os.path.join(self.pdir, f)) for f in files}, files, step)
            self.assertEqual(self.s.crontab(), cron, step)
            self.assertFalse({".code-new", ".code-old"} & set(os.listdir(self.pdir)), step)

        bad = make_version(self.src, "0.4.0", migrations=[{"from": "0.1.0", "set_defaults": {"X": "a\nb"}}])
        with self.assertRaises(AipbError):
            update.update_playbook(bad)
        self.assertEqual(read(os.path.join(self.pdir, "config.env")), files["config.env"])
        self.assertEqual(self.s.crontab(), cron)

        with self.assertRaises(AipbError):  # rejected before anything changes
            update.update_playbook(make_version(self.src, "0.5.0", migrations=[{"rename": {"A": "B"}}]))

        self.assertIn("All good.", self.s.aipb("doctor").stdout)
        self.assertUninstallClean()

    def test_downgrade_refused_unless_allowed(self):
        self.s.aipb("install", self.v2)
        with self.assertRaises(AipbError) as cm:
            update.update_playbook(HELLO)
        self.assertIn("older", cm.exception.message)
        self.assertEqual(self.version(), "0.2.0")
        update.update_playbook(HELLO, allow_downgrade=True)
        self.assertEqual((self.version(), self.registry_version()), ("0.1.0", "0.1.0"))
        self.assertTrue(self.cron_lines()[0].startswith("*/15 * * * * "))
        self.assertUninstallClean()

    def test_not_installed(self):
        with self.assertRaises(AipbError):
            update.update_playbook(self.v2)

    def test_migration_selection_and_order(self):
        migs = [{"from": "0.0.9", "set_defaults": {"A": "x"}},
                {"from": "0.1.0", "rename": {"A": "B"}},
                {"from": "0.2.0", "set_defaults": {"C": "1"}},
                {"from": "0.3.0", "remove": ["B"]}]
        todo = update.applicable(migs, "0.1.0", "0.3.0")
        self.assertEqual([m["from"] for m in todo], ["0.1.0", "0.2.0"])
        cfg = {"A": "keep", "Z": "1"}
        for mg in todo:
            cfg, _ = update.apply_migration(cfg, mg)
        self.assertEqual(list(cfg.items()), [("B", "keep"), ("Z", "1"), ("C", "1")])


if __name__ == "__main__":
    unittest.main()
