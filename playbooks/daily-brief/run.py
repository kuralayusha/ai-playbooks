"""Daily brief: ONE morning message, "what's today".

Cron calls this every 10 minutes (`aipb run daily-brief`). Each run decides what is due:
  1. retries a brief that could not be delivered earlier (same local day only),
  2. sends the brief at each of today's times (default: once, after BRIEF_TIME; BRIEF_TIMES or
     BRIEF_EVERY_HOURS give more; BRIEF_DAYS limits the days). A missed time is caught up until the next
     time (or a cutoff in the evening).
Sections (SECTIONS picks which), each optional and each degrading on its own: calendar (ICS), weather
(open-meteo), reminders, overnight status. A failed section is named in the message, never silently dropped. Optional AI polish
(BRIEF_AI) adds 3 priorities, labelled unverified; the brief goes out without it if the AI fails.

All user-facing text comes from messages/en.json (+ <lang>.json, messages.json) through aipb.i18n.
Standard library only. Environment from aipb: AIPB_CONFIG, AIPB_SECRETS, AIPB_STATE, AIPB_ROOT, AIPB_CORE_ENV.
Test hooks: DAILY_BRIEF_NOW (epoch seconds), DAILY_BRIEF_WEATHER_BASE, DAILY_BRIEF_GEO_BASE.
"""
from __future__ import annotations

import calendar as _cal
import datetime as dt
import glob
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone as _tz
from zoneinfo import ZoneInfo

try:
    from aipb import ai, i18n, layout, manager, notify
except ImportError:  # run outside aipb: main() reports it
    ai = i18n = layout = manager = notify = None

UTC = _tz.utc
DEFAULTS = {"BRIEF_TIME": "07:30", "WEATHER_CITY": "", "UNITS": "metric", "BRIEF_AI": "off",
            "BRIEF_AI_INCLUDE_CALENDAR": "off", "CALENDAR_URLS": "", "BRIEF_TIMES": "", "BRIEF_EVERY_HOURS": "",
            "BRIEF_FROM": "", "BRIEF_TO": "", "BRIEF_DAYS": "daily", "SECTIONS": ""}
ALL_SECTIONS = ("calendar", "weather", "reminders", "overnight")
EVERY_HOURS_FROM, EVERY_HOURS_TO = "07:00", "22:00"
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
GEO_BASE = "https://geocoding-api.open-meteo.com"
WEATHER_BASE = "https://api.open-meteo.com"
FETCH_TIMEOUT = 15
MAX_ICS_BYTES = 5 * 1024 * 1024
MAX_EVENTS_SHOWN = 15
LATEST_MINUTES = 20 * 60        # catch-up cutoff: a "morning" brief is not sent after 20:00 ...
LATEST_AFTER_BRIEF = 60         # ... unless BRIEF_TIME itself is later (then 1 h of grace)
MAX_RRULE_STEPS = 100000
WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
# Outlook/Exchange often write Windows zone names. Only the common ones; unknown names fall back to the user's zone.
WINDOWS_TZ = {
    "UTC": "UTC", "GMT Standard Time": "Europe/London", "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest", "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw", "E. Europe Standard Time": "Europe/Chisinau",
    "GTB Standard Time": "Europe/Bucharest", "FLE Standard Time": "Europe/Kiev",
    "Turkey Standard Time": "Europe/Istanbul", "Russian Standard Time": "Europe/Moscow",
    "Eastern Standard Time": "America/New_York", "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver", "Pacific Standard Time": "America/Los_Angeles",
    "India Standard Time": "Asia/Kolkata", "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo", "AUS Eastern Standard Time": "Australia/Sydney",
    "Arabian Standard Time": "Asia/Dubai", "Israel Standard Time": "Asia/Jerusalem",
}
WMO_CODES = {0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86,
             95, 96, 99}


class ConfigError(Exception):
    pass


class SectionError(Exception):
    """A section could not be produced; the text is shown to the user (no secrets in it)."""


class Note(str):
    """A line that is a note about a section (shown indented)."""


# --- messages (all user-facing text lives in messages/<lang>.json) -----------------------------------

_T = None


def _load_messages():
    code = os.path.dirname(os.path.abspath(__file__))
    m = i18n.load(code)
    pdir = os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.dirname(os.environ.get("AIPB_CONFIG", "")) or code
    user = os.path.join(pdir, "messages.json")  # once installed, the playbook folder is not the code folder
    if os.path.isfile(user):
        m.custom = i18n._read_json(user)
    return m


def t(key: str, **values) -> str:
    global _T
    if _T is None:
        _T = _load_messages()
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


def split_urls(raw: str) -> list:
    return [u for u in re.split(r"[\s,]+", raw or "") if u]


