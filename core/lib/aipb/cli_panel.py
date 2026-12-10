"""CLI for the panel's building blocks: `aipb events`, `pause`, `resume`, `schedule`, `api`, `panel check`. Logic lives
in events.py, manager.py, schedule.py, api.py and panelcheck.py; this file only parses arguments and prints."""
from __future__ import annotations

import getpass
import glob
import json
import os
import sys

from . import api, catalog, events, layout, manager, panelcheck, panelctl, panelexpose, style
from .util import AipbError, check_id

COMMANDS = ("events", "pause", "resume", "schedule", "api", "panel")


def _json(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, default=str))


def _filters(p) -> None:
    p.add_argument("--since", help="24h, 7d, a date (2026-12-01) or an ISO time")
    p.add_argument("--until")
    p.add_argument("--kind", choices=events.KINDS)
    p.add_argument("--source", help="playbook id (or cli, aipb-digest, ...)")
    p.add_argument("--channel")
    p.add_argument("--severity", choices=("info", "warning", "critical", "resolved"))
    p.add_argument("--result", choices=("ok", "held", "failed", "off"))
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)


def parsers(sub) -> None:
    p = sub.add_parser("events", help="what the assistant did: notifications, runs, incidents, AI calls (30 days of detail)")
    p.add_argument("action", nargs="?", choices=("list", "stats", "rollups", "settings", "keep"), default="list")
    p.add_argument("values", nargs="*", help="for keep: all|titles|off, or mail <playbook> on|off")
    _filters(p)
    p.add_argument("--hours", type=int, default=24, help="for stats")
    p.add_argument("--json", action="store_true")
    sub.add_parser("pause", help="stop a playbook from running until you resume it").add_argument("id")
    sub.add_parser("resume", help="let a paused playbook run again").add_argument("id")
    p = sub.add_parser("schedule", help="when a playbook runs: show | set <id> \"<cron>\" | set <id> --reset")
    p.add_argument("action", choices=("show", "set"))
    p.add_argument("id")
    p.add_argument("cron", nargs="?", help='5 fields, e.g. "30 8 * * 1-5"')
    p.add_argument("--reset", action="store_true", help="go back to the playbook's own schedule")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("api", help="read-only JSON for the panel and for the assistant")
    p.add_argument("what", choices=api.COMMANDS)
    p.add_argument("id", nargs="?", help="playbook id (for `playbook`)")
    _filters(p)
    p.add_argument("--rollups", action="store_true", help="events: include summaries of older days")
    p = sub.add_parser("panel", help="the optional web panel: install, status, login-link, expose, uninstall, check")
    ps = p.add_subparsers(dest="panel_cmd", required=True)
    pi = ps.add_parser("install", help="add the panel (loopback only, kept alive by systemd or cron); journaled")
    pi.add_argument("--from", dest="src", help="folder with the panel files (default: panel/ next to this core)")
    pi.add_argument("--port", type=int, help="default 8787, or the next free port")
    pi.add_argument("--no-start", action="store_true")
    ps.add_parser("start", help="start the panel").add_argument("--quiet", action="store_true")
    ps.add_parser("stop", help="stop the panel (stays stopped until `panel start`)")
    ps.add_parser("restart", help="stop, then start")
    pt = ps.add_parser("status", help="is it running, where, and how it is kept alive")
    pt.add_argument("--json", action="store_true")
    pl = ps.add_parser("login-link", help="print a one-time sign-in link (10 minutes, works once; also the way back in)")
    pl.add_argument("--local", action="store_true", help="a 127.0.0.1 link (through an SSH tunnel), whatever the access mode")
    pu = ps.add_parser("update", help="replace the panel's files with a newer release; settings and password stay")
    pu.add_argument("--from", dest="src", help="folder with the new panel files")
    px = ps.add_parser("expose", help="how the panel is reached: show | set <mode> | record | forget")
    xs = px.add_subparsers(dest="expose_cmd", required=True)
    xs.add_parser("show", help="access mode, address, and what was set up outside").add_argument("--json", action="store_true")
    x = xs.add_parser("set", help="local (default, SSH tunnel), tunnel, proxy or direct (last resort)")
    x.add_argument("mode", choices=panelexpose.MODES)
    x.add_argument("--name", action="append", default=[], help="the name or IP you type into the browser (repeatable)")
    x.add_argument("--cert", help="direct mode: your certificate (PEM); default: a self-signed one")
    x.add_argument("--key", help="direct mode: its key (PEM)")
    x.add_argument("--yes", action="store_true", help="the user approved what the preview showed")
    x.add_argument("--skip-url-test", action="store_true", help="tunnel/proxy only: when a login page sits in front")
    x = xs.add_parser("record", help="note something set up outside aipb and how to undo it")
    x.add_argument("--what", required=True)
    x.add_argument("--remove", required=True, help="the command or steps that undo it")
    x.add_argument("--file", help="a file that was created (the note drops out when the file is gone)")
    xs.add_parser("forget", help="drop a note after it was undone").add_argument("n", type=int)
    ps.add_parser("preflight", help="look at the server before choosing how to reach the panel").add_argument(
        "--json", action="store_true")
    ps.add_parser("offer", help="should the panel still be offered? Record the answer: yes, no, later").add_argument(
        "answer", nargs="?", choices=panelctl.OFFER_ANSWERS)
    ps.add_parser("ensure", help="start the panel if it is down and was not stopped on purpose (cron calls this)")
    ps.add_parser("uninstall", help="stop and remove the panel and everything it added; leaves no trace")
    pc = ps.add_parser("check", help="strict check of the `requires` and `panel` fields (CI runs it on every playbook)")
    pc.add_argument("playbook", nargs="?", help="a playbook id (installed, or in playbooks/) or a folder; default: all")
    pc.add_argument("--json", action="store_true")


