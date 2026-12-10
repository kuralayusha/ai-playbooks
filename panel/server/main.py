#!/usr/bin/env python3
"""Entry point of the AI Playbooks panel.

    main.py serve --root <aipb root> [--port N]   run the server in the foreground (what the unit or cron starts)
    main.py login-link --root <aipb root>         print a one-time sign-in link (valid 10 minutes, works once)
    main.py check-password --root <aipb root>     read the password from standard input; used by `aipb panel expose set`

The panel runs as the same user as aipb, never as root, and imports the aipb library from <root>/core/lib
(AIPB_LIB overrides that path, for tests and for running from a repository checkout)."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading

PANEL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _prepare(root: str):
    if not os.path.isfile(os.path.join(root, ".aipb-root")):
        raise SystemExit(f"{root} is not an AI Playbooks root.")
    os.umask(0o077)
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != here]  # our modules are names like `auth`, `db`
    lib = os.environ.get("AIPB_LIB") or os.path.join(root, "core", "lib")
    for p in (lib, PANEL_DIR):
        if p not in sys.path:
            sys.path.insert(0, p)
    os.environ["AIPB_ROOT"] = root


def serve(root: str, port: int | None) -> int:
    _prepare(root)
    from server import app
    panel = app.Panel(root, port=port)
    srv = app.make_server(panel)
    marker = os.path.join(panel.data_dir, "fallback")
    if panel.fallback:  # direct mode could not start: we answer on loopback only, and `doctor` says so
        with open(marker, "w", encoding="utf-8") as f:
            f.write(panel.fallback + "\n")
        print(f"direct access not started, listening on loopback only: {panel.fallback}", file=sys.stderr, flush=True)
    elif os.path.exists(marker):
        os.unlink(marker)
    panel.sampler.start()
    pid_path = os.path.join(panel.data_dir, "panel.pid")
    with open(pid_path, "w", encoding="utf-8") as f:
        f.write(f"{os.getpid()}\n{panel.bound_port}\n")
    stop = threading.Event()

    def bye(*_):
        stop.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        panel.hub.close()
        panel.sampler.stop()
        srv.server_close()
        panel.db.close()
        try:
            os.unlink(pid_path)
        except OSError:
            pass
    return 0


def login_link(root: str, local: bool = False) -> int:
    _prepare(root)
    from server import app
    from aipb import panelexpose
    panel = app.Panel(root)
    token = panel.auth.new_link()
    cfg = panel.config
    host = cfg.host if ":" not in cfg.host else f"[{cfg.host}]"
    base = f"http://{host}:{cfg.port}/"
    if cfg.mode == "direct":  # TLS only: a --local link still has to be https
        base = f"https://127.0.0.1:{cfg.port}/" if local else panelexpose.public_url(cfg.raw)
    elif cfg.mode != "local" and not local:
        base = panelexpose.public_url(cfg.raw)
    print(f"{base}login-link/{token}")
    panel.db.close()
    return 0


def check_password(root: str) -> int:
    """One JSON line: is a password set, is the given one right, and is it strong enough for direct mode."""
    _prepare(root)
    from server import app, security
    panel = app.Panel(root)
    password = sys.stdin.readline().rstrip("\r\n")
    a = panel.auth
    out = {"set": a.has_password(), "ok": False, "strong": False, "wait": a.wait_seconds("cli")}
    if out["set"] and not out["wait"]:
        out["ok"] = a.verify_password(password)
        if out["ok"]:
            a.succeeded("cli")
            out["strong"] = security.strong_password_problem(password) is None
        else:
            a.failed("cli")
    panel.db.close()
    print(json.dumps(out))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="panel")
    ap.add_argument("cmd", choices=("serve", "login-link", "check-password"))
    ap.add_argument("--root", default=os.environ.get("AIPB_ROOT", ""))
    ap.add_argument("--port", type=int)
    ap.add_argument("--local", action="store_true")
    a = ap.parse_args()
    if not a.root:
        raise SystemExit("Give --root or set AIPB_ROOT.")
    root = os.path.abspath(a.root)
    if a.cmd == "check-password":
        return check_password(root)
    return serve(root, a.port) if a.cmd == "serve" else login_link(root, a.local)


if __name__ == "__main__":
    sys.exit(main())
