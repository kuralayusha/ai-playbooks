"""Server health page: thresholds from server-watch, states, the JSON, size and speed, source rules (read-only, no alerts)."""
import json
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv  # noqa: E402
from test_health_support import FAKE_IS_ACTIVE, SERVER_WATCH, seed_metrics  # noqa: E402
from server import health  # noqa: E402

PANEL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(PANEL, "web")


class Pure(unittest.TestCase):
    def test_evaluate(self):
        th = {"disk_warn": 85, "disk_crit": 95, "mem_avail_warn": 10, "load_factor": 2.0}
        self.assertEqual(health.evaluate({"disk": 84.9, "mem": 90, "load5": 7.9, "cores": 4}, th), {"disk": "ok", "mem": "ok", "load": "ok"})
        self.assertEqual(health.evaluate({"disk": 85, "mem": 90.1, "load5": 8, "cores": 4}, th), {"disk": "warn", "mem": "warn", "load": "warn"})
        self.assertEqual(health.evaluate({"disk": 95}, th), {"disk": "problem"})
        self.assertEqual(health.evaluate({"disk": None, "mem": None}, th), {})

    def test_thin_keeps_gaps_and_the_limit(self):
        rows = [{"ts": i, "cpu": None if i < 500 else float(i), **{k: 1.0 for k in health.SERIES if k != "cpu"}} for i in range(1000)]
        out = health._thin(rows, 360)
        self.assertLessEqual(len(out), 360)
        self.assertIsNone(out[0]["cpu"])
        self.assertIsNotNone(out[-1]["cpu"])

    def test_defaults_without_a_layout(self):
        th = health.thresholds(None)
        self.assertEqual((th["source"], th["monitored"], th["disk_warn"]), ("default", False, 85.0))


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv()
        s = cls.env.s
        s.aipb("install", SERVER_WATCH, "--answers", s.answers(DISK_WARN="70", DISK_CRIT="80", MEM_WARN="20", LOAD_WARN="1.5",
                                                                   SERVICES="cron,bad;name,$(id),idle-svc,--now", CHANNELS="telegram"))
        cls.p = cls.env.start()
        os.environ["AIPB_SERVICE_SYSTEMCTL"] = FAKE_IS_ACTIVE
        cls.auth = cls.env.login()
        seed_metrics(cls.p.db.path)
        cls.p.sampler.sample()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("AIPB_SERVICE_SYSTEMCTL", None)
        cls.env.close()

    def get(self, path):
        return self.env.jget(path, cookie=self.auth["cookie"])

    def test_needs_a_session_and_only_reads(self):
        self.assertEqual(self.env.jget("/api/health")[0], 401)
        for method in ("POST",):
            st = self.env.req(method, "/api/health", body={}, cookie=self.auth["cookie"], headers={"X-CSRF-Token": self.auth["csrf"]})[0]
            self.assertIn(st, (404, 405))
        for page in ("/health", "/usage", "/schedule"):
            self.assertEqual(self.env.req("GET", page)[0], 302)
            self.assertEqual(self.env.req("GET", page, cookie=self.auth["cookie"])[0], 200)

    def test_range_is_validated(self):
        for bad in ("range=1y", "range=1h;x", "range=%00"):
            self.assertEqual(self.get("/api/health?" + bad)[0], 400, bad)

    def test_thresholds_come_from_server_watch(self):
        st, d = self.get("/api/health")
        th = d["thresholds"]
        self.assertEqual((th["source"], th["monitored"], th["disk_warn"], th["disk_crit"], th["mem_avail_warn"], th["load_factor"]),
                         ("server-watch", True, 70.0, 80.0, 20.0, 1.5))
        self.assertEqual(d["limits"]["mem"]["warn"], 80.0)
        self.assertEqual(d["limits"]["disk"], {"warn": 70.0, "crit": 80.0})

    def test_services_are_the_allowlist_only(self):
        st, d = self.get("/api/health")
        self.assertEqual({s["unit"]: s["state"] for s in d["services"]}, {"cron": "active", "idle-svc": "inactive"})

    def test_shape_and_series_alignment(self):
        for rng in ("1h", "24h", "7d"):
            st, d = self.get("/api/health?range=" + rng)
            self.assertEqual(st, 200)
            n = len(d["series"]["ts"])
            self.assertTrue(0 < n <= health.MAX_POINTS)
            for k in health.SERIES:
                self.assertEqual(len(d["series"][k]), n, (rng, k))
            self.assertEqual(d["series"]["ts"], sorted(d["series"]["ts"]))
        self.assertIn("disk", d["stats"])
        self.assertGreater(d["stats"]["disk"]["max"], 85)

    def test_stats_are_exact_even_when_points_are_thinned(self):
        st, d = self.get("/api/health?range=7d")
        rows = self.p.sampler.history(7 * 86400)
        want = max(r["disk"] for r in rows if r["disk"] is not None)
        self.assertEqual(d["stats"]["disk"]["max"], want)
        self.assertGreater(d["points"], health.MAX_POINTS)

    def test_size_and_speed_budget(self):
        t0 = time.perf_counter()
        for _ in range(5):
            st, h, b = self.env.req("GET", "/api/health?range=7d", cookie=self.auth["cookie"])
        per = (time.perf_counter() - t0) / 5
        self.assertLess(len(b), 60 * 1024, f"{len(b)} bytes")
        self.assertLess(per, 0.5, f"{per:.3f} s per 7-day answer")

    def test_it_never_alerts_or_asks_the_ai(self):
        for name in ("health.py", "sampler.py", "sse.py", "usagepage.py", "schedcal.py"):
            src = open(os.path.join(PANEL, "server", name), encoding="utf-8").read()
            code = re.sub(r'""".*?"""', "", src, flags=re.S)
            for bad in ("notify", "ai.call", "ai.ask", "incidents.update", "send_message", "urlopen", "socket.create_connection"):
                self.assertNotIn(bad, code, f"{name} mentions {bad}")
        self.assertNotIn("subprocess", open(os.path.join(PANEL, "server", "sse.py")).read())