def _event_line(r: dict) -> str:
    when = r["ts"][:16].replace("T", " ")
    bits = [r["kind"], r["source"]]
    if r["kind"] == "notification":
        bits += [r.get("severity", ""), r.get("channel", ""), r.get("result", ""), f"\"{r.get('title', '')}\""]
    elif r["kind"] == "run":
        bits += [r.get("status", ""), f"rc={r['rc']}" if "rc" in r else "", r.get("summary", "")]
    elif r["kind"] == "incident":
        bits += [r.get("action", ""), r.get("severity", ""), f"\"{r.get('title', '')}\""]
    elif r["kind"] == "ai":
        bits += ["ok" if r.get("ok") else "failed", f"{r.get('duration', 0)}s", r.get("reason", "")]
    elif r["kind"] == "text":
        bits += [(r.get("text") or "").splitlines()[0][:80] if r.get("text") else ""]
    return f"{when}  " + " ".join(b for b in bits if b)


def _events(a) -> int:
    L = manager.require_root()
    t = style.messages(L)
    if a.values and a.action != "keep":
        raise AipbError("Only `events keep` takes values.")
    if a.action == "keep":
        print(panelctl.keep_history(L, a.values))
    elif a.action == "settings":
        _json(events.settings(L))
    elif a.action == "stats":
        _json(events.stats(L, a.hours))
    elif a.action == "rollups":
        _json(events.rollups(L))
    else:
        rows = events.query(L, a.since, a.until, a.kind, a.source, a.channel, a.severity, a.result, a.limit, a.offset)
        if a.json:
            _json(rows)
        else:
            for line in [_event_line(r) for r in rows] or [t("events.none")]:
                print(line)
    return 0


def _schedule(a) -> int:
    L = manager.require_root()
    t = style.messages(L)
    if a.action == "set":
        if a.reset == bool(a.cron):
            raise AipbError('Give a schedule or --reset.', 'Example: aipb schedule set uptime "*/5 * * * *"')
        msg, warns = manager.schedule_set(a.id, a.cron, a.reset)
        print(msg)
        for w in warns:
            print(f"note: {w}")
        return 0
    info = manager.schedule_info(L, a.id)
    if a.json:
        _json(info)
        return 0
    if not info["cron"]:
        print(t("schedule.none", id=a.id))
        return 0
    print(t("schedule.show", id=a.id, cron=info["cron"], source=t("schedule.source." + info["source"])))
    if info["source"] == "override":
        print(t("schedule.default", cron=info["default_cron"]))
    if info["paused"]:
        print(t("schedule.paused"))
    if info["next_runs"]:
        print(t("schedule.next", times=", ".join(x.replace("T", " ") for x in info["next_runs"]), tz=info["timezone"]))
    return 0


def _check_targets(what: str | None) -> list:
    """Folders to check: one id or folder, or every playbook in the repository's playbooks/ plus installed ones."""
    if what and os.path.isdir(what) and os.path.isfile(os.path.join(what, "playbook.json")):
        return [os.path.abspath(what)]
    root = layout.find_root()
    installed = {}
    if root and os.path.isfile(os.path.join(root, layout.MARKER)):
        for d in glob.glob(os.path.join(root, "playbooks", "*", "code", "playbook.json")):
            installed[os.path.basename(os.path.dirname(os.path.dirname(d)))] = os.path.dirname(d)
    repo = {os.path.basename(os.path.dirname(d)): os.path.dirname(d)
            for d in glob.glob(os.path.join(catalog.REPO_PLAYBOOKS, "*", "playbook.json"))}
    if what:
        check_id(what)
        found = repo.get(what) or installed.get(what)  # the repository copy is the one being edited
        if not found:
            raise AipbError(f"No playbook {what!r} in playbooks/ or installed.", "Give an id, or a folder with a playbook.json.")
        return [found]
    return [d for _, d in sorted({**installed, **repo}.items())]


