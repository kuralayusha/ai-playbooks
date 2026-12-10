"""Timeline C5 and the diary (DESIGN.md §24): one append-only log of "things that happened", by day.

The assistant turns the user's words into explicit times; this module only validates and stores them. It never
reads natural language. Used by `aipb diary ...`, `aipb timeline emit ...`, the `diary` playbook and by other
skills (notes, ...) that write into the log.

Storage: <root>/state/timeline/YYYY-MM.jsonl (by calendar date), one JSON record per line, appended under a lock
with fsync (a torn last line is skipped on read). An edit appends the next `rev` of the same id; a cancel is a
rev with `cancelled: true`. Nothing is rewritten, so nothing is lost by a crash. Files are 0600.

Record: {id, rev, type: entry|close, date, day, text, category, time_kind: range|point|part|none, start, end,
part, crosses_midnight, tz, time_basis: stated|derived|estimated|none, source, ref, key, created_at, cancelled}
`date` is the calendar date, `day` the day it belongs to (an entry before DAY_START belongs to the day before).

Settings come from the diary playbook's config.env (DAY_START, ACCEPT_SOURCES, CATEGORIES, RETENTION_DAYS);
without the diary installed `emit` stores nothing. No health, sleep or mood data (DESIGN.md §24.1).
"""
from __future__ import annotations

import datetime as dt
import glob
import hashlib
import json
import os
import re
import secrets

from . import layout, quiet
from .layout import Layout
from .util import AipbError, file_lock, read_env

DIARY = "diary"
KINDS = ("range", "point", "part", "none")
BASES = ("stated", "derived", "estimated", "none")
PARTS = ("morning", "afternoon", "evening", "night")
PART_ORDER = {p: i for i, p in enumerate(PARTS)}
STARTER_CATEGORIES = ("work", "coding", "learning", "sport", "meals", "social", "errands", "travel", "leisure",
                      "chores", "idea", "thought", "plan", "other")
DEFAULTS = {"DAY_START": "05:00", "ACCEPT_SOURCES": "user,notes,reminders", "RETENTION_DAYS": "",
            "CATEGORIES": ",".join(STARTER_CATEGORIES)}
