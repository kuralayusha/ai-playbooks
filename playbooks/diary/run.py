"""Diary: the cron job (every 10 minutes) and the text blocks other messages can include.

`run.py`              close days that are over, retry entries other skills could not write, apply retention,
                      write the one-line status. No sending, no AI. Autonomy 0.
`run.py --section X`  print a read-only text block for a bundle (DESIGN.md §24.4): `yesterday` or `today`.

Standard library only. Runs through `aipb run diary` (core puts aipb on the path).
"""
from __future__ import annotations

import os
import sys

try:
    from aipb import summary, timeline
    from aipb.util import AipbError
except ImportError:  # run outside aipb
    summary = timeline = AipbError = None


def section(name: str) -> int:
    L = timeline._layout()
    S = timeline.settings(L)
    t = timeline.now_local(L)
    today = timeline.day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])
    if name == "today":
        print(timeline.report(today) if timeline.active(L, today) else "")
        return 0
    if name == "yesterday":
        import datetime as dt
        day = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
        print(f"{day}\n{timeline.report(day)}" if timeline.active(L, day) else "")
        return 0
    print(f"unknown section {name!r}", file=sys.stderr)
    return 2


def main(argv: list) -> int:
    if timeline is None:
        print("error: this playbook must be run through `aipb run diary`.")
        return 1
    if argv[:1] == ["--section"] and len(argv) == 2:
        try:
            return section(argv[1])
        except AipbError as e:
            print(e.message, file=sys.stderr)
            return 1
    try:
        closed = timeline.auto_close()
        box = timeline.flush_outbox()
        gone = timeline.apply_retention()
        st = timeline.stats()
    except AipbError as e:
        print(f"error: {e.message}")
        summary.write("problem", "cannot read the day log")
        return 1
    if closed:
        print(f"note: closed {', '.join(closed)}")
    if gone:
        print(f"note: retention removed {', '.join(gone)}")
    if box["left"]:
        print(f"note: {box['left']} queued entr{'y' if box['left'] == 1 else 'ies'} could not be written yet")
    line = f"{st['entries_today']} entr{'y' if st['entries_today'] == 1 else 'ies'} today, {st['entries_total']} in total"
    if st["outbox"]:
        line += f", {st['outbox']} waiting to be written"
    summary.write("warn" if st["outbox"] else "ok", line)
    return 2 if box["left"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
