"""Clean-uninstall proof for the panel (DESIGN.md 26.10 row 10): install, use, uninstall, and the snapshot diff is empty
for both ways of keeping the panel alive; nothing listens on the panel port afterwards."""
import json
import os
import sys
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_lifecycle import Lifecycle, listening  # noqa: E402


class CleanUninstall(Lifecycle):
    def use_it(self):
        """Sign in and read a page, so the data folder holds a session, a password hash and a log."""
        token = self.panel("login-link").stdout.splitlines()[0].rsplit("/", 1)[1]
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/auth/link", data=json.dumps({"token": token}).encode(),
                                     headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            cookie = r.headers["Set-Cookie"].split(";")[0]
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}/api/overview", headers={"Cookie": cookie}), timeout=5).read()

    def cycle(self):
        self.panel("install", "--port", str(self.port))
        self.use_it()
        self.panel("stop")
        self.panel("start")
        self.panel("uninstall")
        self.assertEqual(self.s.snapshot(), self.before)
        self.assertEqual(self.s.aipb("doctor").returncode, 0)

    def test_panel(self):
        self.cycle()

    def test_panel_with_systemd(self):
        self.env.close()
        self.systemd = True
        self.setUp()
        self.cycle()

    def test_no_listener_after_uninstall(self):
        self.panel("install", "--port", str(self.port))
        self.assertTrue(listening(self.port))
        self.panel("uninstall")
        self.assertFalse(listening(self.port))
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "panel-data")))
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "panel")))
        cron = self.s.crontab()
        self.assertNotIn("panel", cron)  # no @reboot, no liveness line

    def test_uninstall_is_safe_when_nothing_is_installed(self):
        out = self.panel("uninstall").stdout
        self.assertIn("not installed", out)
        self.assertEqual(self.s.snapshot(), self.before)

    def test_uninstall_after_the_panel_was_killed(self):
        import signal
        self.panel("install", "--port", str(self.port))
        os.kill(int(open(os.path.join(self.s.root, "panel-data", "panel.pid")).read().split()[0]), signal.SIGKILL)
        self.panel("uninstall")
        self.assertEqual(self.s.snapshot(), self.before)


if __name__ == "__main__":
    unittest.main()