MAX_TEXT = 1000
FUTURE_GRACE = dt.timedelta(minutes=5)
_CAT = re.compile(r"^[a-z0-9][a-z0-9-]{0,24}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SRC = re.compile(r"^[a-z0-9][a-z0-9.-]{0,30}$")


def _layout() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed.", "Run `aipb init` first.")
    return Layout(root)


def directory(L: Layout) -> str:
    return L.p("state", "timeline")


def installed(L: Layout) -> bool:
    return os.path.isdir(L.pb(DIARY, "code"))


def settings(L: Layout) -> dict:
    s = {**DEFAULTS, **{k: v.strip() for k, v in read_env(L.pb(DIARY, "config.env")).items() if v.strip() != ""}}
    s["accept"] = [x.strip() for x in s["ACCEPT_SOURCES"].split(",") if x.strip()]
    s["categories"] = [x.strip() for x in s["CATEGORIES"].split(",") if x.strip()]
    s["day_start"] = quiet.fmt(quiet.parse_hhmm(s["DAY_START"]))
    s["retention_days"] = int(s["RETENTION_DAYS"]) if s["RETENTION_DAYS"].isdigit() else 0
    env = read_env(L.core_env)
    s["tz"] = env.get("TIMEZONE", "")
    return s


def now_local(L: Layout, now=None) -> dt.datetime:
    return quiet.local(quiet.to_dt(now), settings(L)["tz"])


def _hhmm(text: str | None) -> str | None:
    if text in (None, ""):
        return None
    return quiet.fmt(quiet.parse_hhmm(text))


def _date(text: str | None, today: dt.date) -> str:
    if text in (None, "", "today"):
        return today.isoformat()
    if text == "yesterday":
        return (today - dt.timedelta(days=1)).isoformat()
    if not _DATE.match(text):
        raise AipbError(f"{text!r} is not a date.", "Use YYYY-MM-DD (the assistant works out the date from the calendar).")
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        raise AipbError(f"{text!r} is not a real date.")


def day_of(date: str, first: str | None, day_start: str) -> str:
    """The day an entry at `first` (HH:MM or None) on calendar `date` belongs to: before DAY_START it is the day before."""
    if first and quiet.parse_hhmm(first) < quiet.parse_hhmm(day_start):
        return (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    return date


# --- storage ---------------------------------------------------------------------------------

def _files(L: Layout) -> list:
    return sorted(glob.glob(os.path.join(directory(L), "????-??.jsonl")))


def _append(L: Layout, rec: dict) -> None:
    d = directory(L)
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, rec["date"][:7] + ".jsonl")
    with file_lock(os.path.join(d, ".lock")):
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":  # a crash left half a line: start a fresh one
                os.write(fd, b"\n")
            os.write(fd, (json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)


def _all_revs(L: Layout) -> list:
    out = []
    for p in _files(L):
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue  # a torn last line after a crash
                if isinstance(r, dict) and "id" in r and "rev" in r:
                    out.append(r)
    return out


def current(L: Layout) -> dict:
    """{id: latest record}, cancelled ones included."""
    latest = {}
    for r in _all_revs(L):
        if r["id"] not in latest or r["rev"] >= latest[r["id"]]["rev"]:
            latest[r["id"]] = r
    return latest


def active(L: Layout, day: str | None = None) -> list:
    rows = [r for r in current(L).values() if not r.get("cancelled") and r.get("type") == "entry"]
    if day:
        rows = [r for r in rows if r["day"] == day]
    return sorted(rows, key=_order)


def _order(r: dict) -> tuple:
    if r["time_kind"] in ("range", "point"):
        return (0, r.get("start") or r.get("end") or "", r["created_at"])
    if r["time_kind"] == "part":
        return (1, PART_ORDER.get(r.get("part"), 9), r["created_at"])
    return (2, "", r["created_at"])


# --- validation ------------------------------------------------------------------------------

def _resolve_time(start, end, part, basis) -> dict:
    start, end = _hhmm(start), _hhmm(end)
    if part is not None and part not in PARTS:
        raise AipbError(f"Part of day must be one of {', '.join(PARTS)}.", "A vague 'afternoon' is kept as a part, not turned into a clock time.")
    if part and (start or end):
        raise AipbError("Give a clock time or a part of the day, not both.")
    if start and end:
        kind = "range"
    elif start or end:
        kind = "point"
    elif part:
        kind = "part"
    else:
        kind = "none"
    crosses = False
    if kind == "range" and end < start:
        if quiet.parse_hhmm(start) >= 18 * 60 and quiet.parse_hhmm(end) <= 6 * 60:  # evening into the small hours
            crosses = True
        else:
            raise AipbError(f"The end ({end}) is before the start ({start}).",
                            "Only an evening start (18:00 or later) with an end up to 06:00 counts as going past midnight; "
                            "otherwise correct the times.")
    if basis is None:
        basis = "none" if kind == "none" else "stated"
    if basis not in BASES:
        raise AipbError(f"Time basis must be one of {', '.join(BASES)}.",
                        "stated = the user said it; derived = worked out from the entry before; estimated = a guess.")
    if kind == "none" and basis != "none":
        raise AipbError("An entry without a time cannot have a time basis.", "Leave --basis out, or give the time.")
    if kind != "none" and basis == "none":
        raise AipbError("A time needs a basis: stated, derived or estimated.")
    return {"time_kind": kind, "start": start, "end": end, "part": part, "crosses_midnight": crosses, "time_basis": basis}


def _check_text(text: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        raise AipbError("The entry has no text.")
    if len(text) > MAX_TEXT:
        raise AipbError(f"The text is longer than {MAX_TEXT} characters.", "Shorten it; keep what matters.")
    return text


def _check_category(S: dict, cat: str) -> str:
    cat = (cat or "other").strip().lower()
    if not _CAT.match(cat):
        raise AipbError(f"Invalid category {cat!r}.", "Use a-z, 0-9 and '-'.")
    if S["categories"] and cat not in S["categories"]:
        raise AipbError(f"{cat!r} is not one of your categories.",
                        f"Yours: {', '.join(S['categories'])}. Add one with `aipb diary categories add <name>`.")
    return cat


def _key(rec: dict) -> str:
    raw = "|".join(str(rec.get(k) or "") for k in ("date", "text", "start", "end", "part", "source"))
    return hashlib.sha1(raw.lower().encode("utf-8")).hexdigest()[:16]


def _overlaps(L: Layout, rec: dict) -> list:
    if rec["time_kind"] != "range":
        return []
    a0, a1 = quiet.parse_hhmm(rec["start"]), quiet.parse_hhmm(rec["end"]) + (1440 if rec["crosses_midnight"] else 0)
    out = []
    for o in active(L, rec["day"]):
        if o["id"] == rec["id"] or o["time_kind"] != "range":
            continue
        b0, b1 = quiet.parse_hhmm(o["start"]), quiet.parse_hhmm(o["end"]) + (1440 if o["crosses_midnight"] else 0)
        if a0 < b1 and b0 < a1:
            out.append(o["id"])
    return out


# --- writing ---------------------------------------------------------------------------------

def add(text: str, *, date: str | None = None, start: str | None = None, end: str | None = None,
        part: str | None = None, category: str = "other", basis: str | None = None, source: str = "user",
        ref: dict | None = None, key: str | None = None, plan: bool = False, now=None) -> dict:
    """Save one entry. Returns the record, plus `duplicate: True` when the same entry was already saved (nothing new
    is written) and `overlaps: [ids]` for time ranges that overlap another range of the day (allowed; flagged)."""
    L = _layout()
    if not installed(L):
        raise AipbError("The diary is not installed.", "Install the diary playbook first (playbooks/diary/INSTALL.md).")
    S = settings(L)
    if not _SRC.match(source or ""):
        raise AipbError(f"Invalid source {source!r}.")
    t = now_local(L, now)
    d = _date(date, t.date())
    time = _resolve_time(start, end, part, basis)
    first = time["start"] or time["end"]
    rec = {"id": "e-" + secrets.token_hex(4), "rev": 1, "type": "entry", "date": d,
           "day": day_of(d, first, S["day_start"]), "text": _check_text(text),
           "category": _check_category(S, "plan" if plan else category), **time, "tz": S["tz"], "source": source,
           "ref": ref or None, "created_at": t.replace(microsecond=0).isoformat(), "cancelled": False}
    if first and not plan:
        when = dt.datetime.combine(dt.date.fromisoformat(d), dt.time(*divmod(quiet.parse_hhmm(first), 60)), tzinfo=t.tzinfo)
        if when > t + FUTURE_GRACE:
            raise AipbError(f"{d} {first} is in the future.",
                            "The diary records what happened. For something coming up, save it as a plan (--plan).")
    rec["key"] = key or _key(rec)
    for r in current(L).values():
        if r.get("key") == rec["key"] and not r.get("cancelled") and r.get("type") == "entry":
            return {**r, "duplicate": True}
    ov = _overlaps(L, rec)
    _append(L, rec)
    return {**rec, "overlaps": ov}


def edit(rid: str, **changes) -> dict:
    """Append a new rev of entry `rid` with the changed fields (text, category, date, start, end, part, basis)."""
    L = _layout()
    S = settings(L)
    cur = current(L).get(rid)
    if not cur or cur.get("type") != "entry":
        raise AipbError(f"No entry {rid}.", "Find the id with `aipb diary show`.")
    if cur.get("cancelled"):
        raise AipbError(f"Entry {rid} was cancelled.", "Add it again instead.")
    unknown = sorted(set(changes) - {"text", "category", "date", "start", "end", "part", "basis"})
    if unknown:
        raise AipbError(f"Cannot change: {', '.join(unknown)}.")
    t = now_local(L)
    new = dict(cur)
    if changes.get("text") is not None:
        new["text"] = _check_text(changes["text"])
    if changes.get("category") is not None:
        new["category"] = _check_category(S, changes["category"])
    if changes.get("date") is not None:
        new["date"] = _date(changes["date"], t.date())
    if any(changes.get(k) is not None for k in ("start", "end", "part", "basis")):
        retime = any(changes.get(k) is not None for k in ("start", "end", "part"))
        start = changes["start"] if changes.get("start") is not None else (None if retime else cur["start"])
        end = changes["end"] if changes.get("end") is not None else (None if retime else cur["end"])
        part = changes["part"] if changes.get("part") is not None else (None if retime else cur["part"])
        new.update(_resolve_time(start, end, part, changes.get("basis") or ("stated" if retime else cur["time_basis"])))
    first = new["start"] or new["end"]
    new["day"] = day_of(new["date"], first, S["day_start"])
    new["rev"] = cur["rev"] + 1
    new["key"] = _key(new)
    new["edited_at"] = t.replace(microsecond=0).isoformat()
    _append(L, new)
    return {**new, "overlaps": _overlaps(L, new)}


def cancel(rid: str) -> dict:
    L = _layout()
    cur = current(L).get(rid)
    if not cur or cur.get("type") != "entry":
        raise AipbError(f"No entry {rid}.", "Find the id with `aipb diary show`.")
    if cur.get("cancelled"):
        return cur
    new = {**cur, "rev": cur["rev"] + 1, "cancelled": True, "edited_at": now_local(L).replace(microsecond=0).isoformat()}
    _append(L, new)
    return new


def close(day: str | None = None, by: str = "user", now=None) -> dict:
    """Mark a day as closed (the user said so, or DAY_START passed). A marker, not a seal: later entries still land
    on that day. Returns {"day", "closed": bool (False when it already was), "by"}."""
    L = _layout()
    S = settings(L)
    t = now_local(L, now)
    d = day or day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])
    d = _date(d, t.date())
    rid = f"close-{d}"
    if rid in current(L):
        return {"day": d, "closed": False, "by": current(L)[rid].get("by", "user")}
    _append(L, {"id": rid, "rev": 1, "type": "close", "date": d, "day": d, "by": by, "text": "",
                "created_at": t.replace(microsecond=0).isoformat(), "cancelled": False})
    return {"day": d, "closed": True, "by": by}


def is_closed(L: Layout, day: str) -> bool:
    return f"close-{day}" in current(L)


def auto_close(now=None) -> list:
    """Called by the diary playbook's cron: close every earlier day that has entries and no close marker.
    Returns the days closed. The lived day that is still running (before DAY_START of the next date) is left alone."""
    L = _layout()
    S = settings(L)
    t = now_local(L, now)
    running = day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])
    seen = {r["day"] for r in current(L).values() if r.get("type") == "entry" and not r.get("cancelled")}
    closed = []
    for d in sorted(seen):
        if d < running and not is_closed(L, d):
            close(d, by="auto", now=now)
            closed.append(d)
    return closed


