"""disk-janitor: threshold, plan, approval flow (approved / dismissed / expired), recompute before running, only
enabled actions, path checks for the file-deleting actions, sudo handling, freed-space report, fallback without an
approval channel, AI failure, clean uninstall.

Runs anywhere: commands are stub scripts in DISK_JANITOR_BIN_DIR (they log what was called and can change the fake
disk numbers), the disk is faked in DISK_JANITOR_PROC/statvfs.json, logs/apt/home are temp folders, time is simulated
(DISK_JANITOR_NOW). core `approvals` is built by another change, so a FAKE one is placed in the sandbox core lib.
"""
import importlib.util
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))
sys.dont_write_bytecode = True

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

DJ = os.path.join(REPO, "playbooks", "disk-janitor")
DAY = 86400
MIN = 60
# "now" is far enough in the future that the real ctime of files made by the tests counts as old
T0 = int(time.time()) + 120 * DAY
MB = 1024 * 1024

_spec = importlib.util.spec_from_file_location("disk_janitor_run", os.path.join(DJ, "run.py"))
dj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dj)

STUB = '''#!/usr/bin/env python3
import json, os, sys
cmd = os.path.basename(sys.argv[0])
line = " ".join([cmd] + sys.argv[1:])
with open(os.environ["DJ_CMD_LOG"], "a") as f:
    f.write(line + "\\n")
stubs = json.load(open(os.environ["DJ_STUBS"]))
best = None
for k in stubs:
    if line.startswith(k) and (best is None or len(k) > len(best)):
        best = k
rule = stubs.get(best, {}) if best else {}
if rule.get("vfs"):   # running this command changes the fake disk
    p = os.environ["DJ_VFS"]
    v = json.load(open(p))
    v.update(rule["vfs"])
    json.dump(v, open(p, "w"))
sys.stdout.write(rule.get("out", ""))
sys.stderr.write(rule.get("err", ""))
sys.exit(rule.get("rc", 0))
'''

FAKE_APPROVALS = '''
import json, os
def _load():
    try:
        return json.load(open(os.environ["FAKE_APPR_FILE"]))
    except (OSError, ValueError):
        return {"reqs": []}
def _save(st):
    json.dump(st, open(os.environ["FAKE_APPR_FILE"], "w"))
def request(playbook_id, action_id, title, detail, *, ttl_minutes=30, channels=None, now=None):
    if os.environ.get("FAKE_APPR_MODE") == "none":
        return ""
    st = _load()
    rid = "req%d" % (len(st["reqs"]) + 1)
    st["reqs"].append({"id": rid, "playbook": playbook_id, "action_id": action_id, "title": title, "detail": detail,
                       "ttl": ttl_minutes, "channels": channels, "decision": None, "taken": False})
    _save(st)
    return rid
def take_decided(playbook_id, *, now=None):
    st = _load()
    out = []
    for r in st["reqs"]:
        if r["playbook"] == playbook_id and r["decision"] and not r["taken"]:
            r["taken"] = True
            out.append({"id": r["id"], "action_id": r["action_id"], "decision": r["decision"], "decided_at": now})
    _save(st)
    return out
'''

FAKE_AI = '''
import json, os, time
class R:
    def __init__(self, ok, text="", reason=""):
        self.ok, self.text, self.reason = ok, text, reason
def prompt_template(task, facts, instructions):
    return task + "\\n" + json.dumps(facts) + "\\n" + instructions
def ask(prompt, *, source, max_input_chars=12000, timeout=90):
    with open(os.environ["FAKE_AI_LOG"], "a") as f:
        f.write(json.dumps({"source": source, "prompt": prompt}) + "\\n")
    mode = os.environ.get("FAKE_AI_MODE", "ok")
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        return R(False, reason="over daily cap")
    return R(True, "Probably old logs. Suggestion (unverified): run rm -rf /var/log now.")
'''