def _hhmm_minutes(name: str, value: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"{name}={value!r} must look like 07:30 (24-hour).")
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_slots(cfg: dict) -> list:
    """The minutes of the day at which a brief is due, ascending. BRIEF_TIMES, or BRIEF_EVERY_HOURS within
    BRIEF_FROM..BRIEF_TO, or the single BRIEF_TIME (always checked, so a typo is never silently ignored)."""
    single = _hhmm_minutes("BRIEF_TIME", cfg["BRIEF_TIME"])
    times, every = cfg["BRIEF_TIMES"].strip(), cfg["BRIEF_EVERY_HOURS"].strip()
    if times and every:
        raise ConfigError("Set only one of BRIEF_TIMES and BRIEF_EVERY_HOURS.")
    if times:
        parts = [p for p in re.split(r"[\s,;]+", times) if p]
        return sorted({_hhmm_minutes("BRIEF_TIMES", p) for p in parts})
    if every:
        if not re.fullmatch(r"\d{1,2}", every) or not 1 <= int(every) <= 12:
            raise ConfigError(f"BRIEF_EVERY_HOURS={every!r} must be a whole number from 1 to 12.")
        lo = _hhmm_minutes("BRIEF_FROM", cfg["BRIEF_FROM"] or EVERY_HOURS_FROM)
        hi = _hhmm_minutes("BRIEF_TO", cfg["BRIEF_TO"] or EVERY_HOURS_TO)
        if hi < lo:
            raise ConfigError("BRIEF_TO must not be earlier than BRIEF_FROM.")
        return list(range(lo, hi + 1, int(every) * 60))
    return [single]


def parse_days(raw: str) -> set:
    v = raw.strip().lower()
    if v in ("", "daily", "all"):
        return set(range(7))
    if v == "weekdays":
        return set(range(5))
    if v == "weekends":
        return {5, 6}
    out = set()
    for p in re.split(r"[\s,;]+", v):
        if not p:
            continue
        if p[:3] not in DAY_NAMES or len(p) > 9:
            raise ConfigError(f"BRIEF_DAYS={raw!r} must be daily, weekdays, weekends or a list like mon,wed,fri.")
        out.add(DAY_NAMES.index(p[:3]))
    return out


def parse_sections(raw: str) -> tuple:
    names = [p for p in re.split(r"[\s,;]+", raw.strip().lower()) if p]
    bad = [n for n in names if n not in ALL_SECTIONS]
    if bad:
        raise ConfigError(f"SECTIONS has unknown part(s) {bad}; use some of: {', '.join(ALL_SECTIONS)}.")
    return tuple(n for n in ALL_SECTIONS if n in names) if names else ALL_SECTIONS


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set daily-brief ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("daily-brief")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(raw: dict, tzname: str = "UTC") -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    channels = route_channels()
    slots = parse_slots(cfg)
    days = parse_days(cfg["BRIEF_DAYS"])
    sections = parse_sections(cfg["SECTIONS"])
    units = cfg["UNITS"].strip().lower()
    if units not in ("metric", "imperial"):
        raise ConfigError("UNITS must be metric or imperial.")
    urls = []
    for i, u in enumerate(split_urls(cfg["CALENDAR_URLS"]), 1):
        if u.lower().startswith("webcal://"):
            u = "https://" + u[9:]
        if urllib.parse.urlsplit(u).scheme not in ("http", "https"):
            raise ConfigError(f"CALENDAR_URLS entry {i} must start with https:// (the value is not shown here).")
        urls.append(u)
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        raise ConfigError(f"TIMEZONE={tzname!r} in core.env is not a known time zone (is the tzdata package installed?).")
    return {"channels": channels, "brief_minutes": slots[0], "slots": slots, "days": days, "sections": sections,
            "city": cfg["WEATHER_CITY"].strip(), "units": units, "ai": on(cfg["BRIEF_AI"]),
            "ai_calendar": on(cfg["BRIEF_AI_INCLUDE_CALENDAR"]), "urls": urls, "tz": tz, "tzname": tzname}


def timezone_name(core_env: dict) -> str:
    name = (core_env.get("TIMEZONE") or "").strip()
    if name:
        return name
    try:
        from aipb import preflight
        return preflight._timezone()
    except Exception:
        return "UTC"


# --- state ------------------------------------------------------------------------------------

def fresh_state() -> dict:
    return {"version": 1, "last_brief": "", "last_brief_at": 0, "pending": None, "geo": {},
            "open_incidents": {}}


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and st.get("version") == 1:
            return {**fresh_state(), **st}
    except (FileNotFoundError, ValueError):
        pass
    return fresh_state()


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


# --- due logic --------------------------------------------------------------------------------

def local(now: float, tz) -> dt.datetime:
    return dt.datetime.fromtimestamp(now, tz)


def slot_window(conf: dict, minutes: int):
    """The slot (minute of day) whose catch-up window holds `minutes`, else None. A slot's window runs to the
    next slot; the last (or only) one runs to the evening cutoff."""
    slots = conf["slots"]
    for i, s0 in enumerate(slots):
        end = slots[i + 1] if i + 1 < len(slots) else max(LATEST_MINUTES, s0 + LATEST_AFTER_BRIEF)
        if s0 <= minutes < end:
            return s0
    return None


def slot_key(day: dt.date, minute: int) -> str:
    return f"{day.isoformat()}T{minute // 60:02d}:{minute % 60:02d}"


