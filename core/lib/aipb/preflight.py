"""Environment detection; see DESIGN.md §5.

Facts are detected by code, never guessed by the AI. Every finding carries a remedy ladder:
  auto  - what aipb already did or can do by itself
  agent - what the AI agent should try (asking the user first if it changes the system)
  human - the smallest step only a person can do, with a guide
  without - what the user loses if it stays unsolved (we degrade, we don't just stop)
Only problems with no path forward at all are blockers.
"""
from __future__ import annotations

import glob
import os
import platform
import shutil
import socket
import subprocess
import sys

from . import layout
from .util import read_env, read_json

SUPPORTED_FAMILIES = {"debian", "ubuntu", "rhel", "fedora", "centos", "rocky", "almalinux"}
CLAUDE_DOCS = "https://code.claude.com/docs"


def finding(fid: str, level: str, message: str, agent: str = "", human: str = "", without: str = "",
            auto: str = "") -> dict:
    f = {"id": fid, "level": level, "message": message}
    for k, v in (("auto", auto), ("agent", agent), ("human", human), ("without", without)):
        if v:
            f[k] = v
    return f


def _os_release() -> dict:
    out = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, v = line.rstrip().split("=", 1)
                    out[k] = v.strip('"')
    except FileNotFoundError:
        pass
    return out


def _in_container() -> str | None:
    if os.path.exists("/.dockerenv"):
        return "docker"
    if os.path.exists("/run/.containerenv"):
        return "podman"
    try:
        with open("/proc/1/environ", "rb") as f:
            if b"container=lxc" in f.read():
                return "lxc"
    except OSError:
        pass
    return None


def _process_running(*names) -> bool:
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                        if f.read().strip() in names:
                            return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def _zone_data_ok() -> bool:
    """True when Python can load a named time zone (zoneinfo needs the system tzdata or the tzdata package)."""
    try:
        import zoneinfo
        zoneinfo.ZoneInfo("Europe/Berlin")
        return True
    except Exception:
        return False


def _timezone() -> str:
    if os.environ.get("TZ"):
        return os.environ["TZ"]
    try:
        with open("/etc/timezone", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        pass
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


# --- finding Claude Code ----------------------------------------------------------------------

def _executable(p: str | None) -> bool:
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def _claude_from_ancestors() -> str | None:
    """The agent running this installer is usually Claude Code itself: look up the process tree."""
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            break
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            if os.path.basename(exe).startswith("claude") and _executable(exe):
                return exe
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                for arg in f.read().split(b"\0"):
                    a = arg.decode(errors="ignore")
                    if os.path.basename(a) == "claude" and _executable(a):
                        return a
            with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return None


def _claude_from_login_shell() -> str | None:
    """cron's PATH is minimal, but the user's login shell knows where they installed things."""
    shell = os.environ.get("SHELL") or "/bin/bash"
    if not os.path.exists(shell):
        return None
    try:
        r = subprocess.run([shell, "-lc", "command -v claude"], capture_output=True, text=True, timeout=8,
                           stdin=subprocess.DEVNULL)
        p = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        return p if _executable(p) else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def locate_claude() -> tuple:
    """Return (path, how_found). Tries everything before giving up."""
    explicit = os.environ.get("AIPB_CLAUDE")
    if not explicit:
        root = layout.find_root()
        if root:
            explicit = read_env(os.path.join(root, "config", "core.env")).get("CLAUDE")
    if _executable(explicit):
        return explicit, "configured"
    h = layout.home()
    fixed = [shutil.which("claude"), f"{h}/.local/bin/claude", f"{h}/.claude/local/claude",
             f"{h}/.npm-global/bin/claude", f"{h}/.bun/bin/claude", f"{h}/.volta/bin/claude",
             "/usr/local/bin/claude", "/opt/homebrew/bin/claude", "/usr/bin/claude"]
    fixed += sorted(glob.glob(f"{h}/.nvm/versions/node/*/bin/claude"), reverse=True)
    for c in fixed:
        if _executable(c):
            return c, "known location"
    for how, fn in (("this agent's process", _claude_from_ancestors), ("login shell", _claude_from_login_shell)):
        c = fn()
        if c:
            return c, how
    return None, ""


def find_claude() -> str | None:
    return locate_claude()[0]


def _sudo_ok() -> bool:
    if not shutil.which("sudo"):
        return False
    try:
        return subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=4):
            return True
    except OSError:
        return False


