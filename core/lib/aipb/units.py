"""systemd user units, the one place that calls systemctl (DESIGN.md 26.2). Only `--user`, never root, never sudo.

`AIPB_SYSTEMCTL` points at another binary (tests use a stand-in). Reading never raises; changing raises AipbError."""
from __future__ import annotations

import os
import shutil
import subprocess

from .util import AipbError

ALLOWED = {"show-environment", "daemon-reload", "enable", "disable", "start", "stop", "is-active", "is-enabled"}


def binary() -> str | None:
    return os.environ.get("AIPB_SYSTEMCTL") or shutil.which("systemctl")


def systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    """`systemctl --user <args>`. Only a short allowlist of verbs is accepted."""
    b = binary()
    if not b:
        raise AipbError("systemctl was not found.")
    if not args or args[0] not in ALLOWED:
        raise AipbError(f"systemctl {args[:1]} is not allowed here.")
    r = subprocess.run([b, "--user", *args], capture_output=True, text=True, timeout=30)
    if check and r.returncode != 0:
        raise AipbError(f"systemctl --user {' '.join(args)} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r


def available() -> bool:
    """True when a user manager answers (a bus exists for this user)."""
    if not binary():
        return False
    try:
        return systemctl("show-environment").returncode == 0
    except (AipbError, OSError, subprocess.TimeoutExpired):
        return False


def user_unit_dir() -> str:
    from . import layout
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(layout.home(), ".config"), "systemd", "user")


# --- read-only service state for the panel's health page (DESIGN.md 26.1) ---------------------------------------
SERVICE_WORDS = ("active", "inactive", "failed", "activating", "deactivating", "reloading")


def service_state(unit: str) -> str:
    """`systemctl is-active -- <unit>` (system scope, read only) as one of SERVICE_WORDS, else "unknown". Never raises, never
    changes anything. `AIPB_SERVICE_SYSTEMCTL` points at another binary (tests use a stand-in)."""
    import re
    b = os.environ.get("AIPB_SERVICE_SYSTEMCTL") or shutil.which("systemctl")
    if not b or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@:._-]{0,79}", unit or ""):
        return "unknown"
    try:
        r = subprocess.run([b, "is-active", "--", unit], capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL,
                           env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    word = (r.stdout.strip().splitlines() or [""])[0]
    return word if word in SERVICE_WORDS else "unknown"
