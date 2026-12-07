"""Command line interface. Output is plain text for people, --json for the agent."""
from __future__ import annotations

import argparse
import json
import sys

from . import ai, approvals, channels, kb, manager, notify, preflight, update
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
    return ap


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
        print(notify.remove(a.name))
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
    a = build().parse_args(argv)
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
                    print(f"{r['id']:<24} {r['version']:<8} history={r['history']:<8} {last}")
                    sm = r.get("summary")
                    if sm and a.cmd == "status":
                        print(f"  [{sm['status']}] {sm['line']}" + (" (stale)" if sm["stale"] else ""))
        elif a.cmd == "run":
            return manager.run(a.id)
        elif a.cmd == "secret":
            print(manager.secret_set(a.name, a.key))
        elif a.cmd == "channel":
            return _channel(a)
        elif a.cmd == "notify":
            res = notify.send(a.channels, a.title, a.body, a.severity, a.link, source="cli", quiet_ok=a.quiet_ok)
            _lines(f"{k}: {v}" for k, v in res.items())
            return 0 if any(v in ("ok", "held") for v in res.values()) else 5
        elif a.cmd == "quiet":
            if a.action == "set" and len(a.times) != 2 or a.action != "set" and a.times:
                raise AipbError("Usage: aipb quiet set <start> <end> | off | show", "Example: aipb quiet set 22:00 08:00")
            print(manager.quiet_cmd(a.action, *a.times))
        elif a.cmd == "notify-flush":
            res = notify.flush_held()
            print(f"{res['status']}: {res.get('count', 0)} held message(s)")
            return 0 if res["status"] != "failed" else 5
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
            if a.json:
                _print_json({"ok": not issues, "issues": issues})
            else:
                _lines(issues or ["All good."])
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
