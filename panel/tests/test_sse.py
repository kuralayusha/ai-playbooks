"""The live stream: session needed, host check, listener count and sampler rhythm, notices, limits, clean closing."""
import json
import os
import socket
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv, SECRET_SETTING  # noqa: E402
from server import sse  # noqa: E402


def open_stream(env, cookie, host=None):
    s = socket.create_connection(("127.0.0.1", env.port), timeout=10)
    s.sendall((f"GET /api/live HTTP/1.1\r\nHost: {host or '127.0.0.1:%d' % env.port}\r\nCookie: aipb_session={cookie}\r\nAccept: text/event-stream\r\n\r\n").encode())
    return s


def read_until(s, needle, timeout=8):
    buf, end = "", time.time() + timeout
    s.settimeout(1)
    while needle not in buf and time.time() < end:
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
    return buf


def wait(cond, timeout=6):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class SseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        cls.p = cls.env.start()
        cls.auth = cls.env.login()
        cls.p.sampler.sample()

    @classmethod
    def tearDownClass(cls):
        cls.p.hub.close()
        cls.env.close()

    def test_needs_a_session_and_the_right_host(self):
        st, _ = self.env.jget("/api/live")
        self.assertEqual(st, 401)
        s = open_stream(self.env, self.auth["cookie"], host="evil.example:80")
        self.assertIn("421", read_until(s, "\r\n\r\n").split("\r\n")[0])
        s.close()
        self.assertEqual(self.env.req("POST", "/api/live", cookie=self.auth["cookie"], headers={"X-CSRF-Token": self.auth["csrf"]}, body={})[0], 404)

    def test_headers_first_sample_and_cleanup(self):
        hub, sam = self.p.hub, self.p.sampler
        self.assertEqual((hub.count(), sam.interval()), (0, 60))
        s = open_stream(self.env, self.auth["cookie"])
        text = read_until(s, "event: sample")
        head = text.lower()
        self.assertIn("200 ok", head)
        self.assertIn("text/event-stream", head)
        self.assertIn("content-security-policy", head)
        self.assertIn("no-store", head)
        data = json.loads(text.split("event: sample\ndata: ")[1].split("\n")[0])
        self.assertIn("mem", data)
        self.assertNotIn("csrf", text.lower())
        self.assertTrue(wait(lambda: hub.count() == 1))
        self.assertEqual(sam.interval(), 5)
        s.close()
        self.assertTrue(wait(lambda: hub.count() == 0, 4), "listener not removed after the browser closed the stream")
        self.assertEqual(sam.interval(), 60)

    def test_samples_and_masked_notices_are_published(self):
        s = open_stream(self.env, self.auth["cookie"])
        read_until(s, "event: sample")
        self.p.sampler.sample()
        self.assertIn("event: sample", read_until(s, "event: sample"))
        self.p.hub.on_notice({"kind": "incident", "playbook": "hello", "title": f"<script>alert(1)</script> {SECRET_SETTING}", "severity": "critical"})
        got = read_until(s, "event: notice")
        s.close()
        self.assertIn("event: notice", got)
        self.assertNotIn(SECRET_SETTING, got)
        self.assertIn("<script>", got)          # sent as text inside JSON; the page only ever renders text
        self.assertTrue(wait(lambda: self.p.hub.count() == 0, 4))

    def test_new_incident_becomes_a_notice_but_old_ones_do_not(self):
        hub = self.p.hub
        s = open_stream(self.env, self.auth["cookie"])
        read_until(s, "event: sample")
        hub._incidents, hub._incidents_at = None, 0
        hub._check_incidents()                  # baseline: nothing announced
        path = os.path.join(self.env.root, "playbooks", "hello", "incidents.json")
        st = json.load(open(path)) if os.path.exists(path) else {}
        st.setdefault("incidents", {})["fresh"] = {"title": "Fresh trouble", "severity": "warning", "opened_at": time.time(), "announced": True, "status": "open"}
        json.dump(st, open(path, "w"))
        hub._incidents_at = 0
        hub._check_incidents()
        got = read_until(s, "Fresh trouble")
        self.assertIn("event: notice", got)
        hub._incidents_at = 0
        hub._check_incidents()
        again = read_until(s, "Fresh trouble", timeout=1.5)
        self.assertNotIn("Fresh trouble", again)
        s.close()

    def test_stream_cap(self):
        socks = [open_stream(self.env, self.auth["cookie"]) for _ in range(sse.MAX_STREAMS)]
        try:
            self.assertTrue(wait(lambda: self.p.hub.count() == sse.MAX_STREAMS))
            extra = open_stream(self.env, self.auth["cookie"])
            self.assertIn("503", read_until(extra, "\r\n\r\n").split("\r\n")[0])
            extra.close()
        finally:
            for x in socks:
                x.close()
        self.assertTrue(wait(lambda: self.p.hub.count() == 0, 5))

    def test_revoked_session_ends_the_stream_and_the_stream_does_not_extend_it(self):
        old = (sse.SESSION_CHECK, sse.KEEPALIVE)
        sse.SESSION_CHECK, sse.KEEPALIVE = 1, 1
        try:
            other = {"cookie": self.p.auth.new_session("127.0.0.1", "test")}
            before = self.p.db.one("SELECT last_seen FROM sessions WHERE id_hash=?", (self._hash(other["cookie"]),))["last_seen"]
            s = open_stream(self.env, other["cookie"])
            read_until(s, "event: sample")
            time.sleep(2.5)
            after = self.p.db.one("SELECT last_seen FROM sessions WHERE id_hash=?", (self._hash(other["cookie"]),))["last_seen"]
            self.assertEqual(before, after)
            self.p.db.run("DELETE FROM sessions WHERE id_hash=?", (self._hash(other["cookie"]),))
            self.assertTrue(wait(lambda: self.p.hub.count() == 0, 6), "stream stayed open after the session ended")
            s.close()
        finally:
            sse.SESSION_CHECK, sse.KEEPALIVE = old

    @staticmethod
    def _hash(sid):
        import hashlib
        return hashlib.sha256(sid.encode()).hexdigest()


if __name__ == "__main__":
    unittest.main()
