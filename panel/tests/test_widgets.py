"""Stage 6: the `panel` blocks of every shipped playbook, the data-source resolver and its limits, the widget payloads and
`action.run` (DESIGN.md 26.7, 26.10)."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import HOSTILE, REPO, SECRET_SETTING, PanelEnv  # noqa: E402
from widgets_support import IDS, PLAYBOOKS, lay_out, seed, write  # noqa: E402

from aipb import events, panelcheck, timeline  # noqa: E402
from aipb.layout import Layout  # noqa: E402
from server import widgets  # noqa: E402


class TempRoot(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="aipb-widgets-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        write(os.path.join(self.root, ".aipb-root"), "x\n")
        write(os.path.join(self.root, "registry.json"), {"playbooks": {}})
        write(os.path.join(self.root, "config", "core.env"), "LANGUAGE=en\nTIMEZONE=UTC\n")
        saved = os.environ.get("AIPB_ROOT")
        os.environ["AIPB_ROOT"] = self.root
        self.addCleanup(lambda: os.environ.pop("AIPB_ROOT") if saved is None else os.environ.__setitem__("AIPB_ROOT", saved))
        self.L = Layout(self.root)

    def block(self, pid, *items, **extra):
        """Replace the installed playbook's block with these widgets (as a user or a hostile manifest might)."""
        path = os.path.join(self.root, "playbooks", pid, "code", "playbook.json")
        m = json.load(open(path))
        m["panel"] = {"version": 1, "widgets": list(items), **extra}
        write(path, m)
        return widgets.view(self.L, pid, "en")

    def table(self, source, *keys):
        return {"type": "table", "title": "T", "source": source, "columns": [{"key": k, "label": k} for k in keys]}


class EveryPlaybookTests(TempRoot):
    def test_every_playbook_has_a_block_that_passes_panel_check(self):
        for pid in IDS:
            res = panelcheck.check_dir(os.path.join(PLAYBOOKS, pid))
            self.assertEqual(res["errors"], [], pid)
            self.assertTrue(res["panel"], f"{pid} has no panel block")

    def test_every_block_draws_its_fixture_data(self):
        for pid in IDS:
            seed(self.root, pid)
        for pid in IDS:
            events.record("notification", pid, self.L, channel="telegram", result="ok", severity="warning", title=f"{pid} says " + HOSTILE[0])
        timeline.add("walked the dog", date=None, start=None)
        for pid in IDS:
            for lang in ("en", "tr", "de", "es"):
                v = widgets.view(self.L, pid, lang)
                self.assertTrue(v["block"], pid)
                bad = [(w["type"], w["title"], w["state"]) for w in v["widgets"] if w["state"] != "ok"]
                self.assertEqual(bad, [], pid)
                self.assertTrue(all(w["title"] for w in v["widgets"]), pid)
                json.dumps(v, allow_nan=False)

    def test_every_block_survives_a_fresh_install_with_no_data(self):
        for pid in IDS:
            lay_out(self.root, pid)
            v = widgets.view(self.L, pid, "en")
            self.assertEqual([w for w in v["widgets"] if w["state"] in ("invalid", "unsupported", "too_large")], [], pid)

    def test_state_fields_named_in_blocks_exist_in_the_code(self):
        """A column or path that no run.py (or core module) writes would be an invented field."""
        core = "".join(open(os.path.join(REPO, "core", "lib", "aipb", n), encoding="utf-8").read() for n in ("incidents.py", "timeline.py"))
        for pid in IDS:
            code = open(os.path.join(PLAYBOOKS, pid, "run.py"), encoding="utf-8").read() + core
            block = json.load(open(os.path.join(PLAYBOOKS, pid, "playbook.json")))["panel"]
            for w in block["widgets"]:
                sources = [w.get("source")] + [it["source"] for it in w.get("items", [])]
                if not any(s and ("state" in s or "history" in s) for s in sources):
                    continue
                names = [c["key"] for c in w.get("columns", [])] + [w[k] for k in ("value", "field") if k in w]
                for s in sources:
                    if s:
                        names += s.get("path", "").replace("[*]", "").split(".")[1:]
                        names += [s[k] for k in ("x", "y", "group") if k in s]
                for name in names:
                    if name not in ("_key", "value"):
                        self.assertRegex(code, rf"""["']{name}["']|\b{name}=""", f"{pid}: `{name}` is not written by run.py")


