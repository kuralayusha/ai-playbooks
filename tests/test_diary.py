"""Diary and timeline (DESIGN.md §24): time rules, day boundary, closing, edits, emit, outbox, retention, purge,
notes. Time is simulated with AIPB_NOW (AIPB_TEST is set); the user's zone is Europe/Berlin."""
import datetime as dt
import json
import os
import stat
import sys
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

from aipb import notes, timeline  # noqa: E402
from aipb.util import AipbError  # noqa: E402

DIARY = os.path.join(REPO, "playbooks", "diary")
NOTES = os.path.join(REPO, "playbooks", "notes")


def epoch(s: str) -> str:
    return str(int(dt.datetime.fromisoformat(s).replace(tzinfo=ZoneInfo("Europe/Berlin")).timestamp()))


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        core_env = os.path.join(self.s.root, "config", "core.env")
        lines = [l for l in read(core_env).splitlines() if not l.startswith("TIMEZONE=")]
        write(core_env, "\n".join(lines + ["TIMEZONE=Europe/Berlin"]) + "\n")
        keep = {k: v for k, v in self.s.env.items() if k in ("AIPB_CRONTAB", "FAKE_CRONTAB_FILE", "AIPB_BIN_DIR")}
        self.patch = mock.patch.dict(os.environ, {"AIPB_ROOT": self.s.root, "AIPB_TEST": "1", "HOME": self.s.home,
                                                  "AIPB_NOW": epoch("2026-12-09 14:00"), **keep})
        self.patch.start()
        self.s.aipb("install", DIARY, "--answers", self.s.answers())

    def tearDown(self):
        self.patch.stop()
        self.s.cleanup()

    def now(self, stamp):
        return mock.patch.dict(os.environ, {"AIPB_NOW": epoch(stamp)})

    def cfg(self, **kv):
        path = os.path.join(self.s.root, "playbooks", "diary", "config.env")
        env = dict(l.split("=", 1) for l in read(path).splitlines() if "=" in l)
        env.update(kv)
        write(path, "".join(f"{k}={v}\n" for k, v in env.items()))


