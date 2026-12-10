"""Reminders: delivers due reminders. Cron calls this every minute (`aipb run reminders`).

Each run: take the reminders that are due (oldest first, at most MAX_PER_RUN), send each one through the
configured channels (severity info, title = the text; core's quiet hours apply inside notify), and only when a
channel accepted it, mark it sent (a one-off disappears, a repeat moves to its next time). A reminder that
could not be delivered stays due and is retried every minute. After downtime everything that was missed goes
out once, worded "overdue by 2 h". No AI. Autonomy 0.

Standard library only. Environment from aipb: AIPB_CONFIG, AIPB_PLAYBOOK_DIR, AIPB_ROOT.
Test hook: REMINDERS_NOW (epoch seconds or ISO) replaces the clock.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile

try:
    from aipb import notify, reminders
    from aipb.util import AipbError
except ImportError:  # run outside aipb: main() reports it
    notify = reminders = AipbError = None

MAX_PER_RUN = 20
LATE_AFTER = datetime.timedelta(minutes=5)   # under this, a reminder is simply "now"
DEFAULTS = {"SNOOZE_HINT": "on"}


class ConfigError(Exception):
    pass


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


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set reminders ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("reminders")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(raw: dict) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    channels = route_channels()
    return {"channels": channels, "snooze_hint": cfg["SNOOZE_HINT"].strip().lower() in ("on", "yes", "true", "1")}


def write_summary(pdir: str, status: str, line: str) -> None:
    """One-line status for `aipb status` (core summary.py, when present, reads this file). Never raises.
    The line holds counts and times only, never the text of a reminder."""
    try:
        body = {"status": status, "line": line,
                "updated": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()}
        fd, tmp = tempfile.mkstemp(dir=pdir, prefix=".tmp-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=2, sort_keys=True)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, os.path.join(pdir, "summary.json"))
    except Exception as e:  # the status line is nice to have, never a reason to fail
        print(f"note: could not write summary.json: {e.__class__.__name__}")


def message(rec: dict, now, zone, snooze_hint: bool) -> tuple:
    """(title, body) for one due reminder."""
    when = reminders.effective(rec)
    late = now - when
    cat = reminders._catalog()  # same wording source as the lines below (None = English)

    def tx(key, **v):
        return reminders.word(key, cat, **v)

    time_text = reminders.describe_time(when, zone, cat)
    if late >= LATE_AFTER:
        lines = [tx("msg.overdue", time=time_text, late=reminders.human_duration(late.total_seconds(), cat))]
    else:
        lines = [tx("msg.due", time=time_text)]
    if rec.get("repeat"):
        nxt = reminders.next_after(rec, now, zone)
        rep = reminders.describe_repeat(rec["repeat"], cat)
        lines.append(tx("msg.repeats_next", repeat=rep, next=reminders.describe_time(nxt, zone, cat)) if nxt
                     else tx("msg.repeats", repeat=rep))
    if snooze_hint:
        lines.append(tx("msg.snooze", id=rec["id"]))
    return rec["text"], "\n".join(lines)


def section(name: str) -> int:
    """`--section upcoming`: reminders due in the next 24 hours (read-only, for bundles; DESIGN.md §24.4)."""
    if name != "upcoming":
        print(f"unknown section {name!r}", file=sys.stderr)
        return 2
    now, zone = reminders.now(), reminders.tz()
    horizon = now + datetime.timedelta(hours=24)
    for rec in reminders.list(upcoming=False):
        when = reminders.effective(rec)
        if when and when <= horizon:
            print(f"- {reminders.describe_time(when, zone)}  {rec['text']}")
    return 0


def main() -> int:
    if reminders is None:
        print("error: this playbook must be run through `aipb run reminders`.")
        return 1
    if sys.argv[1:2] == ["--section"]:
        try:
            return section(sys.argv[2] if len(sys.argv) > 2 else "")
        except AipbError as e:
            print(e.message, file=sys.stderr)
            return 1
    pdir = os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.dirname(os.environ.get("AIPB_CONFIG", "")) or "."
    try:
        cfg = load_config(read_env(os.environ.get("AIPB_CONFIG", "")))
        now = reminders.now()
        zone = reminders.tz()
        todo = reminders.due(now)
    except (ConfigError, AipbError) as e:
        text = getattr(e, "message", None) or str(e)
        print(f"error: {text}")
        write_summary(pdir, "problem", reminders.word("summary.cannot_run"))
        return 1

    sent = failed = 0
    for rec in todo[:MAX_PER_RUN]:
        title, body = message(rec, now, zone, cfg["snooze_hint"])
        try:
            res = notify.send(cfg["channels"], title, body, "info", source="reminders")
        except Exception as e:  # e.g. no channel configured at all: nothing was delivered
            res = {"-": f"{e.__class__.__name__}: {getattr(e, 'message', e)}"}
        if notify.delivered(res):
            reminders.mark_sent(rec["id"], _now=now)
            sent += 1
            print(f"note: sent {rec['id']}" + (" (late)" if now - reminders.effective(rec) >= LATE_AFTER else ""))
        else:
            failed += 1
            print(f"FAILED {rec['id']}: " + "; ".join(f"{k}: {v}" for k, v in res.items())[:300])
            break  # channels are down: don't hammer them for every reminder, retry next minute
    waiting = len(todo) - sent - failed
    if waiting > 0 and not failed:
        print(f"note: {waiting} more due, they go out next minute (max {MAX_PER_RUN} per run)")

    try:
        pending = reminders.list(upcoming=False)
    except AipbError:
        pending = []
    overdue = len(todo) - sent
    if overdue and failed:
        write_summary(pdir, "warn", reminders.word("summary.undelivered", n=overdue))
    else:
        future = [r for r in pending if reminders.effective(r) > now]
        line = reminders.word("summary.none")
        if pending:
            line = (reminders.word("summary.pending_next", n=len(pending),
                                   next=reminders.describe_time(reminders.effective(future[0]), zone)) if future
                    else reminders.word("summary.pending", n=len(pending)))
        write_summary(pdir, "ok", line)
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
