"""Incident lifecycle for playbooks: opened -> reminders (growing interval) -> resolved with duration. DESIGN.md §17.

    from aipb import incidents
    act = incidents.update("disk:/", ok=pct < 85, title="Disk / is 96% full", detail="...",
                           severity="critical", channels=["telegram"], source="server-watch")
    # act.kind: none | opened | open_retry | escalated | reminder | ongoing | resolved | resolve_retry | cancelled | error

The caller decides *when something is wrong* (its own threshold / "N checks in a row") and passes `ok=False`
from then on. This module decides *what to say and when*:

- ONE message when the incident opens, reminders after 30 min, then 2 h, 6 h, 24 h, then every 24 h
  (`remind_after_minutes`; each value is the wait since the previous message, the last one repeats; never sooner).
- A higher severity while open sends one `escalated` message.
- `resolved` (with how long it lasted) on the first `ok=True` after an announced incident.
- Delivery retry: an open or resolved message stays pending until at least one channel accepts it, and is retried
  on every following call. An incident that clears before its open message was ever delivered is dropped silently
  (`cancelled`): the user never heard about it, so a "resolved" would only confuse. A pending resolve that meets a
  new failure goes back to "open" without a new message.
- State: `incidents.json` next to `$AIPB_STATE` (the playbook's own folder), written atomically; or `state_file=`.
  Entries disappear once resolved. Nothing is written anywhere else.
- Never raises: any problem comes back as `Action(kind="error", error=...)` and the playbook keeps running.

`detail` may be a string or a function `f(kind) -> str` (kind: open | reminder | escalated | resolved), called only
when that message is really sent, so slow extras (e.g. an AI diagnosis) are not computed for nothing.
"""
from __future__ import annotations

import datetime
import json
import os
import time
from dataclasses import dataclass

from . import style
from .util import atomic_write

DEFAULT_REMIND_MINUTES = (30, 120, 360, 1440)
SEVERITIES = ("info", "warning", "critical")
STATE_FILE = "incidents.json"


@dataclass
class Action:
    kind: str                 # see module docstring
    delivered: bool | None = None   # None: nothing was sent
    duration: float | None = None   # seconds, for resolved / open incidents
    opened_at: float | None = None
    results: dict | None = None     # {channel: "ok" | error}
    error: str = ""

    @property
    def sent(self) -> bool:
        """A message was handed to at least one channel that accepted it."""
        return bool(self.delivered)


# --- helpers -------------------------------------------------------------------------------------

def duration_text(seconds: float, t=None) -> str:
    """"5 min", "2 h 10 min", "1 d 3 h"; units follow the user's language (core messages `dur.*`)."""
    t = t or style.messages()
    s = max(0, int(round(seconds)))
    if s < 60:
        return t("dur.s", n=s)
    m = s // 60
    if m < 60:
        return t("dur.min", n=m)
    h, m = divmod(m, 60)
    if h < 24:
        return t("dur.hm", h=h, m=m) if m else t("dur.h", n=h)
    d, h = divmod(h, 24)
    return t("dur.dh", d=d, h=h) if h else t("dur.d", n=d)


