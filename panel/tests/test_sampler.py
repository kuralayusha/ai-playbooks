"""The sampler: /proc readers, the allowlist for systemctl, the rhythm, the ring buffer and its size cap."""
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_health_support import write_proc  # noqa: E402
import panel_env  # noqa: E402,F401  (puts core/lib and panel on sys.path)
from server import sampler as sm  # noqa: E402
from server.db import DB  # noqa: E402


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sampler-")
        self.proc = write_proc(os.path.join(self.dir, "proc"))
        self.db = DB(os.path.join(self.dir, "p.sqlite"))
        self.clock = Clock()
        self.s = sm.Sampler(self.db, None, proc=self.proc, disk_path=self.dir, clock=self.clock)

    def tearDown(self):
        self.s.stop()
        self.db.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_reads_every_source(self):
        a = self.s.sample()
        self.assertIsNone(a["cpu"])          # a rate needs two readings
        self.assertIsNone(a["rx"])
        self.assertEqual((a["mem"], a["swap"]), (50.0, 25.0))
        self.assertEqual((a["load1"], a["load5"], a["load15"]), (0.5, 0.4, 0.3))
        self.assertEqual(a["uptime"], 3600)
        self.assertEqual(a["mem_total"], 8_000_000 * 1024)
        self.assertTrue(0 <= a["disk"] <= 100)
        self.clock.t += 10
        write_proc(self.proc, cpu=(200, 0, 100, 900, 10, 0, 0, 0), rx=11000, tx=1500)
        b = self.s.sample()
        self.assertEqual(b["cpu"], 60.0)     # 150 busy ticks of 250
        self.assertEqual((b["rx"], b["tx"]), (1000, 100))   # loopback is not counted; bytes per second

    def test_counter_reset_and_missing_files_give_no_number(self):
        self.s.sample()
        self.clock.t += 5
        write_proc(self.proc, rx=1, tx=1)
        self.assertIsNone(self.s.sample()["rx"])
        for f in ("stat", "meminfo", "loadavg", "uptime"):
            os.unlink(os.path.join(self.proc, f))
        self.clock.t += 5
        c = self.s.sample()
        self.assertEqual((c["cpu"], c["mem"], c["load1"], c["uptime"]), (None, None, None, None))

    def test_one_row_a_minute_is_stored(self):
        for i in range(24):                 # two minutes of 5 s samples
            self.s.sample()
            self.clock.t += 5
        n = self.db.one("SELECT COUNT(*) c FROM metrics")["c"]
        self.assertIn(n, (2, 3))
        self.assertGreaterEqual(len(self.s.recent), 24)
        rows = self.s.history(3600, now=self.clock.t)
        self.assertGreater(len(rows), n)    # stored rows plus the newer live ones, in time order
        self.assertEqual([r["ts"] for r in rows], sorted(r["ts"] for r in rows))

    def test_rhythm_follows_listeners(self):
        self.assertEqual(self.s.interval(), 60)
        self.s.interest(+1)
        self.assertEqual(self.s.interval(), 5)
        self.s.interest(-1)
        self.s.interest(-1)
        self.assertEqual((self.s.interval(), self.s.watchers), (60, 0))

    def test_old_minutes_are_averaged_and_old_days_dropped(self):
        now = int(self.clock.t)
        day = 86400
        base = (now - 2 * day) // 300 * 300
        for i in range(10):
            self.db.run("INSERT INTO metrics(ts,res,cpu) VALUES(?,60,?)", (base + i * 60, 10.0 + i))
        self.db.run("INSERT INTO metrics(ts,res,cpu) VALUES(?,60,50)", (now - 100,))
        self.db.run("INSERT INTO metrics(ts,res,cpu) VALUES(?,300,50)", (now - 9 * day,))
        self.s.maintain(now)
        rows = self.db.all("SELECT ts,res,cpu FROM metrics ORDER BY ts")
        self.assertEqual([r["res"] for r in rows], [300, 300, 60])
        self.assertAlmostEqual(rows[0]["cpu"], 12.0, delta=2)
        self.assertEqual(rows[-1]["ts"], now - 100)

    def test_row_cap(self):
        now = int(self.clock.t)
        self.db.conn.executemany("INSERT INTO metrics(ts,res,cpu) VALUES(?,60,1)", [(now - 3600 + i,) for i in range(sm.MAX_ROWS + 500)])
        self.s.maintain(now)
        self.assertLessEqual(self.db.one("SELECT COUNT(*) c FROM metrics")["c"], sm.MAX_ROWS)

    def test_seven_days_fit_the_cap(self):
        self.assertLess(1440 + 6 * 288, sm.MAX_ROWS // 2)

    def test_unit_allowlist(self):
        for bad in ("a b", "x;rm -rf /", "$(id)", "--now", "-h", "a" * 90, "", "x\ny", "../x", "x`id`"):
            self.assertIsNone(sm.UNIT_RE.match(bad), bad)
        for good in ("nginx", "ssh.service", "user@1000.service", "docker"):
            self.assertTrue(sm.UNIT_RE.match(good), good)

    def test_is_active_runs_no_shell_and_sanitises_the_answer(self):
        log = os.path.join(self.dir, "argv")
        script = os.path.join(self.dir, "sc")
        with open(script, "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> {log}\ncase "$3" in bad*) echo "<script>x</script>";; *) echo active;; esac\n')
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        old = os.environ.get("AIPB_SERVICE_SYSTEMCTL")
        try:
            os.environ["AIPB_SERVICE_SYSTEMCTL"] = script
            self.assertEqual(self.s._is_active("nginx"), "active")
            self.assertEqual(self.s._is_active("bad-one"), "unknown")   # only known words get through
            self.assertEqual(self.s._is_active("x;id"), "unknown")      # never reaches the binary
            with open(log) as f:
                self.assertEqual(f.read().splitlines(), ["is-active -- nginx", "is-active -- bad-one"])
            os.environ["AIPB_SERVICE_SYSTEMCTL"] = os.path.join(self.dir, "missing")
            self.assertEqual(self.s._is_active("nginx"), "unknown")
        finally:
            if old is None:
                os.environ.pop("AIPB_SERVICE_SYSTEMCTL", None)
            else:
                os.environ["AIPB_SERVICE_SYSTEMCTL"] = old

    def test_notices_only_for_important_changes(self):
        got = []
        self.s.on_notice = got.append
        self.s.sample()
        self.s.services = {}
        self.s._last_state["svc:x"] = "active"
        self.s.latest = {}
        # a service stops, a threshold is crossed, then it recovers
        self.s._services_at = self.clock.t
        self.s.services = {"x": "failed"}
        self.clock.t += 1
        self.s.sample()
        write_proc(self.proc, mem_avail=100_000)
        self.clock.t += 61
        self.s.sample()
        kinds = [(n["kind"], n.get("metric") or n.get("unit")) for n in got]
        self.assertIn(("service", "x"), kinds)
        self.assertIn(("threshold", "mem"), kinds)
        write_proc(self.proc, mem_avail=4_000_000)
        self.clock.t += 61
        self.s.sample()
        self.assertIn(("recovered", "mem"), [(n["kind"], n.get("metric")) for n in got])
        n = len(got)
        self.s.sample()
        self.assertEqual(len(got), n)       # nothing new, nothing announced

    def test_thread_starts_samples_and_stops(self):
        self.s.start()
        for _ in range(50):
            if self.s.latest:
                break
            time.sleep(0.05)
        self.assertTrue(self.s.latest)
        t0 = time.time()
        self.s.stop()
        self.assertLess(time.time() - t0, 3)
        self.assertFalse([t for t in threading.enumerate() if t.name == "aipb-sampler" and t.is_alive()])

    def test_a_sample_is_cheap(self):
        t0 = time.process_time()
        for _ in range(30):
            self.clock.t += 5
            self.s.sample()
        per = (time.process_time() - t0) / 30
        self.assertLess(per, 0.02, f"{per * 1000:.1f} ms of CPU per sample")


class RealProcTests(unittest.TestCase):
    def test_real_proc_gives_sane_numbers(self):
        if not os.path.exists("/proc/stat"):
            self.skipTest("no /proc")
        d = tempfile.mkdtemp()
        db = DB(os.path.join(d, "p.sqlite"))
        try:
            s = sm.Sampler(db, None, disk_path=d)
            s.sample()
            time.sleep(0.3)
            r = s.sample()
            for k in ("cpu", "mem", "disk"):
                self.assertTrue(0 <= r[k] <= 100, (k, r[k]))
            self.assertGreater(r["uptime"], 0)
            self.assertGreaterEqual(r["cores"], 1)
        finally:
            db.close()
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