class TimeRules(Base):
    def test_stated_range_point_part_and_none(self):
        r = timeline.add("Gym", start="11:00", end="12:30", category="sport")
        self.assertEqual((r["time_kind"], r["time_basis"], r["day"]), ("range", "stated", "2026-12-09"))
        r = timeline.add("Called mum", start="9:05")
        self.assertEqual((r["time_kind"], r["start"], r["end"]), ("point", "09:05", None))
        r = timeline.add("Read", part="evening", category="leisure")
        self.assertEqual((r["time_kind"], r["start"], r["time_basis"]), ("part", None, "stated"))
        r = timeline.add("Tidied the desk")
        self.assertEqual((r["time_kind"], r["time_basis"]), ("none", "none"))
        self.assertEqual([x["text"] for x in timeline.active(timeline._layout(), "2026-12-09")],
                         ["Called mum", "Gym", "Read", "Tidied the desk"])  # timed, then parts, then no time

    def test_derived_and_estimated_times_are_marked(self):
        timeline.add("Worked", start="09:00", end="10:00", basis="stated", category="work")
        timeline.add("Break", start="10:00", end="10:15", basis="derived")
        timeline.add("Lunch", start="12:15", end="13:00", basis="estimated", category="meals")
        text = timeline.report("2026-12-09")
        self.assertIn("~10:00-10:15", text)
        self.assertIn("~12:15-13:00", text)
        self.assertIn("09:00-10:00", text)
        self.assertNotIn("~09:00", text)
        self.assertIn("work 1 h", text)
        self.assertTrue(text.rstrip().endswith("~ = estimated"))

    def test_basis_must_match_the_time(self):
        with self.assertRaises(AipbError):
            timeline.add("x", basis="estimated")            # no time, but a basis
        with self.assertRaises(AipbError):
            timeline.add("x", start="10:00", basis="none")  # a time without a basis
        with self.assertRaises(AipbError):
            timeline.add("x", start="10:00", basis="guess")
        with self.assertRaises(AipbError):
            timeline.add("x", start="10:00", part="morning")

    def test_bad_times_and_text(self):
        for kw in ({"start": "25:00"}, {"start": "10:61"}, {"start": "ten"}, {"end": "99:99"}):
            with self.assertRaises(AipbError):
                timeline.add("x", **kw)
        with self.assertRaises(AipbError):
            timeline.add("x", start="12:00", end="11:00")   # end before start, not a midnight crossing
        with self.assertRaises(AipbError):
            timeline.add("   ")
        with self.assertRaises(AipbError):
            timeline.add("x" * 1001)
        with self.assertRaises(AipbError):
            timeline.add("x", date="2026-13-40")
        with self.assertRaises(AipbError):
            timeline.add("x", category="Not Valid!")
        with self.assertRaises(AipbError):
            timeline.add("x", category="health")  # not one of the user's categories (and there is none by default)

    def test_no_health_categories_by_default(self):
        for c in ("health", "sleep", "mood"):
            self.assertNotIn(c, timeline.STARTER_CATEGORIES)

    def test_future_time_refused_but_plans_allowed(self):
        with self.assertRaises(AipbError) as e:
            timeline.add("Dentist", start="16:00")
        self.assertIn("plan", e.exception.hint)
        timeline.add("Dentist", start="16:00", plan=True)
        with self.assertRaises(AipbError):
            timeline.add("Tomorrow thing", date="2026-12-10", start="10:00")
        r = timeline.add("Dentist later", date="2026-12-10", start="10:00", plan=True)
        self.assertEqual(r["category"], "plan")
        timeline.add("Just now", start="14:03")  # within the 5 minute grace

    def test_crossing_midnight(self):
        r = timeline.add("Movie night", date="2026-12-08", start="23:00", end="01:30", category="leisure")
        self.assertTrue(r["crosses_midnight"])
        self.assertEqual(timeline.duration_minutes(r), 150)
        self.assertIn("23:00-01:30+1", timeline.report("2026-12-08"))

    def test_day_boundary_and_the_day_before(self):
        with self.now("2026-12-10 01:00"):
            r = timeline.add("Late coding", start="00:30", end="00:50", category="coding")
        self.assertEqual((r["date"], r["day"]), ("2026-12-10", "2026-12-09"))
        with self.now("2026-12-10 05:30"):
            r = timeline.add("Morning run", start="05:10", end="05:30", category="sport")
        self.assertEqual(r["day"], "2026-12-10")
        self.cfg(DAY_START="04:00")
        with self.now("2026-12-10 04:30"):
            r = timeline.add("Early", start="04:10")
        self.assertEqual(r["day"], "2026-12-10")
        with self.now("2026-12-10 03:30"):
            self.assertEqual(timeline.add("Still the night", start="03:10")["day"], "2026-12-09")

    def test_days_later_entry_keeps_both_dates(self):
        with self.now("2026-12-12 10:00"):
            r = timeline.add("Forgot to write this", date="2026-12-09", start="15:00")
        self.assertEqual(r["day"], "2026-12-09")
        self.assertTrue(r["created_at"].startswith("2026-12-12"))

    def test_yesterday_keyword(self):
        self.assertEqual(timeline.add("x", date="yesterday")["date"], "2026-12-08")


