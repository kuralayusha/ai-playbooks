"""Delivery layer C7 (DESIGN.md §25): who gets what, where and when. One file, config/delivery.json.

Two things live in it:

* **Routes**: per playbook, `mode` on | ask | off and the channels. Playbooks never read channel ids from their
  own settings; they call `channels_for(<id>)` (or `send(...)`). `off` and `ask` send nothing (the user chose it).
* **Bundles**: one combined message built from C6 sections (sections.py), with its own channels and schedule
  (times, days, or every N hours). `run_bundles()` is what the core cron job `aipb delivery run` calls.

Scheduling state (the last slot sent per bundle) is in <root>/state/delivery.json.
"""
from __future__ import annotations

import datetime
import os
import re

from . import channels as channel_mod
from . import layout, notify, quiet, sections
from .layout import Layout
from .util import AipbError, LockBusy, file_lock, read_json, write_json

MODES = ("on", "ask", "off")
KINDS = ("alert", "report")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
CATCH_UP_END = 23 * 60 + 59        # a slot missed because the server was off is sent until the next slot / end of day
NEARBY_MINUTES = 30                # two bundles on one channel this close get a "merge them?" hint
SECTION_MAX = 3000


class Channels(list):
    """A list of channel ids that remembers the route it came from. `notify.send` treats an `off` route
    (mode off or ask) as "accepted, nothing to send", so a playbook that retries until delivered does not loop."""
    mode = "on"


def _layout(L: Layout | None = None) -> Layout:
    if L:
        return L
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed.", "Run `aipb init` first.")
    return Layout(root)


def _file(L: Layout) -> str:
    return L.p("config", "delivery.json")


def _state_file(L: Layout) -> str:
    return L.p("state", "delivery.json")


def load(L: Layout | None = None) -> dict:
    L = _layout(L)
    d = read_json(_file(L), None) or {}
    d.setdefault("schema", 1)
    d.setdefault("routes", {})
    d.setdefault("bundles", {})
    return d


def save(d: dict, L: Layout | None = None) -> None:
    L = _layout(L)
    write_json(_file(L), d)


def _installed(L: Layout) -> dict:
    return (read_json(L.registry, None) or {}).get("playbooks", {})


def _check_channels(L: Layout, ids: list, need: bool) -> list:
    have = notify.configured(L)
    ids = [c.strip() for c in ids if c and c.strip()]
    for c in ids:
        channel_mod.get(c)  # unknown id -> plain error
        if c not in have:
            raise AipbError(f"Channel {c} is not set up.", f"Set it up with `aipb channel add {c}` (configured: "
                                                          f"{', '.join(have) or 'none'}).")
    if need and not ids:
        raise AipbError("Give at least one channel.", f"Configured channels: {', '.join(have) or 'none'}.")
    return list(dict.fromkeys(ids))


def _hhmm(text: str) -> str:
    return quiet.fmt(quiet.parse_hhmm(text))


def _days(text: str) -> str:
    t = (text or "daily").strip().lower().replace(" ", "")
    if t in ("daily", "weekdays", "weekends"):
        return t
    parts = [p for p in t.split(",") if p]
    if not parts or any(p not in DAY_NAMES for p in parts):
        raise AipbError(f"Days must be daily, weekdays, weekends or a list like mon,wed,fri (got {text!r}).")
    return ",".join(parts)


def _day_ok(days: str, weekday: int) -> bool:
    if days == "daily":
        return True
    if days == "weekdays":
        return weekday < 5
    if days == "weekends":
        return weekday >= 5
    return DAY_NAMES[weekday] in days.split(",")


# --- routes ----------------------------------------------------------------------------------

def route_set(pid: str, mode: str, channels: list | None = None, kind: str | None = None) -> list:
    """Create or change a playbook's route. Returns warnings (plain language) for the assistant to relay."""
    L = _layout()
    if mode not in MODES:
        raise AipbError(f"Mode must be one of {', '.join(MODES)}.",
                        "on = send to the channels; ask = nothing is pushed, ask the assistant when you want it; off = never.")
    inst = _installed(L)
    if pid not in inst:
        raise AipbError(f"{pid} is not installed.", "See `aipb list`.")
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    kind = kind or (m.get("delivery") or {}).get("kind") or "alert"
    if kind not in KINDS:
        raise AipbError(f"Kind must be one of {', '.join(KINDS)}.")
    ids = _check_channels(L, channels or [], need=(mode == "on"))
    warns = []
    with file_lock(L.lock):
        d = load(L)
        d["routes"][pid] = {"mode": mode, "channels": ids, "kind": kind}
        save(d, L)
    if mode == "off" and kind == "alert":
        warns.append(f"{pid} will not notify you at all. If something goes wrong you will not be told; "
                     "`aipb status` still shows it.")
    return warns