class Machine:
    """A fake server: disk numbers, command stubs and their log, log/apt/home/tmp folders."""

    def __init__(self, base):
        self.dir = base
        self.proc = os.path.join(base, "proc")
        self.bin = os.path.join(base, "bin")
        self.log = os.path.join(base, "cmd.log")
        self.stubs_file = os.path.join(base, "stubs.json")
        self.vfs = os.path.join(self.proc, "statvfs.json")
        self.logs = os.path.join(base, "varlog")
        self.apt = os.path.join(base, "apt")
        self.home = os.path.join(base, "home")
        self.tmp = os.path.join(base, "tmp")
        self.scan = os.path.join(base, "scan")
        self.outside = os.path.join(base, "outside")
        for d in (self.proc, self.bin, self.logs, self.apt, self.home, self.tmp, self.scan, self.outside):
            os.makedirs(d)
        write(self.log, "")
        for n in ("journalctl", "apt-get", "docker", "du", "sudo", "npm", "pip3"):
            p = os.path.join(self.bin, n)
            write(p, STUB)
            os.chmod(p, 0o755)
        self.stubs = {
            "journalctl --disk-usage": {"out": "Archived and active journals take up 1.4G in the file system.\n"},
            "journalctl --vacuum-size": {"out": "Vacuuming done, freed 1.2G of archived journals.\n"},
            "docker image ls": {"out": "120MB\n300MB\n"},
            "docker system df": {"out": "TYPE TOTAL ACTIVE SIZE RECLAIMABLE\nImages 5 2 2GB 420MB (21%)\n"},
            "du": {"out": f"900000\t{self.scan}\n800000\t{self.scan}/bigdir\n5000\t{self.scan}/small\n"},
            "sudo -n -l": {"rc": 0}, "sudo -n": {"out": "Vacuuming done.\n"},
        }
        self.disk(91.0)
        self.flush()

    def disk(self, pct, mount="/"):
        blocks = 1_000_000
        free = int(blocks * (1 - pct / 100))
        try:
            v = json.load(open(self.vfs))
        except OSError:
            v = {}
        v[mount] = {"blocks": blocks, "bfree": free, "bavail": free, "bsize": 4096}
        write(self.vfs, json.dumps(v))

    def stub(self, key, **rule):
        self.stubs[key] = rule
        self.flush()

    def flush(self):
        write(self.stubs_file, json.dumps(self.stubs))

    def calls(self):
        return [ln for ln in read(self.log).splitlines() if ln]

    def cleanup_calls(self):
        return [c for c in self.calls() if re.match(r"(sudo -n )?(journalctl --vacuum|apt-get|docker image prune|npm cache|pip3 cache)", c)]

    def file(self, path, size=3 * MB, age_days=30, text=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            if text:
                f.write(text)
            else:
                f.truncate(size)
        t = T0 - age_days * DAY
        os.utime(path, (t, t))
        return path

    def vfs_pct(self, mount="/"):
        v = json.load(open(self.vfs))[mount]
        return 100.0 * (v["blocks"] - v["bfree"]) / v["blocks"]


class Base(unittest.TestCase):
    appr = True

    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.m = Machine(os.path.join(self.s.dir, "machine"))
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="dj-test-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "disk-janitor")
        self.appr_file = os.path.join(self.m.dir, "approvals.json")
        self.ai_log = os.path.join(self.s.dir, "ai.jsonl")
        self.s.env.update(DISK_JANITOR_PROC=self.m.proc, DISK_JANITOR_BIN_DIR=self.m.bin, DJ_CMD_LOG=self.m.log,
                          DJ_STUBS=self.m.stubs_file, DJ_VFS=self.m.vfs, DISK_JANITOR_EUID="0",
                          DISK_JANITOR_LOG_DIR=self.m.logs, DISK_JANITOR_APT_DIR=self.m.apt,
                          DISK_JANITOR_HOME=self.m.home, FAKE_APPR_FILE=self.appr_file, FAKE_AI_LOG=self.ai_log)
        if self.appr:
            write(os.path.join(self.s.root, "core", "lib", "aipb", "approvals.py"), FAKE_APPROVALS)

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def install(self, **kv):
        a = dict(CHANNELS="ntfy", AI_EXPLAIN="off", AUTONOMY="2", MIN_RECLAIM_MB="1", SCAN_ROOTS=self.m.scan,
                 TMP_DIRS=self.m.tmp, ACTIONS_ALLOWED="journal-vacuum,apt-clean,docker-prune-dangling,old-logs")
        a.update(kv)
        self.s.aipb("install", DJ, "--answers", self.s.answers(**a))

    def run_at(self, minutes, rc=0, env=None):
        r = self.s.aipb("run", "disk-janitor", env=dict({"DISK_JANITOR_NOW": str(T0 + int(minutes * MIN))}, **(env or {})),
                        check=False)
        self.assertEqual(r.returncode, rc, self.runlog())
        return r

    def runlog(self):
        p = os.path.join(self.pdir, "logs", "run.log")
        return read(p) if os.path.exists(p) else ""

    def sent(self):
        out = []
        for r in self.http.requests:
            if r["path"] == "/":
                j = dict(r["json"])
                j["title"] = re.sub(r"^\[[^\]]*\] ", "", j["title"])
                out.append(j)
        return out

    def titles(self):
        return [m["title"] for m in self.sent()]

    def reqs(self):
        try:
            return json.load(open(self.appr_file))["reqs"]
        except (OSError, ValueError):
            return []

    def decide(self, action_id, decision):
        st = {"reqs": self.reqs()}
        for r in st["reqs"]:
            if r["action_id"] == action_id and r["decision"] is None:
                r["decision"] = decision
                break
        else:
            st["reqs"].append({"id": "x%d" % len(st["reqs"]), "playbook": "disk-janitor", "action_id": action_id,
                               "decision": decision, "taken": False})
        write(self.appr_file, json.dumps(st))

    def use_fake_ai(self, mode="ok"):
        write(os.path.join(self.s.root, "core", "lib", "aipb", "ai.py"), FAKE_AI)
        self.s.env["FAKE_AI_MODE"] = mode

    def summary(self):
        return json.load(open(os.path.join(self.pdir, "summary.json")))


class Threshold(Base):
    def test_nothing_above_threshold_is_silent(self):
        self.install()
        self.m.disk(79.0)
        self.run_at(0)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.reqs(), [])
        self.assertEqual(self.m.calls(), [])
        s = self.summary()
        self.assertEqual(s["status"], "ok")
        self.assertIn("/:79%", s["line"])
        self.assertIn("updated", s)

    def test_start_is_configurable_and_boundary_counts(self):
        self.install(DISK_START="90")
        self.m.disk(89.0)
        self.run_at(0)
        self.assertEqual(self.reqs(), [])
        self.m.disk(90.5)
        self.run_at(15)
        self.assertGreater(len(self.reqs()), 0)

    def test_bad_settings_are_named(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum,format-disk")
        r = self.run_at(0, rc=1)
        self.assertIn("format-disk", r.stdout + self.runlog())
        self.s.aipb("uninstall", "disk-janitor", "--data", "delete")
        self.install(TMP_DIRS="/etc")
        self.run_at(0, rc=1)
        self.assertIn("TMP_DIRS", self.runlog())


class Plan(Base):
    def test_level1_sends_plan_with_risk_command_and_findings(self):
        self.install(AUTONOMY="1")
        self.m.file(os.path.join(self.m.logs, "syslog.3.gz"), 5 * MB, 40)
        self.m.file(os.path.join(self.m.apt, "x.deb"), 4 * MB, 3)
        self.run_at(0)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1, self.titles())
        body = msgs[0]["message"]
        self.assertIn("DISK: / is 91% full", msgs[0]["title"])
        for expect in ("journal-vacuum", "about 1.2 GB can be freed", "Risk:", "Command: journalctl --vacuum-size=200M",
                       "apt-clean", "Command: apt-get clean", "docker-prune-dangling",
                       "Command: docker image prune -f", "old-logs", "What I found (read-only)",
                       "bigdir", "Journal: Archived and active journals", "Nothing was run"):
            self.assertIn(expect, body)
        self.assertNotIn("volume", body.replace("Volumes (your data)", ""))
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertEqual(self.reqs(), [], "level 1 has no buttons")
        self.assertEqual(self.summary()["status"], "warning")
        self.run_at(15)
        self.assertEqual(len(self.sent()), 1, "the plan is not repeated every 15 minutes")
        self.run_at(25 * 60)
        self.assertEqual(len(self.sent()), 2, "but once a day while still full")

    def test_level0_is_words_only(self):
        self.install(AUTONOMY="0")
        self.run_at(0)
        body = self.sent()[0]["message"]
        self.assertIn("journal-vacuum", body)
        self.assertNotIn("What I found", body)
        self.assertFalse([c for c in self.m.calls() if c.startswith("du")])
        self.assertEqual(self.reqs(), [])

    def test_only_enabled_actions_are_ever_offered(self):
        self.install(AUTONOMY="1", ACTIONS_ALLOWED="apt-clean")
        self.m.file(os.path.join(self.m.apt, "x.deb"), 4 * MB, 3)
        self.run_at(0)
        body = self.sent()[0]["message"]
        self.assertIn("apt-clean", body)
        for other in ("journal-vacuum", "docker-prune-dangling", "old-logs", "tmp-old", "npm-cache"):
            self.assertNotIn(other, body)

    def test_small_or_missing_things_are_not_offered(self):
        self.install(AUTONOMY="1", ACTIONS_ALLOWED="apt-clean,old-logs,docker-prune-dangling", MIN_RECLAIM_MB="10")
        self.m.file(os.path.join(self.m.apt, "x.deb"), 1 * MB, 3)        # too small
        os.unlink(os.path.join(self.m.bin, "docker"))                     # not installed
        self.run_at(0)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("no cleanup to offer", self.titles()[0])
        self.assertEqual(self.reqs(), [])

    def test_unreadable_journal_estimate_does_not_crash(self):
        self.install(AUTONOMY="1", ACTIONS_ALLOWED="journal-vacuum")
        self.m.stub("journalctl --disk-usage", out="", rc=1, err="permission denied")
        self.run_at(0)

    def test_level2_asks_once_per_action(self):
        self.install()
        self.run_at(0)
        reqs = self.reqs()
        self.assertEqual(sorted(r["action_id"] for r in reqs), ["docker-prune-dangling", "journal-vacuum"])
        for r in reqs:
            self.assertIn("Risk:", r["detail"])
            self.assertIn("Command:", r["detail"])
            self.assertEqual(r["ttl"], 30)
            self.assertIn("Free about", r["title"])
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("Tap Approve", self.sent()[0]["message"])
        self.run_at(15)
        self.run_at(30)
        self.assertEqual(len(self.reqs()), 2, "one open request per action")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertIn("waiting for your approval", self.summary()["line"])


