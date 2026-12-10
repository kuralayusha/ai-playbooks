"""Run and remove the optional web panel: `aipb panel install|update|start|stop|restart|status|login-link|uninstall`.

The panel's code lives in the repository's `panel/` folder; `install` copies it to <root>/panel and its data
(sessions, the password hash) to <root>/panel-data. Everything that changes the system goes through the journal
`journal/core-panel.jsonl`, so `uninstall` leaves no trace (DESIGN.md 26.2):

- a systemd **user** unit when a user manager answers, otherwise
- cron: `@reboot` plus a per-minute liveness line (`aipb panel ensure`), which starts the panel if it died.

The panel listens on 127.0.0.1 unless the owner chose direct access (panelexpose.py). It never runs as root and this
module never calls sudo.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import layout, units
from .journal import Journal
from .layout import Layout
from .util import AipbError, atomic_write, file_lock, read_env, write_env

JOURNAL = "core-panel"
MARKER_BOOT = "core-panel"
MARKER_LIVE = "core-panel-live"
MARKERS = (MARKER_BOOT, MARKER_LIVE)
UNIT = "aipb-panel.service"
DEFAULT_PORT = 8787
PORT_TRIES = 12
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", ".git*")


def code_dir(L: Layout) -> str:
    return L.p("panel")


def data_dir(L: Layout) -> str:
    return L.p("panel-data")


def main_py(L: Layout) -> str:
    return os.path.join(code_dir(L), "server", "main.py")


def is_installed(L: Layout) -> bool:
    return os.path.isfile(main_py(L)) and os.path.isfile(L.journal(JOURNAL))


def source_dir(given: str | None = None) -> str:
    """The panel folder to copy: --from, or the `panel/` next to the core this aipb runs from (a repository or release)."""
    cand = os.path.abspath(given) if given else os.path.join(os.path.dirname(layout.SOURCE_CORE), "panel")
    if os.path.isfile(os.path.join(cand, "panel", "server", "main.py")):  # the unpacked release folder itself
        cand = os.path.join(cand, "panel")
    if not (os.path.isfile(os.path.join(cand, "server", "main.py")) and os.path.isfile(os.path.join(cand, "web", "index.html"))):
        raise AipbError(f"No panel found at {cand}.",
                        "Download panel-<tag>.tar.gz of your core version, verify it and pass the unpacked folder with --from "
                        "(core/INSTALL-PANEL.md).")
    return cand


def _config(L: Layout) -> dict:
    try:
        with open(os.path.join(data_dir(L), "panel.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _port_free(port: int) -> bool:
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _mode(L: Layout) -> str:
    """How the panel is kept alive: `systemd`, `cron`, or `none` when not installed."""
    path = L.journal(JOURNAL)
    if not os.path.isfile(path):
        return "none"
    steps = Journal(path, L.root).steps()
    return "systemd" if any(s["op"] == "unit" for s in steps) else "cron"


def _unit_text(L: Layout) -> str:
    return "\n".join([
        "[Unit]", "Description=AI Playbooks panel (opt-in web view)", "",
        "[Service]", "Type=simple",
        f'Environment="AIPB_ROOT={L.root}"',
        f'ExecStart="{sys.executable}" "{main_py(L)}" serve --root "{L.root}"',
        "Restart=on-failure", "RestartSec=5", "NoNewPrivileges=yes", "PrivateTmp=yes", "",
        "[Install]", "WantedBy=default.target", ""])


def install(from_dir: str | None = None, port: int | None = None, start: bool = True) -> str:
    from .manager import core_version, cron_command, require_root
    L = require_root()
    if is_installed(L):
        return f"The panel is already installed ({status(L)['url']}). Use `aipb panel status`."
    src = source_dir(from_dir)
    explicit = port is not None
    port = port or DEFAULT_PORT
    if not 1024 <= port <= 65535:
        raise AipbError("The port must be between 1024 and 65535.")
    if not _port_free(port):
        if explicit:
            raise AipbError(f"Port {port} is already in use.", "Pick another with --port.")
        port = next((p for p in range(port + 1, port + PORT_TRIES) if _port_free(p)), 0)
        if not port:
            raise AipbError(f"Ports {DEFAULT_PORT}-{DEFAULT_PORT + PORT_TRIES - 1} are all in use.", "Pass a free port with --port.")
    use_systemd = units.available()
    with file_lock(L.lock):
        J = Journal(L.journal(JOURNAL), L.root)
        try:
            J.owned_dir(code_dir(L))
            shutil.copytree(src, code_dir(L), dirs_exist_ok=True, ignore=COPY_IGNORE)
            J.owned_dir(data_dir(L), 0o700)
            J.file(os.path.join(data_dir(L), "panel.json"),
                   json.dumps({"host": "127.0.0.1", "port": port, "allowed_hosts": [], "mode": "local",
                               "core_version": core_version(L.core)}, indent=2) + "\n", 0o600)
            if use_systemd:
                J.unit(UNIT, os.path.join(units.user_unit_dir(), UNIT), _unit_text(L))
            else:
                J.schedule(MARKER_BOOT, "@reboot", cron_command(L, "panel start --quiet"))
                J.schedule(MARKER_LIVE, "* * * * *", cron_command(L, "panel ensure"))
        except BaseException:
            # Do not leave half a panel behind: undo what the journal recorded so far.
            J.undo()
            if os.path.exists(L.journal(JOURNAL)):
                os.unlink(L.journal(JOURNAL))
            raise
    msg = [f"Panel installed ({'systemd user unit' if use_systemd else 'cron'}), listening on 127.0.0.1:{port} only."]
    if start:
        msg.append(start_panel(L))
    msg.append("Next: `aipb panel login-link` prints a one-time sign-in link (10 minutes, works once).")
    return "\n".join(msg)


# --- process ---------------------------------------------------------------------------------------

def _pidinfo(L: Layout):
    try:
        with open(os.path.join(data_dir(L), "panel.pid"), encoding="utf-8") as f:
            pid, port = (int(x) for x in f.read().split()[:2])
    except (OSError, ValueError):
        return None
    cmd = _cmdline(pid)
    return (pid, port) if "main.py" in cmd and "serve" in cmd else None


def _cmdline(pid: int) -> str:
    """The command line of a running process, "" if there is none. macOS has no /proc, so ask `ps` there."""
    try:
        if os.path.isdir("/proc/self"):
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return f.read().decode(errors="replace")
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _probe(port: int) -> dict | None:
    """Ask the running panel for its public session answer; None when nothing answers.
    In direct mode the panel speaks TLS with its own certificate; we only ask ourselves on loopback, so it is not verified."""
    for scheme in ("http", "https"):
        req = urllib.request.Request(f"{scheme}://127.0.0.1:{port}/api/session", headers={"Host": f"127.0.0.1:{port}"})
        try:
            ctx = ssl._create_unverified_context() if scheme == "https" else None
            with urllib.request.urlopen(req, timeout=2, context=ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return None


def _stopped_flag(L: Layout) -> str:
    return os.path.join(data_dir(L), "stopped")


def _need_installed(L: Layout) -> None:
    if not is_installed(L):
        raise AipbError("The panel is not installed.", "Run `aipb panel install` first.")


def start_panel(L: Layout, quiet: bool = False) -> str:
    _need_installed(L)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(_stopped_flag(L))
    info = _pidinfo(L)
    if info and _probe(info[1]) is not None:
        return f"The panel is already running (pid {info[0]})."
    if _mode(L) == "systemd":
        units.systemctl("start", UNIT, check=True)
    else:
        log = open(os.path.join(data_dir(L), "panel.log"), "ab")
        subprocess.Popen([sys.executable, main_py(L), "serve", "--root", L.root], stdin=subprocess.DEVNULL, stdout=log,
                         stderr=log, start_new_session=True, close_fds=True, env={**os.environ, "AIPB_ROOT": L.root})
        log.close()
    port = _config(L).get("port", DEFAULT_PORT)
    for _ in range(50):
        if _probe(port) is not None:
            if _config(L).get("host", "127.0.0.1") == "127.0.0.1":
                return f"The panel is running at http://127.0.0.1:{port}/ (loopback only)."
            return f"The panel is running with TLS on port {port}, reachable from the network (direct mode)."
        time.sleep(0.2)
    tail = ""
    with contextlib.suppress(OSError):
        with open(os.path.join(data_dir(L), "panel.log"), encoding="utf-8", errors="replace") as f:
            tail = " Last log lines: " + " | ".join(f.read().strip().splitlines()[-3:])
    raise AipbError("The panel did not come up in 10 seconds." + tail,
                    f"Is port {port} in use? `aipb panel status` shows more.")


def stop_panel(L: Layout) -> str:
    _need_installed(L)
    with contextlib.suppress(OSError):
        with open(_stopped_flag(L), "w", encoding="utf-8") as f:
            f.write("stopped on purpose; `aipb panel start` removes this file\n")
    if _mode(L) == "systemd":
        units.systemctl("stop", UNIT)
    info = _pidinfo(L)
    if not info:
        return "The panel is not running."
    os.kill(info[0], signal.SIGTERM)
    for _ in range(50):
        if not _pidinfo(L):
            return "The panel is stopped."
        time.sleep(0.1)
    with contextlib.suppress(ProcessLookupError):
        os.kill(info[0], signal.SIGKILL)
    return "The panel was stopped (it needed a hard stop)."


def ensure(L: Layout) -> str:
    """The per-minute liveness line: start the panel when it is down and nobody stopped it on purpose."""
    if not is_installed(L) or os.path.exists(_stopped_flag(L)):
        return ""
    info = _pidinfo(L)
    if info and _probe(info[1]) is not None:
        return ""
    lock = os.path.join(data_dir(L), "start.lock")
    try:
        with file_lock(lock, blocking=False):
            return start_panel(L, quiet=True)
    except AipbError as e:
        return e.message


def status(L: Layout) -> dict:
    installed = is_installed(L)
    cfg = _config(L)
    port = cfg.get("port", DEFAULT_PORT)
    from .panelexpose import public_url
    out = {"installed": installed, "mode": _mode(L), "running": False, "pid": None, "port": port,
           "access": cfg.get("mode") or "local", "url": public_url(cfg), "listen": f"{cfg.get('host', '127.0.0.1')}:{port}",
           "stopped_on_purpose": os.path.exists(_stopped_flag(L)), "password_set": None, "hints": []}
    if not installed:
        return out
    info = _pidinfo(L)
    probe = _probe(info[1]) if info else None
    out.update(running=probe is not None, pid=info[0] if info else None)
    if probe is not None:
        out["password_set"] = not probe.get("setup_needed", True)
    if out["mode"] == "systemd":
        r = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"], capture_output=True,
                           text=True) if shutil.which("loginctl") and os.environ.get("USER") else None
        if r is not None and r.returncode == 0 and "Linger=no" in r.stdout:
            out["hints"].append("linger is off: the panel starts when you log in, not at boot. "
                                "Root can enable it with `loginctl enable-linger <user>` (the assistant's job, not the panel's).")
    return out


def status_lines(s: dict) -> list:
    if not s["installed"]:
        return ["The panel is not installed. `aipb panel install` adds it (optional, loopback only)."]
    lines = [f"Panel: {'running' if s['running'] else 'NOT running'}"
             + (f" (pid {s['pid']})" if s["pid"] else "") + (", stopped on purpose" if s["stopped_on_purpose"] else ""),
             f"Address: {s['url']} (access mode {s['access']}, listens on {s['listen']}"
             + ("; reach it from another machine with an SSH tunnel)" if s["access"] == "local" else ")"),
             f"Kept alive by: {'a systemd user unit' if s['mode'] == 'systemd' else 'cron (@reboot and a per-minute check)'}"]
    if s["password_set"] is False:
        lines.append("No password yet: run `aipb panel login-link` and open the link to set one.")
    return lines + [f"Note: {h}" for h in s["hints"]]


def login_link(L: Layout, local: bool = False) -> str:
    _need_installed(L)
    env = {**os.environ, "AIPB_ROOT": L.root}
    r = subprocess.run([sys.executable, main_py(L), "login-link", "--root", L.root] + (["--local"] if local else []),
                       capture_output=True, text=True, env=env, timeout=30)
    if r.returncode != 0:
        raise AipbError("Could not create a sign-in link: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1])
    return r.stdout.strip()


def uninstall(L: Layout, _locked: bool = False) -> list:
    """Stop the panel and undo every journaled step. Safe to call when no panel exists (returns [])."""
    if not os.path.exists(L.journal(JOURNAL)) and not os.path.isdir(code_dir(L)):
        return []
    notes = []
    with contextlib.suppress(OSError):  # first, so the per-minute liveness line cannot start it again while we remove it
        os.makedirs(data_dir(L), exist_ok=True)
        open(_stopped_flag(L), "w", encoding="utf-8").close()
    with contextlib.suppress(AipbError, OSError):
        info = _pidinfo(L)
        if info:
            os.kill(info[0], signal.SIGTERM)
            for _ in range(50):
                if not _pidinfo(L):
                    break
                time.sleep(0.1)
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(info[0], signal.SIGKILL)
            notes.append("stopped the panel")
    from .panelexpose import externals
    outside = externals(L)  # read before the data folder goes
    lock = contextlib.nullcontext() if _locked else file_lock(L.lock)
    with lock:
        notes += Journal(L.journal(JOURNAL), L.root).undo()
        if os.path.exists(L.journal(JOURNAL)):
            os.unlink(L.journal(JOURNAL))
    notes += [f"NOT removed by aipb (outside its folder): {e['what']}. Undo it with: {e['remove']}" for e in outside]
    notes.append("removed the panel")
    return notes


def update(L: Layout, from_dir: str | None = None) -> str:
    """Replace the panel's code with a newer copy. Settings, password and access mode stay; a copy that does not
    start is rolled back."""
    from .manager import core_version
    _need_installed(L)
    src = source_dir(from_dir)
    if os.path.realpath(src) == os.path.realpath(code_dir(L)):
        raise AipbError("The source is the installed panel itself.", "Pass the folder of the new release with --from.")
    was_running = status(L)["running"]
    new, old = L.p(".panel-new"), L.p(".panel-old")
    for p in (new, old):
        shutil.rmtree(p, ignore_errors=True)
    try:
        shutil.copytree(src, new, ignore=COPY_IGNORE)
        if was_running:
            stop_panel(L)
        os.rename(code_dir(L), old)
        try:
            os.rename(new, code_dir(L))
            if was_running:
                start_panel(L)
        except BaseException:
            shutil.rmtree(code_dir(L), ignore_errors=True)
            os.rename(old, code_dir(L))
            if was_running:
                start_panel(L)
            raise
    finally:
        shutil.rmtree(new, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
    cfg = _config(L)
    cfg["core_version"] = core_version(L.core)
    with Journal(L.journal(JOURNAL), L.root).action("panel.update"):
        atomic_write(os.path.join(data_dir(L), "panel.json"), json.dumps(cfg, indent=2, sort_keys=True) + "\n", 0o600)
    return "Panel files updated; your password and access settings are unchanged."


# --- two questions asked once (core/INSTALL.md) -----------------------------------------------------

OFFER_KEY = "PANEL_OFFER"
OFFER_ANSWERS = ("yes", "no", "later")
HISTORY_KEYS = ("LOG_NOTIFICATIONS", "LOG_NOTIFICATION_BODIES", "LOG_RUNS", "LOG_TEXT", "LOG_AI")
HISTORY = {"all": ("on",) * 5, "titles": ("on", "off", "on", "off", "on"), "off": ("off",) * 5}


def _set_core_env(L: Layout, values: dict) -> None:
    with file_lock(L.lock):
        env = read_env(L.core_env)
        env.update(values)
        write_env(L.core_env, env)


def offer(L: Layout, answer: str | None = None) -> str:
    """Whether the panel should still be offered: `ask`, `installed`, or `answered: <answer>`. With an answer, keep it."""
    if answer:
        if answer not in OFFER_ANSWERS:
            raise AipbError("The answer is yes, no or later.")
        _set_core_env(L, {OFFER_KEY: answer})
    if is_installed(L):
        return "installed"
    given = read_env(L.core_env).get(OFFER_KEY, "")
    return f"answered: {given}" if given else "ask"


def keep_history(L: Layout, values: list) -> str:
    """`events keep [all|titles|off]` or `events keep mail <playbook> on|off`. With no value: has it been asked?"""
    if not values:
        env = read_env(L.core_env)
        return "answered" if any(k in env for k in HISTORY_KEYS) else "ask"
    if values[0] == "mail" and len(values) == 3 and values[2] in ("on", "off"):
        from .events import body_key
        from .util import check_id
        _set_core_env(L, {body_key(check_id(values[1])): values[2]})
        return f"Mail text of {values[1]} in the history: {values[2]}."
    if len(values) == 1 and values[0] in HISTORY:
        _set_core_env(L, dict(zip(HISTORY_KEYS, HISTORY[values[0]])))
        return f"History setting saved: {values[0]}."
    raise AipbError("Use `aipb events keep all|titles|off` or `aipb events keep mail <playbook> on|off`.")
