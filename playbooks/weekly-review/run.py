"""Weekly review: ONE message a week, and a read-only history query for the user's agent.

Cron calls this every 5 minutes (`aipb run weekly-review`). Each run
  1. OBSERVES the incident records the other playbooks keep (public `aipb.incidents` API on their
     `incidents.json`). Core deletes an incident record when it is resolved, so this playbook keeps a small
     rolling index of what it saw (KEEP_WEEKS weeks), merged with core's resolved-incident history
     (`incidents.history`: exact times, also covers incidents shorter than one run): title, source, severity,
     opened/closed, 300 masked characters of the alert text. Without history data, closing is noticed within
     one run (5 minutes).
  2. SENDS the review once per week at REVIEW_DAY/REVIEW_TIME (server TIMEZONE). During quiet hours it waits.
The facts (counts, durations, lists) always come from code. REVIEW_AI=on adds a short read written by the AI
from those masked facts; if the AI fails the same facts go out without it.

Other modes (arguments):
  ask [--since 30d] [--playbook ID] [--key TEXT] [--open] [--limit N] [--json]   read-only history facts
  preview                                                                       print the review, send nothing
  send-now                                                                      send a review for the last 7 days

Standard library only. Environment from aipb: AIPB_CONFIG, AIPB_SECRETS, AIPB_STATE, AIPB_ROOT, AIPB_CORE_ENV,
AIPB_PLAYBOOK_DIR. Run directly (`python3 <playbook>/code/run.py ask ...`) the paths are derived from the file's
location. Test hook: WEEKLY_REVIEW_NOW (epoch seconds).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_pdir() -> str:
    """<root>/playbooks/<id> when installed (this file is in its code/ folder)."""
    if os.environ.get("AIPB_PLAYBOOK_DIR"):
        return os.environ["AIPB_PLAYBOOK_DIR"]
    if os.path.basename(HERE) == "code":
        return os.path.dirname(HERE)
    return HERE


try:
    from aipb import ai, i18n, incidents, layout, manager, notify, quiet, reminders, style, summary
except ImportError:  # started by hand: core lib lives in <root>/core/lib
    _lib = os.path.join(os.environ.get("AIPB_ROOT") or os.path.dirname(os.path.dirname(_find_pdir())), "core", "lib")
    if os.path.isdir(_lib):
        sys.path.insert(0, _lib)
    try:
        from aipb import ai, i18n, incidents, layout, manager, notify, quiet, reminders, style, summary
    except ImportError:
        ai = i18n = incidents = layout = manager = notify = quiet = reminders = style = summary = None

SELF_ID = "weekly-review"
DEFAULTS = {"REVIEW_DAY": "sunday", "REVIEW_TIME": "18:00", "KEEP_WEEKS": "8", "REVIEW_AI": "off",
            "HISTORY": "none"}
DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
CATCH_UP_HOURS = 48          # a review that could not go out (quiet hours, channel down) is dropped after this
DETAIL_CHARS = 300
MAX_EVENTS = 1000
MAX_WEEKS_INDEX = 60
EXPIRY_DAYS = 30
SOON_DAYS = 7
STALE_NOTE_DAYS = 3
MAX_LISTED = 15
BAD_STATUS = ("problem", "warn")


class ConfigError(Exception):
    pass


# --- messages ---------------------------------------------------------------------------------------

_T = None


def t(key: str, **values) -> str:
    global _T
    if _T is None:
        m = i18n.load(HERE if os.path.isdir(os.path.join(HERE, "messages")) else _find_pdir())
        user = os.path.join(_find_pdir(), "messages.json")  # the user's own wording
        if os.path.isfile(user):
            m.custom = i18n._read_json(user)
        _T = m
    return _T(key, **values)


# --- config -----------------------------------------------------------------------------------

def read_env(path: str) -> dict:
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


def on(v) -> bool:
    return str(v).strip().lower() in ("on", "yes", "true", "1")


def parse_day(raw: str) -> int:
    key = raw.strip().lower()[:3]
    if key not in DAYS:
        raise ConfigError(f"REVIEW_DAY={raw!r} must be a weekday such as sunday or fri.")
    return DAYS[key]


def parse_time(raw: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"REVIEW_TIME={raw!r} must look like 18:00 (24-hour).")
    return int(m.group(1)) * 60 + int(m.group(2))


def timezone_name(core_env: dict) -> str:
    name = (core_env.get("TIMEZONE") or "").strip()
    if name:
        return name
    try:
        from aipb import preflight
        return preflight._timezone()
    except Exception:
        return "UTC"


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set weekly-review ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("weekly-review")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(raw: dict, tzname: str = "UTC") -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    try:
        channels, route_error = route_channels(), ""
    except ConfigError as e:  # previews need no route; sending does (checked in main)
        channels, route_error = [], str(e)
    try:
        weeks = int(cfg["KEEP_WEEKS"])
    except ValueError:
        raise ConfigError(f"KEEP_WEEKS={cfg['KEEP_WEEKS']!r} must be a whole number of weeks (1-52).")
    if not 1 <= weeks <= 52:
        raise ConfigError("KEEP_WEEKS must be between 1 and 52.")
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        raise ConfigError(f"TIMEZONE={tzname!r} in core.env is not a known time zone.")
    hist = cfg["HISTORY"].strip().lower()
    return {"channels": channels, "route_error": route_error, "day": parse_day(cfg["REVIEW_DAY"]), "minute": parse_time(cfg["REVIEW_TIME"]),
            "weeks": max(weeks, 2), "ai": on(cfg["REVIEW_AI"]), "tz": tz, "tzname": tzname,
            "history": hist if hist in ("none", "summary", "full") else "none"}


# --- state ------------------------------------------------------------------------------------

def fresh_state() -> dict:
    return {"version": 1, "first_seen": 0, "last_slot": "", "pending": None, "events": {}, "weeks": []}


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and st.get("version") == 1:
            return {**fresh_state(), **st}
    except (FileNotFoundError, ValueError, OSError):
        pass
    return fresh_state()


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# --- time -------------------------------------------------------------------------------------

def local(ts: float, tz) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts, tz)


def wall(day: dt.date, minute: int, tz) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=tz)


def latest_slot(conf: dict, now: float) -> dt.datetime:
    """The most recent REVIEW_DAY/REVIEW_TIME (wall clock in the server's zone) that is not after `now`."""
    n = local(now, conf["tz"])
    d = n.date()
    for _ in range(8):
        if d.weekday() == conf["day"]:
            slot = wall(d, conf["minute"], conf["tz"])
            if slot <= n:
                return slot
        d -= dt.timedelta(days=1)
    raise RuntimeError("no review slot found")  # unreachable


def window_before(end: dt.datetime) -> dt.datetime:
    """Seven wall-clock days before `end` (a week is 7 calendar days, also across a DST change)."""
    return wall(end.date() - dt.timedelta(days=7), end.hour * 60 + end.minute, end.tzinfo)


def parse_since(text: str, now: float, tz) -> float:
    """'30d', '12h', '4w', '90m' or a date/ISO time -> epoch seconds."""
    s = (text or "").strip().lower()
    m = re.fullmatch(r"(\d+)\s*([mhdw])", s)
    if m:
        return now - int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]
    try:
        d = dt.datetime.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"--since {text!r}: use a span such as 30d, 12h, 4w or a date such as 2026-11-01.")
    return (d if d.tzinfo else d.replace(tzinfo=tz)).timestamp()


