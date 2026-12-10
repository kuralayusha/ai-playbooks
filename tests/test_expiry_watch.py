"""Expiry-watch playbook: thresholds, renewals, TLS problems, RDAP, manual dates, certbot gating, retries.

Certificates are real: generated with the `openssl` binary (the whole TLS part is skipped, with a message, if it
is missing) and served by a local TLS server. Time is simulated with EXPIRY_NOW, RDAP is a local mock
(EXPIRY_RDAP_BASE), notifications go to MockHTTP through an ntfy channel.
"""
import datetime
import importlib.util
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

PLAYBOOK = os.path.join(REPO, "playbooks", "expiry-watch")
DAY = 86400
HAVE_OPENSSL = shutil.which("openssl") is not None
NEED_OPENSSL = unittest.skipUnless(HAVE_OPENSSL, "the `openssl` command is not installed: TLS tests skipped "
                                                  "(install it, e.g. `apt-get install openssl`)")

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location("expiry_run", os.path.join(PLAYBOOK, "run.py"))
ew = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ew)


def closed_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# --- certificates ---------------------------------------------------------------------------------

class CertFactory:
    """A throw-away CA that signs leaf certificates with chosen validity dates."""

    def __init__(self, directory):
        self.d = directory
        self.n = 0
        self.ca_key, self.ca_pem = os.path.join(directory, "ca.key"), os.path.join(directory, "ca.pem")
        self.cnf = os.path.join(directory, "ca.cnf")
        write(os.path.join(directory, "index.txt"), "")
        write(os.path.join(directory, "serial"), "1000\n")
        write(self.cnf, f"""[ca]
default_ca = CA_default
[CA_default]
dir = {directory}
database = {directory}/index.txt
new_certs_dir = {directory}
serial = {directory}/serial
private_key = {self.ca_key}
certificate = {self.ca_pem}
default_md = sha256
policy = pol
unique_subject = no
[pol]
commonName = supplied
""")
        self.run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                 "-keyout", self.ca_key, "-out", self.ca_pem, "-subj", "/CN=Test CA", "-days", "30",
                 "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                 # LibreSSL (macOS) omits the key identifiers Python's strict verification wants
                 "-addext", "subjectKeyIdentifier=hash")

    def run(self, *args):
        r = subprocess.run(["openssl", *args], capture_output=True, text=True, cwd=self.d)
        if r.returncode != 0:
            raise AssertionError(f"openssl {' '.join(args)} failed:\n{r.stderr}")

    @staticmethod
    def stamp(ts):
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%y%m%d%H%M%SZ")

    def leaf(self, not_before, not_after, san="DNS:localhost"):
        """-> (cert file, key file), valid between the two epoch times, signed by the test CA."""
        self.n += 1
        key, csr, pem = (os.path.join(self.d, f"leaf{self.n}.{x}") for x in ("key", "csr", "pem"))
        ext = os.path.join(self.d, f"ext{self.n}.cnf")
        write(ext, f"subjectAltName={san}\nauthorityKeyIdentifier=keyid:always\n")
        self.run("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                 "-keyout", key, "-out", csr, "-subj", "/CN=localhost")
        self.run("ca", "-batch", "-config", self.cnf, "-in", csr, "-out", pem, "-notext", "-extfile", ext,
                 "-startdate", self.stamp(not_before), "-enddate", self.stamp(not_after))
        return pem, key

    def self_signed(self):
        self.n += 1
        key, pem = os.path.join(self.d, f"ss{self.n}.key"), os.path.join(self.d, f"ss{self.n}.pem")
        self.run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key,
                 "-out", pem, "-subj", "/CN=localhost", "-days", "40", "-addext", "subjectAltName=DNS:localhost",
                 "-addext", "subjectKeyIdentifier=hash")
        return pem, key


class TLSServer:
    """Serves whatever certificate files are at `cert`/`key` right now (so a 'renewal' is a file copy)."""

    def __init__(self, cert, key):
        import socket
        self.cert, self.key = cert, key
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(self.cert, self.key)
                conn.settimeout(5)
                with ctx.wrap_socket(conn, server_side=True) as t:
                    t.recv(1)
            except (OSError, ssl.SSLError):
                pass
            finally:
                conn.close()

    def close(self):
        self.stop = True
        self.sock.close()


# --- RDAP mock ------------------------------------------------------------------------------------