def route_rm(pid: str) -> str:
    L = _layout()
    with file_lock(L.lock):
        d = load(L)
        if pid not in d["routes"]:
            raise AipbError(f"{pid} has no route.", "See `aipb delivery show`.")
        del d["routes"][pid]
        save(d, L)
    return f"Route of {pid} removed."


def channels_for(pid: str, L: Layout | None = None) -> Channels:
    """The channel ids a playbook must send to. Raises when no route exists yet (the delivery step was skipped).
    A route with mode off or ask returns an empty list whose `.mode` says why; pass it to `notify.send`."""
    L = _layout(L)
    r = load(L)["routes"].get(pid)
    if not r:
        raise AipbError(f"{pid} has no delivery route yet.",
                        f"Run the delivery step: `aipb delivery route set {pid} --mode on --channels <id>` "
                        "(see `aipb channel list`), or `--mode off` if the user wants no notifications.")
    out = Channels(r["channels"] if r["mode"] == "on" else [])
    out.mode = r["mode"]
    if r["mode"] == "on" and not out:
        raise AipbError(f"The route of {pid} has no channels.", f"Fix it: `aipb delivery route set {pid} --mode on --channels <id>`.")
    return out


# --- bundles ---------------------------------------------------------------------------------

def _bundle_member(spec: str) -> dict:
    if ":" not in spec:
        raise AipbError(f"A bundle member looks like <playbook>:<section>, not {spec!r}.", "See `aipb sections list`.")
    pid, sid = spec.split(":", 1)
    return {"playbook": pid, "section": sid}


def _schedule(times: str, days: str, every_hours, frm: str, to: str) -> dict:
    sch = {"days": _days(days)}
    if every_hours not in (None, "", 0):
        n = int(every_hours)
        if not 1 <= n <= 12:
            raise AipbError("--every-hours must be a whole number from 1 to 12.")
        if times:
            raise AipbError("Give times OR --every-hours, not both.")
        sch.update(every_hours=n, **{"from": _hhmm(frm or "07:00"), "to": _hhmm(to or "22:00")})
    else:
        ts = sorted({_hhmm(t) for t in (times or "").replace(" ", "").split(",") if t})
        if not ts:
            raise AipbError("Give the time(s) the bundle goes out, e.g. --times 08:00 (or --every-hours 3).")
        sch["times"] = ts
    return sch


def slots(sch: dict) -> list:
    """The minutes of the day (sorted) at which a bundle with this schedule is due."""
    if sch.get("times"):
        return sorted(quiet.parse_hhmm(t) for t in sch["times"])
    a, b = quiet.parse_hhmm(sch["from"]), quiet.parse_hhmm(sch["to"])
    step = int(sch["every_hours"]) * 60
    return list(range(a, b + 1, step)) if a <= b else []


def bundle_set(bid: str, title: str, channels: list, times: str = "", days: str = "daily", every_hours=None,
               frm: str = "", to: str = "", skip_if_empty: bool = True, members: list | None = None) -> list:
    """Create a bundle or change its settings (members stay unless `members` is given). Returns warnings."""
    L = _layout()
    if not ID_RE.match(bid or ""):
        raise AipbError(f"Invalid bundle id {bid!r}.", "Use a-z, 0-9 and '-', e.g. morning.")
    ids = _check_channels(L, channels, need=True)
    sch = _schedule(times, days, every_hours, frm, to)
    with file_lock(L.lock):
        d = load(L)
        cur = d["bundles"].get(bid, {})
        mem = [_bundle_member(x) for x in members] if members is not None else cur.get("members", [])
        for x in mem:
            sections.check_exists(L, f"{x['playbook']}:{x['section']}")
        d["bundles"][bid] = {"title": title or cur.get("title") or bid, "channels": ids, "schedule": sch,
                             "members": mem, "skip_if_empty": bool(skip_if_empty), "enabled": cur.get("enabled", True)}
        save(d, L)
    sync_schedule(L)
    return bundle_warnings(L, d, bid)


