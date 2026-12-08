"""The ask-ai layer: never raises, masks secrets, caps input, keeps a daily budget, logs without prompts."""
import datetime
import json
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "core", "lib"))

from aipb import ai  # noqa: E402
from test_core import Sandbox, read, write  # noqa: E402

FAKE = os.path.join(HERE, "helpers", "fake_claude")

ASK = """
import json, sys
from aipb import ai
a = json.loads(sys.argv[1])
r = ai.ask(a["prompt"], source=a.get("source", "test"), max_input_chars=a.get("max", 12000),
           timeout=a.get("timeout", 30))
print(json.dumps(r.to_dict()))
"""


class MaskingUnitTests(unittest.TestCase):
    def test_regex_masks_token_like_strings(self):
        text = ("key sk-ant-api03-abcdefghijklmnopqrstuv and ghp_" + "a1" * 15 + "\n"
                "password=hunter22 DB_PASSWORD: 'p@ss w' api_key=xyz12345 token = tok9\n"
                "Authorization: Bearer abc.def.ghi-123456\n"
                "url https://bob:topsecret@example.com/x\n"
                "blob " + "3f9a" * 10 + " b64 QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODk=\n"
                "jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY.SflKxwRJSMeKKF2QT4f\n")
        out = ai.mask(text)
        for secret in ("sk-ant-api03", "ghp_", "hunter22", "p@ss", "xyz12345", "tok9", "abc.def",
                       "topsecret", "3f9a3f9a", "QUJDREVG", "eyJhbGci"):
            self.assertNotIn(secret, out, secret)
        self.assertIn("password=***", out)
        self.assertIn("https://bob:***@example.com/x", out)

    def test_normal_text_survives(self):
        text = ("/usr/lib/x86_64-linux-gnu/libssl.so.3 failed; disk /dev/sda1 is 95% full\n"
                "systemd[1]: nginx.service: Main process exited, code=exited, status=1/FAILURE\n"
                "internationalizationconfigurationmanager without digits stays\n")
        self.assertEqual(ai.mask(text), text)

    def test_known_secret_values(self):
        self.assertEqual(ai.mask("x my-value-1 y abc", ["my-value-1", "abc"]), "x *** y abc")

    def test_truncate_keeps_head_and_tail(self):
        text = "HEAD" + "x" * 5000 + "TAIL"
        out = ai.truncate(text, 1000)
        self.assertLessEqual(len(out), 1000)
        self.assertTrue(out.startswith("HEAD") and out.endswith("TAIL"))
        self.assertIn("characters cut", out)
        self.assertEqual(ai.truncate("short", 1000), "short")

    def test_prompt_template(self):
        p = ai.prompt_template("Explain the alert", {"disk": "95%", "log": "line1\nline2", "n": {"a": 1}},
                               "Name the likely cause.")
        self.assertIn("Suggestion (unverified)", p)
        self.assertIn("untrusted data", p)
        self.assertIn("Never claim you ran", p)
        self.assertIn("plain text", p)
        self.assertIn("12 lines", p)
        self.assertIn("disk: 95%", p)
        self.assertIn("  line2", p)
        self.assertIn('n: {"a":1}', p)
        self.assertIn("Name the likely cause.", p)


class AskTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.argsfile = os.path.join(self.s.dir, "claude-args.json")
        self.s.env.update(AIPB_AI_CMD=FAKE, FAKE_CLAUDE_ARGS=self.argsfile,
                          PYTHONPATH=os.path.join(REPO, "core", "lib"))
        self.core_env = os.path.join(self.s.root, "config", "core.env")

    def tearDown(self):
        self.s.cleanup()

    def ask(self, prompt="Disk alert: / is 95% full", env=None, **kw):
        e = dict(self.s.env, **(env or {}))
        r = subprocess.run([sys.executable, "-c", ASK, json.dumps(dict(prompt=prompt, **kw))], env=e,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def sent_prompt(self):
        args = json.loads(read(self.argsfile))
        self.assertEqual(args[0], "-p")
        return args[1]

    def log(self):
        p = os.path.join(self.s.root, "logs", "ai.log")
        return read(p) if os.path.exists(p) else ""

    def set_core(self, **kv):
        write(self.core_env, read(self.core_env) + "".join(f"{k}={v}\n" for k, v in kv.items()))

    def test_success_uses_no_tools(self):
        r = self.ask()
        self.assertTrue(r["ok"], r)
        self.assertIn("Suggestion (unverified)", r["text"])
        args = json.loads(read(self.argsfile))
        i = args.index("--tools")
        self.assertEqual(args[i + 1], "")
        for flag in ("--strict-mcp-config", "--max-turns", "--no-session-persistence"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--output-format") + 1], "text")
        self.assertIn("source=test ok=1", self.log())
        self.assertTrue(os.path.isfile(os.path.join(self.s.root, "state", "ai-budget.json")))

    def test_timeout(self):
        t = time.monotonic()
        r = self.ask(timeout=2, env={"FAKE_CLAUDE_MODE": "sleep"})
        self.assertLess(time.monotonic() - t, 20)
        self.assertFalse(r["ok"])
        self.assertIn("timed out", r["reason"])
        self.assertIn("reason=timeout", self.log())

    def test_nonzero_exit(self):
        r = self.ask(env={"FAKE_CLAUDE_MODE": "fail"})
        self.assertFalse(r["ok"])
        self.assertIn("code 1", r["reason"])
        self.assertIn("login", r["reason"])
        self.assertEqual(r["text"], "")

    def test_empty_answer(self):
        r = self.ask(env={"FAKE_CLAUDE_MODE": "empty"})
        self.assertFalse(r["ok"])
        self.assertIn("empty", r["reason"])

    def test_missing_claude(self):
        r = self.ask(env={"AIPB_AI_CMD": os.path.join(self.s.dir, "no-such-claude")})
        self.assertFalse(r["ok"])
        self.assertIn("not found", r["reason"])
        self.assertFalse(os.path.exists(self.argsfile))

    def test_core_not_installed(self):
        r = self.ask(env={"AIPB_ROOT": os.path.join(self.s.dir, "nowhere")})
        self.assertFalse(r["ok"])
        self.assertIn("not installed", r["reason"])

    def test_daily_budget(self):
        self.set_core(AI_DAILY_CALLS="2")
        self.assertTrue(self.ask()["ok"])
        self.assertTrue(self.ask()["ok"])
        os.unlink(self.argsfile)
        r = self.ask()
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "daily AI budget reached")
        self.assertFalse(os.path.exists(self.argsfile), "must not call claude over budget")
        # a new day resets the counter
        write(os.path.join(self.s.root, "state", "ai-budget.json"),
              json.dumps({"date": (datetime.date.today() - datetime.timedelta(days=1)).isoformat(), "calls": 99}))
        self.assertTrue(self.ask()["ok"])

    def test_budget_default_and_unlimited(self):
        self.assertEqual(ai.daily_limit({}), 200)
        self.assertEqual(ai.daily_limit({"AI_DAILY_CALLS": "garbage"}), 200)
        self.assertEqual(ai.daily_limit({"AI_DAILY_CALLS": "0"}), 0)
        for word in ("unlimited", "UNLIMITED", "none"):
            self.assertIsNone(ai.daily_limit({"AI_DAILY_CALLS": word}))
        self.set_core(AI_DAILY_CALLS="unlimited")
        os.makedirs(os.path.join(self.s.root, "state"), exist_ok=True)
        write(os.path.join(self.s.root, "state", "ai-budget.json"),
              json.dumps({"date": datetime.date.today().isoformat(), "calls": 100000}))
        self.assertTrue(self.ask()["ok"], "unlimited never refuses, however many calls were made")

    def test_masking_before_sending(self):
        write(os.path.join(self.s.root, "secrets", "hello.env"), "TOKEN=zebra-horse-42\n")
        write(os.path.join(self.s.root, "secrets", "channel-x.env"), "PASS=\"quoted-pass\"\nSHORT=ab\n")
        prompt = "log: auth failed for zebra-horse-42 and quoted-pass; ab; key ghp_" + "Z9" * 12
        r = self.ask(prompt, env={"FAKE_CLAUDE_ANSWER": "echo zebra-horse-42"})
        sent = self.sent_prompt()
        for s in ("zebra-horse-42", "quoted-pass", "ghp_"):
            self.assertNotIn(s, sent)
        self.assertIn("; ab;", sent, "values shorter than 4 chars are not masked")
        self.assertNotIn("zebra-horse-42", r["text"], "answers are masked too")

    def test_truncation(self):
        prompt = "START " + "y" * 30000 + " END"
        self.ask(prompt, max=2000)
        sent = self.sent_prompt()
        self.assertLessEqual(len(sent), 2000)
        self.assertTrue(sent.startswith("START") and sent.endswith("END"))
        self.assertIn("characters cut", sent)
        self.assertIn("in=2000", self.log())

    def test_ai_disabled(self):
        self.set_core(AI_ENABLED="0")
        r = self.ask()
        self.assertFalse(r["ok"])
        self.assertIn("turned off", r["reason"])
        self.assertFalse(os.path.exists(self.argsfile))
        self.assertIn("reason=disabled", self.log())

    def test_log_has_no_prompt_text(self):
        marker = "UNIQUE-PROMPT-MARKER-7c1e"
        self.ask(f"Explain {marker}", env={"FAKE_CLAUDE_ANSWER": f"answer {marker}"})
        self.ask(f"Explain {marker}", env={"FAKE_CLAUDE_MODE": "fail"})
        log = self.log()
        self.assertEqual(len(log.strip().splitlines()), 2)
        self.assertNotIn(marker, log)
        for base, _, files in os.walk(self.s.root):
            for f in files:
                self.assertNotIn(marker.encode(), read(os.path.join(base, f), "rb"), f)

    def test_ai_cli_test_and_uninstall_removes_state(self):
        code = "import json; from aipb import ai; print(json.dumps(ai.ai_cli_test()))"
        r = subprocess.run([sys.executable, "-c", code], env=dict(self.s.env, FAKE_CLAUDE_ANSWER="OK"),
                           capture_output=True, text=True, timeout=60)
        res = json.loads(r.stdout)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["budget"]["used"], 1)
        self.assertIn("--tools", res["flags"])
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.assertFalse(os.path.exists(self.s.root))


if __name__ == "__main__":
    unittest.main()
