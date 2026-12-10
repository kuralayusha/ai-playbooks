"""server-watch: thresholds, sustain, incident lifecycle, autonomy gating, restart allowlist, AI fallback,
degradation without permissions, history, clean uninstall.

Runs anywhere: /proc is faked (SERVER_WATCH_PROC) and every command is a stub script in SERVER_WATCH_BIN_DIR that
logs what was called (SW_CMD_LOG) and answers from a JSON file (SW_STUBS). Time is simulated (SERVER_WATCH_NOW).
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))
sys.dont_write_bytecode = True

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

SW = os.path.join(REPO, "playbooks", "server-watch")
T0 = 1_800_000_000
MIN = 60
STEP = 5 * MIN

_spec = importlib.util.spec_from_file_location("server_watch_run", os.path.join(SW, "run.py"))
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)

STUB = '''#!/usr/bin/env python3
import json, os, sys
cmd = os.path.basename(sys.argv[0])
line = " ".join([cmd] + sys.argv[1:])
with open(os.environ["SW_CMD_LOG"], "a") as f:
    f.write(line + "\\n")
stubs = json.load(open(os.environ["SW_STUBS"]))
best = None
for k in stubs:
    if (line == k or line.startswith(k + " ")) and (best is None or len(k) > len(best)):
        best = k
rule = stubs.get(best, {}) if best else {}
for k, v in (rule.get("set") or {}).items():   # a command can change what later commands answer
    stubs[k] = v
if rule.get("set"):
    json.dump(stubs, open(os.environ["SW_STUBS"], "w"))
sys.stdout.write(rule.get("out", ""))
sys.stderr.write(rule.get("err", ""))
sys.exit(rule.get("rc", 0))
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
        f.write(json.dumps({"source": source, "prompt": prompt, "timeout": timeout}) + "\\n")
    mode = os.environ.get("FAKE_AI_MODE", "ok")
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        return R(False, reason="over daily cap")
    return R(True, "Most likely a log file grew. Suggestion (unverified): look at the biggest folder.")
'''

DIAG_WORDS = ("du ", "ps ", "df ", "systemctl status", "journalctl -u", "docker", "restart")


class Machine:
    """A fake server: /proc files, command stubs and their log, all in one temp folder."""

    def __init__(self, base):
        self.dir = base
        self.proc = os.path.join(base, "proc")
        self.bin = os.path.join(base, "bin")
        self.log = os.path.join(base, "cmd.log")
        self.stubs_file = os.path.join(base, "stubs.json")
        os.makedirs(self.proc)
        os.makedirs(self.bin)
        write(self.log, "")
        self.stubs = {}
        self.install_stubs("systemctl", "journalctl", "dmesg", "ps", "df", "du", "sudo")
        self.set()  # healthy defaults

    def install_stubs(self, *names):
        for n in names:
            p = os.path.join(self.bin, n)
            write(p, STUB)
            os.chmod(p, 0o755)

    def remove_stub(self, name):
        os.unlink(os.path.join(self.bin, name))

    def set(self, load=0.5, cores=4, mem_pct=60.0, swap_pct=0.0, disks=None, zombies=0, failed=(), services=None,
            sudo_ok=True):
        disks = {"/": (40.0, 10.0)} if disks is None else disks
        write(os.path.join(self.proc, "loadavg"), f"{load} {load} {load} 1/200 999\n")
        write(os.path.join(self.proc, "cpuinfo"), "".join(f"processor\t: {i}\n" for i in range(cores)))
        total = 8_000_000
        write(os.path.join(self.proc, "meminfo"),
              f"MemTotal: {total} kB\nMemFree: 1000 kB\nMemAvailable: {int(total * mem_pct / 100)} kB\n"
              f"SwapTotal: 2000000 kB\nSwapFree: {int(2000000 * (1 - swap_pct / 100))} kB\n")
        mounts = "".join(f"/dev/sd{chr(97 + i)}1 {m} ext4 rw 0 0\n" for i, m in enumerate(disks))
        mounts += ("tmpfs /run tmpfs rw 0 0\nudev /dev devtmpfs rw 0 0\nproc /proc proc rw 0 0\n"
                   "overlay /var/lib/docker/overlay2/abc/merged overlay rw 0 0\n/dev/loop3 /snap/core/123 squashfs ro 0 0\n"
                   "tmpfs /dev/shm tmpfs rw 0 0\n")
        write(os.path.join(self.proc, "mounts"), mounts)
        vfs = {}
        for m, (pct, ipct) in disks.items():
            blocks, files = 1_000_000, 1_000_000
            free = int(blocks * (1 - pct / 100))
            vfs[m] = {"blocks": blocks, "bfree": free, "bavail": free, "files": files,
                      "ffree": int(files * (1 - ipct / 100)), "bsize": 4096}
        write(os.path.join(self.proc, "statvfs.json"), json.dumps(vfs))
        for d in os.listdir(self.proc):
            if d.isdigit():
                shutil.rmtree(os.path.join(self.proc, d))
        for i in range(zombies + 2):
            os.makedirs(os.path.join(self.proc, str(100 + i)))
            write(os.path.join(self.proc, str(100 + i), "stat"),
                  f"{100 + i} (my (odd) name) {'Z' if i < zombies else 'S'} 1 1 1\n")
        services = services or {}
        self.stubs["systemctl --failed"] = {"out": "".join(f"{u} loaded failed failed x\n" for u in failed)}
        for name, word in services.items():
            self.stubs[f"systemctl is-active {name}"] = {"out": word + "\n", "rc": 0 if word == "active" else 3}
        self.stubs["sudo -n -l"] = {"rc": 0 if sudo_ok else 1}
        self.stubs.setdefault("journalctl -k", {"out": ""})
        self.stubs.setdefault("dmesg", {"out": "", "rc": 0})
        self.stubs.setdefault("du", {"out": "5000000\t/var/log\n300\t/home\n9000000\t/var\n"})
        self.stubs.setdefault("ps", {"out": "PID USER %CPU %MEM COMM\n1 root 90.0 1.0 hog\n"})
        self.stubs.setdefault("df", {"out": "Filesystem Size Used Avail Use% Mounted\n/dev/sda1 100G 96G 4G 96% /\n"})
        self.flush()

    def stub(self, key, **rule):
        self.stubs[key] = rule
        self.flush()

    def flush(self):
        write(self.stubs_file, json.dumps(self.stubs))

    def calls(self):
        return [ln for ln in read(self.log).splitlines() if ln]

    def clear_calls(self):
        write(self.log, "")


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.m = Machine(os.path.join(self.s.dir, "machine"))
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="sw-test-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "server-watch")
        self.ai_log = os.path.join(self.s.dir, "ai.jsonl")
        self.s.env.update(SERVER_WATCH_PROC=self.m.proc, SERVER_WATCH_BIN_DIR=self.m.bin, SW_CMD_LOG=self.m.log,
                          SW_STUBS=self.m.stubs_file, SERVER_WATCH_EUID="0", SERVER_WATCH_VERIFY_WAIT="0",
                          FAKE_AI_LOG=self.ai_log)
        self.i = 0

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def install(self, **kv):
        a = dict(CHANNELS="ntfy", AI_DIAGNOSIS="off")
        a.update(kv)
        self.s.aipb("install", SW, "--answers", self.s.answers(**a))

    def run_at(self, minutes, rc=0, env=None):
        r = self.s.aipb("run", "server-watch", env=dict({"SERVER_WATCH_NOW": str(T0 + minutes * MIN)}, **(env or {})),
                        check=False)
        self.assertEqual(r.returncode, rc, self.runlog())
        return r

    def runs(self, n, start=0, **kw):
        for i in range(n):
            self.run_at(start + i * 5, **kw)
        return start + n * 5

    def runlog(self):
        p = os.path.join(self.pdir, "logs", "run.log")
        return read(p) if os.path.exists(p) else ""

    def sent(self):
        """Messages the ntfy mock received; the channel's "[hostname] " title prefix is removed."""
        out = []
        for r in self.http.requests:
            if r["path"] == "/":
                j = dict(r["json"])
                j["title"] = re.sub(r"^\[[^\]]*\] ", "", j["title"])
                out.append(j)
        return out

    def titles(self):
        return [m["title"] for m in self.sent()]

    def use_fake_ai(self, mode="ok"):
        write(os.path.join(self.s.root, "core", "lib", "aipb", "ai.py"), FAKE_AI)
        self.s.env["FAKE_AI_MODE"] = mode

    def diag_calls(self):
        return [c for c in self.m.calls() if c.startswith(DIAG_WORDS) or c.startswith("systemctl restart")
                or c.startswith("sudo -n systemctl restart")]