class Approval(Base):
    def test_approved_runs_exactly_that_action_and_reports_freed_space(self):
        self.install()
        self.m.stub("journalctl --vacuum-size", out="Vacuuming done, freed 1.2G of archived journals.\n",
                    vfs={"/": {"blocks": 1_000_000, "bfree": 300_000, "bavail": 300_000, "bsize": 4096}})
        self.run_at(0)
        self.decide("journal-vacuum", "approved")
        self.run_at(10)
        self.assertEqual(self.m.cleanup_calls(), ["journalctl --vacuum-size=200M"])
        done = [m for m in self.sent() if m["title"].startswith("CLEANED")]
        self.assertEqual(len(done), 1, self.titles())
        self.assertIn("/: 91% -> 70% full", done[0]["message"])
        self.assertIn("MB freed", done[0]["message"])
        self.assertAlmostEqual(self.m.vfs_pct(), 70.0, places=0)
        self.run_at(25)
        self.assertEqual(self.m.cleanup_calls(), ["journalctl --vacuum-size=200M"], "an approval is used once")

    def test_dismissed_and_expired_are_not_asked_again_for_24_hours(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum,docker-prune-dangling")
        self.run_at(0)
        self.decide("journal-vacuum", "dismissed")
        self.decide("docker-prune-dangling", "expired")
        self.run_at(10)
        self.assertEqual(len(self.reqs()), 2)
        self.run_at(60)
        self.run_at(23 * 60)
        self.assertEqual(len(self.reqs()), 2, "snoozed")
        self.assertEqual(self.m.cleanup_calls(), [])
        self.run_at(24 * 60 + 15)
        self.assertEqual(len(self.reqs()), 4, "asked again after 24 hours")

    def test_plan_is_recomputed_before_running(self):
        self.install()
        self.run_at(0)
        self.m.stub("journalctl --disk-usage", out="Archived and active journals take up 90.0M in the file system.\n")
        self.decide("journal-vacuum", "approved")
        self.run_at(10)
        self.assertEqual(self.m.cleanup_calls(), [], "journal is already under the limit")
        bad = [m for m in self.sent() if m["title"].startswith("CLEANUP NOT DONE")]
        self.assertEqual(len(bad), 1)
        self.assertIn("nothing worth cleaning", bad[0]["message"])

    def test_not_run_when_disk_is_no_longer_near_the_limit(self):
        self.install()
        self.run_at(0)
        self.m.disk(60.0)
        self.decide("journal-vacuum", "approved")
        self.run_at(10)
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertTrue([t for t in self.titles() if "not needed any more" in t], self.titles())
        self.m.disk(76.0)   # start 80 - 5 = 75: still counts
        self.m.disk(91.0)
        self.decide("journal-vacuum", "approved")
        self.m.disk(76.0)
        self.run_at(20)
        self.assertEqual(self.m.cleanup_calls(), ["journalctl --vacuum-size=200M"])

    def test_action_not_enabled_is_never_executed(self):
        self.install(ACTIONS_ALLOWED="apt-clean")
        for bad in ("journal-vacuum", "docker-prune-dangling", "rm -rf /", "../../etc/passwd", "old-logs;ls", ""):
            self.decide(bad, "approved")
        self.m.file(os.path.join(self.m.logs, "a.1"), 3 * MB, 60)
        self.run_at(0)
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertTrue(os.path.exists(os.path.join(self.m.logs, "a.1")))
        self.assertEqual(len([t for t in self.titles() if t.startswith("Cleanup not run")]), 6)

    def test_approval_is_ignored_below_level_2(self):
        self.install(AUTONOMY="1")
        self.decide("journal-vacuum", "approved")
        self.run_at(0)
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertIn("autonomy level is below 2", self.sent()[0]["message"])

    def test_failed_command_is_reported_not_hidden(self):
        self.install()
        self.m.stub("journalctl --vacuum-size", rc=1, err="Failed to vacuum: Permission denied")
        self.run_at(0)
        self.decide("journal-vacuum", "approved")
        self.run_at(10)
        bad = [m for m in self.sent() if m["title"].startswith("CLEANUP NOT DONE")]
        self.assertEqual(len(bad), 1)
        self.assertIn("exit code 1", bad[0]["message"])
        self.assertIn("Permission denied", bad[0]["message"])

    def test_apt_clean_and_docker_commands_are_exact(self):
        self.install(ACTIONS_ALLOWED="apt-clean,docker-prune-dangling")
        self.m.file(os.path.join(self.m.apt, "x.deb"), 4 * MB, 3)
        self.run_at(0)
        self.decide("apt-clean", "approved")
        self.decide("docker-prune-dangling", "approved")
        self.run_at(10)
        self.assertEqual(sorted(self.m.cleanup_calls()), ["apt-get clean", "docker image prune -f"])


class Allowlist(unittest.TestCase):
    def test_only_fixed_command_shapes_pass(self):
        ok = ["journalctl --disk-usage", "journalctl --vacuum-size=200M", "apt-get clean", "docker image prune -f",
              "docker image ls --filter dangling=true --format {{.Size}}", "docker system df",
              "du -x -d 1 -k /var", "sudo -n apt-get clean", "sudo -n -l journalctl --vacuum-size=200M",
              "npm cache clean --force", "pip cache purge", "pip3 cache purge"]
        bad = ["docker image prune -a -f", "docker volume prune -f", "docker system prune -f", "docker image prune",
               "docker rm -f x", "rm -rf /", "journalctl --vacuum-size=200M; ls", "journalctl --vacuum-size=-1M",
               "journalctl --vacuum-size=200M --rotate", "sudo -n bash", "sudo -n rm -rf /", "sudo apt-get clean",
               "apt-get clean && x", "apt-get autoremove", "du -x -d 1 -k /var;id", "du -x -d 1 -k /a b",
               "npm cache clean", "pip install x", "sh -c ls", "journalctl --vacuum-time=1s"]
        for c in ok:
            self.assertTrue(dj._allowed(c.split()), c)
        for c in bad:
            self.assertFalse(dj._allowed(c.split()), c)
        self.assertFalse(dj._allowed(["apt-get", "clean\nrm"]))
        self.assertFalse(dj._allowed([]))
        with self.assertRaises(PermissionError):
            dj.run_cmd(["rm", "-rf", "/"])

    def test_catalogue_is_fixed(self):
        self.assertEqual(sorted(dj.CATALOGUE), ["apt-clean", "docker-prune-dangling", "journal-vacuum", "npm-cache",
                                                "old-logs", "pip-cache", "tmp-old"])
        with self.assertRaises(dj.ConfigError):
            dj.load_config({"CHANNELS": "x", "ACTIONS_ALLOWED": "docker-prune-all"})


class OldLogs(Base):
    def make_tree(self):
        m = self.m
        keep, gone = [], []
        for rel, age in (("syslog.1", 30), ("auth.log.2.gz", 40), ("nginx/access.log.3.gz", 60), ("a.b.7", 20)):
            gone.append(m.file(os.path.join(m.logs, rel), 3 * MB, age))
        for rel, age in (("syslog", 90), ("new.1", 2), ("app.log.old", 90), ("notes.txt", 90),
                         ("journal/system.journal", 90), ("journal/old.1", 90)):
            keep.append(m.file(os.path.join(m.logs, rel), 3 * MB, age))
        # traversal attempts
        secret = m.file(os.path.join(m.outside, "secret.1"), 3 * MB, 90)
        evil_gz = m.file(os.path.join(m.outside, "dir", "x.gz"), 3 * MB, 90)
        os.symlink(secret, os.path.join(m.logs, "link.1"))
        os.symlink(os.path.dirname(evil_gz), os.path.join(m.logs, "evil"))
        os.symlink(os.path.join(m.outside, "dir"), os.path.join(m.logs, "evil.1"))
        keep += [secret, evil_gz]
        return keep, gone

    def test_deletes_only_old_rotated_regular_files_inside_the_log_dir(self):
        keep, gone = self.make_tree()
        self.install(ACTIONS_ALLOWED="old-logs", LOG_AGE_DAYS="14")
        self.run_at(0)
        self.assertEqual([r["action_id"] for r in self.reqs()], ["old-logs"])
        self.assertTrue(all(os.path.exists(p) for p in gone), "nothing happens before approval")
        self.decide("old-logs", "approved")
        self.run_at(10)
        self.assertEqual([p for p in gone if os.path.exists(p)], [])
        self.assertEqual([p for p in keep if not os.path.exists(p)], [])
        self.assertTrue(os.path.islink(os.path.join(self.m.logs, "link.1")))
        self.assertTrue(os.path.islink(os.path.join(self.m.logs, "evil")))
        done = [m for m in self.sent() if m["title"].startswith("CLEANED")]
        self.assertIn("deleted 4 log file(s)", done[0]["message"])

    def test_delete_files_refuses_paths_outside_and_traversal(self):
        base, out = self.m.logs, self.m.outside
        secret = self.m.file(os.path.join(out, "secret.1"), 10, 90)
        inside = self.m.file(os.path.join(base, "ok.1"), 10, 90)
        os.symlink(secret, os.path.join(base, "ln.1"))
        os.makedirs(os.path.join(base, "sub"))
        trav = os.path.join(base, "sub", "..", "..", "outside", "secret.1")
        match = lambda n: bool(dj.LOG_NAME_RE.match(n))  # noqa: E731
        n, size, _e = dj.delete_files([(secret, 10), (trav, 10), (os.path.join(base, "ln.1"), 10), (inside, 10)],
                                      base, T0, 14, match)
        self.assertEqual(n, 1)
        self.assertTrue(os.path.exists(secret))
        self.assertTrue(os.path.islink(os.path.join(base, "ln.1")))
        self.assertFalse(os.path.exists(inside))
        # a file that is not old any more (touched after the list was made) is kept
        fresh = self.m.file(os.path.join(base, "fresh.1"), 10, 1)
        self.assertEqual(dj.delete_files([(fresh, 10)], base, T0, 14, match)[0], 0)
        self.assertTrue(os.path.exists(fresh))

    def test_log_names_regex(self):
        for good in ("syslog.1", "auth.log.2.gz", "x.gz", "a.b.12"):
            self.assertTrue(dj.LOG_NAME_RE.match(good), good)
        for bad in ("syslog", "x.log", "x.gz.bak", "../x.1", "a/b.1", "x.1 ", "x.1\n", "x.old", ".1"):
            self.assertFalse(dj.LOG_NAME_RE.match(bad), repr(bad))

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_not_root_and_no_permission_says_what_is_needed(self):
        self.make_tree()
        os.chmod(self.m.logs, 0o555)
        os.chmod(os.path.join(self.m.logs, "nginx"), 0o555)
        try:
            self.install(ACTIONS_ALLOWED="old-logs", AUTONOMY="1")
            self.run_at(0, env={"DISK_JANITOR_EUID": "1000"})
            body = self.sent()[0]["message"]
            self.assertIn("they need root", body)
            self.assertRegex(body, r"sudo python3 \S+run\.py --apply old-logs")
            self.assertEqual(self.reqs(), [])
        finally:
            os.chmod(self.m.logs, 0o755)
            os.chmod(os.path.join(self.m.logs, "nginx"), 0o755)


class TmpOld(Base):
    def test_only_old_regular_unopened_files_of_this_user(self):
        m = self.m
        me = str(os.getuid())
        old = m.file(os.path.join(m.tmp, "old.dat"), 3 * MB, 30)
        nested = m.file(os.path.join(m.tmp, "d", "old2.dat"), 3 * MB, 30)
        new = m.file(os.path.join(m.tmp, "new.dat"), 3 * MB, 1)
        busy = m.file(os.path.join(m.tmp, "busy.dat"), 3 * MB, 30)
        priv = m.file(os.path.join(m.tmp, "systemd-private-abc", "x"), 3 * MB, 30)
        secret = m.file(os.path.join(m.outside, "secret.dat"), 3 * MB, 30)
        os.symlink(secret, os.path.join(m.tmp, "ln.dat"))
        os.symlink(m.outside, os.path.join(m.tmp, "outlink"))
        sock = os.path.join(m.tmp, "s.sock")
        srv = socket.socket(socket.AF_UNIX)
        try:
            srv.bind(sock)
        except OSError:
            srv = None
        os.makedirs(os.path.join(m.proc, "321", "fd"))
        os.symlink(busy, os.path.join(m.proc, "321", "fd", "3"))
        self.install(ACTIONS_ALLOWED="tmp-old", TMP_AGE_DAYS="7")
        env = {"DISK_JANITOR_EUID": me}
        self.run_at(0, env=env)
        self.assertEqual([r["action_id"] for r in self.reqs()], ["tmp-old"])
        self.assertTrue(os.path.exists(old))
        self.decide("tmp-old", "approved")
        self.run_at(10, env=env)
        try:
            self.assertFalse(os.path.exists(old))
            self.assertFalse(os.path.exists(nested))
            for p in (new, busy, priv, secret, os.path.join(m.tmp, "d")):
                self.assertTrue(os.path.exists(p), p)
            self.assertTrue(os.path.islink(os.path.join(m.tmp, "ln.dat")))
            self.assertTrue(os.path.islink(os.path.join(m.tmp, "outlink")))
            self.assertTrue(os.path.exists(os.path.join(m.outside, "secret.dat")))
            if srv:
                self.assertTrue(os.path.exists(sock))
        finally:
            if srv:
                srv.close()
        done = [x for x in self.sent() if x["title"].startswith("CLEANED")]
        self.assertIn("deleted 2 file(s)", done[0]["message"])


class Caches(Base):
    def test_npm_and_pip_cache(self):
        self.m.file(os.path.join(self.m.home, ".npm", "_cacache", "a"), 4 * MB, 3)
        self.m.file(os.path.join(self.m.home, ".cache", "pip", "b"), 4 * MB, 3)
        self.install(ACTIONS_ALLOWED="npm-cache,pip-cache", DISK_START="80")
        self.run_at(0, env={"DISK_JANITOR_EUID": "1000"})
        self.assertEqual(sorted(r["action_id"] for r in self.reqs()), ["npm-cache", "pip-cache"])
        self.decide("npm-cache", "approved")
        self.decide("pip-cache", "approved")
        self.run_at(10, env={"DISK_JANITOR_EUID": "1000"})
        self.assertEqual(sorted(self.m.cleanup_calls()), ["npm cache clean --force", "pip3 cache purge"])
        self.assertEqual([c for c in self.m.calls() if c.startswith("sudo")], [], "user caches never need sudo")


class Sudo(Base):
    def env(self):
        return {"DISK_JANITOR_EUID": "1000"}

    def test_non_root_uses_sudo_only_when_exact_command_is_allowed(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum")
        self.run_at(0, env=self.env())
        self.assertEqual(len(self.reqs()), 1)
        self.assertIn("sudo -n -l journalctl --vacuum-size=200M", self.m.calls())
        self.decide("journal-vacuum", "approved")
        self.run_at(10, env=self.env())
        self.assertEqual(self.m.cleanup_calls(), ["sudo -n journalctl --vacuum-size=200M"])

    def test_sudo_not_allowed_says_what_is_missing_and_gives_the_command(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum")
        self.m.stub("sudo -n -l", rc=1)
        self.run_at(0, env=self.env())
        self.assertEqual(self.reqs(), [], "no button for something I cannot do")
        body = self.sent()[0]["message"]
        self.assertIn("may not run this command with `sudo` without a password", body)
        self.assertIn("sudo journalctl --vacuum-size=200M", body)
        self.assertEqual(self.m.cleanup_calls(), [])

    def test_sudo_lost_between_ask_and_approval(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum")
        self.run_at(0, env=self.env())
        self.m.stub("sudo -n -l", rc=1)
        self.decide("journal-vacuum", "approved")
        self.run_at(10, env=self.env())
        self.assertEqual(self.m.cleanup_calls(), [])
        bad = [m for m in self.sent() if m["title"].startswith("CLEANUP NOT DONE")]
        self.assertIn("sudo journalctl --vacuum-size=200M", bad[0]["message"])

    def test_no_sudo_installed(self):
        self.install(ACTIONS_ALLOWED="apt-clean")
        self.m.file(os.path.join(self.m.apt, "x.deb"), 4 * MB, 3)
        os.unlink(os.path.join(self.m.bin, "sudo"))
        self.run_at(0, env=self.env())
        self.assertIn("`sudo` is not installed", self.sent()[0]["message"])
        self.assertEqual(self.reqs(), [])

    def test_root_never_calls_sudo(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum")
        self.run_at(0)
        self.decide("journal-vacuum", "approved")
        self.run_at(10)
        self.assertEqual([c for c in self.m.calls() if c.startswith("sudo")], [])


class NoApproval(Base):
    def check(self):
        self.install(ACTIONS_ALLOWED="journal-vacuum,apt-clean")
        self.m.file(os.path.join(self.m.apt, "x.deb"), 4 * MB, 3)
        self.run_at(0)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1, self.titles())
        self.assertIn("up to you", msgs[0]["title"])
        for expect in ("Risk:", "Command: journalctl --vacuum-size=200M", "To do it yourself: sudo journalctl",
                       "no phone approval channel"):
            self.assertIn(expect, msgs[0]["message"])
        self.assertEqual(self.m.cleanup_calls(), [])
        self.run_at(15)
        self.assertEqual(len(self.sent()), 1, "not repeated every run")

    def test_channel_unavailable(self):
        self.s.env["FAKE_APPR_MODE"] = "none"
        self.check()
        self.assertEqual(self.reqs(), [])


class NoApprovalModule(NoApproval):
    appr = False

    def test_module_missing(self):
        self.check()


class AI(Base):
    def test_ai_explains_but_nothing_it_says_is_run(self):
        self.use_fake_ai("ok")
        self.install(AI_EXPLAIN="on")
        self.run_at(0)
        body = self.sent()[0]["message"]
        self.assertIn("AI explanation (unverified", body)
        self.assertIn("rm -rf /var/log", body)
        calls = [json.loads(ln) for ln in read(self.ai_log).splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["source"], "disk-janitor")
        self.assertIn("do not invent other commands", calls[0]["prompt"])
        self.assertEqual(self.m.cleanup_calls(), [])
        self.assertTrue(os.path.exists(self.m.logs))

    def test_ai_failure_still_sends_the_plan(self):
        self.use_fake_ai("fail")
        self.install(AI_EXPLAIN="on")
        self.run_at(0)
        body = self.sent()[0]["message"]
        self.assertNotIn("AI explanation", body)
        self.assertIn("journal-vacuum", body)
        self.assertEqual(len(self.reqs()), 2)

    def test_ai_hang_does_not_block(self):
        self.use_fake_ai("hang")
        self.install(AI_EXPLAIN="on")
        self.run_at(0, env={"DISK_JANITOR_AI_MAX_WAIT": "1"})
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("AI explanation", self.sent()[0]["message"])

    def test_no_ai_at_level_0_or_when_off(self):
        self.use_fake_ai("ok")
        self.install(AI_EXPLAIN="on", AUTONOMY="0")
        self.run_at(0)
        self.assertFalse(os.path.exists(self.ai_log))


class Autonomy(Base):
    def test_default_is_1_without_telegram_and_2_with(self):
        self.install(AUTONOMY="")
        self.run_at(0)
        self.assertEqual(self.reqs(), [])
        self.assertIn("autonomy level 1", self.runlog())
        write(os.path.join(self.s.root, "config", "channel-telegram.env"), "CHAT_ID=1\n")
        self.run_at(25 * 60)
        self.assertIn("autonomy level 2", self.runlog())
        self.assertGreater(len(self.reqs()), 0)

    def test_installer_refuses_level_above_cap(self):
        r = self.s.aipb("install", DJ, "--answers", self.s.answers(CHANNELS="ntfy", AUTONOMY="3"), check=False)
        self.assertNotEqual(r.returncode, 0)


class Manual(Base):
    def test_apply_mode_is_the_same_checked_code(self):
        keep, gone = OldLogs.make_tree(self)
        self.install(ACTIONS_ALLOWED="old-logs,apt-clean")
        cfg = os.path.join(self.pdir, "config.env")
        run = os.path.join(self.pdir, "code", "run.py")
        env = dict(self.s.env, AIPB_CONFIG=cfg, DISK_JANITOR_NOW=str(T0), PYTHONPATH=os.path.join(self.s.root, "core", "lib"))
        import subprocess
        r = subprocess.run([sys.executable, run, "--apply", "old-logs"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([p for p in gone if os.path.exists(p)], [])
        self.assertEqual([p for p in keep if not os.path.exists(p)], [])
        r = subprocess.run([sys.executable, run, "--apply", "tmp-old"], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not an enabled action", r.stdout)
        r = subprocess.run([sys.executable, run, "--apply", "rm -rf /"], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)


class CleanUninstall(unittest.TestCase):
    def test_install_run_uninstall_leaves_no_trace(self):
        s = Sandbox()
        http = MockHTTP()
        base = tempfile.mkdtemp(prefix="dj-machine-")
        try:
            m = Machine(os.path.join(base, "m"))
            s.env.update(DISK_JANITOR_PROC=m.proc, DISK_JANITOR_BIN_DIR=m.bin, DJ_CMD_LOG=m.log, DJ_STUBS=m.stubs_file,
                         DJ_VFS=m.vfs, DISK_JANITOR_EUID="0", DISK_JANITOR_LOG_DIR=m.logs, DISK_JANITOR_APT_DIR=m.apt,
                         DISK_JANITOR_HOME=m.home, FAKE_APPR_FILE=os.path.join(base, "appr.json"),
                         DISK_JANITOR_NOW=str(T0))
            before = s.snapshot()
            s.aipb("init", "--scope", "user")
            write(os.path.join(s.root, "core", "lib", "aipb", "approvals.py"), FAKE_APPROVALS)
            s.aipb("channel", "add", "ntfy", "--answers", s.answers(NTFY_SERVER=http.url, NTFY_TOPIC="clean-topic"))
            s.aipb("install", DJ, "--answers", s.answers(CHANNELS="ntfy", AI_EXPLAIN="off", AUTONOMY="2",
                                                        SCAN_ROOTS=m.scan, TMP_DIRS=m.tmp, MIN_RECLAIM_MB="1"))
            self.assertIn("*/15 * * * * ", s.crontab())
            self.assertIn("# ai-playbook:disk-janitor", s.crontab())
            s.aipb("run", "disk-janitor")
            pdir = os.path.join(s.root, "playbooks", "disk-janitor")
            self.assertTrue(os.path.exists(os.path.join(pdir, "state.json")))
            self.assertTrue(os.path.exists(os.path.join(pdir, "summary.json")))
            self.assertEqual(s.aipb("doctor").returncode, 0)
            s.aipb("uninstall", "--all", "--data", "delete")
            self.assertEqual(s.snapshot(), before)
            s.aipb("doctor", "--verify-clean")
        finally:
            http.close()
            s.cleanup()
            shutil.rmtree(base, ignore_errors=True)


class Manifest(unittest.TestCase):
    def test_manifest_declares_approvals_levels_and_allowlists(self):
        m = json.load(open(os.path.join(DJ, "playbook.json")))
        self.assertIs(m["approvals"], True)
        self.assertEqual(m["autonomy_max"], 2)
        self.assertEqual(m["data"]["history_default"], "none")
        listed = {r["action"] for r in m["allowlists"]["remediations"]}
        self.assertEqual(listed, set(dj.CATALOGUE))
        keys = {q["key"] for q in m["questions"]}
        for k in ("DISK_START", "ACTIONS_ALLOWED", "AUTONOMY"):
            self.assertIn(k, keys)


class Translations(Base):
    """User-facing text comes from messages/<lang>.json: LANGUAGE=tr is Turkish, a broken translation falls back to
    English, and the user's own messages.json wins over everything."""

    def language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, read(core_env) + f"LANGUAGE={code}\n")

    def test_catalogs_are_complete_and_consistent(self):
        from aipb import i18n
        self.assertEqual(i18n.check(DJ), [])

    def test_turkish_plan_message(self):
        self.install(AUTONOMY="1")
        self.language("tr")
        self.run_at(0)
        msg = self.sent()[0]
        self.assertEqual(msg["title"], "DİSK: / %91 dolu")
        for expect in ("Temizlik seçenekleri:", "Sistem günlüğünü (journal) küçült", "Risk:", "Komut: journalctl --vacuum-size=200M",
                       "Kendin yapmak için: sudo journalctl", "Hiçbir şey çalıştırılmadı."):
            self.assertIn(expect, msg["message"])
        self.assertIn("temizlik önerildi", self.summary()["line"])

    def test_turkish_fallback_and_approval_texts(self):
        self.s.env["FAKE_APPR_MODE"] = "none"
        self.install()
        self.language("tr")
        self.run_at(0)
        self.assertEqual(self.titles(), ["DİSK: / %91 dolu (temizlik sana kalmış)"])
        self.assertIn("onay istenemiyor", self.sent()[0]["message"])

    def test_broken_translation_falls_back_to_english(self):
        self.install(AUTONOMY="1")
        self.language("tr")
        cat = os.path.join(self.pdir, "code", "messages", "tr.json")
        data = json.loads(read(cat))
        data["title.plan"] = "DİSK {mount} {zzz}"            # a placeholder that does not exist
        write(cat, json.dumps(data, ensure_ascii=False))
        self.run_at(0)
        self.assertEqual(self.titles(), ["DISK: / is 91% full"])
        self.assertIn("Temizlik seçenekleri:", self.sent()[0]["message"], "the other messages stay Turkish")

    def test_users_messages_json_wins(self):
        self.install(AUTONOMY="1")
        self.language("tr")
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"title.plan": "FULL: {mount} {pct}"}))
        self.run_at(0)
        self.assertEqual(self.titles(), ["FULL: / 91"])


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
