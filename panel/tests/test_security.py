"""Threat model tests, named as in DESIGN.md 26.10. Each test says which row it covers.

Rows that need later stages are not here: 4 (extensions, stage 6), the markdown subset (stage 6), action parameters
(stage 3), mode 4 password rules and the expose fallback (stage 7), `self-check` exposure (stage 7). Core-owned rows
(event files 0600, mail bodies, attachments, export) are tested in tests/test_events.py and tests/test_support.py."""
import ast
import json
import os
import re
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import HOSTILE, PANEL, PanelEnv, SECRET_SETTING, SECRET_TOKEN  # noqa: E402


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class Base(unittest.TestCase):
    data = False

    def setUp(self):
        self.clock = Clock()
        self.env = PanelEnv(data=self.data)
        self.env.start(clock=self.clock)

    def tearDown(self):
        self.env.close()


class AuthTests(Base):
    # --- row 1: unauthenticated network attacker ---------------------------------------------------
    def test_unauth_denied_every_route(self):
        from server import app
        public_api = {"session", "i18n", "auth.login", "auth.link"}
        fill = {"id": "hello", "name": "playbook.pause", "ext": "my-view"}
        for name, method, pattern, fn, access in app.ROUTES:
            path = re.sub(r"\(\?P<(\w+)>[^)]*\)", lambda m: fill[m.group(1)], pattern.replace("\\", ""))
            body = {} if method == "POST" else None
            st, h, b = self.env.req(method, path, body=body)
            if name in public_api:
                self.assertIn(st, (200, 400, 401), name)
                self.assertNotIn(b"hello", b, name)
            else:
                self.assertEqual(st, 401, f"{name} answered {st} without a session")
        for page in ("/", "/channels", "/channels/telegram", "/playbooks", "/playbooks/hello", "/catalog", "/history", "/account", "/setup"):
            st, h, b = self.env.req("GET", page)
            self.assertEqual((st, h["location"][0]), (302, "/login"), page)
        # a forged or garbage cookie is no better than none
        for cookie in ("A" * 43, "x", "../../etc/passwd", "a" * 500):
            self.assertEqual(self.env.req("GET", "/api/overview", cookie=cookie)[0], 401)
        self.assertEqual(self.env.req("GET", "/api/overview", headers={"Cookie": "aipb_session=\x00;;;"})[0], 401)
        i18n = json.loads(self.env.req("GET", "/api/i18n")[2])
        self.assertTrue(all(k.startswith("panel.") for k in i18n["messages"]))

    def test_login_backoff(self):
        a = self.env
        a.panel.auth.set_password("a long enough password")
        codes = [a.req("POST", "/api/auth/login", body={"password": "nope nope nope"})[0] for _ in range(4)]
        self.assertEqual(codes, [401, 401, 401, 401])  # three free tries, the fourth already costs
        st, h, b = a.req("POST", "/api/auth/login", body={"password": "a long enough password"})
        self.assertEqual(st, 429)  # even the right password has to wait
        wait = int(h["retry-after"][0])
        self.assertGreaterEqual(wait, 1)
        self.assertEqual(json.loads(b)["error"], "wait")
        first = wait
        for _ in range(3):
            self.clock.advance(wait + 1)
            self.assertEqual(a.req("POST", "/api/auth/login", body={"password": "nope nope nope"})[0], 401)
            st, h, b = a.req("POST", "/api/auth/login", body={"password": "nope nope nope"})
            self.assertEqual(st, 429)
            wait = int(h["retry-after"][0])
        self.assertGreater(wait, first, "the wait grows with every failure")
        self.clock.advance(wait + 1)
        self.assertEqual(a.req("POST", "/api/auth/login", body={"password": "a long enough password"})[0], 200)
        # success resets the counter
        self.assertEqual(a.req("POST", "/api/auth/login", body={"password": "wrong wrong wrong"})[0], 401)

    def test_login_errors_are_generic(self):
        a = self.env
        st1, _, b1 = a.req("POST", "/api/auth/login", body={"password": "whatever it is"})  # no password set at all
        a.panel.auth.set_password("a long enough password")
        st2, _, b2 = a.req("POST", "/api/auth/login", body={"password": "different thing"})
        self.assertEqual((st1, b1), (st2, b2))

    def test_session_entropy(self):
        a = self.env
        cookies = []
        for _ in range(12):
            tok = a.panel.auth.new_link()
            st, h, b = a.req("POST", "/api/auth/link", body={"token": tok})
            cookies.append(a._cookie(h))
        self.assertEqual(len(set(cookies)), 12)
        for c in cookies:
            self.assertGreaterEqual(len(c), 43)  # 32 random bytes, url-safe base64: 256 bits
        db = sqlite3.connect(os.path.join(a.root, "panel-data", "panel.sqlite"))
        stored = " ".join(r[0] for r in db.execute("SELECT id_hash FROM sessions"))
        for c in cookies:
            self.assertNotIn(c, stored, "session ids are stored hashed")
        db.close()

    # --- row 2: stolen cookie, leaked link -----------------------------------------------------------
    def test_login_link_single_use(self):
        a = self.env
        tok = a.panel.auth.new_link()
        st, h, b = a.req("GET", "/login-link/" + tok)
        self.assertEqual(st, 200)  # looking at the page (a chat app preview) does not burn the link
        st, h, b = a.req("POST", "/api/auth/link", body={"token": tok})
        self.assertEqual(st, 200)
        self.assertEqual(a.req("POST", "/api/auth/link", body={"token": tok})[0], 401)
        # expiry after 10 minutes
        tok2 = a.panel.auth.new_link()
        self.clock.advance(601)
        self.assertEqual(a.req("POST", "/api/auth/link", body={"token": tok2})[0], 401)
        # never in the log, never stored in clear
        log = open(os.path.join(a.root, "panel-data", "panel.log")).read()
        self.assertNotIn(tok, log)
        self.assertNotIn(tok2, log)
        db = sqlite3.connect(os.path.join(a.root, "panel-data", "panel.sqlite"))
        self.assertNotIn(tok, " ".join(r[0] for r in db.execute("SELECT id_hash FROM links")))
        db.close()
        # guessing links is slowed down too
        codes = [a.req("POST", "/api/auth/link", body={"token": "g" * 43})[0] for _ in range(6)]
        self.assertEqual(codes[-1], 429)

    def test_cookie_flags(self):
        a = self.env
        tok = a.panel.auth.new_link()
        st, h, b = a.req("POST", "/api/auth/link", body={"token": tok})
        c = [v for v in h["set-cookie"] if v.startswith("aipb_session=")][0]
        for flag in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age="):
            self.assertIn(flag, c)
        auth = {"cookie": a._cookie(h), "csrf": a.jget("/api/session", cookie=a._cookie(h))[1]["csrf"]}
        st, h, b = a.post("/api/auth/logout", {}, auth)
        gone = [v for v in h["set-cookie"] if v.startswith("aipb_session=")][0]
        self.assertIn("Max-Age=0", gone)
        self.assertEqual(a.req("GET", "/api/overview", cookie=auth["cookie"])[0], 401)  # and the server forgot it

    def test_session_idle_and_absolute_expiry(self):
        a = self.env
        s = a.login()
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s["cookie"])[0], 200)
        self.clock.advance(11 * 3600)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s["cookie"])[0], 200)  # used again: the idle clock restarts
        for _ in range(15):
            self.clock.advance(11 * 3600)
            a.req("GET", "/api/sessions", cookie=s["cookie"])
        self.clock.advance(11 * 3600)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s["cookie"])[0], 401)  # 7 days after the sign-in, whatever the use
        s2 = a.login()
        self.clock.advance(13 * 3600)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s2["cookie"])[0], 401)  # idle for 13 hours

    def test_reauth_required(self):
        a = self.env
        s = a.login("first long password")
        st, h, b = a.post("/api/auth/password", {"password": "another long password"}, s)
        self.assertEqual((st, json.loads(b)["error"]), (403, "reauth_required"))
        st, h, b = a.post("/api/auth/password", {"password": "another long password", "current": "wrong wrong wrong"}, s)
        self.assertEqual(st, 403)
        other = a.login("first long password") if False else None  # (a second session is made through the password below)
        st, h, b = a.req("POST", "/api/auth/login", body={"password": "first long password"})
        other = a._cookie(h)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=other)[0], 200)
        st, h, b = a.post("/api/auth/password", {"password": "another long password", "current": "first long password"}, s)
        self.assertEqual(st, 200)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s["cookie"])[0], 401, "the old session id is retired")
        self.assertEqual(a.req("GET", "/api/sessions", cookie=other)[0], 401, "other sessions are signed out")
        new_cookie = a._cookie(h)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=new_cookie)[0], 200)
        self.assertEqual(a.req("POST", "/api/auth/login", body={"password": "first long password"})[0], 401)
        self.assertEqual(a.req("POST", "/api/auth/login", body={"password": "another long password"})[0], 200)

    def test_weak_passwords_are_refused(self):
        a = self.env
        tok = a.panel.auth.new_link()
        st, h, b = a.req("POST", "/api/auth/link", body={"token": tok})
        c = a._cookie(h)
        csrf = a.jget("/api/session", cookie=c)[1]["csrf"]
        for pw in ("short", "aaaaaaaaaaaa", "password12"):
            st, h, b = a.req("POST", "/api/auth/password", body={"password": pw}, cookie=c, headers={"X-CSRF-Token": csrf})
            self.assertEqual((st, json.loads(b)["error"]), (400, "weak_password"), pw)

    def test_link_session_can_set_password_only_for_15_minutes(self):
        a = self.env
        a.panel.auth.set_password("a long enough password")
        tok = a.panel.auth.new_link()
        st, h, b = a.req("POST", "/api/auth/link", body={"token": tok})
        c = a._cookie(h)
        csrf = a.jget("/api/session", cookie=c)[1]["csrf"]
        self.clock.advance(16 * 60)
        st, h, b = a.req("POST", "/api/auth/password", body={"password": "yet another password"}, cookie=c, headers={"X-CSRF-Token": csrf})
        self.assertEqual(st, 403)

    def test_revoke_session(self):
        a = self.env
        s1 = a.login("first long password")
        st, h, b = a.req("POST", "/api/auth/login", body={"password": "first long password"})
        c2 = a._cookie(h)
        rows = a.jget("/api/sessions", cookie=s1["cookie"])[1]["sessions"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(1 for r in rows if r["current"]), 1)
        other = next(r for r in rows if not r["current"])
        mine = next(r for r in rows if r["current"])
        self.assertEqual(a.post("/api/sessions/revoke", {"id": mine["id"]}, s1)[0], 404)  # sign out through logout instead
        self.assertEqual(a.post("/api/sessions/revoke", {"id": other["id"]}, s1)[0], 200)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=c2)[0], 401)
        self.assertEqual(a.req("GET", "/api/sessions", cookie=s1["cookie"])[0], 200)
        for bad in ({"id": 5}, {"id": ""}, {}, {"id": "x" * 100}):
            self.assertIn(a.post("/api/sessions/revoke", bad, s1)[0], (400, 404))

    def test_cannot_disable_auth(self):
        cfg = os.path.join(self.env.root, "panel-data", "panel.json")
        with open(cfg, "w") as f:
            json.dump({"auth": False, "no_auth": True, "require_auth": False, "disable_auth": True, "host": "127.0.0.1"}, f)
        from server import app
        self.assertFalse(any(hasattr(app.Config(cfg), k) for k in ("auth", "no_auth", "require_auth", "disable_auth")))
        self.assertEqual(self.env.req("GET", "/api/overview")[0], 401)

    def test_password_is_scrypt_and_files_are_private(self):
        a = self.env
        a.login("a very private password")
        db = sqlite3.connect(os.path.join(a.root, "panel-data", "panel.sqlite"))
        stored = db.execute("SELECT v FROM kv WHERE k='password'").fetchone()[0]
        db.close()
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn("a very private password", stored)
        for name in ("panel.sqlite", "panel.log"):
            self.assertEqual(os.stat(os.path.join(a.root, "panel-data", name)).st_mode & 0o777, 0o600, name)
        self.assertEqual(os.stat(os.path.join(a.root, "panel-data")).st_mode & 0o777, 0o700)

    def test_default_bind_is_loopback_and_others_are_refused(self):
        from server import app
        self.assertEqual(self.env.server.server_address[0], "127.0.0.1")
        self.assertEqual(app.Config(os.path.join(self.env.root, "panel-data", "nothing.json")).host, "127.0.0.1")
        cfg = os.path.join(self.env.root, "panel-data", "panel.json")
        with open(cfg, "w") as f:
            json.dump({"host": "0.0.0.0", "port": 0}, f)
        p2 = app.Panel(self.env.root, ttl=0)
        with self.assertRaises(SystemExit):
            app.make_server(p2)
        p2.db.close()


