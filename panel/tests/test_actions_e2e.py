"""Browser tests for stage 3 (controls): Playwright + axe-core drive the real panel in both themes (see test_e2e.py for
where the tools are found). Skipped, loudly, when they are missing."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv  # noqa: E402
from test_e2e import find_tools  # noqa: E402
from test_lifecycle import free_port  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


class ControlsBrowserTests(unittest.TestCase):
    def test_controls_in_both_themes_with_axe_and_keyboard(self):
        node, pw, axe = find_tools()
        if not (node and pw and axe):
            self.skipTest(f"browser tools not found (node={node}, playwright dir={pw}, axe-core={axe}); set NODE, PW_DIR, AXE_JS")
        env = PanelEnv(data=True)
        port = free_port()
        shots = os.environ.get("PANEL_SHOTS") or tempfile.mkdtemp(prefix="panel-controls-shots-")
        try:
            s = env.s
            s.aipb("panel", "install", "--port", str(port))
            link = s.aipb("panel", "login-link").stdout.splitlines()[0]
            run_env = {**os.environ, "PANEL_URL": f"http://127.0.0.1:{port}", "PANEL_LINK": link, "PW_DIR": pw, "AXE_JS": axe, "SHOTS": shots,
                       "PATH": os.path.dirname(node) + os.pathsep + os.environ.get("PATH", "")}
            out = subprocess.run([node, os.path.join(HERE, "e2e_controls.mjs")], env=run_env, capture_output=True, text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            res = json.loads(out.stdout.strip().splitlines()[-1])
            print("\nscreenshots:", shots)
            self.assertEqual(res["fails"], [], "\n".join(res["fails"]))
            # the raw secret never reached the panel's own files
            blob = ""
            for base, _, files in os.walk(os.path.join(s.root, "panel-data")):
                for f in files:
                    if f.endswith((".log", ".json", ".log.1")):
                        blob += open(os.path.join(base, f), errors="ignore").read()
            self.assertNotIn("e2e-brand-new-secret-8123", blob)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