class Storage(Base):
    def test_duplicate_is_not_saved_twice(self):
        a = timeline.add("Gym", start="11:00", end="12:00")
        b = timeline.add("Gym", start="11:00", end="12:00")
        self.assertTrue(b["duplicate"])
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(timeline.active(timeline._layout(), "2026-12-09")), 1)
        timeline.add("Gym", start="13:00", end="14:00")  # another time: a different entry
        self.assertEqual(len(timeline.active(timeline._layout(), "2026-12-09")), 2)

    def test_overlap_is_allowed_and_flagged(self):
        a = timeline.add("Coding", start="10:00", end="12:00", category="coding")
        b = timeline.add("Music", start="11:00", end="11:30", category="leisure")
        self.assertEqual(b["overlaps"], [a["id"]])
        self.assertIn("overlaps another entry", "\n".join(timeline.show("2026-12-09")))
        c = timeline.add("Lunch", start="12:00", end="13:00", category="meals")
        self.assertEqual(c["overlaps"], [])  # touching is not overlapping

    def test_edit_appends_a_revision_and_keeps_the_old_one(self):
        r = timeline.add("Gym", start="11:00", end="12:00", category="sport")
        e = timeline.edit(r["id"], start="11:30", end="12:30")
        self.assertEqual((e["rev"], e["start"]), (2, "11:30"))
        self.assertEqual(timeline.active(timeline._layout())[0]["start"], "11:30")
        revs = [x for x in timeline._all_revs(timeline._layout()) if x["id"] == r["id"]]
        self.assertEqual([x["rev"] for x in revs], [1, 2])
        e = timeline.edit(r["id"], text="Gym, legs", category="learning")
        self.assertEqual((e["text"], e["category"], e["rev"]), ("Gym, legs", "learning", 3))
        self.assertEqual(e["start"], "11:30")  # untouched fields stay
        e = timeline.edit(r["id"], part="evening")  # re-timing replaces the whole time
        self.assertEqual((e["time_kind"], e["start"], e["end"]), ("part", None, None))
        with self.assertRaises(AipbError):
            timeline.edit(r["id"], nonsense="x")
        with self.assertRaises(AipbError):
            timeline.edit("e-nope", text="x")

    def test_edit_across_a_day_boundary_and_a_month(self):
        r = timeline.add("Late", start="14:00", date="2026-11-30")
        e = timeline.edit(r["id"], date="2026-12-01")
        self.assertEqual(e["date"], "2026-12-01")
        self.assertEqual([x["day"] for x in timeline.active(timeline._layout())], ["2026-12-01"])
        files = sorted(os.listdir(timeline.directory(timeline._layout())))
        self.assertIn("2026-11.jsonl", files)
        self.assertIn("2026-12.jsonl", files)

    def test_cancel_hides_but_keeps(self):
        r = timeline.add("Oops", start="10:00")
        timeline.cancel(r["id"])
        self.assertEqual(timeline.active(timeline._layout(), "2026-12-09"), [])
        self.assertIn("nothing logged", "\n".join(timeline.show("2026-12-09")))
        self.assertEqual(len([x for x in timeline._all_revs(timeline._layout()) if x["id"] == r["id"]]), 2)
        self.assertTrue(timeline.cancel(r["id"])["cancelled"])  # twice is fine
        with self.assertRaises(AipbError):
            timeline.edit(r["id"], text="back")
        # the same words can be added again afterwards
        self.assertFalse(timeline.add("Oops", start="10:00").get("duplicate"))

    def test_files_are_private_and_a_torn_last_line_is_skipped(self):
        timeline.add("Gym", start="11:00")
        d = timeline.directory(timeline._layout())
        path = os.path.join(d, "2026-12.jsonl")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, "a") as f:
            f.write('{"id": "e-torn", "rev": 1, "da')  # a crash in the middle of a write
        self.assertEqual(len(timeline.active(timeline._layout())), 1)
        timeline.add("After the crash", start="12:00")
        self.assertEqual(len(timeline.active(timeline._layout())), 2)

    def test_find(self):
        timeline.add("Wrote the blog post", start="10:00", category="work")
        timeline.add("Walk in the park", start="12:00", category="sport")
        self.assertEqual(len(timeline.find("blog")), 1)
        self.assertEqual(timeline.find("nothing like this"), ["No entry matches."])
        with self.assertRaises(AipbError):
            timeline.find("   ")

    def test_empty_day_says_so_and_invents_nothing(self):
        self.assertEqual(timeline.report("2026-12-08"), "Nothing logged.")

    def test_categories_can_be_changed(self):
        self.assertNotIn("reading", timeline.categories("list"))
        timeline.categories("add", "reading")
        timeline.add("Book", category="reading")
        timeline.categories("rm", "reading")
        with self.assertRaises(AipbError):
            timeline.add("Book 2", category="reading")


class Closing(Base):
    def test_close_is_a_marker_not_a_seal(self):
        timeline.add("Work", start="09:00", end="10:00", category="work")
        r = timeline.close()
        self.assertEqual((r["day"], r["closed"], r["by"]), ("2026-12-09", True, "user"))
        self.assertFalse(timeline.close()["closed"])
        timeline.add("One more thing", start="13:00")
        self.assertEqual(len(timeline.active(timeline._layout(), "2026-12-09")), 2)
        self.assertIn("(closed)", timeline.show("2026-12-09")[0])

    def test_auto_close_at_day_start_only_for_days_with_entries(self):
        timeline.add("Work", start="09:00", end="10:00", category="work")
        self.assertEqual(timeline.auto_close(), [])  # the day is still running
        with self.now("2026-12-10 04:59"):
            self.assertEqual(timeline.auto_close(), [])  # still before DAY_START: the same lived day
        with self.now("2026-12-10 05:00"):
            self.assertEqual(timeline.auto_close(), ["2026-12-09"])
            self.assertEqual(timeline.auto_close(), [])
        self.assertEqual(timeline.close("2026-12-09")["by"], "auto")

    def test_closing_does_not_create_sleep_data(self):
        timeline.close()
        rows = timeline._all_revs(timeline._layout())
        self.assertEqual([r["type"] for r in rows], ["close"])
        self.assertEqual(timeline.active(timeline._layout()), [])