class RealRunTests(unittest.TestCase):
    """The real run.py writes, the block reads: no fixture in between."""

    def test_real_runs_fill_the_widgets(self):
        env = PanelEnv(data=False)
        self.addCleanup(env.close)
        s = env.s
        s.aipb("channel", "add", "telegram", "--answers", s.answers(BOT_TOKEN="good-token", CHAT_ID="4242"))
        backups = tempfile.mkdtemp(prefix="backups-")
        self.addCleanup(shutil.rmtree, backups, ignore_errors=True)
        write(os.path.join(backups, "db.sql"), "x" * 4096)
        answers = {
            "uptime": {"TARGETS": env.http.url + "/ok", "AI_DIAGNOSIS": "off"},
            "server-watch": {"AI_DIAGNOSIS": "off", "AUTONOMY": "0"},
            "backup-guard": {"BACKUPS": f"db|{backups}/*.sql|file|26|0", "AI_HINTS": "off"},
            "expiry-watch": {"MANUAL": "passport=2031-01-01"},
        }
        for pid, a in answers.items():
            s.aipb("install", os.path.join(PLAYBOOKS, pid), "--answers", s.answers(CHANNELS="telegram", HISTORY="summary", **a))
            s.aipb("run", pid, check=False)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(s.env)
        L = Layout(env.root)
        want = {"uptime": ["Targets", "Response time"], "server-watch": ["Load (5 min)", "Available memory", "Disk usage"],
                "backup-guard": ["Newest file of each backup", "Backup age"], "expiry-watch": ["Expiry dates"]}
        for pid, titles in want.items():
            by = {w["title"]: w for w in widgets.view(L, pid, "en")["widgets"]}
            for title in titles:
                self.assertEqual(by[title]["state"], "ok", f"{pid} / {title}: {by[title]}")