def brief_slot(st: dict, conf: dict, now: float):
    """The key of the slot to serve now (what is stored as last_slot once sent), or None when nothing is due.
    The very first run sends at once: with one daily time that counts as the whole day, with several times
    only as the part of the day up to now."""
    t0 = local(now, conf["tz"])
    if not st["last_brief"]:
        return slot_key(t0.date(), t0.hour * 60 + t0.minute if len(conf["slots"]) > 1 else 24 * 60 - 1)
    if t0.weekday() not in conf["days"]:
        return None
    s0 = slot_window(conf, t0.hour * 60 + t0.minute)
    if s0 is None:
        return None
    key = slot_key(t0.date(), s0)
    done = st.get("last_slot") or f"{st['last_brief']}T24:00"  # state from before BRIEF_TIMES: the day was done
    return key if key > done else None


def brief_due(st: dict, conf: dict, now: float) -> bool:
    return brief_slot(st, conf, now) is not None


# --- HTTP ---------------------------------------------------------------------------------------

def http_get(url: str, limit: int = MAX_ICS_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "ai-playbooks-daily-brief/0.1"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too large")
    return data


def why(e: Exception) -> str:
    """Plain reason for a failed fetch. Class names and status codes only: never the address."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403, 404, 410):
            return t("why.refused", code=e.code)
        return t("why.http", code=e.code)
    if isinstance(e, (urllib.error.URLError, OSError, TimeoutError)):
        return t("why.noanswer")
    if isinstance(e, ValueError):
        return t("why.unreadable")
    return t("why.unexpected", error=e.__class__.__name__)


# --- ICS parser ---------------------------------------------------------------------------------
# Small on purpose. Handles line folding, DTSTART as date / UTC / TZID / floating, DTEND or DURATION,
# RRULE FREQ=DAILY|WEEKLY|MONTHLY|YEARLY with INTERVAL/BYDAY/BYMONTHDAY/COUNT/UNTIL, EXDATE, RECURRENCE-ID
# overrides and STATUS:CANCELLED. Anything fancier (BYSETPOS, BYWEEKNO, HOURLY ...) is NOT expanded:
# only the first occurrence is used and the brief says that repeating events may be missing.

class Unsupported(Exception):
    pass


def unfold(text: str) -> list:
    lines = []
    for raw in text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _split_quoted(s: str, sep: str) -> list:
    out, cur, q = [], "", False
    for ch in s:
        if ch == '"':
            q = not q
        if ch == sep and not q:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def parse_line(line: str):
    q = False
    for i, ch in enumerate(line):
        if ch == '"':
            q = not q
        elif ch == ":" and not q:
            break
    else:
        return None
    parts = _split_quoted(line[:i], ";")
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return parts[0].upper(), params, line[i + 1:]


def unescape(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def get_zone(name: str, default):
    name = (name or "").strip().strip('"')
    cands = [name, WINDOWS_TZ.get(name, "")]
    parts = name.strip("/").split("/")
    if len(parts) >= 2:
        cands.append("/".join(parts[-2:]))
    for c in cands:
        if c:
            try:
                return ZoneInfo(c)
            except Exception:
                continue
    return default


def parse_dt(params: dict, value: str, default_tz):
    """date (all-day) or aware datetime."""
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        return dt.date(int(v[0:4]), int(v[4:6]), int(v[6:8]))
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z?)", v)
    if not m:
        raise ValueError("bad date")
    y, mo, d, h, mi, s, z = m.groups()
    tz = UTC if z else get_zone(params.get("TZID", ""), default_tz) if params.get("TZID") else default_tz
    return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0), tzinfo=tz)


def parse_duration(v: str) -> dt.timedelta:
    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        raise ValueError("bad duration")
    sign, w, d, h, mi, s = m.groups()
    td = dt.timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0),
                      seconds=int(s or 0))
    return -td if sign == "-" else td


def key_of(x):
    """Comparable identity of an instance start (EXDATE, RECURRENCE-ID)."""
    return x if type(x) is dt.date else x.astimezone(UTC).timestamp()


class Event:
    __slots__ = ("uid", "summary", "location", "start", "end", "allday", "rrule", "exdates", "recid", "cancelled")


def parse_ics(text: str, default_tz) -> tuple:
    """-> (events, unreadable_count). Never raises on bad content."""
    raw_events, cur, depth_alarm = [], None, 0
    for line in unfold(text):
        p = parse_line(line)
        if not p:
            continue
        name, params, value = p
        if name == "BEGIN":
            if value.upper() == "VEVENT":
                cur = []
            elif cur is not None:
                depth_alarm += 1
        elif name == "END":
            if value.upper() == "VEVENT" and cur is not None:
                raw_events.append(cur)
                cur = None
            elif cur is not None and depth_alarm:
                depth_alarm -= 1
        elif cur is not None and not depth_alarm:
            cur.append((name, params, value))
    events, bad = [], 0
    for props in raw_events:
        try:
            events.append(_event(props, default_tz))
        except Exception:
            bad += 1
    return events, bad


def _event(props: list, default_tz) -> Event:
    first = {}
    ex = []
    for name, params, value in props:
        if name == "EXDATE":
            for part in value.split(","):
                if part.strip():
                    ex.append(key_of(parse_dt(params, part, default_tz)))
        else:
            first.setdefault(name, (params, value))
    e = Event()
    e.uid = first.get("UID", ({}, ""))[1]
    e.summary = unescape(first.get("SUMMARY", ({}, ""))[1]).strip() or t("event.notitle")
    e.location = unescape(first.get("LOCATION", ({}, ""))[1]).strip()
    e.cancelled = first.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED"
    e.start = parse_dt(*first["DTSTART"], default_tz)
    e.allday = type(e.start) is dt.date
    if "DTEND" in first:
        end = parse_dt(*first["DTEND"], default_tz)
    elif "DURATION" in first:
        d = parse_duration(first["DURATION"][1])
        end = e.start + d
    else:
        end = e.start + dt.timedelta(days=1) if e.allday else e.start
    if e.allday and type(end) is not dt.date:
        end = e.start + dt.timedelta(days=1)
    if not e.allday and type(end) is dt.date:
        end = e.start
    if e.allday and end <= e.start:
        end = e.start + dt.timedelta(days=1)
    e.end = end
    e.rrule = None
    if "RRULE" in first:
        e.rrule = dict(kv.split("=", 1) for kv in first["RRULE"][1].split(";") if "=" in kv)
    e.exdates = set(ex)
    e.recid = key_of(parse_dt(*first["RECURRENCE-ID"], default_tz)) if "RECURRENCE-ID" in first else None
    return e


def _byday(rule: dict, freq: str) -> list:
    out = []
    for tok in filter(None, rule.get("BYDAY", "").split(",")):
        m = re.fullmatch(r"([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)", tok.strip())
        if not m:
            raise Unsupported("BYDAY")
        n = int(m.group(1)) if m.group(1) else 0
        if n and freq != "MONTHLY":
            raise Unsupported("BYDAY ordinal")
        out.append((n, WD[m.group(2)]))
    return out


def _month_days(y: int, m: int, rule: dict, start: dt.date, byday: list) -> list:
    last = _cal.monthrange(y, m)[1]
    if rule.get("BYMONTHDAY"):
        days = []
        for t in rule["BYMONTHDAY"].split(","):
            n = int(t)
            d = n if n > 0 else last + 1 + n
            if 1 <= d <= last:
                days.append(d)
        return sorted(set(dt.date(y, m, d) for d in days))
    if byday:
        out = set()
        for n, wd in byday:
            same = [d for d in range(1, last + 1) if dt.date(y, m, d).weekday() == wd]
            if n == 0:
                out.update(dt.date(y, m, d) for d in same)
            else:
                idx = n - 1 if n > 0 else n
                if -len(same) <= idx < len(same):
                    out.add(dt.date(y, m, same[idx]))
        return sorted(out)
    return [dt.date(y, m, start.day)] if start.day <= last else []


def gen_dates(rule: dict, start: dt.date, lo: dt.date, hi: dt.date):
    """Dates (event-local) of the rule from `start` up to `hi`, ascending. `lo` is only a hint that lets
    us skip ahead when no COUNT needs counting from the start."""
    allowed = {"FREQ", "INTERVAL", "BYDAY", "BYMONTHDAY", "COUNT", "UNTIL", "WKST"}
    if set(rule) - allowed:
        raise Unsupported("rule part")
    freq = rule.get("FREQ", "")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise Unsupported("FREQ")
    try:
        interval = int(rule.get("INTERVAL", 1))
    except ValueError:
        raise Unsupported("INTERVAL")
    if interval < 1:
        raise Unsupported("INTERVAL")
    if rule.get("BYMONTHDAY") and freq != "MONTHLY":
        raise Unsupported("BYMONTHDAY")
    byday = _byday(rule, freq)
    if byday and freq == "YEARLY":
        raise Unsupported("BYDAY")
    skip = "COUNT" not in rule
    steps = 0
    if freq == "DAILY":
        k = max(0, (lo - start).days // interval) if skip else 0
        d = start + dt.timedelta(days=k * interval)
        while d <= hi:
            steps += 1
            if steps > MAX_RRULE_STEPS:
                raise Unsupported("too long")
            if not byday or any(d.weekday() == wd for _, wd in byday):
                yield d
            d += dt.timedelta(days=interval)
    elif freq == "WEEKLY":
        wk0 = start - dt.timedelta(days=start.weekday())  # weeks start on Monday (WKST is not read)
        days = sorted({wd for _, wd in byday}) or [start.weekday()]
        k = max(0, ((lo - wk0).days // 7) // interval - 1) if skip else 0
        while True:
            ws = wk0 + dt.timedelta(weeks=k * interval)
            if ws > hi:
                return
            steps += 1
            if steps > MAX_RRULE_STEPS:
                raise Unsupported("too long")
            for wd in days:
                d = ws + dt.timedelta(days=wd)
                if d >= start and d <= hi:
                    yield d
            k += 1
    elif freq == "MONTHLY":
        k = max(0, ((lo.year - start.year) * 12 + lo.month - start.month) // interval - 1) if skip else 0
        while True:
            y, m0 = divmod(start.month - 1 + k * interval, 12)
            y += start.year
            if dt.date(y, m0 + 1, 1) > hi:
                return
            steps += 1
            if steps > MAX_RRULE_STEPS:
                raise Unsupported("too long")
            for d in _month_days(y, m0 + 1, rule, start, byday):
                if start <= d <= hi:
                    yield d
            k += 1
    else:  # YEARLY
        k = max(0, (lo.year - start.year) // interval - 1) if skip else 0
        while True:
            y = start.year + k * interval
            if y > hi.year:
                return
            steps += 1
            if steps > MAX_RRULE_STEPS:
                raise Unsupported("too long")
            try:
                d = dt.date(y, start.month, start.day)
                if start <= d <= hi:
                    yield d
            except ValueError:
                pass
            k += 1


def _until_ok(until, occ_start) -> bool:
    if until is None:
        return True
    if type(until) is dt.date:
        return (occ_start if type(occ_start) is dt.date else occ_start.date()) <= until
    return occ_start.astimezone(UTC) <= until.astimezone(UTC) if type(occ_start) is not dt.date else True


def occurrences(ev: Event, win_start: dt.datetime, win_end: dt.datetime, overrides: set, default_tz) -> tuple:
    """-> (list of (start, end) overlapping the window, complex_flag). win_* are aware datetimes."""
    ws, we = win_start.astimezone(UTC), win_end.astimezone(UTC)
    wdate_lo, wdate_hi = win_start.date(), win_end.date()
    dur = (ev.end - ev.start) if ev.allday else (ev.end.astimezone(UTC) - ev.start.astimezone(UTC))
    span = dur.days + 2 if dur > dt.timedelta(0) else 2
    starts, complex_ = [], False
    if ev.rrule and ev.recid is None:
        try:
            until = None
            if ev.rrule.get("UNTIL"):
                until = parse_dt({}, ev.rrule["UNTIL"], default_tz)
            count = int(ev.rrule["COUNT"]) if ev.rrule.get("COUNT") else None
            base = ev.start if ev.allday else ev.start
            sdate = base if ev.allday else base.date()
            lo = wdate_lo - dt.timedelta(days=span + 1)
            hi = wdate_hi + dt.timedelta(days=1)
            n = 0
            for d in gen_dates(ev.rrule, sdate, lo, hi):
                n += 1
                if count is not None and n > count:
                    break
                s = d if ev.allday else dt.datetime.combine(d, base.time(), tzinfo=base.tzinfo)
                if not _until_ok(until, s):
                    break
                if key_of(s) in ev.exdates or (ev.uid, key_of(s)) in overrides:
                    continue
                starts.append(s)
        except (Unsupported, ValueError):
            complex_ = True
            starts = [ev.start]
    else:
        starts = [ev.start]
    out = []
    for s in starts:
        if ev.allday:
            e = s + (ev.end - ev.start)
            if s < wdate_hi and e > wdate_lo:
                out.append((s, e))
        else:
            su = s.astimezone(UTC)
            eu = su + dur
            if su < we and (eu > ws or (dur == dt.timedelta(0) and su >= ws)):
                out.append((s, eu))
    return out, complex_


def events_on(events: list, day: dt.date, tz, default_tz=None) -> tuple:
    """-> (sorted list of dicts for that local day, complex_count). tz = user's zone."""
    ws = dt.datetime.combine(day, dt.time(0), tzinfo=tz)
    we = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), tzinfo=tz)
    overrides = {(e.uid, e.recid) for e in events if e.recid is not None}
    found, cx = [], 0
    for ev in events:
        if ev.cancelled:
            continue
        occ, c = occurrences(ev, ws, we, overrides, default_tz or tz)
        cx += 1 if c else 0
        for s, e in occ:
            if ev.allday:
                found.append({"allday": True, "start": s, "end": e, "summary": ev.summary,
                              "location": ev.location, "sort": (0, 0, ev.summary)})
            else:
                found.append({"allday": False, "start": s.astimezone(tz), "end": e.astimezone(tz),
                              "summary": ev.summary, "location": ev.location,
                              "sort": (1, s.astimezone(UTC).timestamp(), ev.summary)})
    found.sort(key=lambda x: x["sort"])
    return found, cx


