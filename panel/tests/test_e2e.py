"""Browser tests: Playwright (chromium) and axe-core drive the real panel, as test tooling only.

Needs node, the `playwright` package with an installed chromium (not installed by this test: no `playwright install`)
and axe-core's `axe.min.js`. Where to find them (first existing wins):
  PW_DIR   a folder that has node_modules/playwright   (default: the usual places on the dev server)
  AXE_JS   path to axe.min.js                          (default: found in a temporary tools folder)
  NODE     the node binary                             (default: `node` on PATH, else a known install)
  PANEL_SHOTS  where screenshots go                    (default: a temporary folder, printed at the end)
The test is skipped, loudly, when the tools are missing. Nothing here is added to the repository or to a user's server."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv  # noqa: E402
from test_lifecycle import free_port  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def _first(paths):
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def find_tools():
    node = os.environ.get("NODE") or shutil.which("node") or _first(sorted(glob.glob("/home/claude/.local/node-*/bin/node")))
    pw = os.environ.get("PW_DIR") or _first(["/home/claude/browser", "/tmp/pw"])
    if pw and not os.path.isdir(os.path.join(pw, "node_modules", "playwright")):
        pw = None
    axe = os.environ.get("AXE_JS") or _first(glob.glob("/tmp/*/node_modules/axe-core/axe.min.js"))
    return node, pw, axe


class BrowserTests(unittest.TestCase):
    def test_pages_in_both_themes_with_axe_keyboard_and_hostile_text(self):
        node, pw, axe = find_tools()
        if not (node and pw and axe):
            self.skipTest(f"browser tools not found (node={node}, playwright dir={pw}, axe-core={axe}); set NODE, PW_DIR, AXE_JS")
        env = PanelEnv(data=True, rich=True)
        port = free_port()
        shots = os.environ.get("PANEL_SHOTS") or tempfile.mkdtemp(prefix="panel-shots-")
        try:
            s = env.s
            s.aipb("panel", "install", "--port", str(port))
            link = s.aipb("panel", "login-link").stdout.splitlines()[0]
            run_env = {**os.environ, "PANEL_URL": f"http://127.0.0.1:{port}", "PANEL_LINK": link, "PW_DIR": pw, "AXE_JS": axe, "SHOTS": shots,
                       "PATH": os.path.dirname(node) + os.pathsep + os.environ.get("PATH", "")}
            out = subprocess.run([node, os.path.join(HERE, "e2e.mjs")], env=run_env, capture_output=True, text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            res = json.loads(out.stdout.strip().splitlines()[-1])
            print("\nbrowser notes:", *res["notes"], sep="\n  ")
            print("screenshots:", shots)
            self.assertEqual(res["fails"], [], "\n".join(res["fails"]))
            # the same pages in Turkish: html lang, axe, screenshots
            core_env = os.path.join(s.root, "config", "core.env")
            text = open(core_env).read()
            open(core_env, "w").write(re.sub(r"LANGUAGE=.*", "LANGUAGE=tr", text))
            out = subprocess.run([node, os.path.join(HERE, "e2e.mjs")], env={**run_env, "MODE": "lang", "EXPECT_LANG": "tr", "LOCALE": "tr-TR",
                                                                             "SHOTS": os.path.join(shots, "tr")}, capture_output=True, text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            res = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertEqual(res["fails"], [], "\n".join(res["fails"]))
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
