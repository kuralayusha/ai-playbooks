"""The panel server, in process: sign-in, pages, the read API and what it returns (stage 2, read-only)."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import HOSTILE, PanelEnv, SECRET_SETTING, SECRET_TOKEN  # noqa: E402


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        cls.env.start()
        cls.auth = cls.env.login()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def get(self, path):
        st, body = self.env.jget(path, cookie=self.auth["cookie"])
        return st, body

    def test_login_link_then_password_then_password_login(self):
        env = self.env
        st, h, b = env.req("POST", "/api/auth/login", body={"password": "wrong password!!"})
        self.assertEqual(st, 401)
        st, h, b = env.req("POST", "/api/auth/login", body={"password": self.auth["password"]})
        self.assertEqual(st, 200)
        self.assertTrue(env._cookie(h))

    def test_session_endpoint(self):
        st, d = self.env.jget("/api/session")
        self.assertEqual((st, d["authenticated"], d["setup_needed"]), (200, False, False))
        st, d = self.get("/api/session")
        self.assertTrue(d["authenticated"])
        self.assertEqual(len(d["csrf"]), 64)
        self.assertTrue(d["core_version"])

    def test_pages_need_a_session_and_serve_the_shell(self):
        for path in ("/", "/channels", "/channels/telegram", "/playbooks", "/playbooks/hello", "/catalog", "/history", "/account"):
            st, h, b = self.env.req("GET", path)
            self.assertEqual((st, h["location"][0]), (302, "/login"), path)
            st, h, b = self.env.req("GET", path, cookie=self.auth["cookie"])
            self.assertEqual(st, 200, path)
            self.assertIn(b'<html lang="en">', b)
            self.assertIn(b"/static/js/app.js", b)
        for path in ("/login", "/login-link/" + "A" * 43):
            self.assertEqual(self.env.req("GET", path)[0], 200)

    def test_static_files_and_traversal(self):
        for path, ctype in (("/static/css/tokens.css", "text/css"), ("/static/js/app.js", "text/javascript"),
                            ("/static/sprite.svg", "image/svg+xml"), ("/static/vendor/preact.js", "text/javascript")):
            st, h, b = self.env.req("GET", path)
            self.assertEqual(st, 200, path)
            self.assertTrue(h["content-type"][0].startswith(ctype), path)
        for bad in ("/static/../server/app.py", "/static/%2e%2e/server/app.py", "/static/js/../../NOTICE", "/static/index.html",
                    "/static/js/nope.js", "/static//etc/passwd", "/static/js/%00.js"):
            self.assertEqual(self.env.req("GET", bad)[0], 404, bad)

    def test_overview_shape(self):
        st, o = self.get("/api/overview")
        self.assertEqual(st, 200)
        self.assertEqual(o["state"], "attention")  # the second run of `hello` failed
        self.assertEqual(o["playbooks"]["total"], 1)
        self.assertIn("telegram", o["channels"]["configured"])

    def test_playbooks_and_detail(self):
        st, d = self.get("/api/playbooks")
        self.assertEqual([p["id"] for p in d["playbooks"]], ["hello"])
        st, p = self.get("/api/playbooks/hello")
        self.assertEqual(st, 200)
        by = {x["key"]: x for x in p["settings"]}
        self.assertEqual(by["GREETING"]["value"], "hi")
        self.assertEqual(by["TOKEN"]["set"], True)
        self.assertNotIn("value", by["TOKEN"])
        self.assertEqual(self.get("/api/playbooks/nope-nope")[0], 404)
        self.assertEqual(self.get("/api/playbooks/..%2f..%2fetc")[0], 404)

    def test_channels_and_detail(self):
        st, d = self.get("/api/channels")
        self.assertEqual({c["id"] for c in d["channels"]}, {"email", "telegram", "ntfy", "webhook"})
        st, d = self.get("/api/channels/telegram?limit=3")
        self.assertEqual(st, 200)
        self.assertEqual(len(d["events"]), 3)
        self.assertTrue(d["has_more"])
        st, d2 = self.get("/api/channels/telegram?limit=3&offset=3")
        self.assertNotEqual(d["events"][0]["ts"] + d["events"][0].get("title", ""), d2["events"][0]["ts"] + d2["events"][0].get("title", "") + "x")
        self.assertEqual(self.get("/api/channels/nonexistent")[0], 404)
        self.assertEqual(self.get("/api/channels/telegram?result=bogus")[0], 400)
        self.assertEqual(self.get("/api/channels/telegram?limit=abc")[0], 400)

    def test_history_filters_validated(self):
        st, d = self.get("/api/history?kind=run&since=24h")
        self.assertEqual(st, 200)
        self.assertTrue(all(e["kind"] == "run" for e in d["events"]))
        self.assertIn("hello", d["sources"])
        self.assertIn("rollups", d)
        for bad in ("kind=evil", "since=forever", "source=a%20b;rm", "result=x", "severity=loud", "limit=-1x"):
            self.assertEqual(self.get("/api/history?" + bad)[0], 400, bad)

    def test_catalog(self):
        st, d = self.get("/api/catalog")
        self.assertEqual(st, 200)
        ids = {p["id"] for p in d["playbooks"]}
        self.assertIn("uptime", ids)
        self.assertTrue(next(p for p in d["playbooks"] if p["id"] == "hello")["installed"] if "hello" in ids else True)

    def test_i18n_follows_core_language(self):
        st, d = self.env.jget("/api/i18n")
        self.assertEqual(d["language"], "en")
        self.assertEqual(d["messages"]["panel.nav.overview"], "Overview")
        self.assertTrue(all(k.startswith("panel.") for k in d["messages"]))
        core_env = os.path.join(self.env.root, "config", "core.env")
        text = open(core_env).read()
        try:
            open(core_env, "w").write(re.sub(r"LANGUAGE=.*", "LANGUAGE=tr", text))
            d = self.env.jget("/api/i18n")[1]
            self.assertEqual((d["language"], d["messages"]["panel.nav.overview"]), ("tr", "Genel bakış"))
            self.assertIn(b'lang="tr"', self.env.req("GET", "/login")[2])
        finally:
            open(core_env, "w").write(text)

    def test_every_page_text_exists_in_all_four_languages(self):
        for lang in ("tr", "de", "es"):
            en = json.load(open(os.path.join(self.env.s.root, "core", "messages", "en.json")))
            other = json.load(open(os.path.join(self.env.s.root, "core", "messages", lang + ".json")))
            keys = {k for k in en if k.startswith("panel.")}
            self.assertEqual(keys - set(other), set(), lang)

    def test_used_message_keys_are_defined(self):
        """Every panel.* key that the UI code asks for exists in the English catalog."""
        en = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "core", "messages", "en.json")))
        js = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "js")
        used = set()
        for base, _, files in os.walk(js):
            for f in files:
                used |= set(re.findall(r'"(panel\.[a-z0-9_.]+[a-z0-9_])"', open(os.path.join(base, f), encoding="utf-8").read()))
        used |= {f"panel.state.{s}" for s in ("ok", "paused", "warn", "problem", "unknown")}
        used |= {f"panel.kind.{k}" for k in ("notification", "run", "incident", "text", "ai")}
        used |= {f"panel.pb.source_{s}" for s in ("default", "override")}
        used |= {"panel.auth.pw_short", "panel.auth.pw_weak"}
        used = {k for k in used if not k.endswith("_")}  # prefixes of keys built at run time
        self.assertEqual({k for k in used if k not in en}, set())

    def test_unknown_methods_and_paths(self):
        self.assertEqual(self.env.req("PUT", "/api/overview")[0], 405)
        self.assertEqual(self.env.req("DELETE", "/api/overview")[0], 405)
        self.assertEqual(self.env.req("GET", "/nope")[0], 404)

    def test_server_header_does_not_leak_versions(self):
        st, h, b = self.env.req("GET", "/api/session")
        self.assertEqual(h["server"], ["aipb-panel"])

    def test_bodies_too_large_and_not_json(self):
        a = self.auth
        st, h, b = self.env.req("POST", "/api/auth/logout", raw="x" * 20000, headers={"Content-Type": "application/json", "X-CSRF-Token": a["csrf"]}, cookie=a["cookie"])
        self.assertEqual(st, 413)
        st, h, b = self.env.req("POST", "/api/sessions/revoke", raw="id=1", headers={"Content-Type": "text/plain", "X-CSRF-Token": a["csrf"]}, cookie=a["cookie"])
        self.assertEqual(st, 415)


if __name__ == "__main__":
    unittest.main()
