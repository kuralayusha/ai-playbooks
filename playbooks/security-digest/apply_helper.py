#!/usr/bin/env python3
"""security-digest: the ONLY piece that changes packages. It runs as root and does one narrow job.

Protocol: one JSON object on stdin, one JSON line on stdout. No command-line options are read.
  request:  {"packages": {"<name>": "<exact new version>", ...}, "timeout_s": 1200, "min_free_mb": 500}
  response: {"ok": bool, "status": "done|failed|busy|nodisk|unsafe|timeout|bad_request", "message": str, ...}

Why a separate file: for a non-root user the owner installs a root-owned copy at
/usr/local/sbin/aipb-security-apply and allows exactly that one path in sudoers (see INSTALL.md step 5). A sudo rule
for "apt-get install *" would be root for any caller; this helper re-checks everything itself, so it stays safe even
if the caller is wrong or hostile:
  * every package must be an upgrade of an INSTALLED package, to the exact version given, offered by a security
    origin (the origin text apt prints must contain "security");
  * a dry run (`apt-get -s`) must show NO removals and NO packages beyond the list (no new installs, no extra
    upgrades); otherwise nothing is touched;
  * the real run is `apt-get install --only-upgrade --no-remove` of `name=version` for the listed packages only,
    non-interactive, existing config files kept (`--force-confold`), under a timeout; no dist-upgrade, no reboot;
  * not while another apt/dpkg process holds a lock, and not when the disk is nearly full.
The environment is ignored: test hooks (SECURITY_DIGEST_BIN_DIR, _LOCK_FILES, _FAKE_FREE_MB) work only when the real
user is not root. Standard library only.
"""
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys

API = 1
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,99}\Z")
VER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:~\-]{0,99}\Z")
INST_RE = re.compile(r"^Inst (\S+)(?: \[([^\]]*)\])? \((\S+) ([^)]*)\)")
LOCKS = ["/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock", "/var/lib/apt/lists/lock", "/var/cache/apt/archives/lock"]
MAX_PACKAGES = 100
_TEST = os.geteuid() != 0          # hooks exist only for tests that do not run as root


def _bin(cmd):
    d = os.environ.get("SECURITY_DIGEST_BIN_DIR") if _TEST else None
    if d:
        p = os.path.join(d, cmd)
        return p if os.access(p, os.X_OK) else None
    for d in ("/usr/bin", "/usr/sbin", "/bin", "/sbin"):
        p = os.path.join(d, cmd)
        if os.access(p, os.X_OK):
            return p
    return None


def _lock_files():
    raw = os.environ.get("SECURITY_DIGEST_LOCK_FILES") if _TEST else None
    return [p for p in raw.split(":") if p] if raw is not None else LOCKS


def _free_mb():
    fake = os.environ.get("SECURITY_DIGEST_FAKE_FREE_MB") if _TEST else None
    if fake:
        return int(fake)
    best = None
    for p in ("/var/cache/apt/archives", "/var", "/usr", "/"):
        try:
            s = os.statvfs(p)
        except OSError:
            continue
        mb = s.f_bavail * s.f_frsize // (1024 * 1024)
        best = mb if best is None else min(best, mb)
    return best if best is not None else 0


def _env():
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C", "DEBIAN_FRONTEND": "noninteractive",
           "APT_LISTCHANGES_FRONTEND": "none", "HOME": "/root"}
    if _TEST:   # the stub programs of the tests read their own variables; a real root run never gets this
        env.update({k: v for k, v in os.environ.items() if k.startswith(("SD_", "SECURITY_DIGEST_"))})
    return env


def _run(argv, timeout):
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", start_new_session=True, env=_env())
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        out, _ = p.communicate()
        return 124, out or ""


def lock_holder_present():
    """True if some other process holds an apt/dpkg lock (we try to take each one without waiting)."""
    for path in _lock_files():
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            continue
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(fd, fcntl.LOCK_UN)
        except OSError:
            return True
        finally:
            os.close(fd)
    return False