def bundle_warnings(L: Layout, d: dict, bid: str) -> list:
    b = d["bundles"][bid]
    out = []
    qs = quiet.settings(L)
    mine = slots(b["schedule"])
    if qs["on"]:
        for m in mine:
            inside = (qs["start"] <= m < qs["end"]) if qs["start"] < qs["end"] else (m >= qs["start"] or m < qs["end"])
            if inside:
                out.append(f"{quiet.fmt(m)} is inside your quiet hours ({quiet.fmt(qs['start'])}-{quiet.fmt(qs['end'])}): "
                           "this bundle is held and arrives when quiet hours end.")
                break
    for oid, o in d["bundles"].items():
        if oid == bid:
            continue
        shared = set(o["channels"]) & set(b["channels"])
        near = [c for a in mine for c in slots(o["schedule"]) if abs(a - c) <= NEARBY_MINUTES] if shared else []
        if near:
            out.append(f"{oid} also goes to {', '.join(sorted(shared))} around {quiet.fmt(near[0])}: "
                       f"two messages close together. Merge them into one bundle? (`aipb delivery bundle add {bid} <playbook>:<section>`)")
            break
    seen = {}
    for oid, o in d["bundles"].items():
        for m in o["members"]:
            seen.setdefault((m["playbook"], m["section"]), []).append(oid)
    for m in b["members"]:
        others = [x for x in seen.get((m["playbook"], m["section"]), []) if x != bid]
        if others:
            out.append(f"{m['playbook']}:{m['section']} is also in {', '.join(others)}: it will arrive twice.")
    return out


def bundle_add(bid: str, member: str, position: int | None = None) -> list:
    L = _layout()
    m = _bundle_member(member)
    sections.check_exists(L, member)
    with file_lock(L.lock):
        d = load(L)
        b = _need_bundle(d, bid)
        if any(x == m for x in b["members"]):
            raise AipbError(f"{member} is already in {bid}.", "Move it with `aipb delivery bundle move`.")
        b["members"].insert(len(b["members"]) if position is None else max(position - 1, 0), m)
        save(d, L)
    return bundle_warnings(L, d, bid)


def bundle_move(bid: str, member: str, position: int) -> str:
    L = _layout()
    m = _bundle_member(member)
    with file_lock(L.lock):
        d = load(L)
        b = _need_bundle(d, bid)
        if m not in b["members"]:
            raise AipbError(f"{member} is not in {bid}.")
        b["members"].remove(m)
        b["members"].insert(max(position - 1, 0), m)
        save(d, L)
    return f"{member} is now number {min(max(position, 1), len(b['members']))} in {bid}."


def bundle_remove_member(bid: str, member: str) -> str:
    L = _layout()
    m = _bundle_member(member)
    with file_lock(L.lock):
        d = load(L)
        b = _need_bundle(d, bid)
        if m not in b["members"]:
            raise AipbError(f"{member} is not in {bid}.")
        b["members"].remove(m)
        save(d, L)
    return f"{member} removed from {bid}."


def bundle_rm(bid: str) -> str:
    L = _layout()
    with file_lock(L.lock):
        d = load(L)
        _need_bundle(d, bid)
        del d["bundles"][bid]
        save(d, L)
    sync_schedule(L)
    return f"Bundle {bid} removed."


def bundle_enable(bid: str, on: bool) -> str:
    L = _layout()
    with file_lock(L.lock):
        d = load(L)
        _need_bundle(d, bid)["enabled"] = on
        save(d, L)
    return f"Bundle {bid} is {'on' if on else 'off'}."


def _need_bundle(d: dict, bid: str) -> dict:
    if bid not in d["bundles"]:
        raise AipbError(f"No bundle called {bid}.", f"Existing: {', '.join(d['bundles']) or 'none'}.")
    return d["bundles"][bid]


# --- lifecycle -------------------------------------------------------------------------------

def forget_playbook(L: Layout, pid: str) -> list:
    """Uninstall: drop the playbook's route and its places in bundles; delete bundles that end up empty.
    Returns plain-language notes. Does nothing (and returns []) when there is no delivery.json."""
    if not os.path.exists(_file(L)):
        return []
    notes = []
    d = load(L)
    if d["routes"].pop(pid, None) is not None:
        notes.append(f"removed the delivery route of {pid}")
    for bid in list(d["bundles"]):
        b = d["bundles"][bid]
        n = len(b["members"])
        b["members"] = [m for m in b["members"] if m["playbook"] != pid]
        if len(b["members"]) != n:
            notes.append(f"removed {pid} from bundle {bid}")
            if not b["members"]:
                del d["bundles"][bid]
                notes.append(f"bundle {bid} had no sections left and was removed")
    if not d["routes"] and not d["bundles"]:
        # nothing left to remember: leave no empty files behind
        for f in (_file(L), L.p("state", "delivery.json"), L.p("state", "delivery.lock")):
            if os.path.exists(f):
                os.unlink(f)
        try:
            os.rmdir(L.p("state"))      # only if that left it empty
        except OSError:
            pass
    else:
        save(d, L)
    sync_schedule(L)
    return notes


