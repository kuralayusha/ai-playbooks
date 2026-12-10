"""`aipb panel install|start|stop|restart|status|login-link|ensure|uninstall`: both ways of keeping the panel alive,
clean removal (empty snapshot diff) and the safety rules around it."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import FAKE_SYSTEMCTL, PanelEnv  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def listening(port):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def gone(pid: int) -> bool:
    """No such process, or only its unreaped entry (containers often have no init that collects those)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


class Lifecycle(unittest.TestCase):
    systemd = False

    def setUp(self):
        self.env = PanelEnv(data=False, systemd=self.systemd)
        self.s = self.env.s
        self.port = free_port()
        self.before = self.s.snapshot()

    def tearDown(self):
        self.env.close()

    def panel(self, *args, **kw):
        return self.s.aipb("panel", *args, **kw)

    def status(self):
        return json.loads(self.panel("status", "--json").stdout)

    def pid(self):
        return int(open(os.path.join(self.s.root, "panel-data", "panel.pid")).read().split()[0])

    def get(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()


class CronLifecycle(Lifecycle):
    def test_install_start_status_login_link_uninstall(self):
        self.assertFalse(self.status()["installed"])
        out = self.panel("install", "--port", str(self.port)).stdout
        self.assertIn("cron", out)
        self.assertIn(f"127.0.0.1:{self.port}", out)
        st = self.status()
        self.assertTrue(st["installed"] and st["running"])
        self.assertEqual((st["mode"], st["port"], st["listen"]), ("cron", self.port, f"127.0.0.1:{self.port}"))
        self.assertIs(st["password_set"], False)
        cron = self.s.crontab()
        self.assertIn("@reboot", cron)
        self.assertRegex(cron, r"\* \* \* \* \* .*panel ensure.*# ai-playbook:core-panel-live")
        self.assertIn("panel start --quiet", cron)
        self.assertEqual(self.get("/api/session")[0], 200)
        # it listens on loopback only
        out = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True).stdout if os.path.exists("/usr/bin/ss") else ""
        for line in out.splitlines():
            if f":{self.port} " in line + " ":
                self.assertIn(f"127.0.0.1:{self.port}", line)
        link = self.panel("login-link").stdout.splitlines()[0]
        self.assertRegex(link, rf"^http://127\.0\.0\.1:{self.port}/login-link/[A-Za-z0-9_-]{{43}}$")
        for needle in (self.s.root, "journal"):
            self.assertNotIn(needle, link)
        self.assertEqual(self.s.aipb("doctor", check=False).returncode, 0, self.s.aipb("doctor", check=False).stdout)
        pid = self.pid()
        out = self.panel("uninstall").stdout
        self.assertIn("removed the panel", out)
        self.assertFalse(listening(self.port))
        self.assertTrue(gone(pid), f"process {pid} still runs")
        self.assertEqual(self.s.snapshot(), self.before)
        self.assertNotIn("core-panel", self.s.crontab())
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

    def test_install_twice_is_harmless(self):
        self.panel("install", "--port", str(self.port))
        again = self.panel("install").stdout
        self.assertIn("already installed", again)
        cron = self.s.crontab()
        self.assertEqual(cron.count("ai-playbook:core-panel"), 2)  # the @reboot line and the liveness line, once each
        self.assertEqual(cron.count("ai-playbook:core-panel-live"), 1)

    def test_stop_start_restart_and_ensure(self):
        self.panel("install", "--port", str(self.port))
        pid = self.pid()
        # the liveness line starts a dead panel
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.3)
        self.assertFalse(self.status()["running"])
        self.panel("ensure")
        self.assertTrue(self.status()["running"])
        self.assertNotEqual(self.pid(), pid)
        # stopped on purpose: ensure leaves it alone
        self.assertIn("stopped", self.panel("stop").stdout)
        self.assertFalse(self.status()["running"])
        self.assertTrue(self.status()["stopped_on_purpose"])
        self.panel("ensure")
        self.assertFalse(self.status()["running"])
        self.assertFalse(listening(self.port))
        self.panel("start")
        self.assertTrue(self.status()["running"])
        self.assertFalse(self.status()["stopped_on_purpose"])
        old = self.pid()
        self.panel("restart")
        self.assertTrue(self.status()["running"])
        self.assertNotEqual(self.pid(), old)
        self.assertIn("already running", self.panel("start").stdout)

    def test_busy_port_is_avoided_or_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.port))
        s.listen(1)
        try:
            r = self.panel("install", "--port", str(self.port), check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("already in use", r.stderr)
            self.assertEqual(self.s.snapshot(), self.before, "a refused install leaves nothing behind")
        finally:
            s.close()

    def test_default_port_falls_back_to_the_next_free_one(self):
        blocker = socket.socket()
        try:
            blocker.bind(("127.0.0.1", 8787))
            blocker.listen(1)
        except OSError:
            self.skipTest("8787 is used by something else here, which is the situation under test")
        try:
            out = self.panel("install", "--no-start").stdout
            self.assertNotIn("8787", out)
            self.assertNotEqual(self.status()["port"], 8787)
        finally:
            blocker.close()

    def test_install_needs_a_panel_source(self):
        r = self.panel("install", "--from", "/tmp/definitely-not-here", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("No panel found", r.stderr)
        self.assertEqual(self.s.snapshot(), self.before)

    def test_login_link_and_start_need_an_install(self):
        for cmd in ("login-link", "start", "stop"):
            r = self.panel(cmd, check=False)
            self.assertNotEqual(r.returncode, 0, cmd)
            self.assertIn("not installed", r.stderr, cmd)
        self.assertEqual(self.panel("ensure").returncode, 0)  # cron may call it at any time: silent and harmless

    def test_installed_code_has_no_tests_and_runs_from_the_root(self):
        self.panel("install", "--port", str(self.port))
        code = os.path.join(self.s.root, "panel")
        self.assertTrue(os.path.isfile(os.path.join(code, "server", "main.py")))
        self.assertTrue(os.path.isfile(os.path.join(code, "web", "index.html")))
        self.assertTrue(os.path.isfile(os.path.join(code, "NOTICE")))
        self.assertFalse(os.path.exists(os.path.join(code, "tests")))
        self.assertEqual(os.stat(os.path.join(self.s.root, "panel-data")).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(self.s.root, "panel-data", "panel.json")).st_mode & 0o777, 0o600)
        cfg = json.load(open(os.path.join(self.s.root, "panel-data", "panel.json")))
        self.assertEqual((cfg["host"], cfg["port"]), ("127.0.0.1", self.port))

    def test_full_cycle_through_the_browser_free_flow(self):
        """install -> login link -> set a password -> read pages -> uninstall --all (without `panel uninstall`) leaves nothing."""
        self.panel("install", "--port", str(self.port))
        link = self.panel("login-link").stdout.splitlines()[0]
        token = link.rsplit("/", 1)[1]
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/auth/link", data=json.dumps({"token": token}).encode(),
                                     headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read())["setup_needed"], True)
            cookie = r.headers["Set-Cookie"].split(";")[0]
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/overview", headers={"Cookie": cookie})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read())["playbooks"]["total"], 0)
        out = self.s.aipb("uninstall", "--all", "--data", "delete").stdout
        self.assertIn("removed the panel", out)
        self.assertFalse(listening(self.port))
        self.assertEqual(self.s.snapshot(), self.env.pristine)
        self.s.aipb("doctor", "--verify-clean")