class Thresholds(Base):
    def test_healthy_server_is_silent(self):
        self.install()
        self.runs(4)
        self.assertEqual(self.sent(), [])
        log = self.runlog()
        self.assertIn("load5=0.5/4cores", log)
        self.assertIn("disks=/:40%", log)
        self.assertNotIn("/run", log.split("disks=")[1].splitlines()[0], "tmpfs and container mounts are skipped")

    def test_disk_needs_sustained_failure_then_one_message(self):
        self.install()
        self.m.set(disks={"/": (90.0, 10.0)})
        self.run_at(0)
        self.run_at(5)
        self.assertEqual(self.sent(), [], "2 of 3 checks: nothing yet")
        self.run_at(10)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["priority"], 4)  # warning
        self.assertIn("DISK: / is 90% full", msgs[0]["title"])
        self.assertIn("Warn at 85%", msgs[0]["message"])
        self.runs(5, start=15)
        self.assertEqual(len(self.sent()), 1, "no repeats before the first reminder")

    def test_spike_that_clears_is_never_reported(self):
        self.install()
        self.m.set(disks={"/": (97.0, 10.0)})
        self.runs(2)
        self.m.set()
        self.runs(5, start=10)
        self.assertEqual(self.sent(), [])

    def test_critical_level_and_custom_thresholds(self):
        self.install(DISK_WARN="70", DISK_CRIT="80", SUSTAIN_CHECKS="1")
        self.m.set(disks={"/": (82.0, 10.0), "/data": (75.0, 10.0)})
        self.run_at(0)
        by = {m["title"]: m["priority"] for m in self.sent()}
        self.assertEqual(by["DISK: / is 82% full"], 5)
        self.assertEqual(by["DISK: /data is 75% full"], 4)

    def test_each_check_has_its_own_incident(self):
        self.install(SUSTAIN_CHECKS="1", SERVICES="nginx")
        self.m.set(load=12.0, mem_pct=4.0, swap_pct=90.0, disks={"/": (30.0, 97.0)}, zombies=12,
                   failed=("backup.service",), services={"nginx": "inactive"})
        self.run_at(0)
        t = " | ".join(self.titles())
        for expect in ("CPU: load is 3.0x the cores", "MEMORY: only 4% available", "SWAP: 90% in use",
                       "INODES: / has used 97%", "ZOMBIES: 12", "SYSTEMD: 1 unit(s) failed",
                       "SERVICE: nginx is inactive"):
            self.assertIn(expect, t)
        self.assertEqual(len(self.sent()), 7)
        prio = {m["title"][:7]: m["priority"] for m in self.sent()}
        self.assertEqual(prio["MEMORY:"], 5)   # below half of MEM_WARN
        self.assertEqual(prio["SERVICE"], 5)

    def test_ignore_mounts_and_noise(self):
        self.install(SUSTAIN_CHECKS="1", IGNORE_MOUNTS="/mnt/usb")
        self.m.set(disks={"/": (30.0, 10.0), "/mnt/usb": (99.0, 10.0), "/mnt/usb/sub": (99.0, 10.0)})
        self.run_at(0)
        self.assertEqual(self.sent(), [])

    def test_below_threshold_values_stay_quiet(self):
        self.install(SUSTAIN_CHECKS="1")
        self.m.set(load=7.9, mem_pct=10.5, swap_pct=79.0, disks={"/": (84.0, 84.0)}, zombies=9)
        self.run_at(0)
        self.assertEqual(self.sent(), [])

    def test_failed_unit_and_stopped_service(self):
        self.install(SUSTAIN_CHECKS="2", SERVICES="nginx,redis")
        self.m.set(failed=("foo.service",), services={"nginx": "active", "redis": "failed"})
        self.runs(2)
        self.assertEqual(sorted(self.titles()), ["SERVICE: redis is failed", "SYSTEMD: 1 unit(s) failed"])