def users_of_channel(L: Layout, cid: str) -> list:
    """Plain descriptions of every route and bundle that sends to this channel."""
    d = load(L)
    out = [f"route of {p}" for p, r in sorted(d["routes"].items()) if cid in r["channels"]]
    out += [f"bundle {b}" for b, v in sorted(d["bundles"].items()) if cid in v["channels"]]
    return out


def detach_channel(L: Layout, cid: str) -> list:
    """Remove a channel from every route and bundle. A route or bundle left without channels is switched off
    (route mode off, bundle disabled): the user decided to remove the channel, nothing is sent elsewhere."""
    d = load(L)
    notes = []
    for p, r in d["routes"].items():
        if cid in r["channels"]:
            r["channels"] = [c for c in r["channels"] if c != cid]
            if not r["channels"] and r["mode"] == "on":
                r["mode"] = "off"
                notes.append(f"{p}: that was its only channel, notifications are now off")
            else:
                notes.append(f"{p}: no longer sends to {cid}")
    for b, v in d["bundles"].items():
        if cid in v["channels"]:
            v["channels"] = [c for c in v["channels"] if c != cid]
            if not v["channels"]:
                v["enabled"] = False
                notes.append(f"bundle {b}: that was its only channel, the bundle is switched off")
            else:
                notes.append(f"bundle {b}: no longer sends to {cid}")
    save(d, L)
    sync_schedule(L)
    return notes


def show(L: Layout | None = None) -> list:
    L = _layout(L)
    d = load(L)
    inst = _installed(L)
    out = ["Routes (who sends where):"]
    for pid in sorted(inst):
        r = d["routes"].get(pid)
        own = (read_json(L.pb(pid, "code", "playbook.json")) or {}).get("delivery", {}).get("kind")
        if not r and not own:
            out.append(f"  {pid:<18} sends no messages of its own (its sections can go into a bundle)")
        elif not r:
            out.append(f"  {pid:<18} NOT SET UP (run the delivery step)")
        elif r["mode"] == "on":
            out.append(f"  {pid:<18} on   -> {', '.join(r['channels'])}  [{r['kind']}]")
        else:
            out.append(f"  {pid:<18} {r['mode']:<4} (nothing is pushed)  [{r['kind']}]")
    for pid in sorted(set(d["routes"]) - set(inst)):
        out.append(f"  {pid:<18} (playbook is not installed any more)")
    out += ["", "Bundles (one combined message):"]
    if not d["bundles"]:
        out.append("  none")
    for bid, b in sorted(d["bundles"].items()):
        sch = b["schedule"]
        when = (f"at {', '.join(sch['times'])}" if sch.get("times")
                else f"every {sch['every_hours']} h between {sch['from']} and {sch['to']}")
        out.append(f"  {bid}: \"{b['title']}\" -> {', '.join(b['channels'])}, {when}, {sch['days']}"
                   + ("" if b["enabled"] else "  (OFF)") + ("" if b["skip_if_empty"] else "  (sends even when empty)"))
        for i, m in enumerate(b["members"], 1):
            out.append(f"      {i}. {m['playbook']}:{m['section']}")
    return out


# --- the cron job ----------------------------------------------------------------------------

BUNDLE_MARKER = "core-bundles"


def sync_schedule(L: Layout) -> None:
    """The core job `aipb delivery run` (every 5 minutes) exists only while at least one enabled bundle does.
    Added through the core journal, removed with the last bundle (same pattern as the approvals poll)."""
    from . import manager, schedule
    from .journal import Journal
    want = any(b.get("enabled", True) for b in load(L)["bundles"].values())
    backend = schedule.backend()
    have = BUNDLE_MARKER in backend.markers()
    if want and not have:
        Journal(L.journal("core"), L.root).schedule(BUNDLE_MARKER, "*/5 * * * *", manager.cron_command(L, "delivery run"))
    elif have and not want:
        backend.remove(BUNDLE_MARKER)
        Journal(L.journal("core"), L.root).forget_schedule(BUNDLE_MARKER)


