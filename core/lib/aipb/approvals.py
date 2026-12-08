"""Approve from the phone: Telegram buttons that trigger a pre-registered action id. See DESIGN.md §18.

    from aipb import approvals
    rid = approvals.request("disk-janitor", "journal-vacuum", "Vacuum the journal?", "Frees ~1.2 GB.")
    ...                                   # later, in a normal run of the same playbook:
    for d in approvals.take_decided("disk-janitor"):
        if d["decision"] == "approved" and d["action_id"] == "journal-vacuum":
            ...                           # the playbook runs ITS OWN code for that id

A button never carries a command: it carries a random single-use token. The playbook decides what an
action id means. `aipb poll` (cron, every minute, only while a playbook declares `"approvals": true`)
fetches Telegram updates by polling; nothing listens on a port.
"""
from __future__ import annotations

import datetime
import os
import re
import secrets

from . import channels as _channels
from . import layout, notify, style
from .layout import Layout
from .util import AipbError, LockBusy, file_lock, read_json, write_json

DEFAULT_TTL_MINUTES = 30
MAX_TTL_MINUTES = 24 * 60
KEEP_DECIDED_DAYS = 7
MAX_ENTRIES = 500
ACTION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
DECISIONS = ("approved", "dismissed", "expired")
VERB = {"a": "approved", "d": "dismissed"}


# --- small helpers ----------------------------------------------------------------------------

def _now(now) -> datetime.datetime:
    if now is None:
        return datetime.datetime.now(datetime.timezone.utc)
    if isinstance(now, (int, float)):
        return datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=datetime.timezone.utc)


