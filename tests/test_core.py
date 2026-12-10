"""Install/uninstall tests in a sandbox. The key promise: after uninstall, nothing is left (empty diff).

Set AIPB_TEST_REAL_CRON=1 (CI containers) to use the real crontab instead of the fake one.
"""
import datetime
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIPB = os.path.join(REPO, "core", "bin", "aipb")
HELLO = os.path.join(REPO, "tests", "fixtures", "hello")
FAKE_CRON = os.path.join(REPO, "tests", "helpers", "fake_crontab")
REAL_CRON = os.environ.get("AIPB_TEST_REAL_CRON") == "1"
if REAL_CRON and not (os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")):
    # Real-crontab mode rewrites the current user's crontab. Never allow it on a real machine.
    raise SystemExit("AIPB_TEST_REAL_CRON=1 is only allowed inside a container.")


def read(p, mode="r"):
    with open(p, mode) as f:
        return f.read()


def write(p, text):
    with open(p, "w") as f:
        f.write(text)


def drop_dead_sandboxes(crontab: str) -> str:
    """The real crontab is shared by every test: drop lines that belong to a sandbox that no longer exists."""
    keep = []
    for line in crontab.splitlines(True):
        m = re.search(r"[^\s=:'\"]*/aipb-test-[A-Za-z0-9_]+", line)
        if not m or os.path.isdir(m.group(0)):
            keep.append(line)
    return "".join(keep)


class Sandbox:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="aipb-test-")
        self.home = os.path.join(self.dir, "home")
        self.root = os.path.join(self.dir, "opt", "ai-playbooks")
        self.bindir = os.path.join(self.dir, "usr-local-bin")
        self.cronfile = os.path.join(self.dir, "crontab.txt")
        self.answers_file = os.path.join(self.dir, "answers.env")
        for d in (self.home, os.path.join(self.dir, "opt"), self.bindir):
            os.makedirs(d)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AIPB_")}
        self.env.update(HOME=self.home, AIPB_ROOT=self.root, AIPB_BIN_DIR=self.bindir, AIPB_TEST="1",
                        PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.path.join(self.root, "core", "lib"))
        if REAL_CRON:
            self.original_crontab = drop_dead_sandboxes(self.crontab())
            self._write_real_crontab(self.original_crontab)
        else:
            self.env.update(AIPB_CRONTAB=FAKE_CRON, FAKE_CRONTAB_FILE=self.cronfile)

    def aipb(self, *args, env=None, check=True):
        """Run aipb. Test shortcut for installs: a `CHANNELS=a,b` line in the answers file does not go to the
        playbook (v0.4 removed that setting); it is cut out and, after a successful install, becomes that
        playbook's delivery route (mode on). Same effect as the delivery step, without a channel check."""
        route = None
        if args and args[0] == "install" and "--answers" in args:
            route = self._take_channels(args[args.index("--answers") + 1])
        e = dict(self.env, **(env or {}))
        r = subprocess.run([sys.executable, AIPB, *args], env=e, capture_output=True, text=True, timeout=60)
        if check and r.returncode != 0:
            raise AssertionError(f"aipb {' '.join(args)} failed rc={r.returncode}\n{r.stdout}\n{r.stderr}")
        if route and r.returncode == 0:
            with open(os.path.join(args[1], "playbook.json")) as f:
                self.set_route(json.load(f)["id"], route)
        return r

    @staticmethod
    def _take_channels(path):
        if not os.path.isfile(path):
            return None
        lines = open(path).read().splitlines(keepends=True)
        got = [l.split("=", 1)[1].strip() for l in lines if l.startswith("CHANNELS=")]
        if got:
            open(path, "w").write("".join(l for l in lines if not l.startswith("CHANNELS=")))
        return got[0] if got and got[0] else None

    def set_route(self, pid, channels, mode="on"):
        """Write a delivery route straight into config/delivery.json (no channel check)."""
        path = os.path.join(self.root, "config", "delivery.json")
        d = json.load(open(path)) if os.path.exists(path) else {"schema": 1, "routes": {}, "bundles": {}}
        d["routes"][pid] = {"mode": mode, "channels": [c for c in channels.split(",") if c], "kind": "alert"}
        with open(path, "w") as f:
            json.dump(d, f)

    def crontab(self) -> str:
        if REAL_CRON:
            r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
            return r.stdout if r.returncode == 0 else ""
        return read(self.cronfile) if os.path.exists(self.cronfile) else ""

    def set_crontab(self, text: str):
        if REAL_CRON:
            subprocess.run(["crontab", "-"], input=text, text=True, check=True)
        else:
            with open(self.cronfile, "w") as f:
                f.write(text)

    def snapshot(self) -> dict:
        snap = {}
        for base, dirs, files in os.walk(self.dir):
            for name in dirs + files:
                p = os.path.join(base, name)
                if p in (self.cronfile, self.answers_file):
                    continue
                st = os.lstat(p)
                rel = os.path.relpath(p, self.dir)
                if stat.S_ISLNK(st.st_mode):
                    snap[rel] = ("link", os.readlink(p))
                elif stat.S_ISDIR(st.st_mode):
                    snap[rel] = ("dir", stat.S_IMODE(st.st_mode))
                else:
                    snap[rel] = ("file", stat.S_IMODE(st.st_mode), read(p, "rb"))
        snap["<crontab>"] = self.crontab()
        return snap

    def answers(self, **kv) -> str:
        with open(self.answers_file, "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in kv.items()))
        return self.answers_file

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        if REAL_CRON:  # after the folder is gone, so no line of this sandbox survives
            self._write_real_crontab(drop_dead_sandboxes(self.original_crontab))

    @staticmethod
    def _write_real_crontab(text: str):
        if text.strip():
            subprocess.run(["crontab", "-"], input=text, text=True, check=True)
        else:
            subprocess.run(["crontab", "-r"], capture_output=True)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()

    def tearDown(self):
        self.s.cleanup()

    def assertClean(self, before):
        after = self.s.snapshot()
        self.assertEqual(sorted(set(after) ^ set(before)), [], "files added or removed")
        self.assertEqual(after, before)
        self.s.aipb("doctor", "--verify-clean")

    # --- the main promise --------------------------------------------------------------------

    def test_full_cycle_leaves_no_trace(self):
        self.s.set_crontab("# my own job\n0 1 * * * /usr/bin/true\n")
        before = self.s.snapshot()

        self.s.aipb("init", "--scope", "user")
        self.assertTrue(os.path.islink(os.path.join(self.s.home, ".claude", "skills", "ai-playbooks")))
        self.assertTrue(os.path.islink(os.path.join(self.s.bindir, "aipb")))
        self.s.aipb("install", HELLO, "--answers",
                    self.s.answers(GREETING="hi", HISTORY="summary", TOKEN="s3cr3t-value"))
        cron = self.s.crontab()
        self.assertIn("# ai-playbook:hello", cron)
        self.assertIn("# ai-playbook:core-gc", cron)
        self.assertIn("0 1 * * * /usr/bin/true", cron)

        self.s.aipb("run", "hello")
        state = json.loads(read(os.path.join(self.s.root, "playbooks", "hello", "state.json")))
        self.assertEqual(state["greeting"], "hi")
        self.assertTrue(os.listdir(os.path.join(self.s.root, "playbooks", "hello", "data")))
        self.assertIn("hello", self.s.aipb("list").stdout)
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

        r = self.s.aipb("uninstall", "hello", check=False)
        self.assertNotEqual(r.returncode, 0, "must refuse to delete data without --data")
        self.assertIn("--data", r.stderr)
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.assertNotIn("ai-playbook:hello", self.s.crontab())
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertClean(before)

    def test_crash_during_install_still_uninstalls_cleanly(self):
        before = self.s.snapshot()
        self.s.aipb("init", "--scope", "user")
        r = self.s.aipb("install", HELLO, env={"AIPB_TEST_CRASH_AT": "schedule"}, check=False)
        self.assertEqual(r.returncode, 99)
        self.assertNotIn("hello", self.s.aipb("list").stdout)
        self.assertIn("half-finished", self.s.aipb("doctor", check=False).stdout)
        self.s.aipb("uninstall", "hello", "--data", "delete")
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertClean(before)

    def test_crash_during_init_still_uninstalls_cleanly(self):
        before = self.s.snapshot()
        r = self.s.aipb("init", "--scope", "user", env={"AIPB_TEST_CRASH_AT": "symlink"}, check=False)
        self.assertEqual(r.returncode, 99)
        self.assertIn("half-finished", self.s.aipb("preflight", "--json").stdout)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertClean(before)

    def test_crash_during_init_then_init_again_completes(self):
        self.s.aipb("init", "--scope", "user", env={"AIPB_TEST_CRASH_AT": "schedule"}, check=False)
        self.s.aipb("init", "--scope", "user")
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

    # --- idempotency and safety ----------------------------------------------------------------

    def test_init_and_install_are_idempotent(self):
        self.s.aipb("init", "--scope", "user")
        self.assertIn("already installed", self.s.aipb("init", "--scope", "user").stdout)
        self.s.aipb("install", HELLO)
        self.assertIn("already installed", self.s.aipb("install", HELLO).stdout)
        self.assertEqual(self.s.crontab().count("# ai-playbook:hello"), 1)

    def test_refuses_foreign_root(self):
        os.makedirs(self.s.root)
        write(os.path.join(self.s.root, "important.txt"), "not ours")
        r = self.s.aipb("init", "--scope", "user", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not created by AI Playbooks", r.stderr)
        r = self.s.aipb("uninstall", "--all", "--data", "delete", check=False)
        self.assertTrue(os.path.exists(os.path.join(self.s.root, "important.txt")))

    def test_existing_skill_path_is_not_overwritten(self):
        p = os.path.join(self.s.home, ".claude", "skills", "ai-playbooks")
        os.makedirs(p)
        r = self.s.aipb("init", "--scope", "user", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not our link", r.stderr)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertTrue(os.path.isdir(p), "user's folder must survive")

    def test_unknown_answer_key_is_rejected(self):
        self.s.aipb("init", "--scope", "user")
        r = self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETNG="typo"), check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("GREETNG", r.stderr)

    def test_autonomy_above_playbook_maximum_is_rejected(self):
        # hello has autonomy_max 0 and no AUTONOMY question, so use server-watch (max 2)
        sw = os.path.join(REPO, "playbooks", "server-watch")
        self.s.aipb("init", "--scope", "user")
        r = self.s.aipb("install", sw, "--answers", self.s.answers(AUTONOMY="3"), check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AUTONOMY", r.stderr)
        r = self.s.aipb("install", sw, "--answers", self.s.answers(AUTONOMY="1"), check=False)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_orphan_schedule_detected_and_fixed(self):
        self.s.aipb("init", "--scope", "user")
        self.s.set_crontab(self.s.crontab() + "* * * * * /bin/true # ai-playbook:ghost\n")
        r = self.s.aipb("doctor", check=False)
        self.assertEqual(r.returncode, 3)
        self.assertIn("orphan schedule", r.stdout)
        self.s.aipb("doctor", "--fix-orphans")
        self.assertNotIn("ghost", self.s.crontab())
        self.assertIn("core-gc", self.s.crontab())

    # --- data and secrets ----------------------------------------------------------------------

    def test_secrets_are_private_and_not_logged(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(TOKEN="s3cr3t-value"))
        sec = os.path.join(self.s.root, "secrets", "hello.env")
        self.assertEqual(stat.S_IMODE(os.stat(sec).st_mode), 0o600)
        self.s.aipb("run", "hello")
        pdir = os.path.join(self.s.root, "playbooks", "hello")
        for base, _, files in os.walk(pdir):
            for f in files:
                self.assertNotIn(b"s3cr3t-value", read(os.path.join(base, f), "rb"), f)

    def test_history_none_stores_nothing(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO)
        self.s.aipb("run", "hello")
        self.assertEqual(os.listdir(os.path.join(self.s.root, "playbooks", "hello", "data")), [])
        self.s.aipb("uninstall", "hello")  # no data → no --data needed

    def test_archive_keeps_a_copy(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(HISTORY="summary"))
        self.s.aipb("run", "hello")
        self.s.aipb("uninstall", "hello", "--data", "archive")
        tars = [f for f in os.listdir(self.s.home) if f.endswith(".tar.gz")]
        self.assertEqual(len(tars), 1)
        names = tarfile.open(os.path.join(self.s.home, tars[0])).getnames()
        self.assertTrue(any(n.startswith("hello/data/") for n in names))

    def test_gc_applies_retention(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(HISTORY="summary"))
        ddir = os.path.join(self.s.root, "playbooks", "hello", "data")
        old = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
        write(os.path.join(ddir, f"{old}.jsonl"), "{}\n")
        self.s.aipb("run", "hello")
        out = self.s.aipb("gc").stdout
        self.assertIn(old, out)
        self.assertEqual(len(os.listdir(ddir)), 1)

    def test_gc_applies_size_cap(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO, "--answers", self.s.answers(HISTORY="summary"))
        ddir = os.path.join(self.s.root, "playbooks", "hello", "data")
        for i in range(3):  # 3 x 600 KB, cap is 1 MB
            day = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
            write(os.path.join(ddir, f"{day}.jsonl"), "x" * 600 * 1024)
        self.s.aipb("gc")
        total = sum(os.path.getsize(os.path.join(ddir, f)) for f in os.listdir(ddir))
        self.assertLessEqual(total, 1024 * 1024)
        self.assertIn(f"{datetime.date.today().isoformat()}.jsonl", os.listdir(ddir), "newest kept")

    # --- running ------------------------------------------------------------------------------

    def test_run_failure_and_timeout_are_recorded(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO)
        r = self.s.aipb("run", "hello", env={"HELLO_EXIT": "3"}, check=False)
        self.assertEqual(r.returncode, 3)
        r = self.s.aipb("run", "hello", env={"HELLO_SLEEP": "8"}, check=False)
        self.assertEqual(r.returncode, 124)
        last = json.loads(read(os.path.join(self.s.root, "playbooks", "hello", "last_run.json")))
        self.assertTrue(last["timed_out"])
        self.assertIn("timed out", read(os.path.join(self.s.root, "playbooks", "hello", "logs", "run.log")))

    def test_cron_line_is_self_contained(self):
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("install", HELLO)
        line = [l for l in self.s.crontab().splitlines() if l.endswith("# ai-playbook:hello")][0]
        self.assertTrue(line.startswith("*/15 * * * * HOME="))
        self.assertIn("PATH=", line)
        self.assertIn(f"AIPB_ROOT={self.s.root}", line)
        self.assertIn(" run hello ", line)


if __name__ == "__main__":
    unittest.main()