class RdapMock:
    """/domain/<name>: answers from `domains` {name: (status, json)}; /registry/<name> is where redirects go."""

    def __init__(self):
        self.domains, self.requests = {}, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append(self.path)
                kind, _, name = self.path.strip("/").partition("/")
                if kind == "domain" and name in outer.domains:      # rdap.org style: redirect to the registry
                    self.send_response(302)
                    self.send_header("Location", f"/registry/{name}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code, obj = (200, outer.domains[name]) if kind == "registry" else (404, {"errorCode": 404})
                if kind == "registry" and isinstance(obj, tuple):
                    code, obj = obj
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/rdap+json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def set(self, name, expires, registrar="Example Registrar Ltd"):
        self.domains[name] = {"ldhName": name, "events": [
            {"eventAction": "registration", "eventDate": "2015-01-01T00:00:00Z"},
            {"eventAction": "expiration", "eventDate": expires}],
            "entities": [{"roles": ["registrar"], "vcardArray": ["vcard", [["fn", {}, "text", registrar]]]}]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- unit tests -----------------------------------------------------------------------------------

class ExpiryUnit(unittest.TestCase):
    def test_hosts(self):
        self.assertEqual(ew.parse_hosts("Example.com, mail.example.com:993 ,https://example.com/x,[::1]:8443"),
                         [("example.com", 443), ("mail.example.com", 993), ("::1", 8443)])
        for bad in ("a.com:abc", "a.com:0", "a.com:99999"):
            with self.assertRaises(ew.ConfigError, msg=bad):
                ew.parse_hosts(bad)

    def test_domains(self):
        self.assertEqual(ew.parse_domains("Example.COM, https://shop.io/a, example.com"), ["example.com", "shop.io"])
        with self.assertRaises(ew.ConfigError):
            ew.parse_domains("localhost")

    def test_manual(self):
        got = ew.parse_manual("GitHub token=2027-03-01, passport = 2029-08-15")
        self.assertEqual(got, [("GitHub token", datetime.date(2027, 3, 1)), ("passport", datetime.date(2029, 8, 15))])
        for bad in ("nodate", "x=2027-13-01", "=2027-01-01", "x=2027-01-01,x=2028-01-01", "x=tomorrow"):
            with self.assertRaises(ew.ConfigError, msg=bad):
                ew.parse_manual(bad)

    def test_warn_days_and_config(self):
        self.assertEqual(ew.parse_warn_days("1, 7,30,7"), [30, 7, 1])
        for bad in ("", "a,b", "-1", "9999"):
            with self.assertRaises(ew.ConfigError, msg=bad):
                ew.parse_warn_days(bad)
        with self.assertRaises(ew.ConfigError):
            ew.load_config({"CHANNELS": "ntfy"})                   # nothing to watch
        conf = ew.load_config({"MANUAL": "x=2027-01-01", "CHANNELS": "ntfy"})
        self.assertFalse(conf["renew"])
        self.assertEqual(conf["warn"], [30, 14, 7, 3, 1])
        self.assertEqual(conf["history"], "none")

    def test_bands(self):
        w = [30, 14, 7, 3, 1]
        self.assertIsNone(ew.due_band(31, w))
        self.assertEqual([ew.due_band(d, w) for d in (30, 20, 14, 8, 7, 4, 3, 2, 1, 0, -1)],
                         [30, 30, 14, 14, 7, 7, 3, 3, 1, 1, -1])
        self.assertEqual(ew.due_band(5, [10]), 10)

    def test_dates(self):
        self.assertEqual(ew.parse_iso_time("2027-05-01T12:00:00Z"), ew.parse_iso_time("2027-05-01T15:00:00+03:00"))
        self.assertEqual(ew.parse_iso_time("2027-05-01T12:00:00.123Z"), ew.parse_iso_time("2027-05-01 12:00:00"))
        self.assertEqual(ew.parse_iso_time("2027-05-01"), ew.parse_iso_time("2027-05-01T00:00:00Z"))
        with self.assertRaises(ValueError):
            ew.parse_iso_time("soon")
        self.assertEqual(ew.days_from_ts(1000 + 3 * DAY + 5, 1000), 3)
        self.assertEqual(ew.days_from_ts(1000 - 5, 1000), -1)

    def test_only_allowlisted_commands_run(self):
        for argv in (("rm", "-rf", "/"), ("certbot", "renew"), ("certbot", "renew", "--force-renewal"),
                     ("certbot", "delete"), ("systemctl", "restart", "nginx")):
            for repair in (False, True):
                with self.assertRaises(ValueError, msg=str(argv)):
                    ew.run_allowed(argv, repair=repair)
        with self.assertRaises(ValueError):                      # a repair is not a diagnostic and vice versa
            ew.run_allowed(("certbot", "renew", "--quiet"), repair=False)
        with self.assertRaises(ValueError):
            ew.run_allowed(("certbot", "certificates"), repair=True)

    def test_not_local(self):
        self.assertFalse(ew.Server().is_local("203.0.113.5"))    # TEST-NET, not an address of this machine
        self.assertTrue(ew.Server().is_local("127.0.0.1"))

    @NEED_OPENSSL
    def test_der_date_matches_python(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = CertFactory(d)
            t = int(time.time())
            pem, _ = f.leaf(t - DAY, t + 10 * DAY + 3661)
            der = ssl.PEM_cert_to_DER_cert(read(pem))
            self.assertEqual(ew.not_after_from_der(der), t + 10 * DAY + 3661)


# --- integration ----------------------------------------------------------------------------------

class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.env["TZ"] = "UTC"
        self.s.aipb("init", "--scope", "user")
        self.channel(self.http.url)
        self.pdir = os.path.join(self.s.root, "playbooks", "expiry-watch")
        self.cleanups = []

    def tearDown(self):
        for c in self.cleanups:
            c()
        self.http.close()
        self.s.cleanup()

    def channel(self, url):
        self.s.aipb("channel", "add", "ntfy", "--answers", self.s.answers(NTFY_SERVER=url, NTFY_TOPIC="expiry-test-topic"))

    def install(self, **kv):
        answers = dict(CHANNELS="ntfy")
        answers.update(kv)
        self.s.aipb("install", PLAYBOOK, "--answers", self.s.answers(**answers))

    def run_at(self, t, env=None, rc=0):
        r = self.s.aipb("run", "expiry-watch", env=dict({"EXPIRY_NOW": str(t)}, **(env or {})), check=False)
        self.assertEqual(r.returncode, rc, read(os.path.join(self.pdir, "logs", "run.log")))
        return r

    def sent(self):
        return [r["json"] for r in self.http.requests if r["path"] == "/"]

    def state(self):
        return json.loads(read(os.path.join(self.pdir, "state.json")))["items"]

    def log(self):
        return read(os.path.join(self.pdir, "logs", "run.log"))


class ManualTests(Base):
    T = 1_800_000_000          # 2027-01-15 08:00 UTC

    def day(self, n):
        return (datetime.datetime.fromtimestamp(self.T, datetime.timezone.utc).date() + datetime.timedelta(days=n)).isoformat()

    def test_each_threshold_alerts_exactly_once(self):
        self.install(MANUAL=f"GitHub token={self.day(40)}")
        expected = {}   # days offset -> expected number of messages so far
        count = 0
        # Day offsets 0..40 left; one run per day. Thresholds 30,14,7,3,1, then expired.
        for passed in range(0, 43):
            self.run_at(self.T + passed * DAY)
            left = 40 - passed
            if left in (30, 14, 7, 3, 1, -1):
                count += 1
            self.assertEqual(len(self.sent()), count, f"after {passed} days ({left} left)")
        titles = [m["title"] for m in self.sent()]
        self.assertIn("GitHub token: 30 days left", titles[0])
        self.assertIn("1 day left", titles[4])
        self.assertIn("EXPIRED: GitHub token", titles[5])
        self.assertEqual([m["priority"] for m in self.sent()], [4, 4, 4, 5, 5, 5])   # warning above 3 days, else critical
        body = self.sent()[0]["message"]
        self.assertIn(self.day(40), body)
        self.assertIn("What to do:", body)

    def test_jump_into_a_band_alerts_once_for_the_most_urgent(self):
        self.install(MANUAL=f"passport={self.day(5)}")             # first seen with 5 days left
        self.run_at(self.T)
        self.run_at(self.T + 3600)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("passport: 5 days left", self.sent()[0]["title"])

    def test_nothing_sent_when_far_away_or_when_all_fine(self):
        self.install(MANUAL=f"passport={self.day(400)}")
        self.run_at(self.T)
        self.assertEqual(self.sent(), [])
        self.assertIn("OK   passport", self.log())

    def test_renewed_date_resets_and_announces(self):
        self.install(MANUAL=f"api key={self.day(10)}")
        self.run_at(self.T)
        self.assertEqual(len(self.sent()), 1)
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace(self.day(10), self.day(100)))
        self.run_at(self.T + DAY)
        msgs = self.sent()
        self.assertEqual(len(msgs), 2)
        self.assertIn("RENEWED: api key", msgs[1]["title"])
        self.assertEqual(msgs[1]["tags"], ["white_check_mark"])
        self.assertIn(self.day(100), msgs[1]["message"])
        self.run_at(self.T + 2 * DAY)
        self.assertEqual(len(self.sent()), 2)
        # the new date works its way through the thresholds again
        self.run_at(self.T + 71 * DAY)                              # 100 - 71 = 29 days left
        self.assertEqual(len(self.sent()), 3)
        self.assertIn("29 days left", self.sent()[2]["title"])

    def test_renewal_without_earlier_alert_is_silent(self):
        self.install(MANUAL=f"license={self.day(100)}")
        self.run_at(self.T)
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace(self.day(100), self.day(300)))
        self.run_at(self.T + DAY)
        self.assertEqual(self.sent(), [])

    def test_custom_warn_days(self):
        self.install(MANUAL=f"x={self.day(20)}", WARN_DAYS="21,2")
        self.run_at(self.T)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("20 days left", self.sent()[0]["title"])
        self.run_at(self.T + 17 * DAY)                              # 3 left: not a step
        self.assertEqual(len(self.sent()), 1)
        self.run_at(self.T + 18 * DAY)                              # 2 left
        self.assertEqual(len(self.sent()), 2)

    def test_removed_item_state_is_dropped(self):
        self.install(MANUAL=f"a={self.day(10)},b={self.day(500)}")
        self.run_at(self.T)
        self.assertEqual(sorted(self.state()), ["manual:a", "manual:b"])
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace(f"a={self.day(10)},", ""))
        self.run_at(self.T + DAY)
        self.assertEqual(sorted(self.state()), ["manual:b"])

    def test_bad_config_is_rc1_and_names_the_key(self):
        self.install(MANUAL="passport=15.08.2029")
        r = self.run_at(self.T, rc=1)
        self.assertIn("MANUAL entry", self.log())
        self.assertEqual(self.sent(), [])

    def test_channel_failure_retries_next_day_and_alerts_once(self):
        self.channel(f"http://127.0.0.1:{closed_port()}")           # nobody listens: delivery fails
        self.install(MANUAL=f"token={self.day(10)}")
        self.run_at(self.T, rc=2)
        self.assertIsNone(self.state()["manual:token"]["alerted"])
        self.channel(self.http.url)                                 # the channel is fixed
        self.run_at(self.T + DAY)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("token: 9 days left", self.sent()[0]["title"])  # current numbers, not stale ones
        self.assertEqual(self.state()["manual:token"]["alerted"], 14)
        self.run_at(self.T + 2 * DAY)
        self.assertEqual(len(self.sent()), 1)

    def summary(self):
        return json.loads(read(os.path.join(self.pdir, "summary.json")))

    def test_summary_next_expiry_and_window_count(self):
        self.install(MANUAL=f"a={self.day(20)},b={self.day(100)},c={self.day(25)}")
        self.run_at(self.T)
        sm = self.summary()
        self.assertEqual(sm["status"], "warn")                      # a and c are inside the 30-day window
        self.assertEqual(sm["line"], f"Next: a {self.day(20)}, expires in 20 days; 2 within 30 d")

    def test_summary_ok_and_problem(self):
        self.install(MANUAL=f"a={self.day(100)}")
        self.run_at(self.T)
        self.assertEqual(self.summary()["status"], "ok")
        self.assertIn("0 within 30 d", self.summary()["line"])
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace(self.day(100), self.day(2)))
        self.run_at(self.T)
        self.assertEqual(self.summary()["status"], "problem")       # critical: 3 days or less
        self.assertIn("a ", self.summary()["line"])

    def test_summary_nothing_readable_is_unknown(self):
        conf = ew.load_config({"MANUAL": "a=2030-01-01", "CHANNELS": "ntfy"})
        items = ew.build_items(conf)
        results = {it["key"]: {"ok": False, "error": "x"} for it in items}
        state = {it["key"]: {**ew.fresh(), "fail_days": 4} for it in items}
        status, line = ew.summarize(conf, items, results, state)
        self.assertEqual(status, "unknown")
        self.assertIn("1 items", line)

    def test_held_counts_as_delivered_and_is_not_retried(self):
        self.assertTrue(ew._delivered("ok"))
        self.assertTrue(ew._delivered("held"))
        self.assertFalse(ew._delivered("boom"))
        import aipb.notify as notify
        old = notify.send
        notify.send = lambda *a, **k: {"ntfy": "held"}
        try:
            self.assertTrue(ew.send({"channels": ["ntfy"]}, "t", "b", "warning", ""))
        finally:
            notify.send = old

    def test_history(self):
        self.install(MANUAL=f"a={self.day(10)}", HISTORY="summary")
        self.run_at(self.T)
        self.run_at(self.T + DAY)
        files = os.listdir(os.path.join(self.pdir, "data"))
        self.assertEqual(len(files), 2)
        rows = [json.loads(read(os.path.join(self.pdir, "data", f))) for f in sorted(files)]
        self.assertEqual({r["name"] for r in rows}, {"a"})
        self.assertEqual([r["days_left"] for r in rows], [10, 9])
        self.assertEqual(set(rows[0]), {"at", "kind", "name", "ok", "expiry", "days_left"})

    def test_history_none_writes_nothing(self):
        self.install(MANUAL=f"a={self.day(10)}")
        self.run_at(self.T)
        self.assertEqual(os.listdir(os.path.join(self.pdir, "data")), [])


