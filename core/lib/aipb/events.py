"""C8 event store: one append-only record of what the assistant did. See DESIGN.md §8 and §26.

    from aipb import events
    events.record("notification", "uptime", channel="telegram", severity="critical", result="ok", title="Site down")
    events.query(L, since="24h", kind="notification", source="uptime")

Layout (inside the install root, so `uninstall --all` removes it with everything else):

    events/YYYY-MM-DD.jsonl      detail, one JSON object per line, one file per UTC day, mode 0600
    events/rollups/YYYY-MM.json  one small summary per day for days older than the detail window

Kinds and the switch that turns each on (core.env, all default on):

    notification  LOG_NOTIFICATIONS        time, source, severity, channel, result (ok|held|failed|off), title
                  LOG_NOTIFICATION_BODIES  the body of the message is added (masked, capped)
    run, incident LOG_RUNS                 start, duration, exit status, summary line; incident opened/closed
    text          LOG_TEXT                 what a run printed (masked, capped)
    ai            LOG_AI                   time, source, duration, sizes, outcome (never the prompt or the answer)

Rules that always hold:
- Every text is masked (known secret values and token-like strings) before it is written.
- Playbooks that read mail store only titles. "Reads mail" is not a list in this file: it is a playbook declaring
  `requires.untrusted_input` with "mail" in its playbook.json (DESIGN.md §26.5, §26.7). Bodies and run output of such a
  playbook are kept only when the user said yes at setup, which writes `LOG_BODIES_<PLAYBOOK_ID>=on` to core.env
  (`-` becomes `_`, upper case: LOG_BODIES_INBOX_DIGEST). The same key set to `off` also withholds the bodies of any
  other playbook; `LOG_NOTIFICATION_BODIES=off` still wins over everything. Attachments are never stored:
  only name, type and size.
- `gc` (via `gc()` here) turns days older than EVENTS_DETAIL_DAYS (30) into a daily summary and deletes the detail;
  when detail plus summaries exceed EVENTS_MAX_MB (200) the oldest days are summarized early; summaries older than
  EVENTS_ROLLUP_MONTHS (24) shrink to monthly totals.
- `record()` never raises: events must never stop an alert or a run.
"""
from __future__ import annotations

import datetime
import json
import mimetypes
import os
import re
import shutil
from collections import Counter

from . import catalog, layout, masking, panelcheck, quiet, style
from .layout import Layout
from .util import ID_RE, atomic_write, file_lock, read_env, read_json

KINDS = ("notification", "run", "incident", "text", "ai")
SWITCH = {"notification": "LOG_NOTIFICATIONS", "run": "LOG_RUNS", "incident": "LOG_RUNS", "text": "LOG_TEXT",
          "ai": "LOG_AI"}
BODY_SWITCH = "LOG_NOTIFICATION_BODIES"
BODY_KEY_PREFIX = "LOG_BODIES_"
OFF_VALUES = {"0", "false", "no", "off", "disabled"}
ON_VALUES = {"1", "true", "yes", "on", "enabled"}

DEFAULT_DETAIL_DAYS = 30
DEFAULT_MAX_MB = 200
DEFAULT_ROLLUP_MONTHS = 24
TITLE_MAX = 300
BODY_MAX = 4000          # same cap as a message body in a channel
TEXT_MAX = 2000
SHORT_MAX = 500
LINE_MAX_BYTES = 8000
MAX_ATTACHMENTS = 20
MAX_INCIDENT_ITEMS = 20
TOP_ERRORS = 5
RUN_STATUSES = ("ok", "failed", "timeout")  # the ones that count as a run in summaries


# --- paths, settings ---------------------------------------------------------------------------

def _layout() -> Layout | None:
    root = layout.find_root()
    return Layout(root) if root and os.path.isfile(os.path.join(root, layout.MARKER)) else None


def events_dir(L: Layout) -> str:
    return L.p("events")


def _rollup_dir(L: Layout) -> str:
    return L.p("events", "rollups")


