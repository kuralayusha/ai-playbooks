"""Access modes (`aipb panel expose`), TLS direct bind, fallback to loopback, outside records, doctor checks, export
anonymizing, the two setup questions and `panel update`. DESIGN.md 26.3 and 26.10 rows 6, 8 and 10.

Nothing here listens beyond loopback: every direct-mode test sets AIPB_TEST_PANEL_BIND=127.0.0.1, which the server
only accepts for loopback addresses, and the tests check the listening address."""
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PANEL, PanelEnv  # noqa: E402
from test_core import AIPB  # noqa: E402
from test_lifecycle import Lifecycle, free_port  # noqa: E402

from aipb import panelexpose  # noqa: E402
from aipb.layout import Layout  # noqa: E402
from aipb.util import AipbError  # noqa: E402

PASSWORD = "Correct-Horse-7-battery"
WEAK_FOR_DIRECT = "tenletters"
NAME = "panel.example.com"


class Base(Lifecycle):
    password = PASSWORD

    def setUp(self):
        super().setUp()
        self.s.env["AIPB_TEST_PANEL_BIND"] = "127.0.0.1"
        self.panel("install", "--port", str(self.port))

    def cfg(self):
        with open(os.path.join(self.s.root, "panel-data", "panel.json")) as f:
            return json.load(f)

    def set_password(self, password=None):
        token = self.panel("login-link", "--local").stdout.splitlines()[0].rsplit("/", 1)[1]
        st, h, _ = self.http("POST", "/api/auth/link", {"token": token})
        self.assertEqual(st, 200)
        cookie = h["set-cookie"].split(";")[0]
        csrf = json.loads(self.http("GET", "/api/session", cookie=cookie)[2])["csrf"]
        st, h, b = self.http("POST", "/api/auth/password", {"password": password or self.password}, cookie=cookie,
                             headers={"X-CSRF-Token": csrf})
        self.assertEqual(st, 200, b)
        return h["set-cookie"].split(";")[0]

    def http(self, method, path, body=None, cookie=None, headers=None, context=None, host=None):
        if context is not None:
            conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=context)
        else:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if host:
            h["Host"] = host
        if cookie:
            h["Cookie"] = cookie
        if method == "POST":
            h.setdefault("Origin", f"{'https' if context else 'http'}://127.0.0.1:{self.port}")
            h["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def run_aipb(self, *args, stdin="", env=None):
        return subprocess.run([sys.executable, AIPB, *args], env={**self.s.env, **(env or {})}, input=stdin,
                              capture_output=True, text=True, timeout=90)

    def expose(self, *args, password=None, env=None):
        return self.run_aipb("panel", "expose", "set", *args, stdin=(password or self.password) + "\n", env=env)

    def reaches_us(self):
        return {"AIPB_TEST_PANEL_URL": f"http://127.0.0.1:{self.port}"}  # stands in for the tunnel or proxy

    def listen_addresses(self):
        out = []
        for path in ("/proc/net/tcp", "/proc/net/tcp6"):
            with open(path) as f:
                for row in f.read().splitlines()[1:]:
                    p = row.split()
                    addr, port = p[1].rsplit(":", 1)
                    if p[3] == "0A" and int(port, 16) == self.port:
                        out.append(addr)
        return out


class TunnelAndProxy(Base):
    def test_preview_changes_nothing(self):
        before = self.cfg()
        r = self.run_aipb("panel", "expose", "set", "proxy", "--name", NAME)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("Nothing changed", r.stdout)
        self.assertIn(NAME, r.stdout)
        self.assertEqual(self.cfg(), before)

    def test_needs_a_password_and_the_right_one(self):
        r = self.expose("proxy", "--name", NAME, "--yes", env=self.reaches_us())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no password yet", r.stderr)
        self.set_password()
        r = self.expose("proxy", "--name", NAME, "--yes", password="not-the-password", env=self.reaches_us())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not the panel password", r.stderr)
        self.assertEqual(self.cfg()["mode"], "local")

    def test_proxy_mode_then_back(self):
        self.set_password()
        r = self.expose("proxy", "--name", NAME, "--yes", env=self.reaches_us())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"https://{NAME}/", r.stdout)
        cfg = self.cfg()
        self.assertEqual((cfg["mode"], cfg["host"], cfg["allowed_hosts"]), ("proxy", "127.0.0.1", [NAME, f"{NAME}:443"]))
        self.assertEqual(self.listen_addresses(), ["0100007F"])
        self.assertEqual(self.http("GET", "/api/session", host=NAME)[0], 200)
        self.assertEqual(self.http("GET", "/api/session", host="evil.example.com")[0], 421)
        login = {"password": self.password}
        st, _, b = self.http("POST", "/api/auth/login", login, host=NAME, headers={"Origin": f"http://{NAME}"})
        self.assertEqual((st, json.loads(b)["error"]), (403, "origin_not_allowed"), "an outside name needs https")
        st, h, _ = self.http("POST", "/api/auth/login", login, host=NAME, headers={"Origin": f"https://{NAME}"})
        self.assertEqual(st, 200)
        self.assertIn("Secure", h["set-cookie"])
        self.assertTrue(self.panel("login-link").stdout.startswith(f"https://{NAME}/login-link/"))
        self.assertTrue(self.panel("login-link", "--local").stdout.startswith(f"http://127.0.0.1:{self.port}/login-link/"))
        journal = open(os.path.join(self.s.root, "journal", "core-panel.jsonl")).read()
        self.assertIn('"action": "panel.expose"', journal)
        self.assertNotIn(self.password, journal)
        self.assertIn("access mode proxy", self.s.aipb("doctor").stdout)
        out = self.run_aipb("panel", "expose", "set", "local")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual((self.cfg()["mode"], self.cfg()["allowed_hosts"]), ("local", []))
        self.assertEqual(self.http("GET", "/api/session", host=NAME)[0], 421)

    def test_unreachable_address_falls_back_to_local(self):
        self.set_password()
        self.panel("expose", "record", "--what", "tailscale serve for the panel", "--remove", "tailscale serve --https=443 off")
        r = self.expose("tunnel", "--name", NAME, "--yes", env={"AIPB_TEST_PANEL_URL": f"http://127.0.0.1:{free_port()}"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not reach the panel", r.stderr)
        self.assertIn("back to local mode", r.stderr)
        self.assertEqual((self.cfg()["mode"], self.cfg()["host"], self.cfg()["allowed_hosts"]), ("local", "127.0.0.1", []))
        self.assertTrue(self.status()["running"])
        self.assertTrue(os.path.isfile(os.path.join(self.s.root, "knowledge", "panel-expose-failed.md")))
        self.assertIn('"state": "failed"', open(os.path.join(self.s.root, "journal", "core-panel.jsonl")).read())
        doctor = self.s.aipb("doctor", check=False)
        self.assertEqual(doctor.returncode, 3)
        self.assertIn("still recorded", doctor.stdout)

    def test_bad_names_are_refused(self):
        self.set_password()
        for bad in ("https://panel.example.com", "panel.example.com/x", "127.0.0.1", "localhost", "a b.example.com", "0.0.0.0"):
            r = self.expose("proxy", "--name", bad, "--yes")
            self.assertNotEqual(r.returncode, 0, bad)
        self.assertEqual(self.cfg()["mode"], "local")

    def test_outside_records_survive_and_are_listed_at_uninstall(self):
        site = os.path.join(self.s.dir, "site.conf")
        open(site, "w").close()
        self.panel("expose", "record", "--what", "nginx site for panel.example.com", "--remove", "delete it and reload", "--file", site)
        self.assertIn("nginx site", self.panel("expose", "show").stdout)
        r = self.run_aipb("panel", "expose", "record", "--what", "tunnel", "--remove", "cloudflared service install eyJhIjoiMTIzNDU2Nzg5MGFiY2RlZiJ9")
        self.assertNotEqual(r.returncode, 0)
        out = self.panel("uninstall").stdout
        self.assertIn("NOT removed by aipb", out)
        self.assertIn("delete it and reload", out)
        self.assertTrue(os.path.exists(site), "aipb never deletes files outside its folder")
        os.unlink(site)
        self.assertEqual(self.s.snapshot(), self.before)

    def test_a_record_with_a_removed_file_drops_out(self):
        site = os.path.join(self.s.dir, "site.conf")
        open(site, "w").close()
        self.panel("expose", "record", "--what", "a site", "--remove", "delete it", "--file", site)
        os.unlink(site)
        self.assertEqual(json.loads(self.panel("expose", "show", "--json").stdout)["external"], [])
        self.assertIn("Forgot", self.panel("expose", "forget", "1").stdout)

    def test_export_has_no_names_or_outside_steps(self):
        self.set_password()
        self.assertEqual(self.expose("proxy", "--name", "secretbox.internal.zz", "--yes", env=self.reaches_us()).returncode, 0)
        self.panel("expose", "record", "--what", "site for secretbox.internal.zz", "--remove", "rm /etc/nginx/conf.d/secretbox.conf")
        for args in ((), ("--json",)):
            text = self.s.aipb("export", *args).stdout
            self.assertNotIn("secretbox", text, args)
            self.assertIn("proxy", text)
        self.assertIn("## Panel", self.s.aipb("export").stdout)

    def test_uninstall_after_exposing_is_clean(self):
        self.set_password()
        self.assertEqual(self.expose("proxy", "--name", NAME, "--yes", env=self.reaches_us()).returncode, 0)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertEqual(self.s.snapshot(), self.env.pristine)
        self.assertEqual(self.listen_addresses(), [])


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class Direct(Base):
    NAME = "203.0.113.5"

    def context(self, verify=True):
        if not verify:
            return ssl._create_unverified_context()
        return ssl.create_default_context(cafile=os.path.join(self.s.root, "panel-data", "tls", "cert.pem"))

    def go_direct(self):
        cookie = self.set_password()
        r = self.expose("direct", "--name", self.NAME, "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r, cookie

    def test_weak_password_is_refused(self):
        self.password = WEAK_FOR_DIRECT
        self.set_password()
        r = self.expose("direct", "--name", self.NAME, "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stronger password", r.stderr)
        self.assertEqual(self.cfg()["mode"], "local")
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "panel-data", "tls")))

    def test_the_test_cannot_be_skipped(self):
        self.set_password()
        self.assertNotEqual(self.expose("direct", "--name", self.NAME, "--yes", "--skip-url-test").returncode, 0)

    def test_tls_cookie_stream_password_rule_and_uninstall(self):
        r, _ = self.go_direct()
        self.assertIn("WARNING", self.run_aipb("panel", "expose", "set", "direct", "--name", self.NAME).stdout)
        self.assertIn("fingerprint", r.stdout)
        cfg = self.cfg()
        self.assertEqual((cfg["mode"], cfg["host"]), ("direct", "0.0.0.0"))
        self.assertEqual(self.listen_addresses(), ["0100007F"], "the test hook keeps it on loopback")
        self.assertEqual(os.stat(cfg["tls_key"]).st_mode & 0o777, 0o600)
        host = f"{self.NAME}:{self.port}"
        self.assertEqual(self.http("GET", "/api/session", context=self.context(), host=host)[0], 200)
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.http("GET", "/api/session")  # plain http gets nothing
        st, h, _ = self.http("POST", "/api/auth/login", {"password": self.password}, context=self.context(), host=host,
                             headers={"Origin": f"https://{host}"})
        self.assertEqual(st, 200)
        self.assertIn("Secure", h["set-cookie"])
        cookie = h["set-cookie"].split(";")[0]
        csrf = json.loads(self.http("GET", "/api/session", cookie=cookie, context=self.context())[2])["csrf"]
        # the live stream stays open over TLS (the disconnect check must not trip on an SSL socket)
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=self.context())
        conn.request("GET", "/api/live", headers={"Cookie": cookie})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.fp.readline(), b"retry: 5000\n")
        start = time.time()
        seen = 0
        while time.time() - start < 14 and seen < 1:  # a ping or a sample arrives well after the first 1 s check
            line = resp.fp.readline()
            self.assertNotEqual(line, b"", "the stream was closed")
            seen += time.time() - start > 3 and line.strip() != b""
        self.assertTrue(seen)
        conn.close()
        st, _, b = self.http("POST", "/api/auth/password", {"password": WEAK_FOR_DIRECT, "current": self.password}, cookie=cookie,
                             context=self.context(), headers={"X-CSRF-Token": csrf})
        self.assertEqual((st, json.loads(b)["message_key"]), (400, "panel.auth.pw_strong"))
        self.assertTrue(self.status()["running"])
        self.assertEqual(self.status()["url"], f"https://{host}/")
        self.assertTrue(self.panel("login-link").stdout.startswith(f"https://{host}/login-link/"))
        self.assertEqual(self.s.aipb("doctor", check=False).returncode, 0, self.s.aipb("doctor", check=False).stdout)
        self.panel("uninstall")
        self.assertEqual(self.s.snapshot(), self.before)

    def test_missing_certificate_means_loopback_only_and_doctor_says_so(self):
        self.go_direct()
        os.unlink(self.cfg()["tls_cert"])
        self.panel("restart")
        self.assertEqual(self.http("GET", "/api/session")[0], 200, "plain loopback")
        self.assertEqual(self.http("GET", "/api/session", host=f"{self.NAME}:{self.port}")[0], 421)
        out = self.s.aipb("doctor", check=False).stdout
        self.assertIn("direct access could not start", out)
        self.assertIn("certificate cannot be read", out)

    def test_own_certificate_near_expiry_is_reported(self):
        d = tempfile.mkdtemp(prefix="aipb-cert-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        cert, key = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "5", "-keyout", key, "-out", cert,
                        "-subj", "/CN=aipb-test"], check=True, capture_output=True)
        self.set_password()
        r = self.expose("direct", "--name", self.NAME, "--cert", cert, "--key", key, "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("expires in less than 14 days", self.s.aipb("doctor", check=False).stdout)

    def test_bad_certificate_falls_back(self):
        self.set_password()
        r = self.expose("direct", "--name", self.NAME, "--cert", "/nonexistent", "--key", "/nonexistent", "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("back to local mode", r.stderr)
        self.assertEqual(self.cfg()["mode"], "local")
        self.assertEqual(self.listen_addresses(), ["0100007F"])
        self.assertTrue(self.status()["running"])


class DoctorPasswordAge(Base):
    def test_old_password_while_exposed(self):
        import sqlite3
        self.set_password()
        self.assertEqual(self.expose("tunnel", "--name", NAME, "--yes", env=self.reaches_us()).returncode, 0)
        db = sqlite3.connect(os.path.join(self.s.root, "panel-data", "panel.sqlite"))
        db.execute("UPDATE kv SET v=? WHERE k='password_set_at'", (str(time.time() - 100 * 86400),))
        db.commit()
        db.close()
        out = self.s.aipb("doctor", check=False)
        self.assertEqual(out.returncode, 3)
        self.assertIn("older than 90 days", out.stdout)

    def test_dead_panel_is_a_problem_but_a_stopped_one_is_not(self):
        import signal
        os.kill(self.pid(), signal.SIGKILL)
        time.sleep(0.3)
        self.assertIn("not running", self.s.aipb("doctor", check=False).stdout)
        self.panel("stop")
        self.assertEqual(self.s.aipb("doctor", check=False).returncode, 0)


class QuestionsAndUpdate(Base):
    def test_panel_offer_is_asked_once(self):
        self.panel("uninstall")
        self.assertEqual(self.panel("offer").stdout.strip(), "ask")
        self.assertEqual(self.panel("offer", "no").stdout.strip(), "answered: no")
        self.assertEqual(self.panel("offer").stdout.strip(), "answered: no")
        self.panel("install", "--port", str(self.port))
        self.assertEqual(self.panel("offer").stdout.strip(), "installed")

    def test_history_question(self):
        self.assertEqual(self.s.aipb("events", "keep").stdout.strip(), "ask")
        self.s.aipb("events", "keep", "titles")
        self.assertEqual(self.s.aipb("events", "keep").stdout.strip(), "answered")
        got = json.loads(self.s.aipb("events", "settings").stdout)
        self.assertEqual((got["notifications"], got["notification_bodies"], got["text"]), (True, False, False))
        self.s.aipb("events", "keep", "mail", "inbox-digest", "on")
        self.assertEqual(json.loads(self.s.aipb("events", "settings").stdout)["body_overrides"], {"inbox-digest": "on"})
        self.assertNotEqual(self.s.aipb("events", "keep", "everything", check=False).returncode, 0)

    def test_update_keeps_settings_and_rolls_back_a_broken_copy(self):
        cookie = self.set_password()
        d = tempfile.mkdtemp(prefix="aipb-panel-new-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        new = os.path.join(d, "panel")
        shutil.copytree(PANEL, new, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        open(os.path.join(new, "web", "marker.txt"), "w").close()
        self.panel("update", "--from", d)  # the unpacked release folder works too
        self.assertTrue(os.path.isfile(os.path.join(self.s.root, "panel", "web", "marker.txt")))
        self.assertTrue(self.status()["running"])
        self.assertEqual(self.http("GET", "/api/overview", cookie=cookie)[0], 200)
        with open(os.path.join(new, "server", "main.py"), "w") as f:
            f.write("raise SystemExit(1)\n")
        r = self.panel("update", "--from", new, check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.status()["running"], "rolled back to the working copy")
        self.panel("uninstall")
        self.assertEqual(self.s.snapshot(), self.before)


class Facts(unittest.TestCase):
    def test_preflight_looks_only(self):
        env = PanelEnv(data=False)
        self.addCleanup(env.close)
        before = env.s.snapshot()
        r = json.loads(env.s.aipb("panel", "preflight", "--json").stdout)
        self.assertEqual(r["recommended"], "local")
        for key in ("address", "address_is_public", "firewall", "software", "port_80_in_use", "port_443_in_use",
                    "panel_port_free", "openssl", "domain"):
            self.assertIn(key, r["facts"])
        self.assertEqual(sorted(r["facts"]["software"]), ["caddy", "cloudflared", "nginx", "tailscale"])
        self.assertEqual(env.s.snapshot(), before)

    def test_listening_ports_parser(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("header\n 0: 00000000:0050 00000000:0000 0A x\n 1: 0100007F:01BB 00000000:0000 01 x\n")
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(panelexpose.listening_ports((f.name,)), {80})
        self.assertIsNone(panelexpose.listening_ports(("/nonexistent",)))

    def test_names_and_hosts(self):
        self.assertEqual(panelexpose.allowed_hosts("proxy", ["a.example.com:8443"], 8787), ["a.example.com:8443"])
        self.assertEqual(panelexpose.allowed_hosts("direct", ["[2001:db8::1]"], 8787), ["[2001:db8::1]:8787"])
        with self.assertRaises(AipbError):
            panelexpose.allowed_hosts("direct", ["203.0.113.5:9000"], 8787)

    def test_strong_password_rule(self):
        from server import security
        for weak in ("short", "aaaaaaaaaaaaaaaaaaaaaaaa", "onlylowercasex", WEAK_FOR_DIRECT):
            self.assertEqual(security.strong_password_problem(weak), "panel.auth.pw_strong", weak)
        for good in (PASSWORD, "correct horse battery staple", "Tr0ub4dor&3xyz!"):
            self.assertIsNone(security.strong_password_problem(good), good)

    def test_origin_rule(self):
        from server import security
        allowed = {"127.0.0.1:8787", "panel.example.com"}
        self.assertTrue(security.origin_ok("http://127.0.0.1:8787", allowed))
        self.assertTrue(security.origin_ok("https://panel.example.com", allowed))
        self.assertFalse(security.origin_ok("http://panel.example.com", allowed))


class Docs(unittest.TestCase):
    def test_install_panel_is_small_and_guides_exist(self):
        repo = os.path.dirname(PANEL)
        with open(os.path.join(repo, "core", "INSTALL-PANEL.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertLessEqual(len(text.splitlines()), 200)
        import re
        for guide in re.findall(r"core/guides/([a-z-]+\.md)", text):
            self.assertTrue(os.path.isfile(os.path.join(repo, "core", "guides", guide)), guide)
        with open(os.path.join(repo, "core", "INSTALL.md"), encoding="utf-8") as f:
            core = f.read()
        for needle in ("panel offer", "events keep", "INSTALL-PANEL.md"):
            self.assertIn(needle, core)


del Lifecycle  # imported as a base only

if __name__ == "__main__":
    unittest.main()