class DomainTests(Base):
    T = 1_800_000_000

    def setUp(self):
        super().setUp()
        self.rdap = RdapMock()
        self.s.env["EXPIRY_RDAP_BASE"] = self.rdap.url

    def tearDown(self):
        self.rdap.close()
        super().tearDown()

    def test_rdap_success_follows_redirect_and_alerts_with_registrar(self):
        self.rdap.set("example.com", iso(self.T + 20 * DAY + 600))
        self.install(DOMAINS="example.com")
        self.run_at(self.T)
        self.assertIn("/domain/example.com", self.rdap.requests)
        self.assertIn("/registry/example.com", self.rdap.requests)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("Domain example.com: 20 days left", msgs[0]["title"])
        self.assertIn("Example Registrar Ltd", msgs[0]["message"])
        self.assertIn("auto-renew", msgs[0]["message"])
        self.assertIn("lookup.icann.org", msgs[0]["click"])
        self.run_at(self.T + DAY // 2)
        self.assertEqual(len(self.sent()), 1)

    def test_rdap_without_registrar_gives_lookup_link_text(self):
        self.rdap.set("example.com", iso(self.T + 5 * DAY + 600), registrar="")
        self.rdap.domains["example.com"]["entities"] = []
        self.install(DOMAINS="example.com")
        self.run_at(self.T)
        self.assertIn("Not sure who your registrar is?", self.sent()[0]["message"])

    def test_domain_renewed_resets(self):
        self.rdap.set("example.com", iso(self.T + 5 * DAY + 600))
        self.install(DOMAINS="example.com")
        self.run_at(self.T)
        self.rdap.set("example.com", iso(self.T + 370 * DAY))
        self.run_at(self.T + DAY)
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("RENEWED: Domain example.com", self.sent()[1]["title"])

    def test_rdap_404_says_so_once(self):
        self.install(DOMAINS="nowhere.example")
        self.run_at(self.T)
        self.run_at(self.T + DAY)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("No registration data found for nowhere.example", msgs[0]["message"])
        self.assertIn("add it as a manual date", msgs[0]["message"])

    def test_tr_domain_needs_manual_date_and_makes_no_request(self):
        self.install(DOMAINS="shop.com.tr")
        self.run_at(self.T)
        self.assertEqual(self.rdap.requests, [])
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("No automatic date is available for .tr domains", msgs[0]["message"])
        self.assertIn("shop.com.tr=YYYY-MM-DD", msgs[0]["message"])
        self.run_at(self.T + DAY)
        self.assertEqual(len(self.sent()), 1, "the notice is sent once, not every day")

    def test_tr_domain_as_manual_item_works(self):
        day = (datetime.datetime.fromtimestamp(self.T, datetime.timezone.utc).date() + datetime.timedelta(days=12)).isoformat()
        self.install(MANUAL=f"shop.com.tr={day}")
        self.run_at(self.T)
        self.assertIn("shop.com.tr: 12 days left", self.sent()[0]["title"])

    def test_rdap_server_error_is_quiet_until_it_lasts(self):
        self.rdap.domains["example.com"] = (503, {"error": "busy"})
        self.install(DOMAINS="example.com")
        for i in range(2):
            self.run_at(self.T + i * DAY)
        self.assertEqual(self.sent(), [])
        self.run_at(self.T + 2 * DAY)                              # third day in a row
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("Cannot check example.com", self.sent()[0]["title"])
        self.assertIn("HTTP 503", self.sent()[0]["message"])
        self.run_at(self.T + 3 * DAY)
        self.assertEqual(len(self.sent()), 1)

    def test_registry_without_expiry_date(self):
        self.rdap.domains["example.org"] = {"ldhName": "example.org", "events": []}
        self.install(DOMAINS="example.org")
        self.run_at(self.T)
        self.assertIn("publishes no expiry date", self.sent()[0]["message"])


@NEED_OPENSSL
class TLSTests(Base):
    def setUp(self):
        super().setUp()
        self.now = int(time.time())
        self.certs = CertFactory(self.s.dir)
        self.s.env["SSL_CERT_FILE"] = self.certs.ca_pem          # trust the test CA only
        self.servers = []

    def tearDown(self):
        for srv in self.servers:
            srv.close()
        super().tearDown()

    def serve(self, cert, key, copy=True):
        if copy:   # served from copies, so a "renewal" can overwrite them
            c, k = os.path.join(self.s.dir, f"served{len(self.servers)}.pem"), os.path.join(self.s.dir, f"served{len(self.servers)}.key")
            shutil.copy(cert, c)
            shutil.copy(key, k)
            cert, key = c, k
        srv = TLSServer(cert, key)
        self.servers.append(srv)
        return srv

    def good(self, days_left):
        """A valid certificate with `days_left` whole days (plus 1 h) left at self.now."""
        return self.certs.leaf(self.now - 5 * DAY, self.now + days_left * DAY + 3600)

    def test_certificate_thresholds_once_each(self):
        srv = self.serve(*self.good(40))
        self.install(HOSTS=f"localhost:{srv.port}")
        count = 0
        for left in (40, 31, 30, 29, 15, 14, 13, 8, 7, 6, 4, 3, 2, 1, 0, -1, -2):   # days left on each run
            self.run_at(self.now + (40 - left) * DAY)
            if left in (30, 14, 7, 3, 1, -1):
                count += 1
            self.assertEqual(len(self.sent()), count, f"with {left} days left")
        msgs = self.sent()
        self.assertIn("HTTPS certificate localhost:%d: 30 days left" % srv.port, msgs[0]["title"])
        self.assertIn("EXPIRED", msgs[-1]["title"])
        self.assertEqual(msgs[-1]["priority"], 5)
        self.assertIn("security warning", msgs[0]["message"])
        self.assertIn("What to do:", msgs[0]["message"])

    def test_really_expired_certificate_is_read_and_reported(self):
        srv = self.serve(*self.certs.leaf(self.now - 30 * DAY, self.now - DAY - 3600))
        self.install(HOSTS=f"localhost:{srv.port}")
        self.run_at(self.now)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1, [m["title"] for m in msgs])
        self.assertIn("EXPIRED", msgs[0]["title"])
        self.assertIn("expired", msgs[0]["message"])
        self.assertEqual(msgs[0]["priority"], 5)
        self.run_at(self.now + DAY)
        self.assertEqual(len(self.sent()), 1)

    def test_untrusted_self_signed_certificate(self):
        srv = self.serve(*self.certs.self_signed())
        self.install(HOSTS=f"localhost:{srv.port}")
        self.run_at(self.now)
        msgs = self.sent()
        titles = [m["title"] for m in msgs]
        self.assertEqual(len(msgs), 1, titles)          # only the problem: 40 days left is before the first step
        problem = [m for m in msgs if "Certificate problem" in m["title"]][0]
        self.assertIn("self-signed", problem["message"])
        self.assertIn("not trusted", problem["message"])
        self.assertEqual(problem["priority"], 5)

    def test_unknown_issuer_is_explained(self):
        srv = self.serve(*self.good(100))
        self.s.env["SSL_CERT_FILE"] = "/nonexistent"                # this server does not know the CA
        self.install(HOSTS=f"localhost:{srv.port}")
        self.run_at(self.now)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("is incomplete or its issuer is unknown", msgs[0]["message"])
        self.run_at(self.now + DAY)
        self.assertEqual(len(self.sent()), 1, "the same problem is reported once")

    def test_hostname_mismatch_and_problem_solved(self):
        srv = self.serve(*self.good(100))
        self.install(HOSTS=f"127.0.0.1:{srv.port}")                 # certificate is for 'localhost'
        self.run_at(self.now)
        self.assertIn("does not belong to the name 127.0.0.1", self.sent()[0]["message"])
        pem, key = self.certs.leaf(self.now - DAY, self.now + 100 * DAY, san="IP:127.0.0.1")
        shutil.copy(pem, srv.cert)
        shutil.copy(key, srv.key)
        self.run_at(self.now + DAY)
        msgs = self.sent()
        self.assertEqual(len(msgs), 2)
        self.assertIn("Certificate problem solved", msgs[1]["title"])

    def test_unreachable_host_is_only_news_after_three_days(self):
        self.install(HOSTS=f"localhost:{closed_port()}")
        for i in range(2):
            self.run_at(self.now + i * DAY)
        self.assertEqual(self.sent(), [])
        self.assertIn("refused the connection", self.log())
        self.run_at(self.now + 2 * DAY)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("Cannot check localhost", self.sent()[0]["title"])

    def test_advice_without_and_with_auto_renew(self):
        srv = self.serve(*self.good(10))
        self.install(HOSTS=f"localhost:{srv.port}")
        self.fake_bin()
        self.run_at(self.now)
        self.assertIn("I found no automatic renewal on this server", self.sent()[0]["message"])
        self.s.env["FAKE_TIMER"] = "1"
        write(os.path.join(self.pdir, "state.json"), json.dumps({"version": 1, "items": {}}))
        self.run_at(self.now + 3600)
        self.assertIn("automatic renewal seems set up", self.sent()[1]["message"])

    def test_remote_host_gets_remote_advice(self):
        # a host that is not this server: only the wording is under test
        self.assertIn("is not this server", ew.tls_todo("example.com", False, "", 10))
        self.assertIn("seems set up", ew.tls_todo("example.com", True, "a renewal timer (systemd)", 10))

    # --- certbot -------------------------------------------------------------------------------

    def fake_bin(self):
        b = os.path.join(self.s.dir, "fakebin")
        os.makedirs(b, exist_ok=True)
        log = os.path.join(self.s.dir, "calls.log")
        scripts = {
            "certbot": f'echo "certbot $*" >> {log}\n'
                       'if [ "$1" = renew ]; then\n'
                       '  [ "$FAKE_CERTBOT" = fail ] && { echo "Challenge failed for domain example" >&2; exit 1; }\n'
                       '  [ "$FAKE_CERTBOT" = renew ] && { cp "$FAKE_NEW_CERT" "$FAKE_SERVED_CERT"; cp "$FAKE_NEW_KEY" "$FAKE_SERVED_KEY"; }\n'
                       '  exit 0\nfi\n'
                       'if [ "$1" = certificates ]; then echo "    Domains: localhost"; fi\nexit 0\n',
            "systemctl": f'echo "systemctl $*" >> {log}\n'
                         '[ "$FAKE_TIMER" = 1 ] && echo "Mon 2027-01-18 03:00:00 UTC 5h left certbot.timer certbot.service"\nexit 0\n',
            "sudo": f'echo "sudo $*" >> {log}\nshift\nexec "$@"\n',
        }
        for name, body in scripts.items():
            p = os.path.join(b, name)
            write(p, "#!/bin/sh\n" + body)
            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        self.s.env["PATH"] = b + os.pathsep + self.s.env.get("PATH", "")
        return b

    def calls(self):
        p = os.path.join(self.s.dir, "calls.log")
        return read(p).splitlines() if os.path.exists(p) else []

    def renew_calls(self):
        return [c for c in self.calls() if c.startswith("certbot renew")]

    def test_certbot_is_off_by_default(self):
        srv = self.serve(*self.good(10))
        self.fake_bin()
        self.install(HOSTS=f"localhost:{srv.port}")                # CERTBOT_RENEW not given
        self.run_at(self.now)
        self.assertEqual(self.renew_calls(), [])
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("I ran", self.sent()[0]["message"])

    def test_certbot_on_renews_and_reports(self):
        srv = self.serve(*self.good(10))
        newpem, newkey = self.certs.leaf(self.now - DAY, self.now + 90 * DAY)
        self.fake_bin()
        self.s.env.update(FAKE_CERTBOT="renew", FAKE_NEW_CERT=newpem, FAKE_NEW_KEY=newkey,
                          FAKE_SERVED_CERT=srv.cert, FAKE_SERVED_KEY=srv.key)
        self.install(HOSTS=f"localhost:{srv.port}", CERTBOT_RENEW="on")
        self.run_at(self.now)
        self.assertEqual(self.renew_calls(), ["certbot renew --quiet"])
        msgs = self.sent()
        self.assertEqual(len(msgs), 1, [m["title"] for m in msgs])
        self.assertEqual(msgs[0]["tags"], ["white_check_mark"])
        self.assertIn("the certificate was renewed", msgs[0]["message"])
        self.assertEqual(self.state()[f"tls:localhost:{srv.port}"]["alerted"], None)

    def test_certbot_failure_gives_remedy_and_is_limited_to_once_per_24h(self):
        srv = self.serve(*self.good(10))
        self.fake_bin()
        self.s.env["FAKE_CERTBOT"] = "fail"
        self.install(HOSTS=f"localhost:{srv.port}", CERTBOT_RENEW="on")
        self.run_at(self.now)
        self.assertEqual(len(self.renew_calls()), 1)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assertIn("did not help", msgs[0]["message"])
        self.assertIn("Challenge failed", msgs[0]["message"])
        self.assertIn("sudo certbot renew", msgs[0]["message"])
        self.run_at(self.now + 3600)
        self.run_at(self.now + 23 * 3600)
        self.assertEqual(len(self.renew_calls()), 1, "no second attempt inside 24 hours")
        self.run_at(self.now + 25 * 3600)
        self.assertEqual(len(self.renew_calls()), 2)
        self.assertEqual(len(self.sent()), 2, "the retry is reported, once per attempt")

    def test_certbot_not_attempted_outside_first_step_or_for_other_commands(self):
        srv = self.serve(*self.good(60))                            # more than 30 days left
        self.fake_bin()
        self.install(HOSTS=f"localhost:{srv.port}", CERTBOT_RENEW="on")
        self.run_at(self.now)
        self.assertEqual(self.renew_calls(), [])
        srv2 = self.serve(*self.good(10))
        write(os.path.join(self.pdir, "config.env"),
              read(os.path.join(self.pdir, "config.env")).replace(f"localhost:{srv.port}", f"localhost:{srv2.port}"))
        self.run_at(self.now)
        self.assertEqual(len(self.renew_calls()), 1)
        allowed = {"certbot renew --quiet", "certbot certificates", "systemctl list-timers --no-pager --all"}
        for c in self.calls():
            if not c.startswith("sudo"):
                self.assertIn(c, allowed)
            else:
                self.assertTrue(c[len("sudo "):] == "-n " + c.split("-n ", 1)[1] and c.split("-n ", 1)[1] in allowed, c)

    def test_certbot_never_for_remote_hosts(self):
        # 203.0.113.x is not an address of this machine; a cert served elsewhere must never trigger certbot
        self.fake_bin()
        conf = ew.load_config({"HOSTS": "example.org", "CHANNELS": "ntfy", "CERTBOT_RENEW": "on"})
        items = ew.build_items(conf)
        results = {items[0]["key"]: {"ok": True, "days": 5, "text": "x", "expiry_id": "x"}}
        state = {items[0]["key"]: ew.fresh()}

        class Remote(ew.Server):
            def is_local(self, host):
                return False
        self.assertEqual(ew.try_renew(conf, items, results, state, Remote(), 1000.0), {})
        self.assertEqual(self.renew_calls(), [])


