"""Command line interface. Output is plain text for people, --json for the agent."""
from __future__ import annotations

import argparse
import json
import sys

from . import ai, approvals, catalog, channels, cli_delivery, kb, manager, naming, notify, preflight, reminders, support, update
from . import style
from .util import AipbError, read_env


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def _lines(lines) -> None:
    for l in lines:
        print(l)


def build() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="aipb", description="AI Playbooks core. See DESIGN.md.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("version", help="print core version")

    p = sub.add_parser("preflight", help="detect the environment")
    p.add_argument("--json", action="store_true")
    p.add_argument("--network", default="", help="comma-separated host:port list to test")

    p = sub.add_parser("init", help="install core (idempotent)")
    p.add_argument("--scope", choices=("system", "user"), required=True)
    p.add_argument("--claude", help="path to the Claude Code CLI, if aipb cannot find it")

    p = sub.add_parser("install", help="install a playbook from a folder")
    p.add_argument("path")
    p.add_argument("--answers", help="KEY=VALUE file with the user's answers")

    p = sub.add_parser("uninstall", help="remove a playbook, or everything with --all")
    p.add_argument("id", nargs="?")
    p.add_argument("--all", action="store_true")
    p.add_argument("--data", choices=("delete", "archive"))

    p = sub.add_parser("list", help="installed playbooks")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status", help="playbook status and last run")
    p.add_argument("id", nargs="?")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("run", help="run a playbook now (this is what cron calls)")
    p.add_argument("id")

    p = sub.add_parser("secret", help="store a secret without showing it to the AI")
    p.add_argument("action", choices=("set",))
    p.add_argument("name")
    p.add_argument("key")

    p = sub.add_parser("channel", help="set up how the assistant reaches you")
    p.add_argument("action", choices=("list", "add", "test", "remove", "discover", "questions"))
    p.add_argument("name", nargs="?")
    p.add_argument("--answers", help="KEY=VALUE file (for add)")
    p.add_argument("--detach", action="store_true", help="for remove: also take the channel out of every route and bundle")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("notify", help="send a message through channels")
    p.add_argument("--channels", required=True, help="comma-separated, e.g. telegram,email")
    p.add_argument("--title", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--severity", default="info", choices=channels.SEVERITIES)
    p.add_argument("--link", default="")
    p.add_argument("--quiet-ok", action="store_true", help="deliver even during quiet hours")

    p = sub.add_parser("quiet", help="quiet hours: only critical messages go out, the rest comes as a digest")
    p.add_argument("action", choices=("set", "off", "show"))
    p.add_argument("times", nargs="*", metavar="HH:MM", help="for set: start and end, e.g. 22:00 08:00")
    sub.add_parser("notify-flush", help="send the held-message digest if quiet hours are over (cron calls this)")

    p = sub.add_parser("kb", help="knowledge base: what the assistant learned about this server")
    kbs = p.add_subparsers(dest="kb_cmd", required=True)
    k = kbs.add_parser("add")
    k.add_argument("slug")
    k.add_argument("--symptom", required=True)
    k.add_argument("--environment", default="")
    k.add_argument("--cause", default="")
    k.add_argument("--fix", default="")
    k.add_argument("--verified", action="store_true")
    k = kbs.add_parser("find")
    k.add_argument("text")
    k.add_argument("--limit", type=int, default=5)
    k.add_argument("--json", action="store_true")
    k = kbs.add_parser("prune")
    k.add_argument("--max", type=int, default=50)
    k.add_argument("--stale-days", type=int, default=180)
    k = kbs.add_parser("report", help="anonymized issue text; never posts anything")
    k.add_argument("slug")

    p = sub.add_parser("update", help="update an installed playbook from a newer release folder")
    p.add_argument("path")
    p.add_argument("--allow-downgrade", action="store_true")
    p = sub.add_parser("update-core", help="update core from a newer release's core folder")
    p.add_argument("path")
    p.add_argument("--allow-downgrade", action="store_true")

    sub.add_parser("gc", help="apply retention and size limits")
    sub.add_parser("poll", help="fetch Telegram button presses once (cron runs this when a playbook uses approvals)")

    p = sub.add_parser("doctor", help="consistency checks")
    p.add_argument("--verify-clean", action="store_true", help="after uninstall --all: confirm nothing is left")
    p.add_argument("--fix-orphans", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("ai-test", help="can Claude Code run headless from here?")
    p.add_argument("--json", action="store_true")
    _remind_parser(sub)
    _name_parser(sub)
    _catalog_parser(sub)
    _export_parser(sub)
    _style_parser(sub)
    cli_delivery.parsers(sub)
    _schedule_parsers(sub)
    return ap


def _schedule_parsers(sub) -> None:
    sub.add_parser("pause", help="stop a playbook from running until you resume it").add_argument("id")
    sub.add_parser("resume", help="let a paused playbook run again").add_argument("id")
    p = sub.add_parser("schedule", help="when a playbook runs: show | set <id> \"<cron>\" | set <id> --reset")
    p.add_argument("action", choices=("show", "set"))
    p.add_argument("id")
    p.add_argument("cron", nargs="?", help='5 fields, e.g. "30 8 * * 1-5"')
    p.add_argument("--reset", action="store_true", help="go back to the playbook's own schedule")
    p.add_argument("--json", action="store_true")


def _schedule(a) -> int:
    L = manager.require_root()
    t = style.messages(L)
    if a.action == "set":
        if a.reset == bool(a.cron):
            raise AipbError("Give a schedule or --reset.", 'Example: aipb schedule set uptime "*/5 * * * *"')
        msg, warns = manager.schedule_set(a.id, a.cron, a.reset)
        print(msg)
        for w in warns:
            print(f"note: {w}")
        return 0
    info = manager.schedule_info(L, a.id)
    if a.json:
        _print_json(info)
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


def _channel(a) -> int:
    if a.action == "list":
        have = notify.configured()
        rows = [{"id": c.id, "name": c.name, "configured": c.id in have, "guide": c.guide}
                for c in channels.REGISTRY.values()]
        if a.json:
            _print_json(rows)
        else:
            _lines(f"{r['id']:<10} {'configured' if r['configured'] else '-':<11} {r['name']}" for r in rows)
        return 0
    if not a.name:
        raise AipbError("Give a channel name.", f"Available: {', '.join(channels.REGISTRY)}.")
    if a.action == "questions":
        cls = channels.get(a.name)
        _print_json({"channel": cls.id, "guide": f"core/guides/{cls.guide}" if cls.guide else "",
                     "network": cls.network, "questions": cls.questions})
    elif a.action == "add":
        print(notify.add(a.name, read_env(a.answers) if a.answers else {}))
    elif a.action == "test":
        print(notify.test(a.name))
    elif a.action == "remove":
        print(notify.remove(a.name, a.detach))
    elif a.action == "discover":
        chats = notify.discover(a.name)
        if a.json:
            _print_json(chats)
        elif not chats:
            print("No chats yet. Ask the user to open the bot in Telegram, press Start (or send /start), "
                  "then run this again.")
        else:
            _lines(f"CHAT_ID={c['chat_id']}  {c['name']} @{c['username']} ({c['type']})" for c in chats)
    return 0


def _kb(a) -> int:
    if a.kb_cmd == "add":
        print(kb.kb_add(a.slug, a.symptom, a.environment, a.cause, a.fix, a.verified))
    elif a.kb_cmd == "find":
        hits = kb.kb_find(a.text, limit=a.limit)
        if a.json:
            _print_json(hits)
        else:
            _lines([str(h) for h in hits] or ["No matching entry."])
    elif a.kb_cmd == "prune":
        _lines(kb.kb_prune(max_entries=a.max, stale_days=a.stale_days) or ["Nothing to prune."])
    elif a.kb_cmd == "report":
        print(kb.report(a.slug))
    return 0


def main(argv=None) -> int:
    parser = build()
    a, extra = parser.parse_known_args(argv)
    if extra and a.cmd == "secret":  # never repeat what was typed: it is most likely the secret itself
        print("error: do not type the secret on the command line. Run `aipb secret set <name> <KEY>` and paste it "
              "when asked.\nIf you just typed it into a chat, make a new password afterwards.", file=sys.stderr)
        return 2
    if extra:
        parser.error("unrecognized arguments: " + " ".join(extra))
    try:
        if a.cmd == "version":
            print(manager.core_version())
            return 0
        if a.cmd == "preflight":
            res = preflight.run([h for h in a.network.split(",") if h])
            if a.json:
                _print_json(res)
            else:
                print("OK to install." if res["ok"] else "Cannot install yet (see blockers and how to fix them):")
                for f in res["findings"]:
                    print(f"  [{f['level']}] {f['message']}")
                    for k in ("auto", "agent", "human", "without"):
                        if k in f:
                            print(f"      {k}: {f[k]}")
                _lines(f"  {k}: {v}" for k, v in sorted(res["facts"].items()))
            return 0 if res["ok"] else 2
        if a.cmd == "export":
            return _export(a)
        if a.cmd == "init":
            print(manager.init(a.scope, a.claude))
        elif a.cmd == "install":
            print(manager.install(a.path, a.answers))
        elif a.cmd == "uninstall":
            if a.all == bool(a.id):
                raise AipbError("Give a playbook id, or --all.")
            _lines(manager.uninstall_all(a.data) if a.all else manager.uninstall(a.id, a.data))
        elif a.cmd in ("list", "status"):
            rows = manager.status(getattr(a, "id", None))
            if a.json:
                _print_json(rows)
            elif not rows:
                print("No playbooks installed.")
            else:
                for r in rows:
                    last = f"last run {r['last_run']} (exit {r['last_rc']})" if r["last_run"] else "not run yet"
                    tag = f"  - {'customized' if r['custom'] else 'tuned'}" if r["custom"] or r["tuned"] else ""
                    print(f"{r['id']:<24} {r['version']:<8} history={r['history']:<8} {last}{tag}")
                    sm = r.get("summary")
                    if sm and a.cmd == "status":
                        print(f"  [{sm['status']}] {sm['line']}"
                              + (" (stale)" if sm["stale"] and not r["paused"] else ""))
        elif a.cmd == "run":
            since = manager.paused_since(manager.require_root(), a.id)
            if since:  # the run is skipped; say so instead of looking like it worked
                print(style.messages()("pause.run_skipped", id=a.id, since=since[:10]))
            return manager.run(a.id)
        elif a.cmd == "secret":
            print(manager.secret_set(a.name, a.key))
        elif a.cmd == "channel":
            return _channel(a)
        elif a.cmd == "notify":
            res = notify.send(a.channels, a.title, a.body, a.severity, a.link, source="cli", quiet_ok=a.quiet_ok)
            _lines(f"{k}: {v}" for k, v in res.items())
            return 0 if notify.delivered(res) else 5
        elif a.cmd == "quiet":
            if a.action == "set" and len(a.times) != 2 or a.action != "set" and a.times:
                raise AipbError("Usage: aipb quiet set <start> <end> | off | show", "Example: aipb quiet set 22:00 08:00")
            print(manager.quiet_cmd(a.action, *a.times))
        elif a.cmd == "notify-flush":
            res = notify.flush_held()
            print(f"{res['status']}: {res.get('count', 0)} held message(s)")
            return 0 if res["status"] != "failed" else 5
        elif a.cmd in cli_delivery.COMMANDS:
            return cli_delivery.handle(a)
        elif a.cmd in ("pause", "resume"):
            print(manager.set_paused(a.id, a.cmd == "pause"))
        elif a.cmd == "schedule":
            return _schedule(a)
        elif a.cmd in STYLE_CMDS:
            return _style_cmd(a)
        elif a.cmd == "remind":
            return _remind(a)
        elif a.cmd == "name":
            return _name(a)
        elif a.cmd == "catalog":
            return _catalog(a)
        elif a.cmd == "kb":
            return _kb(a)
        elif a.cmd == "update":
            _lines(update.update_playbook(a.path, allow_downgrade=a.allow_downgrade))
        elif a.cmd == "update-core":
            _lines(update.update_core(a.path, allow_downgrade=a.allow_downgrade))
        elif a.cmd == "poll":
            print(f"processed {approvals.poll()}")
        elif a.cmd == "gc":
            _lines(manager.gc() or ["Nothing to clean."])
        elif a.cmd == "doctor":
            issues = manager.doctor(a.verify_clean, a.fix_orphans)
            info = [] if a.verify_clean else manager.doctor_info() + manager.i18n_notes(manager.require_root())
            if a.json:
                _print_json({"ok": not issues, "issues": issues, "info": info})
            else:
                _lines(issues or ["All good."])
                _lines(f"info: {i}" for i in info)
            return 0 if not issues or a.fix_orphans else 3
        elif a.cmd == "ai-test":
            res = ai.ai_cli_test()
            _print_json(res) if a.json else print("Claude Code works headless." if res["ok"]
                                                   else f"Claude Code headless test failed: {res['reason']}")
            return 0 if res["ok"] else 4
        return 0
    except AipbError as e:
        print(f"error: {e.message}", file=sys.stderr)
        if e.hint:
            print(f"hint: {e.hint}", file=sys.stderr)
        return e.code


# --- reminders (`aipb remind ...`; logic in reminders.py) -------------------------------------------

def _remind_parser(sub) -> None:
    p = sub.add_parser("remind", help="reminders: add, list, remove, snooze (times are explicit; no guessing)")
    rs = p.add_subparsers(dest="remind_cmd", required=True)
    r = rs.add_parser("add", help='aipb remind add "Call the dentist" --at "2026-12-24 09:00"')
    r.add_argument("text")
    when = r.add_mutually_exclusive_group(required=True)
    when.add_argument("--at", help='"YYYY-MM-DD HH:MM" in your timezone, or ISO with offset')
    when.add_argument("--in", dest="in_", metavar="DURATION", help="90m, 2h, 1d, 1h30m from now")
    r.add_argument("--repeat", help="daily | weekly | monthly | weekdays | every:<N>m|h|d")
    r.add_argument("--json", action="store_true")
    r = rs.add_parser("list", help="pending reminders, soonest first")
    r.add_argument("--json", action="store_true")
    rs.add_parser("rm", help="remove a reminder").add_argument("id")
    r = rs.add_parser("snooze", help="postpone a reminder by N minutes from now")
    r.add_argument("id")
    r.add_argument("minutes", type=int)


def _remind_line(rec: dict, zone, now_) -> str:
    e = reminders.effective(rec)
    late = " (OVERDUE, will be sent shortly)" if e and e <= now_ else ""
    snooze = " (snoozed)" if rec.get("snoozed_until") else ""
    rep = f", {reminders.describe_repeat(rec.get('repeat'))}" if rec.get("repeat") else ""
    return f"{rec['id']}  {reminders.describe_time(e, zone) if e else '?'}{snooze}{late}  {rec['text']}{rep}"


def _remind(a) -> int:
    zone, now_ = reminders.tz(), reminders.now()
    if a.remind_cmd == "add":
        due = reminders.parse_in(a.in_, zone, now_) if a.in_ else a.at
        rec = reminders.add(a.text, due, a.repeat)
        if a.json:
            _print_json(rec)
        else:
            print(f"Added {rec['id']}: \"{rec['text']}\" on {reminders.describe_time(reminders.effective(rec), zone)} "
                  f"({reminders.timezone_name()})" + (f", repeating {reminders.describe_repeat(rec['repeat'])}"
                                                      if rec["repeat"] else ""))
    elif a.remind_cmd == "list":
        items = reminders.list(upcoming=False)
        if a.json:
            _print_json(items)
        else:
            _lines([_remind_line(r, zone, now_) for r in items] or ["No reminders."])
    elif a.remind_cmd == "rm":
        print(f"Removed {a.id}: \"{reminders.remove(a.id)['text']}\"")
    elif a.remind_cmd == "snooze":
        rec = reminders.snooze(a.id, a.minutes)
        print(f"Snoozed {a.id} until {reminders.describe_time(reminders.effective(rec), zone)}.")
    return 0


# --- language, icons, legend, translations (`aipb language|icons|legend|i18n`; logic in style.py) --

STYLE_CMDS = ("language", "icons", "legend", "i18n")


def _style_parser(sub) -> None:
    p = sub.add_parser("language", help="the language of notifications: show | set <code> | auto")
    p.add_argument("action", nargs="?", default="show", choices=("show", "set", "auto", "translate"))
    p.add_argument("code", nargs="?", help="for set: e.g. tr, de, es, fr, pt-br; for translate: on | off "
                                           "(Claude translates messages with changing details each time)")
    p = sub.add_parser("icons", help="symbols in front of notifications: show | set <severity> <icon> | "
                                     "style default|plain|off|reset | reset")
    p.add_argument("action", nargs="?", default="show", choices=("show", "set", "style", "reset"))
    p.add_argument("args", nargs="*", help="set: <info|warning|critical|resolved> <icon>; style: <name>")
    sub.add_parser("legend", help="what each notification symbol means, in the user's language")
    p = sub.add_parser("i18n", help="translation checks")
    p.add_argument("action", choices=("check",))
    p.add_argument("id", nargs="?", help="playbook id; without it the core is checked")
    p.add_argument("--all", action="store_true", help="the core and every installed playbook")


def _style_cmd(a) -> int:
    from . import style
    if a.cmd == "i18n":
        problems = manager.i18n_check(a.id, a.all)
        _lines(problems or ["All messages are translated and consistent."])
        return 1 if problems else 0
    L = manager.require_root()
    if a.cmd == "legend":
        _lines(style.legend_lines(L))
    elif a.cmd == "language" and a.action == "translate":
        if a.code not in ("on", "off"):
            raise AipbError("Usage: aipb language translate on|off")
        from . import translate
        print(translate.set_enabled(L, a.code == "on"))
    elif a.cmd == "language":
        if a.action == "set" and not a.code or a.action != "set" and a.code:
            raise AipbError("Usage: aipb language show | set <code> | auto", "Example: aipb language set tr")
        print(style.language_set(L, "auto" if a.action == "auto" else a.code) if a.action != "show"
              else style.language_show(L))
    else:
        want = {"show": 0, "set": 2, "style": 1, "reset": 0}[a.action]
        if len(a.args) != want:
            raise AipbError("Usage: aipb icons show | set <severity> <icon> | style default|plain|off|reset | reset",
                            "Example: aipb icons set critical 🚨")
        if a.action == "show":
            _lines(style.show_lines(L))
        elif a.action == "set":
            print(style.set_icon(L, *a.args))
        else:
            print(style.set_style(L, a.args[0] if a.action == "style" else "reset"))
    return 0


# --- assistant name and catalog (`aipb name`, `aipb catalog`; logic in naming.py, catalog.py) ---------

def _name_parser(sub) -> None:
    p = sub.add_parser("name", help="the name the user gave the assistant (any Claude Code session answers to it)")
    p.add_argument("action", nargs="?", choices=("show", "set", "clear"), default="show")
    p.add_argument("value", nargs="*", metavar="NAME", help="for set: the name (1-30 letters, digits, spaces, hyphens)")


def _name(a) -> int:
    if a.action == "set":
        if not a.value:
            raise AipbError("Give a name.", 'Example: aipb name set "Kurley"')
        print(naming.set_name(" ".join(a.value)))
    elif a.value:
        raise AipbError(f"`aipb name {a.action}` takes no name.")
    elif a.action == "clear":
        print(naming.clear())
    else:
        print(naming.show())
    return 0


def _catalog_parser(sub) -> None:
    p = sub.add_parser("catalog", help="what the assistant can do: playbooks, installed or not, with examples")
    p.add_argument("--json", action="store_true")


def _catalog(a) -> int:
    items = catalog.rows()
    if a.json:
        _print_json(items)
    else:
        _lines(catalog.render(items))
# --- support export (`aipb export`; logic in support.py) --------------------------------------------

def _export_parser(sub) -> None:
    p = sub.add_parser("export", help="anonymized support bundle for a GitHub issue; made locally, sent nowhere")
    p.add_argument("--out", help="write to this file (mode 0600) instead of the screen")
    p.add_argument("--playbook", help="only this playbook")
    p.add_argument("--json", action="store_true")


def _export(a) -> int:
    text = support.make(a.playbook, a.json)
    if a.out:
        support.write_out(text, a.out)
        print(f"Wrote {a.out} (only you can read it). Read it before you paste it into a GitHub issue.")
    else:
        sys.stdout.write(text)
    return 0
