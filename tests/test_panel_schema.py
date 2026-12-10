"""`requires` and `panel` (DESIGN.md §26.7, PANEL.md): the minimal JSON Schema checker, the shipped schemas and their
examples, `load_manifest` rules, the catalog copy, `aipb panel check`, and mail-source detection in the event store."""
import copy
import glob
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import HELLO, REPO, Sandbox, read, write

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import catalog, events, jsoncheck, manager, panelcheck  # noqa: E402
from aipb.layout import Layout  # noqa: E402
from aipb.util import AipbError  # noqa: E402

SCHEMA_DIR = os.path.join(REPO, "panel", "schema")
EXAMPLES = os.path.join(SCHEMA_DIR, "examples")
PANEL = jsoncheck.load("panel-1")
REQUIRES = jsoncheck.load("requires-1")


def load(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return json.load(f)


def uptime():
    return load("uptime.panel.json")


def bad(block, *path_value):
    """A deep copy of block with value set at the path ((key, key, ..., value))."""
    b = copy.deepcopy(block)
    node = b
    for k in path_value[:-2]:
        node = node[k]
    node[path_value[-2]] = path_value[-1]
    return b


class Schemas(unittest.TestCase):
    def test_core_copy_equals_canonical_schema(self):
        for name in ("panel-1.json", "requires-1.json"):
            self.assertEqual(read(os.path.join(SCHEMA_DIR, name)), read(os.path.join(REPO, "core", "schema", name)),
                             "core/schema/ must mirror panel/schema/ (python3 scripts/sync_schema.py)")

    def test_examples_pass(self):
        files = sorted(glob.glob(os.path.join(EXAMPLES, "*.panel.json")))
        self.assertEqual(len(files), 3)
        for f in files:
            self.assertEqual(jsoncheck.validate(json.load(open(f)), PANEL), [], f)
        files = sorted(glob.glob(os.path.join(EXAMPLES, "requires.*.json")))
        self.assertGreaterEqual(len(files), 4)
        for f in files:
            self.assertEqual(jsoncheck.validate(json.load(open(f)), REQUIRES), [], f)

    def test_every_playbook_manifest_matches_its_example_where_one_exists(self):
        for pid in ("uptime", "server-watch", "daily-brief"):
            m = json.load(open(os.path.join(REPO, "playbooks", pid, "playbook.json")))
            self.assertEqual(m["panel"], load(pid + ".panel.json"), pid)

    def test_block_negative_cases(self):
        u = uptime()
        cases = {
            "unknown top-level field": bad(u, "html", "<b>x</b>"),
            "wrong version": bad(u, "version", 2),
            "no widgets": bad(u, "widgets", []),
            "unknown widget type": bad(u, "widgets", 0, {"type": "iframe", "title": "x"}),
            "widget field not allowed": bad(u, "widgets", 1, copy.deepcopy(u["widgets"][1]) | {"script": "alert(1)"}),
            "missing title": bad(u, "widgets", 0, {"type": "status", "source": {"summary": {}}}),
            "two source keys": bad(u, "widgets", 0, {"type": "status", "title": "t", "source": {"summary": {}, "state": "state.json"}}),
            "state file outside the folder": bad(u, "widgets", 0, {"type": "stat", "title": "t", "source": {"state": "../x.json"}}),
            "history outside data/": bad(u, "widgets", 0, {"type": "stat", "title": "t", "source": {"history": "/etc/passwd.jsonl"}}),
            "jsonpath filter": bad(u, "widgets", 2, copy.deepcopy(u["widgets"][2]) | {"source": {"state": "state.json", "path": "$..a[?(@.x)]"}}),
            "series from state": bad(u, "widgets", 3, {"type": "series", "title": "t", "source": {"state": "state.json"}}),
            "action runs a shell command": bad(u, "actions", [{"id": "x", "label": "x", "run": "rm -rf /", "confirm": False}]),
            "action chains commands": bad(u, "actions", [{"id": "x", "label": "x", "run": "aipb run uptime; id", "confirm": False}]),
            "action without confirm": bad(u, "actions", [{"id": "x", "label": "x", "run": "aipb run uptime"}]),
            "text too long": bad(u, "widgets", 0, {"type": "status", "title": "t" * 121, "source": {"summary": {}}}),
            "bad setting key": bad(u, "settings", ["lower_case"]),
            "duplicate setting": bad(u, "settings", ["A", "A"]),
            "summary from another file": bad(u, "summary", {"from": "state.json"}),
        }
        for label, block in cases.items():
            self.assertTrue(jsoncheck.validate(block, PANEL), label)

    def test_requires_negative_cases(self):
        ok = {"channels": {"min": 1}, "agent_needed": False}
        self.assertEqual(jsoncheck.validate(ok, REQUIRES), [])
        sec = {"key": "TOKEN", "label": "t"}
        cases = {
            "missing agent_needed": {"channels": {"min": 1}},
            "missing channels": {"agent_needed": False},
            "secrets need an agent": {**ok, "secrets": [sec]},
            "human steps need an agent": {**ok, "human_steps": [{"guide": "x-guide", "summary": "s"}]},
            "unknown channel type": {**ok, "channels": {"min": 1, "types": ["pigeon"]}},
            "channels.min too large": {**ok, "channels": {"min": 9}},
            "unknown field": {**ok, "needs_root": True},
            "bad untrusted kind": {**ok, "untrusted_input": ["dns"]},
            "lowercase secret key": {**ok, "agent_needed": True, "secrets": [{"key": "token", "label": "t"}]},
            "bad guide id": {**ok, "agent_needed": True, "human_steps": [{"guide": "../x", "summary": "s"}]},
            "min_core not a version": {**ok, "min_core": "latest"},
        }
        for label, req in cases.items():
            self.assertTrue(jsoncheck.validate(req, REQUIRES), label)
        self.assertEqual(jsoncheck.validate({**ok, "agent_needed": True, "secrets": [sec]}, REQUIRES), [])

    def test_error_report_points_at_the_intended_widget(self):
        errs = jsoncheck.validate(bad(uptime(), "widgets", 1, copy.deepcopy(uptime()["widgets"][1]) | {"x": 1}), PANEL)
        self.assertEqual(errs, [("widgets[1].x", "is not an allowed field here")])


class Checker(unittest.TestCase):
    """The checker itself, on tiny schemas (keywords the real schemas rely on)."""

    def test_keywords(self):
        s = {"type": "object", "required": ["a"], "additionalProperties": False,
             "properties": {"a": {"type": "integer", "minimum": 1, "maximum": 3},
                            "b": {"enum": ["x", "y"]}, "c": {"const": 1}}}
        self.assertEqual(jsoncheck.validate({"a": 2, "b": "x", "c": 1}, s), [])
        self.assertTrue(jsoncheck.validate({"a": True}, s))          # bool is not an integer
        self.assertTrue(jsoncheck.validate({"a": 4}, s))
        self.assertTrue(jsoncheck.validate({"a": 1, "b": "z"}, s))
        self.assertTrue(jsoncheck.validate({"a": 1, "c": True}, s))  # True is not 1
        self.assertTrue(jsoncheck.validate({"a": 1, "d": 1}, s))
        self.assertTrue(jsoncheck.validate({}, s))

    def test_refs_and_unevaluated(self):
        s = {"$defs": {"base": {"properties": {"t": True}}, "w": {"allOf": [{"$ref": "#/$defs/base"}],
                                                                  "unevaluatedProperties": False,
                                                                  "properties": {"n": {"type": "string"}}}},
             "$ref": "#/$defs/w"}
        self.assertEqual(jsoncheck.validate({"t": 1, "n": "a"}, s), [])
        self.assertEqual(jsoncheck.validate({"t": 1, "z": 1}, s), [("z", "is not an allowed field here")])

    def test_one_of_and_if_then(self):
        s = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
        self.assertEqual(jsoncheck.validate("a", s), [])
        self.assertTrue(jsoncheck.validate(1.5, s))
        s2 = {"if": {"properties": {"k": {"const": 1}}, "required": ["k"]}, "then": {"required": ["m"]}}
        self.assertEqual(jsoncheck.validate({"k": 2}, s2), [])
        self.assertTrue(jsoncheck.validate({"k": 1}, s2))

    def test_strings_arrays(self):
        s = {"type": "array", "uniqueItems": True, "maxItems": 2, "items": {"type": "string", "pattern": "^a", "maxLength": 3}}
        self.assertEqual(jsoncheck.validate(["ab", "ac"], s), [])
        self.assertTrue(jsoncheck.validate(["ab", "ab"], s))
        self.assertTrue(jsoncheck.validate(["a", "a1", "a2"], s))
        self.assertTrue(jsoncheck.validate(["b"], s))
        self.assertTrue(jsoncheck.validate(["abcd"], s))


class Rules(unittest.TestCase):
    """panelcheck: the rules a schema cannot say."""

    def manifest(self, **over):
        real = json.load(open(os.path.join(REPO, "playbooks", "uptime", "playbook.json")))
        m = {"id": "uptime", "core_min": "0.5.0", "questions": real["questions"] + [{"key": "API_TOKEN", "secret": True}],
             "panel": copy.deepcopy(uptime())}
        m.update(over)
        return m

    def errors(self, m):
        return panelcheck.panel_errors(m)[0]

    def test_example_passes_with_its_questions(self):
        m = json.load(open(os.path.join(REPO, "playbooks", "uptime", "playbook.json")))
        self.assertEqual(panelcheck.panel_errors(m), ([], []))

    def test_unknown_widget_type_is_named_without_noise(self):
        m = self.manifest()
        m["panel"]["widgets"][1] = {"type": "html", "title": "x"}
        errs = self.errors(m)
        self.assertEqual(len(errs), 1)
        self.assertIn("widgets[1].type", errs[0])
        self.assertIn("closed", errs[0])

    def test_action_must_run_the_own_playbook(self):
        m = self.manifest()
        m["panel"]["actions"][0]["run"] = "aipb run daily-brief"
        self.assertTrue(any("v1 allows only `aipb run uptime`" in e for e in self.errors(m)))
        m["panel"]["actions"][0]["run"] = "aipb run {playbook}"
        self.assertEqual(self.errors(m), [])

    def test_settings_keys_must_be_questions_and_secret_names_flagged(self):
        m = self.manifest()
        m["panel"]["settings"] = ["TARGETS", "NOPE"]
        self.assertTrue(any("'NOPE' is not a question" in e for e in self.errors(m)))
        m["panel"]["settings"] = ["TARGETS", "API_TOKEN"]            # a secret question is allowed (write-only)
        errs, notes = panelcheck.panel_errors(m)
        self.assertEqual(errs, [])
        self.assertTrue(any("write-only" in n for n in notes))
        m["questions"].append({"key": "ADMIN_PASSWORD"})            # secret by name but not marked secret
        m["panel"]["settings"] = ["ADMIN_PASSWORD"]
        self.assertTrue(any("looks like a secret by name" in e for e in self.errors(m)))

    def test_config_source_refuses_secrets(self):
        m = self.manifest()
        m["panel"]["widgets"].append({"type": "kv", "title": "k", "items": [
            {"label": "t", "source": {"config": ["API_TOKEN"]}, "field": "API_TOKEN"}]})
        errs = self.errors(m)
        self.assertTrue(any("secret question" in e for e in errs))
        self.assertTrue(any("looks like a secret by name" in e for e in errs))   # the field name too
        m = self.manifest()
        m["panel"]["widgets"].append({"type": "kv", "title": "k", "items": [
            {"label": "t", "source": {"config": ["TARGETS"]}, "field": "TARGETS"}]})
        self.assertEqual(self.errors(m), [])
        m["panel"]["widgets"].append({"type": "kv", "title": "k", "items": [{"label": "t", "source": {"config": ["GONE"]}}]})
        self.assertTrue(any("'GONE' is not a question" in e for e in self.errors(m)))

    def test_secret_looking_field_names_are_refused_but_keyword_and_row_key_are_fine(self):
        self.assertTrue(panelcheck.looks_secret("api_key"))
        self.assertTrue(panelcheck.looks_secret("GITHUB_TOKEN"))
        self.assertTrue(panelcheck.looks_secret("authToken"))
        self.assertFalse(panelcheck.looks_secret("KEYWORD"))
        self.assertFalse(panelcheck.looks_secret("_key"))
        self.assertFalse(panelcheck.looks_secret("monkey"))
        m = self.manifest()
        m["panel"]["widgets"][2]["columns"].append({"key": "password", "label": "p"})
        self.assertTrue(any("columns[4].key" in e and "secret by name" in e for e in self.errors(m)))

    def test_key_column_needs_rows_from_an_object(self):
        m = self.manifest()
        m["panel"]["widgets"][2]["source"]["path"] = "$.targets"       # not [*]: no row key
        self.assertTrue(any("`_key`" in e for e in self.errors(m)))
        m["panel"]["widgets"][2]["source"] = {"history": "data/*.jsonl"}
        self.assertTrue(any("`_key`" in e for e in self.errors(m)))

    def test_reads_must_be_declared(self):
        m = self.manifest()
        m["panel"]["widgets"].append({"type": "events", "title": "e", "source": {"events": {"source": "server-watch"}}})
        self.assertTrue(any("add it to the block's `reads`" in e for e in self.errors(m)))
        m["panel"]["reads"] = ["server-watch"]
        self.assertEqual(self.errors(m), [])
        m["panel"]["reads"] = ["uptime"]
        self.assertTrue(any("this playbook" in e for e in self.errors(m)))

    def test_series_needs_x_and_y_and_form_needs_settings(self):
        m = self.manifest()
        m["panel"]["widgets"][3]["source"] = {"history": "data/*.jsonl"}
        self.assertTrue(any("needs `x`" in e for e in self.errors(m)))
        m = self.manifest()
        m["panel"]["settings"] = ["TARGETS"]
        m["panel"]["widgets"][5] = {"type": "form", "title": "f", "keys": ["TIMEOUT_SECONDS"]}
        self.assertTrue(any("not in the block's `settings`" in e for e in self.errors(m)))
        del m["panel"]["settings"]
        self.assertTrue(any("form needs `settings`" in e for e in self.errors(m)))

    def test_size_ceiling_16kb(self):
        m = self.manifest()
        m["panel"]["widgets"] = [{"type": "markdown", "title": "m", "content": "x" * 1900}] * 8
        self.assertLess(panelcheck.block_bytes(m["panel"]), 16 * 1024)
        self.assertEqual(self.errors(m), [])
        m["panel"]["widgets"] = [{"type": "markdown", "title": "m", "content": "x" * 1900}] * 6 + [
            {"type": "markdown", "title": "m", "content": "é" * 1900}] * 2
        self.assertLess(len(json.dumps(m["panel"], ensure_ascii=False, separators=(",", ":"))), 16 * 1024)
        self.assertGreater(panelcheck.block_bytes(m["panel"]), 16 * 1024)   # bytes, not characters
        self.assertTrue(any("16 KB" in e for e in self.errors(m)))

    def test_secret_values_in_text_are_found(self):
        m = self.manifest()
        m["panel"]["widgets"].append({"type": "markdown", "title": "m", "content": "token: abc123def456ghi789"})
        self.assertTrue(any("looks like a secret" in e for e in self.errors(m)))
        m["panel"]["widgets"][-1]["content"] = "Use a ghp_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3 key"
        self.assertTrue(any("looks like a secret" in e for e in self.errors(m)))

    def test_requires_cross_checks(self):
        m = {"id": "x", "core_min": "0.5.0", "questions": [{"key": "PW", "secret": True}, {"key": "PLAIN"}],
             "requires": {"channels": {"min": 1}, "agent_needed": True,
                          "secrets": [{"key": "PW", "label": "pw"}], "min_core": "0.5.0"}}
        self.assertEqual(panelcheck.requires_errors(m), [])
        m["requires"]["min_core"] = "0.4.0"
        self.assertTrue(any("must equal core_min" in e for e in panelcheck.requires_errors(m)))
        del m["requires"]["min_core"]
        m["requires"]["secrets"] = [{"key": "PLAIN", "label": "p"}]
        self.assertTrue(any("must be a question with `secret: true`" in e for e in panelcheck.requires_errors(m)))
        m["requires"]["secrets"] = [{"key": "PLAIN", "label": "p", "store": "mailbox-default"}]
        self.assertEqual(panelcheck.requires_errors(m), [])
        m["requires"]["human_steps"] = [{"guide": "no-such-guide", "summary": "s"}]
        self.assertTrue(any("no guide named" in e for e in panelcheck.requires_errors(m)))

    def test_core_min_must_be_raised(self):
        self.assertIsNone(panelcheck.needs_core({"core_min": "0.5.0", "requires": {}}))
        self.assertIn("0.5.0", panelcheck.needs_core({"core_min": "0.4.0", "panel": {}}))
        self.assertIsNone(panelcheck.needs_core({"core_min": "0.1.0"}))


class LoadManifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aipb-pm-")
        self.m = json.loads(read(os.path.join(HELLO, "playbook.json")))
        self.m["core_min"] = "0.5.0"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def load(self, **extra):
        d = os.path.join(self.tmp, "p")
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(HELLO, d)
        m = dict(self.m, **extra)
        write(os.path.join(d, "playbook.json"), json.dumps(m, indent=2))
        return manager.load_manifest(d)

    def test_without_the_fields_nothing_changes(self):
        m = self.load(core_min="0.1.0")
        self.assertNotIn("requires", m)
        self.assertNotIn("panel", m)

    def test_valid_fields_load(self):
        m = self.load(requires={"channels": {"min": 1}, "agent_needed": False, "untrusted_input": ["web"]},
                      panel={"version": 1, "widgets": [{"type": "status", "title": "S", "source": {"summary": {}}}],
                             "actions": [{"id": "go", "label": "Go", "run": "aipb run hello", "confirm": False}]})
        self.assertEqual(m["requires"]["untrusted_input"], ["web"])

    def test_bad_requires_is_refused_with_a_reason(self):
        with self.assertRaises(AipbError) as cm:
            self.load(requires={"channels": {"min": 1}, "agent_needed": False,
                                "secrets": [{"key": "T", "label": "t", "store": "s"}]})
        self.assertIn("agent_needed", str(cm.exception))

    def test_bad_action_is_refused_at_install(self):
        with self.assertRaises(AipbError) as cm:
            self.load(panel={"version": 1, "widgets": [{"type": "status", "title": "S", "source": {"summary": {}}}],
                             "actions": [{"id": "go", "label": "Go", "run": "aipb run other", "confirm": False}]})
        self.assertIn("aipb run hello", str(cm.exception))

    def test_fields_need_core_min(self):
        with self.assertRaises(AipbError) as cm:
            self.load(core_min="0.4.0", requires={"channels": {"min": 0}, "agent_needed": False})
        self.assertIn("core_min", str(cm.exception))


class Catalog(unittest.TestCase):
    def test_catalog_carries_requires_and_a_panel_summary(self):
        rows = {r["id"]: r for r in json.load(open(os.path.join(REPO, "core", "catalog.json")))["playbooks"]}
        self.assertEqual(rows["uptime"]["requires"], load("requires.uptime.json"))
        self.assertEqual(rows["uptime"]["panel"], {"version": 1, "has_actions": True,
                                                   "widgets": ["events", "form", "series", "stat", "status", "table"]})
        self.assertEqual(rows["reply-drafts"]["requires"]["untrusted_input"], ["mail"])
        self.assertNotIn("panel", rows["inbox-digest"])      # no block yet: the panel uses its generic template
        self.assertNotIn("panel", rows["notes"])
        self.assertNotIn("requires", rows["notes"])
        self.assertTrue(rows["uptime"]["core_min"])
        self.assertNotIn("source", json.dumps(rows["uptime"]["panel"]))   # a summary, never the block itself

    def test_entry_without_fields_stays_small(self):
        row = catalog.entry({"id": "x", "name": "X", "version": "1.0.0", "core_min": "0.1.0", "description": "d"})
        self.assertNotIn("requires", row)
        self.assertNotIn("panel", row)

    def test_every_repo_playbook_passes_the_strict_check(self):
        for d in sorted(glob.glob(os.path.join(REPO, "playbooks", "*"))):
            r = panelcheck.check_dir(d)
            self.assertEqual(r["errors"], [], r["id"])

    def test_mail_playbooks_declare_mail_as_untrusted_input(self):
        for pid in ("inbox-digest", "follow-up", "reply-drafts", "bills-deadlines"):
            m = json.load(open(os.path.join(REPO, "playbooks", pid, "playbook.json")))
            self.assertEqual(panelcheck.untrusted_input(m), ["mail"], pid)
            self.assertTrue(m["requires"]["agent_needed"], pid)
        for pid in ("uptime", "server-watch", "daily-brief", "notes", "diary"):
            m = json.load(open(os.path.join(REPO, "playbooks", pid, "playbook.json")))
            self.assertNotIn("mail", panelcheck.untrusted_input(m), pid)


class PanelCheckCli(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.tmp = tempfile.mkdtemp(prefix="aipb-pc-")

    def tearDown(self):
        self.s.cleanup()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, *args, ok=True):
        r = self.s.aipb("panel", "check", *args, check=False)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def folder(self, block, name="hello"):
        d = os.path.join(self.tmp, name)
        shutil.copytree(HELLO, d)
        m = json.loads(read(os.path.join(HELLO, "playbook.json")))
        m.update(core_min="0.5.0", panel=block)
        write(os.path.join(d, "playbook.json"), json.dumps(m, indent=2))
        return d

    def test_check_one_repo_playbook_works_without_a_root(self):
        self.assertIn("uptime: ok (6 widgets, 1 actions", self.check("uptime"))
        out = self.check("inbox-digest")
        self.assertIn("ok (generic template)", out)
        self.assertIn("note: no panel block", out)

    def test_check_all_and_json(self):
        n = len(glob.glob(os.path.join(REPO, "playbooks", "*", "playbook.json")))
        self.assertIn(f"{n} of {n} ok", self.check())
        data = json.loads(self.check("server-watch", "--json"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["playbooks"][0]["widgets"], 8)

    def test_a_bad_folder_fails_with_exit_code_and_reasons(self):
        d = self.folder({"version": 1, "widgets": [{"type": "status", "title": "S", "source": {"summary": {}}}],
                         "actions": [{"id": "go", "label": "Go", "run": "aipb run uptime", "confirm": False}]})
        out = self.check(d, ok=False)
        self.assertIn("hello: FAILED", out)
        self.assertIn("v1 allows only `aipb run hello`", out)

    def test_a_good_folder_passes(self):
        d = self.folder({"version": 1, "widgets": [{"type": "status", "title": "S", "source": {"summary": {}}}]})
        self.assertIn("hello: ok (1 widgets, 0 actions", self.check(d))

    def test_unknown_id_is_an_error(self):
        self.assertIn("No playbook", self.check("no-such-playbook", ok=False))


class MailSources(unittest.TestCase):
    """The event store asks the manifest, not a list in events.py."""

    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.src = tempfile.mkdtemp(prefix="aipb-mail-")
        self.env = mock.patch.dict(os.environ, dict(self.s.env, AIPB_ROOT=self.s.root, AIPB_TEST="1"), clear=True)
        self.env.start()
        self.L = Layout(self.s.root)

    def tearDown(self):
        self.env.stop()
        self.s.cleanup()
        shutil.rmtree(self.src, ignore_errors=True)

    def install(self, pid, untrusted):
        d = os.path.join(self.src, pid)
        shutil.copytree(HELLO, d)
        m = json.loads(read(os.path.join(HELLO, "playbook.json")))
        m.pop("schedule", None)
        m.update(id=pid, core_min="0.5.0", requires={"channels": {"min": 0}, "agent_needed": False,
                                                      "untrusted_input": untrusted})
        write(os.path.join(d, "playbook.json"), json.dumps(m, indent=2))
        self.s.aipb("install", d, "--answers", self.s.answers())  # raises if the install is refused

    def test_there_is_no_hard_coded_list(self):
        self.assertFalse(hasattr(events, "EMAIL_SOURCES"))
        self.assertFalse(hasattr(events, "EMAIL_SWITCH"))

    def test_installed_manifest_decides(self):
        self.install("my-mails", ["mail"])
        self.install("my-web", ["web"])
        self.assertTrue(events.reads_mail(self.L, "my-mails"))
        self.assertFalse(events.reads_mail(self.L, "my-web"))
        self.assertFalse(events.reads_mail(self.L, "cli"))
        self.assertFalse(events.reads_mail(self.L, "../etc"))
        events.notification("telegram", "ok", "my-mails", "info", "Subject", "BODY", L=self.L)
        events.notification("telegram", "ok", "my-web", "info", "Page", "BODY", L=self.L)
        rows = {r["source"]: r for r in events.query(self.L, kind="notification")}
        self.assertNotIn("body", rows["my-mails"])
        self.assertEqual(rows["my-web"]["body"], "BODY")

    def test_per_playbook_key_follows_design_26_5(self):
        self.assertEqual(events.body_key("inbox-digest"), "LOG_BODIES_INBOX_DIGEST")
        self.assertEqual(events.body_key("my-mails"), "LOG_BODIES_MY_MAILS")
        self.install("my-mails", ["mail"])
        path = os.path.join(self.s.root, "config", "core.env")
        write(path, read(path) + "LOG_BODIES_MY_MAILS=on\n")
        events.notification("telegram", "ok", "my-mails", "info", "Subject", "BODY", L=self.L)
        self.assertEqual(events.query(self.L, source="my-mails", limit=1)[0]["body"], "BODY")
        self.assertEqual(events.settings(self.L)["body_overrides"], {"my-mails": "on"})
        write(path, read(path) + "LOG_NOTIFICATION_BODIES=off\n")   # the global switch still wins
        events.notification("telegram", "ok", "my-mails", "info", "Second", "BODY2", L=self.L)
        self.assertNotIn("body", events.query(self.L, source="my-mails", limit=1)[0])

    def test_removed_playbook_falls_back_to_the_catalog(self):
        self.assertTrue(events.reads_mail(self.L, "inbox-digest"))
        self.assertFalse(events.reads_mail(self.L, "uptime"))


if __name__ == "__main__":
    unittest.main()