class Language(Base):
    def set_language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        old = read(core_env) if os.path.exists(core_env) else ""
        write(core_env, "".join(ln + "\n" for ln in old.splitlines() if not ln.startswith("LANGUAGE=")) + f"LANGUAGE={code}\n")

    def test_catalogs_are_complete(self):
        from aipb import i18n
        self.assertEqual(i18n.check(SW), [])

    def test_turkish_language_sends_turkish(self):
        self.set_language("tr")
        self.install(SUSTAIN_CHECKS="1")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.runs(1)
        msgs = self.sent()
        self.assertEqual(self.titles(), ["DİSK: / %96 dolu"])
        self.assertIn("Uyarı eşiği %85, kritik eşik %95.", msgs[0]["message"])
        self.assertIn("\nSunucu: ", msgs[0]["message"])

    def test_broken_translation_and_user_wording(self):
        self.set_language("tr")
        self.install(SUSTAIN_CHECKS="1")
        path = os.path.join(self.pdir, "code", "messages", "tr.json")
        cat = json.loads(read(path))
        cat["disk.title"] = "DİSK: {yol} dolu"          # wrong placeholder -> English for this message
        write(path, json.dumps(cat, ensure_ascii=False))
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"server.line": "\nHost: {host}"}))
        self.m.set(disks={"/": (96.0, 10.0)})
        self.runs(1)
        self.assertEqual(self.titles(), ["DISK: / is 96% full"])
        self.assertIn("\nHost: ", self.sent()[0]["message"])