# --- reading ---------------------------------------------------------------------------------

def _clock(r: dict) -> str:
    mark = "~" if r["time_basis"] in ("derived", "estimated") else ""
    if r["time_kind"] == "range":
        return f"{mark}{r['start']}-{r['end']}" + ("+1" if r["crosses_midnight"] else "")
    if r["time_kind"] == "point":
        return f"{mark}{r['start']}" if r["start"] else f"until {mark}{r['end']}"
    if r["time_kind"] == "part":
        return r["part"]
    return ""


def duration_minutes(r: dict) -> int:
    if r["time_kind"] != "range":
        return 0
    a, b = quiet.parse_hhmm(r["start"]), quiet.parse_hhmm(r["end"])
    return b - a + (1440 if r["crosses_midnight"] else 0)


def _human(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return (f"{h} h " if h else "") + (f"{m} min" if m or not h else "")


def line(r: dict) -> str:
    when = _clock(r)
    src = f" [{r['source']}]" if r.get("source") not in (None, "user") else ""
    cat = f" ({r['category']})" if r.get("category") not in (None, "other") else ""
    return f"{when:<12} {r['text']}{cat}{src}".rstrip()


def show(day: str | None = None, now=None) -> list:
    """Plain-text day view with ids (for the assistant: it needs them to edit or cancel)."""
    L = _layout()
    S = settings(L)
    t = now_local(L, now)
    d = day or day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])
    d = _date(d, t.date())
    rows = active(L, d)
    out = [f"{d}" + ("  (closed)" if is_closed(L, d) else "")]
    if not rows:
        return out + ["  nothing logged"]
    for r in rows:
        ov = _overlaps(L, r)
        out.append(f"  {r['id']}  {line(r)}" + ("  (overlaps another entry)" if ov else ""))
    if any(r["time_basis"] in ("derived", "estimated") for r in rows):
        out.append("  ~ = worked out or estimated, not stated")
    return out