def parse_simulation(text):
    """([(name, old or '', new, origin)], [removed names])"""
    inst, removed = [], []
    for line in text.splitlines():
        m = INST_RE.match(line)
        if m:
            inst.append((m.group(1), m.group(2) or "", m.group(3), m.group(4)))
        elif line.startswith("Remv "):
            removed.append(line.split()[1])
    return inst, removed


def check_simulation(text, packages):
    """'' when the dry run shows exactly the listed security upgrades, else a plain reason."""
    inst, removed = parse_simulation(text)
    if removed:
        return "the dry run would REMOVE: " + ", ".join(removed[:8])
    seen = {}
    for name, old, new, origin in inst:
        if name not in packages:
            return f"the dry run would also touch {name} (not on the approved list)"
        if not old:
            return f"{name} would be newly installed, not upgraded"
        if new != packages[name]:
            return f"{name} would become {new}, not the approved {packages[name]}"
        if "security" not in origin.lower():
            return f"{name} {new} does not come from a security origin ({origin[:60]})"
        seen[name] = True
    missing = [n for n in packages if n not in seen]
    if missing:
        return "nothing to upgrade for: " + ", ".join(missing[:8])
    return ""


def pkg_args(packages):
    return [f"{n}={v}" for n, v in sorted(packages.items())]


def handle(req):
    def out(status, message, **extra):
        return dict(extra, ok=status == "done", status=status, message=message, api=API)

    pk = req.get("packages") if isinstance(req, dict) else None
    if not isinstance(pk, dict) or not pk or len(pk) > MAX_PACKAGES:
        return out("bad_request", "no packages, or too many")
    if any(not isinstance(n, str) or not isinstance(v, str) or not NAME_RE.match(n) or not VER_RE.match(v)
           for n, v in pk.items()):
        return out("bad_request", "a package name or version has an unexpected form")
    try:
        timeout = max(60, min(int(req.get("timeout_s", 1200)), 7200))
        min_free = max(0, min(int(req.get("min_free_mb", 500)), 100000))
    except (TypeError, ValueError):
        return out("bad_request", "bad number")
    apt = _bin("apt-get")
    if not apt:
        return out("failed", "apt-get was not found")
    if lock_holder_present():
        return out("busy", "another apt or dpkg process is running (apt/dpkg lock is held); nothing was changed")
    free = _free_mb()
    if free < min_free:
        return out("nodisk", f"only {free} MB free, at least {min_free} MB are needed; nothing was changed")
    rc, sim = _run([apt, "-s", "install", "--only-upgrade"] + pkg_args(pk), 120)
    if rc != 0:
        return out("unsafe", "the dry run failed: " + " / ".join(sim.strip().splitlines()[-2:])[:300])
    why = check_simulation(sim, pk)
    if why:
        return out("unsafe", why + "; nothing was changed")
    cmd = [apt, "install", "-y", "--only-upgrade", "--no-remove", "--no-install-recommends",
           "-o", "Dpkg::Options::=--force-confold"] + pkg_args(pk)
    rc, text = _run(cmd, timeout)
    tail = " / ".join(ln.strip() for ln in text.strip().splitlines()[-3:])[:400]
    installed = {}
    dq = _bin("dpkg-query")
    if dq:
        for n in pk:
            r, v = _run([dq, "-W", "-f=${Version}", n], 20)
            if r == 0:
                installed[n] = v.strip()
    if rc == 124:
        return out("timeout", f"apt did not finish within {timeout // 60} minutes and was stopped; check `dpkg --audit`",
                   installed=installed, tail=tail)
    if rc != 0:
        return out("failed", f"apt-get exited with code {rc}", installed=installed, tail=tail)
    return out("done", "upgraded", installed=installed, tail=tail)


def main():
    if len(sys.argv) > 1:
        print(json.dumps({"ok": False, "status": "bad_request", "message": "this program takes no arguments", "api": API}))
        return 2
    try:
        req = json.loads(sys.stdin.read(200000))
    except ValueError:
        req = None
    try:
        res = handle(req)
    except Exception as e:  # never a traceback into the caller's logs
        res = {"ok": False, "status": "failed", "message": f"helper error: {e.__class__.__name__}", "api": API}
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