class IgnoreUnits(Base):
    def test_already_failed_units_can_be_ignored(self):
        self.install(SUSTAIN_CHECKS="1", IGNORE_UNITS="cloud-init.service, systemd-networkd-wait-online")
        self.m.set(failed=("cloud-init.service", "systemd-networkd-wait-online.service"))
        self.runs(2)
        self.assertEqual(self.sent(), [])
        self.m.set(failed=("cloud-init.service", "foo.service"))   # something new still alerts
        self.runs(1, start=10)
        self.assertEqual(self.titles(), ["SYSTEMD: 1 unit(s) failed"])
        self.assertIn("foo.service", self.sent()[0]["message"])
        self.assertNotIn("cloud-init", self.sent()[0]["message"])

    def test_without_the_setting_every_failed_unit_alerts(self):
        self.install(SUSTAIN_CHECKS="1")
        self.m.set(failed=("cloud-init.service",))
        self.runs(1)
        self.assertEqual(self.titles(), ["SYSTEMD: 1 unit(s) failed"])


class Lifecycle(Base):
    def test_reminder_then_recovery_with_duration(self):
        self.install()
        self.m.set(disks={"/": (96.0, 10.0)})
        self.runs(3)                           # opens at minute 10
        self.assertEqual(self.sent()[0]["priority"], 5)
        self.runs(5, start=15)                 # minutes 15..35: quiet
        self.assertEqual(len(self.sent()), 1)
        self.run_at(40)                        # 30 minutes after the open message
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("STILL OPEN: DISK: / is 96% full (30 min)", self.titles()[1])
        self.m.set()
        self.run_at(45)
        self.assertEqual(len(self.sent()), 2, "needs two good checks before it calls it resolved")
        self.run_at(50)
        msgs = self.sent()
        self.assertEqual(len(msgs), 3)
        self.assertIn("RESOLVED: DISK: / is 96% full (after 40 min)", msgs[2]["title"])
        self.run_at(55)
        self.assertEqual(len(self.sent()), 3)
        self.assertEqual(json.load(open(os.path.join(self.pdir, "incidents.json")))["incidents"], {})

    def test_value_hovering_at_the_line_does_not_flap(self):
        self.install(SUSTAIN_CHECKS="1")
        self.m.set(disks={"/": (86.0, 10.0)})
        self.run_at(0)
        for i, p in enumerate((84.0, 86.0, 84.5, 85.5), start=1):
            self.m.set(disks={"/": (p, 10.0)})
            self.run_at(5 * i)
        self.assertEqual(len(self.sent()), 1, self.titles())

    def test_failed_delivery_is_retried_until_a_channel_accepts(self):
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url + "/status/500", NTFY_TOPIC="sw-test-topic"))
        self.install(SUSTAIN_CHECKS="1")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0, rc=2)
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="sw-test-topic"))
        self.run_at(5)
        self.assertEqual(len(self.sent()), 1)
        self.run_at(10)
        self.assertEqual(len(self.sent()), 1)

    def test_removed_service_closes_its_incident(self):
        self.install(SUSTAIN_CHECKS="1", SERVICES="nginx")
        self.m.set(services={"nginx": "inactive"})
        self.run_at(0)
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace("SERVICES=nginx", "SERVICES="))
        self.run_at(5)
        self.assertIn("RESOLVED: SERVICE: nginx is inactive", self.titles()[-1])

    def test_bad_config_is_reported(self):
        self.install(DISK_WARN="95", DISK_CRIT="90")
        self.run_at(0, rc=1)
        self.assertIn("DISK_WARN", self.runlog())

    def test_injection_in_service_names_is_refused_at_config_time(self):
        for bad in ("nginx; rm -rf /", "$(reboot)", "-rf", "a b", "nginx|cat"):
            self.install(SERVICES=bad)
            self.run_at(0, rc=1)
            self.assertIn("not a valid service name", self.runlog(), bad)
            self.s.aipb("uninstall", "server-watch", "--data", "delete")


