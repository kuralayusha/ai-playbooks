"""Repository rules from CONTRIBUTING.md that can be checked mechanically."""
import glob
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "core", "lib"))

from aipb import manager  # noqa: E402


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def _lines(p):
    with open(p, encoding="utf-8") as f:
        return sum(1 for _ in f)


class RepoRules(unittest.TestCase):
    def test_skill_files_are_small(self):
        for p in glob.glob(os.path.join(REPO, "**", "SKILL.md"), recursive=True):
            self.assertLessEqual(_lines(p), 150, p)

    def test_install_files_are_small(self):
        for p in glob.glob(os.path.join(REPO, "**", "INSTALL.md"), recursive=True):
            self.assertLessEqual(_lines(p), 200, p)

    def test_skill_frontmatter(self):
        for p in glob.glob(os.path.join(REPO, "**", "SKILL.md"), recursive=True):
            head = _read(p).split("---")
            self.assertGreaterEqual(len(head), 3, f"{p}: missing frontmatter")
            self.assertIn("name:", head[1], p)
            self.assertIn("description:", head[1], p)

    def test_install_entry_and_welcome_exist(self):
        root = _read(os.path.join(REPO, "INSTALL.md"))
        self.assertIn("releases/latest", root)
        self.assertIn("core/INSTALL.md", root)
        welcome = _read(os.path.join(REPO, "core", "guides", "welcome.md"))
        for needle in ("Yusha Kuralay", "https://github.com/kuralayusha/ai-playbooks",
                       "aipb uninstall --all --data archive", "can make mistakes", "<Name>, check for updates",
                       "Update AI Playbooks from https://github.com/kuralayusha/ai-playbooks"):
            self.assertIn(needle, welcome)
        core = _read(os.path.join(REPO, "core", "INSTALL.md"))
        self.assertLess(core.index("aipb name"), core.index("## 4. Check the server"))
        self.assertIn("aipb catalog", _read(os.path.join(REPO, "core", "skill", "references", "help.md")))
        self.assertIn("revoking", _read(os.path.join(REPO, "core", "skill", "SKILL.md")))

    def test_playbook_manifests_are_valid(self):
        for p in glob.glob(os.path.join(REPO, "playbooks", "*", "playbook.json")):
            m = manager.load_manifest(os.path.dirname(p))
            self.assertEqual(m["data"]["history_default"], "none", p)

    def test_no_third_party_imports_in_core(self):
        allowed = set(sys.stdlib_module_names) | {"aipb"} if hasattr(sys, "stdlib_module_names") else None
        if allowed is None:
            self.skipTest("needs Python 3.10+ to list stdlib modules")
        import ast
        for p in glob.glob(os.path.join(REPO, "core", "**", "*.py"), recursive=True):
            tree = ast.parse(_read(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module]
                else:
                    continue
                for n in names:
                    self.assertIn(n.split(".")[0], allowed, f"{p}: {n}")


if __name__ == "__main__":
    unittest.main()
