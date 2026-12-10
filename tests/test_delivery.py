"""Delivery layer C7 (DESIGN.md §25): routes, bundles, the bundle scheduler, sections, lifecycle.

Time is simulated with AIPB_NOW (honoured because AIPB_TEST is set); the user's timezone is Europe/Berlin.
Channels are real `ntfy` channels pointed at a mock HTTP server.
"""
import datetime as dt
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

from aipb import delivery, notify, sections  # noqa: E402
from aipb.util import AipbError  # noqa: E402

DIARY = os.path.join(REPO, "playbooks", "diary")
NOTES = os.path.join(REPO, "playbooks", "notes")
UPTIME = os.path.join(REPO, "playbooks", "uptime")


def epoch(s: str) -> str:
    """Berlin wall clock 'YYYY-MM-DD HH:MM' -> epoch seconds as text."""
    from zoneinfo import ZoneInfo
    return str(int(dt.datetime.fromisoformat(s).replace(tzinfo=ZoneInfo("Europe/Berlin")).timestamp()))


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        core_env = os.path.join(self.s.root, "config", "core.env")
        lines = [l for l in read(core_env).splitlines() if not l.startswith("TIMEZONE=")]
        write(core_env, "\n".join(lines + ["TIMEZONE=Europe/Berlin"]) + "\n")
        self.http = MockHTTP()
        self.addCleanup(self.http.close) if hasattr(self.http, "close") else None
        # the fake crontab is essential: without it in-process calls would edit the REAL crontab
        keep = {k: v for k, v in self.s.env.items() if k in ("AIPB_CRONTAB", "FAKE_CRONTAB_FILE", "AIPB_BIN_DIR")}
        self.patch = mock.patch.dict(os.environ, {"AIPB_ROOT": self.s.root, "AIPB_TEST": "1", "HOME": self.s.home, **keep})
        self.patch.start()
        self.channel("ntfy", "t0pic-one")

    def tearDown(self):
        self.patch.stop()
        self.s.cleanup()

    def channel(self, cid, topic):
        self.s.aipb("channel", "add", "ntfy" if cid.startswith("ntfy") else cid,
                    "--answers", self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC=topic))

    def at(self, stamp):
        return mock.patch.dict(os.environ, {"AIPB_NOW": epoch(stamp)})

    def sent(self):
        return [r for r in self.http.requests if r.get("method") == "POST" or "json" in r]


class Routes(Base):
    def test_route_needs_an_installed_playbook_and_a_configured_channel(self):
        with self.assertRaises(AipbError):
            delivery.route_set("uptime", "on", ["ntfy"])
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))
        with self.assertRaises(AipbError) as e:
            delivery.route_set("uptime", "on", ["telegram"])
        self.assertIn("not set up", e.exception.message)
        with self.assertRaises(AipbError):
            delivery.route_set("uptime", "on", [])
        delivery.route_set("uptime", "on", ["ntfy"])
        self.assertEqual(list(delivery.channels_for("uptime")), ["ntfy"])

    def test_no_route_is_an_error_that_says_what_to_do(self):
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))
        with self.assertRaises(AipbError) as e:
            delivery.channels_for("uptime")
        self.assertIn("aipb delivery route set uptime", e.exception.hint)

    def test_off_and_ask_send_nothing_and_count_as_delivered(self):
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))
        warns = delivery.route_set("uptime", "off")
        self.assertTrue(any("will not notify you" in w for w in warns))
        ch = delivery.channels_for("uptime")
        self.assertEqual((list(ch), ch.mode), ([], "off"))
        res = notify.send(ch, "x", "y", "critical", source="uptime")
        self.assertEqual(res, {"-": "off"})
        self.assertTrue(notify.delivered(res))
        self.assertEqual(self.http.requests, [])
        delivery.route_set("uptime", "ask")
        self.assertEqual(delivery.channels_for("uptime").mode, "ask")

    def test_a_playbook_runs_with_its_route_and_with_it_switched_off(self):
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off",
                                                                  FAILURES_BEFORE_ALERT="1"))
        r = self.s.aipb("run", "uptime", check=False)
        self.assertIn("no delivery route", read(os.path.join(self.s.root, "playbooks", "uptime", "logs", "run.log")))
        self.s.aipb("delivery", "route", "set", "uptime", "--mode", "on", "--channels", "ntfy")
        self.s.aipb("run", "uptime", check=False)
        self.assertTrue(self.http.requests)
        n = len(self.http.requests)
        self.s.aipb("delivery", "route", "set", "uptime", "--mode", "off")
        self.s.aipb("run", "uptime", check=False)
        self.assertEqual(len(self.http.requests), n)

    def test_channel_removal_lists_what_depends_on_it_and_detach_switches_off(self):
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))
        delivery.route_set("uptime", "on", ["ntfy"])
        r = self.s.aipb("channel", "remove", "ntfy", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("route of uptime", r.stderr)
        self.assertEqual(list(delivery.channels_for("uptime")), ["ntfy"])
        out = self.s.aipb("channel", "remove", "ntfy", "--detach").stdout
        self.assertIn("only channel", out)
        self.assertEqual(delivery.channels_for("uptime").mode, "off")

    def test_uninstall_removes_route_and_bundle_slots(self):
        self.s.aipb("install", DIARY, "--answers", self.s.answers())
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))
        delivery.route_set("uptime", "on", ["ntfy"])
        delivery.bundle_set("morning", "Morning", ["ntfy"], times="08:00", members=["diary:today", "uptime:status"])
        out = self.s.aipb("uninstall", "uptime").stdout
        self.assertIn("removed the delivery route of uptime", out)
        self.assertEqual([m["playbook"] for m in delivery.load()["bundles"]["morning"]["members"]], ["diary"])
        out = self.s.aipb("uninstall", "diary", "--data", "delete").stdout
        self.assertIn("had no sections left", out)
        self.assertEqual(delivery.load()["bundles"], {})
        self.assertNotIn("core-bundles", self.s.crontab())