class Autonomy(Base):
    def setUp(self):
        super().setUp()
        self.m.stub("docker", out="TYPE TOTAL\nImages 3\n")
        self.m.install_stubs("docker")

    def test_level0_runs_no_diagnostics_and_no_restart(self):
        self.install(AUTONOMY="0", SUSTAIN_CHECKS="1", SERVICES="nginx", RESTART_ALLOW="nginx")
        self.m.set(disks={"/": (96.0, 10.0)}, services={"nginx": "inactive"}, load=20.0, zombies=15)
        self.runs(3)
        self.assertGreaterEqual(len(self.sent()), 3)
        self.assertEqual(self.diag_calls(), [])
        self.assertNotIn("Read-only diagnostics", json.dumps(self.sent()))

    def test_level0_with_ai_only_sends_the_numbers(self):
        self.use_fake_ai()
        self.install(AUTONOMY="0", SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        prompt = json.loads(read(self.ai_log).splitlines()[0])["prompt"]
        self.assertIn("96% full", prompt)
        self.assertNotIn("diagnostics_output", prompt)
        self.assertEqual(self.diag_calls(), [])

    def test_level1_diagnoses_once_per_incident_and_never_restarts(self):
        self.use_fake_ai()
        self.install(AUTONOMY="1", SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on", SERVICES="nginx", RESTART_ALLOW="nginx")
        self.m.set(disks={"/": (96.0, 10.0)}, services={"nginx": "active"})
        self.run_at(0)
        calls = self.diag_calls()
        self.assertIn("df -hP", calls)
        self.assertIn("du -x -d 2 -k /", calls)
        self.assertIn("docker system df", calls)
        self.assertEqual(len(read(self.ai_log).splitlines()), 1)
        msg = self.sent()[0]["message"]
        self.assertIn("Read-only diagnostics", msg)
        self.assertIn("/var/log", msg)
        self.assertIn("AI diagnosis (unverified, text only", msg)
        prompt = json.loads(read(self.ai_log).splitlines()[0])["prompt"]
        self.assertIn("diagnostics_output", prompt)
        n = len(self.m.calls())
        self.m.clear_calls()
        self.runs(3, start=5)   # still open, nothing new to diagnose
        self.assertEqual(self.diag_calls(), [])
        self.assertEqual(len(read(self.ai_log).splitlines()), 1)
        # a service goes down at level 1: diagnosed (status + journal), never restarted
        self.m.set(disks={"/": (96.0, 10.0)}, services={"nginx": "failed"})
        self.runs(3, start=20)
        calls = self.diag_calls()
        self.assertIn("systemctl status --no-pager -l -n 0 nginx", calls)
        self.assertIn("journalctl -u nginx -n 50 --no-pager", calls)
        self.assertFalse([c for c in self.m.calls() if "restart" in c])
        self.assertTrue(n)

    def test_level1_without_ai_attaches_the_raw_findings(self):
        self.install(AUTONOMY="1", SUSTAIN_CHECKS="1", AI_DIAGNOSIS="off")
        self.m.set(load=20.0)
        self.run_at(0)
        self.assertIn("ps -eo pid,user,pcpu,pmem,comm --sort=-pcpu", self.m.calls())
        self.assertIn("hog", self.sent()[0]["message"])
        self.assertNotIn("AI diagnosis", self.sent()[0]["message"])

    def test_diagnostics_are_masked(self):
        self.use_fake_ai()
        self.install(AUTONOMY="1", SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on", SERVICES="app")
        self.m.set(services={"app": "failed"})
        self.m.stub("journalctl -u app", out="Dec 06 app[1]: DB_PASSWORD=hunter2-very-secret connecting\n")
        self.run_at(0)
        everything = json.dumps(self.sent()) + read(self.ai_log)
        self.assertNotIn("hunter2-very-secret", everything)
        self.assertIn("DB_PASSWORD=***", everything)

    def test_level2_restarts_only_allowlisted_names(self):
        self.install(AUTONOMY="2", SUSTAIN_CHECKS="1", SERVICES="nginx,redis", RESTART_ALLOW="nginx")
        self.m.set(services={"nginx": "inactive", "redis": "inactive"})
        self.m.stub("systemctl restart nginx", set={"systemctl is-active nginx": {"out": "active\n"}})
        self.run_at(0)
        restarts = [c for c in self.m.calls() if "restart" in c]
        self.assertEqual(restarts, ["systemctl restart nginx"])
        titles = self.titles()
        self.assertIn("RESTARTED: nginx", titles)
        body = [m for m in self.sent() if m["title"] == "RESTARTED: nginx"][0]["message"]
        self.assertIn("after the restart nginx is active", body)
        self.assertIn("attempt 1 of 2", body)
        self.run_at(5)
        self.run_at(10)
        self.assertIn("RESOLVED: SERVICE: nginx is inactive", " | ".join(self.titles()))
        self.assertEqual([c for c in self.m.calls() if "restart" in c], ["systemctl restart nginx"])

    def test_level2_max_two_attempts_with_a_gap_and_verification(self):
        self.install(AUTONOMY="2", SUSTAIN_CHECKS="1", SERVICES="nginx", RESTART_ALLOW="nginx")
        self.m.set(services={"nginx": "failed"})  # restart "works" but it stays down
        self.run_at(0)
        self.run_at(1)       # too soon: gap is 5 minutes
        self.assertEqual(len([c for c in self.m.calls() if "restart" in c]), 1)
        self.run_at(5)
        self.assertEqual(len([c for c in self.m.calls() if "restart" in c]), 2)
        self.run_at(10)
        self.run_at(15)
        self.assertEqual(len([c for c in self.m.calls() if "restart" in c]), 2, "never a third try")
        failed = [m for m in self.sent() if m["title"].startswith("RESTART FAILED")]
        self.assertEqual(len(failed), 2)
        self.assertIn("will try once more in 5 minutes", failed[0]["message"])
        self.assertIn("no more automatic restarts", failed[1]["message"])
        # healed by hand, breaks again later: a fresh incident gets fresh attempts
        self.m.set(services={"nginx": "active"})
        self.runs(2, start=20)
        self.m.set(services={"nginx": "failed"})
        self.run_at(40)
        self.assertEqual(len([c for c in self.m.calls() if "restart" in c]), 3)

    def test_level2_not_root_uses_sudo_only_when_allowed(self):
        self.install(AUTONOMY="2", SUSTAIN_CHECKS="1", SERVICES="nginx", RESTART_ALLOW="nginx")
        self.s.env["SERVER_WATCH_EUID"] = "1000"
        self.m.set(services={"nginx": "inactive"}, sudo_ok=False)
        self.run_at(0)
        self.run_at(5)
        calls = self.m.calls()
        self.assertIn("sudo -n -l systemctl restart nginx", calls)
        self.assertFalse([c for c in calls if c.startswith("sudo -n systemctl restart") or c.startswith("systemctl restart")])
        warn = [m for m in self.sent() if m["title"].startswith("server-watch: could not restart")]
        self.assertEqual(len(warn), 1, "said once, not every 5 minutes")
        self.assertIn("without a password", warn[0]["message"])
        self.m.set(services={"nginx": "inactive"}, sudo_ok=True)
        self.m.stub("sudo -n systemctl restart nginx", set={"systemctl is-active nginx": {"out": "active\n"}})
        self.run_at(10)
        self.assertIn("sudo -n systemctl restart nginx", self.m.calls())
        self.assertIn("RESTARTED: nginx", self.titles())

    def test_level1_and_0_never_restart_even_if_allowed(self):
        for level in ("0", "1"):
            self.install(AUTONOMY=level, SUSTAIN_CHECKS="1", SERVICES="nginx", RESTART_ALLOW="nginx")
            self.m.set(services={"nginx": "inactive"})
            self.run_at(0)
            self.assertEqual([c for c in self.m.calls() if "restart" in c], [], level)
            self.s.aipb("uninstall", "server-watch", "--data", "delete")

    def test_autonomy_is_capped_by_the_playbook(self):
        self.assertEqual(sw.load_config({"CHANNELS": "x", "AUTONOMY": "2"})["autonomy"], 2)
        with self.assertRaises(sw.ConfigError):
            sw.load_config({"CHANNELS": "x", "AUTONOMY": "3"})


class Guard(unittest.TestCase):
    """The single door every command goes through."""

    def test_only_allowlisted_commands_run(self):
        good = [["systemctl", "is-active", "nginx"], ["systemctl", "restart", "php8.2-fpm"],
                ["sudo", "-n", "systemctl", "restart", "a@b.service"], ["df", "-hP"], ["du", "-x", "-d", "2", "-k", "/var"],
                ["journalctl", "-u", "nginx", "-n", "50", "--no-pager"]]
        for a in good:
            self.assertTrue(sw._allowed(a), a)
        bad = [["systemctl", "restart", "nginx; rm -rf /"], ["systemctl", "restart", "-rf"],
               ["systemctl", "restart", "a", "b"], ["rm", "-rf", "/"], ["systemctl", "stop", "nginx"],
               ["systemctl", "restart", "x\nreboot"], ["sudo", "-n", "rm", "x"], ["sudo", "systemctl", "restart", "x"],
               ["du", "-x", "-d", "2", "-k", "/var;reboot"], ["du", "-x", "-d", "2", "-k", "relative"],
               ["bash", "-c", "id"], ["journalctl", "-u", "--vacuum-size=1M", "-n", "50", "--no-pager"], []]
        for a in bad:
            self.assertFalse(sw._allowed(a), a)
            if a:
                with self.assertRaises(PermissionError):
                    sw.run_cmd(a)

    def test_restart_service_refuses_names_outside_the_allowlist(self):
        conf = {"restart_allow": ["nginx"]}
        for name in ("redis", "nginx; rm -rf /", "-rf", "nginx ", "NGINX", ""):
            ok, text = sw.restart_service(conf, name)
            self.assertFalse(ok, name)
            self.assertIn("not in RESTART_ALLOW", text)

    def test_config_names(self):
        c = sw.load_config({"CHANNELS": "a", "SERVICES": "nginx, php8.2-fpm,x@y.service", "RESTART_ALLOW": "nginx,zzz"})
        self.assertEqual(c["services"], ["nginx", "php8.2-fpm", "x@y.service"])
        self.assertEqual(c["restart_allow"], ["nginx"])
        self.assertEqual(c["restart_ignored"], ["zzz"])


class AIAndDegradation(Base):
    def test_ai_missing_alert_still_sent(self):
        p = os.path.join(self.s.root, "core", "lib", "aipb", "ai.py")
        if os.path.exists(p):
            os.unlink(p)
        self.install(SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("AI diagnosis", self.sent()[0]["message"])
        self.assertIn("Read-only diagnostics", self.sent()[0]["message"])

    def test_ai_failure_and_hang_do_not_block_alerts(self):
        self.use_fake_ai("fail")
        self.install(SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("AI diagnosis", self.sent()[0]["message"])
        self.s.env["FAKE_AI_MODE"] = "hang"
        self.m.set(disks={"/": (96.0, 10.0), "/data": (97.0, 10.0)})
        self.run_at(5, env={"SERVER_WATCH_AI_MAX_WAIT": "1"})
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("/data", self.titles()[1])

    def test_ai_off_never_calls_ai(self):
        self.use_fake_ai("ok")
        self.install(SUSTAIN_CHECKS="1", AI_DIAGNOSIS="off")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        self.assertFalse(os.path.exists(self.ai_log))

    def test_ai_is_asked_once_per_incident_not_per_retry_or_reminder(self):
        self.use_fake_ai("ok")
        self.install(SUSTAIN_CHECKS="1", AI_DIAGNOSIS="on")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url + "/status/500", NTFY_TOPIC="sw-test-topic"))
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0, rc=2)
        self.run_at(5, rc=2)   # delivery retried, diagnosis reused
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="sw-test-topic"))
        self.run_at(10)
        self.run_at(45)        # reminder
        self.assertEqual(len(read(self.ai_log).splitlines()), 1)
        self.assertIn("AI diagnosis (unverified", self.sent()[0]["message"])

    def test_oom_kill_is_reported_once(self):
        self.install()
        line = "Dec 06 03:10:01 host kernel: Out of memory: Killed process 4242 (java) total-vm:1kB\n"
        self.m.stub("journalctl -k", out=line)
        self.run_at(0)
        oom = [m for m in self.sent() if m["title"].startswith("OOM")]
        self.assertEqual(len(oom), 1)
        self.assertEqual(oom[0]["priority"], 5)
        self.assertIn("java", oom[0]["message"])
        self.m.stub("journalctl -k", out="")
        self.run_at(5)
        self.assertEqual(len([m for m in self.sent() if m["title"].startswith("OOM")]), 1)
        self.assertIn("--since @" + str(T0), " ".join(self.m.calls()), "asks only for what is new")

    def test_unreadable_journal_degrades_and_says_so_once(self):
        self.install(SUSTAIN_CHECKS="1")
        self.m.stub("journalctl -k", rc=1, err="Hint: You are currently not seeing messages from other users and the system.\n"
                                               "No journal files were opened due to insufficient permissions.\n")
        self.m.stub("dmesg", rc=1, err="dmesg: read kernel buffer failed: Operation not permitted\n")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        self.run_at(5)
        notes = [m for m in self.sent() if "cannot see OOM kills" in m["title"]]
        self.assertEqual(len(notes), 1)
        self.assertIn("systemd-journal", notes[0]["message"])
        self.assertEqual(len([m for m in self.sent() if m["title"].startswith("DISK")]), 1, "other checks still work")

    def test_dmesg_fallback_counts_only_new_kills(self):
        self.install()
        self.m.stub("journalctl -k", rc=1, err="insufficient permissions\n")
        old = "[1.0] Out of memory: Killed process 1 (old) total-vm:1kB\n"
        self.m.stub("dmesg", out=old)
        self.run_at(0)
        self.assertEqual([m for m in self.sent() if m["title"].startswith("OOM")], [], "old kills are not news")
        self.m.stub("dmesg", out=old + "[2.0] Out of memory: Killed process 2 (mysqld) total-vm:1kB\n")
        self.run_at(5)
        oom = [m for m in self.sent() if m["title"].startswith("OOM")]
        self.assertEqual(len(oom), 1)
        self.assertIn("mysqld", oom[0]["message"])
        self.assertNotIn("old", oom[0]["message"])

    def test_no_systemd_degrades_and_says_so_once(self):
        self.install(SUSTAIN_CHECKS="1", SERVICES="nginx")
        self.m.remove_stub("systemctl")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.run_at(0)
        self.run_at(5)
        notes = [m for m in self.sent() if "systemd checks unavailable" in m["title"]]
        self.assertEqual(len(notes), 1)
        self.assertEqual(len([m for m in self.sent() if m["title"].startswith("DISK")]), 1)

    def test_unreadable_journal_for_a_service_is_explained_in_the_diagnostics(self):
        self.install(SUSTAIN_CHECKS="1", AI_DIAGNOSIS="off", SERVICES="app")
        self.m.set(services={"app": "failed"})
        self.m.stub("journalctl -u app", out="No journal files were opened due to insufficient permissions.\n")
        self.run_at(0)
        self.assertIn("may not read the system journal", [m for m in self.sent() if m["title"].startswith("SERVICE")][0]["message"])