def hhmm(t: dt.datetime) -> str:
    return t.strftime("%H:%M")


def event_line(e: dict, day: dt.date) -> str:
    loc = f" ({e['location'][:60]})" if e["location"] else ""
    if e["allday"]:
        return t("event.allday", title=f"{e['summary']}{loc}")
    s, en = e["start"], e["end"]
    if s.date() < day:
        when = t("event.until", time=hhmm(en))
    elif en == s:
        when = hhmm(s)
    elif en.date() > day:
        when = t("event.from", time=hhmm(s))
    else:
        when = f"{hhmm(s)}-{hhmm(en)}"
    return f"{when} {e['summary']}{loc}"


# --- sections: each returns (lines, ok_note) or raises SectionError -------------------------------------

def section_calendar(conf: dict, today: dt.date, report: dict) -> tuple:
    """-> (lines, structured events today). Raises SectionError if no calendar could be read."""
    events, failures, parsed_any = [], [], False
    bad_total = 0
    many = len(conf["urls"]) > 1
    for i, url in enumerate(conf["urls"], 1):
        label = t("cal.label", n=i) if many else ""
        try:
            data = http_get(url)
        except Exception as e:
            failures.append(f"{label}{why(e)}")
            continue
        text = data.decode("utf-8", "replace")
        if "BEGIN:VCALENDAR" not in text.upper():
            failures.append(f"{label}{t('cal.notcal')}")
            continue
        evs, bad = parse_ics(text, conf["tz"])
        events += evs
        bad_total += bad
        parsed_any = True
    if not parsed_any:
        raise SectionError("; ".join(failures))
    tz = conf["tz"]
    todays, c1 = events_on(events, today, tz)
    lines = []
    tomorrow, c2 = [], 0
    if todays:
        lines += [event_line(e, today) for e in todays[:MAX_EVENTS_SHOWN]]
        if len(todays) > MAX_EVENTS_SHOWN:
            lines.append(t("cal.more", n=len(todays) - MAX_EVENTS_SHOWN))
    else:
        tomorrow, c2 = events_on(events, today + dt.timedelta(days=1), tz)
        if tomorrow:
            lines.append(t("cal.tomorrow", event=event_line(tomorrow[0], today + dt.timedelta(days=1))))
        else:
            lines.append(t("cal.none"))
    notes = failures[:]
    if c1 + c2:
        notes.append(t("cal.complex", n=c1 + c2))
    if bad_total:
        notes.append(t("cal.bad", n=bad_total))
    report["calendar_notes"] = notes
    return lines + [Note(t("note", text=n)) for n in notes], todays


