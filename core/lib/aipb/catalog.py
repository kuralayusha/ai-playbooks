"""What can the assistant do? `aipb catalog`. See DESIGN.md §20.

Source of truth: each playbooks/<id>/playbook.json. The release ships a generated copy, core/catalog.json
(scripts/build_catalog.py; a test fails when it is stale), because an installed core has no playbooks/ folder
of its own. When core runs from a repository or release folder, the live manifests are read instead.

The panel also uses it (DESIGN.md §26.9): the questions of each playbook (so an install form or prompt can be drawn
without the playbook's files), `source_dir` (where those files are, if they are on this server at all) and
`update_available` (a newer version in this catalog than the installed one; nothing is ever fetched or updated).
"""
from __future__ import annotations

import glob
import os

from . import layout, panelcheck
from .util import AipbError, check_id, is_within, parse_version, read_json

CATALOG_FILE = os.path.join(layout.SOURCE_CORE, "catalog.json")
PLATFORMS = {"linux", "macos"}
REPO_PLAYBOOKS = os.path.join(os.path.dirname(layout.SOURCE_CORE), "playbooks")


QUESTION_KEYS = ("key", "prompt", "default", "required", "choices", "secret")


def _question(q: dict) -> dict:
    """One manifest question for the catalog. A secret question never carries a default value."""
    out = {k: q[k] for k in QUESTION_KEYS if k in q}
    if out.get("secret"):
        out.pop("default", None)
    return out


def entry(m: dict) -> dict:
    """The public, catalog-sized view of one manifest. Missing optional fields stay empty."""
    row = {"id": m["id"], "name": m.get("name", m["id"]), "version": m.get("version", ""),
           "summary": m.get("summary") or m.get("description", ""), "category": m.get("category") or "other",
           "pitch": m.get("pitch", ""), "customize": list(m.get("customize") or []),
           "platforms": list(m.get("platforms") or []), "core_min": m.get("core_min", ""),
           "questions": [_question(q) for q in m.get("questions") or [] if isinstance(q, dict) and q.get("key")],
           "delivery": (m.get("delivery") or {}).get("kind", ""),
           "history_default": (m.get("data") or {}).get("history_default", "none")}
    if isinstance(m.get("requires"), dict):   # structured requirements, copied as written (DESIGN.md §26.7)
        row["requires"] = m["requires"]
    if panelcheck.summary_for_catalog(m):     # widget types and whether there are actions; never the block itself
        row["panel"] = panelcheck.summary_for_catalog(m)
    return row


def from_playbooks_dir(pdir: str) -> list:
    rows = []
    for p in glob.glob(os.path.join(pdir, "*", "playbook.json")):
        m = read_json(p)
        if isinstance(m, dict) and m.get("id"):
            rows.append(entry(m))
    return sorted(rows, key=lambda r: r["id"])


def generated() -> dict:
    """What core/catalog.json must contain, built from this repository's playbooks/ folder."""
    return {"schema": 1, "playbooks": from_playbooks_dir(REPO_PLAYBOOKS)}


def available() -> list:
    return from_playbooks_dir(REPO_PLAYBOOKS) or (read_json(CATALOG_FILE) or {}).get("playbooks", [])


def source_dir(pid: str) -> str | None:
    """The folder `manager.install` can copy playbook `pid` from, or None when its files are not on this server.

    Only the `playbooks/` folder next to a core that runs from a repository or an unpacked release counts. An installed
    core has none: `<root>/playbooks` holds *installed* playbooks (data, settings), never sources. Nothing is
    downloaded here, and no path ever comes from the caller: only a catalog id."""
    try:
        check_id(pid)
    except AipbError:
        return None
    if os.path.isfile(os.path.join(os.path.dirname(layout.SOURCE_CORE), layout.MARKER)):
        return None
    d = os.path.join(REPO_PLAYBOOKS, pid)
    m = read_json(os.path.join(d, "playbook.json"))
    if not isinstance(m, dict) or m.get("id") != pid or not is_within(d, REPO_PLAYBOOKS):
        return None
    return d


def find(pid: str) -> dict | None:
    return next((r for r in available() if r["id"] == pid), None)


def newer(offered: str, have: str) -> bool:
    """Is `offered` a higher version than `have`? Unreadable or missing versions are never "newer"."""
    try:
        return bool(offered and have) and parse_version(offered) > parse_version(have)
    except AipbError:
        return False


def installed() -> dict:
    root = layout.find_root()
    reg = read_json(os.path.join(root, "registry.json")) if root else None
    return {k: v.get("version", "") for k, v in (reg or {}).get("playbooks", {}).items()}


def rows() -> list:
    have = installed()
    out = [dict(r, installed=r["id"] in have, installed_version=have.get(r["id"], ""),
                update_available=newer(r["version"], have.get(r["id"], ""))) for r in available()]
    known = {r["id"] for r in out}
    out += [{"id": k, "name": k, "version": "", "summary": "(installed from a folder, not in this catalog)",
             "category": "other", "pitch": "", "customize": [], "platforms": [], "installed": True, "installed_version": v,
             "update_available": False}
            for k, v in sorted(have.items()) if k not in known]
    return out


def render(items: list) -> list:
    lines = []
    for r in items:
        state = f"installed {r['installed_version']}" if r["installed"] else "not installed"
        if r["installed"] and newer(r["version"], r["installed_version"]):
            state += f", {r['version']} available"
        lines.append(f"{r['id']}  [{state}]  {r['name']}")
        lines.append(f"  {r['summary']}")
        if r["pitch"]:
            lines.append(f"  What it really is: {r['pitch']}")
        if r["customize"]:
            lines.append("  Examples of what you can ask for:")
            lines += [f"    - {c}" for c in r["customize"][:3]]
        lines.append("")
    return lines[:-1] if lines else ["No playbooks found."]


def check_manifest(m: dict, fail) -> None:
    """Type checks for the optional catalog fields; `fail(msg)` raises."""
    for k in ("summary", "category"):
        if k in m and not isinstance(m[k], str):
            fail(f"{k} must be a string.")
    if "pitch" in m and (not isinstance(m["pitch"], str) or len(m["pitch"]) > 400):
        fail("pitch must be a string of at most 400 characters.")
    c = m.get("customize")
    if "customize" in m and (not isinstance(c, list) or len(c) > 8
                             or any(not isinstance(x, str) or not x.strip() or len(x) > 160 for x in c)):
        fail("customize must be a list of at most 8 non-empty strings, each at most 160 characters.")
    pl = m.get("platforms")
    if "platforms" in m and (not isinstance(pl, list) or any(x not in PLATFORMS for x in pl)):
        fail(f"platforms must be a list with values from {sorted(PLATFORMS)} (leave it out for 'works everywhere').")


def unsupported_on(platform_id: str) -> list:
    """Ids of playbooks that declare `platforms` and do not list this one (e.g. "macos")."""
    return [r["id"] for r in available() if r.get("platforms") and platform_id not in r["platforms"]]