def report(day: str | None = None, now=None) -> str:
    """The day as text for a summary: timeline, entries without a time, time per category. Facts only."""
    L = _layout()
    S = settings(L)
    t = now_local(L, now)
    d = day or (dt.date.fromisoformat(day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])).isoformat())
    d = _date(d, t.date())
    rows = active(L, d)
    if not rows:
        return "Nothing logged."
    timed = [r for r in rows if r["time_kind"] in ("range", "point")]
    parted = [r for r in rows if r["time_kind"] == "part"]
    plain = [r for r in rows if r["time_kind"] == "none"]
    out = []
    for r in timed + parted:
        out.append(f"{_clock(r):<12} {r['text']}" + (f" ({r['category']})" if r["category"] != "other" else ""))
    if plain:
        out.append("No time:")
        out += [f"  - {r['text']}" + (f" ({r['category']})" if r["category"] != "other" else "") for r in plain]
    per = {}
    for r in timed:
        per[r["category"]] = per.get(r["category"], 0) + duration_minutes(r)
    per = {k: v for k, v in per.items() if v}
    if per:
        out.append("Time: " + ", ".join(f"{k} {_human(v)}" for k, v in sorted(per.items(), key=lambda kv: -kv[1])))
    if any(r["time_basis"] in ("derived", "estimated") for r in rows):
        out.append("~ = estimated")
    return "\n".join(out)