class FrontEnd(unittest.TestCase):
    def files(self):
        for base, _, names in os.walk(os.path.join(WEB, "live")):
            for n in names:
                yield os.path.join(base, n)

    def test_no_markup_from_text_and_no_eval(self):
        for p in self.files():
            src = open(p, encoding="utf-8").read()
            for bad in ("innerHTML", "dangerouslySetInnerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "style="):
                self.assertNotIn(bad, src, f"{p}: {bad}")

    def test_live_pages_stay_small_and_out_of_the_first_load(self):
        total = sum(os.path.getsize(p) for p in self.files())
        self.assertLessEqual(total, 60 * 1024, f"{total} bytes")
        app = open(os.path.join(WEB, "js", "app.js"), encoding="utf-8").read()
        self.assertNotIn('from "/static/live/', app)   # only lazy import()
        self.assertIn("/static/live/health.js", app)

    def test_every_key_exists_in_all_four_languages_with_the_same_placeholders(self):
        used = set()
        for p in self.files():
            used |= set(re.findall(r'"(panel\.[a-z0-9_.]*[a-z0-9_])"', open(p, encoding="utf-8").read()))
        used |= {f"panel.health.{g}.{k}" for g, ks in (("m", ("cpu", "mem", "swap", "load", "disk", "net", "uptime")), ("l", ("cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx")),
                                                       ("state", ("ok", "warn", "problem")), ("live", ("live", "paused", "hidden", "connecting", "failed")),
                                                       ("svc", ("active", "inactive", "failed", "activating", "deactivating", "reloading", "unknown")),
                                                       ("range", ("1h", "24h", "7d")), ("range_opt", ("1h", "24h", "7d")))for k in ks}
        used |= {"panel.state.ok", "panel.state.warn", "panel.state.paused"}
        msgs = {l: json.load(open(os.path.join(os.path.dirname(PANEL), "core", "messages", l + ".json"), encoding="utf-8")) for l in ("en", "tr", "de", "es")}
        fields = lambda t: set(re.findall(r"\{(\w+)\}", t))  # noqa: E731
        for prefix in sorted(k for k in used if k.endswith("_")):  # built at run time: "panel.w.level_" + level
            full = {k for k in msgs["en"] if k.startswith(prefix)}
            self.assertTrue(full, prefix)
            used = (used - {prefix}) | full
        for k in sorted(used):
            self.assertIn(k, msgs["en"], k)
            for l in ("tr", "de", "es"):
                self.assertIn(k, msgs[l], (l, k))
                self.assertEqual(fields(msgs[l][k]), fields(msgs["en"][k]), (l, k))


if __name__ == "__main__":
    unittest.main()
