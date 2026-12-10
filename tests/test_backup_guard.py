"""backup-guard: freshness, size, size drop, every backup type (good and corrupted), weekly open-test gating,
incident open/resolve, AI missing/failing, path and symlink safety, big-file skip, history, clean uninstall.

Backups are real files in temp folders. Time is simulated with BACKUP_GUARD_NOW; file ages are set with os.utime
relative to that time. Notifications go to MockHTTP through an ntfy channel.
"""
import datetime
import gzip
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

BG = os.path.join(REPO, "playbooks", "backup-guard")
_spec = importlib.util.spec_from_file_location("backup_guard_run", os.path.join(BG, "run.py"))
bg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bg)

HOUR = 3600
DAY = 86400
FRI = datetime.datetime(2027, 1, 15, 10, 0).timestamp()      # local time, so weekday logic matches the machine
SAT, SUN, MON = FRI + DAY, FRI + 2 * DAY, FRI + 3 * DAY
NEXT_SUN = SUN + 7 * DAY

FAKE_AI = '''
import json, os
class R:
    def __init__(self, ok, text="", reason=""):
        self.ok, self.text, self.reason = ok, text, reason
def prompt_template(task, facts, instructions):
    return task + "\\n" + json.dumps(facts) + "\\n" + instructions
def ask(prompt, *, source, max_input_chars=12000, timeout=90):
    with open(os.environ["FAKE_AI_LOG"], "a") as f:
        f.write(json.dumps({"source": source, "prompt": prompt}) + "\\n")
    if os.environ.get("FAKE_AI_MODE") == "fail":
        return R(False, reason="over daily cap")
    return R(True, "Likely the backup job stopped. Suggestion (unverified): check cron.")
'''


def targz(path, files=None):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in (files or {"a.txt": b"hello " * 2000, "b/c.txt": b"world" * 3000}).items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))


def make_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        z.writestr("one.txt", "first file " * 500)
        z.writestr("two.txt", "second file " * 500)


def make_sqlite(path):
    con = sqlite3.connect(path)
    con.execute("create table t (id integer primary key, v text)")
    con.executemany("insert into t(v) values (?)", [("row %d" % i,) for i in range(2000)])
    con.commit()
    con.close()


def make_gzip(path, data=None):
    with gzip.open(path, "wb") as g:
        g.write(data or os.urandom(1) * 1 + b"payload line\n" * 20000)


SQL_DUMP = b"--\n-- PostgreSQL database dump\n--\nSET statement_timeout = 0;\nCREATE TABLE t (id int);\n" \
           b"COPY t (id) FROM stdin;\n1\n2\n\\.\n--\n-- PostgreSQL database dump complete\n--\n"


def age(path, now, hours):
    t = now - hours * HOUR
    os.utime(path, (t, t), follow_symlinks=False)