def find(query: str, days: int = 60, now=None) -> list:
    L = _layout()
    t = now_local(L, now).date()
    words = [w for w in query.lower().split() if w]
    if not words:
        raise AipbError("Give a word to look for.")
    since = (t - dt.timedelta(days=days)).isoformat()
    out = []
    for r in active(L):
        if r["day"] < since:
            continue
        hay = f"{r['text']} {r['category']}".lower()
        if all(w in hay for w in words):
            out.append(f"{r['day']}  {r['id']}  {line(r)}")
    return out or ["No entry matches."]


# --- categories, export, purge, retention ----------------------------------------------------

def categories(action: str, name: str = "") -> list:
    """`aipb diary categories [add|rm <name>]`: stored in the diary's config.env (CATEGORIES)."""
    from .util import write_env
    L = _layout()
    if not installed(L):
        raise AipbError("The diary is not installed.")
    S = settings(L)
    cats = list(S["categories"])
    if action in ("add", "rm"):
        n = (name or "").strip().lower()
        if not _CAT.match(n):
            raise AipbError(f"Invalid category {name!r}.", "Use a-z, 0-9 and '-'.")
        if action == "add" and n not in cats:
            cats.append(n)
        if action == "rm":
            cats = [c for c in cats if c != n]
        path = L.pb(DIARY, "config.env")
        env = read_env(path)
        env["CATEGORIES"] = ",".join(cats)
        write_env(path, env)
    return cats


def export(out_path: str) -> str:
    """Write everything (all revisions) as JSON lines to a new file (0600). Refuses to overwrite."""
    L = _layout()
    if os.path.exists(out_path):
        raise AipbError(f"{out_path} already exists.", "Pick a new file name; nothing is overwritten.")
    rows = sorted(_all_revs(L), key=lambda r: (r["date"], r["id"], r["rev"]))
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    return f"Wrote {len(rows)} record(s) to {out_path} (only you can read it)."


def purge(before: str | None = None, everything: bool = False, confirm: bool = False) -> str:
    """Delete diary data: everything, or whole days before a date. Needs confirm=True (the CLI's --yes), which the
    assistant passes only after naming what goes and getting a yes."""
    L = _layout()
    if bool(before) == bool(everything):
        raise AipbError("Say what to purge: --before YYYY-MM-DD, or --all.")
    cutoff = None if everything else _date(before, now_local(L).date())
    rows = [r for r in _all_revs(L) if everything or r["day"] < cutoff]
    ids = {r["id"] for r in rows}
    if not confirm:
        raise AipbError(f"This would delete {len(ids)} entr{'y' if len(ids) == 1 else 'ies'} for good.",
                        "Tell the user exactly what goes; after a yes run it again with --yes.")
    removed = 0
    d = directory(L)
    if not os.path.isdir(d):
        return "Nothing to delete."
    with file_lock(os.path.join(d, ".lock")):
        for p in _files(L):
            keep, lines = [], 0
            with open(p, encoding="utf-8") as f:
                for ln in f:
                    lines += 1
                    try:
                        r = json.loads(ln)
                    except ValueError:
                        continue
                    if r.get("id") in ids:
                        removed += 1
                    else:
                        keep.append(ln if ln.endswith("\n") else ln + "\n")
            if not keep:
                os.unlink(p)
            elif len(keep) != lines:
                tmp = p + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.writelines(keep)
                os.replace(tmp, p)
    return f"Deleted {len(ids)} entr{'y' if len(ids) == 1 else 'ies'} ({removed} record(s))."


