"""Environment detection; see DESIGN.md §5. Facts are detected by code, never guessed by the AI."""
from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import sys

from . import layout
from .util import read_json

SUPPORTED_FAMILIES = {"debian", "ubuntu", "rhel", "fedora", "centos", "rocky", "almalinux"}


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


def find_claude() -> str | None:
    cands = [shutil.which("claude"),
             os.path.join(layout.home(), ".local", "bin", "claude"),
             os.path.join(layout.home(), ".claude", "local", "claude"),
             "/usr/local/bin/claude"]
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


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


def run(network: list | None = None) -> dict:
    blockers, warnings = [], []
    facts = {"python": platform.python_version(), "system": platform.system()}

    if platform.system() != "Linux":
        blockers.append(f"{platform.system()} is not supported. AI Playbooks runs on Linux servers.")

    rel = _os_release()
    facts["distro"] = rel.get("PRETTY_NAME", "unknown")
    family = {rel.get("ID", "")} | set(rel.get("ID_LIKE", "").split())
    if not family & SUPPORTED_FAMILIES:
        warnings.append(f"{facts['distro']} is not tested. It will probably work, but tell the user.")

    if sys.version_info < (3, 9):
        blockers.append("Python 3.9 or newer is required.")

    euid = os.geteuid()
    facts["user"] = os.environ.get("USER") or str(euid)
    facts["is_root"] = euid == 0
    facts["sudo_nopasswd"] = False if euid == 0 else _sudo_ok()
    facts["scope"] = "system" if euid == 0 else "user"
    facts["root"] = layout.default_root(facts["scope"])

    cron_bin = os.environ.get("AIPB_CRONTAB") or shutil.which("crontab")
    facts["crontab"] = cron_bin
    facts["cron_daemon"] = bool(os.environ.get("AIPB_CRONTAB")) or _process_running("cron", "crond", "cronie")
    facts["systemd"] = os.path.isdir("/run/systemd/system")
    if not cron_bin:
        blockers.append("cron is not installed. Debian/Ubuntu: apt-get install cron. RHEL: dnf install cronie.")
    elif not facts["cron_daemon"]:
        warnings.append("crontab exists but the cron daemon is not running; schedules won't fire.")

    facts["container"] = _in_container()
    if facts["container"]:
        warnings.append(f"Running inside a {facts['container']} container: cron may not run and data "
                        "may be lost on restart.")

    facts["claude"] = find_claude()
    if not facts["claude"]:
        warnings.append("Claude Code CLI not found: AI features will be off; plain alerts still work.")

    facts["timezone"] = _timezone()
    try:
        st = os.statvfs(layout.home())
        facts["disk_free_mb"] = st.f_bavail * st.f_frsize // (1024 * 1024)
        if facts["disk_free_mb"] < 500:
            warnings.append(f"Low disk space: {facts['disk_free_mb']} MB free.")
    except OSError:
        facts["disk_free_mb"] = None

    root = layout.find_root()
    facts["existing_root"] = root
    if root:
        reg = read_json(os.path.join(root, "registry.json"))
        if reg is None:
            warnings.append(f"Found a half-finished install at {root}. Run `aipb uninstall --all` or `aipb init` "
                            "again to finish it.")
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
                warnings.append(f"Cannot reach {hp}. Some hosting providers block this port.")

    return {"ok": not blockers, "blockers": blockers, "warnings": warnings, "facts": facts}