# --- main ------------------------------------------------------------------------------------

def _platform_findings(facts: dict) -> list:
    system = platform.system()
    out = []
    if system == "Linux":
        rel = _os_release()
        facts["distro"] = rel.get("PRETTY_NAME", "unknown")
        family = {rel.get("ID", "")} | set(rel.get("ID_LIKE", "").split())
        if not family & SUPPORTED_FAMILIES:
            out.append(finding("distro-untested", "warning", f"{facts['distro']} is not tested in CI.",
                               agent="Continue; tell the user it is untested. If something breaks, fix it and "
                                     "record it in the knowledge base."))
        if "microsoft" in platform.release().lower():
            facts["wsl"] = True
            out.append(finding("wsl", "warning", "Running in WSL on Windows.",
                               agent="Check that cron runs (`service cron status`); offer to start it.",
                               human="WSL stops when Windows sleeps or WSL shuts down idle; see guides/windows-wsl.md.",
                               without="Schedules only run while WSL is up."))
    elif system == "Darwin":
        facts["distro"] = "macOS " + platform.mac_ver()[0]
        from . import catalog  # local import: catalog is not needed on other systems
        facts["unsupported_playbooks"] = catalog.unsupported_on("macos")
        skip = ", ".join(facts["unsupported_playbooks"]) or "none"
        out.append(finding("macos", "warning", "macOS is experimental: core tests pass on macOS, but playbooks "
                                               "are only tested on Linux servers. Playbooks that need Linux "
                                               f"(systemd, journalctl, /proc, apt): {skip}.",
                           agent="Continue after telling the user. Do NOT offer the Linux-only playbooks listed "
                                 "(facts.unsupported_playbooks); if the user asks for one, explain it needs a "
                                 "Linux server. Check sleep: `pmset -g`. A Mac does not run cron jobs while "
                                 "asleep and missed runs are NOT made up afterwards.",
                           human="A Mac only runs schedules while it is awake. Desktop Mac: System Settings → "
                                 "Energy → turn on \"Prevent automatic sleeping when the display is off\". "
                                 "MacBook: it sleeps when the lid is closed whatever the setting says, so keep "
                                 "the lid open and the charger plugged in, or use a small Linux server for "
                                 "alerts that must never be missed.",
                           without="Nothing runs while the Mac sleeps, and missed runs are skipped, not made "
                                   "up later (a minute-by-minute check like uptime simply has gaps)."))
    elif system == "Windows":
        out.append(finding("windows", "blocker", "Native Windows can't run cron or these scripts.",
                           agent="Check whether WSL is installed (`wsl --status`). If yes, open the Linux shell "
                                 "and run the install there.",
                           human="Install WSL (Ubuntu) once: see guides/windows-wsl.md. For alerts that must "
                                 "never miss, a small Linux server is the better home.",
                           without="Nothing can be installed on native Windows."))
    else:
        facts["distro"] = system
        out.append(finding("os-untested", "warning", f"{system} is not tested.",
                           agent="Continue carefully; record anything you had to fix."))
    return out