def _tz_now(L: Layout, now=None) -> datetime.datetime:
    return quiet.local(quiet.to_dt(now), quiet.settings(L)["tz"])


def due_slot(sch: dict, last: str, t: datetime.datetime):
    """The slot (local datetime) that should go out now, or None. A missed slot is caught up until the next slot
    (the last one until the end of the day). `last` is the ISO text of the slot sent last."""
    if not _day_ok(sch["days"], t.weekday()):
        return None
    minute = t.hour * 60 + t.minute
    mine = [m for m in slots(sch) if m <= minute]
    if not mine:
        return None
    slot = mine[-1]
    later = [m for m in slots(sch) if m > slot]
    if later and minute >= later[0]:
        return None
    if minute > CATCH_UP_END:
        return None
    when = t.replace(hour=slot // 60, minute=slot % 60, second=0, microsecond=0)
    if last and last >= when.isoformat(timespec="minutes"):
        return None
    return when


def compose(L: Layout, b: dict, now=None) -> tuple:
    """(blocks, problems): blocks = [(heading, text)] of non-empty sections in the user's order; a failing section
    becomes one line in problems and the others still go."""
    blocks, problems = [], []
    for m in b["members"]:
        ref = f"{m['playbook']}:{m['section']}"
        res = sections.render(L, ref)
        if res["status"] == "ok":
            blocks.append((res["title"], res["text"][:SECTION_MAX]))
        elif res["status"] == "error":
            problems.append(f"{res['title']} unavailable: {res['text']}")
    return blocks, problems


def split_message(title: str, blocks: list, problems: list, limit: int) -> list:
    """Messages [(title, body)] that fit `limit` characters each, cut on section boundaries only (a section longer
    than the limit is cut inside, with a marker)."""
    room = max(limit - 300, 200)  # the channel adds an icon, a footer and the host name
    parts = [f"{h}\n{t}" for h, t in blocks] + problems
    chunks, cur = [], ""
    for p in parts:
        if len(p) > room:
            p = p[:room - 12].rstrip() + "…(cut)"
        if cur and len(cur) + 2 + len(p) > room:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    n = len(chunks)
    return [(title if n == 1 else f"{title} ({i}/{n})", c) for i, c in enumerate(chunks, 1)]


def _limit(L: Layout, ids: list) -> int:
    lims = []
    for c in ids:
        try:
            lims.append(notify.load(c, L).max_chars())
        except AipbError:
            pass
    return min(lims) if lims else 4000


def run_bundles(now=None) -> list:
    """Send every bundle that is due. Returns plain-language lines. A slot is marked done only after at least one
    channel accepted the message (or there was nothing to send and the bundle skips empty ones)."""
    L = _layout()
    t = _tz_now(L, now)
    out = []
    os.makedirs(L.p("state"), mode=0o700, exist_ok=True)
    try:
        lock = file_lock(L.p("state", "delivery.lock"), blocking=False)
        lock.__enter__()
    except LockBusy:
        return ["busy: another delivery run is in progress"]
    try:
        d = load(L)
        state = read_json(_state_file(L), None) or {"bundles": {}}
        for bid, b in sorted(d["bundles"].items()):
            if not b.get("enabled", True) or not b["members"]:
                continue
            last = state["bundles"].get(bid, {}).get("last_slot", "")
            slot = due_slot(b["schedule"], last, t)
            if not slot:
                continue
            blocks, problems = compose(L, b, now)
            if not blocks and not problems and b["skip_if_empty"]:
                out.append(f"{bid}: nothing to say, skipped")
                state["bundles"][bid] = {"last_slot": slot.isoformat(timespec="minutes")}
                continue
            if not blocks and not problems:
                blocks = [("", "Nothing new.")]
            msgs = split_message(b["title"], blocks, problems, _limit(L, b["channels"]))
            ok = True
            for title, body in msgs:
                res = notify.send(b["channels"], title, body, "info", source=f"bundle:{bid}")
                if not notify.delivered(res):
                    ok = False
                    out.append(f"{bid}: FAILED " + "; ".join(f"{k}: {v}" for k, v in res.items())[:300])
                    break
            if ok:
                state["bundles"][bid] = {"last_slot": slot.isoformat(timespec="minutes")}
                out.append(f"{bid}: sent {len(msgs)} message(s)" + (f" ({len(problems)} section problem(s))" if problems else ""))
        write_json(_state_file(L), state)
    finally:
        lock.__exit__(None, None, None)
    return out or ["nothing due"]