def apply_retention(now=None) -> list:
    """Delete whole months that ended more than RETENTION_DAYS ago (0 / empty = keep everything)."""
    L = _layout()
    days = settings(L)["retention_days"]
    if not days:
        return []
    today = now_local(L, now).date()
    gone = []
    for p in _files(L):
        ym = os.path.basename(p)[:7]
        y, m = int(ym[:4]), int(ym[5:])
        last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
        if (today - last).days > days:
            os.unlink(p)
            gone.append(ym)
    return gone


# --- emit (other skills write here) -----------------------------------------------------------

def _outbox(L: Layout) -> str:
    return os.path.join(directory(L), "outbox.jsonl")


def emit(source: str, text: str, *, at: str | None = None, category: str = "other", ref: dict | None = None,
         key: str | None = None, now=None) -> dict:
    """Another skill records something that happened. `at` = "YYYY-MM-DD HH:MM", "HH:MM" (today) or None (now).
    Returns {"status": "saved" | "duplicate" | "skipped" | "queued", ...}. Skipped: no diary installed, or the user
    does not accept this source. Queued: the log could not be written; it waits in the outbox and is retried by the
    diary's cron job. A bad value (an AipbError) is raised to the caller: that is a bug in the skill, not a retry case."""
    L = _layout()
    if not installed(L):
        return {"status": "skipped", "why": "no diary installed"}
    S = settings(L)
    if "*" not in S["accept"] and source not in S["accept"]:
        return {"status": "skipped", "why": f"the diary does not take entries from {source} (ACCEPT_SOURCES)"}
    t = now_local(L, now)
    date_, clock = t.date().isoformat(), t.strftime("%H:%M")
    if at:
        parts = at.strip().split()
        if len(parts) == 2:
            date_, clock = parts
        elif ":" in parts[0]:
            clock = parts[0]
        else:
            date_, clock = parts[0], None
    args = {"date": date_, "start": clock, "category": category, "source": source, "ref": ref, "key": key,
            "basis": "stated" if clock else None}
    try:
        r = add(text, **args, now=now)
        return {"status": "duplicate" if r.get("duplicate") else "saved", "id": r["id"]}
    except OSError as e:
        os.makedirs(directory(L), mode=0o700, exist_ok=True)
        with open(_outbox(L), "a", encoding="utf-8") as f:
            f.write(json.dumps({"text": text, **args}, ensure_ascii=False) + "\n")
        return {"status": "queued", "why": e.__class__.__name__}


def flush_outbox(now=None) -> dict:
    """Retry queued emits. Returns {"saved": n, "left": n, "dropped": n} (dropped: entries that are now invalid)."""
    L = _layout()
    path = _outbox(L)
    if not os.path.exists(path):
        return {"saved": 0, "left": 0, "dropped": 0}
    with open(path, encoding="utf-8") as f:
        items = [json.loads(x) for x in f if x.strip()]
    saved = dropped = 0
    left = []
    for it in items:
        text = it.pop("text")
        try:
            add(text, **it, now=now)
            saved += 1
        except AipbError:
            dropped += 1
        except OSError:
            left.append({"text": text, **it})
    if left:
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in left)
    else:
        os.unlink(path)
    return {"saved": saved, "left": len(left), "dropped": dropped}


def stats(L: Layout | None = None, now=None) -> dict:
    L = L or _layout()
    t = now_local(L, now)
    S = settings(L)
    today = day_of(t.date().isoformat(), t.strftime("%H:%M"), S["day_start"])
    rows = active(L)
    box = 0
    if os.path.exists(_outbox(L)):
        with open(_outbox(L), encoding="utf-8") as f:
            box = sum(1 for _ in f)
    return {"today": today, "entries_today": sum(1 for r in rows if r["day"] == today), "entries_total": len(rows),
            "outbox": box}