def _is_on(cfg: dict, key: str, default: bool = True) -> bool:
    raw = str(cfg.get(key, "")).strip().lower()
    return default if not raw else raw not in OFF_VALUES


def _int(cfg: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        return min(hi, max(lo, int(str(cfg.get(key, "")).strip())))
    except ValueError:
        return default


def settings(L: Layout) -> dict:
    """What is switched on and the retention numbers, from config/core.env."""
    cfg = read_env(L.core_env)
    return {"notifications": _is_on(cfg, "LOG_NOTIFICATIONS"), "notification_bodies": _is_on(cfg, BODY_SWITCH),
            "runs": _is_on(cfg, "LOG_RUNS"), "text": _is_on(cfg, "LOG_TEXT"), "ai": _is_on(cfg, "LOG_AI"),
            "body_overrides": {k[len(BODY_KEY_PREFIX):].lower().replace("_", "-"): str(v).strip().lower()
                               for k, v in sorted(cfg.items()) if k.startswith(BODY_KEY_PREFIX)},
            "detail_days": _int(cfg, "EVENTS_DETAIL_DAYS", DEFAULT_DETAIL_DAYS, 1, 365),
            "max_mb": _int(cfg, "EVENTS_MAX_MB", DEFAULT_MAX_MB, 1, 100000),
            "rollup_months": _int(cfg, "EVENTS_ROLLUP_MONTHS", DEFAULT_ROLLUP_MONTHS, 1, 240)}


_catalog_mail: dict | None = None


def body_key(source: str) -> str:
    """core.env key that decides whether `source` may keep message bodies: LOG_BODIES_INBOX_DIGEST for inbox-digest."""
    return BODY_KEY_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", source).upper()


def reads_mail(L: Layout | None, source: str) -> bool:
    """Does this playbook declare `requires.untrusted_input` with "mail"? The installed manifest decides; for an id that is
    not installed (removed, or run from a folder) the catalog entry does; anything else (cli, core) does not read mail."""
    global _catalog_mail
    if not ID_RE.match(source or ""):
        return False
    m = read_json(L.pb(source, "code", "playbook.json")) if L is not None else None
    if isinstance(m, dict):
        return "mail" in panelcheck.untrusted_input(m)
    if _catalog_mail is None:
        try:
            _catalog_mail = {r["id"] for r in catalog.available()
                             if "mail" in ((r.get("requires") or {}).get("untrusted_input") or [])}
        except Exception:  # noqa: BLE001
            _catalog_mail = set()
    return source in _catalog_mail


def content_ok(cfg: dict, source: str, L: Layout | None = None) -> bool:
    """May bodies and run output of `source` be stored? A LOG_BODIES_<ID> key decides when present; otherwise yes,
    except for playbooks that read mail (title only until the user says yes)."""
    v = str(cfg.get(body_key(source), "")).strip().lower()
    if v in ON_VALUES:
        return True
    if v in OFF_VALUES:
        return False
    return not reads_mail(L, source)


# --- cleaning ----------------------------------------------------------------------------------

def _clip(text, limit: int) -> str:
    text = str(text if text is not None else "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _mask(text, secrets: list, limit: int) -> str:
    return _clip(masking.mask(str(text if text is not None else ""), secrets), limit)


def attachment_meta(items) -> list:
    """Name, type and size of attachments, nothing else. Accepts file names/paths or dicts (name, type, size);
    anything that looks like content (data, body, bytes) is ignored. Files on disk are only stat()ed, never read."""
    out = []
    for it in list(items or [])[:MAX_ATTACHMENTS]:
        path = it if isinstance(it, str) else str((it or {}).get("path") or "")
        d = it if isinstance(it, dict) else {}
        name = os.path.basename(str(d.get("name") or d.get("filename") or path or "").replace("\\", "/"))
        if not name:
            continue
        kind = str(d.get("type") or d.get("content_type") or d.get("mime") or "").split(";")[0].strip().lower()
        kind = kind or mimetypes.guess_type(name)[0] or "application/octet-stream"
        size = d.get("size")
        if not isinstance(size, int) and path:
            try:
                size = os.path.getsize(path)
            except OSError:
                size = None
        out.append({"name": name[:120], "type": kind[:80], "size": size if isinstance(size, int) and size >= 0 else None})
    return out


def _now() -> datetime.datetime:
    return quiet.now_utc().replace(microsecond=0)


def _day_file(L: Layout, day: str) -> str:
    return os.path.join(events_dir(L), f"{day}.jsonl")


def _fit(rec: dict) -> str:
    """One JSON line of at most LINE_MAX_BYTES: the big text fields shrink first."""
    line = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    for key in ("body", "text", "error", "detail", "title"):
        if len(line.encode("utf-8")) <= LINE_MAX_BYTES:
            break
        if isinstance(rec.get(key), str):
            rec[key] = _clip(rec[key], 200)
            line = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return line if len(line.encode("utf-8")) <= LINE_MAX_BYTES else line.encode("utf-8")[:LINE_MAX_BYTES].decode("utf-8", "ignore")


def _write(L: Layout, rec: dict, when: datetime.datetime) -> None:
    d = events_dir(L)
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = _day_file(L, when.strftime("%Y-%m-%d"))
    fresh = not os.path.exists(path)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (_fit(rec) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    if fresh:  # a new day: the cheap moment to keep the size cap, so it holds even when `gc` does not run
        try:
            gc(L, now=when, only_cap=True)
        except Exception:  # noqa: BLE001
            pass


def record(kind: str, source: str = "", L: Layout | None = None, **fields) -> bool:
    """Append one event. Returns True when written. Never raises. Fields by kind:

    notification: channel, severity, result, title, body, error, link?, attachments
    run:          status (ok|failed|timeout|skipped|paused|resumed), rc, duration, started, summary, summary_status
    incident:     action (opened|escalated|reminder|resolved|cancelled|...), key, title, severity, duration, detail
    text:         text
    ai:           ok, duration, chars_in, chars_out, reason
    """
    try:
        L = L or _layout()
        if L is None or kind not in KINDS:
            return False
        cfg = read_env(L.core_env)
        if not _is_on(cfg, SWITCH[kind]):
            return False
        src = _clip(re.sub(r"\s+", "_", (source or "-").strip()), 60) or "-"
        mail_ok = content_ok(cfg, src, L)
        secrets = masking.secret_values(L)
        when = _now()
        rec = {"ts": when.isoformat(), "kind": kind, "source": src}
        for key, val in fields.items():
            if val is None or val == "":
                continue
            if key == "body":
                if not (_is_on(cfg, BODY_SWITCH) and mail_ok):
                    continue
                rec[key] = _mask(val, secrets, BODY_MAX)
            elif key == "text":
                if not mail_ok:
                    continue
                rec[key] = _mask(val, secrets, TEXT_MAX)
            elif key == "attachments":
                rec[key] = attachment_meta(val)
            elif key in ("title", "summary"):
                rec[key] = _mask(val, secrets, TITLE_MAX)
            elif isinstance(val, bool) or isinstance(val, (int, float)):
                rec[key] = round(val, 2) if isinstance(val, float) else val
            else:
                rec[key] = _mask(val, secrets, SHORT_MAX)
        if kind == "text" and "text" not in rec:
            return False
        _write(L, rec, when)
        return True
    except Exception:  # noqa: BLE001
        return False


def notification(channel: str, result: str, source: str, severity: str, title: str, body: str = "",
                 link: str = "", L: Layout | None = None, attachments=None) -> bool:
    """One notification outcome. `result` is what notify.send answered: "ok", "held", "off" or an error text."""
    status = result if result in ("ok", "held", "off") else "failed"
    return record("notification", source, L, channel=channel, severity=severity, result=status, title=title,
                  body=body, link=link, error="" if status != "failed" else result, attachments=attachments)


# --- reading -----------------------------------------------------------------------------------

_SINCE = re.compile(r"^(\d+)\s*([mhdw])$")


def parse_when(value, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """None, epoch seconds, a datetime, "90m" / "24h" / "7d" / "2w" (ago), or an ISO date/time. UTC, aware."""
    if value in (None, ""):
        return None
    now = now or _now()
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo else value.astimezone()
    if isinstance(value, (int, float)):
        return datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
    text = str(value).strip()
    m = _SINCE.match(text.lower())
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[m.group(2)]
        return now - datetime.timedelta(**{unit: int(m.group(1))})
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        from .util import AipbError
        raise AipbError(f"Cannot read the time {text!r}.", "Use 24h, 7d, a date (2026-12-01) or an ISO time.")
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def _day_files(L: Layout) -> list:
    """(day string, path), oldest first."""
    try:
        names = sorted(f for f in os.listdir(events_dir(L)) if re.fullmatch(r"\d{4}-\d\d-\d\d\.jsonl", f))
    except OSError:
        return []
    return [(n[:-6], os.path.join(events_dir(L), n)) for n in names]


def _read_day(path: str) -> list:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # a torn last line after a crash
                if isinstance(rec, dict) and rec.get("ts") and rec.get("kind"):
                    out.append(rec)
    except OSError:
        pass
    return out


def query(L: Layout, since=None, until=None, kind: str | None = None, source: str | None = None,
          channel: str | None = None, severity: str | None = None, result: str | None = None,
          limit: int = 100, offset: int = 0) -> list:
    """Detail events, newest first. `since`/`until`: see parse_when. Detail covers only the detail window;
    older days are in rollups()."""
    now = _now()
    lo, hi = parse_when(since, now), parse_when(until, now)
    out, skipped = [], 0
    limit = max(1, min(int(limit), 5000))
    for day, path in reversed(_day_files(L)):
        if lo and day < lo.strftime("%Y-%m-%d"):
            break
        if hi and day > hi.strftime("%Y-%m-%d"):
            continue
        for rec in reversed(_read_day(path)):
            ts = rec["ts"]
            if lo and ts < lo.isoformat() or hi and ts > hi.isoformat():
                continue
            if (kind and rec["kind"] != kind) or (source and rec.get("source") != source):
                continue
            if (channel and rec.get("channel") != channel) or (severity and rec.get("severity") != severity):
                continue
            if result and rec.get("result") != result:
                continue
            if skipped < offset:
                skipped += 1
                continue
            out.append(rec)
            if len(out) >= limit:
                return out
    return out


def _count(items) -> dict:
    return dict(sorted(Counter(items).items()))


def stats(L: Layout, hours: int = 24) -> dict:
    """Counts over the last `hours` (detail only): notifications by result/source/channel, runs ok/failed."""
    recs = query(L, since=f"{int(hours)}h", limit=5000)
    notes = [r for r in recs if r["kind"] == "notification"]
    runs = [r for r in recs if r["kind"] == "run" and r.get("status") in RUN_STATUSES]
    return {"hours": int(hours), "events": len(recs),
            "notifications": {"total": len(notes), "by_result": _count(r.get("result", "?") for r in notes),
                              "by_source": _count(r["source"] for r in notes),
                              "by_channel": _count(r.get("channel", "-") for r in notes)},
            "runs": {"total": len(runs), "failed": sum(1 for r in runs if r["status"] != "ok")},
            "incidents": {"opened": sum(1 for r in recs if r["kind"] == "incident" and r.get("action") == "opened"),
                          "resolved": sum(1 for r in recs if r["kind"] == "incident" and r.get("action") == "resolved")}}


# --- summaries (rollup) ------------------------------------------------------------------------

def _pct(values: list, p: float):
    if not values:
        return None
    vals = sorted(values)
    return round(vals[max(0, min(len(vals) - 1, int(-(-p * len(vals) // 1)) - 1))], 2)


def summarize_day(day: str, recs: list) -> dict:
    """The compact record that outlives a day's detail: counts, run time percentiles, incidents, top errors.
    No bodies, no run output, no raw log lines."""
    notes = [r for r in recs if r["kind"] == "notification"]
    runs = [r for r in recs if r["kind"] == "run" and r.get("status") in RUN_STATUSES]
    incs = [r for r in recs if r["kind"] == "incident"]
    calls = [r for r in recs if r["kind"] == "ai"]
    errors = Counter()
    for r in notes:
        if r.get("result") == "failed" and r.get("error"):
            errors[_clip(r["error"], 120)] += 1
    for r in runs:
        if r["status"] != "ok":
            errors[_clip(r.get("summary") or f"{r['source']}: exit code {r.get('rc', '?')}", 120)] += 1
    for r in calls:
        if r.get("ok") is False and r.get("reason"):
            errors[_clip("ai: " + r["reason"], 120)] += 1
    by_run = {}
    for r in runs:
        s = by_run.setdefault(r["source"], {"total": 0, "failed": 0})
        s["total"] += 1
        s["failed"] += r["status"] != "ok"
    durations = [r["duration"] for r in runs if isinstance(r.get("duration"), (int, float))]
    return {"day": day, "events": len(recs),
            "notifications": {"total": len(notes), "by_result": _count(r.get("result", "?") for r in notes),
                              "by_source": _count(r["source"] for r in notes),
                              "by_channel": _count(r.get("channel", "-") for r in notes),
                              "by_severity": _count(r.get("severity", "-") for r in notes)},
            "runs": {"total": len(runs), "failed": sum(1 for r in runs if r["status"] != "ok"), "by_source": by_run,
                     "p50_s": _pct(durations, 0.5), "p95_s": _pct(durations, 0.95)},
            "incidents": {"opened": sum(1 for r in incs if r.get("action") == "opened"),
                          "resolved": sum(1 for r in incs if r.get("action") == "resolved"),
                          "items": [{"source": r["source"], "title": r.get("title", ""), "severity": r.get("severity", ""),
                                     "action": r.get("action", ""), "duration_s": r.get("duration")}
                                    for r in incs if r.get("action") in ("opened", "resolved")][:MAX_INCIDENT_ITEMS]},
            "ai": {"calls": len(calls), "ok": sum(1 for r in calls if r.get("ok")),
                   "failed": sum(1 for r in calls if r.get("ok") is False),
                   "duration_s": round(sum(r.get("duration", 0) for r in calls if isinstance(r.get("duration"), (int, float))), 1)},
            "text_lines": sum(1 for r in recs if r["kind"] == "text"),
            "top_errors": [{"text": t, "count": n} for t, n in errors.most_common(TOP_ERRORS)]}


def _rollup_path(L: Layout, month: str) -> str:
    return os.path.join(_rollup_dir(L), f"{month}.json")


def _read_rollup(L: Layout, month: str) -> dict:
    d = read_json(_rollup_path(L, month), None) if os.path.exists(_rollup_path(L, month)) else None
    return d if isinstance(d, dict) and isinstance(d.get("days"), dict) else {"month": month, "days": {}}


def _store_day(L: Layout, day: str) -> None:
    """Summarize one detail file into its month and delete the detail (rollup is written first, so a crash loses nothing)."""
    path = _day_file(L, day)
    summary = summarize_day(day, _read_day(path))
    os.makedirs(_rollup_dir(L), mode=0o700, exist_ok=True)
    roll = _read_rollup(L, day[:7])
    roll["days"][day] = summary
    atomic_write(_rollup_path(L, day[:7]), json.dumps(roll, ensure_ascii=False, sort_keys=True, indent=1) + "\n", 0o600)
    os.unlink(path)


def _sum_dicts(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = out.get(k, 0) + v
    return dict(sorted(out.items()))


def _compact_month(roll: dict) -> dict:
    """Monthly totals only (for months past EVENTS_ROLLUP_MONTHS). Idempotent."""
    if "days" not in roll or not roll["days"]:
        return roll
    tot = {"month": roll["month"], "days": {}, "totals": roll.get("totals") or {
        "notifications": 0, "by_result": {}, "runs": 0, "runs_failed": 0, "incidents_opened": 0,
        "incidents_resolved": 0, "ai_calls": 0, "ai_failed": 0, "days": 0}}
    t = tot["totals"]
    for s in roll["days"].values():
        t["notifications"] += s["notifications"]["total"]
        t["by_result"] = _sum_dicts(t["by_result"], s["notifications"]["by_result"])
        t["runs"] += s["runs"]["total"]
        t["runs_failed"] += s["runs"]["failed"]
        t["incidents_opened"] += s["incidents"]["opened"]
        t["incidents_resolved"] += s["incidents"]["resolved"]
        t["ai_calls"] += s["ai"]["calls"]
        t["ai_failed"] += s["ai"]["failed"]
        t["days"] += 1
    return tot


def _rollup_files(L: Layout) -> list:
    try:
        return sorted(f for f in os.listdir(_rollup_dir(L)) if re.fullmatch(r"\d{4}-\d\d\.json", f))
    except OSError:
        return []


def usage_bytes(L: Layout) -> int:
    total = 0
    for base, _, files in os.walk(events_dir(L)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def gc(L: Layout | None = None, now: datetime.datetime | None = None, only_cap: bool = False) -> list:
    """Apply retention and the size cap. Returns plain-language notes (empty when nothing was done)."""
    L = L or _layout()
    if L is None or not os.path.isdir(events_dir(L)):
        return []
    s = settings(L)
    t = style.messages(L)
    now = now or _now()
    notes = []
    with file_lock(os.path.join(events_dir(L), ".gc.lock")):
        files = _day_files(L)
        if not only_cap:
            cutoff = (now - datetime.timedelta(days=s["detail_days"])).strftime("%Y-%m-%d")
            old = [d for d, _ in files if d < cutoff]
            for d in old:
                _store_day(L, d)
            files = _day_files(L)
            if old:
                notes.append(t("events.rolled", count=len(old), days=s["detail_days"]))
            keep = (now.year * 12 + now.month - 1) - s["rollup_months"]
            squeezed = 0
            for f in _rollup_files(L):
                y, m = int(f[:4]), int(f[5:7])
                if y * 12 + m - 1 < keep:
                    roll = _read_rollup(L, f[:-5])
                    if roll["days"]:
                        atomic_write(_rollup_path(L, f[:-5]),
                                     json.dumps(_compact_month(roll), sort_keys=True, indent=1) + "\n", 0o600)
                        squeezed += 1
            if squeezed:
                notes.append(t("events.squeezed", count=squeezed, months=s["rollup_months"]))
        cap = s["max_mb"] * 1024 * 1024
        early = 0
        while usage_bytes(L) > cap and len(files) > 1:  # the oldest detail first; today's file stays
            _store_day(L, files[0][0])
            files = files[1:]
            early += 1
        dropped = 0
        while usage_bytes(L) > cap and _rollup_files(L):
            os.unlink(_rollup_path(L, _rollup_files(L)[0][:-5]))
            dropped += 1
        if early or dropped:
            notes.append(t("events.cap_note", mb=s["max_mb"]))
    return notes


def forget(L: Layout, source: str) -> None:
    """Drop one playbook's detail records (`uninstall --data delete`); remove the store when nothing is left.
    Daily summaries older than the detail window keep their counts."""
    if not os.path.isdir(events_dir(L)):
        return
    with file_lock(os.path.join(events_dir(L), ".gc.lock")):
        for _, path in _day_files(L):
            recs = _read_day(path)
            keep = [r for r in recs if r.get("source") != source]
            if not keep:
                os.unlink(path)
            elif len(keep) != len(recs):
                atomic_write(path, "".join(_fit(r) + "\n" for r in keep), 0o600)
        empty = not _day_files(L) and not _rollup_files(L)
    if empty:
        shutil.rmtree(events_dir(L), ignore_errors=True)


def rollups(L: Layout, since_month: str | None = None) -> list:
    """Summaries of days past the detail window ({"month", "days": {day: summary}}), and monthly totals
    ({"month", "totals"}) past the rollup window. Oldest first."""
    out = []
    for f in _rollup_files(L):
        if since_month and f[:-5] < since_month:
            continue
        d = read_json(_rollup_path(L, f[:-5]), None)
        if isinstance(d, dict):
            out.append(d)
    return out
