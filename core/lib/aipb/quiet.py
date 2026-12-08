"""Quiet hours (DESIGN.md §19): settings, "is it quiet now?", and the test clock.

Settings live in <root>/config/core.env: QUIET_START=22:00, QUIET_END=08:00, TIMEZONE=<IANA name>.
Empty start or end, or start == end, means quiet hours are off (the default). A window may cross midnight.
Quiet is decided on the wall clock in TIMEZONE (zoneinfo, so DST shifts are followed); if TIMEZONE is empty or
unknown the server's local time is used.
"""
from __future__ import annotations

import datetime
import os
import re
import time

from . import style
from .layout import Layout
from .util import AipbError, read_env, write_env

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def now_utc() -> datetime.datetime:
    """Current time (UTC, aware). AIPB_NOW (epoch seconds) overrides it, but only when AIPB_TEST is set."""
    if os.environ.get("AIPB_TEST") and os.environ.get("AIPB_NOW"):
        try:
            return datetime.datetime.fromtimestamp(float(os.environ["AIPB_NOW"]), datetime.timezone.utc)
        except ValueError:
            pass
    return datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc)


def to_dt(now) -> datetime.datetime:
    """None -> now; epoch seconds -> aware UTC datetime; datetime -> itself (naive means server local)."""
    if now is None:
        return now_utc()
    if isinstance(now, (int, float)):
        return datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    return now if now.tzinfo else now.astimezone()


def parse_hhmm(text: str) -> int:
    """'22:00' -> minutes since midnight."""
    m = _HHMM.match((text or "").strip())
    if not m:
        raise AipbError(f"{text!r} is not a time of day.", "Use 24-hour HH:MM, for example 22:00.")
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def settings(L: Layout) -> dict:
    """{"start": min|None, "end": min|None, "tz": name, "on": bool}. Bad values count as off."""
    env = read_env(L.core_env)
    try:
        start, end = parse_hhmm(env.get("QUIET_START", "")), parse_hhmm(env.get("QUIET_END", ""))
    except AipbError:
        return {"start": None, "end": None, "tz": env.get("TIMEZONE", ""), "on": False}
    return {"start": start, "end": end, "tz": env.get("TIMEZONE", ""), "on": start != end}


def local(dt: datetime.datetime, tz_name: str) -> datetime.datetime:
    """dt on the wall clock of tz_name; the server's local time if the name is empty or unknown."""
    try:
        from zoneinfo import ZoneInfo
        if tz_name:
            return dt.astimezone(ZoneInfo(tz_name))
    except Exception:  # no zoneinfo (py < 3.9), unknown or malformed zone name
        pass
    return dt.astimezone()


def is_quiet(L: Layout, now=None) -> bool:
    s = settings(L)
    if not s["on"]:
        return False
    t = local(to_dt(now), s["tz"])
    minute = t.hour * 60 + t.minute
    if s["start"] < s["end"]:
        return s["start"] <= minute < s["end"]
    return minute >= s["start"] or minute < s["end"]  # crosses midnight


def set_hours(L: Layout, start: str, end: str) -> str:
    a, b = parse_hhmm(start), parse_hhmm(end)
    if a == b:
        return off(L)
    env = read_env(L.core_env)
    env["QUIET_START"], env["QUIET_END"] = fmt(a), fmt(b)
    write_env(L.core_env, env)
    return style.messages(L)("quiet.set", start=fmt(a), end=fmt(b))


def off(L: Layout) -> str:
    env = read_env(L.core_env)
    env["QUIET_START"] = env["QUIET_END"] = ""
    write_env(L.core_env, env)
    return style.messages(L)("quiet.off")


def show(L: Layout) -> str:
    s = settings(L)
    t = style.messages(L)
    if not s["on"]:
        return t("quiet.off")
    return t("quiet.show", start=fmt(s["start"]), end=fmt(s["end"]), tz=s["tz"] or t("quiet.tz_local"),
             state=t("quiet.state_now" if is_quiet(L) else "quiet.state_not"))
