"""CLI for v0.4: `aipb delivery`, `sections`, `diary`, `timeline`, `notes`. Logic lives in the modules named in each
handler; this file only parses arguments and prints. Output is plain text, `--json` where the assistant needs it."""
from __future__ import annotations

import json

from . import delivery, layout, notes, sections, timeline
from .layout import Layout
from .util import AipbError

COMMANDS = ("delivery", "sections", "diary", "timeline", "notes")


def _json(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False))


def _lines(lines) -> None:
    for l in lines:
        print(l)


def _L() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed.", "Run `aipb init` first.")
    return Layout(root)


def _warn(warns: list) -> None:
    for w in warns:
        print(f"note: {w}")


def parsers(sub) -> None:
    # --- delivery (C7) ---
    p = sub.add_parser("delivery", help="who gets which message, where and when (routes and bundles)")
    ds = p.add_subparsers(dest="dcmd", required=True)
    ds.add_parser("show", help="every route and bundle")
    ds.add_parser("run", help="send the bundles that are due (cron calls this every 5 minutes)")
    r = ds.add_parser("route", help="set or remove a playbook's route")
    rs = r.add_subparsers(dest="rcmd", required=True)
    x = rs.add_parser("set")
    x.add_argument("playbook")
    x.add_argument("--mode", required=True, choices=delivery.MODES, help="on | ask | off")
    x.add_argument("--channels", default="", help="comma-separated channel ids (needed for on)")
    x.add_argument("--kind", choices=delivery.KINDS)
    rs.add_parser("rm").add_argument("playbook")
    b = ds.add_parser("bundle", help="one combined message made of sections")
    bs = b.add_subparsers(dest="bcmd", required=True)
    x = bs.add_parser("set", help="create a bundle or change its channels and schedule")
    x.add_argument("id")
    x.add_argument("--title", default="")
    x.add_argument("--channels", required=True)
    x.add_argument("--times", default="", help="HH:MM[,HH:MM...]")
    x.add_argument("--every-hours", type=int)
    x.add_argument("--from", dest="frm", default="")
    x.add_argument("--to", default="")
    x.add_argument("--days", default="daily")
    x.add_argument("--send-empty", action="store_true", help="send even when every section is empty")
    x.add_argument("--members", default="", help="comma-separated <playbook>:<section> in order (replaces the list)")
    x = bs.add_parser("add")
    x.add_argument("id")
    x.add_argument("member")
    x.add_argument("--position", type=int)
    x = bs.add_parser("move")
    x.add_argument("id")
    x.add_argument("member")
    x.add_argument("position", type=int)
    x = bs.add_parser("remove-member")
    x.add_argument("id")
    x.add_argument("member")
    bs.add_parser("rm").add_argument("id")
    for name in ("on", "off"):
        bs.add_parser(name).add_argument("id")
    x = bs.add_parser("preview", help="build the message now without sending it")
    x.add_argument("id")
    p = sub.add_parser("sections", help="text blocks playbooks offer for bundles and summaries")
    ss = p.add_subparsers(dest="scmd", required=True)
    ss.add_parser("list")
    x = ss.add_parser("show", help="render one section now")
    x.add_argument("ref")

    # --- timeline / diary (C5) ---
    p = sub.add_parser("diary", help="the day log: add, edit, cancel, show, report, find, close, export, purge")
    dd = p.add_subparsers(dest="dycmd", required=True)
    x = dd.add_parser("add", help='aipb diary add "Gym" --start 11:00 --end 12:30 --category sport')
    x.add_argument("text")
    x.add_argument("--date", help="YYYY-MM-DD of the calendar date (default today; the assistant works it out)")
    x.add_argument("--start")
    x.add_argument("--end")
    x.add_argument("--part", choices=timeline.PARTS)
    x.add_argument("--category", default="other")
    x.add_argument("--basis", choices=timeline.BASES, help="stated (default with a time) | derived | estimated")
    x.add_argument("--plan", action="store_true", help="something coming up, not something that happened")
    x.add_argument("--json", action="store_true")
    x = dd.add_parser("edit")
    x.add_argument("id")
    for f in ("text", "category", "date", "start", "end"):
        x.add_argument(f"--{f}")
    x.add_argument("--part", choices=timeline.PARTS)
    x.add_argument("--basis", choices=timeline.BASES)
    x.add_argument("--json", action="store_true")
    dd.add_parser("cancel", help="hide an entry (kept in the log, never deleted)").add_argument("id")
    x = dd.add_parser("show", help="a day with entry ids (default: the day that is running)")
    x.add_argument("day", nargs="?")
    x = dd.add_parser("report", help="a day as summary text")
    x.add_argument("day", nargs="?")
    x = dd.add_parser("find")
    x.add_argument("text", nargs="+")
    x.add_argument("--days", type=int, default=60)
    x = dd.add_parser("close", help="mark a day as finished (the user said so)")
    x.add_argument("day", nargs="?")
    x = dd.add_parser("categories")
    x.add_argument("action", nargs="?", default="list", choices=("list", "add", "rm"))
    x.add_argument("name", nargs="?", default="")
    x = dd.add_parser("export", help="write all entries to a new file")
    x.add_argument("out")
    x = dd.add_parser("purge", help="delete diary data for good (the assistant asks first)")
    x.add_argument("--before")
    x.add_argument("--all", action="store_true")
    x.add_argument("--yes", action="store_true")
    dd.add_parser("tick", help="what the diary's cron does: close finished days, retry the outbox, apply retention")
    p = sub.add_parser("timeline", help="let another skill write into the day log")
    ts = p.add_subparsers(dest="tcmd", required=True)
    x = ts.add_parser("emit", help='aipb timeline emit --source notes --text "..." [--at "YYYY-MM-DD HH:MM"] [--ref notes:ideas/n-1]')
    x.add_argument("--source", required=True)
    x.add_argument("--text", required=True)
    x.add_argument("--at")
    x.add_argument("--category", default="other")
    x.add_argument("--ref")
    x.add_argument("--key")
    ts.add_parser("outbox", help="retry entries that could not be written")

    # --- notes ---
    p = sub.add_parser("notes", help="notes in collections of your own; each one also lands in the day log")
    ns = p.add_subparsers(dest="ncmd", required=True)
    x = ns.add_parser("add", help='aipb notes add "text" [--collection ideas] [--tag x]')
    x.add_argument("text")
    x.add_argument("--collection", help="default: the folder chosen with `notes collections default`")
    x.add_argument("--tag", action="append", default=[])
    x.add_argument("--at", help='when it was taken, "YYYY-MM-DD HH:MM" or "HH:MM" (default now)')
    x.add_argument("--json", action="store_true")
    x = ns.add_parser("collections")
    x.add_argument("action", nargs="?", default="list", choices=("list", "add", "rm", "default"))
    x.add_argument("name", nargs="?", default="")
    x.add_argument("--yes", action="store_true")
    x = ns.add_parser("list")
    x.add_argument("--collection")
    x.add_argument("--limit", type=int, default=20)
    x.add_argument("--json", action="store_true")
    x = ns.add_parser("find")
    x.add_argument("text", nargs="+")
    x.add_argument("--collection")
    x = ns.add_parser("show")
    x.add_argument("ref")
    x = ns.add_parser("edit")
    x.add_argument("ref")
    x.add_argument("--text")
    x.add_argument("--tag", action="append")
    x.add_argument("--done", choices=("yes", "no"))
    x = ns.add_parser("move")
    x.add_argument("ref")
    x.add_argument("to")
    ns.add_parser("rm").add_argument("ref")
    x = ns.add_parser("export", help="write a collection to a new file (md or json)")
    x.add_argument("collection")
    x.add_argument("out")
    x.add_argument("--format", default="md", choices=("md", "json"))


