"""Reminders: a small list of "tell me at <time>" notes, kept in <root>/state/reminders.json.

Used by `aipb remind ...` and by the `reminders` playbook (which delivers them). daily-brief may read the file.
No natural-language parsing lives here: the assistant turns "tomorrow 9am" into an explicit time in the
conversation (see the playbook's SKILL.md). This module only understands explicit times:
  * ISO 8601 with an offset ("2026-12-24T09:00:00+01:00"),
  * a wall-clock time in the user's timezone ("2026-12-24 09:00"),
  * a duration ("90m", "2h", "1d", "1h30m") counted from now.

Timezone: TIMEZONE in config/core.env (an IANA name such as Europe/Berlin). Repeats keep the wall-clock time
across daylight saving changes ("daily at 09:00" stays 09:00). A time that does not exist (spring gap) moves
forward by the gap; an ambiguous one (autumn) means the first occurrence.

File: a JSON list of {"id","text","due","repeat","created","snoozed_until"}; repeating entries also carry
"anchor" (the wall-clock time they were set for, so "monthly on the 31st" is not lost after February).
Atomic writes, 0600, at most MAX_REMINDERS entries. Test hook: REMINDERS_NOW (epoch seconds or ISO).
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os
import re
import secrets

from . import i18n, layout
from .layout import Layout
from .util import AipbError, atomic_write, file_lock, read_env

MAX_REMINDERS = 500
MAX_TEXT = 300
MAX_FILE_BYTES = 1024 * 1024
MAX_SNOOZE_MINUTES = 60 * 24 * 366
MAX_AHEAD_DAYS = 366 * 5
PAST_GRACE = dt.timedelta(minutes=2)       # "in 0 minutes" is fine; "last Tuesday" is a mistake
REPEATS = ("daily", "weekly", "monthly", "weekdays")
_EVERY = re.compile(r"every:(\d{1,4})([mhd])$")
_DURATION = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?$")
_UTC = dt.timezone.utc
_list = list  # this module defines list(); keep the builtin reachable


# --- time ------------------------------------------------------------------------------------------

def now() -> dt.datetime:
    """Current time as an aware UTC datetime; REMINDERS_NOW overrides it (tests)."""
    raw = os.environ.get("REMINDERS_NOW", "").strip()
    if raw:
        try:
            if re.fullmatch(r"\d+(\.\d+)?", raw):
                return dt.datetime.fromtimestamp(float(raw), _UTC)
            t = dt.datetime.fromisoformat(raw)
            return (t if t.tzinfo else t.replace(tzinfo=_UTC)).astimezone(_UTC)
        except ValueError:
            raise AipbError(f"REMINDERS_NOW={raw!r} is not a time.")
    return dt.datetime.now(_UTC)


def timezone_name(root: str | None = None) -> str:
    root = root or layout.find_root()
    return (read_env(Layout(root).core_env).get("TIMEZONE", "").strip() if root else "") or "UTC"


def tz(root: str | None = None) -> dt.tzinfo:
    """The user's timezone. An unknown name falls back to the server's current offset (not DST-aware)."""
    name = timezone_name(root)
    try:
        import zoneinfo
        return zoneinfo.ZoneInfo(name)
    except Exception:
        return dt.datetime.now().astimezone().tzinfo or _UTC


def at_wall(naive: dt.datetime, zone: dt.tzinfo) -> dt.datetime:
    """A wall-clock time in `zone` as an aware datetime. Gap -> moved forward; ambiguous -> first occurrence."""
    naive = naive.replace(tzinfo=None, fold=0)
    return naive.replace(tzinfo=zone).astimezone(_UTC).astimezone(zone)


def parse_time(text, zone: dt.tzinfo):
    """Explicit time -> (aware datetime in zone, naive wall-clock time the user meant)."""
    if isinstance(text, dt.datetime):
        t = text
    else:
        s = str(text).strip().replace(" ", "T", 1) if re.match(r"\d{4}-\d\d-\d\d \d", str(text).strip()) else str(text).strip()
        try:
            t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            raise AipbError(f"Cannot read the time {text!r}.",
                            'Use an explicit time like "2026-12-24 09:00" or 2026-12-24T09:00:00+01:00.')
    if t.tzinfo is None:
        return at_wall(t, zone), t.replace(second=0, microsecond=0)
    local = t.astimezone(zone)
    return local, local.replace(tzinfo=None, second=0, microsecond=0)


def parse_in(text: str, zone: dt.tzinfo, base: dt.datetime | None = None) -> dt.datetime:
    """'90m', '2h', '1d', '1h30m' -> aware time. Days count as calendar days (same wall-clock time)."""
    m = _DURATION.match(text.strip().lower().replace(" ", ""))
    if not text.strip() or not m or not any(m.groups()):
        raise AipbError(f"Cannot read the duration {text!r}.", "Use 90m, 2h, 1d or 1h30m.")
    d, h, mi = (int(x or 0) for x in m.groups())
    if d * 1440 + h * 60 + mi > MAX_AHEAD_DAYS * 1440:
        raise AipbError("That is more than 5 years ahead.", "Check the number.")
    start = (base or now()).astimezone(zone)
    if d:
        wall = start.replace(tzinfo=None) + dt.timedelta(days=d)
        start = at_wall(wall, zone)
    return (start + dt.timedelta(hours=h, minutes=mi)).astimezone(zone)


def _iso(t: dt.datetime) -> str:
    return t.replace(microsecond=0).isoformat()


def _load_dt(s) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(s)
        return t if t.tzinfo else t.replace(tzinfo=_UTC)
    except (TypeError, ValueError):
        return None


# --- repeats ---------------------------------------------------------------------------------------

def check_repeat(repeat) -> str | None:
    if repeat in (None, "", "none"):
        return None
    if repeat in REPEATS:
        return repeat
    m = _EVERY.match(str(repeat))
    if m and int(m.group(1)) >= 1:
        if m.group(2) == "m" and int(m.group(1)) < 5:
            raise AipbError("Repeating more often than every 5 minutes is not allowed.", "Use every:5m or longer.")
        return str(repeat)
    raise AipbError(f"Unknown repeat {repeat!r}.",
                    "Use daily, weekly, monthly, weekdays, or every:<N>m / every:<N>h / every:<N>d.")


def _add_months(year: int, month: int, k: int) -> tuple:
    i = year * 12 + (month - 1) + k
    return i // 12, i % 12 + 1


def next_after(rec: dict, after: dt.datetime, zone: dt.tzinfo) -> dt.datetime | None:
    """First occurrence of a repeating reminder strictly after `after` (never earlier than its next step)."""
    rep = rec.get("repeat")
    due = _load_dt(rec.get("due"))
    if not rep or due is None:
        return None
    local_due = due.astimezone(zone)
    anchor = None
    try:
        anchor = dt.datetime.fromisoformat(rec["anchor"])
    except (KeyError, TypeError, ValueError):
        pass
    wall = anchor or local_due.replace(tzinfo=None)
    m = _EVERY.match(rep)
    if m and m.group(2) in "mh":
        step = dt.timedelta(minutes=int(m.group(1)) * (60 if m.group(2) == "h" else 1))
        k = max(1, int((after - due) // step) + 1)
        return (due + k * step).astimezone(zone)

    d0 = local_due.date()
    if rep == "monthly":
        def cand(k):
            y, mo = _add_months(d0.year, d0.month, k)
            return dt.date(y, mo, min(wall.day, calendar.monthrange(y, mo)[1]))
        jump = max(1, (after.astimezone(zone).year * 12 + after.astimezone(zone).month) - (d0.year * 12 + d0.month) - 1)
    elif rep == "weekdays":
        def cand(k):  # k-th weekday after d0
            d, n = d0, 0
            while n < k:
                d += dt.timedelta(days=1)
                n += d.weekday() < 5
            return d
    else:
        step_days = 7 if rep == "weekly" else (int(m.group(1)) if m else 1)

        def cand(k):
            return d0 + dt.timedelta(days=step_days * k)
        jump = max(1, (after.astimezone(zone).date() - d0).days // step_days - 1)
    if rep == "weekdays":  # skip whole weeks quickly (5 weekdays per 7 days)
        jump = max(1, ((after.astimezone(zone).date() - d0).days // 7 - 1) * 5)
    k = jump
    for _ in range(100000):
        t = at_wall(dt.datetime.combine(cand(k), wall.time()), zone)
        if t > after:
            return t
        k += 1
    return None


# --- storage ---------------------------------------------------------------------------------------

def _layout() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed on this server.", "Run `aipb preflight`, then `aipb init`.")
    return Layout(root)


def path(root: str | None = None) -> str:
    return (Layout(root) if root else _layout()).p("state", "reminders.json")


def _read(p: str) -> _list:
    try:
        if os.path.getsize(p) > MAX_FILE_BYTES:
            raise AipbError(f"{p} is unexpectedly large.", "Look at it before changing anything; do not delete it blindly.")
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except ValueError:
        raise AipbError(f"{p} is damaged (not valid JSON).",
                        "Reminders are NOT overwritten. Ask the user; a copy of the text can be recovered by reading the file.")
    if not isinstance(data, _list):
        raise AipbError(f"{p} has an unexpected format.", "Reminders are not overwritten.")
    return data


def _write(p: str, items: _list) -> None:
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    atomic_write(p, json.dumps(items, indent=2, ensure_ascii=False) + "\n", 0o600)


class _Store:
    """Locked read-modify-write. The root lock is held only for the few milliseconds of an edit."""

    def __init__(self, root: str | None):
        self.L = Layout(root) if root else _layout()
        self.p = self.L.p("state", "reminders.json")

    def __enter__(self):
        self._lock = file_lock(self.L.lock)
        self._lock.__enter__()
        self.items = _read(self.p)
        return self

    def save(self):
        _write(self.p, self.items)

    def __exit__(self, *a):
        return self._lock.__exit__(*a)


def _clean_text(text: str) -> str:
    t = " ".join(str(text or "").split())
    if not t:
        raise AipbError("A reminder needs some text.")
    if len(t) > MAX_TEXT:
        raise AipbError(f"The text is too long ({len(t)} characters, max {MAX_TEXT}).", "Shorten it.")
    return t


def _find(items: _list, rid: str) -> dict:
    hits = [r for r in items if isinstance(r, dict) and r.get("id") == rid]
    if not hits:
        raise AipbError(f"No reminder with id {rid!r}.", "See `aipb remind list`.")
    return hits[0]


def effective(rec: dict) -> dt.datetime | None:
    """When this reminder should go out: the snooze time if set, else its due time."""
    return _load_dt(rec.get("snoozed_until")) or _load_dt(rec.get("due"))


# --- public API ------------------------------------------------------------------------------------

def add(text: str, due, repeat=None, root: str | None = None, _now: dt.datetime | None = None) -> dict:
    """Add a reminder. `due`: ISO text with offset, a wall-clock text/naive datetime (user's timezone), or an
    aware datetime. Returns the stored entry."""
    text = _clean_text(text)
    rep = check_repeat(repeat)
    zone = tz(root)
    local, wall = parse_time(due, zone)
    t = _now or now()
    if local < t - PAST_GRACE:
        raise AipbError(f"{local.strftime('%Y-%m-%d %H:%M')} is in the past.", "Check the date and year, then add it again.")
    if local > t + dt.timedelta(days=MAX_AHEAD_DAYS):
        raise AipbError("That is more than 5 years ahead.", "Check the year.")
    if rep == "weekdays" and local.weekday() >= 5:
        raise AipbError(f"{local.strftime('%A %Y-%m-%d')} is a weekend day, but 'weekdays' repeats Monday to Friday.",
                        "Pick a weekday for the first one.")
    rec = {"id": "", "text": text, "due": _iso(local), "repeat": rep, "created": _iso(t.astimezone(zone)),
           "snoozed_until": None}
    if rep:
        rec["anchor"] = wall.isoformat()
    with _Store(root) as st:
        if len(st.items) >= MAX_REMINDERS:
            raise AipbError(f"There are already {MAX_REMINDERS} reminders.", "Remove old ones with `aipb remind rm <id>`.")
        used = {r.get("id") for r in st.items if isinstance(r, dict)}
        rec["id"] = next(i for i in (secrets.token_hex(3) for _ in range(1000)) if i not in used)
        st.items.append(rec)
        st.save()
    return rec


def list(upcoming: bool = True, root: str | None = None, _now: dt.datetime | None = None) -> _list:  # noqa: A001
    """Reminders ordered by when they go out. upcoming=True: only those not yet due; False: every stored one
    (including overdue ones that could not be delivered yet)."""
    t = _now or now()
    out = []
    for r in _read(path(root)):
        e = effective(r) if isinstance(r, dict) and r.get("id") and r.get("text") else None
        if e is not None and (not upcoming or e > t):
            out.append((e, r))
    return [r for _, r in sorted(out, key=lambda x: (x[0], x[1]["id"]))]


def remove(rid: str, root: str | None = None) -> dict:
    with _Store(root) as st:
        rec = _find(st.items, rid)
        st.items.remove(rec)
        st.save()
    return rec


def snooze(rid: str, minutes: int, root: str | None = None, _now: dt.datetime | None = None) -> dict:
    """Postpone this one delivery by `minutes`, counted from now, or from its due time if that is still ahead
    (snoozing a future reminder never makes it earlier). A repeat keeps its normal schedule afterwards."""
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        raise AipbError("Minutes must be a whole number.")
    if not 1 <= minutes <= MAX_SNOOZE_MINUTES:
        raise AipbError(f"Minutes must be between 1 and {MAX_SNOOZE_MINUTES}.")
    t = (_now or now())
    with _Store(root) as st:
        rec = _find(st.items, rid)
        base = max(t, _load_dt(rec.get("due")) or t)
        rec["snoozed_until"] = _iso((base + dt.timedelta(minutes=minutes)).astimezone(tz(root)))
        st.save()
    return rec


def due(now_: dt.datetime | None = None, root: str | None = None) -> _list:
    """Reminders that should go out at `now_` (oldest first), including overdue ones."""
    t = now_ or now()
    out = []
    for r in _read(path(root)):
        e = effective(r) if isinstance(r, dict) and r.get("id") and r.get("text") else None
        if e is not None and e <= t:
            out.append((e, r))
    return [r for _, r in sorted(out, key=lambda x: (x[0], x[1]["id"]))]


def mark_sent(rid: str, root: str | None = None, _now: dt.datetime | None = None):
    """The reminder was delivered. One-off: removed. Repeating: moves to its next occurrence after now.
    Returns the updated entry (or None when it was a one-off or already gone)."""
    t = _now or now()
    zone = tz(root)
    with _Store(root) as st:
        try:
            rec = _find(st.items, rid)
        except AipbError:
            return None
        nxt = next_after(rec, t, zone) if rec.get("repeat") else None
        if nxt is None:
            st.items.remove(rec)
            result = None
        else:
            rec["due"], rec["snoozed_until"] = _iso(nxt), None
            result = rec
        st.save()
    return result


# --- wording ---------------------------------------------------------------------------------------
# The words come from the reminders playbook's catalog (messages/<lang>.json, in the language of core.env,
# plus the user's own messages.json) when it is installed. Without it, or for a missing key, English.

_EN = {
    "dur.days": "{n} days", "dur.hours": "{n} h", "dur.minutes": "{n} min",
    "time.format": "{weekday} {day} {month} {year}, {clock}",
    "repeat.minute": "every minute", "repeat.minutes": "every {n} minutes", "repeat.hour": "every hour",
    "repeat.hours": "every {n} hours", "repeat.day": "every day", "repeat.days": "every {n} days",
    "repeat.daily": "every day", "repeat.weekly": "every week", "repeat.monthly": "every month",
    "repeat.weekdays": "Monday to Friday",
    "msg.due": "Due {time}.", "msg.overdue": "It was due {time} (overdue by {late}).",
    "msg.repeats": "Repeats {repeat}.", "msg.repeats_next": "Repeats {repeat}; next: {next}.",
    "summary.cannot_run": "reminders cannot run (see logs/run.log)",
    "summary.undelivered": "{n} reminder(s) could not be delivered yet, retrying every minute",
    "summary.none": "no reminders pending", "summary.pending": "{n} pending",
    "summary.pending_next": "{n} pending, next {next}",
    "msg.snooze": "To snooze: tell the assistant in a session, or run `aipb remind snooze {id} 60`.",
}
_EN_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_EN_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
for _i, _n in enumerate(_EN_DAYS):
    _EN[f"weekday_short.{_i}"] = _n
for _i, _n in enumerate(_EN_MONTHS, 1):
    _EN[f"month_short.{_i}"] = _n


def _catalog(root: str | None = None):
    """The installed reminders playbook's messages, or None (then English is used)."""
    try:
        root = root or layout.find_root()
        if not root:
            return None
        L = Layout(root)
        pdir = L.pb("reminders")
        if not os.path.isdir(os.path.join(pdir, "code", "messages")):
            return None
        m = i18n.load(os.path.join(pdir, "code"), i18n.language(L.core_env))
        m.custom = i18n._read_json(os.path.join(pdir, "messages.json"))  # the user's own wording lives outside code/
        return m
    except Exception:
        return None


def word(key: str, cat=None, **values) -> str:
    """One piece of wording. `cat`: a catalog from _catalog() (pass it when formatting many pieces)."""
    cat = cat if cat is not None else _catalog()
    out = cat(key, **values) if cat is not None else key
    if out != key:
        return out
    try:
        return _EN[key].format(**values)
    except (KeyError, IndexError):
        return key


def human_duration(seconds: float, cat=None) -> str:
    s = max(0, int(seconds))
    if s >= 2 * 86400:
        return word("dur.days", cat, n=s // 86400)
    if s >= 3600:
        return word("dur.hours", cat, n=s // 3600)
    return word("dur.minutes", cat, n=max(1, s // 60))


def describe_time(t: dt.datetime, zone: dt.tzinfo, cat=None) -> str:
    local = t.astimezone(zone)
    cat = cat if cat is not None else _catalog()
    return word("time.format", cat, weekday=word(f"weekday_short.{local.weekday()}", cat), day=local.day,
                month=word(f"month_short.{local.month}", cat), year=local.strftime("%Y"),
                clock=local.strftime("%H:%M %Z")).strip()


def describe_repeat(rep, cat=None) -> str:
    if not rep:
        return ""
    cat = cat if cat is not None else _catalog()
    m = _EVERY.match(rep)
    if m:
        unit = {"m": "minute", "h": "hour", "d": "day"}[m.group(2)]
        n = int(m.group(1))
        return word(f"repeat.{unit}s", cat, n=n) if n != 1 else word(f"repeat.{unit}", cat)
    return word(f"repeat.{rep}", cat) if rep in REPEATS else rep
