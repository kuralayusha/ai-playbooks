#!/usr/bin/env python3
"""Build a release tarball and its checksum file. Standard library only.

    python3 scripts/release.py 0.1.0        (or v0.1.0)

Writes dist/ai-playbooks-v0.1.0.tar.gz (a `git archive` of HEAD under the prefix ai-playbooks-v0.1.0/,
without tests/, panel/tests/, .github/ and scripts/), dist/panel-v0.1.0.tar.gz (only the optional web panel, under
panel-v0.1.0/panel/, for `aipb panel install --from`) and dist/SHA256SUMS for both (`sha256sum -c` format).

The output is deterministic for a given commit: git archive stamps every file with the commit time,
and the gzip header carries no name and no timestamp. Users verify the checksum; see core/INSTALL.md.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import re
import subprocess
import sys

EXCLUDE = ("tests", ".github", "scripts", "panel/tests")
VERSION_RE = re.compile(r"^v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)$")


class ReleaseError(Exception):
    pass


def git(repo: str, *args: str) -> bytes:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True)
    if r.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def build(version: str, repo: str, out: str) -> tuple:
    m = VERSION_RE.match(version.strip())
    if not m:
        raise ReleaseError(f"'{version}' is not a version like 0.1.0 or v0.1.0.")
    version = m.group(1)
    tag = f"v{version}"

    in_head = git(repo, "show", "HEAD:core/VERSION").decode().strip()
    if in_head != version:
        raise ReleaseError(f"core/VERSION at HEAD is {in_head}, not {version}. Bump it and commit first.")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    # If the tag already exists (CI builds from a pushed tag), it must point at what we are packing.
    tagged = subprocess.run(["git", "-C", repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}"],
                            capture_output=True, text=True)
    if tagged.returncode == 0 and tagged.stdout.strip() != head:
        raise ReleaseError(f"Tag {tag} points at {tagged.stdout.strip()[:12]}, but HEAD is {head[:12]}.")

    excludes = [f":(exclude){d}" for d in EXCLUDE]
    parts = [(f"ai-playbooks-{tag}", ["."] + excludes)]
    if git(repo, "ls-tree", "--name-only", head, "panel/server/main.py").strip():
        parts.append((f"panel-{tag}", ["panel", ":(exclude)panel/tests"]))

    os.makedirs(out, exist_ok=True)
    lines, tarball = [], ""
    for stem, pathspec in parts:
        tar = git(repo, "-c", "core.quotepath=off", "archive", "--format=tar", f"--prefix={stem}/", head, "--", *pathspec)
        buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz:
            gz.write(tar)
        data = buf.getvalue()
        name = f"{stem}.tar.gz"
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
        tarball = tarball or os.path.join(out, name)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    sums = os.path.join(out, "SHA256SUMS")
    with open(sums, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    return tarball, sums


def main(argv=None) -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description="Build the release tarballs and dist/SHA256SUMS.")
    ap.add_argument("version", help="e.g. 0.1.0 or v0.1.0; must match core/VERSION at HEAD")
    ap.add_argument("--repo", default=here, help="repository to pack (default: this one)")
    ap.add_argument("--out", help="output folder (default: <repo>/dist)")
    a = ap.parse_args(argv)
    try:
        tarball, sums = build(a.version, a.repo, a.out or os.path.join(a.repo, "dist"))
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(tarball)
    print(sums)
    return 0


if __name__ == "__main__":
    sys.exit(main())