def handle(a) -> int:
    return {"delivery": _delivery, "sections": _sections, "diary": _diary, "timeline": _timeline,
            "notes": _notes}[a.cmd](a)


def _delivery(a) -> int:
    L = _L()
    if a.dcmd == "show":
        _lines(delivery.show(L))
    elif a.dcmd == "run":
        _lines(delivery.run_bundles())
    elif a.dcmd == "route":
        if a.rcmd == "set":
            _warn(delivery.route_set(a.playbook, a.mode, [c for c in a.channels.split(",") if c.strip()], a.kind))
            print(f"Route of {a.playbook}: {a.mode}" + (f" -> {a.channels}" if a.mode == "on" else ""))
        else:
            print(delivery.route_rm(a.playbook))
    elif a.dcmd == "bundle":
        c = a.bcmd
        if c == "set":
            warns = delivery.bundle_set(a.id, a.title, [x for x in a.channels.split(",") if x.strip()], a.times, a.days,
                                        a.every_hours, a.frm, a.to, not a.send_empty,
                                        [m for m in a.members.split(",") if m.strip()] if a.members else None)
            _warn(warns)
            print(f"Bundle {a.id} saved.")
        elif c == "add":
            _warn(delivery.bundle_add(a.id, a.member, a.position))
            print(f"{a.member} added to {a.id}.")
        elif c == "move":
            print(delivery.bundle_move(a.id, a.member, a.position))
        elif c == "remove-member":
            print(delivery.bundle_remove_member(a.id, a.member))
        elif c == "rm":
            print(delivery.bundle_rm(a.id))
        elif c in ("on", "off"):
            print(delivery.bundle_enable(a.id, c == "on"))
        elif c == "preview":
            b = delivery._need_bundle(delivery.load(L), a.id)
            blocks, problems = delivery.compose(L, b)
            msgs = delivery.split_message(b["title"], blocks, problems, delivery._limit(L, b["channels"]))
            for title, body in msgs or [(b["title"], "(nothing to say now)")]:
                print(f"--- {title}\n{body}")
    return 0