class SystemdLifecycle(Lifecycle):
    systemd = True

    def calls(self):
        p = os.path.join(self.env.state, "calls.log")
        return open(p).read().splitlines() if os.path.exists(p) else []

    def test_unit_is_written_enabled_started_and_removed(self):
        self.panel("install", "--port", str(self.port))
        unit = os.path.join(self.s.home, ".config", "systemd", "user", "aipb-panel.service")
        text = open(unit).read()
        self.assertIn("Restart=on-failure", text)
        self.assertIn(f'--root "{self.s.root}"', text)
        self.assertNotIn("sudo", text)
        self.assertNotIn("User=root", text)
        self.assertEqual(self.status()["mode"], "systemd")
        self.assertTrue(self.status()["running"])
        self.assertNotIn("core-panel", self.s.crontab(), "no cron lines when systemd keeps it alive")
        self.assertIn("enable --now aipb-panel.service", self.calls())
        self.panel("stop")
        self.assertIn("stop aipb-panel.service", self.calls())
        self.assertFalse(self.status()["running"])
        self.panel("start")
        self.assertTrue(self.status()["running"])
        self.assertEqual(self.s.aipb("doctor", check=False).returncode, 0, self.s.aipb("doctor", check=False).stdout)
        self.panel("uninstall")
        self.assertIn("disable --now aipb-panel.service", self.calls())
        self.assertFalse(os.path.exists(unit))
        self.assertFalse(listening(self.port))
        self.assertEqual(self.s.snapshot(), self.before)

    def test_every_systemctl_call_is_user_scope_and_allowlisted(self):
        self.panel("install", "--port", str(self.port))
        self.panel("stop")
        self.panel("start")
        self.panel("uninstall")
        verbs = {c.split()[0] for c in self.calls()}
        self.assertTrue(verbs <= {"show-environment", "daemon-reload", "enable", "disable", "start", "stop", "is-active"}, verbs)

    def test_failed_enable_rolls_everything_back(self):
        self.s.env["FAKE_SYSTEMCTL_FAIL"] = "enable"
        r = self.panel("install", "--port", str(self.port), check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("enable", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.s.home, ".config", "systemd", "user", "aipb-panel.service")))
        self.assertEqual(self.s.snapshot(), self.before)
        self.assertFalse(self.status()["installed"])

    def test_crash_in_the_middle_of_install_is_removable(self):
        r = self.panel("install", "--port", str(self.port), env={"AIPB_TEST_CRASH_AT": "unit"}, check=False)
        self.assertEqual(r.returncode, 99)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.env.pristine)


class CronCrash(Lifecycle):
    def test_crash_while_adding_the_cron_line_is_removable(self):
        r = self.panel("install", "--port", str(self.port), env={"AIPB_TEST_CRASH_AT": "schedule"}, check=False)
        self.assertEqual(r.returncode, 99)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.env.pristine)


if __name__ == "__main__":
    unittest.main()
