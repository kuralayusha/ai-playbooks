"""Shared test setup for the panel: a sandboxed aipb install with some real data, an in-process panel server,
and a tiny HTTP client that lets a test send any header it likes."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
PANEL = os.path.join(REPO, "panel")
for p in (os.path.join(REPO, "tests", "helpers"), os.path.join(REPO, "tests"), os.path.join(REPO, "core", "lib"), PANEL):
    if p not in sys.path:
        sys.path.insert(0, p)

from mocks import MockHTTP  # noqa: E402
from test_core import HELLO, Sandbox  # noqa: E402

FAKE_SYSTEMCTL = os.path.join(HERE, "fake_systemctl")
APPROVER = os.path.join(REPO, "tests", "fixtures", "approver")
SECRET_TOKEN = "good-token"
SECRET_SETTING = "sekret-value-9999"
HOSTILE = [
    '<script>alert("x1")</script>',
    '<img src=x onerror=alert("x2")>',
    '"><svg onload=alert("x3")>',
    "javascript:alert('x4')",
    "‮evil-reversed",
]


class PanelEnv:
    """An installed core with one playbook, one channel, a few events (some hostile), and optionally a panel."""

    def __init__(self, data: bool = True, systemd: bool = False, rich: bool = False):
        self.s = Sandbox()
        self.state = tempfile.mkdtemp(prefix="fake-systemctl-")  # outside the sandbox, so snapshots do not see it
        if systemd:
            self.s.env.update(AIPB_SYSTEMCTL=FAKE_SYSTEMCTL, FAKE_SYSTEMCTL_DIR=self.state)
        else:
            self.s.env["AIPB_SYSTEMCTL"] = "/nonexistent"  # never talk to a real user manager from tests
        self.http = MockHTTP()
        self.s.env["AIPB_TELEGRAM_API"] = self.http.url
        self.root = self.s.root
        self.server = None
        self.panel = None
        self.saved_env = None
        self.pristine = self.s.snapshot()  # before anything was installed: what `uninstall --all` must get back to
        self.s.aipb("init", "--scope", "user")
        if data:
            self.seed(rich)

    def seed(self, rich: bool = False):
        s = self.s
        s.aipb("channel", "add", "telegram", "--answers", s.answers(BOT_TOKEN=SECRET_TOKEN, CHAT_ID="4242"))
        s.aipb("install", HELLO, "--answers", s.answers(GREETING="hi", TOKEN=SECRET_SETTING, CHANNELS="telegram"))
        s.aipb("run", "hello")
        s.aipb("run", "hello", env={"HELLO_EXIT": "2"}, check=False)
        for i, bad in enumerate(HOSTILE):
            s.aipb("notify", "--channels", "telegram", "--title", f"{bad} #{i}", "--body", bad, "--severity", "warning")
        # a hostile status line and a hostile incident title, written the way a playbook would
        pb = os.path.join(self.root, "playbooks", "hello")
        with open(os.path.join(pb, "summary.json"), "w") as f:
            json.dump({"status": "warn", "line": HOSTILE[1], "updated": "2026-12-09T10:00:00+00:00"}, f)
        if rich:  # one paused playbook and one open critical incident, so every state shows up on screen
            s.aipb("install", APPROVER)
            s.aipb("pause", "approver")
            from test_events import Inproc
            from aipb import incidents
            with Inproc(s):
                incidents.update("disk", False, title="Disk almost full " + HOSTILE[0], severity="critical", channels=["telegram"],
                                 source="hello", state_file=os.path.join(pb, "incidents.json"), send=lambda *a, **k: {"telegram": "ok"})

    # --- in-process server -------------------------------------------------------------------------
    def start(self, ttl: float = 0.0, clock=None):
        self.saved_env = dict(os.environ)
        os.environ.update(self.s.env)
        os.environ["AIPB_TEST"] = "1"
        from server import app
        kw = {"clock": clock} if clock else {}
        self.panel = app.Panel(self.root, ttl=ttl, port=0, **kw)
        self.server = app.make_server(self.panel)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.port = self.panel.bound_port
        return self.panel

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.panel.db.close()
            self.server = None
        if self.saved_env is not None:
            os.environ.clear()
            os.environ.update(self.saved_env)
            self.saved_env = None

    def close(self):
        self.stop()
        self.http.close()
        self.kill_panel()
        self.s.cleanup()
        shutil.rmtree(self.state, ignore_errors=True)

    def kill_panel(self):
        """Safety net: a test must never leave a panel process behind."""
        import signal
        for pidfile in (os.path.join(self.root, "panel-data", "panel.pid"),):
            try:
                pid = int(open(pidfile).read().split()[0])
                os.kill(pid, signal.SIGKILL)
            except (OSError, ValueError, IndexError):
                pass

    # --- a tiny client --------------------------------------------------------------------------------
    def req(self, method, path, headers=None, body=None, cookie=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = f"aipb_session={cookie}"
        data = raw
        if body is not None:
            data = json.dumps(body)
            h.setdefault("Content-Type", "application/json")
        if method == "POST" and "Origin" not in h:
            h["Origin"] = f"http://127.0.0.1:{self.port}"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        payload = r.read()
        hdrs = {}
        for k, v in r.getheaders():
            hdrs.setdefault(k.lower(), []).append(v)
        conn.close()
        return r.status, hdrs, payload

    def jget(self, path, cookie=None, headers=None):
        st, h, b = self.req("GET", path, headers=headers, cookie=cookie)
        return st, (json.loads(b) if b and h.get("content-type", [""])[0].startswith("application/json") else b)

    def login(self, password="correct horse battery") -> dict:
        """Sign in through the one-time link, set a password, return {'cookie', 'csrf'}."""
        token = self.panel.auth.new_link()
        st, h, b = self.req("POST", "/api/auth/link", body={"token": token})
        assert st == 200, (st, b)
        cookie = self._cookie(h)
        csrf = self.jget("/api/session", cookie=cookie)[1]["csrf"]
        st, h, b = self.req("POST", "/api/auth/password", body={"password": password}, cookie=cookie, headers={"X-CSRF-Token": csrf})
        assert st == 200, (st, b)
        cookie = self._cookie(h)
        csrf = self.jget("/api/session", cookie=cookie)[1]["csrf"]
        return {"cookie": cookie, "csrf": csrf, "password": password}

    @staticmethod
    def _cookie(h):
        for v in h.get("set-cookie", []):
            if v.startswith("aipb_session="):
                return v.split(";")[0].split("=", 1)[1]
        return None

    def post(self, path, body, auth, headers=None):
        hh = {"X-CSRF-Token": auth["csrf"], **(headers or {})}
        return self.req("POST", path, body=body, cookie=auth["cookie"], headers=hh)