def _clock(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M %Z").strip()


def _rank(sev: str) -> int:
    return SEVERITIES.index(sev) if sev in SEVERITIES else 2


def _intervals(value) -> list:
    if value is None:
        return list(DEFAULT_REMIND_MINUTES)
    if isinstance(value, (int, float)):
        value = [value]
    out = [float(v) for v in value if float(v) > 0]
    return out  # empty = never remind


def _channels(value) -> list:
    if isinstance(value, str):
        value = value.split(",")
    return [c.strip() for c in (value or []) if c and c.strip()]


def state_path(path: str | None = None) -> str:
    if path:
        return path
    env = os.environ.get("AIPB_STATE")
    if not env:
        raise ValueError("no state location: set AIPB_STATE or pass state_file=")
    return os.path.join(os.path.dirname(os.path.abspath(env)), STATE_FILE)


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and isinstance(st.get("incidents"), dict):
            return st
    except (FileNotFoundError, ValueError):
        pass
    return {"version": 1, "incidents": {}}


def _save_file(path: str, st: dict) -> None:
    atomic_write(path, json.dumps(st, indent=2, sort_keys=True) + "\n", 0o600)


def _text(detail, kind: str) -> str:
    try:
        v = detail(kind) if callable(detail) else detail
        return str(v or "").strip()
    except Exception:
        return ""


def _default_send(channels, title, body, severity, source):
    from . import notify
    return notify.send(channels, title, body, severity, source=source)


def _deliver(send, channels, title, body, severity, source) -> tuple:
    """(delivered, results). A broken channel layer counts as 'not delivered', not as a crash."""
    try:
        res = (send or _default_send)(channels, title, body, severity, source)
    except Exception as e:
        return False, {"-": f"{getattr(e, 'message', None) or e.__class__.__name__}"}
    res = res if isinstance(res, dict) else {}
    return any(v == "ok" for v in res.values()), res


# --- public API ----------------------------------------------------------------------------------

def is_open(key: str, *, state_file: str | None = None) -> bool:
    """True while the incident exists (announced or still waiting for its first delivery)."""
    try:
        return key in _load(state_path(state_file))["incidents"]
    except Exception:
        return False


def open_keys(*, state_file: str | None = None) -> list:
    try:
        return sorted(_load(state_path(state_file))["incidents"])
    except Exception:
        return []


def get(key: str, *, state_file: str | None = None) -> dict | None:
    try:
        return _load(state_path(state_file))["incidents"].get(key)
    except Exception:
        return None


def update(key: str, ok: bool, *, title: str, detail="", severity: str = "critical", channels=None,
           remind_after_minutes=DEFAULT_REMIND_MINUTES, source: str = "", now: float | None = None,
           resolved_detail: str = "", state_file: str | None = None, send=None) -> Action:
    """Feed one observation of `key`. Returns what happened (and sends at most one message). Never raises."""
    try:
        return _update(key, bool(ok), title, detail, severity, channels, remind_after_minutes, source, now,
                       resolved_detail, state_file, send)
    except Exception as e:
        return Action("error", error=f"{e.__class__.__name__}: {e}")


def _update(key, ok, title, detail, severity, channels, remind, source, now, resolved_detail, spath, send):
    now = float(now) if now is not None else time.time()
    t = style.messages()

    def dt(secs):
        return duration_text(secs, t)
    if severity not in SEVERITIES:
        severity = "critical"
    chans = _channels(channels)
    path = state_path(spath)
    st = _load(path)
    before = json.dumps(st, sort_keys=True)

    def _save(p, s):  # skip the disk when nothing changed (a healthy 5-minute cron call costs no write)
        if json.dumps(s, sort_keys=True) != before:
            _save_file(p, s)
    incs = st["incidents"]
    inc = incs.get(key)
    if inc is not None and not chans:
        chans = _channels(inc.get("channels"))
    if not chans and not (ok and inc is None):
        return Action("error", error="no channels given")

    if ok:
        if inc is None:
            return Action("none")
        if not inc.get("announced"):  # the user never heard about it: forget it quietly
            del incs[key]
            _save(path, st)
            return Action("cancelled", opened_at=inc["opened_at"])
        retry = inc.get("status") == "resolving"
        if not retry:
            inc.update(status="resolving", resolved_at=now)
        dur = inc["resolved_at"] - inc["opened_at"]
        otitle = inc.get("title") or title
        body = t("inc.resolved.body", title=otitle, duration=dt(dur), since=_clock(inc["opened_at"]))
        extra = resolved_detail or _text(detail, "resolved")
        if extra:
            body += f"\n{extra}"
        delivered, res = _deliver(send, chans, t("inc.resolved.title", title=otitle, duration=dt(dur)), body,
                                  "resolved", source or inc.get("source", ""))
        if delivered:
            del incs[key]
        _save(path, st)
        return Action("resolved" if delivered else "resolve_retry", delivered, dur, inc["opened_at"], res)

    # --- not ok ---
    if inc is None:
        inc = incs[key] = {"opened_at": now, "announced": False, "status": "open", "title": title,
                           "severity": severity, "channels": chans, "source": source, "reminders": 0,
                           "last_message_at": None, "attempts": 0, "detail": ""}
    elif inc.get("status") == "resolving":
        inc.update(status="open", resolved_at=None)  # it came back before anyone heard it was over
    inc["channels"] = chans
    if isinstance(detail, str) and detail:
        inc["detail"] = detail[:500]
    dur = now - inc["opened_at"]
    src = source or inc.get("source", "")

    if not inc["announced"]:
        retry = inc["attempts"] > 0
        inc["attempts"] += 1
        body = _text(detail, "open")
        body = (body + "\n\n" if body else "") + t("inc.opened", when=_clock(inc["opened_at"]))
        if retry:
            body += t("inc.opened.late", duration=dt(dur))
        delivered, res = _deliver(send, chans, title, body, severity, src)
        if delivered:
            inc.update(announced=True, last_message_at=now, severity=severity, title=title)
        _save(path, st)
        return Action(("open_retry" if retry else "opened") if delivered else "open_pending", delivered, dur,
                      inc["opened_at"], res)

    if _rank(severity) > _rank(inc.get("severity", "critical")):
        body = _text(detail, "escalated")
        body = (body + "\n\n" if body else "") + t("inc.escalated.body", duration=dt(dur),
                                                     since=_clock(inc["opened_at"]))
        delivered, res = _deliver(send, chans, t("inc.escalated.title", title=title), body, severity, src)
        if delivered:
            inc.update(severity=severity, last_message_at=now)
        _save(path, st)
        return Action("escalated" if delivered else "ongoing", delivered, dur, inc["opened_at"], res)

    steps = _intervals(remind)
    if steps:
        wait = steps[min(inc["reminders"], len(steps) - 1)] * 60
        if now - float(inc["last_message_at"] or inc["opened_at"]) >= wait:
            nxt = steps[min(inc["reminders"] + 1, len(steps) - 1)]
            now_text = _text(detail, "reminder")
            body = (t("inc.reminder.head", duration=dt(dur), since=_clock(inc["opened_at"])) + "\n"
                    + (f"{now_text}\n" if now_text else "")
                    + t("inc.reminder.next", next=dt(nxt * 60)))
            delivered, res = _deliver(send, chans, t("inc.reminder.title", title=inc.get("title") or title,
                                                     duration=dt(dur)), body, "warning", src)
            if delivered:
                inc.update(reminders=inc["reminders"] + 1, last_message_at=now)
            _save(path, st)
            return Action("reminder" if delivered else "ongoing", delivered, dur, inc["opened_at"], res)
    _save(path, st)
    return Action("ongoing", None, dur, inc["opened_at"])
