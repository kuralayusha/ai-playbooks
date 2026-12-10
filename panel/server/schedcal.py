"""The schedule calendar: every cron line of every installed playbook on one page, read-only (DESIGN.md 26.1, 26.6).

Nothing here edits a schedule (that is the schedule editor of stage 3). It computes, for the next seven days, which
playbook runs when, and three pieces of advice that are only ever information or an attention level, never a blocker:
  ai_overlap    two AI playbooks run within `AI_OVERLAP_MINUTES` of each other (they can hit the AI usage limit together)
  night_crowded two or more AI playbooks run in the 02:00-04:00 night window
  over_limit    the AI runs scheduled for one day are more than the daily AI limit, so some would be skipped by the budget
A playbook that fires more than `AI_MANY_TIMES` times a day only asks the AI when something happens, so it is not counted."""
from __future__ import annotations

import datetime

NIGHT = (120, 240)   # minutes of the day: 02:00 up to 04:00


def build(L) -> dict:
    from aipb import ai, manager, schedule
    from aipb.util import read_json
    reg = read_json(L.registry) or {"playbooks": {}}
    today = datetime.date.today()
    days = [today + datetime.timedelta(days=i) for i in range(7)]
    rows, tz = [], ""
    names = {}
    try:
        names = {r["id"]: r["name"] for r in manager.status()}
    except Exception:  # noqa: BLE001
        pass
    for pid in sorted(reg["playbooks"]):
        try:
            info = manager.schedule_info(L, pid, reg, count=1)
            em = manager.installed_effective(L, pid)
        except Exception:  # noqa: BLE001
            continue
        tz = info.get("timezone") or tz
        cron = info["cron"]
        row = {"id": pid, "name": names.get(pid, pid), "cron": cron, "source": info["source"], "paused": info["paused"],
               "ai": "ai" in em, "next_run": info["next_runs"][0] if info["next_runs"] else None,
               "runs_per_day": 0, "frequent": False, "times": [], "per_hour": [0] * 24, "days": [0] * 7}
        if cron:
            try:
                p = schedule.parse_cron(cron)
                minutes = sorted(h * 60 + m for h in p["hours"] for m in p["minutes"])
                row["runs_per_day"] = len(minutes)
                row["frequent"] = len(minutes) > manager.AI_MANY_TIMES
                row["times"] = [] if row["frequent"] else [f"{x // 60:02d}:{x % 60:02d}" for x in minutes]
                for x in minutes:
                    row["per_hour"][x // 60] += 1
                row["days"] = [len(minutes) if schedule._day_ok(p, d) else 0 for d in days]
            except Exception:  # noqa: BLE001
                row["cron"] = cron
        rows.append(row)
    notes = _notes(L, rows, reg, manager)
    cfg = ai._config(L)
    limit = ai.daily_limit(cfg) if ai.enabled(cfg) else None
    ai_day = [sum(r["days"][i] for r in rows if r["ai"] and not r["frequent"] and not r["paused"]) for i in range(7)]
    if limit is not None and max(ai_day or [0]) > limit:
        notes.append({"level": "warn", "kind": "over_limit", "runs": max(ai_day), "limit": limit})
    return {"generated": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "timezone": tz,
            "dates": [d.isoformat() for d in days], "dow": [d.isoweekday() for d in days], "playbooks": rows, "notes": notes,
            "ai_limit": limit, "ai_runs_per_day": ai_day, "night": list(NIGHT), "overlap_minutes": manager.AI_OVERLAP_MINUTES}


def _notes(L, rows: list, reg: dict, manager) -> list:
    notes, seen = [], set()
    for r in rows:
        if not r["cron"] or not r["ai"] or r["frequent"] or r["paused"]:
            continue
        for n in manager.schedule_notes(L, r["id"], r["cron"], reg):
            pair = frozenset((r["id"], n["other"]))
            other = next((o for o in rows if o["id"] == n["other"]), None)
            if pair in seen or (other and other["paused"]):
                continue
            seen.add(pair)
            notes.append({"level": n["level"], "kind": "ai_overlap", "playbook": r["id"], "other": n["other"], "time": n["time"]})
    night = [r["id"] for r in rows if r["ai"] and not r["frequent"] and not r["paused"]
             and any(NIGHT[0] <= int(t[:2]) * 60 + int(t[3:]) < NIGHT[1] for t in r["times"])]
    if len(night) >= 2:
        notes.append({"level": "warn", "kind": "night_crowded", "ids": night})
    return notes


def h_schedule(c):
    return build(c.panel.L)
