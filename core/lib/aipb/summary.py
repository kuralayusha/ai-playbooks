"""Shared status (DESIGN.md §19): one line per playbook in <playbook dir>/summary.json.

    from aipb import summary
    summary.write("ok", "3 sites up, slowest 420 ms")

`aipb status` shows the line; `status --json` returns it as row["summary"].
"""
from __future__ import annotations

import datetime
import json
import os

from .quiet import now_utc
from .util import AipbError, atomic_write

STATUSES = ("ok", "warn", "problem", "unknown")
LINE_MAX = 120
STALE_DAYS = 3
FILE = "summary.json"


def _one_line(text: str) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= LINE_MAX else line[:LINE_MAX - 1].rstrip() + "…"


def write(status: str, line: str, playbook_dir: str | None = None) -> dict:
    """Atomically write summary.json into AIPB_PLAYBOOK_DIR (or playbook_dir). Returns what was written."""
    if status not in STATUSES:
        raise AipbError(f"Unknown status {status!r}.", f"Use one of: {', '.join(STATUSES)}.")
    d = playbook_dir or os.environ.get("AIPB_PLAYBOOK_DIR")
    if not d:
        raise AipbError("No playbook folder: AIPB_PLAYBOOK_DIR is not set.", "Run it through `aipb run <id>`.")
    rec = {"status": status, "line": _one_line(line), "updated": now_utc().replace(microsecond=0).isoformat()}
    atomic_write(os.path.join(d, FILE), json.dumps(rec, indent=2, sort_keys=True) + "\n")
    return rec


def read(playbook_dir: str) -> dict | None:
    """{"status","line","updated","stale"} or None when missing/unreadable. Bad fields are normalised."""
    try:
        with open(os.path.join(playbook_dir, FILE), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    status = raw.get("status") if raw.get("status") in STATUSES else "unknown"
    updated = str(raw.get("updated") or "")
    try:
        when = datetime.datetime.fromisoformat(updated.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        stale = now_utc() - when > datetime.timedelta(days=STALE_DAYS)
    except ValueError:
        stale = True
    return {"status": status, "line": _one_line(raw.get("line") or ""), "updated": updated, "stale": stale}