def run(network: list | None = None) -> dict:
    facts = {"python": platform.python_version(), "system": platform.system()}
    fs = _platform_findings(facts)
    is_linux = facts["system"] == "Linux"

    if sys.version_info < (3, 9):
        fs.append(finding("python-old", "blocker", f"Python {facts['python']} is too old; 3.9+ is needed.",
                          agent="Ask the user, then install a newer python3 with the system package manager.",
                          without="Nothing can be installed until Python is updated."))

    if is_linux and not _zone_data_ok():
        fs.append(finding("tzdata-missing", "warning",
                          "This server has no time zone database, so playbooks that work with local times "
                          "(daily-brief, reminders) cannot run.",
                          agent="Ask the user, then install it: Debian/Ubuntu `apt-get install -y tzdata`; RHEL "
                                "`dnf install -y tzdata`. Needs root or sudo. Then run preflight again.",
                          human="If you have no root access, ask your server provider to install the tzdata package.",
                          without="Everything else works; only playbooks that need local times are unavailable."))

    euid = os.geteuid() if hasattr(os, "geteuid") else -1
    facts["user"] = os.environ.get("USER") or str(euid)
    facts["is_root"] = euid == 0
    facts["sudo_nopasswd"] = False if euid == 0 else _sudo_ok()
    facts["scope"] = "system" if euid == 0 else "user"
    facts["root"] = layout.default_root(facts["scope"])

    cron_bin = os.environ.get("AIPB_CRONTAB") or shutil.which("crontab")
    facts["crontab"] = cron_bin
    # macOS starts cron on demand through launchd; on Linux the daemon must be running.
    facts["cron_daemon"] = bool(os.environ.get("AIPB_CRONTAB")) or not is_linux or _process_running(
        "cron", "crond", "cronie")
    facts["systemd"] = os.path.isdir("/run/systemd/system")
    if not cron_bin:
        fs.append(finding("cron-missing", "blocker", "cron is not installed.",
                          agent="Ask the user, then install it: Debian/Ubuntu `apt-get install -y cron && "
                                "systemctl enable --now cron`; RHEL `dnf install -y cronie && systemctl enable "
                                "--now crond`. Needs root or sudo.",
                          human="If you have no root access, ask your server provider to install cron.",
                          without="Nothing can run on a schedule."))
    elif not facts["cron_daemon"]:
        fs.append(finding("cron-stopped", "warning", "cron is installed but not running.",
                          agent="Start it: `systemctl enable --now cron` (or crond); in containers/WSL "
                                "`service cron start`.",
                          without="Playbooks install fine but never run on their own."))

    facts["container"] = _in_container()
    if facts["container"]:
        fs.append(finding("container", "warning", f"Running inside a {facts['container']} container.",
                          agent="Check cron is running inside it and that the install folder is on a volume.",
                          without="Data may be lost and schedules may stop when the container restarts."))

    claude, how = locate_claude()
    facts["claude"], facts["claude_found_by"] = claude, how
    if not claude:
        fs.append(finding("claude-missing", "warning", "Claude Code CLI was not found.",
                          agent="If you are Claude Code, run `command -v claude` in your shell (or check "
                                "`npm prefix -g`) and pass it: `aipb init --claude <path>`. If it is not "
                                "installed, offer to install it.",
                          human=f"Install Claude Code: {CLAUDE_DOCS}",
                          without="Alerts are sent as plain text, without the AI's diagnosis or summary."))

    facts["timezone"] = _timezone()
    try:
        st = os.statvfs(layout.home())
        facts["disk_free_mb"] = st.f_bavail * st.f_frsize // (1024 * 1024)
        if facts["disk_free_mb"] < 500:
            fs.append(finding("disk-low", "warning", f"Only {facts['disk_free_mb']} MB free.",
                              agent="Find what is large (`du -xh / --max-depth=2 | sort -h | tail`) and suggest "
                                    "what could be cleaned; never delete without asking.",
                              without="History is paused when disk is low; alerts still work."))
    except (OSError, AttributeError):
        facts["disk_free_mb"] = None

    root = layout.find_root()
    facts["existing_root"] = root
    if root:
        reg = read_json(os.path.join(root, "registry.json"))
        if reg is None:
            fs.append(finding("half-finished", "warning", f"Found a half-finished install at {root}.",
                              auto="`aipb init` finishes it; `aipb uninstall --all` removes it cleanly."))
        else:
            facts["installed_core"] = reg.get("core_version")
            facts["installed_playbooks"] = sorted(reg.get("playbooks", {}))

    if network:
        facts["network"] = {}
        for hp in network:
            host, _, port = hp.rpartition(":")
            ok = _tcp(host, int(port))
            facts["network"][hp] = ok
            if not ok:
                fs.append(finding("network", "warning", f"Cannot reach {hp}.",
                                  agent="Check DNS and firewall (`ufw status`, provider panel). Some providers "
                                        "block mail ports; suggest the alternative port or channel.",
                                  without="The channel or playbook that needs this host won't work."))

    blockers = [f for f in fs if f["level"] == "blocker"]
    return {"ok": not blockers, "findings": fs, "facts": facts}