class Bundles(Base):
    def setUp(self):
        super().setUp()
        self.s.aipb("install", DIARY, "--answers", self.s.answers())
        self.s.aipb("install", NOTES)
        self.s.aipb("install", UPTIME, "--answers", self.s.answers(TARGETS="http://127.0.0.1:9", AI_DIAGNOSIS="off"))

    def make(self, **kw):
        a = dict(times="08:00", members=["diary:today", "notes:recent"])
        a.update(kw)
        return delivery.bundle_set("morning", "Morning", ["ntfy"], **a)

    def test_cron_job_exists_only_while_a_bundle_does(self):
        self.assertNotIn("core-bundles", self.s.crontab())
        self.make()
        self.assertIn("core-bundles", self.s.crontab())
        delivery.bundle_enable("morning", False)
        delivery.sync_schedule(delivery._layout())
        self.assertNotIn("core-bundles", self.s.crontab())
        delivery.bundle_enable("morning", True)
        delivery.sync_schedule(delivery._layout())
        delivery.bundle_rm("morning")
        self.assertNotIn("core-bundles", self.s.crontab())

    def test_validation(self):
        with self.assertRaises(AipbError):
            self.make(times="")
        with self.assertRaises(AipbError):
            self.make(times="25:00")
        with self.assertRaises(AipbError):
            self.make(days="funday")
        with self.assertRaises(AipbError):
            self.make(members=["nope:section"])
        with self.assertRaises(AipbError):
            self.make(members=["diary-today"])
        with self.assertRaises(AipbError):
            delivery.bundle_set("morning", "M", ["ntfy"], times="08:00", every_hours=3)
        with self.assertRaises(AipbError):
            delivery.bundle_set("Bad Id", "M", ["ntfy"], times="08:00")

    def test_order_can_be_changed_by_talking(self):
        self.make()
        delivery.bundle_add("morning", "uptime:status", 1)
        self.assertEqual([m["section"] for m in delivery.load()["bundles"]["morning"]["members"]],
                         ["status", "today", "recent"])
        delivery.bundle_move("morning", "notes:recent", 1)
        self.assertEqual(delivery.load()["bundles"]["morning"]["members"][0]["playbook"], "notes")
        delivery.bundle_remove_member("morning", "notes:recent")
        with self.assertRaises(AipbError):
            delivery.bundle_remove_member("morning", "notes:recent")

    def test_catches_up_only_until_the_next_slot_and_sends_once(self):
        self.s.aipb("diary", "add", "Walk", "--start", "07:00", "--end", "07:30", "--category", "sport",
                    env={"AIPB_NOW": epoch("2026-12-09 12:00")})
        self.make(times="08:00,18:00")
        with self.at("2026-12-09 07:59"):
            self.assertEqual(delivery.run_bundles(), ["nothing due"])
        with self.at("2026-12-09 08:05"):
            out = delivery.run_bundles()
            self.assertIn("sent 1 message", out[0])
            self.assertEqual(delivery.run_bundles(), ["nothing due"])
        n = len(self.http.requests)
        self.assertEqual(n, 1)
        self.assertIn("Walk", json.dumps(self.http.requests[-1]))
        with self.at("2026-12-09 18:40"):
            self.assertIn("sent", delivery.run_bundles()[0])
        # next day the server was off until 18:10: only the 18:00 slot is due (not 08:00 as well), and with
        # nothing logged that day the bundle is skipped
        with self.at("2026-12-10 18:10"):
            self.assertIn("skipped", delivery.run_bundles()[0])
        self.assertEqual(len(self.http.requests), 2)

    def test_missed_slot_is_not_sent_after_the_next_one_started(self):
        self.s.aipb("diary", "add", "Walk", "--start", "07:00", "--end", "07:30", env={"AIPB_NOW": epoch("2026-12-09 12:00")})
        self.make(times="08:00,12:00")
        with self.at("2026-12-09 12:01"):
            delivery.run_bundles()
        self.assertEqual(len(self.http.requests), 1)  # the 12:00 slot, not a second one for 08:00

    def test_days_filter(self):
        self.s.aipb("notes", "add", "x", env={"AIPB_NOW": epoch("2026-12-12 07:00")})
        self.make(days="weekdays", members=["notes:recent"])
        with self.at("2026-12-12 08:10"):  # Saturday
            self.assertEqual(delivery.run_bundles(), ["nothing due"])
        with self.at("2026-12-14 08:10"):  # Monday
            self.s.aipb("notes", "add", "y", env={"AIPB_NOW": epoch("2026-12-14 07:00")})
            self.assertIn("sent", delivery.run_bundles()[0])

    def test_every_n_hours_window(self):
        sch = {"days": "daily", "every_hours": 3, "from": "08:00", "to": "20:00"}
        self.assertEqual([m // 60 for m in delivery.slots(sch)], [8, 11, 14, 17, 20])
        t = dt.datetime(2026, 12, 9, 11, 20)
        self.assertEqual(delivery.due_slot(sch, "", t).hour, 11)
        self.assertIsNone(delivery.due_slot(sch, "2026-12-09T11:00", t))
        self.assertIsNone(delivery.due_slot(sch, "", dt.datetime(2026, 12, 9, 7, 0)))

    def test_skip_if_empty_and_send_empty(self):
        self.make(members=["notes:recent"])
        with self.at("2026-12-09 08:05"):
            self.assertIn("skipped", delivery.run_bundles()[0])
        self.assertEqual(self.http.requests, [])
        self.make(members=["notes:recent"], skip_if_empty=False)
        with self.at("2026-12-10 08:05"):
            self.assertIn("sent", delivery.run_bundles()[0])
        self.assertIn("Nothing new", json.dumps(self.http.requests[-1]))

    def test_one_failing_section_is_named_and_the_others_still_go(self):
        self.s.aipb("notes", "add", "an idea", env={"AIPB_NOW": epoch("2026-12-09 07:00")})
        self.make(members=["notes:recent", "diary:today"])
        pdir = os.path.join(self.s.root, "playbooks", "diary", "code", "run.py")
        write(pdir, "import sys\nsys.stderr.write('boom happened\\n')\nsys.exit(1)\n")
        with self.at("2026-12-09 08:05"):
            self.assertIn("1 section problem", delivery.run_bundles()[0])
        body = json.dumps(self.http.requests[-1])
        self.assertIn("an idea", body)
        self.assertIn("Today so far unavailable: boom happened", body)

    def test_nothing_is_marked_sent_when_no_channel_accepts_it(self):
        self.s.aipb("notes", "add", "x", env={"AIPB_NOW": epoch("2026-12-09 07:00")})
        self.make(members=["notes:recent"])
        with mock.patch.object(notify, "send", return_value={"ntfy": "boom"}):
            with self.at("2026-12-09 08:05"):
                self.assertIn("FAILED", delivery.run_bundles()[0])
        with self.at("2026-12-09 08:15"):
            self.assertIn("sent", delivery.run_bundles()[0])

    def test_long_bundles_are_cut_between_sections_not_inside(self):
        blocks = [(f"S{i}", ("line %d " % i) * 60) for i in range(6)]
        msgs = delivery.split_message("Morning", blocks, ["X unavailable: y"], 1200)
        self.assertGreater(len(msgs), 1)
        self.assertTrue(msgs[0][0].startswith("Morning (1/"))
        joined = "\n\n".join(b for _, b in msgs)
        for i in range(6):
            self.assertIn(f"S{i}\n", joined)
        for _, b in msgs:
            self.assertLessEqual(len(b), 1000)
        self.assertEqual(delivery.split_message("T", [("A", "a")], [], 4000), [("T", "A\na")])

    def test_warnings_for_quiet_hours_neighbours_and_duplicates(self):
        self.s.aipb("quiet", "set", "22:00", "09:00")
        w = self.make()
        self.assertTrue(any("quiet hours" in x for x in w))
        w = delivery.bundle_set("evening", "Evening", ["ntfy"], times="08:20", members=["diary:today"])
        self.assertTrue(any("two messages close together" in x for x in w))
        self.assertTrue(any("arrive twice" in x for x in w))

    def test_a_bundle_held_by_quiet_hours_arrives_afterwards(self):
        self.s.aipb("notes", "add", "x", env={"AIPB_NOW": epoch("2026-12-09 05:00")})
        self.s.aipb("quiet", "set", "22:00", "09:00")
        self.make(members=["notes:recent"])
        with self.at("2026-12-09 08:05"):
            delivery.run_bundles()
            self.assertEqual(self.http.requests, [])
            self.assertEqual(notify.held_count(), 1)
        with self.at("2026-12-09 09:10"):
            self.assertEqual(notify.flush_held()["status"], "sent")
        self.assertEqual(len(self.http.requests), 1)

    def test_show_and_preview_commands(self):
        self.make()
        out = self.s.aipb("delivery", "show").stdout
        self.assertIn("sends no messages of its own", out)
        self.assertIn("morning", out)
        self.assertIn("diary:today", out)
        self.assertIn("uptime", out)
        prev = self.s.aipb("delivery", "bundle", "preview", "morning").stdout
        self.assertIn("Morning", prev)


class Sections(Base):
    def test_catalog_has_status_for_every_playbook_and_declared_sections(self):
        self.s.aipb("install", DIARY, "--answers", self.s.answers())
        refs = [r["ref"] for r in sections.catalog(delivery._layout())]
        self.assertEqual(refs, ["diary:status", "diary:yesterday", "diary:today"])
        r = sections.render(delivery._layout(), "diary:nope")
        self.assertEqual(r["status"], "error")

    def test_status_section_reads_the_summary_line(self):
        self.s.aipb("install", DIARY, "--answers", self.s.answers())
        self.assertEqual(sections.render(delivery._layout(), "diary:status")["status"], "empty")
        self.s.aipb("run", "diary")
        r = sections.render(delivery._layout(), "diary:status")
        self.assertEqual(r["status"], "ok")
        self.assertIn("0 entries today", r["text"])

    def test_manifest_rules(self):
        from aipb import manager
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            shutil.copytree(DIARY, os.path.join(d, "p"))
            m = json.loads(read(os.path.join(d, "p", "playbook.json")))
            m["digest_sections"] = [{"id": "status"}]
            write(os.path.join(d, "p", "playbook.json"), json.dumps(m))
            with self.assertRaises(AipbError):
                manager.load_manifest(os.path.join(d, "p"))
            m["digest_sections"] = []
            m["questions"].append({"key": "CHANNELS", "default": ""})
            write(os.path.join(d, "p", "playbook.json"), json.dumps(m))
            with self.assertRaises(AipbError) as e:
                manager.load_manifest(os.path.join(d, "p"))
            self.assertIn("delivery step", e.exception.message)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