class WebHardeningTests(Base):
    # --- row 3: CSRF and DNS rebinding -------------------------------------------------------------------
    def test_csrf_rejected(self):
        a = self.env
        s = a.login()
        for headers in ({}, {"X-CSRF-Token": "0" * 64}, {"X-CSRF-Token": s["csrf"][:-1] + ("0" if s["csrf"][-1] != "0" else "1")}, {"X-CSRF-Token": ""}):
            st, h, b = a.req("POST", "/api/auth/logout", body={}, cookie=s["cookie"], headers=headers)
            self.assertEqual((st, json.loads(b)["error"]), (403, "csrf"), headers)
        # a token that belongs to another session does not work either
        a.panel.auth.set_password("a long enough password")
        st, h, b = a.req("POST", "/api/auth/login", body={"password": "a long enough password"})
        other = a._cookie(h)
        other_csrf = a.jget("/api/session", cookie=other)[1]["csrf"]
        self.assertEqual(a.req("POST", "/api/auth/logout", body={}, cookie=s["cookie"], headers={"X-CSRF-Token": other_csrf})[0], 403)
        self.assertEqual(a.req("GET", "/api/overview", cookie=s["cookie"])[0], 200, "still signed in")
        self.assertEqual(a.post("/api/auth/logout", {}, s)[0], 200)

    def test_host_header_rebinding_rejected(self):
        a = self.env
        s = a.login()
        port = a.port
        for host in ("evil.example", f"evil.example:{port}", f"127.0.0.1.evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}",
                     f"localhost.evil.example:{port}", "", f"[::2]:{port}"):
            for path in ("/api/overview", "/api/session", "/static/js/app.js", "/", "/login"):
                st, h, b = a.req("GET", path, headers={"Host": host}, cookie=s["cookie"])
                self.assertEqual(st, 421, f"{host!r} {path}")
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
            self.assertEqual(a.req("GET", "/api/session", headers={"Host": host})[0], 200, host)

    def test_origin_mismatch_rejected(self):
        a = self.env
        s = a.login()
        port = a.port
        for origin in ("http://evil.example", f"http://evil.example:{port}", "null", "", f"http://127.0.0.1.evil.example:{port}",
                       f"http://127.0.0.1:{port}.evil.example", f"file://127.0.0.1:{port}"):
            st, h, b = a.req("POST", "/api/auth/logout", body={}, cookie=s["cookie"], headers={"Origin": origin, "X-CSRF-Token": s["csrf"]})
            self.assertEqual((st, json.loads(b)["error"]), (403, "origin_not_allowed"), origin)
        # no Origin header at all (not a browser form post): refused as well, also on the sign-in endpoints
        conn_status = a.req("POST", "/api/auth/login", body={"password": "x" * 12}, headers={"Origin": ""})[0]
        self.assertEqual(conn_status, 403)
        self.assertEqual(a.req("GET", "/api/overview", cookie=s["cookie"])[0], 200)

    def test_no_cors(self):
        a = self.env
        for method, path in (("GET", "/api/session"), ("POST", "/api/auth/login"), ("OPTIONS", "/api/overview"), ("GET", "/static/js/app.js"), ("GET", "/")):
            st, h, b = a.req(method, path, body={} if method == "POST" else None, headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
            self.assertFalse([k for k in h if k.startswith("access-control-")], (method, path))
        self.assertEqual(a.req("OPTIONS", "/api/overview", headers={"Origin": "http://evil.example"})[0], 405)

    def test_csp_headers(self):
        a = self.env
        s = a.login()
        want = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for path, ck in (("/api/overview", s["cookie"]), ("/api/overview", None), ("/nope", None), ("/", s["cookie"]), ("/", None),
                         ("/login", None), ("/static/js/app.js", None), ("/static/css/app.css", None), ("/static/sprite.svg", None)):
            st, h, b = a.req("GET", path, cookie=ck)
            self.assertEqual(h["content-security-policy"], [want], path)
            self.assertEqual(h["x-content-type-options"], ["nosniff"], path)
            self.assertEqual(h["referrer-policy"], ["no-referrer"], path)
            self.assertEqual(h["x-frame-options"], ["DENY"], path)
            if path.startswith("/api") or path in ("/login",) or st != 200:
                self.assertEqual(h["cache-control"], ["no-store"], path)
        self.assertNotIn("unsafe", want)
        self.assertNotIn("*", want)

    def test_shell_has_no_inline_script_or_style(self):
        html = open(os.path.join(PANEL, "web", "index.html"), encoding="utf-8").read()
        self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html), [])
        self.assertNotIn("<style", html)
        self.assertEqual(re.findall(r"\s(?:on[a-z]+|style)\s*=", html), [])
        for base, _, files in os.walk(os.path.join(PANEL, "web")):
            for f in files:
                if f.endswith((".js", ".css")) and "vendor" not in base:
                    text = open(os.path.join(base, f), encoding="utf-8").read()
                    self.assertNotIn("innerHTML", text, f)
                    self.assertNotIn("dangerouslySetInnerHTML", text, f)
                    self.assertNotIn("eval(", text, f)
                    self.assertNotIn("new Function", text, f)
                    self.assertNotIn("document.write", text, f)
                    self.assertNotIn("insertAdjacentHTML", text, f)

    # --- row 7: no shell, no sudo; unknown actions ------------------------------------------------------
    def test_unknown_action_rejected(self):
        a = self.env
        s = a.login()
        for path in ("/api/playbooks/hello/pause", "/api/playbooks/hello/resume", "/api/actions/run", "/api/run", "/api/schedule",
                     "/api/exec", "/api/playbooks/hello", "/api/overview", "/api/channels/telegram/test"):
            st, h, b = a.post(path, {"id": "hello", "cmd": "id"}, s)
            self.assertIn(st, (404, 405), path)
        self.assertEqual(a.req("GET", "/api/playbooks/hello/pause", cookie=s["cookie"])[0], 404)

    def test_no_shell_no_sudo(self):
        banned_imports = {"subprocess", "pty", "ctypes", "pickle", "marshal", "shlex"}
        banned_attrs = {"system", "popen", "popen2", "spawnl", "spawnv", "execv", "execl", "execvp", "fork", "forkpty"}
        banned_names = {"eval", "exec", "compile", "__import__"}
        for base, _, files in os.walk(os.path.join(PANEL, "server")):
            for f in files:
                if not f.endswith(".py"):
                    continue
                path = os.path.join(base, f)
                src = open(path, encoding="utf-8").read()
                tree = ast.parse(src)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        self.assertFalse({n.name.split(".")[0] for n in node.names} & banned_imports, path)
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        self.assertNotIn((node.module or "").split(".")[0], banned_imports, path)
                    elif isinstance(node, ast.Call):
                        fn = node.func
                        if isinstance(fn, ast.Attribute):
                            self.assertNotIn(fn.attr, banned_attrs, f"{path}:{node.lineno}")
                        else:
                            self.assertNotIn(getattr(fn, "id", ""), banned_names, f"{path}:{node.lineno}")
                self.assertNotIn("sudo", src.lower().replace("never sudo", ""), path)
                self.assertNotIn("systemctl", src, path)

    def test_systemctl_allowlist(self):
        from aipb import units
        self.assertEqual(units.ALLOWED, {"show-environment", "daemon-reload", "enable", "disable", "start", "stop", "is-active", "is-enabled"})
        from aipb.util import AipbError
        os.environ["AIPB_SYSTEMCTL"] = "/bin/true"
        for verb in ("kill", "restart", "edit", "mask", "link", "set-environment", "poweroff", "reboot", "--system", "import-environment"):
            with self.assertRaises(AipbError):
                units.systemctl(verb)


