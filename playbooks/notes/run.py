"""Notes: nothing runs on a schedule. This file only serves the text block `recent` for bundles:

`run.py --section recent`  the notes taken in the last 24 hours (first line each, up to 10). Read-only.
"""
from __future__ import annotations

import datetime as dt
import sys

try:
    from aipb import notes, timeline
    from aipb.util import AipbError
except ImportError:  # run outside aipb
    notes = timeline = AipbError = None


def main(argv: list) -> int:
    if notes is None:
        print("error: this playbook is used through `aipb notes ...`.")
        return 1
    if argv[:2] != ["--section", "recent"]:
        print("Notes has no schedule; use `aipb notes ...` in a session.")
        return 0
    try:
        L = timeline._layout()
        since = (timeline.now_local(L) - dt.timedelta(hours=24)).isoformat()
        rows = [r for r in notes.list_notes(limit=10 ** 6) if r["created"] >= since]
    except AipbError as e:
        print(e.message, file=sys.stderr)
        return 1
    for r in rows[:10]:
        print(f"- {notes.line(r)}")
    if len(rows) > 10:
        print(f"... and {len(rows) - 10} more")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