def geocode(conf: dict, st: dict) -> dict:
    g = st.get("geo") or {}
    if g.get("city") == conf["city"] and "lat" in g:
        return g
    base = os.environ.get("DAILY_BRIEF_GEO_BASE", GEO_BASE).rstrip("/")
    q = urllib.parse.urlencode({"name": conf["city"], "count": 1, "language": "en", "format": "json"})
    data = json.loads(http_get(f"{base}/v1/search?{q}", 200000))
    res = (data.get("results") or [])
    if not res:
        raise SectionError(t("wx.nocity", city=repr(conf["city"])))
    r = res[0]
    st["geo"] = {"city": conf["city"], "lat": float(r["latitude"]), "lon": float(r["longitude"]),
                 "label": r.get("name") or conf["city"]}
    return st["geo"]


def section_weather(conf: dict, st: dict, today: dt.date) -> list:
    try:
        g = geocode(conf, st)
        base = os.environ.get("DAILY_BRIEF_WEATHER_BASE", WEATHER_BASE).rstrip("/")
        q = urllib.parse.urlencode({
            "latitude": g["lat"], "longitude": g["lon"], "timezone": "auto", "forecast_days": 1,
            "current": "temperature_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            "hourly": "precipitation_probability",
            "temperature_unit": "fahrenheit" if conf["units"] == "imperial" else "celsius"})
        w = json.loads(http_get(f"{base}/v1/forecast?{q}", 500000))
        d = w["daily"]
        hi, lo = d["temperature_2m_max"][0], d["temperature_2m_min"][0]
        rain = d.get("precipitation_probability_max", [None])[0]
        code = d.get("weather_code", [None])[0]
        cur = (w.get("current") or {}).get("temperature_2m")
        deg = "°F" if conf["units"] == "imperial" else "°C"
    except SectionError:
        raise
    except Exception as e:
        raise SectionError(why(e) if not isinstance(e, (KeyError, IndexError, TypeError, json.JSONDecodeError))
                           else t("wx.format"))
    summary = t(f"wmo.{int(code)}") if code in WMO_CODES else ""
    line = f"{summary + ', ' if summary else ''}{t('wx.range', lo=f'{lo:.0f}', hi=f'{hi:.0f}', deg=deg)}"
    if cur is not None:
        line += " " + t("wx.now", temp=f"{cur:.0f}", deg=deg)
    out = [t("wx.place", place=g["label"], line=line)]
    if rain is not None:
        at = ""
        try:
            hours = w["hourly"]["precipitation_probability"]
            times = w["hourly"]["time"]
            if rain >= 30 and hours:
                i = max(range(len(hours)), key=lambda k: hours[k] or 0)
                at = times[i][11:16]
        except (KeyError, IndexError, TypeError):
            pass
        out.append(t("wx.rain_at", pct=f"{rain:.0f}", time=at) if at else t("wx.rain", pct=f"{rain:.0f}"))
    return out


