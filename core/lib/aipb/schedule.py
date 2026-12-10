"""Scheduling backend. Playbooks never touch crontab directly; see DESIGN.md §4 and §13.

Every line we own ends with '# ai-playbook:<marker>', so we can always find and remove it.
"""
from __future__ import annotations

import os
import shutil
import subprocess

from .util import AipbError

TAG = "# ai-playbook:"


class Cron:
    name = "cron"

    def __init__(self):
        self.bin = os.environ.get("AIPB_CRONTAB") or shutil.which("crontab")
        if not self.bin:
            raise AipbError("crontab command not found.",
                            "Install cron (Debian/Ubuntu: apt-get install cron; RHEL: dnf install cronie).")

    def _read(self) -> list:
        r = subprocess.run([self.bin, "-l"], capture_output=True, text=True)
        if r.returncode != 0:
            if "no crontab" in (r.stderr + r.stdout).lower():
                return []
            raise AipbError(f"Could not read crontab: {r.stderr.strip()}")
        return r.stdout.splitlines()

    def _write(self, lines: list) -> None:
        if not any(l.strip() for l in lines):
            # Nothing left (not even comments): remove the crontab entirely, as it was before us.
            r = subprocess.run([self.bin, "-r"], capture_output=True, text=True)
            if r.returncode != 0 and "no crontab" not in (r.stderr + r.stdout).lower():
                raise AipbError(f"Could not clear crontab: {r.stderr.strip()}")
            return
        r = subprocess.run([self.bin, "-"], input="\n".join(lines) + "\n", capture_output=True, text=True)
        if r.returncode != 0:
            raise AipbError(f"Could not write crontab: {r.stderr.strip()}")

    @staticmethod
    def _owns(line: str, marker: str) -> bool:
        return line.rstrip().endswith(TAG + marker)

    def add(self, marker: str, spec: str, command: str) -> None:
        if "%" in command or "\n" in command:
            raise AipbError("Cron command may not contain '%' or line breaks.")
        if len(spec.split()) != 5 and spec != "@reboot":
            raise AipbError(f"Invalid cron schedule: {spec!r}")
        lines = [l for l in self._read() if not self._owns(l, marker)]
        lines.append(f"{spec} {command} {TAG}{marker}")
        self._write(lines)

    def remove(self, marker: str) -> bool:
        lines = self._read()
        kept = [l for l in lines if not self._owns(l, marker)]
        if len(kept) == len(lines):
            return False
        self._write(kept)
        return True

    def markers(self) -> list:
        out = []
        for l in self._read():
            s = l.rstrip()
            if TAG in s:
                out.append(s.rsplit(TAG, 1)[1].strip())
        return out


def backend():
    return Cron()


# --- reading and checking cron expressions (aipb schedule set|show; DESIGN.md §13) -----------------

_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day of month", 1, 31), ("month", 1, 12), ("day of week", 0, 7))
_NAMES = {3: {n: i for i, n in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"), 1)},
          4: {n: i for i, n in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}}


def _value(tok: str, idx: int) -> int:
    name, lo, hi = _FIELDS[idx]
    names = _NAMES.get(idx, {})
    if tok.lower() in names:
        v = names[tok.lower()]
    elif tok.isdigit():
        v = int(tok)
    else:
        raise AipbError(f"Invalid {name} in the schedule: {tok!r}.", "Use numbers, ranges (1-5), lists (1,3) or steps (*/10).")
    if not lo <= v <= hi:
        raise AipbError(f"The {name} {v} is out of range ({lo}-{hi}).")
    return v


def _field(text: str, idx: int) -> set:
    name, lo, hi = _FIELDS[idx]
    out = set()
    for part in text.split(","):
        if not part:
            raise AipbError(f"Empty item in the {name} field of the schedule.")
        rng, _, step = part.partition("/")
        if "/" in part and not (step.isdigit() and int(step) > 0):
            raise AipbError(f"Invalid step in the {name} field: {part!r}.")
        step_n = int(step) if step else 1
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            x, _, y = rng.partition("-")
            a, b = _value(x, idx), _value(y, idx)
            if a > b:
                raise AipbError(f"Range {rng!r} in the {name} field runs backwards.")
        else:
            a = _value(rng, idx)
            b = hi if step else a
        out.update(range(a, b + 1, step_n))
    return {0 if (idx == 4 and v == 7) else v for v in out}


def parse_cron(spec: str) -> dict:
    """Check a 5-field cron expression and expand it. Raises AipbError with a plain sentence."""
    parts = (spec or "").split()
    if len(parts) != 5 or any(p.startswith("@") for p in parts):
        raise AipbError(f"A schedule needs exactly 5 fields (minute hour day month weekday), got {spec!r}.",
                        'Example: "30 8 * * 1-5" = 08:30 on weekdays.')
    if any(c in spec for c in "%\n?"):
        raise AipbError("This schedule syntax is not supported.", "Use plain numbers, ranges, lists and steps.")
    sets = [_field(p, i) for i, p in enumerate(parts)]
    return {"spec": " ".join(parts), "minutes": sets[0], "hours": sets[1], "doms": sets[2], "months": sets[3],
            "dows": sets[4], "dom_star": parts[2].startswith("*"), "dow_star": parts[4].startswith("*")}


def _day_ok(p: dict, day) -> bool:
    if day.month not in p["months"]:
        return False
    dom, dow = day.day in p["doms"], (day.isoweekday() % 7) in p["dows"]
    return (dom or dow) if not (p["dom_star"] or p["dow_star"]) else (dom and dow)


def next_runs(spec: str, count: int = 5, after=None) -> list:
    """The next `count` run times (naive datetimes in the server's local time, as cron sees them).
    Empty when the schedule can never fire (e.g. 31 February)."""
    import datetime
    p = parse_cron(spec)
    start = (after or datetime.datetime.now()).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    out, day = [], start.date()
    times = sorted((h, m) for h in p["hours"] for m in p["minutes"])
    for _ in range(366 * 5):
        if _day_ok(p, day):
            for h, m in times:
                t = datetime.datetime.combine(day, datetime.time(h, m))
                if t >= start:
                    out.append(t)
                    if len(out) >= count:
                        return out
        day += datetime.timedelta(days=1)
    return out


def daily_times(spec: str) -> list:
    """Minutes of the day (0-1439) at which the schedule can fire, ignoring day/month fields."""
    p = parse_cron(spec)
    return sorted(h * 60 + m for h in p["hours"] for m in p["minutes"])
