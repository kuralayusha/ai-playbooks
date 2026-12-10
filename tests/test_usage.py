"""AI usage reader: aipb's own calls, Claude Code transcript token counters, limit events; never remaining quota."""
import datetime
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from test_core import Sandbox, write  # noqa: E402
from test_events import FAKE, Inproc, set_core  # noqa: E402
from aipb import ai, usage  # noqa: E402
from aipb.layout import Layout  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=datetime.timezone.utc)


def ts(**ago):
    return (NOW - datetime.timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def usage_line(when, msg_id, out=100, inp=10, cache_c=0, cache_r=0, model="claude-x", req="r1"):
    return json.dumps({"type": "assistant", "timestamp": when, "requestId": req,
                       "message": {"id": msg_id, "model": model, "content": [{"type": "text", "text": "PRIVATE ANSWER"}],
                                   "usage": {"input_tokens": inp, "output_tokens": out,
                                             "cache_creation_input_tokens": cache_c, "cache_read_input_tokens": cache_r}}})


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.proj = os.path.join(self.s.dir, "claude-projects")
        os.makedirs(os.path.join(self.proj, "-home-x"))

    def tearDown(self):
        self.s.cleanup()

    def transcript(self, name, lines, age_days=0):
        p = os.path.join(self.proj, "-home-x", name)
        write(p, "\n".join(lines) + "\n")
        t = (NOW - datetime.timedelta(days=age_days)).timestamp()
        os.utime(p, (t, t))
        return p

    def read(self):
        with Inproc(self.s):
            return usage.read(Layout(self.s.root), NOW, [self.proj])

    def test_tokens_in_windows_dedup_and_no_content(self):
        self.transcript("a.jsonl", [
            usage_line(ts(hours=1), "m1", out=100, inp=10, cache_c=5, cache_r=1000),
            usage_line(ts(hours=1), "m1", out=300, inp=10, cache_c=5, cache_r=1000),   # same message streamed again
            usage_line(ts(hours=6), "m2", out=50, inp=5, model="claude-y", req="r2"),   # outside 5 h, inside 7 d
            usage_line(ts(days=9), "m3", out=999, inp=999, req="r3"),                    # outside the window
            "not json at all", json.dumps({"type": "user", "message": {"content": "hello"}}),
        ])
        c = self.read()["claude_code"]
        self.assertTrue(c["available"])
        h5, d7 = c["last_5h"], c["last_7d"]
        self.assertEqual((h5["messages"], h5["input_tokens"], h5["output_tokens"], h5["total_tokens"]), (1, 10, 300, 310))
        self.assertEqual((h5["cache_creation_input_tokens"], h5["cache_read_input_tokens"]), (5, 1000))
        self.assertEqual((d7["messages"], d7["total_tokens"]), (2, 365))
        self.assertEqual(set(c["by_model"]), {"claude-x", "claude-y"})
        self.assertEqual(c["daily"][-1]["date"] in {d["date"] for d in c["daily"]}, True)
        self.assertNotIn("PRIVATE ANSWER", json.dumps(self.read()))

    def test_old_files_are_not_opened_and_missing_dir_is_fine(self):
        p = self.transcript("old.jsonl", [usage_line(ts(hours=1), "m9", out=777)], age_days=40)
        self.assertEqual(self.read()["claude_code"]["last_7d"]["messages"], 0)  # file too old to even read
        self.assertTrue(os.path.exists(p))
        with Inproc(self.s):
            out = usage.read(Layout(self.s.root), NOW, [])
        self.assertEqual(out["claude_code"], {"available": False})

    def test_limit_events_from_transcripts_carry_no_text(self):
        reset = int(NOW.timestamp()) + 3600
        err = json.dumps({"type": "assistant", "timestamp": ts(hours=2), "isApiErrorMessage": True,
                          "message": {"content": [{"type": "text", "text": f"Claude AI usage limit reached|{reset}"}]}})
        self.transcript("b.jsonl", [err, usage_line(ts(hours=1), "m1")])
        out = self.read()
        lim = out["limit_events"]
        self.assertEqual(len(lim), 1)
        self.assertEqual(lim[0]["source"], "claude-code")
        self.assertEqual(lim[0]["lasted_seconds"], reset - int((NOW - datetime.timedelta(hours=2)).timestamp()))
        self.assertNotIn("usage limit reached", json.dumps(out))

    def test_aipb_layer_counts_calls_failures_and_limit_hits(self):
        set_core(self.s, AI_DAILY_CALLS="50")
        with Inproc(self.s, AIPB_AI_CMD=FAKE):
            for _ in range(2):
                ai.ask("x", source="alpha")
            os.environ["FAKE_CLAUDE_MODE"] = "fail"
            ai.ask("x", source="beta")
            os.environ["FAKE_CLAUDE_MODE"] = "limit"
            ai.ask("x", source="beta")
            L = Layout(self.s.root)
            now = datetime.datetime.now(datetime.timezone.utc)
            out = usage.read(L, now, [])
        a = out["aipb"]
        self.assertEqual((a["today"]["used"], a["today"]["limit"]), (4, 50))
        self.assertEqual(a["calls_today_logged"], 4)
        w = a["last_7d"]
        self.assertEqual((w["calls"], w["failed"], w["limit_hits"]), (4, 2, 1))
        self.assertEqual(w["by_source"]["alpha"]["calls"], 2)
        self.assertEqual(w["by_source"]["beta"]["failed"], 2)
        self.assertEqual(out["limit_events"][0]["source"], "aipb")
        self.assertEqual(out["limit_events"][0]["what"], "beta")

    def test_never_reports_remaining_quota(self):
        out = self.read()
        self.assertIsNone(out["quota_remaining"])
        self.assertEqual(out["quota_note"], "usage.no_remaining")
        self.assertEqual(out["providers"], {})

    def test_transcript_dirs_honour_config_dir_and_override(self):
        with Inproc(self.s):
            os.environ.pop("AIPB_CLAUDE_PROJECTS", None)
            cfg = os.path.join(self.s.dir, "cfg")
            os.makedirs(os.path.join(cfg, "projects"))
            os.environ["CLAUDE_CONFIG_DIR"] = cfg
            self.assertIn(os.path.join(cfg, "projects"), usage.transcript_dirs())
            os.environ["AIPB_CLAUDE_PROJECTS"] = self.proj
            self.assertEqual(usage.transcript_dirs(), [self.proj])

    def test_cli_usage_json(self):
        r = self.s.aipb("api", "usage", env={"AIPB_CLAUDE_PROJECTS": self.proj})
        self.assertIn('"quota_remaining": null', r.stdout)


if __name__ == "__main__":
    unittest.main()