class CleanUninstall(unittest.TestCase):
    def test_install_run_uninstall_leaves_no_trace(self):
        s = Sandbox()
        http = MockHTTP()
        try:
            before = s.snapshot()
            s.aipb("init", "--scope", "user")
            s.aipb("channel", "add", "ntfy", "--answers", s.answers(NTFY_SERVER=http.url, NTFY_TOPIC="clean-topic"))
            s.aipb("install", PLAYBOOK, "--answers",
                   s.answers(MANUAL="x=2027-02-01", CHANNELS="ntfy", HISTORY="summary"))
            cron = s.crontab()
            self.assertIn("# ai-playbook:expiry-watch", cron)
            minute = [l for l in cron.splitlines() if "expiry-watch" in l][0].split()[0]
            self.assertNotEqual(minute, "0")
            s.aipb("run", "expiry-watch", env={"EXPIRY_NOW": "1800000000"})
            self.assertTrue(os.listdir(os.path.join(s.root, "playbooks", "expiry-watch", "data")))
            self.assertEqual(s.aipb("doctor").returncode, 0)
            s.aipb("uninstall", "--all", "--data", "delete")
            self.assertEqual(s.snapshot(), before)
            s.aipb("doctor", "--verify-clean")
        finally:
            http.close()
            s.cleanup()

    def test_manifest_promises(self):
        m = json.loads(read(os.path.join(PLAYBOOK, "playbook.json")))
        self.assertEqual(m["autonomy_max"], 2)
        self.assertEqual(m["allowlists"]["remediations"], ["certbot renew --quiet"])
        self.assertEqual(m["data"]["history_default"], "none")
        self.assertNotEqual(m["schedule"]["cron"].split()[0], "0")
        self.assertFalse(m["ai"]["used"])
        self.assertNotIn("aipb import ai", read(os.path.join(PLAYBOOK, "run.py")))
        self.assertNotRegex(read(os.path.join(PLAYBOOK, "run.py")), r"from aipb import .*\bai\b")


# v0.4: in-process load_config()/main() ask the delivery layer for the channels (DESIGN.md §25); tests that run
# the playbook through `aipb run` set a real route instead (Sandbox.set_route / the CHANNELS install shortcut).
from route import use_route  # noqa: E402

_ROUTE = use_route("ntfy")


def setUpModule():
    _ROUTE.start()


def tearDownModule():
    _ROUTE.stop()


if __name__ == "__main__":
    unittest.main()
