"""AI usage, read honestly. `aipb api usage`; DESIGN.md §26 (three layers).

The remaining Claude quota cannot be read by any official interface, so it is never shown and never guessed.
What can be known:

1. aipb's own calls (exact): state/ai-budget.json and logs/ai.log. Calls today against the daily limit, calls
   per playbook, failures, average time.
2. Claude Code use on this server (a count, not a quota): token counters from the local session transcripts
   (~/.claude/projects/**/*.jsonl) over the last 5 hours and 7 days. Only the numeric usage fields and the
   timestamp are read from each line; no prompt, answer or file content is kept, and nothing is written.
3. Limit events (exact): when aipb's call or a Claude Code session hit a usage limit, and the reset time when the
   transcript says it.

Nothing here calls the AI or the network, so it costs no quota and cannot fail an alert.
"""
from __future__ import annotations

import datetime
import json
import os
import re

from . import ai, layout
from .layout import Layout

WINDOWS = {"last_5h": 5 * 3600, "last_7d": 7 * 86400}
MAX_FILES = 4000
MAX_BYTES = 600 * 1024 * 1024
MAX_LIMIT_EVENTS = 10
PROVIDERS: dict = {}   # name -> callable(L, now) -> dict; room for other agents or an API-key usage reader

_LOG = re.compile(r"^(\S+) source=(\S+) ok=(\d) duration=([\d.]+)s in=(\d+) out=(\d+) reason=(.*)$")
_TS = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')
_LIMIT_LINE = re.compile(r"usage limit reached|hit your (?:session |weekly |5-hour )?limit|\"isApiErrorMessage\"\s*:\s*true",
                         re.I)
_RESET = re.compile(r"limit reached\|(\d{9,11})", re.I)
_LIMIT_WORDS = re.compile(r"limit", re.I)
_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _now() -> datetime.datetime:
    from . import quiet
    return quiet.now_utc()


def _parse_ts(text: str):
    try:
        dt = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


# --- layer 1: aipb's own calls -----------------------------------------------------------------