class ConfinementTests(TempRoot):
    def setUp(self):
        super().setUp()
        self.pdir = seed(self.root, "uptime")
        write(os.path.join(self.root, "secrets", "uptime.env"), f"TOKEN={SECRET_SETTING}\n")
        self.outside = os.path.join(self.root, "outside.json")
        write(self.outside, {"targets": {"STOLEN": {"last_error": "STOLEN"}}, "at": "2099-01-01T00:00:00+00:00", "ms": 1})
        self.src = {"state": "state.json", "path": "$.targets[*]"}

    def one(self, widget, **extra):
        return self.block("uptime", widget, **extra)["widgets"][0]

    def test_traversal_and_absolute_paths_are_invalid(self):
        for source in ({"state": "../../secrets/uptime.env"}, {"state": "/etc/passwd"}, {"state": "config.env"},
                       {"history": "data/../state.json"}, {"history": "data/../../../outside.json"}, {"history": "../secrets/*.jsonl"},
                       {"state": "state.json", "path": "$..targets"}, {"state": "state.json", "path": "$.targets[?(@)]"}):
            w = self.one(self.table(source, "last_error"))
            self.assertEqual(w["state"], "invalid", source)
            self.assertNotIn("rows", w)

    def test_symlinks_are_never_followed(self):
        state = os.path.join(self.pdir, "state.json")
        os.unlink(state)
        os.symlink(self.outside, state)
        self.assertEqual(self.one(self.table(self.src, "last_error"))["state"], "empty")
        data = os.path.join(self.pdir, "data")
        shutil.rmtree(data)
        os.makedirs(data)
        os.symlink(self.outside, os.path.join(data, "2099-01-01.jsonl"))
        history = {"history": "data/*.jsonl", "x": "at", "y": "ms"}
        self.assertEqual(self.one({"type": "series", "title": "s", "source": history})["state"], "empty")
        shutil.rmtree(data)
        os.symlink(self.root, data)                          # the whole folder swapped for a link
        self.assertNotIn("STOLEN", json.dumps(self.block("uptime", self.table({"history": "data/*.jsonl"}, "target"))))
        for name in ("summary.json", "incidents.json", "config.env"):
            os.unlink(os.path.join(self.pdir, name))
            os.symlink(os.path.join(self.root, "secrets", "uptime.env"), os.path.join(self.pdir, name))
        v = self.block("uptime", {"type": "status", "title": "s", "source": {"summary": {}}},
                       {"type": "kv", "title": "k", "items": [{"label": "l", "source": {"config": ["KEYWORD"]}}]},
                       {"type": "events", "title": "i", "source": {"incidents": {}}})
        self.assertNotIn(SECRET_SETTING, json.dumps(v))
        self.assertEqual([w["state"] for w in v["widgets"]], ["empty", "ok", "empty"])  # the setting shows its default

    def test_a_playbook_folder_that_is_a_link_gives_nothing(self):
        moved = self.pdir + ".real"
        os.rename(self.pdir, moved)
        os.symlink(moved, self.pdir)
        self.assertEqual(widgets.view(self.L, "uptime", "en")["widgets"], [])

    def test_fifo_and_oversize_files(self):
        state = os.path.join(self.pdir, "state.json")
        os.unlink(state)
        os.mkfifo(state)
        t0 = time.monotonic()
        self.assertEqual(self.one(self.table(self.src, "last_error"))["state"], "empty")
        self.assertLess(time.monotonic() - t0, 5)
        os.unlink(state)
        write(state, {"targets": {"a": {"last_error": "x" * (widgets.STATE_MAX + 10)}}})
        self.assertEqual(self.one(self.table(self.src, "last_error"))["state"], "too_large")
        write(state, {"targets": {str(i): {"last_error": "y" * 2000} for i in range(300)}})
        w = self.one(self.table(self.src, "last_error"))
        self.assertLessEqual(max(len(r["last_error"]) for r in w["rows"]), widgets.STRING_MAX)
        write(state, {"targets": {str(i): {"last_error": "z"} for i in range(5000)}})
        self.assertEqual(len(self.one(self.table(self.src, "last_error"))["rows"]), widgets.ROWS_MAX)

    def test_big_history_is_cut_not_loaded(self):
        row = json.dumps({"at": "2099-01-01T00:00:00+00:00", "ms": 1, "pad": "p" * 1000}) + "\n"
        write(os.path.join(self.pdir, "data", "2099-01-01.jsonl"), row * 6000)
        rows = widgets.Source(self.L, "uptime").history({"history": "data/*.jsonl"})
        self.assertLess(len(rows), 4300)
        self.assertGreater(len(rows), 3000)

    def test_secret_names_addresses_and_secret_settings_never_leave(self):
        write(os.path.join(self.pdir, "state.json"), {"targets": {"https://bob:pw123456@h.example/x?key=zzz999&a=1": {
            "last_error": "GET https://h.example/y?token=qqq111 failed", "api_token": "tok-should-not-show", "password": "nope-nope"}}})
        out = json.dumps(self.block("uptime", self.table(self.src, "_key", "last_error"),
                                    {"type": "stat", "title": "s", "source": {"state": "state.json", "path": "$.targets"}}))
        for leak in ("pw123456", "zzz999", "qqq111", "tok-should-not-show", "nope-nope", "bob:"):
            self.assertNotIn(leak, out)
        self.assertIn("h.example/x?key=", out)
        m = json.load(open(os.path.join(self.pdir, "code", "playbook.json")))
        m["questions"].append({"key": "SITE_SECRET", "secret": True})
        write(os.path.join(self.pdir, "code", "playbook.json"), m)
        write(os.path.join(self.pdir, "config.env"), f"SITE_SECRET={SECRET_SETTING}\n")
        w = self.one({"type": "kv", "title": "k", "items": [{"label": "l", "source": {"config": ["SITE_SECRET"]}}]})
        self.assertEqual(w["state"], "invalid")
        self.assertNotIn(SECRET_SETTING, json.dumps(widgets.Source(self.L, "uptime").config(["SITE_SECRET"])))

    def test_other_playbooks_and_the_timeline_need_reads(self):
        seed(self.root, "server-watch")
        other = {"type": "events", "title": "e", "source": {"incidents": {"playbook": "server-watch"}}}
        self.assertEqual(self.one(other)["state"], "invalid")
        v = self.block("uptime", other, reads=["server-watch"])
        self.assertEqual((v["widgets"][0]["state"], v["reads"]), ("ok", ["server-watch"]))
        diary = {"type": "events", "title": "d", "source": {"timeline": {}}}
        self.assertEqual(self.one(diary)["state"], "invalid")
        self.assertNotEqual(self.block("uptime", diary, reads=["diary"])["widgets"][0]["state"], "invalid")

    def test_mail_playbooks_show_no_mail_text_unless_the_user_said_yes(self):
        seed(self.root, "inbox-digest")
        peek = {"type": "kv", "title": "k", "items": [{"label": "pending", "source": {"state": "state.json", "path": "$.pending"}}]}
        out = json.dumps(self.block("inbox-digest", peek, self.table({"state": "state.json", "path": "$.pending"}, "body", "title")))
        self.assertNotIn("PRIVATE MAIL TEXT", out)
        write(os.path.join(self.root, "config", "core.env"), "LOG_BODIES_INBOX_DIGEST=yes\n")
        self.assertIn("PRIVATE MAIL TEXT", json.dumps(self.block("inbox-digest", peek)))

    def test_tolerant_running_panel(self):
        v = self.block("uptime", {"type": "hologram", "title": "H"}, {"type": "stat", "title": "no source"}, "junk",
                       {"type": "markdown", "title": "m", "content": "**ok** <script>x</script>"})
        self.assertEqual([w["state"] for w in v["widgets"]], ["unsupported", "invalid", "unsupported", "ok"])
        path = os.path.join(self.pdir, "code", "playbook.json")
        m = json.load(open(path))
        for panel, problem in (({"version": 2, "widgets": []}, "version"), ("nonsense", "invalid"), ({"version": 1}, "invalid")):
            write(path, {**m, "panel": panel})
            v = widgets.view(self.L, "uptime", "en")
            self.assertEqual((v["block"], v["problem"], v["actions"]), (False, problem, []), panel)
        del m["panel"]
        write(path, m)
        v = widgets.view(self.L, "uptime", "en")
        self.assertEqual((v["block"], v["problem"], v["widgets"]), (False, "", []))
        write(path, "{not json")
        self.assertEqual(widgets.view(self.L, "uptime", "en")["block"], False)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = PanelEnv(data=True)
        s = cls.env.s
        s.aipb("install", os.path.join(PLAYBOOKS, "uptime"), "--answers",
               s.answers(TARGETS=cls.env.http.url + "/ok", AI_DIAGNOSIS="off", CHANNELS="telegram"))
        cls.env.start()
        cls.auth = cls.env.login()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def act(self, params, **kw):
        st, _, body = self.env.post("/api/actions/action.run", {"params": params}, kw.get("auth", self.auth))
        return st, json.loads(body)

    def manifest(self, mutate=None):
        path = os.path.join(self.env.root, "playbooks", "uptime", "code", "playbook.json")
        original = open(path).read()
        self.addCleanup(write, path, original)
        if mutate:
            m = json.loads(original)
            mutate(m)
            write(path, m)

    def test_view_needs_a_session_and_an_installed_playbook(self):
        self.assertEqual(self.env.req("GET", "/api/playbooks/uptime/panel")[0], 401)
        self.assertEqual(self.env.jget("/api/playbooks/nothere/panel", cookie=self.auth["cookie"])[0], 404)
        st, v = self.env.jget("/api/playbooks/uptime/panel", cookie=self.auth["cookie"])
        self.assertEqual((st, v["block"], [a["id"] for a in v["actions"]]), (200, True, ["check-now"]))
        st, v = self.env.jget("/api/playbooks/hello/panel", cookie=self.auth["cookie"])
        self.assertEqual((st, v["block"]), (200, False))

    def test_action_runs_only_registered_ids(self):
        self.assertEqual(self.act({"id": "uptime", "action": "nope"})[1]["error"], "unknown_action")
        self.assertEqual(self.act({"id": "hello", "action": "check-now"})[0], 404)
        self.assertEqual(self.act({"id": "uptime", "action": "check-now", "run": "id"})[0], 400)
        self.assertEqual(self.act({"id": "uptime", "action": "aipb run uptime"})[0], 400)
        st, _, _ = self.env.req("POST", "/api/actions/action.run", body={"params": {"id": "uptime", "action": "check-now"}}, cookie=self.auth["cookie"])
        self.assertEqual(st, 403)  # no CSRF token
        for run in ("aipb run hello", "aipb uninstall uptime", "aipb run uptime; id", "rm -rf /"):
            self.manifest(lambda m: m["panel"]["actions"][0].update(run=run))
            self.assertEqual(self.act({"id": "uptime", "action": "check-now"})[1]["error"], "unknown_action", run)

    def test_action_confirm_pause_run_and_audit(self):
        self.manifest(lambda m: m["panel"]["actions"][0].update(confirm=True))
        self.assertEqual(self.act({"id": "uptime", "action": "check-now"})[1]["error"], "confirm_required")
        self.env.s.aipb("pause", "uptime")
        self.assertEqual(self.act({"id": "uptime", "action": "check-now", "confirmed": True})[1]["error"], "paused")
        self.env.s.aipb("resume", "uptime")
        st, d = self.act({"id": "uptime", "action": "check-now", "confirmed": True})
        self.assertEqual((st, d.get("state"), d.get("rc")), (200, "done", 0), d)
        self.assertTrue(os.path.exists(os.path.join(self.env.root, "playbooks", "uptime", "state.json")))
        self.assertEqual(self.act({"id": "uptime", "action": "check-now", "confirmed": True})[0], 429)
        st, log = self.env.jget("/api/audit", cookie=self.auth["cookie"])
        self.assertIn("action.run", json.dumps(log))


if __name__ == "__main__":
    unittest.main()