class LeakTests(Base):
    data = True

    # --- rows 5 and 6: hostile text, secrets ----------------------------------------------------------------
    def crawl(self, auth):
        out = {}
        paths = ["/api/session", "/api/i18n", "/api/overview", "/api/playbooks", "/api/playbooks/hello", "/api/channels",
                 "/api/channels/telegram", "/api/channels/email", "/api/channels/telegram?limit=100", "/api/catalog",
                 "/api/history?since=30d&limit=100", "/api/history?kind=notification&since=30d", "/api/sessions",
                 "/", "/channels", "/playbooks/hello", "/login", "/static/js/app.js", "/static/index.html"]
        for p in paths:
            st, h, b = self.env.req("GET", p, cookie=auth["cookie"])
            out[p] = (st, h, b.decode("utf-8", "replace"))
        return out

    def test_no_secret_in_any_response(self):
        a = self.env
        s = a.login("my own panel password")
        seen = self.crawl(s)
        self.assertEqual(seen["/api/playbooks/hello"][0], 200)
        for path, (st, h, body) in seen.items():
            for secret in (SECRET_TOKEN, SECRET_SETTING, "my own panel password"):
                self.assertNotIn(secret, body, f"{secret!r} in {path}")
                self.assertNotIn(secret, json.dumps(h), f"{secret!r} in headers of {path}")
        # the secret files really contain what we hunted for, so the check is meaningful
        sec = "".join(open(os.path.join(a.root, "secrets", f)).read() for f in os.listdir(os.path.join(a.root, "secrets")))
        self.assertIn(SECRET_TOKEN, sec)
        self.assertIn(SECRET_SETTING, sec)
        # a secret that ends up in a log line or a setting value is masked on the way out as well
        pb_cfg = os.path.join(a.root, "playbooks", "hello", "config.env")
        with open(pb_cfg, "a") as f:
            f.write(f"GREETING=token {SECRET_SETTING} and {SECRET_TOKEN}\n")
        body = a.req("GET", "/api/playbooks/hello", cookie=s["cookie"])[2].decode()
        self.assertNotIn(SECRET_SETTING, body)
        self.assertNotIn(SECRET_TOKEN, body)
        # the session id and the CSRF token never appear in a body other than the one that hands out the token
        self.assertNotIn(s["cookie"], "".join(v[2] for p, v in seen.items()))

    def test_audit_has_no_secret(self):
        a = self.env
        a.panel.auth.set_password("a long enough password")
        a.req("POST", "/api/auth/login", body={"password": "SuperSecretGuess-123"})
        s = a.login("my own panel password")
        a.post("/api/auth/password", {"password": "NewSecretPassword-456", "current": "my own panel password"}, s)
        db = sqlite3.connect(os.path.join(a.root, "panel-data", "panel.sqlite"))
        rows = db.execute("SELECT action, target, detail, session, ip FROM audit").fetchall()
        db.close()
        actions = {r[0] for r in rows}
        self.assertTrue({"login_failed", "login_link", "password_changed"} <= actions, actions)
        blob = json.dumps(rows) + open(os.path.join(a.root, "panel-data", "panel.log")).read()
        for secret in ("SuperSecretGuess-123", "NewSecretPassword-456", "my own panel password", "a long enough password", s["cookie"]):
            self.assertNotIn(secret, blob)

    def test_hostile_strings_reach_the_browser_only_as_json_text(self):
        a = self.env
        s = a.login()
        st, h, b = a.req("GET", "/api/history?kind=notification&since=24h&limit=100", cookie=s["cookie"])
        self.assertEqual(st, 200)
        self.assertTrue(h["content-type"][0].startswith("application/json"))
        self.assertEqual(h["x-content-type-options"], ["nosniff"])
        data = json.loads(b)
        titles = " ".join(e.get("title", "") for e in data["events"])
        self.assertIn("<script>alert", titles)  # delivered as data, drawn as text by the UI (checked in the browser test)
        self.assertNotIn("‮", titles + b.decode())  # bidi override characters are removed
        st, h, b = a.req("GET", "/api/overview", cookie=s["cookie"])
        self.assertIn("<img src=x onerror", b.decode())  # hostile status line of the playbook
        self.assertTrue(h["content-type"][0].startswith("application/json"))


if __name__ == "__main__":
    unittest.main()