class Unit(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="bg-unit-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.d, *parts)

    # --- config ---
    def test_config_errors_are_explained(self):
        bad = ["x|/a/b|rar|26|1", "x|relative/path|tar|26|1", "x|/a/../etc|tar|26|1", "x|/a|tar|soon|1",
               "x|/a|tar", "a|/a|tar|1|1;A|/b|tar|1|1", "x|/a|tar|26|-5"]
        for spec in bad:
            with self.assertRaises(bg.ConfigError, msg=spec):
                bg.parse_backups(spec)
        ok = bg.parse_backups("site|/var/backups/s-*.tar.gz|tar|26|50;db|/var/backups/db.dump|pg_dump|30")
        self.assertEqual([b["name"] for b in ok], ["site", "db"])
        self.assertEqual(ok[1]["min_mb"], 0)
        with self.assertRaises(bg.ConfigError):
            bg.parse_day("someday")
        self.assertEqual(bg.parse_day("Sun"), 6)

    # --- probes: good and corrupted ---
    def test_tar_good_and_corrupted(self):
        good = self.p("a.tar.gz")
        targz(good)
        self.assertTrue(bg.run_probe_inline("tar", good)["ok"])
        cut = self.p("cut.tar.gz")
        write_bytes(cut, read_bytes(good)[:-40])
        self.assertFalse(bg.run_probe_inline("tar", cut)["ok"])
        flip = self.p("flip.tar.gz")
        data = bytearray(read_bytes(good))
        data[len(data) // 2] ^= 0xFF
        write_bytes(flip, bytes(data))
        self.assertFalse(bg.run_probe_inline("tar", flip)["ok"])
        plain = self.p("p.tar")
        with tarfile.open(plain, "w") as tf:
            ti = tarfile.TarInfo("x")
            ti.size = 5000
            tf.addfile(ti, io.BytesIO(b"x" * 5000))
        self.assertTrue(bg.run_probe_inline("tar", plain)["ok"])
        write_bytes(self.p("p2.tar"), read_bytes(plain)[:3000])
        self.assertFalse(bg.run_probe_inline("tar", self.p("p2.tar"))["ok"])
        write_bytes(self.p("junk.tar"), b"not an archive at all" * 100)
        self.assertFalse(bg.run_probe_inline("tar", self.p("junk.tar"))["ok"])

    def test_zip_good_and_corrupted(self):
        good = self.p("a.zip")
        make_zip(good)
        self.assertTrue(bg.run_probe_inline("zip", good)["ok"])
        data = bytearray(read_bytes(good))
        data[60] ^= 0xFF                                  # inside the stored data of the first member
        write_bytes(self.p("bad.zip"), bytes(data))
        r = bg.run_probe_inline("zip", self.p("bad.zip"))
        self.assertFalse(r["ok"])
        write_bytes(self.p("cut.zip"), read_bytes(good)[:100])
        self.assertFalse(bg.run_probe_inline("zip", self.p("cut.zip"))["ok"])

    def test_sqlite_good_and_corrupted_and_never_modified(self):
        good = self.p("a.db")
        make_sqlite(good)
        before = (read_bytes(good), os.stat(good).st_mtime)
        self.assertTrue(bg.run_probe_inline("sqlite", good)["ok"])
        self.assertEqual((read_bytes(good), os.stat(good).st_mtime), before)
        self.assertEqual(sorted(os.listdir(self.d)), ["a.db"], "no journal or lock files were created")
        write_bytes(self.p("junk.db"), b"this is not sqlite" * 500)
        self.assertFalse(bg.run_probe_inline("sqlite", self.p("junk.db"))["ok"])
        data = bytearray(read_bytes(good))
        for i in range(2 * 4096 + 100, 2 * 4096 + 600):         # destroy part of a data page, header stays valid
            data[i] = 0xFF
        write_bytes(self.p("dmg.db"), bytes(data))
        self.assertFalse(bg.run_probe_inline("sqlite", self.p("dmg.db"))["ok"])
        con = sqlite3.connect(self.p("empty.db"))
        con.execute("pragma user_version=1")
        con.close()
        self.assertFalse(bg.run_probe_inline("sqlite", self.p("empty.db"))["ok"])

    def test_gzip_good_and_truncated(self):
        make_gzip(self.p("a.gz"))
        self.assertTrue(bg.run_probe_inline("gzip", self.p("a.gz"))["ok"])
        write_bytes(self.p("cut.gz"), read_bytes(self.p("a.gz"))[:-30])
        self.assertFalse(bg.run_probe_inline("gzip", self.p("cut.gz"))["ok"])
        write_bytes(self.p("junk.gz"), b"plain text, not gzip")
        self.assertFalse(bg.run_probe_inline("gzip", self.p("junk.gz"))["ok"])

    def test_pg_dump_sql_and_custom_without_and_with_pg_restore(self):
        write_bytes(self.p("ok.sql"), SQL_DUMP)
        self.assertTrue(bg.run_probe_inline("pg_dump", self.p("ok.sql"))["ok"])
        with gzip.open(self.p("ok.sql.gz"), "wb") as g:
            g.write(SQL_DUMP)
        self.assertTrue(bg.run_probe_inline("pg_dump", self.p("ok.sql.gz"))["ok"])
        write_bytes(self.p("cut.sql"), SQL_DUMP[:-60])
        self.assertIn("cut off", bg.run_probe_inline("pg_dump", self.p("cut.sql"))["detail"])
        write_bytes(self.p("other.sql"), b"hello world\n" * 100 + b"dump complete")
        self.assertFalse(bg.run_probe_inline("pg_dump", self.p("other.sql"))["ok"])
        write_bytes(self.p("c.dump"), b"PGDMP\x01\x0e\x00" + b"\x00" * 600)
        old = bg.shutil.which
        try:
            bg.shutil.which = lambda n: None
            r = bg.run_probe_inline("pg_dump", self.p("c.dump"))
            self.assertTrue(r["ok"] and r["limited"])
            for rc, out, expect in ((0, "1; 1 2 TABLE t\n2; 3 4 TABLE u\n", True), (1, "", False), (0, "; only comments\n", False)):
                exe = self.p("bin", "pg_restore")
                os.makedirs(os.path.dirname(exe), exist_ok=True)
                write(exe, f"#!/bin/sh\nprintf '%s' '{out}'\necho 'pg_restore: error: bad archive' >&2\nexit {rc}\n")
                os.chmod(exe, 0o755)
                bg.shutil.which = lambda n, e=exe: e if n == "pg_restore" else None
                self.assertEqual(bg.run_probe_inline("pg_dump", self.p("c.dump"))["ok"], expect, (rc, out))
        finally:
            bg.shutil.which = old

    def test_open_test_is_bounded_by_a_timeout(self):
        make_gzip(self.p("a.gz"))
        r = bg.open_test("gzip", self.p("a.gz"), 0.001)
        self.assertIsNone(r["ok"])
        self.assertIn("stopped", r["detail"])
        self.assertTrue(bg.open_test("gzip", self.p("a.gz"), 60)["ok"])

    # --- finding the newest item, path safety ---
    def test_glob_picks_newest_and_ignores_directories(self):
        now = FRI
        for n, h in (("s-1.tgz", 50), ("s-2.tgz", 20), ("s-3.tgz", 30)):
            write(self.p(n), n)
            age(self.p(n), now, h)
        os.mkdir(self.p("s-dir.tgz"))
        b = bg.parse_backups(f"x|{self.d}/s-*.tgz|file|26|0")[0]
        self.assertEqual(bg.newest_item(b)["item"]["name"], "s-2.tgz")
        b = bg.parse_backups(f"x|{self.d}/none-*|file|26|0")[0]
        self.assertIsNone(bg.newest_item(b)["item"])

    def test_symlinks_cannot_leave_the_configured_folder(self):
        outside = tempfile.mkdtemp(prefix="bg-outside-")
        try:
            write(os.path.join(outside, "secret.tgz"), "x" * 100)
            os.mkdir(self.p("inside"))
            write(self.p("inside", "real.tgz"), "y" * 100)
            age(self.p("inside", "real.tgz"), FRI, 30)
            os.symlink(os.path.join(outside, "secret.tgz"), self.p("inside", "link-out.tgz"))
            os.symlink(self.p("inside", "real.tgz"), self.p("inside", "link-in.tgz"))
            b = bg.parse_backups(f"x|{self.d}/inside/*.tgz|file|26|0")[0]
            got = bg.newest_item(b)
            self.assertEqual(got["item"]["path"], os.path.realpath(self.p("inside", "real.tgz")))
            self.assertTrue(any("link-out.tgz" in n and "outside" in n for n in got["notes"]), got["notes"])
            # an exact path that is a symlink leading out is refused too
            b = bg.parse_backups(f"x|{self.d}/inside/link-out.tgz|file|26|0")[0]
            self.assertIsNone(bg.newest_item(b)["item"])
            # a glob cannot climb out through a symlinked folder
            os.symlink(outside, self.p("inside", "sub"))
            b = bg.parse_backups(f"x|{self.d}/inside/*/secret.tgz|file|26|0")[0]
            self.assertIsNone(bg.newest_item(b)["item"])
            # the configured folder itself may be a symlink (a mounted disk), links inside it may not leave it
            b = bg.parse_backups(f"x|{self.d}/inside/sub|dir|26|0")[0]
            self.assertEqual(bg.newest_item(b)["item"]["name"], "sub")
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_dir_type_uses_newest_file_and_does_not_follow_links(self):
        outside = tempfile.mkdtemp(prefix="bg-outside-")
        try:
            os.makedirs(self.p("repo", "data", "0"))
            write(self.p("repo", "data", "0", "seg1"), "a" * 1000)
            write(self.p("repo", "config"), "c" * 10)
            age(self.p("repo", "data", "0", "seg1"), FRI, 5)
            age(self.p("repo", "config"), FRI, 90)
            write(os.path.join(outside, "new.bin"), "n" * 5000)               # newer, but outside
            os.symlink(outside, self.p("repo", "linked"))
            b = bg.parse_backups(f"borg|{self.d}/repo|dir|26|0")[0]
            it = bg.newest_item(b)["item"]
            self.assertAlmostEqual(FRI - it["mtime"], 5 * HOUR, delta=2)
            self.assertEqual(it["size"], 1010)
            self.assertEqual(it["newest_file"], os.path.join("data", "0", "seg1"))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    # --- judging ---
    def test_evaluate_age_size_and_drop(self):
        b = bg.parse_backups("x|/x/y|file|26|1")[0]
        mb = 1 << 20

        def ev(st, size, hours, now=FRI):
            item = {"path": "/x/y/f%d" % size, "mtime": now - hours * HOUR, "size": size, "name": "f"}
            return bg.evaluate(b, {"item": item, "notes": []}, st, now)
        st = {}
        p = ev(st, 10 * mb, 3)
        self.assertTrue(all(v[0] for v in p.values()), p)
        self.assertFalse(ev(st, 10 * mb, 27)["stale"][0])
        self.assertFalse(ev(st, 0, 3)["empty"][0])
        self.assertNotIn("small", ev(st, 0, 3))
        st = {}
        ev(st, 10 * mb, 3)
        self.assertFalse(ev(st, 4 * mb, 2)["shrunk"][0])
        self.assertFalse(ev(st, 4 * mb, 2)["shrunk"][0], "same file: judged against the same earlier size")
        self.assertTrue(ev({"prev_size": 10 * mb, "cur": None}, 5 * mb + 1, 2)["shrunk"][0])
        self.assertFalse(ev({}, mb // 2, 2)["small"][0])
        self.assertFalse(bg.evaluate(b, {"item": None, "notes": []}, {}, FRI)["missing"][0])


def read_bytes(p):
    with open(p, "rb") as f:
        return f.read()


def write_bytes(p, data):
    with open(p, "wb") as f:
        f.write(data)


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="bg-test-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "backup-guard")
        self.bk = os.path.join(self.s.dir, "backups")
        os.makedirs(self.bk)
        self.ai_log = os.path.join(self.s.dir, "ai.jsonl")
        self.s.env.update(FAKE_AI_LOG=self.ai_log)

    def tearDown(self):
        self.http.close()
        self.s.cleanup()

    def install(self, backups, **kv):
        a = dict(BACKUPS=backups, CHANNELS="ntfy", AI_HINTS="off")
        a.update(kv)
        self.s.aipb("install", BG, "--answers", self.s.answers(**a))

    def run_at(self, now, rc=0, env=None):
        r = self.s.aipb("run", "backup-guard", env=dict({"BACKUP_GUARD_NOW": str(now)}, **(env or {})), check=False)
        self.assertEqual(r.returncode, rc, self.runlog())
        return r

    def runlog(self):
        p = os.path.join(self.pdir, "logs", "run.log")
        return read(p) if os.path.exists(p) else ""

    def sent(self):
        out = []
        for r in self.http.requests:
            if r["path"] == "/":
                j = dict(r["json"])
                j["title"] = re.sub(r"^\[[^\]]*\] ", "", j["title"])
                out.append(j)
        return out

    def titles(self):
        return [m["title"] for m in self.sent()]

    def summary(self):
        return json.loads(read(os.path.join(self.pdir, "summary.json")))

    def f(self, name, now, hours, builder=None, data=None):
        p = os.path.join(self.bk, name)
        if builder:
            builder(p)
        else:
            write_bytes(p, data if data is not None else b"x" * 4000)
        age(p, now, hours)
        return p

    def use_fake_ai(self, mode="ok"):
        write(os.path.join(self.s.root, "core", "lib", "aipb", "ai.py"), FAKE_AI)
        self.s.env["FAKE_AI_MODE"] = mode

    def ai_calls(self):
        return len(read(self.ai_log).splitlines()) if os.path.exists(self.ai_log) else 0


class Freshness(Base):
    def spec(self, typ="file", pat="b-*.dat", age_h=26, mb=0, name="job"):
        return f"{name}|{self.bk}/{pat}|{typ}|{age_h}|{mb}"

    def test_fresh_backup_is_silent_and_summary_ok(self):
        self.f("b-1.dat", FRI, 3)
        self.install(self.spec())
        self.run_at(FRI)
        self.assertEqual(self.sent(), [])
        s = self.summary()
        self.assertEqual(s["status"], "ok")
        self.assertLessEqual(len(s["line"]), 120)
        self.assertIn("T", s["updated"])

    def test_stale_opens_once_and_resolves_when_a_new_backup_arrives(self):
        self.f("b-1.dat", FRI, 30)
        self.install(self.spec())
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup too old: job"])
        self.assertIn("30 h old, limit 26 h", self.sent()[0]["message"])
        self.assertEqual(self.summary()["status"], "problem")
        self.run_at(FRI + 5 * 60)
        self.assertEqual(len(self.sent()), 1, "no second message within the reminder interval")
        self.f("b-2.dat", FRI + DAY, 2)
        self.run_at(FRI + DAY)
        self.assertTrue(self.titles()[-1].startswith("RESOLVED: Backup too old: job"), self.titles())
        self.assertEqual(self.summary()["status"], "ok")

    def test_missing_then_found(self):
        self.install(self.spec())
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup missing: job"])
        self.assertIn("No file or folder matches", self.sent()[0]["message"])
        self.f("b-1.dat", FRI, 1)
        self.run_at(FRI + HOUR)
        self.assertTrue(self.titles()[-1].startswith("RESOLVED: Backup missing"))

    def test_zero_size_is_critical_and_not_also_called_small(self):
        self.f("b-1.dat", FRI, 1, data=b"")
        self.install(self.spec(mb=5))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup is empty: job"])
        self.assertEqual(self.sent()[0]["priority"], 5)

    def test_below_minimum_size(self):
        self.f("b-1.dat", FRI, 1, data=b"x" * 1000)
        self.install(self.spec(mb=1))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup suspiciously small: job"])
        self.assertEqual(self.summary()["status"], "warn")

    def test_size_drop_over_half_warns_against_the_previous_backup(self):
        mb = 1 << 20
        self.f("b-1.dat", FRI, 3, data=b"a" * (2 * mb))
        self.install(self.spec())
        self.run_at(FRI)
        self.assertEqual(self.sent(), [])
        self.f("b-2.dat", FRI + DAY, 2, data=b"b" * (mb // 2))             # 25 % of 2 MB
        self.run_at(FRI + DAY)
        self.assertEqual(self.titles(), ["Backup much smaller than before: job"])
        self.assertIn("previous backup was 2.0 MB", self.sent()[0]["message"])
        self.assertEqual(self.sent()[0]["priority"], 4)
        self.f("b-3.dat", FRI + 2 * DAY, 2, data=b"c" * (2 * mb))
        self.run_at(FRI + 2 * DAY)
        self.assertTrue(self.titles()[-1].startswith("RESOLVED"))

    def test_small_change_in_size_is_fine(self):
        mb = 1 << 20
        self.f("b-1.dat", FRI, 3, data=b"a" * (2 * mb))
        self.install(self.spec())
        self.run_at(FRI)
        self.f("b-2.dat", FRI + DAY, 2, data=b"b" * (mb + mb // 4))        # 62 %
        self.run_at(FRI + DAY)
        self.assertEqual(self.sent(), [])

    def test_two_backups_are_independent_and_summary_names_the_bad_one(self):
        self.f("b-1.dat", FRI, 2)
        self.f("c-1.dat", FRI, 60)
        self.install(self.spec() + ";" + self.spec(pat="c-*.dat", name="photos"))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup too old: photos"])
        self.assertIn("photos (stale)", self.summary()["line"])
        self.assertIn("1 of 2", self.summary()["line"])

    def test_bad_config_is_rc1_with_message_and_no_alert(self):
        self.install("job|/x|zip-ish|26|1")
        r = self.run_at(FRI, rc=1)
        self.assertIn("config error", self.runlog())
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.summary()["status"], "unknown")

    def test_backup_in_progress_is_not_opened_yet(self):
        p = self.f("b-1.tgz", FRI, 0, builder=targz)
        os.utime(p, (FRI - 60, FRI - 60))
        self.install(self.spec("tar", "b-*.tgz"))
        self.run_at(FRI)
        self.assertEqual(self.sent(), [])
        self.assertIn("still being written", self.runlog())
        write_bytes(p, read_bytes(p)[:150] + b"\x00" * 200)            # it turns out to be broken
        age(p, FRI + 2 * HOUR, 2)
        self.run_at(FRI + 2 * HOUR)
        self.assertIn("Backup does not open: job", self.titles(), "retried at the next run, not a week later")


class OpenTest(Base):
    def spec(self, typ, pat, **kw):
        return f"job|{self.bk}/{pat}|{typ}|26|0"

    def test_first_run_opens_then_only_on_the_chosen_day(self):
        p = self.f("b-1.tgz", FRI, 2, builder=targz)
        self.install(self.spec("tar", "b-*.tgz"))
        self.run_at(FRI)                       # the first run opens the backup and says so: it proves the setup works
        self.assertEqual(self.titles(), ["Backups checked: 1 fine"])
        self.assertIn("opened ok", self.runlog())
        self.f("b-2.tgz", SAT, 2, data=read_bytes(p)[:60] + b"\x00" * (os.path.getsize(p) - 60))               # newer file, broken
        self.run_at(SAT)
        self.assertEqual(len(self.sent()), 1, "Saturday is not the test day")
        self.assertNotIn("OPEN TEST FAILED", self.runlog())
        self.run_at(SUN)
        self.assertEqual(self.titles()[1:], ["Backup does not open: job"])
        self.assertIn("Newest: b-2.tgz", self.sent()[1]["message"])
        self.run_at(MON)                                                  # only reminders from here on
        self.assertEqual([t for t in self.titles() if t == "Backup does not open: job"], ["Backup does not open: job"])
        self.assertEqual(self.titles().count("Backups checked: 1 fine"), 1)

    def test_failed_test_resolves_when_a_new_good_file_arrives_without_waiting_a_week(self):
        self.f("b-1.tgz", FRI, 2, data=b"broken" * 100)
        self.install(self.spec("tar", "b-*.tgz"))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup does not open: job"])
        self.run_at(SAT)
        self.assertNotIn("Backup does not open", self.titles()[1:])        # only a reminder, no second alert
        self.f("b-2.tgz", SAT + DAY, 2, builder=targz)
        self.run_at(SAT + DAY)
        self.assertTrue(self.titles()[-1].startswith("RESOLVED: Backup does not open"), self.titles())

    def test_weekly_ok_message_once_and_off_switch(self):
        self.f("b-1.tgz", SUN, 2, builder=targz)
        self.f("d-1.sqlite", SUN, 2, builder=make_sqlite)
        self.install(self.spec("tar", "b-*.tgz") + ";" + f"db|{self.bk}/d-*.sqlite|sqlite|26|0")
        self.run_at(SUN)
        self.assertEqual(len(self.sent()), 1)
        m = self.sent()[0]
        self.assertEqual(m["title"], "Backups checked: 2 fine")
        self.assertIn("job: tar,", m["message"])
        self.assertIn("opened fine", m["message"])
        self.run_at(SUN + HOUR)
        self.assertEqual(len(self.sent()), 1, "same day: nothing new")
        for p in os.listdir(self.bk):
            age(os.path.join(self.bk, p), NEXT_SUN, 2)
        self.run_at(NEXT_SUN)
        self.assertEqual(len(self.sent()), 2)
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        self.install(self.spec("tar", "b-*.tgz"), WEEKLY_OK="off")
        for p in os.listdir(self.bk):
            age(os.path.join(self.bk, p), SUN + 14 * DAY, 2)
        self.run_at(SUN + 14 * DAY)
        self.assertEqual(len(self.sent()), 2)

    def test_open_test_day_off_and_daily(self):
        self.f("b-1.tgz", FRI, 2, builder=targz)
        self.install(self.spec("tar", "b-*.tgz"), OPEN_TEST_DAY="off")
        self.run_at(FRI)
        self.assertNotIn("opened ok", self.runlog())
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        self.install(self.spec("tar", "b-*.tgz"), OPEN_TEST_DAY="daily", WEEKLY_OK="off")
        write_bytes(os.path.join(self.bk, "b-1.tgz"), b"x" * 300)
        age(os.path.join(self.bk, "b-1.tgz"), FRI + DAY, 1)
        self.run_at(FRI + DAY)
        self.assertEqual(self.titles(), ["Backup does not open: job"])

    def test_each_corrupted_type_is_reported_by_the_weekly_test(self):
        cases = {
            "tar": ("b.tgz", lambda p: write_bytes(p, b"\x1f\x8b" + b"garbage" * 200)),
            "zip": ("b.zip", lambda p: write_bytes(p, b"PK\x03\x04" + b"garbage" * 200)),
            "sqlite": ("b.db", lambda p: write_bytes(p, b"not a database" * 200)),
            "gzip": ("b.gz", lambda p: write_bytes(p, b"\x1f\x8b\x08" + b"garbage" * 200)),
            "pg_dump": ("b.sql", lambda p: write_bytes(p, b"-- PostgreSQL database dump\nCREATE TABLE t (id int);\n" * 20)),
        }
        specs = []
        for typ, (fname, build) in cases.items():
            self.f(fname, SUN, 2, builder=build)
            specs.append(f"{typ}-job|{self.bk}/{fname}|{typ}|26|0")
        self.install(";".join(specs))
        self.run_at(SUN)
        self.assertEqual(sorted(self.titles()), sorted(f"Backup does not open: {t}-job" for t in cases))

    def test_each_good_type_opens_clean(self):
        good = {"tar": ("b.tar.gz", targz), "zip": ("b.zip", make_zip), "sqlite": ("b.sqlite3", make_sqlite),
                "gzip": ("b.gz", make_gzip), "pg_dump": ("b.sql", lambda p: write_bytes(p, SQL_DUMP))}
        specs = []
        for typ, (fname, build) in good.items():
            self.f(fname, SUN, 2, builder=build)
            specs.append(f"{typ}-job|{self.bk}/{fname}|{typ}|26|0")
        self.install(";".join(specs))
        self.run_at(SUN)
        self.assertEqual(self.titles(), ["Backups checked: 5 fine"])

    def test_dir_and_file_types_are_never_opened(self):
        os.makedirs(os.path.join(self.bk, "repo", "data"))
        write(os.path.join(self.bk, "repo", "data", "seg"), "s" * 300)
        age(os.path.join(self.bk, "repo", "data", "seg"), SUN, 2)
        self.f("plain.bin", SUN, 2, data=b"\x00" * 300)
        self.f("t.tgz", SUN, 2, builder=targz)
        self.install(f"borg|{self.bk}/repo|dir|26|0;plain|{self.bk}/plain.bin|file|26|0;tar|{self.bk}/t.tgz|tar|26|0")
        self.run_at(SUN)
        self.assertEqual(self.titles(), ["Backups checked: 3 fine"])
        self.assertEqual(self.sent()[0]["message"].count("freshness and size only"), 2)
        self.assertEqual(self.sent()[0]["message"].count("opened fine"), 1)

    def test_big_file_is_skipped_with_a_clear_note_and_not_flagged(self):
        self.f("b-1.tgz", SUN, 2, data=b"definitely not a tar" * 200000)      # 4 MB, over the limit below
        self.install(self.spec("tar", "b-*.tgz"), MAX_TEST_MB="1")
        self.run_at(SUN)
        self.assertEqual(self.titles(), ["Backups checked: 1 fine"])
        self.assertIn("over MAX_TEST_MB", self.sent()[0]["message"])
        self.assertIn("not opened", self.sent()[0]["message"])

    def test_nothing_is_written_next_to_the_backups(self):
        self.f("b-1.sqlite", SUN, 2, builder=make_sqlite)
        self.f("b-2.tgz", SUN, 2, builder=targz)
        self.install(f"a|{self.bk}/b-1.sqlite|sqlite|26|0;b|{self.bk}/b-2.tgz|tar|26|0")
        before = {n: (os.stat(os.path.join(self.bk, n)).st_mtime, read_bytes(os.path.join(self.bk, n))) for n in os.listdir(self.bk)}
        self.run_at(SUN)
        after = {n: (os.stat(os.path.join(self.bk, n)).st_mtime, read_bytes(os.path.join(self.bk, n))) for n in os.listdir(self.bk)}
        self.assertEqual(before, after)

    def test_symlink_out_of_the_folder_is_not_read_end_to_end(self):
        outside = os.path.join(self.s.dir, "outside")
        os.makedirs(outside)
        write_bytes(os.path.join(outside, "o.tgz"), b"junk")
        os.symlink(os.path.join(outside, "o.tgz"), os.path.join(self.bk, "b-9.tgz"))
        self.f("b-1.tgz", SUN, 5, builder=targz)
        self.install(self.spec("tar", "b-*.tgz"))
        self.run_at(SUN)
        self.assertEqual(self.titles(), ["Backups checked: 1 fine"])


class Incidents(Base):
    def test_ai_hint_once_per_incident_and_text_only(self):
        self.use_fake_ai()
        self.f("b-1.dat", FRI, 40)
        self.install(f"job|{self.bk}/b-*.dat|file|26|0", AI_HINTS="on")
        self.run_at(FRI)
        self.assertEqual(self.ai_calls(), 1)
        self.assertIn("AI guess, unverified", self.sent()[0]["message"])
        self.assertIn("check cron", self.sent()[0]["message"])
        prompt = json.loads(read(self.ai_log).splitlines()[0])["prompt"]
        self.assertIn("expected_max_age_hours", prompt)
        self.assertNotIn(self.s.home, prompt)
        self.run_at(FRI + 3 * HOUR)                                       # reminder (30 min passed)
        self.assertEqual(self.ai_calls(), 1)
        self.assertTrue(self.titles()[-1].startswith("STILL OPEN"))

    def test_ai_off_missing_or_failing_never_blocks_the_alert(self):
        self.f("b-1.dat", FRI, 40)
        self.f("c-1.dat", FRI, 40)
        self.f("d-1.dat", FRI, 40)
        self.install(f"off|{self.bk}/b-*.dat|file|26|0", AI_HINTS="off")
        self.use_fake_ai()
        self.run_at(FRI)
        self.assertEqual(self.ai_calls(), 0)
        self.assertEqual(len(self.sent()), 1)
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        self.install(f"fail|{self.bk}/c-*.dat|file|26|0", AI_HINTS="on")
        self.s.env["FAKE_AI_MODE"] = "fail"
        self.run_at(FRI)
        self.assertEqual(self.ai_calls(), 1)
        self.assertEqual(len(self.sent()), 2)
        self.assertNotIn("AI guess", self.sent()[1]["message"])
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        p = os.path.join(self.s.root, "core", "lib", "aipb", "ai.py")
        os.unlink(p)
        self.install(f"gone|{self.bk}/d-*.dat|file|26|0", AI_HINTS="on")
        self.run_at(FRI)
        self.assertEqual(len(self.sent()), 3)
        self.assertNotIn("AI guess", self.sent()[2]["message"])

    def test_reminders_then_resolve_report_duration(self):
        self.f("b-1.dat", FRI, 40)
        self.install(f"job|{self.bk}/b-*.dat|file|26|0")
        self.run_at(FRI)
        self.run_at(FRI + HOUR)
        self.assertEqual(self.titles()[-1][:10], "STILL OPEN")
        self.f("b-2.dat", FRI + 3 * HOUR, 1)
        self.run_at(FRI + 3 * HOUR)
        self.assertIn("(after 3 h)", self.titles()[-1])

    def test_removed_backup_does_not_break_the_run(self):
        self.f("b-1.dat", FRI, 40)
        self.install(f"job|{self.bk}/b-*.dat|file|26|0")
        self.run_at(FRI)
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace("job|", "other|"))
        self.run_at(FRI + DAY)
        state = json.loads(read(os.path.join(self.pdir, "state.json")))
        self.assertEqual(list(state["backups"]), ["other"])


class DataAndUninstall(Base):
    def test_history_none_writes_nothing_and_summary_writes_rows(self):
        self.f("b-1.dat", FRI, 3)
        self.install(f"job|{self.bk}/b-*.dat|file|26|0")
        self.run_at(FRI)
        self.assertEqual(os.listdir(os.path.join(self.pdir, "data")), [])
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        self.install(f"job|{self.bk}/b-*.dat|file|26|0", HISTORY="full")
        self.f("b-1.dat", FRI, 40)
        self.run_at(FRI)
        files = os.listdir(os.path.join(self.pdir, "data"))
        row = json.loads(read(os.path.join(self.pdir, "data", files[0])).splitlines()[0])
        self.assertEqual((row["name"], row["problems"]), ("job", ["stale"]))
        self.assertIn("problems_text", row)

    def test_install_run_uninstall_leaves_no_trace(self):
        # Base.setUp already ran init, which adds a core-gc cron line; snapshot after that and
        # compare after a full uninstall of the playbook only (the shared real crontab stays untouched).
        write_bytes(os.path.join(self.bk, "a.tgz"), b"junk")
        before = self.s.snapshot()
        self.install(f"x|{self.bk}/a.tgz|tar|26|0", HISTORY="summary")
        self.assertIn("41 6 * * * ", self.s.crontab())
        self.s.aipb("run", "backup-guard")
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "summary.json")))
        self.assertEqual(self.s.aipb("doctor").returncode, 0)
        self.s.aipb("uninstall", "backup-guard", "--data", "delete")
        after = self.s.snapshot()
        for k in list(after):
            if "logs/" in k or k.endswith("notify.log"):
                after.pop(k); before.pop(k, None)
        self.assertEqual(after, before)
        self.assertEqual(read_bytes(os.path.join(self.bk, "a.tgz")), b"junk")

    def test_autonomy_above_zero_is_not_allowed(self):
        r = self.s.aipb("install", BG, "--answers", self.s.answers(BACKUPS="x|/a|file|1|0", CHANNELS="ntfy", AUTONOMY="1"),
                        check=False)
        self.assertNotEqual(r.returncode, 0)


class Translations(Base):
    """User-facing text comes from messages/<lang>.json: LANGUAGE=tr is Turkish, a broken translation falls back to
    English, and the user's own messages.json wins over everything."""

    def spec(self):
        return f"job|{self.bk}/b-*.dat|file|26|0"

    def language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, read(core_env) + f"LANGUAGE={code}\n")

    def test_catalogs_are_complete_and_consistent(self):
        sys.path.insert(0, os.path.join(REPO, "core", "lib"))
        from aipb import i18n
        self.assertEqual(i18n.check(BG), [])

    def test_turkish_alert_and_summary(self):
        self.f("b-1.dat", FRI, 30)
        self.install(self.spec())
        self.language("tr")
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Yedek çok eski: job"])
        body = self.sent()[0]["message"]
        for expect in ("En yeni yedek, izin verdiğin süreden daha eski.", "30 sa önce", "Öneri:"):
            self.assertIn(expect, body)
        self.assertIn("dikkat istiyor", self.summary()["line"])

    def test_turkish_open_test_detail_comes_from_the_child_process(self):
        self.f("b-1.tgz", FRI, 2, data=b"broken" * 100)
        self.install(f"job|{self.bk}/b-*.tgz|tar|26|0")
        self.language("tr")
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Yedek açılmıyor: job"])
        self.assertIn("açılamıyor:", self.sent()[0]["message"])

    def test_broken_translation_falls_back_to_english(self):
        self.f("b-1.dat", FRI, 30)
        self.install(self.spec())
        self.language("tr")
        cat = os.path.join(self.pdir, "code", "messages", "tr.json")
        data = json.loads(read(cat))
        data["title.stale"] = "Yedek eski {zzz}"            # a placeholder that does not exist
        write(cat, json.dumps(data, ensure_ascii=False))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["Backup too old: job"])
        self.assertIn("Öneri:", self.sent()[0]["message"], "the other messages stay Turkish")

    def test_users_messages_json_wins(self):
        self.f("b-1.dat", FRI, 30)
        self.install(self.spec())
        self.language("tr")
        write(os.path.join(self.pdir, "messages.json"), json.dumps({"title.stale": "ALARM: {n} is late"}))
        self.run_at(FRI)
        self.assertEqual(self.titles(), ["ALARM: job is late"])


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