def _log_lines(L: Layout) -> list:
    out = []
    for name in ("ai.log.1", "ai.log"):
        try:
            with open(L.p("logs", name), encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = _LOG.match(line.rstrip("\n"))
                    ts = _parse_ts(m.group(1)) if m else None
                    if m and ts:
                        out.append({"ts": ts, "source": m.group(2), "ok": m.group(3) == "1",
                                    "duration": float(m.group(4)), "reason": m.group(7)})
        except OSError:
            pass
    return out


def aipb_layer(L: Layout, now: datetime.datetime) -> dict:
    cfg = ai._config(L)
    budget = ai.budget_status(L, cfg)
    week = now - datetime.timedelta(days=7)
    rows = [r for r in _log_lines(L) if r["ts"] >= week]
    today = datetime.date.today().isoformat()
    by_source = {}
    for r in rows:
        s = by_source.setdefault(r["source"], {"calls": 0, "failed": 0, "seconds": 0.0})
        s["calls"] += 1
        s["failed"] += not r["ok"]
        s["seconds"] += r["duration"]
    for s in by_source.values():
        s["avg_seconds"] = round(s.pop("seconds") / s["calls"], 1)
    return {"enabled": ai.enabled(cfg), "today": budget,
            "calls_today_logged": sum(1 for r in rows if r["ts"].astimezone().date().isoformat() == today),
            "last_7d": {"calls": len(rows), "failed": sum(1 for r in rows if not r["ok"]),
                        "budget_reached": sum(1 for r in rows if r["reason"] == "daily AI budget reached"),
                        "limit_hits": sum(1 for r in rows if r["reason"] == ai.LIMIT_LOG_REASON),
                        "by_source": dict(sorted(by_source.items()))}}


# --- layer 2 and 3: Claude Code transcripts ------------------------------------------------------

def transcript_dirs() -> list:
    """Where Claude Code keeps session transcripts on this server (existing folders only)."""
    env = os.environ.get("AIPB_CLAUDE_PROJECTS")
    if env:
        return [env] if os.path.isdir(env) else []
    cands = []
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        cands.append(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects"))
    cands += [os.path.join(layout.home(), ".claude", "projects"),
              os.path.join(layout.home(), ".config", "claude", "projects")]
    return [c for c in dict.fromkeys(cands) if os.path.isdir(c)]


def _transcript_files(dirs: list, since: float) -> list:
    out = []
    for d in dirs:
        for base, _, files in os.walk(d):
            for f in files:
                if f.endswith(".jsonl"):
                    p = os.path.join(base, f)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if st.st_mtime >= since:
                        out.append((st.st_mtime, st.st_size, p))
    out.sort(reverse=True)
    return out


def scan_transcripts(now: datetime.datetime, dirs: list | None = None) -> dict:
    """Token counters and limit events from local Claude Code transcripts. Only numbers and timestamps are kept."""
    dirs = transcript_dirs() if dirs is None else dirs
    if not dirs:
        return {"available": False}
    since = now - datetime.timedelta(days=7)
    seen, limits, files, read_bytes, truncated = {}, [], 0, 0, False
    for _, size, path in _transcript_files(dirs, since.timestamp()):
        if files >= MAX_FILES or read_bytes + size > MAX_BYTES:
            truncated = True
            break
        files += 1
        read_bytes += size
        try:
            f = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for n, line in enumerate(f):
                if '"usage"' in line:
                    try:
                        rec = json.loads(line)
                        msg = rec.get("message") or {}
                        u = msg.get("usage")
                        ts = _parse_ts(rec.get("timestamp"))
                    except (ValueError, AttributeError):
                        continue
                    if not isinstance(u, dict) or ts is None or ts < since:
                        continue
                    nums = {k: int(u.get(k) or 0) for k in _FIELDS if isinstance(u.get(k) or 0, (int, float))}
                    key = (msg.get("id"), rec.get("requestId")) if msg.get("id") else (path, n)
                    old = seen.get(key)
                    if old is None or nums.get("output_tokens", 0) >= old["n"].get("output_tokens", 0):
                        seen[key] = {"ts": ts, "n": nums, "model": str(msg.get("model") or "unknown")[:60]}
                elif _LIMIT_WORDS.search(line) and _LIMIT_LINE.search(line):
                    m = _TS.search(line)
                    ts = _parse_ts(m.group(1)) if m else None
                    if ts is not None and ts >= since:
                        r = _RESET.search(line)
                        limits.append({"ts": ts, "source": "claude-code",
                                       "reset_at": int(r.group(1)) if r else None})
    return {"available": True, "dirs": len(dirs), "files": files, "truncated": truncated,
            **_totals(list(seen.values()), now), "limits": limits}


def _sum(items: list) -> dict:
    out = {k: sum(i["n"].get(k, 0) for i in items) for k in _FIELDS}
    out["messages"] = len(items)
    out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    return out


def _totals(items: list, now: datetime.datetime) -> dict:
    out = {}
    for name, secs in WINDOWS.items():
        out[name] = _sum([i for i in items if i["ts"] >= now - datetime.timedelta(seconds=secs)])
    daily = {}
    for i in items:
        daily.setdefault(i["ts"].astimezone().date().isoformat(), []).append(i)
    out["daily"] = [{"date": d, **_sum(v)} for d, v in sorted(daily.items())]
    models = {}
    for i in items:
        models.setdefault(i["model"], []).append(i)
    out["by_model"] = {m: _sum(v) for m, v in sorted(models.items())}
    return out


# --- everything ---------------------------------------------------------------------------------

def read(L: Layout, now: datetime.datetime | None = None, transcripts: list | None = None) -> dict:
    """The three layers. `transcripts`: folders to scan instead of the defaults (tests)."""
    now = now or _now()
    mine = aipb_layer(L, now)
    claude = scan_transcripts(now, transcripts)
    limits = [{"ts": r["ts"], "source": "aipb", "what": r["source"], "reset_at": None}
              for r in _log_lines(L) if r["reason"] == ai.LIMIT_LOG_REASON and r["ts"] >= now - datetime.timedelta(days=7)]
    limits += claude.pop("limits", []) if claude.get("available") else []
    limits.sort(key=lambda x: x["ts"], reverse=True)
    events = []
    for x in limits[:MAX_LIMIT_EVENTS]:
        lasted = None
        if x.get("reset_at"):
            lasted = max(0, int(x["reset_at"] - x["ts"].timestamp())) or None
        events.append({"ts": x["ts"].astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat(),
                       "source": x["source"], "what": x.get("what", ""), "lasted_seconds": lasted})
    out = {"generated": now.replace(microsecond=0).isoformat(), "aipb": mine, "claude_code": claude,
           "limit_events": events, "quota_remaining": None, "quota_note": "usage.no_remaining", "providers": {}}
    for name, fn in sorted(PROVIDERS.items()):
        try:
            out["providers"][name] = fn(L, now)
        except Exception:  # noqa: BLE001
            out["providers"][name] = {"available": False}
    return out
