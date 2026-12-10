"""Release packaging (scripts/release.py) and installing core from the packaged tarball.

The tests pack a throwaway git repository made from the current working tree, so uncommitted changes
are tested too and the real repository's HEAD and tags are never touched. They need `git`.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

from test_core import REPO, Sandbox

GIT = shutil.which("git")
IGNORE = shutil.ignore_patterns(".git", "dist", "__pycache__", "*.pyc", ".claude")


def _run(*args, cwd=None, env=None):
    return subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def _version():
    with open(os.path.join(REPO, "core", "VERSION")) as f:
        return f.read().strip()


@unittest.skipUnless(GIT, "git is not installed")
class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="aipb-release-")
        cls.repo = os.path.join(cls.tmp, "repo")
        shutil.copytree(REPO, cls.repo, ignore=IGNORE, symlinks=True)
        g = [GIT, "-C", cls.repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "snapshot"]):
            r = _run(*g, *args)
            assert r.returncode == 0, r.stderr
        cls.version = _version()
        cls.tag = f"v{cls.version}"
        cls.out = os.path.join(cls.tmp, "dist")
        r = cls.release(cls.version)
        assert r.returncode == 0, r.stderr
        cls.tarball = os.path.join(cls.out, f"ai-playbooks-{cls.tag}.tar.gz")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def release(cls, version, out=None):
        return _run(sys.executable, os.path.join(cls.repo, "scripts", "release.py"), version,
                    "--out", out or cls.out)

    # --- packaging ---------------------------------------------------------------------------

    def test_tarball_contents(self):
        with tarfile.open(self.tarball) as t:
            names = t.getnames()
            prefix = f"ai-playbooks-{self.tag}/"
            self.assertTrue(all(n.startswith(prefix) or n == prefix.rstrip("/") for n in names))
            rel = {n[len(prefix):] for n in names}
            self.assertIn("core/bin/aipb", rel)
            self.assertIn("core/VERSION", rel)
            self.assertIn("core/INSTALL.md", rel)
            for excluded in ("tests", ".github", "scripts"):
                self.assertFalse([n for n in rel if n == excluded or n.startswith(excluded + "/")], excluded)
            self.assertTrue(t.getmember(prefix + "core/bin/aipb").mode & 0o100, "aipb must stay executable")

    def test_checksum_file_matches(self):
        with open(os.path.join(self.out, "SHA256SUMS")) as f:
            lines = f.read().splitlines()
        self.assertEqual([l.split("  ")[1] for l in lines], [os.path.basename(self.tarball)])
        for line in lines:
            digest, name = line.split("  ")
            with open(os.path.join(self.out, name), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest, name)

    def test_build_is_deterministic(self):
        again = os.path.join(self.tmp, "dist-again")
        r = self.release(self.tag, out=again)  # "v" prefix is accepted too
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.tarball, "rb") as a, open(os.path.join(again, os.path.basename(self.tarball)), "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_version_mismatch_fails(self):
        out = os.path.join(self.tmp, "dist-bad")
        r = self.release("99.0.0", out=out)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("core/VERSION", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(out, "SHA256SUMS")))
        self.assertNotEqual(self.release("latest", out=out).returncode, 0)

    # --- installing from the released copy -----------------------------------------------------

    def test_install_from_extracted_release(self):
        s = Sandbox()
        extract = tempfile.mkdtemp(prefix="aipb-extract-")
        try:
            before = s.snapshot()
            with tarfile.open(self.tarball) as t:
                if hasattr(tarfile, "data_filter"):
                    t.extractall(extract, filter="data")
                else:
                    t.extractall(extract)
            rel = os.path.join(extract, f"ai-playbooks-{self.tag}")
            released_aipb = os.path.join(rel, "core", "bin", "aipb")

            def aipb(binary, *args):
                r = subprocess.run([sys.executable, binary, *args], env=s.env, capture_output=True,
                                   text=True, timeout=60)
                self.assertEqual(r.returncode, 0, f"aipb {' '.join(args)}\n{r.stdout}\n{r.stderr}")
                return r

            facts = json.loads(aipb(released_aipb, "preflight", "--json").stdout)["facts"]
            self.assertNotIn("installed_core", facts)
            aipb(released_aipb, "init", "--scope", "user")
            installed_aipb = os.path.join(s.root, "core", "bin", "aipb")
            with open(os.path.join(s.root, "core", "VERSION")) as f:
                self.assertEqual(f.read().strip(), self.version)
            self.assertEqual(os.readlink(os.path.join(s.bindir, "aipb")), installed_aipb)

            # The install must not depend on the downloaded copy: core/INSTALL.md deletes it at the end.
            shutil.rmtree(extract)
            facts = json.loads(aipb(installed_aipb, "preflight", "--json").stdout)["facts"]
            self.assertEqual(facts["installed_core"], self.version)
            aipb(installed_aipb, "doctor")
            aipb(installed_aipb, "uninstall", "--all", "--data", "delete")
            after = s.snapshot()
            self.assertEqual(after, before)
        finally:
            shutil.rmtree(extract, ignore_errors=True)
            s.cleanup()


if __name__ == "__main__":
    unittest.main()