class History(Base):
    def test_none_writes_nothing(self):
        self.install()
        self.run_at(0)
        self.assertEqual(os.listdir(os.path.join(self.pdir, "data")), [])

    def test_summary_and_full(self):
        self.install(HISTORY="summary", SUSTAIN_CHECKS="1")
        self.m.set(disks={"/": (96.0, 10.0)})
        self.runs(2)
        files = os.listdir(os.path.join(self.pdir, "data"))
        self.assertEqual(len(files), 1)
        rows = [json.loads(ln) for ln in read(os.path.join(self.pdir, "data", files[0])).splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows[0]), {"at", "load5", "cores", "mem_avail_pct", "swap_used_pct", "disks",
                                        "failed_units", "zombies"})
        self.assertEqual(rows[0]["disks"], {"/": 96.0})
        self.s.aipb("uninstall", "server-watch", "--data", "delete")
        self.install(HISTORY="full", SUSTAIN_CHECKS="1")
        self.run_at(10)
        files = os.listdir(os.path.join(self.pdir, "data"))
        row = json.loads(read(os.path.join(self.pdir, "data", files[0])).splitlines()[0])
        self.assertEqual(row["problems"], ["DISK: / is 96% full"])


class CleanUninstall(unittest.TestCase):
    def test_install_run_uninstall_leaves_no_trace(self):
        s = Sandbox()
        http = MockHTTP()
        base = tempfile.mkdtemp(prefix="sw-machine-")
        try:
            m = Machine(os.path.join(base, "m"))
            m.set(disks={"/": (96.0, 10.0)})
            s.env.update(SERVER_WATCH_PROC=m.proc, SERVER_WATCH_BIN_DIR=m.bin, SW_CMD_LOG=m.log,
                         SW_STUBS=m.stubs_file, SERVER_WATCH_EUID="0")
            before = s.snapshot()
            s.aipb("init", "--scope", "user")
            s.aipb("channel", "add", "ntfy", "--answers", s.answers(NTFY_SERVER=http.url, NTFY_TOPIC="clean-topic"))
            s.aipb("install", SW, "--answers",
                   s.answers(CHANNELS="ntfy", HISTORY="summary", AI_DIAGNOSIS="off", SUSTAIN_CHECKS="1"))
            self.assertIn("*/5 * * * * ", s.crontab())
            self.assertIn("# ai-playbook:server-watch", s.crontab())
            s.aipb("run", "server-watch")
            self.assertTrue(os.path.exists(os.path.join(s.root, "playbooks", "server-watch", "incidents.json")))
            self.assertEqual(s.aipb("doctor").returncode, 0)
            s.aipb("uninstall", "--all", "--data", "delete")
            self.assertEqual(s.snapshot(), before)
            s.aipb("doctor", "--verify-clean")
        finally:
            http.close()
            s.cleanup()
            shutil.rmtree(base, ignore_errors=True)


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
