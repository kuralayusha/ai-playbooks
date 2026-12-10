"""Fixture data for the `panel` blocks of the shipped playbooks, in the shapes their run.py files write
(state.json, data/YYYY-MM-DD.jsonl, incidents.json, summary.json), plus a helper that lays out an install by hand."""
import datetime as dt
import json
import os
import shutil
import time

from panel_env import HOSTILE, REPO

PLAYBOOKS = os.path.join(REPO, "playbooks")
IDS = sorted(os.listdir(PLAYBOOKS))


def stamp(ago: float = 0.0) -> str:
    return dt.datetime.fromtimestamp(time.time() - ago).astimezone().replace(microsecond=0).isoformat()


def write(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f)


def history(pdir: str, rows: list) -> None:
    write(os.path.join(pdir, "data", dt.date.today().isoformat() + ".jsonl"), "".join(json.dumps(r) + "\n" for r in rows))


def lay_out(root: str, pid: str) -> str:
    """An installed playbook without running the installer: its manifest and a registry entry."""
    pdir = os.path.join(root, "playbooks", pid)
    os.makedirs(os.path.join(pdir, "code"), exist_ok=True)
    shutil.copy(os.path.join(PLAYBOOKS, pid, "playbook.json"), os.path.join(pdir, "code", "playbook.json"))
    reg_path = os.path.join(root, "registry.json")
    reg = json.load(open(reg_path)) if os.path.exists(reg_path) else {"playbooks": {}}
    reg["playbooks"].setdefault(pid, {"name": pid, "version": "0", "history": "summary"})
    write(reg_path, reg)
    return pdir


def seed(root: str, pid: str) -> str:
    """Fixture data for one playbook (call lay_out first, or let this do it)."""
    pdir = lay_out(root, pid)
    now = time.time()
    write(os.path.join(pdir, "summary.json"), {"status": "warn", "line": "1 thing needs a look " + HOSTILE[1], "updated": stamp()})
    write(os.path.join(pdir, "config.env"), "HISTORY=summary\nDISK_WARN=85\nDISK_CRIT=95\nMEM_WARN=10\nSECTIONS=calendar,weather\n"
          "WEATHER_CITY=Berlin\nBRIEF_DAYS=daily\nBRIEF_AI=off\nDISK_START=80\nWATCH_MOUNTS=/\nACTIONS_ALLOWED=apt-clean\n"
          "ACCOUNT=default\nDIGEST_TIMES=08:00\nDIGEST_DAYS=daily\nDIGEST_AI=off\nSEND=off\nDIGEST_DAY=mon\nDIGEST_TIME=09:00\nAPPLY=off\n")
    inc = {"incidents": {"x": {"title": "Something is down " + HOSTILE[0], "severity": "critical", "opened_at": now - 600,
                               "announced": True, "status": "open", "detail": "no answer"}}}
    write(os.path.join(pdir, "incidents.json"), inc)
    state, rows = {}, []
    if pid == "uptime":
        state = {"targets": {"https://example.com": {"consecutive_failures": 0, "last_ok_at": now - 60, "last_error": "", "down_since": None},
                             "https://user:hunter2pass@api.example.com/health?token=abcd1234": {"consecutive_failures": 4, "last_ok_at": now - 900, "last_error": "HTTP 500 " + HOSTILE[2]}}}
        rows = [{"at": stamp(i * 600), "target": t, "ok": True, "status": 200, "ms": 100 + i * 7 % 90 + k * 40}
                for i in range(40, 0, -1) for k, t in enumerate(("https://example.com", "https://api.example.com/health"))]
    elif pid == "server-watch":
        state = {"disks": {"/": {"pct": 63.5}, "/var": {"pct": 91.2}}, "streaks": {}, "notes": [], "diag": {}, "restarts": {}}
        rows = [{"at": stamp(i * 900), "load5": 0.4 + (i % 7) / 10, "cores": 4, "mem_avail_pct": 40 + i % 9, "swap_used_pct": 0,
                 "disks": {"/": 63.5}, "failed_units": 0, "zombies": 0} for i in range(40, 0, -1)]
    elif pid == "backup-guard":
        state = {"backups": {"db": {"cur": {"id": "/b/db@1", "size": 52_428_800, "mtime": now - 7200},
                                    "test": {"date": "2026-12-06", "ok": True, "at": now - 90000}}}, "ai": {}}
        rows = [{"at": stamp(i * 86400 / 2), "name": "db", "type": "file", "age_h": 2.0 + i % 3, "size": 52_428_800, "problems": [], "opened": None} for i in range(10, 0, -1)]
    elif pid == "bills-deadlines":
        state = {"items": {"a1": {"id": "a1", "sender": "billing@example.com", "kind": "invoice", "amount": "12.50", "currency": "EUR",
                                  "due": "2026-12-20", "excerpt": "Your invoice " + HOSTILE[0], "paid": False, "seen": "2026-12-01"}}}
    elif pid == "ci-triage":
        rows = [{"at": stamp(3600), "repo": "o/r", "branch": "main", "workflow": "ci", "run": 7, "conclusion": "failure", "job": "test", "step": "unit", "ai": False}]
    elif pid == "disk-janitor":
        state = {"sizes": {"/var/lib": 4_000_000_000, "/home": 900_000_000}, "snooze": {"apt-clean": now + 86400}, "requests": {"x": {"id": "r1", "at": now}}, "told": {}}
    elif pid == "expiry-watch":
        state = {"version": 1, "items": {"tls:example.com:443": {"expiry_id": "2027-01-10", "last_days": 31, "fail_days": 0}}}
    elif pid == "follow-up":
        state = {"version": 1, "entries": {"9f3a21c0": {"src": "sent", "count": 1, "reminded": now - 3600, "closed": "", "since": now - 400000}}, "manual": {}}
    elif pid == "inbox-digest":
        state = {"version": 1, "last_slot": "2026-12-10T08:00", "last_at": now - 3600, "folders": {}, "fails": 0,
                 "pending": {"title": "digest", "body": "PRIVATE MAIL TEXT"}}
    elif pid == "page-watch":
        state = {"version": 1, "pages": {"https://example.com/p?sid=s3cretsid": {"title": "Prices " + HOSTILE[1], "last_checked": now - 60,
                 "last_notified": 0, "fails": 0, "problem": "", "muted": False}}, "robots": {}}
        rows = [{"at": stamp(60), "page": "https://example.com/p", "kind": "change", "summary": "price went up"}]
    elif pid == "security-digest":
        state = {"requests": {}, "snooze": {}, "alerted": {"openssl=3.0.2-1": now - 5000}, "told": {}, "last_slot": "2026-12-07"}
    elif pid == "self-check":
        state = {"version": 1, "heartbeat": {"last_ok": now - 300, "last_fail": 0, "last_error": ""}, "verified": {"telegram": now - 8000},
                 "last_daily": "2026-12-10", "last_contact_at": now - 90000}
    elif pid == "weekly-review":
        state = {"version": 1, "weeks": [{"sent": now - 86400, "start": 0, "end": 0, "opened": 2, "closed": 2, "open_now": 0, "total_s": 5400, "by_playbook": {}}],
                 "events": {"uptime:x:1": {"pid": "uptime", "key": "x", "title": "Site down", "sev": "critical", "opened": now - 200000, "closed": now - 190000}}}
    if state:
        write(os.path.join(pdir, "state.json"), state)
    if rows:
        history(pdir, rows)
    return pdir