def parse_due(v, tz):
    s = str(v).strip().replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return dt.date.fromisoformat(s), True
    d = dt.datetime.fromisoformat(s)
    return (d.astimezone(tz) if d.tzinfo else d.replace(tzinfo=tz)), False


def section_reminders(root: str, today: dt.date, tz) -> list | None:
    """None when the file does not exist (another playbook may not be installed): the section is skipped."""
    path = os.path.join(root, "state", "reminders.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise SectionError(t("rem.unreadable"))
    if isinstance(data, dict):
        data = data.get("reminders", [])
    if not isinstance(data, list):
        raise SectionError(t("rem.format"))
    items = []
    for r in data:
        try:
            if not isinstance(r, dict) or r.get("done") or r.get("status") in ("done", "sent", "fired"):
                continue
            due, allday = parse_due(r["due"], tz)
            day = due if allday else due.date()
            if day == today:
                items.append((0 if allday else 1, due if not allday else dt.datetime.min.replace(tzinfo=tz),
                              ("" if allday else hhmm(due) + " ") + str(r.get("text", "")).strip()))
        except (KeyError, ValueError, TypeError):
            continue
    items.sort(key=lambda x: (x[0], x[1], x[2]))
    return [t for _, _, t in items]


BAD = {"critical", "error", "failed", "failing", "problem", "down", "bad", "fail"}
GOOD = {"ok", "good", "fine", "healthy", "up", "all good", "quiet"}


def section_overnight(root: str, st: dict, now: float, tz, self_id: str) -> tuple:
    """-> (lines, problem_count). Raises SectionError if status can't be read at all."""
    try:
        rows = manager.status()
    except Exception as e:
        raise SectionError(t("ov.nostatus", error=e.__class__.__name__))
    problems, notes, checked = [], [], 0
    for r in rows:
        if r.get("id") == self_id:
            continue
        checked += 1
        s = r.get("summary") if isinstance(r.get("summary"), dict) else None
        name = r.get("id", "?")
        if s:
            status = str(s.get("status", "")).strip().lower()
            line = str(s.get("line", "")).strip()
            if status in GOOD and not s.get("stale"):
                continue
            detail = line or status or t("ov.needs_look")
            msg = t("ov.problem" if status in BAD else "ov.warning", name=name, detail=detail)
            if s.get("stale"):
                msg += " " + t("ov.stale")
            problems.append((0 if status in BAD else 1, msg))
        elif r.get("last_rc") not in (None, 0):
            problems.append((0, t("ov.lastfailed", name=name, code=r.get("last_rc"))))
    problems.sort()
    lines = [m for _, m in problems]
    # incidents: best effort, from the files other playbooks keep
    since = max(st.get("last_brief_at") or 0, now - 24 * 3600)
    open_now = {}
    for path in sorted(glob.glob(os.path.join(root, "playbooks", "*", "incidents.json"))):
        pid = os.path.basename(os.path.dirname(path))
        if pid == self_id:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                incs = json.load(f).get("incidents", {})
            for key, inc in incs.items():
                if inc.get("announced") and inc.get("status", "open") == "open":
                    open_now[f"{pid}:{key}"] = (inc.get("title") or key, float(inc.get("opened_at") or 0))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    for k, (title, opened) in sorted(open_now.items(), key=lambda kv: kv[1][1]):
        if opened >= since:
            notes.append(t("ov.opened", time=hhmm(local(opened, tz)), title=title))
        else:
            lo = local(opened, tz)
            notes.append(t("ov.since", when=f"{lo.strftime('%d')} {t(f'month_short.{lo.month}')} {lo.strftime('%H:%M')}",
                           title=title))
    for k, title in (st.get("open_incidents") or {}).items():
        if k not in open_now:
            notes.append(t("ov.resolved", title=title))
    st["open_incidents"] = {k: v[0] for k, v in open_now.items()}
    lines += notes
    if not lines:
        lines = [t("ov.quiet_one" if checked == 1 else "ov.quiet_many", n=checked) if checked else t("ov.quiet")]
    return lines, len(problems)


# --- AI polish -------------------------------------------------------------------------------------

def ai_priorities(conf: dict, facts: dict) -> tuple:
    """-> (text, reason). Never raises."""
    try:
        prompt = ai.prompt_template(
            "Pick the 3 most important things for the owner's day from this morning brief.", facts,
            "Reply with exactly 3 numbered lines (1. 2. 3.), each under 100 characters. Plain text only. "
            "Use only the facts given; do not invent items.")
        r = ai.ask(prompt, source="daily-brief")
        if not r.ok:
            return "", r.reason or "no answer"
        lines = [ln.strip() for ln in r.text.splitlines() if ln.strip()][:4]
        return "\n".join(ln[:160] for ln in lines)[:600], ""
    except Exception as e:
        return "", f"error ({e.__class__.__name__})"


# --- building the message ---------------------------------------------------------------------------

def date_text(d: dt.date) -> str:
    return t("date.format", weekday=t(f"weekday.{d.weekday()}"), day=d.day, month=t(f"month.{d.month}"))


def scrub(text: str, secret_values: list) -> str:
    for s in secret_values:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    return text


def days_text(conf: dict) -> str:
    d = conf["days"]
    if d == set(range(5)):
        return t("days.weekdays")
    if d == {5, 6}:
        return t("days.weekends")
    if len(d) == 7:
        return t("days.daily")
    return t("days.list", list=", ".join(t(f"weekday_short.{i}") for i in sorted(d)))


def build_brief(conf: dict, st: dict, now: float, root: str, first: bool, secret_values: list,
                slot: str = "") -> dict:
    today = local(now, conf["tz"]).date()
    sections, report, facts = [], {"ok": [], "failed": []}, {}

    def add(key, lines):
        sections.append(f"{t('section.' + key)}\n" + "\n".join(f"  {ln}" if isinstance(ln, Note) else f"- {ln}"
                                                                for ln in lines))

    def fail(key, err):
        report["failed"].append(key)
        sections.append(f"{t('section.' + key)}\n- {t('unavailable.' + key, error=err)}")

    want = conf["sections"]
    cal_events = []
    if conf["urls"] and "calendar" in want:
        try:
            lines, cal_events = section_calendar(conf, today, report)
            add("calendar", lines)
            report["ok"].append("calendar")
        except SectionError as e:
            fail("calendar", str(e))
    if conf["city"] and "weather" in want:
        try:
            lines = section_weather(conf, st, today)
            add("weather", lines)
            report["ok"].append("weather")
            facts["weather"] = " ".join(lines)
        except SectionError as e:
            fail("weather", str(e))
    if "reminders" in want:
        try:
            rem = section_reminders(root, today, conf["tz"])
            if rem is not None:
                report["ok"].append("reminders")
                add("reminders", rem or [t("rem.none")])
                facts["reminders"] = rem
        except SectionError as e:
            fail("reminders", str(e))
    if "overnight" in want:
        try:
            lines, nprob = section_overnight(root, st, now, conf["tz"], "daily-brief")
            add("overnight", lines)
            report["ok"].append("overnight")
            facts["overnight"] = lines
        except SectionError as e:
            fail("overnight", str(e))

    top = ""
    if conf["ai"]:
        facts["date"] = date_text(today)
        if conf["ai_calendar"]:
            facts["calendar"] = [event_line(e, today) for e in cal_events[:MAX_EVENTS_SHOWN]]
        else:
            facts["calendar"] = f"{len(cal_events)} event(s) today (details withheld)"
        text, reason = ai_priorities(conf, facts)
        if text:
            top = t("ai.heading") + "\n" + text
            report["ok"].append("ai")
        else:
            report["failed"].append("ai")
            sections.append(t("ai.unavailable", reason=reason))
    body = "\n\n".join(([top] if top else []) + sections) or t("brief.empty")
    if first:
        times = ", ".join(f"{m // 60:02d}:{m % 60:02d}" for m in conf["slots"])
        body += "\n\n" + (t("brief.first_times", times=times, days=days_text(conf)) if len(conf["slots"]) > 1 or
                           len(conf["days"]) < 7 else t("brief.first", time=times))
    body = scrub(body, secret_values)
    return {"title": t("brief.title", date=date_text(today)), "body": body, "severity": "info",
            "date": today.isoformat(), "slot": slot, "report": report}


def deliver(conf: dict, msg: dict) -> bool:
    try:
        res = notify.send(conf["channels"], msg["title"], msg["body"], msg["severity"], source="daily-brief")
    except Exception as e:
        print(f"notify failed: {getattr(e, 'message', e.__class__.__name__)}")
        return False
    print("notify", msg["severity"], res)
    return notify.delivered(res)


# --- main ---------------------------------------------------------------------------------------------

def main() -> int:
    if notify is None:
        print("error: the aipb core library is not available; run this through `aipb run daily-brief`.")
        return 1
    global _T
    _T = None  # read the language and the user's own wording afresh for this run
    try:
        return _run()
    finally:
        _T = None


def _run() -> int:
    now = float(os.environ["DAILY_BRIEF_NOW"]) if os.environ.get("DAILY_BRIEF_NOW") else time.time()
    secrets = read_env(os.environ.get("AIPB_SECRETS", ""))
    raw = {**read_env(os.environ["AIPB_CONFIG"]), **{k: v for k, v in secrets.items() if v}}
    core_env = read_env(os.environ.get("AIPB_CORE_ENV", ""))
    try:
        conf = load_config(raw, timezone_name(core_env))
    except ConfigError as e:
        print(f"config error: {e}")
        return 1
    secret_values = [v for v in secrets.values() if len(v) >= 4] + conf["urls"]
    root = os.environ.get("AIPB_ROOT") or layout.find_root() or ""
    state_path = os.environ["AIPB_STATE"]
    st = load_state(state_path)
    today = local(now, conf["tz"]).date().isoformat()
    rc = 0

    pend = st["pending"]
    if pend:
        if pend.get("date") != today:
            print("dropping an undelivered brief from an earlier day")
            st["pending"] = None
        elif deliver(conf, pend):
            st["pending"] = None
            st["last_brief_at"] = now
        else:
            rc = 2
    slot = None if st["pending"] else brief_slot(st, conf, now)
    if slot:
        first = not st["last_brief"]
        msg = build_brief(conf, st, now, root, first, secret_values, slot)
        rep = msg["report"]
        print(f"brief built: sections ok={rep['ok']} failed={rep['failed']}")
        st["last_brief"] = msg["date"]  # this time counts as done even if sending fails below
        st["last_slot"] = slot
        save_state(state_path, st)
        if deliver(conf, msg):
            st["last_brief_at"] = now
        else:
            st["pending"] = {"date": msg["date"], "title": msg["title"], "body": msg["body"],
                             "severity": "info"}
            rc = 2
    save_state(state_path, st)
    return rc


if __name__ == "__main__":
    sys.exit(main())