class Emit(Base):
    def test_sources_are_filtered(self):
        r = timeline.emit("notes", "Note in inbox: hi")
        self.assertEqual(r["status"], "saved")
        r = timeline.emit("ci-triage", "A run failed")
        self.assertEqual(r["status"], "skipped")
        self.assertIn("ACCEPT_SOURCES", r["why"])
        self.cfg(ACCEPT_SOURCES="*")
        self.assertEqual(timeline.emit("ci-triage", "A run failed")["status"], "saved")

    def test_emit_is_idempotent_with_a_key_and_takes_explicit_times(self):
        a = timeline.emit("notes", "x", key="note:1", at="2026-12-09 09:30")
        b = timeline.emit("notes", "x", key="note:1", at="2026-12-09 09:30")
        self.assertEqual((a["status"], b["status"]), ("saved", "duplicate"))
        e = timeline.active(timeline._layout())[0]
        self.assertEqual((e["start"], e["source"], e["time_basis"]), ("09:30", "notes", "stated"))
        timeline.emit("notes", "no time", at="2026-12-09")
        self.assertEqual(timeline.active(timeline._layout())[-1]["time_kind"], "none")

    def test_a_bad_value_is_raised_not_queued(self):
        with self.assertRaises(AipbError):
            timeline.emit("notes", "x", at="2026-12-09 99:99")

    def test_skipped_without_the_diary(self):
        self.s.aipb("uninstall", "diary", "--data", "delete")
        self.assertEqual(timeline.emit("notes", "x")["status"], "skipped")
        with self.assertRaises(AipbError):
            timeline.add("x")

    def test_unwritable_log_goes_to_the_outbox_and_is_retried(self):
        with mock.patch.object(timeline, "_append", side_effect=OSError("disk full")):
            r = timeline.emit("notes", "kept for later", key="note:q")
        self.assertEqual(r["status"], "queued")
        self.assertEqual(timeline.stats()["outbox"], 1)
        self.assertEqual(timeline.flush_outbox(), {"saved": 1, "left": 0, "dropped": 0})
        self.assertEqual([x["text"] for x in timeline.active(timeline._layout())], ["kept for later"])
        self.assertEqual(timeline.stats()["outbox"], 0)
        with mock.patch.object(timeline, "_append", side_effect=OSError("still full")):
            timeline.emit("notes", "again", key="note:r")
            self.assertEqual(timeline.flush_outbox()["left"], 1)


class Housekeeping(Base):
    def test_retention_deletes_whole_old_months_only(self):
        timeline.add("Old", date="2026-08-15", start="10:00")
        timeline.add("Newer", date="2026-11-20", start="10:00")
        timeline.add("Today", start="10:00")
        self.assertEqual(timeline.apply_retention(), [])  # keep everything by default
        self.cfg(RETENTION_DAYS="90")
        self.assertEqual(timeline.apply_retention(), ["2026-08"])
        self.assertEqual(sorted(x["text"] for x in timeline.active(timeline._layout())), ["Newer", "Today"])

    def test_export_never_overwrites_and_is_private(self):
        timeline.add("Gym", start="10:00")
        out = os.path.join(self.s.dir, "export.jsonl")
        self.assertIn("1 record", timeline.export(out))
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        with self.assertRaises(AipbError):
            timeline.export(out)

    def test_purge_needs_a_yes_and_can_be_limited_by_date(self):
        timeline.add("Old", date="2026-12-01", start="10:00")
        timeline.add("New", start="10:00")
        with self.assertRaises(AipbError) as e:
            timeline.purge(before="2026-12-05")
        self.assertIn("1 entry", e.exception.message)
        self.assertEqual(len(timeline.active(timeline._layout())), 2)  # nothing happened without --yes
        self.assertIn("Deleted 1 entry", timeline.purge(before="2026-12-05", confirm=True))
        self.assertEqual([x["text"] for x in timeline.active(timeline._layout())], ["New"])
        with self.assertRaises(AipbError):
            timeline.purge()
        timeline.purge(everything=True, confirm=True)
        self.assertEqual(timeline.active(timeline._layout()), [])

    def test_uninstall_asks_about_the_log_and_removes_it_with_delete(self):
        timeline.add("Gym", start="10:00")
        r = self.s.aipb("uninstall", "diary", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("state/timeline", r.stderr)
        self.s.aipb("uninstall", "diary", "--data", "archive")
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "state", "timeline")))
        self.assertTrue([f for f in os.listdir(self.s.home) if f.startswith("ai-playbooks-diary-")])

    def test_cron_tick_and_status(self):
        timeline.add("Work", start="09:00", end="10:00", category="work")
        with self.now("2026-12-10 06:00"):
            self.s.aipb("run", "diary", env={"AIPB_NOW": epoch("2026-12-10 06:00")})
        self.assertTrue(timeline.is_closed(timeline._layout(), "2026-12-09"))
        out = self.s.aipb("status", "diary").stdout
        self.assertIn("0 entries today, 1 in total", out)

    def test_sections_for_bundles(self):
        timeline.add("Work", start="09:00", end="10:00", category="work")
        run = os.path.join(DIARY, "run.py")
        import subprocess
        env = dict(os.environ, PYTHONPATH=os.path.join(REPO, "core", "lib"))
        out = subprocess.run([sys.executable, run, "--section", "today"], env=env, capture_output=True, text=True)
        self.assertIn("09:00-10:00  Work", out.stdout)
        out = subprocess.run([sys.executable, run, "--section", "yesterday"], env=env, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "")
        bad = subprocess.run([sys.executable, run, "--section", "x"], env=env, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)


