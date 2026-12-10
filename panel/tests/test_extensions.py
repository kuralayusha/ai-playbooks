"""Stage 6: local widget extensions (<root>/panel-ext/<id>/): what they may declare, what the frame may do, and that no
update touches them (DESIGN.md 26.7, threat 4). The in-browser half (no network, no way to the parent) is in e2e_widgets.mjs."""
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import SECRET_SETTING, PanelEnv  # noqa: E402
from widgets_support import PLAYBOOKS, seed, write  # noqa: E402

from server import extensions  # noqa: E402

SCRIPT = 'aipb.onData(function (d) { document.getElementById("root").textContent = Object.keys(d).join(","); }); // </script>'


def make_ext(root, eid="my-view", playbook="uptime", sources=None, script=SCRIPT, **extra):
    base = os.path.join(root, "panel-ext", eid)
    write(os.path.join(base, "extension.json"), {"version": 1, "playbook": playbook, "title": {"en": "My view", "de": "Meine Ansicht"},
          "sources": {"targets": {"state": "state.json", "path": "$.targets[*]"}} if sources is None else sources, **extra})
    write(os.path.join(base, "widget.js"), script)
    return base


class ExtensionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv(data=True)
        cls.env.s.aipb("install", os.path.join(PLAYBOOKS, "uptime"), "--answers",
                       cls.env.s.answers(TARGETS=cls.env.http.url + "/ok", CHANNELS="telegram"))
        seed_dir = tempfile.mkdtemp()
        try:
            src = seed(seed_dir, "uptime")
            shutil.copy(os.path.join(src, "state.json"), os.path.join(cls.env.root, "playbooks", "uptime", "state.json"))
        finally:
            shutil.rmtree(seed_dir)
        cls.env.start()
        cls.auth = cls.env.login()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def setUp(self):
        self.addCleanup(shutil.rmtree, os.path.join(self.env.root, "panel-ext"), ignore_errors=True)

    def get(self, path, cookie=True):
        return self.env.req("GET", path, cookie=self.auth["cookie"] if cookie else None)

    def listing(self):
        return json.loads(self.get("/api/playbooks/uptime/panel")[2])["extensions"]

    def test_listed_with_only_declared_sources(self):
        make_ext(self.env.root)
        (x,) = self.listing()
        self.assertEqual((x["id"], x["title"], x["sources"], x["problem"]), ("my-view", "My view", ["targets"], ""))
        st, _, body = self.get("/api/playbooks/uptime/ext/my-view")
        data = json.loads(body)["data"]
        self.assertEqual((st, sorted(data)), (200, ["targets"]))
        self.assertTrue(data["targets"])
        self.assertNotIn("hunter2pass", body.decode())
        self.assertEqual(self.get("/api/playbooks/uptime/ext/my-view", cookie=False)[0], 401)
        self.assertEqual(self.get("/api/playbooks/hello/ext/my-view")[0], 404)       # another playbook's page
        self.assertEqual(self.get("/api/playbooks/uptime/ext/nothing")[0], 404)

    def test_undeclared_or_forbidden_sources_are_refused(self):
        for bad in ({"state": "../../secrets/hello.env"}, {"state": "config.env"}, {"summary": {"playbook": "hello"}},
                    {"events": {"source": "hello"}}, {"config": ["NOPE"]}, {"timeline": {}}, {"shell": "id"}, "x"):
            make_ext(self.env.root, sources={"a": bad})
            (x,) = self.listing()
            self.assertEqual((x["problem"], x["sources"]), ("bad_source", []), bad)
            self.assertEqual(self.get("/api/playbooks/uptime/ext/my-view")[0], 404, bad)

    def test_frame_headers_and_content(self):
        make_ext(self.env.root)
        st, h, body = self.get("/ext/my-view/frame")
        self.assertEqual(st, 200)
        self.assertEqual(h["content-security-policy"], [extensions.FRAME_CSP])
        csp = h["content-security-policy"][0]
        for part in ("sandbox allow-scripts;", "default-src 'none'", "frame-ancestors 'self'", "form-action 'none'"):
            self.assertIn(part, csp)
        for part in ("allow-same-origin", "connect-src", "'self' data", "unsafe", "http"):
            self.assertNotIn(part, csp)
        self.assertNotIn("access-control-allow-origin", h)
        self.assertEqual(h["cache-control"], ["no-store"])
        html = body.decode()
        self.assertNotIn(SCRIPT, html)                                # carried as a data: URL, so it cannot break out
        scripts = [base64.b64decode(x).decode() for x in re.findall(r'src="data:text/javascript;charset=utf-8;base64,([^"]+)"', html)]
        self.assertEqual(scripts[1], SCRIPT)
        self.assertNotIn(SECRET_SETTING, html)
        self.assertEqual(self.get("/ext/my-view/frame", cookie=False)[0], 401)
        for path in ("/ext/nothing/frame", "/ext/../frame", "/ext/my-view/widget.js", "/ext/my-view/frame/x", "/static/../panel-ext/my-view/widget.js"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.env.req("POST", "/ext/my-view/frame", cookie=self.auth["cookie"], body={})[0], 404)

    def test_broken_extensions_are_reported_not_fatal(self):
        base = make_ext(self.env.root)
        os.unlink(os.path.join(base, "widget.js"))
        os.symlink(os.path.join(self.env.root, "secrets", "hello.env"), os.path.join(base, "widget.js"))
        self.assertEqual(self.listing()[0]["problem"], "no_script")
        st, _, body = self.get("/ext/my-view/frame")
        self.assertEqual(st, 404)
        self.assertNotIn(SECRET_SETTING, body.decode())
        make_ext(self.env.root, script="//" + "x" * extensions.SCRIPT_MAX)
        os.unlink(os.path.join(base, "widget.js"))
        write(os.path.join(base, "widget.js"), "//" + "x" * extensions.SCRIPT_MAX)
        self.assertEqual(self.listing()[0]["problem"], "too_large")
        make_ext(self.env.root, eid="bad-one", sources={"UP": {}})
        write(os.path.join(self.env.root, "panel-ext", "junk", "extension.json"), "{")
        self.assertEqual({x["id"]: x["problem"] for x in self.listing()}, {"bad-one": "bad_manifest", "my-view": "too_large"})
        make_ext(self.env.root, eid="path-script", script="x", **{"style": "../x.css"})
        self.assertIn("bad_manifest", [x["problem"] for x in self.listing()])

    def test_update_never_touches_extensions(self):
        base = make_ext(self.env.root)
        before = {n: open(os.path.join(base, n)).read() for n in os.listdir(base)}
        newer = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, newer, ignore_errors=True)
        src = os.path.join(newer, "uptime")
        shutil.copytree(os.path.join(PLAYBOOKS, "uptime"), src)
        m = json.load(open(os.path.join(src, "playbook.json")))
        m["version"] = "9.0.0"
        write(os.path.join(src, "playbook.json"), m)
        self.env.s.aipb("update", src)
        self.assertEqual({n: open(os.path.join(base, n)).read() for n in os.listdir(base)}, before)


if __name__ == "__main__":
    unittest.main()
