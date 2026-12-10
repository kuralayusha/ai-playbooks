"""Sections C6 (DESIGN.md §24.4): small text blocks a playbook offers for summaries and bundles.

A playbook declares them in playbook.json:

    "digest_sections": [{"id": "yesterday", "title": "Yesterday"}]

and its entry file prints the block when called as `run.py --section <id>` (read-only: no sending, no changes, no
AI; plain text, at most about 3000 characters; empty output means "nothing to say"). Every installed playbook also
has the built-in section `status`: its one-line summary.json (C4). A section is addressed as `<playbook>:<id>`.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import summary
from .layout import Layout
from .util import AipbError, read_json

TIMEOUT = 60
OUT_MAX = 6000


def declared(L: Layout, pid: str) -> list:
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    out = []
    for s in m.get("digest_sections", []):
        out.append({"ref": f"{pid}:{s['id']}", "playbook": pid, "id": s["id"], "title": s.get("title") or s["id"],
                    "builtin": False})
    return out


def catalog(L: Layout) -> list:
    """Every section the user can put in a bundle, in a stable order."""
    reg = (read_json(L.registry, None) or {}).get("playbooks", {})
    out = []
    for pid in sorted(reg):
        m = read_json(L.pb(pid, "code", "playbook.json")) or {}
        out.append({"ref": f"{pid}:status", "playbook": pid, "id": "status", "builtin": True,
                    "title": f"{reg[pid].get('name') or pid} (status line)"})
        out += declared(L, pid)
    return out


def check_exists(L: Layout, ref: str) -> dict:
    for s in catalog(L):
        if s["ref"] == ref:
            return s
    have = ", ".join(s["ref"] for s in catalog(L)) or "none"
    raise AipbError(f"There is no section {ref}.", f"Sections you can use: {have}. (`aipb sections list`)")


def render(L: Layout, ref: str) -> dict:
    """{"status": "ok"|"empty"|"error", "title", "text"}. Never raises: a broken section is reported, not fatal."""
    try:
        s = check_exists(L, ref)
    except AipbError as e:
        return {"status": "error", "title": ref, "text": e.message}
    title = s["title"]
    if s["builtin"]:
        sm = summary.read(L.pb(s["playbook"]))
        if not sm or not sm["line"]:
            return {"status": "empty", "title": title, "text": ""}
        return {"status": "ok", "title": title, "text": f"[{sm['status']}] {sm['line']}" + (" (stale)" if sm["stale"] else "")}
    from . import manager  # late: manager imports this module's siblings
    m = read_json(L.pb(s["playbook"], "code", "playbook.json")) or {}
    entry = L.pb(s["playbook"], "code", m.get("entry", "run.py"))
    try:
        r = subprocess.run([sys.executable, entry, "--section", s["id"]], env=manager.playbook_env(L, s["playbook"], m),
                           cwd=L.pb(s["playbook"]), capture_output=True, text=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"status": "error", "title": title, "text": f"no answer within {TIMEOUT} seconds"}
    except OSError as e:
        return {"status": "error", "title": title, "text": e.__class__.__name__}
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines()
        return {"status": "error", "title": title, "text": (why[-1] if why else f"exit code {r.returncode}")[:160]}
    text = r.stdout.strip()[:OUT_MAX]
    return {"status": "ok" if text else "empty", "title": title, "text": text}


def lines(L: Layout) -> list:
    rows = catalog(L)
    return [f"{r['ref']:<28} {r['title']}" for r in rows] or ["No sections: no playbook is installed."]