class Notes(Base):
    def setUp(self):
        super().setUp()
        self.s.aipb("install", NOTES)

    def test_note_is_saved_and_logged_with_a_pointer_back(self):
        r = notes.add("Idea: a playbook for backups\nmore detail here", tags=["ideas"], at="2026-12-09 10:15")
        self.assertEqual(r["log"]["status"], "saved")
        e = timeline.active(timeline._layout())[0]
        self.assertEqual((e["source"], e["start"], e["category"]), ("notes", "10:15", "idea"))
        self.assertEqual(e["ref"], {"kind": "note", "id": f"inbox/{r['id']}"})
        self.assertIn("Idea: a playbook for backups", e["text"])
        self.assertNotIn("more detail", e["text"])  # only the first line goes to the log

    def test_collections_are_explicit_except_the_inbox(self):
        with self.assertRaises(AipbError) as e:
            notes.add("x", collection="ideas")
        self.assertIn("collections add ideas", e.exception.hint)
        notes.create("business-ideas")
        notes.add("Sell the thing", collection="business-ideas")
        notes.add("Buy milk")  # inbox is created by the first note
        self.assertEqual(dict(notes.collections()), {"business-ideas": 1, "inbox": 1})
        with self.assertRaises(AipbError):
            notes.create("Bad Name")

    def test_the_note_survives_when_the_log_cannot_take_it(self):
        self.cfg(ACCEPT_SOURCES="user")
        r = notes.add("Kept anyway")
        self.assertEqual(r["log"]["status"], "skipped")
        self.assertEqual(len(notes.list_notes()), 1)
        with mock.patch.object(timeline, "emit", side_effect=AipbError("broken")):
            r = notes.add("Kept again")
        self.assertEqual(r["log"]["status"], "failed")
        self.assertEqual(len(notes.list_notes()), 2)

    def test_edit_move_done_find_remove_export(self):
        notes.create("todo")
        a = notes.add("Call the bank", collection="todo", tags=["Admin"])
        self.assertEqual(notes.find("bank")[0]["tags"], ["admin"])
        notes.edit(a["id"], done=True)
        self.assertTrue(notes.list_notes("todo")[0]["done"])
        notes.create("done-things")
        notes.move(f"todo/{a['id']}", "done-things")
        self.assertEqual(notes.list_notes("todo"), [])
        out = os.path.join(self.s.dir, "n.md")
        self.assertIn("1 note", notes.export("done-things", out))
        self.assertIn("- [x] Call the bank", read(out))
        with self.assertRaises(AipbError):
            notes.export("done-things", out)
        notes.remove(a["id"])
        with self.assertRaises(AipbError):
            notes.remove(a["id"])

    def test_removing_a_collection_with_notes_needs_a_yes(self):
        notes.add("x")
        with self.assertRaises(AipbError):
            notes.remove_collection("inbox")
        self.assertIn("removed", notes.remove_collection("inbox", confirm=True))

    def test_limits(self):
        with self.assertRaises(AipbError):
            notes.add("")
        with self.assertRaises(AipbError):
            notes.add("x" * 5001)

    def test_recent_section_and_uninstall_keeps_asking_about_data(self):
        notes.add("Fresh note")
        import subprocess
        env = dict(os.environ, PYTHONPATH=os.path.join(REPO, "core", "lib"))
        out = subprocess.run([sys.executable, os.path.join(NOTES, "run.py"), "--section", "recent"], env=env,
                             capture_output=True, text=True)
        self.assertIn("Fresh note", out.stdout)
        r = self.s.aipb("uninstall", "notes", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("state/notes", r.stderr)
        self.s.aipb("uninstall", "notes", "--data", "delete")
        self.assertFalse(os.path.exists(os.path.join(self.s.root, "state", "notes")))


if __name__ == "__main__":
    unittest.main()
