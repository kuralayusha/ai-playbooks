"""Command line interface. Output is plain text for people, --json for the agent."""
from __future__ import annotations

import argparse
import json
import sys

from . import manager, preflight
from .util import AipbError


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def _lines(lines) -> None:
    for l in lines:
        print(l)


def build() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="aipb", description="AI Playbooks core. See DESIGN.md.")
    sub = ap.add_subparsers(dest="cmd", required=True)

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

    sub.add_parser("gc", help="apply retention and size limits")

    p = sub.add_parser("doctor", help="consistency checks")
    p.add_argument("--verify-clean", action="store_true", help="after uninstall --all: confirm nothing is left")
    p.add_argument("--fix-orphans", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("ai-test", help="can Claude Code run headless from here?")
    p.add_argument("--json", action="store_true")
    return ap


def main(argv=None) -> int:
    a = build().parse_args(argv)
    try:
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
        elif a.cmd == "run":
            return manager.run(a.id)
        elif a.cmd == "secret":
            print(manager.secret_set(a.name, a.key))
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
            res = manager.ai_test()
            _print_json(res) if a.json else print("Claude Code works headless." if res["ok"]
                                                   else f"Claude Code headless test failed: {res['reason']}")
            return 0 if res["ok"] else 4
        return 0
    except AipbError as e:
        print(f"error: {e.message}", file=sys.stderr)
        if e.hint:
            print(f"hint: {e.hint}", file=sys.stderr)
        return e.code
