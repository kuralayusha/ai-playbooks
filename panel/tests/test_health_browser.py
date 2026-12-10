"""Browser tests for stage 4: Server health, AI usage and Schedule pages with Playwright and axe-core (test tooling only,
see test_e2e.py for where the tools are found). Covers both themes, mobile and desktop, keyboard, 320 px and 200% text,
the live stream (pause button, background tab, polite announcements), chart table equivalents and the weight budget."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv  # noqa: E402
from test_e2e import find_tools  # noqa: E402
from test_health_support import FAKE_IS_ACTIVE, SERVER_WATCH, add_session, seed_metrics, transcripts  # noqa: E402
from test_lifecycle import free_port  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
INCIDENT = r'''
import json, os, time
p = os.path.join(%r, "playbooks", "hello", "incidents.json")
st = json.load(open(p)) if os.path.exists(p) else {}
st.setdefault("incidents", {})["net"] = {"title": "Network went quiet <b>x</b>", "severity": "critical", "opened_at": time.time(), "announced": True, "status": "open"}
json.dump(st, open(p, "w"))
'''


class HealthBrowserTests(unittest.TestCase):
    def test_health_usage_schedule_pages(self):
        node, pw, axe = find_tools()
        if not (node and pw and axe):
            self.skipTest(f"browser tools not found (node={node}, playwright dir={pw}, axe-core={axe}); set NODE, PW_DIR, AXE_JS")
        env = PanelEnv(data=True, rich=True)
        port = free_port()
        shots = os.environ.get("PANEL_SHOTS") or tempfile.mkdtemp(prefix="panel-shots-")
        proj = tempfile.mkdtemp(prefix="claude-projects-")
        try:
            s = env.s
            transcripts(proj)
            s.aipb("install", SERVER_WATCH, "--answers", s.answers(SERVICES="cron,failing-svc,idle-svc", DISK_WARN="80", CHANNELS="telegram"))
            for pid, cron in (("bills-deadlines", "30 2 * * *"), ("expiry-watch", "23 2 * * *")):
                src = os.path.join(os.path.dirname(os.path.dirname(HERE)), "playbooks", pid)
                s.aipb("install", src, "--answers", s.answers(CHANNELS="telegram"))
                s.aipb("schedule", "set", pid, cron)
            s.aipb("panel", "install", "--port", str(port), env={"AIPB_SERVICE_SYSTEMCTL": FAKE_IS_ACTIVE, "AIPB_CLAUDE_PROJECTS": proj})
            db = os.path.join(s.root, "panel-data", "panel.sqlite")
            for _ in range(50):
                if os.path.exists(db):
                    break
                time.sleep(0.1)
            time.sleep(1.5)
            seed_metrics(db)
            cookie = add_session(db)
            shots_env = {**os.environ, "PANEL_URL": f"http://127.0.0.1:{port}", "COOKIE": cookie, "PW_DIR": pw, "AXE_JS": axe, "SHOTS": shots,
                         "TRIGGER": INCIDENT % s.root, "PATH": os.path.dirname(node) + os.pathsep + os.environ.get("PATH", "")}
            out = subprocess.run([node, os.path.join(HERE, "e2e_live.mjs")], env=shots_env, capture_output=True, text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            res = json.loads(out.stdout.strip().splitlines()[-1])
            print("\nhealth browser notes:", *res["notes"], sep="\n  ")
            print("screenshots:", shots)
            self.assertEqual(res["fails"], [], "\n".join(res["fails"]))
        finally:
            env.close()
            import shutil
            shutil.rmtree(proj, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