def iso(ts, tz) -> str | None:
    return local(ts, tz).replace(microsecond=0).isoformat() if ts else None


def dur_text(seconds: float) -> str:
    try:
        return incidents.duration_text(seconds, style.messages())
    except Exception:
        s = max(0, int(seconds))
        return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min"


def date_text(ts: float, tz, with_time: bool = True) -> str:
    d = local(ts, tz)
    out = t("date.format", weekday=t(f"weekday.{d.weekday()}"), day=d.day, month=t(f"month.{d.month}"))
    return f"{out} {d:%H:%M}" if with_time else out


# --- masking ----------------------------------------------------------------------------------

class Masker:
    def __init__(self, root: str):
        self.secrets = []
        try:
            self.secrets = ai.secret_values(layout.Layout(root)) if root else []
        except Exception:
            pass

    def __call__(self, text: str) -> str:
        return ai.mask(str(text or ""), self.secrets)


def clean(text, mask, limit: int = DETAIL_CHARS) -> str:
    one = " ".join(str(text or "").split())
    one = mask(one)
    return one if len(one) <= limit else one[:limit - 1].rstrip() + "…"


# --- observing incidents ----------------------------------------------------------------------

def _readable(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as f:
            return isinstance(json.load(f), dict)
    except (OSError, ValueError):
        return False


def observe_history(st: dict, root: str, installed: list, now: float, mask, cutoff: float) -> int:
    """Merge core's resolved-incident history (incidents.history). It has exact closing times and also covers
    incidents shorter than one run. Same event id as the open-record path, so nothing is counted twice."""
    events = st["events"]
    changes = 0
    try:
        recs = incidents.history(since=cutoff, root=root)
    except Exception:
        return 0
    for r in recs:
        pid = str(r.get("playbook") or "")
        if pid == SELF_ID or (installed is not None and pid not in installed):
            continue
        try:
            opened, closed = float(r["opened_at"]), float(r["resolved_at"])
        except (KeyError, TypeError, ValueError):
            continue
        key = str(r["key"])
        eid = f"{pid}:{key}:{int(opened)}"
        ev = events.get(eid)
        if ev is None:
            ev = events[eid] = {"pid": pid, "key": key, "opened": opened, "closed": closed, "exact": True,
                                "seen": now, "title": clean(r.get("title") or key, mask, 160),
                                "sev": r.get("severity") if r.get("severity") in incidents.SEVERITIES else "critical"}
            changes += 1
        elif ev["closed"] is None or not ev["exact"]:
            ev["closed"], ev["exact"] = closed, True
            changes += 1
        detail = clean(r.get("detail"), mask)
        if detail and not ev.get("detail"):
            ev["detail"] = detail
    return changes


def observe(st: dict, root: str, installed: list, now: float, mask) -> int:
    """Compare the other playbooks' open incidents with the index. Returns how many changes it recorded."""
    events = st["events"]
    changes = 0
    seen_ids = set()
    unreadable = set()
    for pid in installed:
        if pid == SELF_ID:
            continue
        path = os.path.join(root, "playbooks", pid, incidents.STATE_FILE)
        if not os.path.isfile(path):
            continue
        if not _readable(path):
            unreadable.add(pid)
            continue
        for key in incidents.open_keys(state_file=path):
            rec = incidents.get(key, state_file=path) or {}
            if not rec.get("announced"):  # the user never heard of it: neither do we
                continue
            try:
                opened = float(rec["opened_at"])
            except (KeyError, TypeError, ValueError):
                continue
            eid = f"{pid}:{key}:{int(opened)}"
            seen_ids.add(eid)
            ev = events.get(eid)
            if ev is None:
                ev = events[eid] = {"pid": pid, "key": key, "opened": opened, "closed": None, "exact": False,
                                    "seen": now}
                changes += 1
            resolving = rec.get("status") == "resolving" and rec.get("resolved_at")
            if resolving and ev["closed"] is None:
                ev["closed"], ev["exact"] = float(rec["resolved_at"]), True
                changes += 1
            elif not resolving and ev["closed"] is not None and ev["exact"]:
                ev["closed"], ev["exact"] = None, False  # it came back before anyone heard it was over
                changes += 1
            ev["title"] = clean(rec.get("title") or key, mask, 160)
            ev["sev"] = rec.get("severity") if rec.get("severity") in incidents.SEVERITIES else "critical"
            detail = clean(rec.get("detail"), mask)
            if detail:
                ev["detail"] = detail
    for eid, ev in events.items():
        if ev["closed"] is None and eid not in seen_ids and ev["pid"] not in unreadable:
            ev["closed"], ev["exact"] = now, False  # gone from the record: resolved since the last run
            changes += 1
    return changes


def prune(st: dict, conf: dict, now: float) -> None:
    cutoff = now - conf["weeks"] * 7 * 86400
    ev = st["events"]
    for eid in [e for e, v in ev.items() if (v["closed"] or now) < cutoff]:
        del ev[eid]
    if len(ev) > MAX_EVENTS:
        for eid in sorted(ev, key=lambda e: ev[e]["opened"])[:len(ev) - MAX_EVENTS]:
            del ev[eid]
    st["weeks"] = st["weeks"][-min(conf["weeks"], MAX_WEEKS_INDEX):]


# --- the facts --------------------------------------------------------------------------------

def overlap(ev: dict, lo: float, hi: float) -> float:
    return max(0.0, min(ev["closed"] or hi, hi) - max(ev["opened"], lo))


def event_facts(ev: dict, lo: float, hi: float, tz) -> dict:
    end = ev["closed"] or hi
    return {"id": f"{ev['pid']}:{ev['key']}:{int(ev['opened'])}", "playbook": ev["pid"], "key": ev["key"],
            "title": ev.get("title") or ev["key"], "severity": ev.get("sev", "critical"),
            "opened": ev["opened"], "closed": ev["closed"], "open": ev["closed"] is None,
            "duration_s": max(0, int(end - ev["opened"])), "in_window_s": int(overlap(ev, lo, hi)),
            "alert": ev.get("detail", "")}


def expiring(now: float, tz, rows: list) -> dict:
    """What ends within EXPIRY_DAYS, from documented core APIs only: reminders, and the shared one-line summary
    of expiry-watch (if it writes one). A private state file of another playbook is never parsed."""
    items, notes = [], []
    hi = now + EXPIRY_DAYS * 86400
    try:
        for r in reminders.list(upcoming=True, _now=local(now, tz)):
            due = reminders.effective(r)
            if due is not None and due.timestamp() <= hi:
                items.append({"when": due.timestamp(), "text": str(r.get("text", "")).strip()})
    except Exception:
        notes.append("reminders")
    lines = []
    for r in rows:
        if r.get("id") != "expiry-watch":
            continue
        s = r.get("summary") if isinstance(r.get("summary"), dict) else None
        lines.append({"playbook": "expiry-watch", "line": s["line"]} if s and s.get("line") else
                     {"playbook": "expiry-watch", "line": ""})
    items.sort(key=lambda x: (x["when"], x["text"]))
    return {"reminders": items, "summaries": lines, "unreadable": notes}


def build_facts(st: dict, conf: dict, rows: list, lo: float, hi: float, now: float) -> dict:
    tz = conf["tz"]
    evs = [e for e in st["events"].values() if e["opened"] < hi and (e["closed"] is None or e["closed"] >= lo)]
    listed = sorted((event_facts(e, lo, hi, tz) for e in evs), key=lambda f: (f["opened"], f["id"]))
    opened = [f for f in listed if lo <= f["opened"] < hi]
    closed = [f for f in listed if f["closed"] is not None and lo <= f["closed"] < hi]
    open_now = [f for f in listed if f["open"]]
    by_pb = {}
    for f in listed:
        b = by_pb.setdefault(f["playbook"], {"incidents": 0, "seconds": 0})
        b["incidents"] += 1
        b["seconds"] += f["in_window_s"]
    status = {}
    for r in rows:
        if r.get("id") == SELF_ID:
            continue
        s = r.get("summary") if isinstance(r.get("summary"), dict) else None
        status[r["id"]] = {"status": (s or {}).get("status", ""), "line": (s or {}).get("line", ""),
                           "stale": bool((s or {}).get("stale")), "last_rc": r.get("last_rc")}
    for pid in by_pb:
        status.setdefault(pid, {"status": "", "line": "", "stale": False, "last_rc": None})
    exp = expiring(now, tz, rows)
    facts = {"start": lo, "end": hi, "incidents": listed, "opened": len(opened), "closed": len(closed),
             "open_now": open_now, "by_playbook": by_pb, "status": status, "expiring": exp,
             "total_s": sum(f["in_window_s"] for f in listed),
             "partial_since": st["first_seen"] if st["first_seen"] > lo else 0,
             "expiry_watch_installed": any(r.get("id") == "expiry-watch" for r in rows)}
    facts["look"] = things_to_look_at(facts, hi)
    facts["quiet"] = not (listed or any(k != "soon" for k, _ in facts["look"]))
    return facts


def things_to_look_at(f: dict, hi: float) -> list:
    """[(kind, params)] in the order of importance. All deterministic."""
    out = []
    for i in f["open_now"]:
        out.append(("open", {"title": i["title"], "duration": i["duration_s"]}))
    by_key = {}
    for i in f["incidents"]:
        by_key.setdefault((i["playbook"], i["key"]), []).append(i)
    for (_, _), group in sorted(by_key.items(), key=lambda kv: -len(kv[1])):
        if len(group) >= 2:
            out.append(("repeat", {"title": group[-1]["title"], "n": len(group)}))
    done = [i for i in f["incidents"] if not i["open"]]
    if done:
        longest = max(done, key=lambda i: i["duration_s"])
        if longest["duration_s"] >= 3600 and len(done) >= 2:
            out.append(("long", {"title": longest["title"], "duration": longest["duration_s"]}))
    for pid, s in sorted(f["status"].items()):
        if s["status"] in BAD_STATUS and not s["stale"]:
            out.append(("status", {"playbook": pid, "line": s["line"] or s["status"]}))
        elif s["stale"]:
            out.append(("stale", {"playbook": pid}))
        elif s["last_rc"] not in (None, 0) and not s["status"]:
            out.append(("failed", {"playbook": pid, "code": s["last_rc"]}))
    for r in f["expiring"]["reminders"]:
        if r["when"] <= hi + SOON_DAYS * 86400:
            days = max(0, int((r["when"] - hi) // 86400))
            out.append(("soon", {"what": r["text"], "days": days}))
    return out


# --- the message ------------------------------------------------------------------------------

def inc_line(i: dict, tz) -> list:
    when = date_text(i["opened"], tz)
    state = t("inc.open", duration=dur_text(i["duration_s"])) if i["open"] else \
        t("inc.closed", duration=dur_text(i["duration_s"]))
    lines = [t("inc.line", title=i["title"], playbook=i["playbook"], opened=when, state=state)]
    if i["alert"]:
        lines.append("  " + t("inc.alert", text=i["alert"]))
    return lines


def render(f: dict, conf: dict, ai_text: str = "", ai_reason: str = "", first: bool = False) -> dict:
    tz = conf["tz"]
    start, end = date_text(f["start"], tz, False), date_text(f["end"] - 1, tz, False)
    parts = []
    if ai_text:
        parts.append(t("ai.heading") + "\n" + ai_text)
    elif ai_reason:
        parts.append(t("ai.unavailable", reason=ai_reason))
    if f["partial_since"]:
        parts.append(t("coverage.partial", since=date_text(f["partial_since"], tz)))

    def section(key, lines):
        parts.append(t("section." + key) + "\n" + "\n".join(x if x.startswith("  ") else f"- {x}" for x in lines))
    if f["quiet"]:
        parts.append(t("quiet.body"))
    else:
        inc = f["incidents"]
        if inc:
            lines = [t("inc.counts", opened=f["opened"], closed=f["closed"], total=dur_text(f["total_s"]))]
            for i in inc[:MAX_LISTED]:
                lines += inc_line(i, tz)
            if len(inc) > MAX_LISTED:
                lines.append(t("inc.more", n=len(inc) - MAX_LISTED))
        else:
            lines = [t("inc.none")]
        section("incidents", lines)
        caught = []
        for pid in sorted(set(f["by_playbook"]) | set(f["status"])):
            b = f["by_playbook"].get(pid)
            s = f["status"].get(pid) or {}
            line = t("caught.line", playbook=pid, n=b["incidents"], duration=dur_text(b["seconds"])) if b \
                else t("caught.none", playbook=pid)
            if s.get("line") and s.get("status"):
                line += " " + t("caught.now", status=s["status"], line=s["line"])
            caught.append(line)
        if caught:
            section("caught", caught)
        section("open", [t("open.line", title=i["title"], playbook=i["playbook"], since=date_text(i["opened"], tz),
                           duration=dur_text(i["duration_s"])) for i in f["open_now"]] or [t("open.none")])
    exp = f["expiring"]
    lines = [t("exp.line", when=date_text(r["when"], tz, False), what=r["text"]) for r in exp["reminders"][:MAX_LISTED]]
    lines += [t("exp.summary", playbook=s["playbook"], line=s["line"]) for s in exp["summaries"] if s["line"]]
    if f["expiry_watch_installed"] and not any(s["line"] for s in exp["summaries"]):
        lines.append(t("exp.nosummary"))
    if exp["unreadable"]:
        lines.append(t("exp.unreadable"))
    section("expiring", lines or [t("exp.none")])
    if not f["quiet"]:
        look = [t("look." + kind, **{k: (dur_text(v) if k == "duration" else v) for k, v in p.items()})
                for kind, p in f["look"]]
        section("look", look or [t("look.none")])
    if first:
        parts.append(t("first", day=t(f"weekday.{conf['day']}"), time=f"{conf['minute'] // 60:02d}:{conf['minute'] % 60:02d}"))
    title = t("title.quiet" if f["quiet"] else "title", start=start, end=end)
    return {"title": title, "body": "\n\n".join(parts), "severity": "info"}


# --- AI (optional, text only) -----------------------------------------------------------------

def ai_read(facts: dict, conf: dict) -> tuple:
    """-> (text, reason). The AI only gets the already-summarized, masked facts and never creates a fact."""
    try:
        tz = conf["tz"]
        data = {
            "period": f"{date_text(facts['start'], tz, False)} to {date_text(facts['end'] - 1, tz, False)}",
            "incidents": [{"title": i["title"], "playbook": i["playbook"], "severity": i["severity"],
                           "opened": date_text(i["opened"], tz), "still_open": i["open"],
                           "duration": dur_text(i["duration_s"]), "alert_text": i["alert"]}
                          for i in facts["incidents"][:MAX_LISTED]],
            "per_playbook": {p: {"incidents": b["incidents"], "time_open": dur_text(b["seconds"])}
                             for p, b in facts["by_playbook"].items()},
            "status_lines": {p: s["line"] for p, s in facts["status"].items() if s["line"]},
            "ending_soon": [{"when": date_text(r["when"], tz, False), "what": r["text"]}
                            for r in facts["expiring"]["reminders"][:MAX_LISTED]],
        }
        lang = i18n.language()
        prompt = ai.prompt_template(
            "Write a short, friendly read of the owner's week from these server facts.", data,
            f"Reply in the language with code '{lang}'. At most 6 short lines. Say what stands out and what the owner "
            "might look at. Use only the facts given. Do not invent causes: if the alert text does not name one, say "
            "the cause is unknown. Do not repeat every number; the full list follows your text.")
        r = ai.ask(prompt, source=SELF_ID, max_input_chars=8000)
        if not r.ok:
            return "", r.reason or "no answer"
        return "\n".join(ln.rstrip() for ln in r.text.splitlines() if ln.strip())[:900], ""
    except Exception as e:
        return "", f"error ({e.__class__.__name__})"


# --- sending ----------------------------------------------------------------------------------

def deliver(conf: dict, msg: dict) -> bool:
    try:
        res = notify.send(conf["channels"], msg["title"], msg["body"], msg["severity"], source=SELF_ID)
    except Exception as e:
        print(f"notify failed: {getattr(e, 'message', e.__class__.__name__)}")
        return False
    print("notify", msg["severity"], res)
    return notify.delivered(res)  # ok, or held: core keeps it for the quiet-hours digest


def compose(st, conf, rows, lo, hi, now, mask, first=False) -> tuple:
    facts = build_facts(st, conf, rows, lo, hi, now)
    ai_text, reason = "", ""
    if conf["ai"] and not facts["quiet"]:
        ai_text, reason = ai_read(facts, conf)
    return facts, render(facts, conf, ai_text, reason, first)


def write_history(pdir: str, conf: dict, facts: dict, msg: dict, now: float) -> None:
    if conf["history"] == "none" or not pdir:
        return
    row = {"at": iso(now, conf["tz"]), "opened": facts["opened"], "closed": facts["closed"],
           "open_now": len(facts["open_now"]), "total_s": facts["total_s"]}
    if conf["history"] == "full":
        row["text"] = msg["body"]
    ddir = os.path.join(pdir, "data")
    os.makedirs(ddir, exist_ok=True)
    day = local(now, conf["tz"]).date().isoformat()
    with open(os.path.join(ddir, f"{day}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def index_week(st: dict, facts: dict, conf: dict, now: float) -> None:
    st["weeks"].append({"sent": now, "start": facts["start"], "end": facts["end"], "opened": facts["opened"],
                        "closed": facts["closed"], "open_now": len(facts["open_now"]), "total_s": facts["total_s"],
                        "by_playbook": {p: b["incidents"] for p, b in facts["by_playbook"].items()}})


# --- ask: read-only history facts for the user's agent ---------------------------------------

def _setup_paths() -> dict:
    pdir = _find_pdir()
    state = os.environ.get("AIPB_STATE") or os.path.join(pdir, "state.json")
    root = os.environ.get("AIPB_ROOT") or (layout.find_root() if layout else "") or os.path.dirname(os.path.dirname(pdir))
    core_env = os.environ.get("AIPB_CORE_ENV") or os.path.join(root, "config", "core.env")
    config = os.environ.get("AIPB_CONFIG") or os.path.join(pdir, "config.env")
    return {"pdir": pdir, "state": state, "root": root, "core_env": core_env, "config": config}


def ask(args: list, paths: dict, now: float) -> tuple:
    """-> (exit code, text). Prints masked facts; never changes anything."""
    opts = {"since": "30d", "playbook": "", "key": "", "open": False, "limit": 50, "json": False}
    it = iter(args)
    try:
        for a in it:
            if a in ("--since", "--playbook", "--key", "--limit"):
                opts[a[2:]] = next(it)
            elif a == "--open":
                opts["open"] = True
            elif a == "--json":
                opts["json"] = True
            else:
                raise ValueError(f"unknown option {a!r}")
        opts["limit"] = max(1, min(int(opts["limit"]), 500))
    except (StopIteration, ValueError) as e:
        return 2, f"usage: run.py ask [--since 30d] [--playbook ID] [--key TEXT] [--open] [--limit N] [--json] ({e})"
    raw = read_env(paths["config"])
    tzname = timezone_name(read_env(paths["core_env"]))
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        tz = dt.timezone.utc
    try:
        since = parse_since(opts["since"], now, tz)
    except ValueError as e:
        return 2, str(e)
    st = load_state(paths["state"])
    mask = Masker(paths["root"])
    weeks = 8
    try:
        weeks = max(2, int(raw.get("KEEP_WEEKS") or 8))
    except ValueError:
        pass
    observe_history(st, paths["root"], None, now, mask, since)  # in memory only: ask never writes
    sel = []
    for ev in st["events"].values():
        if (ev["closed"] or now) < since:
            continue
        if opts["playbook"] and ev["pid"] != opts["playbook"]:
            continue
        if opts["key"] and opts["key"].lower() not in f"{ev['key']} {ev.get('title', '')}".lower():
            continue
        if opts["open"] and ev["closed"] is not None:
            continue
        sel.append(ev)
    sel.sort(key=lambda e: -e["opened"])
    total = len(sel)
    shown = []
    for ev in sel[:opts["limit"]]:
        f = event_facts(ev, since, now, tz)
        shown.append({"playbook": f["playbook"], "key": mask(f["key"]), "title": mask(f["title"]),
                      "severity": f["severity"], "opened": iso(f["opened"], tz), "closed": iso(f["closed"], tz),
                      "still_open": f["open"], "duration_seconds": f["duration_s"],
                      "duration": dur_text(f["duration_s"]), "closed_time_exact": bool(ev["exact"]),
                      "alert_text": mask(f["alert"])})
    groups = {}
    for ev in sel:
        g = groups.setdefault((ev["pid"], ev["key"]), {"playbook": ev["pid"], "key": mask(ev["key"]),
                                                        "title": mask(ev.get("title") or ev["key"]),
                                                        "times": 0, "seconds": 0})
        g["times"] += 1
        g["seconds"] += int((ev["closed"] or now) - ev["opened"])
    repeated = sorted(groups.values(), key=lambda g: (-g["times"], g["key"]))
    by_pb = {}
    for ev in sel:
        b = by_pb.setdefault(ev["pid"], {"incidents": 0, "seconds": 0})
        b["incidents"] += 1
        b["seconds"] += int((ev["closed"] or now) - ev["opened"])
    notes = []
    first = st["first_seen"]
    if st["events"]:  # core's history can reach back to before this playbook was installed
        first = min([first or now] + [e["opened"] for e in st["events"].values()])
    if not first:
        notes.append("The review has not observed anything yet (it was just installed).")
    elif first > since:
        notes.append(f"Only incidents since {iso(first, tz)} could be seen; the question reaches further back.")
    if since < now - weeks * 7 * 86400:
        notes.append(f"History is kept for {weeks} weeks (KEEP_WEEKS); older incidents are gone.")
    notes.append("Only incidents of playbooks that use the shared incident records are covered "
                 "(server-watch, backup-guard). A playbook that keeps its own alert logic (uptime) is not included. "
                 "Incidents the user was never told about (they cleared before the alert was delivered) are not "
                 "recorded. Short incidents are covered through core's resolved-incident history "
                 "(INCIDENT_HISTORY_WEEKS in core.env, default 12). Closed times are exact when "
                 "closed_time_exact is true, otherwise accurate to about 5 minutes (older data).")
    out = {"generated": iso(now, tz), "timezone": tzname, "since": iso(since, tz), "filters": {
               "playbook": opts["playbook"] or None, "key": opts["key"] or None, "only_open": opts["open"]},
           "observing_since": iso(first, tz), "keep_weeks": weeks, "total_matching": total,
           "returned": len(shown), "incidents": shown,
           "repeated": [dict(g, duration=dur_text(g["seconds"])) for g in repeated if g["times"] >= 2][:20],
           "by_playbook": {p: dict(b, duration=dur_text(b["seconds"])) for p, b in sorted(by_pb.items())},
           "weekly_index": [{"week_start": iso(w["start"], tz), "week_end": iso(w["end"], tz), "opened": w["opened"],
                             "closed": w["closed"], "open_at_end": w["open_now"],
                             "time_open_seconds": w["total_s"], "by_playbook": w.get("by_playbook", {})}
                            for w in st["weeks"] if w.get("end", 0) >= since],
           "notes": notes}
    if opts["json"]:
        return 0, json.dumps(out, indent=2, ensure_ascii=False)
    lines = [f"Incidents since {out['since']} ({tzname}): {total}"]
    for i in shown:
        lines.append(f"- {i['opened']} [{i['playbook']}] {i['title']}: "
                     + ("still open, " if i["still_open"] else "closed, ") + i["duration"]
                     + (f" | alert: {i['alert_text']}" if i["alert_text"] else ""))
    for g in out["repeated"]:
        lines.append(f"* {g['title']} [{g['playbook']}] happened {g['times']} times, {g['duration']} in total")
    lines += [f"note: {n}" for n in notes]
    return 0, "\n".join(lines)


# --- main -------------------------------------------------------------------------------------

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if ai is None:
        print("error: the aipb core library is not available; run this through `aipb run weekly-review`.")
        return 1
    global _T
    _T = None
    try:
        return _run(argv)
    finally:
        _T = None


def _installed_rows() -> list:
    try:
        return manager.status()
    except Exception as e:
        print(f"status unavailable ({e.__class__.__name__})")
        return []


def _run(argv: list) -> int:
    now = float(os.environ["WEEKLY_REVIEW_NOW"]) if os.environ.get("WEEKLY_REVIEW_NOW") else time.time()
    paths = _setup_paths()
    mode = argv[0] if argv else "cron"
    if mode == "ask":
        rc, text = ask(argv[1:], paths, now)
        print(text)
        return rc
    if mode not in ("cron", "preview", "send-now"):
        print("usage: run.py [ask ...|preview|send-now]")
        return 2
    secrets = read_env(os.environ.get("AIPB_SECRETS", ""))
    raw = {**read_env(paths["config"]), **{k: v for k, v in secrets.items() if v}}
    try:
        conf = load_config(raw, timezone_name(read_env(paths["core_env"])))
    except ConfigError as e:
        print(f"config error: {e}")
        return 1
    if mode == "cron" and conf["route_error"]:
        print(f"config error: {conf['route_error']}")
        return 1
    root = paths["root"]
    mask = Masker(root)
    st = load_state(paths["state"])
    rows = _installed_rows()
    changes = observe(st, root, [r["id"] for r in rows], now, mask)
    changes += observe_history(st, root, [r["id"] for r in rows], now, mask, now - conf["weeks"] * 7 * 86400)
    if not st["first_seen"]:
        st["first_seen"] = now
    prune(st, conf, now)
    rc = 0
    slot = latest_slot(conf, now)

    if mode in ("preview", "send-now"):
        hi = now
        facts, msg = compose(st, conf, rows, window_before(local(now, conf["tz"])).timestamp(), hi, now, mask)
        if mode == "preview":
            print(msg["title"] + "\n\n" + msg["body"])
            save_state(paths["state"], st)
            return 0
        if conf["route_error"]:
            print(f"config error: {conf['route_error']}")
            return 1
        ok = deliver(conf, msg)
        if ok:
            write_history(paths["pdir"], conf, facts, msg, now)
        save_state(paths["state"], st)
        return 0 if ok else 2

    pend = st["pending"]
    sent_now = False
    if pend:
        if now - pend["slot_ts"] > CATCH_UP_HOURS * 3600:
            print("dropping a review that could not be delivered for two days")
            st["pending"] = None
        elif not quiet.is_quiet(layout.Layout(root), now):
            if deliver(conf, pend):
                st["pending"] = None
                sent_now = True
            else:
                rc = 2
    slot_key = slot.isoformat()
    if not st["pending"] and not sent_now and st["last_slot"] != slot_key:
        age = now - slot.timestamp()
        first = not st["weeks"]
        if not st["last_slot"] and st["first_seen"] >= slot.timestamp():
            st["last_slot"] = slot_key        # installed after this week's time: the first review is next week's
            print("first run: the first review comes at the next scheduled time")
        elif age > CATCH_UP_HOURS * 3600:
            st["last_slot"] = slot_key
            print("this week's review time passed more than two days ago; skipped")
        elif quiet.is_quiet(layout.Layout(root), now):
            print("quiet hours: the review waits")
        else:
            lo, hi = window_before(slot).timestamp(), slot.timestamp()
            facts, msg = compose(st, conf, rows, lo, hi, now, mask, first=first)
            st["last_slot"] = slot_key
            if deliver(conf, msg):
                write_history(paths["pdir"], conf, facts, msg, now)
            else:
                st["pending"] = {**msg, "slot_ts": slot.timestamp()}
                rc = 2
            index_week(st, facts, conf, now)
            print(f"review built: opened={facts['opened']} closed={facts['closed']} open={len(facts['open_now'])}")
    save_state(paths["state"], st)
    try:
        n = sum(1 for e in st["events"].values() if e["closed"] is None)
        summary.write("ok", t("summary.line", n=n, day=t(f"weekday.{conf['day']}"),
                              time=f"{conf['minute'] // 60:02d}:{conf['minute'] % 60:02d}"))
    except Exception:
        pass
    if changes:
        print(f"observed {changes} incident change(s)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
