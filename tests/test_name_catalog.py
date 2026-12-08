"""`aipb name` (assistant name, skill trigger) and `aipb catalog` (what can it do), plus manifest checks."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_core import HELLO, REPO, Sandbox, read, write

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
from aipb import catalog, manager  # noqa: E402
from aipb.util import AipbError  # noqa: E402


def front(path):
    return read(path).split("---")[1]


class NameTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.s.aipb("init", "--scope", "user")
        self.skill = os.path.join(self.s.root, "core", "skill", "SKILL.md")
        self.generic = read(self.skill)

    def tearDown(self):
        self.s.cleanup()

    def desc(self):
        return [l for l in front(self.skill).split("\n") if l.startswith("description:")][0]

    def test_show_set_and_skill_description(self):
        self.assertIn("no name set", self.s.aipb("name").stdout)
        r = self.s.aipb("name", "set", "Kurley")
        self.assertIn("Kurley", r.stdout)
        self.assertEqual(self.s.aipb("name", "show").stdout.strip(), "Kurley")
        self.assertIn("ASSISTANT_NAME=Kurley", read(os.path.join(self.s.root, "config", "core.env")))
        self.assertIn('"Kurley"', self.desc())
        self.assertIn("Use when the user asks about their playbooks", self.desc())  # generic text kept
        self.assertNotIn(": ", self.desc()[len("description: "):])  # still valid as a plain YAML scalar
        self.s.aipb("name", "set", "Ayşe Nur-2")  # renaming replaces, never stacks
        self.assertIn('"Ayşe Nur-2"', self.desc())
        self.assertNotIn("Kurley", self.desc())
        self.assertEqual(self.desc().count("Also use when"), 1)
        self.assertEqual(read(self.skill).count("\n"), self.generic.count("\n"))

    def test_clear_restores_the_generic_skill(self):
        self.s.aipb("name", "set", "Aipb")
        self.s.aipb("name", "clear")
        self.assertEqual(read(self.skill), self.generic)
        self.assertNotIn("ASSISTANT_NAME", read(os.path.join(self.s.root, "config", "core.env")))

    def test_validation(self):
        for bad in ("", "   ", "x" * 31, 'Ku"rley', "a/b", "a=b", "-", "Kur\nley", "Kur_ley", "<b>"):
            r = self.s.aipb("name", "set", bad, check=False)
            self.assertNotEqual(r.returncode, 0, repr(bad))
            self.assertEqual(self.desc().count("Also use when"), 0)
        for good in ("A", "x" * 30, "Kurley", "Çağrı", "Müller Bot", "小助手", "R2-D2"):
            self.s.aipb("name", "set", good)
            self.assertEqual(self.s.aipb("name").stdout.strip(), good)

    def test_journaled_and_uninstall_is_clean(self):
        self.s.aipb("name", "set", "Kurley")
        journal = read(os.path.join(self.s.root, "journal", "core.jsonl"))
        self.assertIn("skill_name", journal)
        self.s.aipb("uninstall", "--all", "--data", "delete")
        self.s.aipb("doctor", "--verify-clean")
        self.assertFalse(os.path.exists(self.s.root))

    def test_update_core_keeps_the_name(self):
        self.s.aipb("name", "set", "Kurley")
        tmp = tempfile.mkdtemp(prefix="aipb-core2-")
        try:
            core2 = os.path.join(tmp, "core")
            shutil.copytree(os.path.join(REPO, "core"), core2)
            major, minor, patch = (int(x) for x in read(os.path.join(REPO, "core", "VERSION")).strip().split("."))
            write(os.path.join(core2, "VERSION"), f"{major}.{minor + 1}.{patch}\n")
            self.s.aipb("update-core", core2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(self.s.aipb("name").stdout.strip(), "Kurley")
        self.assertIn('"Kurley"', self.desc())
        self.assertEqual(self.desc().count("Also use when"), 1)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()

    def tearDown(self):
        self.s.cleanup()

    def test_catalog_lists_playbooks_installed_or_not(self):
        self.s.aipb("init", "--scope", "user")
        before = json.loads(self.s.aipb("catalog", "--json").stdout)
        self.assertEqual({r["id"] for r in before},
                         {os.path.basename(p) for p in os.listdir(os.path.join(REPO, "playbooks"))})
        self.assertFalse(any(r["installed"] for r in before))
        for k in ("id", "name", "summary", "category", "pitch", "customize", "version"):
            self.assertIn(k, before[0])
        pb = sorted(r["id"] for r in before)[0]
        self.s.aipb("install", HELLO, "--answers", self.s.answers(GREETING="hi", TOKEN="x"))
        rows = {r["id"]: r for r in json.loads(self.s.aipb("catalog", "--json").stdout)}
        self.assertTrue(rows["hello"]["installed"])  # installed from a folder: still listed
        self.assertTrue(rows["hello"]["installed_version"])
        self.assertFalse(rows[pb]["installed"])
        text = self.s.aipb("catalog").stdout
        self.assertIn("not installed", text)
        self.assertIn("installed 0.", text)

    def test_catalog_works_before_init_and_shows_pitch_and_examples(self):
        text = self.s.aipb("catalog").stdout
        self.assertIn("not installed", text)
        rows = [catalog.entry({"id": "demo", "name": "Demo", "version": "1.0.0", "description": "d",
                               "pitch": "Just a message.", "customize": ["a", "b", "c", "d"]})]
        out = "\n".join(catalog.render([dict(rows[0], installed=False, installed_version="")]))
        self.assertIn("What it really is: Just a message.", out)
        self.assertIn("- c", out)
        self.assertNotIn("- d", out)  # at most three examples in the list view

    def test_entry_tolerates_missing_optional_fields(self):
        e = catalog.entry({"id": "x", "name": "X", "version": "1.0.0", "description": "desc"})
        self.assertEqual((e["summary"], e["pitch"], e["customize"], e["category"]), ("desc", "", [], "other"))

    def test_catalog_json_is_not_stale(self):
        r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "build_catalog.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class ManifestFieldTests(unittest.TestCase):
    def load(self, **extra):
        d = tempfile.mkdtemp(prefix="aipb-man-")
        try:
            shutil.copytree(HELLO, os.path.join(d, "p"))
            p = os.path.join(d, "p")
            m = json.loads(read(os.path.join(p, "playbook.json")))
            m.update(extra)
            write(os.path.join(p, "playbook.json"), json.dumps(m))
            return manager.load_manifest(p)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_valid_and_absent(self):
        self.load()
        m = self.load(pitch="x" * 400, customize=["a" * 160] * 8, summary="s", category="monitoring")
        self.assertEqual(len(m["customize"]), 8)

    def test_invalid(self):
        for bad in ({"pitch": "x" * 401}, {"pitch": 5}, {"customize": "nope"}, {"customize": ["a"] * 9},
                    {"customize": ["a" * 161]}, {"customize": [1]}, {"customize": [""]}, {"summary": 3},
                    {"category": []}):
            with self.assertRaises(AipbError, msg=str(bad)):
                self.load(**bad)

    def test_shipped_playbooks_pass(self):
        for name in os.listdir(os.path.join(REPO, "playbooks")):
            manager.load_manifest(os.path.join(REPO, "playbooks", name))


if __name__ == "__main__":
    unittest.main()
