"""Preflight gives remedies, not just verdicts."""
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "core", "lib"))

from aipb import preflight  # noqa: E402


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HOME": self.tmp.name, "AIPB_ROOT": os.path.join(self.tmp.name, "r")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_every_finding_has_a_way_forward(self):
        with mock.patch.object(preflight, "locate_claude", return_value=(None, "")), \
             mock.patch.object(preflight.shutil, "which", return_value=None):
            res = preflight.run()
        ids = {f["id"] for f in res["findings"]}
        self.assertIn("claude-missing", ids)
        self.assertIn("cron-missing", ids)
        for f in res["findings"]:
            self.assertTrue({"auto", "agent", "human"} & set(f), f"{f['id']} has no remedy")

    def test_missing_claude_degrades_instead_of_blocking(self):
        with mock.patch.object(preflight, "locate_claude", return_value=(None, "")):
            res = preflight.run()
        f = [x for x in res["findings"] if x["id"] == "claude-missing"][0]
        self.assertEqual(f["level"], "warning")
        self.assertIn("plain text", f["without"])

    def test_windows_points_to_wsl(self):
        with mock.patch.object(preflight.platform, "system", return_value="Windows"):
            fs = preflight._platform_findings({})
        self.assertEqual(fs[0]["level"], "blocker")
        self.assertIn("windows-wsl.md", fs[0]["human"])

    def test_macos_is_a_warning_not_a_blocker(self):
        with mock.patch.object(preflight.platform, "system", return_value="Darwin"):
            fs = preflight._platform_findings({})
        self.assertEqual(fs[0]["level"], "warning")
        self.assertIn("sleep", fs[0]["human"].lower())

    def test_macos_names_linux_only_playbooks_and_sleep_truth(self):
        facts = {}
        with mock.patch.object(preflight.platform, "system", return_value="Darwin"):
            fs = preflight._platform_findings(facts)
        self.assertEqual(set(facts["unsupported_playbooks"]), {"server-watch", "security-digest", "disk-janitor"})
        self.assertIn("server-watch", fs[0]["message"] if "message" in fs[0] else str(fs[0]))
        self.assertIn("lid", fs[0]["human"])
        self.assertNotIn("catch up", str(fs[0]))

    def test_claude_found_in_odd_install_folder(self):
        nvm = os.path.join(self.tmp.name, ".nvm", "versions", "node", "v22.1.0", "bin")
        os.makedirs(nvm)
        exe = os.path.join(nvm, "claude")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(exe, 0o755)
        with mock.patch.object(preflight.shutil, "which", return_value=None), \
             mock.patch.object(preflight, "_executable", side_effect=lambda p: p == exe):
            self.assertEqual(preflight.locate_claude(), (exe, "known location"))

    def test_configured_claude_wins(self):
        with mock.patch.dict(os.environ, {"AIPB_CLAUDE": "/opt/x/claude"}), \
             mock.patch.object(preflight, "_executable", side_effect=lambda p: p == "/opt/x/claude"):
            self.assertEqual(preflight.locate_claude(), ("/opt/x/claude", "configured"))


if __name__ == "__main__":
    unittest.main()
