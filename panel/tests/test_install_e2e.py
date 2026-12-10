"""Browser tests for stage 5 (installing from the panel): Playwright + axe-core in both themes (see test_e2e.py for
where the tools are found). The panel runs in-process, from the repository, so playbook sources are available (an
installed panel has none and offers the prompt; test_install.py covers that). Skipped, loudly, without the tools."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import REPO, PanelEnv  # noqa: E402
from test_e2e import find_tools  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


class InstallBrowserTests(unittest.TestCase):
    def test_install_in_both_themes_with_axe_and_keyboard(self):
        node, pw, axe = find_tools()
        if not (node and pw and axe):
            self.skipTest(f"browser tools not found (node={node}, playwright dir={pw}, axe-core={axe}); set NODE, PW_DIR, AXE_JS")
        env = PanelEnv(data=True)
        shots = os.environ.get("PANEL_SHOTS") or tempfile.mkdtemp(prefix="panel-install-shots-")
        try:
            env.s.aipb("install", os.path.join(REPO, "playbooks", "expiry-watch"),
                       "--answers", env.s.answers(MANUAL="passport=2030-01-01"))
            reg_path = os.path.join(env.root, "registry.json")
            with open(reg_path, encoding="utf-8") as f:
                reg = json.load(f)
            reg["playbooks"]["expiry-watch"]["version"] = "0.0.1"
            with open(reg_path, "w", encoding="utf-8") as f:
                json.dump(reg, f)
            outer = dict(os.environ)  # the browser needs the real HOME; env.start() switches to the sandbox's
            env.start()
            url = f"http://127.0.0.1:{env.port}"
            run_env = {**outer, "PANEL_URL": url, "PANEL_LINK": f"{url}/login-link/{env.panel.auth.new_link()}",
                       "PW_DIR": pw, "AXE_JS": axe, "SHOTS": shots,
                       "PATH": os.path.dirname(node) + os.pathsep + outer.get("PATH", "")}
            out = subprocess.run([node, os.path.join(HERE, "e2e_install.mjs")], env=run_env, capture_output=True,
                                 text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            res = json.loads(out.stdout.strip().splitlines()[-1])
            print("\nscreenshots:", shots)
            self.assertEqual(res["fails"], [], "\n".join(res["fails"]))
            with open(reg_path, encoding="utf-8") as f:
                installed = json.load(f)["playbooks"]
            self.assertIn("uptime", installed)
            self.assertIn("reminders", installed)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