def _read_password(L) -> str:
    """The panel password, typed by the owner (hidden); from standard input when there is no terminal."""
    if sys.stdin.isatty():
        return getpass.getpass(style.messages(L)("expose.password_prompt"))
    return sys.stdin.readline().rstrip("\r\n")


def _expose(L, a) -> int:
    c = a.expose_cmd
    if c == "show":
        _json(panelexpose.info(L)) if a.json else print("\n".join(panelexpose.show_lines(L)))
    elif c == "record":
        print(panelexpose.record(L, a.what, a.remove, a.file))
    elif c == "forget":
        print(panelexpose.forget(L, a.n))
    else:
        panelctl._need_installed(L)
        if a.mode != "local" and not a.yes:
            print("\n".join(panelexpose.preview(L, a.mode, a.name)))
            print(style.messages(L)("expose.need_yes"))
            return 3
        password = _read_password(L) if a.mode != "local" else None
        print("\n".join(panelexpose.set_mode(L, a.mode, a.name, a.cert, a.key, password, a.skip_url_test)))
    return 0


def _panel_ctl(a) -> int:
    L = manager.require_root()
    c = a.panel_cmd
    if c == "install":
        print(panelctl.install(a.src, a.port, not a.no_start))
    elif c == "start":
        msg = panelctl.start_panel(L, a.quiet)
        print(msg) if not a.quiet else None
    elif c == "stop":
        print(panelctl.stop_panel(L))
    elif c == "restart":
        panelctl.stop_panel(L)
        print(panelctl.start_panel(L))
    elif c == "status":
        s = panelctl.status(L)
        _json(s) if a.json else print("\n".join(panelctl.status_lines(s)))
    elif c == "login-link":
        print(panelctl.login_link(L, a.local))
        print("Open it in the browser that can reach the panel. It works once and expires in 10 minutes.")
    elif c == "update":
        print(panelctl.update(L, a.src))
    elif c == "expose":
        return _expose(L, a)
    elif c == "preflight":
        r = panelexpose.preflight(L)
        if a.json:
            _json(r)
        else:
            _json(r["facts"])
            print("\n".join(r["notes"]))
    elif c == "offer":
        print(panelctl.offer(L, a.answer))
    elif c == "ensure":
        panelctl.ensure(L)
    elif c == "uninstall":
        for n in panelctl.uninstall(L) or ["The panel is not installed."]:
            print(n)
    return 0


def _panel(a) -> int:
    if a.panel_cmd != "check":
        return _panel_ctl(a)
    results = [panelcheck.check_dir(d) for d in _check_targets(a.playbook)]
    if not results:
        raise AipbError("No playbooks found to check.")
    failed = sum(1 for r in results if r["errors"])
    if a.json:
        _json({"ok": not failed, "playbooks": results})
        return 1 if failed else 0
    for r in results:
        if r["errors"]:
            print(f"{r['id']}: FAILED")
            for e in r["errors"]:
                print(f"  - {e}")
        elif r["panel"]:
            print(f"{r['id']}: ok ({r['widgets']} widgets, {r['actions']} actions, {r['bytes'] / 1024:.1f} KB of 16)")
        else:
            print(f"{r['id']}: ok (generic template)")
        for n in r["notes"]:
            if n != panelcheck.GENERIC_NOTE or a.playbook:
                print(f"  note: {n}")
    print(f"{len(results) - failed} of {len(results)} ok" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


def handle(a) -> int:
    if a.cmd == "panel":
        return _panel(a)
    if a.cmd == "events":
        return _events(a)
    if a.cmd in ("pause", "resume"):
        print(manager.set_paused(a.id, a.cmd == "pause"))
    elif a.cmd == "schedule":
        return _schedule(a)
    elif a.cmd == "api":
        L = manager.require_root()
        _json(api.run(L, a.what, a.id, **({"since": a.since, "until": a.until, "kind": a.kind, "source": a.source,
                                            "channel": a.channel, "severity": a.severity, "result": a.result,
                                            "limit": a.limit, "offset": a.offset, "rollups": a.rollups}
                                           if a.what == "events" else {})))
    return 0