def _iso(t: datetime.datetime) -> str:
    return t.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _parse(s: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(s)


def _clock(t: datetime.datetime) -> str:
    return t.astimezone().strftime("%H:%M")


def _layout() -> Layout | None:
    root = layout.find_root()
    if root and Layout(root).is_installed():
        return Layout(root)
    return None


def _paths(L: Layout) -> tuple:
    return L.p("state", "approvals.json"), L.p("state", "approvals.lock")


def _log(L: Layout, line: str) -> None:
    """One line per event; never message text, tokens or secrets."""
    try:
        notify._log(L, f"approvals {line}")
    except OSError:
        pass


def _telegram(L: Layout):
    """The configured Telegram channel, or None (not set up / unreadable)."""
    try:
        ch = notify.load("telegram", L)
    except AipbError:
        return None
    return ch if str(ch.cfg.get("CHAT_ID", "")).strip() and ch.cfg.get("BOT_TOKEN") else None


class _State:
    """Lock + load/save of <root>/state/approvals.json (0600, atomic)."""

    def __init__(self, L: Layout, blocking: bool = True):
        self.path, self.lock = _paths(L)
        self.blocking = blocking

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        self._ctx = file_lock(self.lock, blocking=self.blocking)
        self._ctx.__enter__()
        st = read_json(self.path, None)
        self.state = st if isinstance(st, dict) else {}
        self.state.setdefault("offset", 0)
        self.state.setdefault("requests", {})
        return self

    def save(self) -> None:
        write_json(self.path, self.state, 0o600)

    def __exit__(self, *a):
        return self._ctx.__exit__(*a)


def _prune(state: dict, t: datetime.datetime) -> None:
    """Drop decided/expired entries older than 7 days; hard cap on the total number."""
    reqs = state["requests"]
    limit = _iso(t - datetime.timedelta(days=KEEP_DECIDED_DAYS))
    for tok in [k for k, r in reqs.items() if r["status"] != "pending" and r.get("closed", "") < limit]:
        del reqs[tok]
    if len(reqs) > MAX_ENTRIES:  # oldest closed ones first
        closed = sorted((k for k, r in reqs.items() if r["status"] != "pending"), key=lambda k: reqs[k]["closed"])
        for k in closed[:len(reqs) - MAX_ENTRIES]:
            del reqs[k]


def _expire(state: dict, t: datetime.datetime) -> None:
    for r in state["requests"].values():
        if r["status"] == "pending" and _parse(r["expires"]) <= t:
            r.update(status="expired", decided_at=r["expires"], closed=r["expires"], edit=True)


def _text(r: dict, result: str) -> str:
    return f"{style.with_icon('warning', r['title'])}\n\n{result}"


# --- public contract --------------------------------------------------------------------------

def request(playbook_id: str, action_id: str, title: str, detail: str = "", *,
            ttl_minutes: int = DEFAULT_TTL_MINUTES, channels=None, now=None) -> str:
    """Ask on the phone. Returns the request id (the token), or "" if it could not be sent. Never raises."""
    L = None
    try:
        if not ACTION_RE.match(str(action_id or "")):
            return ""
        ttl = max(1, min(int(ttl_minutes), MAX_TTL_MINUTES))
        if channels is not None:
            chans = [channels] if isinstance(channels, str) else list(channels)
            if "telegram" not in chans:  # only Telegram has buttons
                return ""
        L = _layout()
        if not L or playbook_id not in (read_json(L.registry) or {}).get("playbooks", {}):
            return ""
        ch = _telegram(L)
        if not ch:
            return ""
        msgs = style.messages(L)
        t = _now(now)
        with _State(L) as s:
            _prune(s.state, t)
            if len(s.state["requests"]) >= MAX_ENTRIES:
                return ""
            token = secrets.token_urlsafe(16)
            expires = t + datetime.timedelta(minutes=ttl)
            r = {"playbook": playbook_id, "action_id": action_id, "title": str(title)[:200].strip(),
                 "status": "pending", "created": _iso(t), "expires": _iso(expires), "consumed": False}
            body = (f"{str(detail).strip()}\n\n" if str(detail).strip() else "") + msgs("approval.valid_until", time=_clock(expires))
            res = ch.send_with_buttons(_channels.Message(r["title"], body, "warning"),
                                       [[("✅ " + msgs("approval.approve"), f"{token}.a"), ("⏳ " + msgs("approval.later"), f"{token}.d")]])
            r["message_id"] = (res or {}).get("message_id")
            s.state["requests"][token] = r
            s.save()
            _log(L, f"requested {playbook_id}/{action_id} ttl={ttl}m")
            return token
    except Exception as e:  # a failed phone message must never break the playbook
        if L:
            _log(L, f"request failed: {e.__class__.__name__}")
        return ""


def take_decided(playbook_id: str, *, now=None) -> list:
    """Decided requests of this playbook, each returned exactly once. Pending ones past their time
    come back as "expired"."""
    L = _layout()
    if not L or not os.path.exists(_paths(L)[0]):
        return []
    out = []
    with _State(L) as s:
        _expire(s.state, _now(now))
        for tok, r in s.state["requests"].items():
            if r["playbook"] == playbook_id and r["status"] in DECISIONS and not r["consumed"]:
                r["consumed"] = True
                out.append({"id": tok, "action_id": r["action_id"], "decision": r["status"],
                            "decided_at": r["decided_at"]})
        if out:
            s.save()
    return sorted(out, key=lambda d: d["decided_at"])


def poll(now=None) -> int:
    """Fetch Telegram updates once, apply decisions, edit the messages. Returns the number of decisions
    applied (approved or dismissed). Never raises for Telegram problems; does nothing without Telegram."""
    L = _layout()
    ch = _telegram(L) if L else None
    if not ch:
        return 0
    try:
        with _State(L, blocking=False) as s:
            return _poll(L, ch, s, _now(now))
    except LockBusy:
        return 0
    except AipbError as e:
        _log(L, f"poll failed: {e.message}"[:200].replace(ch.cfg["BOT_TOKEN"], "***"))
        return 0


def _best_effort(fn, *args) -> None:
    try:
        fn(*args)
    except AipbError:
        pass


def _poll(L: Layout, ch, s: _State, t: datetime.datetime) -> int:
    state, done = s.state, 0
    try:
        _expire(state, t)
        for r in state["requests"].values():
            if r.pop("edit", False):
                _best_effort(ch.edit_message, r.get("message_id"), _text(r, "⌛ " + style.messages(L)("approval.expired")))
        for u in ch.get_updates(int(state["offset"])):
            state["offset"] = max(int(state["offset"]), int(u.get("update_id", 0)) + 1)
            cq = u.get("callback_query")
            if not isinstance(cq, dict):
                _log(L, "ignored: not a button press")  # free text and everything else; never read
                continue
            done += _callback(L, ch, state, cq, t)
        _prune(state, t)
    finally:
        s.save()
    return done


def _callback(L: Layout, ch, state: dict, cq: dict, t: datetime.datetime) -> int:
    chat_id = str(ch.cfg["CHAT_ID"]).strip()
    msg = cq.get("message") or {}
    if str((cq.get("from") or {}).get("id", "")) != chat_id or str((msg.get("chat") or {}).get("id", "")) != chat_id:
        _log(L, "ignored: button from another chat or user")  # no answer: don't talk to strangers
        return 0
    cid = cq.get("id", "")
    token, _, verb = str(cq.get("data", "")).rpartition(".")
    r = state["requests"].get(token) if verb in VERB else None
    if r is None or r["status"] != "pending" or r.get("message_id") not in (None, msg.get("message_id")):
        _log(L, "ignored: unknown, used, expired or mismatched token")
        _best_effort(ch.answer_callback, cid, style.messages(L)("approval.toast_expired"))
        return 0
    decision = VERB[verb]
    r.update(status=decision, decided_at=_iso(t), closed=_iso(t))
    _log(L, f"{decision} {r['playbook']}/{r['action_id']}")
    msgs = style.messages(L)
    shown = msgs("approval.approved_at", time=_clock(t)) if decision == "approved" else msgs("approval.dismissed")
    _best_effort(ch.answer_callback, cid, shown)
    _best_effort(ch.edit_message, r.get("message_id"), _text(r, ("✅ " if decision == "approved" else "⏳ ") + shown))
    return 1


def purge(L: Layout, playbook_id: str) -> None:
    """Uninstall: forget this playbook's requests; remove the state files if nothing is left."""
    path, lock = _paths(L)
    if not os.path.exists(path):
        return
    with _State(L) as s:
        s.state["requests"] = {k: r for k, r in s.state["requests"].items() if r["playbook"] != playbook_id}
        empty = not s.state["requests"]
        if not empty:
            s.save()
    if empty:
        for p in (path, lock):
            if os.path.exists(p):
                os.unlink(p)
        try:
            os.rmdir(os.path.dirname(path))  # only if nothing else lives in state/
        except OSError:
            pass
