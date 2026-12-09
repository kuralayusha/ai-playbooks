"""playbook.json schedule_if / approvals_if (DESIGN.md §13, §18) and root_data_shared (§7, §8).
Real `aipb` runs in a sandbox with a fake crontab; the library calls run in-process on the same sandbox."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from test_core import HELLO, REPO, Sandbox, read, write

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import manager, update  # noqa: E402
from aipb.util import AipbError  # noqa: E402

COND = {"SEND": "on", "schedule": {"cron": "* * * * *"}}


def make(base, pid="hello", version="0.1.0", **extra):
    """The hello fixture with a SEND question and the given manifest fields (schedule is replaced)."""
    d = os.path.join(base, f"{pid}-{version}")
    shutil.copytree(HELLO, d)
    m = json.loads(read(os.path.join(HELLO, "playbook.json")))
    m.pop("schedule")
    m.update(id=pid, version=version, core_min="0.2.2", **extra)
    m["questions"].append({"key": "SEND", "default": "off", "required": False})
    write(os.path.join(d, "playbook.json"), json.dumps(m, indent=2))
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.src = tempfile.mkdtemp(prefix="aipb-src-")
        self.s.aipb("init", "--scope", "user")
        self.before = self.s.snapshot()
        self.env = mock.patch.dict(os.environ, self.s.env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.s.cleanup()
        shutil.rmtree(self.src, ignore_errors=True)

    def cron(self):
        return self.s.crontab()


class Conditionals(Base):
    def install(self, send, **extra):
        d = make(self.src, schedule_if=COND, approvals_if={"SEND": "on"}, **extra)
        self.s.aipb("install", d, "--answers", self.s.answers(SEND=send))
        return d

    def test_condition_off_installs_neither_and_uninstalls_clean(self):
        self.install("off")
        self.assertNotIn("ai-playbook:hello", self.cron())
        self.assertNotIn("core-poll", self.cron())
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)

    def test_condition_on_installs_both_and_uninstalls_clean(self):
        self.install("ON")  # compared trimmed and case-insensitive
        self.assertIn("* * * * * ", self.cron())
        self.assertIn("ai-playbook:hello", self.cron())
        self.assertIn("ai-playbook:core-poll", self.cron())
        self.assertEqual(self.s.aipb("doctor").returncode, 0)
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)

    def test_reconfigure_adds_and_removes_and_stays_clean(self):
        self.install("off")
        notes = manager.reconfigure("hello", {"SEND": "on"})
        self.assertIn("schedule added: * * * * *", notes)
        self.assertIn("ai-playbook:hello", self.cron())
        self.assertIn("ai-playbook:core-poll", self.cron())
        self.assertEqual(manager.doctor(), [])
        manager.reconfigure("hello", {"SEND": "off"})
        self.assertNotIn("ai-playbook:hello", self.cron())
        self.assertNotIn("core-poll", self.cron())
        self.assertEqual(manager.doctor(), [])
        manager.reconfigure("hello", {"SEND": "on"})
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)

    def test_reconfigure_refuses_unknown_and_secret_keys(self):
        self.install("off")
        for key in ("NOPE", "TOKEN"):
            with self.assertRaises(AipbError):
                manager.reconfigure("hello", {key: "x"})

    def test_update_reevaluates_with_the_settings(self):
        self.install("off")
        cfg = os.path.join(self.s.root, "playbooks", "hello", "config.env")
        write(cfg, read(cfg).replace("SEND=off", "SEND=on"))  # e.g. edited by hand since install
        update.update_playbook(make(self.src, version="0.2.0", schedule_if=COND, approvals_if={"SEND": "on"}))
        self.assertIn("ai-playbook:hello", self.cron())
        self.assertIn("ai-playbook:core-poll", self.cron())
        write(cfg, read(cfg).replace("SEND=on", "SEND=off"))
        update.update_playbook(make(self.src, version="0.3.0", schedule_if=COND, approvals_if={"SEND": "on"}))
        self.assertNotIn("ai-playbook:hello", self.cron())
        self.assertNotIn("core-poll", self.cron())
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.before)

    def test_update_from_unconditional_to_conditional_drops_the_line(self):
        d = make(self.src, schedule={"cron": "*/5 * * * *"})
        self.s.aipb("install", d, "--answers", self.s.answers(SEND="off"))
        self.assertIn("ai-playbook:hello", self.cron())
        update.update_playbook(make(self.src, version="0.2.0", schedule_if=COND))
        self.assertNotIn("ai-playbook:hello", self.cron())

    def test_manifest_validation(self):
        bad = [dict(schedule_if={"SEND": "on"}),                                   # no schedule
               dict(schedule_if={"schedule": {"cron": "* * * * *"}}),              # no condition
               dict(schedule_if={"NOPE": "on", "schedule": {"cron": "* * * * *"}}),  # unknown key
               dict(schedule_if={"TOKEN": "x", "schedule": {"cron": "* * * * *"}}),  # secret key
               dict(schedule_if={"SEND": "on", "schedule": {"cron": "* * *"}}),
               dict(schedule_if=COND, schedule={"cron": "* * * * *"}),             # both
               dict(approvals_if={}), dict(approvals_if={"SEND": 1}),
               dict(approvals_if={"SEND": "on"}, approvals=True)]
        for i, extra in enumerate(bad):
            d = make(self.src, version=f"0.{i + 1}.0", **extra)
            with self.assertRaises(AipbError, msg=str(extra)):
                manager.load_manifest(d)

    def test_effective_and_catalog(self):
        m = manager.load_manifest(make(self.src, schedule_if=COND, approvals_if={"SEND": "on"}))
        self.assertNotIn("schedule", manager.effective(m, {"SEND": "off"}))
        self.assertEqual(manager.effective(m, {"SEND": "on"})["schedule"], {"cron": "* * * * *"})
        self.assertIs(manager.effective(m, {"SEND": "on"})["approvals"], True)
        self.assertIs(manager.effective(m, {})["approvals"], False)
        from aipb import catalog
        self.assertEqual(catalog.entry(m)["id"], "hello")


class SharedRootData(Base):
    """root_data_shared: config/shared.json is kept until the last playbook that declares it goes."""

    def setUp(self):
        super().setUp()
        for pid in ("alpha", "beta"):
            self.s.aipb("install", make(self.src, pid=pid, root_data_shared=["config/shared.json"]),
                        "--answers", self.s.answers(SEND="off"))
        self.shared = os.path.join(self.s.root, "config", "shared.json")

    def test_not_last_keeps_the_file_without_asking(self):
        write(self.shared, '{"a": 1}')
        self.s.aipb("uninstall", "alpha", "--data", "delete")
        self.assertEqual(read(self.shared), '{"a": 1}')
        self.s.aipb("uninstall", "beta", "--data", "delete")  # the last one: deletes it
        self.assertFalse(os.path.exists(self.shared))
        self.assertEqual(self.s.snapshot(), self.before)

    def test_not_last_needs_no_data_flag_for_it(self):
        write(self.shared, '{"a": 1}')
        r = self.s.aipb("uninstall", "alpha", check=False)  # alpha has no own data
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(self.shared))

    def test_last_asks_and_archive_keeps_a_copy(self):
        self.s.aipb("uninstall", "alpha", "--data", "delete")
        write(self.shared, '{"a": 1}')
        r = self.s.aipb("uninstall", "beta", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("config/shared.json", r.stderr)
        self.assertTrue(os.path.exists(self.shared))
        self.s.aipb("uninstall", "beta", "--data", "archive")
        self.assertFalse(os.path.exists(self.shared))
        import tarfile
        arch = [f for f in os.listdir(self.s.home) if f.startswith("ai-playbooks-beta-")]
        self.assertEqual(len(arch), 1)
        with tarfile.open(os.path.join(self.s.home, arch[0])) as t:
            self.assertIn("beta/root/config/shared.json", t.getnames())
        os.unlink(os.path.join(self.s.home, arch[0]))

    def test_empty_or_missing_file_is_no_data(self):
        self.s.aipb("uninstall", "alpha")
        self.s.aipb("uninstall", "beta")
        self.assertEqual(self.s.snapshot(), self.before)


if __name__ == "__main__":
    unittest.main()