def _sections(a) -> int:
    L = _L()
    if a.scmd == "list":
        _lines(sections.lines(L))
    else:
        r = sections.render(L, a.ref)
        print(f"[{r['status']}] {r['title']}\n{r['text']}")
    return 0


def _diary(a) -> int:
    c = a.dycmd
    if c == "add":
        r = timeline.add(a.text, date=a.date, start=a.start, end=a.end, part=a.part, category=a.category,
                         basis=a.basis, plan=a.plan)
        if a.json:
            _json(r)
        elif r.get("duplicate"):
            print(f"Already saved ({r['id']}): {timeline.line(r)}")
        else:
            print(f"Saved {r['id']} ({r['day']}): {timeline.line(r)}")
            if r.get("overlaps"):
                print(f"note: overlaps {', '.join(r['overlaps'])} (allowed; two things at once)")
    elif c == "edit":
        ch = {k: getattr(a, k) for k in ("text", "category", "date", "start", "end", "part", "basis")}
        r = timeline.edit(a.id, **ch)
        _json(r) if a.json else print(f"Updated {r['id']} (rev {r['rev']}): {timeline.line(r)}")
    elif c == "cancel":
        r = timeline.cancel(a.id)
        print(f"Cancelled {r['id']} (hidden, still in the log): {r['text']}")
    elif c == "show":
        _lines(timeline.show(a.day))
    elif c == "report":
        print(timeline.report(a.day))
    elif c == "find":
        _lines(timeline.find(" ".join(a.text), a.days))
    elif c == "close":
        r = timeline.close(a.day)
        print(f"Day {r['day']} closed." if r["closed"] else f"Day {r['day']} was already closed ({r['by']}).")
    elif c == "categories":
        cats = timeline.categories(a.action, a.name)
        print(", ".join(cats))
    elif c == "export":
        print(timeline.export(a.out))
    elif c == "purge":
        print(timeline.purge(a.before, a.all, a.yes))
    elif c == "tick":
        days = timeline.auto_close()
        box = timeline.flush_outbox()
        gone = timeline.apply_retention()
        print(f"closed days: {', '.join(days) or 'none'}; outbox: {box}; retention removed: {', '.join(gone) or 'nothing'}")
    return 0


def _timeline(a) -> int:
    if a.tcmd == "emit":
        ref = None
        if a.ref:
            kind, _, rid = a.ref.partition(":")
            ref = {"kind": kind, "id": rid}
        r = timeline.emit(a.source, a.text, at=a.at, category=a.category, ref=ref, key=a.key)
        print(json.dumps(r, sort_keys=True))
        return 0 if r["status"] in ("saved", "duplicate", "skipped", "queued") else 1
    print(json.dumps(timeline.flush_outbox(), sort_keys=True))
    return 0


def _notes(a) -> int:
    c = a.ncmd
    if c == "add":
        r = notes.add(a.text, a.collection, a.tag, a.at)
        if a.json:
            _json(r)
        else:
            log = r["log"]
            tail = {"saved": "also in the day log", "duplicate": "already in the day log",
                    "skipped": f"not in the day log ({log.get('why')})", "queued": "day log entry queued (will retry)",
                    "failed": f"day log failed ({log.get('why')})"}[log["status"]]
            print(f"Saved {r['collection']}/{r['id']}; {tail}.")
    elif c == "collections":
        if a.action == "add":
            print(notes.create(a.name))
        elif a.action == "default":
            print(notes.set_default(a.name) if a.name else notes.default_collection(layout.Layout(layout.find_root())))
        elif a.action == "rm":
            print(notes.remove_collection(a.name, a.yes))
        else:
            _lines([f"{n}  ({k})" for n, k in notes.collections()] or ["No collections yet (the first note creates inbox)."])
    elif c == "list":
        rows = notes.list_notes(a.collection, a.limit)
        _json(rows) if a.json else _lines([notes.line(r) for r in rows] or ["No notes."])
    elif c == "find":
        _lines([notes.line(r) for r in notes.find(" ".join(a.text), a.collection)] or ["No note matches."])
    elif c == "show":
        L = _L()
        col, rows, k = notes._locate(L, a.ref)
        _json({**rows[k], "collection": col})
    elif c == "edit":
        r = notes.edit(a.ref, a.text, a.tag, None if a.done is None else a.done == "yes")
        print(f"Updated {r['collection']}/{r['id']}.")
    elif c == "move":
        print(notes.move(a.ref, a.to))
    elif c == "rm":
        print(notes.remove(a.ref))
    elif c == "export":
        print(notes.export(a.collection, a.out, a.format))
    return 0
