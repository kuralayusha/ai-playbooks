"""Self-check: the watcher of the watchers.

Cron calls this every 10 minutes (`aipb run self-check`). Each run:
  1. pings HEARTBEAT_URL if set (10 s timeout, failures only logged),
  2. retries a message that could not be delivered earlier,
  3. runs the full health check at most once per day (after CHECK_TIME; catches up after downtime).
Messages only on problems (not repeated within 3 days unless the set changes), one "resolved" note, and a
monthly "all good" note. No AI for text; one fixed `ai-test` call per day proves the Claude login works.

Standard library only. Environment from aipb: AIPB_CONFIG, AIPB_SECRETS, AIPB_STATE, AIPB_ROOT.
Test hook: SELF_CHECK_NOW (epoch seconds, replaces the clock).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from aipb import ai, layout, manager, notify, util
    from aipb import kb as kbmod
except ImportError:  # run outside aipb: main() reports it
    ai = layout = manager = notify = util = kbmod = None

DAY = 86400
REPEAT_AFTER = 3 * DAY          # same unchanged problem set is repeated at most this often
CHANNEL_VERIFY_AFTER = 30 * DAY  # a channel with no proven delivery for this long gets a real test message
MONTH = 30 * DAY
LOG_WARN_BYTES = 5 * 1024 * 1024
MIN_STALE_SECONDS = 15 * 60
HEARTBEAT_TIMEOUT = 10
DEFAULTS = {"CHANNELS": "", "CHECK_TIME": "06:23", "MONTHLY_OK": "on", "HEARTBEAT_URL": "",
            "DISK_WARN_PERCENT": "90", "AI_TEST": "on"}
FIX_HINT = ('Open Claude Code on this server and say: "Fix the self-check problems" '
            "(it will run `aipb doctor` and the checks below).")


class ConfigError(Exception):
    pass


# --- config ------------------------------------------------------------------------------------

def read_env(path: str) -> dict:
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


def on(v: str) -> bool:
    return str(v).strip().lower() in ("on", "yes", "true", "1")


def load_config(raw: dict) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    channels = [c.strip() for c in cfg["CHANNELS"].split(",") if c.strip()]
    if not channels:
        raise ConfigError("CHANNELS is empty. Add a channel id, e.g. telegram (see `aipb channel list`).")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", cfg["CHECK_TIME"].strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"CHECK_TIME={cfg['CHECK_TIME']!r} must look like 06:23 (24-hour, server time).")
    try:
        disk = int(cfg["DISK_WARN_PERCENT"])
    except ValueError:
        raise ConfigError("DISK_WARN_PERCENT must be a whole number between 50 and 99.")
    if not 50 <= disk <= 99:
        raise ConfigError("DISK_WARN_PERCENT must be between 50 and 99.")
    url = cfg["HEARTBEAT_URL"].strip()
    if url and urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ConfigError("HEARTBEAT_URL must start with http:// or https:// (the value is not shown here).")
    return {"channels": channels, "check_minutes": int(m.group(1)) * 60 + int(m.group(2)),
            "monthly_ok": on(cfg["MONTHLY_OK"]), "heartbeat": url, "disk_warn": disk, "ai_test": on(cfg["AI_TEST"])}


# --- state ---------------------------------------------------------------------------------------

def fresh_state() -> dict:
    return {"version": 1, "last_daily": "", "last_daily_at": 0, "alert": {"fingerprint": "", "at": 0},
            "last_contact_at": 0, "verified": {}, "pending": None,
            "heartbeat": {"last_ok": 0, "last_fail": 0, "last_error": ""}}


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and st.get("version") == 1:
            return {**fresh_state(), **st}
    except (FileNotFoundError, ValueError):
        pass
    return fresh_state()


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


# --- text helpers ------------------------------------------------------------------------------

def clock(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M %Z").strip()


def human(seconds: float) -> str:
    d = int(seconds // DAY)
    if d >= 1:
        return f"{d} day{'s' if d != 1 else ''}"
    h = int(seconds // 3600)
    return f"{h} h" if h >= 1 else f"{int(seconds // 60)} min"


def problem(key: str, text: str, fix: str, sev: str = "warning") -> dict:
    return {"key": key, "text": text, "fix": fix, "sev": sev}


# --- heartbeat -----------------------------------------------------------------------------------

def heartbeat(url: str, st: dict, now: float) -> bool:
    """GET the ping address. Never raises; the address is a secret, so only the host is logged."""
    host = urllib.parse.urlsplit(url).hostname or "?"
    hb = st["heartbeat"]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ai-playbooks-self-check/0.1"})
        with urllib.request.urlopen(req, timeout=HEARTBEAT_TIMEOUT) as r:
            r.read(1024)
        hb.update(last_ok=now, last_error="")
        print(f"heartbeat ok ({host})")
        return True
    except urllib.error.HTTPError as e:
        err = f"HTTP {e.code}"
    except Exception as e:  # any network failure: log it, carry on
        err = e.__class__.__name__
    hb.update(last_fail=now, last_error=err)
    print(f"heartbeat failed ({host}): {err}")
    return False


# --- cron arithmetic: how long may a playbook go without running? -----------------------------

def _field(spec: str, lo: int, hi: int) -> set:
    out = set()
    for part in spec.split(","):
        step, stepped = 1, False
        if "/" in part:
            part, s = part.split("/", 1)
            step, stepped = int(s), True
            if step < 1:
                raise ValueError(spec)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = int(part)
            b = hi if stepped else a
        if a < lo or b > hi or a > b:
            raise ValueError(spec)
        out.update(range(a, b + 1, step))
    return out


def max_gap_seconds(cron: str):
    """Longest pause between two scheduled runs of a 5-field cron line, or None if it never fires."""
    mi, ho, dom, mon, dow = cron.split()
    minutes, hours = _field(mi, 0, 59), _field(ho, 0, 23)
    doms, months = _field(dom, 1, 31), _field(mon, 1, 12)
    dows = {d % 7 for d in _field(dow, 0, 7)}
    dom_r, dow_r = not dom.startswith("*"), not dow.startswith("*")
    horizon = 3 if (dom, mon, dow) == ("*", "*", "*") else 400
    times = sorted(h * 60 + m for h in hours for m in minutes)
    start, fires = datetime.date(2024, 1, 1), []
    for i in range(horizon):
        d = start + datetime.timedelta(days=i)
        wd = (d.weekday() + 1) % 7
        day_ok = (d.day in doms or wd in dows) if (dom_r and dow_r) else (d.day in doms and wd in dows)
        if d.month in months and day_ok:
            fires.extend(i * 1440 + t for t in times)
    if not fires:
        return None
    if len(fires) < 2:
        return horizon * DAY
    return max(b - a for a, b in zip(fires, fires[1:])) * 60


def parse_iso(ts) -> float:
    try:
        return datetime.datetime.fromisoformat(str(ts)).timestamp()
    except ValueError:
        return 0.0


# --- the checks ----------------------------------------------------------------------------------

def check_doctor() -> list:
    try:
        issues = manager.doctor()
    except util.AipbError as e:
        return [problem("doctor:error", f"`aipb doctor` could not run: {e.message}", e.hint or "Run `aipb doctor`.")]
    return [problem(f"doctor:{i}", f"Consistency check (aipb doctor): {i}",
                    "Ask the assistant to fix it; `aipb doctor` explains each item.") for i in issues]


def cron_running() -> bool:
    names = {"cron", "crond", "cronie", "fcron", "busybox"}
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                        if f.read().strip() in names:
                            return True
                except OSError:
                    continue
        return False
    except OSError:
        pass
    try:  # no /proc (macOS)
        return subprocess.run(["pgrep", "-x", "cron"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell: don't raise a false alarm


def check_cron() -> list:
    if cron_running():
        return []
    return [problem("cron", "The cron service is not running, so no playbook can start by itself.",
                    "On the server: `sudo systemctl start cron` (or `crond` on RHEL), then "
                    "`sudo systemctl enable cron`. The assistant can do this for you.", "critical")]


def check_disk(L, conf: dict, notes: list) -> list:
    u = shutil.disk_usage(L.root)
    used = round((u.total - u.free) * 100 / u.total) if u.total else 0
    gb = u.free / 1024 ** 3
    notes.append(f"disk {used}% used, {gb:.1f} GB free")
    if used >= conf["disk_warn"] or u.free < 200 * 1024 * 1024:
        sev = "critical" if used >= 97 or u.free < 100 * 1024 * 1024 else "warning"
        return [problem("disk", f"The disk is {used}% full ({gb:.1f} GB free). "
                        "When it is full, logs and history stop and playbooks can fail.",
                        "Free space (old logs, caches, unused files). The assistant can look for what is "
                        "big and suggest what to delete; it will ask before deleting anything.", sev)]
    return []


def folder_bytes(path: str) -> int:
    total = 0
    for base, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def check_logs(L, reg: dict, notes: list) -> list:
    out, folders = [], [("core", L.p("logs"))] + [(pid, L.pb(pid, "logs")) for pid in sorted(reg["playbooks"])]
    total = 0
    for name, path in folders:
        size = folder_bytes(path)
        total += size
        if size > LOG_WARN_BYTES:
            out.append(problem(f"logs:{name}", f"Logs of {name} are {size / 1024 / 1024:.1f} MB; they should stay "
                               "around 1 MB. The daily cleanup (`aipb gc`) may not be running.",
                               "Check `aipb doctor`, run `aipb gc`, and look at what fills the log."))
    notes.append(f"logs {total / 1024:.0f} KB in total")
    core_log = L.p("logs", "core.log")
    created = parse_iso((util.read_json(L.registry) or {}).get("created", ""))
    if os.path.exists(core_log):
        last_gc = os.path.getmtime(core_log)
    else:
        last_gc = 0
    return out, last_gc, created


def check_gc(last_gc: float, created: float, now: float) -> list:
    if created and now - created < 3 * DAY:
        return []
    if now - last_gc > 3 * DAY:
        return [problem("gc", "The daily cleanup (`aipb gc`) has not run for over 3 days, so old data and "
                        "logs are not being removed.", "Check that cron runs and `aipb doctor` is clean; "
                        "then run `aipb gc` once.")]
    return []


def check_stale(L, reg: dict, now: float, notes: list) -> list:
    out, checked = [], 0
    for pid, info in sorted(reg["playbooks"].items()):
        if pid == "self-check":
            continue
        m = util.read_json(L.pb(pid, "code", "playbook.json")) or {}
        cron = (m.get("schedule") or {}).get("cron")
        if not cron:
            continue
        try:
            gap = max_gap_seconds(cron)
        except ValueError:
            continue
        if gap is None:
            continue
        checked += 1
        allowed = max(3 * gap, MIN_STALE_SECONDS)
        last = util.read_json(L.pb(pid, "last_run.json")) or {}
        finished = parse_iso(last.get("finished")) if last.get("finished") else 0
        if not finished:
            since = parse_iso(info.get("installed", ""))
            if since and now - since > allowed:
                out.append(problem(f"stale:{pid}", f"{pid} has never run, although it was installed "
                                   f"{human(now - since)} ago. It is silently broken.",
                                   f"Run `aipb run {pid}` and read its log; check `aipb doctor` for the schedule."))
            continue
        if now - finished > allowed:
            out.append(problem(f"stale:{pid}", f"{pid} last ran {human(now - finished)} ago, but it should run "
                               f"at least every {human(gap)}. It is silently broken.",
                               f"Check `aipb doctor` (schedule missing?), then `aipb run {pid}` and its log.",
                               "critical"))
        elif last.get("rc") not in (0, None):
            why = "timed out" if last.get("timed_out") else f"ended with error code {last.get('rc')}"
            out.append(problem(f"rc:{pid}", f"The last run of {pid} {why}.",
                               f"Read `{L.pb(pid, 'logs', 'run.log')}`; the assistant can explain it."))
    notes.append(f"{checked} playbook schedule{'s' if checked != 1 else ''} on time" if not out else
                 f"{checked} playbook schedules checked")
    return out


_LOG_RE = re.compile(r"^(\S+) \S+ \S+ ([a-z0-9-]+): (ok|FAILED)\s*(.*)$")


def notify_history(L) -> dict:
    """{channel: {"ok": epoch, "fail": epoch, "why": text}} from the notify log (real sends of every playbook)."""
    hist = {}
    for path in (L.p("logs", "notify.log.1"), L.p("logs", "notify.log")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = _LOG_RE.match(line.rstrip("\n"))
                    if not m:
                        continue
                    ts, cid, res, why = parse_iso(m.group(1)), m.group(2), m.group(3), m.group(4)
                    h = hist.setdefault(cid, {"ok": 0, "fail": 0, "why": ""})
                    if res == "ok":
                        h["ok"] = max(h["ok"], ts)
                    elif ts >= h["fail"]:
                        h["fail"], h["why"] = ts, why
        except OSError:
            continue
    return hist


def check_channels(L, conf: dict, st: dict, now: float, notes: list) -> list:
    """No silent test exists in core, so: validate config, read real delivery results from notify.log, and send
    one real test message only to a channel with no proven delivery for 30 days."""
    out, hist = [], notify_history(L)
    configured = notify.configured(L)
    for cid in conf["channels"]:
        if cid not in configured:
            out.append(problem(f"channel-missing:{cid}", f"Channel {cid} (used by self-check) is not set up.",
                               "See `aipb channel list`; set it up again or change CHANNELS in config.env."))
    verified = []
    for cid in configured:
        try:
            notify.load(cid, L).validate()
        except util.AipbError as e:
            out.append(problem(f"channel:{cid}", f"Channel {cid} is misconfigured: {e.message}",
                               e.hint or f"Fix it with `aipb channel add {cid}`, then `aipb channel test {cid}`."))
            continue
        h = hist.get(cid, {"ok": 0, "fail": 0, "why": ""})
        if h["fail"] > h["ok"] and now - h["fail"] < 14 * DAY:
            out.append(problem(f"channel:{cid}", f"The last message on channel {cid} failed "
                               f"({clock(h['fail'])}): {h['why'][:200]}",
                               f"Check the credentials/guide, then `aipb channel test {cid}`."))
            continue
        last_ok = max(h["ok"], float(st["verified"].get(cid, 0)))
        if last_ok and now - last_ok <= CHANNEL_VERIFY_AFTER:
            verified.append(cid)
            continue
        res = notify.send([cid], "Self-check: channel test",
                          "This is a real test message. Self-check sends one only when a channel has not "
                          "been used successfully for 30 days. If you can read it, the channel works.",
                          "info", source="self-check").get(cid, "no result")
        if res == "ok":
            st["verified"][cid] = now
            verified.append(cid)
            notes.append(f"sent a real test message on {cid} (not verified for 30 days)")
        else:
            out.append(problem(f"channel:{cid}", f"The test message on channel {cid} failed: {res[:200]}",
                               f"Fix the channel, then `aipb channel test {cid}`."))
    notes.append(f"channels verified: {', '.join(verified) or 'none'}")
    return out


def check_ai(conf: dict, notes: list) -> list:
    if not conf["ai_test"]:
        notes.append("Claude login: not tested (AI_TEST=off)")
        return []
    res = ai.ai_cli_test()
    reason = ai.mask(str(res.get("reason", "")))[:200]
    if res.get("ok"):
        notes.append("Claude login works")
        return []
    if res.get("enabled") is False:
        notes.append("Claude login: not tested (AI is turned off in core.env)")
        return []
    if "budget" in reason:
        notes.append("Claude login: not tested today (daily AI budget used up)")
        return []
    if "not found" in reason.lower():
        return [problem("ai", "Claude Code was not found on this server, so playbooks send plain alerts "
                        "without the AI explanation.", "Ask the assistant to find or reinstall Claude Code, "
                        "then run `aipb ai-test`.")]
    return [problem("ai", "Claude Code can no longer answer by itself (the login has probably expired). "
                    "Alerts still arrive, but without the AI explanation. "
                    f"Detail: {reason or 'no answer'}",
                    "Please open a terminal on the server as the user who owns AI Playbooks and run `claude` "
                    "once to log in again (or run `claude setup-token` for a long-lived token). "
                    "Then ask the assistant to run `aipb ai-test`.")]


def check_heartbeat(conf: dict, st: dict, now: float) -> list:
    hb = st["heartbeat"]
    if conf["heartbeat"] and hb["last_fail"] > hb["last_ok"] and now - max(hb["last_ok"], 1) > DAY:
        return [problem("heartbeat", "The heartbeat ping has failed for over a day "
                        f"({hb['last_error']}). The outside service may now report this server as dead.",
                        "Check that HEARTBEAT_URL is still correct and that the server can reach the internet.")]
    return []


def run_checks(L, conf: dict, st: dict, now: float) -> tuple:
    notes, problems = [], []
    reg = util.read_json(L.registry) or {"playbooks": {}}
    problems += check_doctor()
    problems += check_cron()
    problems += check_disk(L, conf, notes)
    log_problems, last_gc, created = check_logs(L, reg, notes)
    problems += log_problems + check_gc(last_gc, created, now)
    problems += check_stale(L, reg, now, notes)
    problems += check_channels(L, conf, st, now, notes)
    problems += check_ai(conf, notes)
    problems += check_heartbeat(conf, st, now)
    try:
        notes.append(f"knowledge base: {len(kbmod.entries(L.root))} entries (pruned by the daily cleanup)")
    except Exception:
        pass
    if conf["heartbeat"]:
        notes.append("heartbeat on")
    return problems, notes


# --- messages --------------------------------------------------------------------------------------

def fingerprint(problems: list) -> str:
    return hashlib.sha1("\n".join(sorted(p["key"] for p in problems)).encode()).hexdigest()[:12]


def problem_message(problems: list, now: float) -> dict:
    n = len(problems)
    lines = []
    for i, p in enumerate(problems, 1):
        lines.append(f"{i}. {p['text']}\n   What to do: {p['fix']}")
    body = "\n\n".join(lines) + f"\n\n{FIX_HINT}\nChecked {clock(now)}. I will not repeat this unchanged " \
                                "list for 3 days."
    sev = "critical" if any(p["sev"] == "critical" for p in problems) else "warning"
    return {"title": f"SELF-CHECK: {n} problem{'s' if n != 1 else ''} with your assistant", "body": body,
            "severity": sev, "kind": "problems"}


def ok_message(notes: list, first: bool, now: float) -> dict:
    head = ("Self-check is installed and working." if first else "All good this month.")
    body = (f"{head} Nothing needs your attention.\n\n" + "\n".join(f"- {n}" for n in notes) +
            f"\n\nChecked {clock(now)}. You get this note about once a month; silence otherwise means no problems.")
    return {"title": "SELF-CHECK: installed and working" if first else "SELF-CHECK: all good",
            "body": body, "severity": "info", "kind": "ok"}


def resolved_message(notes: list, now: float) -> dict:
    return {"title": "SELF-CHECK: problems resolved",
            "body": "Everything the self-check found earlier is fixed.\n\n" + "\n".join(f"- {n}" for n in notes) +
                    f"\n\nChecked {clock(now)}.",
            "severity": "resolved", "kind": "resolved"}


def deliver(conf: dict, st: dict, msg: dict, now: float) -> bool:
    try:
        res = notify.send(conf["channels"], msg["title"], msg["body"], msg["severity"], source="self-check")
    except Exception as e:
        print(f"notify failed: {getattr(e, 'message', e)}")
        return False
    print("notify", msg["severity"], res)
    if not any(v == "ok" for v in res.values()):
        return False
    st["last_contact_at"] = now
    if msg["kind"] == "problems":
        st["alert"] = {"fingerprint": msg["fingerprint"], "at": now}
    elif msg["kind"] == "resolved":
        st["alert"] = {"fingerprint": "", "at": now}
    return True


def decide(problems: list, notes: list, conf: dict, st: dict, now: float):
    """Which message (if any) does today's result call for?"""
    prev = st["alert"]
    if problems:
        fp = fingerprint(problems)
        if fp != prev["fingerprint"] or now - prev["at"] >= REPEAT_AFTER:
            return dict(problem_message(problems, now), fingerprint=fp)
        print(f"problems unchanged since {clock(prev['at'])}; not repeating before 3 days pass")
        return None
    if prev["fingerprint"]:
        return resolved_message(notes, now)
    if conf["monthly_ok"] and now - st["last_contact_at"] >= MONTH:
        return ok_message(notes, st["last_contact_at"] == 0, now)
    return None


# --- main ------------------------------------------------------------------------------------------

def daily_due(st: dict, conf: dict, now: float) -> bool:
    if not st["last_daily"]:
        return True  # first run after install: check at once
    t = datetime.datetime.fromtimestamp(now)
    return st["last_daily"] != t.date().isoformat() and t.hour * 60 + t.minute >= conf["check_minutes"]


def main() -> int:
    if notify is None:
        print("error: the aipb core library is not available; run this through `aipb run self-check`.")
        return 1
    now = float(os.environ["SELF_CHECK_NOW"]) if os.environ.get("SELF_CHECK_NOW") else time.time()
    secrets = read_env(os.environ.get("AIPB_SECRETS", ""))
    raw = {**read_env(os.environ["AIPB_CONFIG"]), **{k: v for k, v in secrets.items() if v}}
    state_path = os.environ["AIPB_STATE"]
    st = load_state(state_path)
    url = raw.get("HEARTBEAT_URL", "").strip()
    if url and urllib.parse.urlsplit(url).scheme in ("http", "https"):
        heartbeat(url, st, now)  # first, so a slow check never delays the ping
        save_state(state_path, st)
    try:
        conf = load_config(raw)
    except ConfigError as e:
        print(f"config error: {e}")
        return 1
    L = layout.Layout(layout.find_root())
    rc = 0

    if st["pending"] and not deliver(conf, st, st["pending"], now):
        rc = 2
    elif st["pending"]:
        st["pending"] = None
    if daily_due(st, conf, now):
        problems, notes = run_checks(L, conf, st, now)
        for n in notes:
            print("note:", n)
        for p in problems:
            print(f"PROBLEM [{p['key']}] {p['text']}")
        print(f"daily check done: {len(problems)} problem(s)")
        st.update(last_daily=datetime.datetime.fromtimestamp(now).date().isoformat(), last_daily_at=now)
        save_state(state_path, st)  # the day counts as done even if sending fails below
        msg = decide(problems, notes, conf, st, now)
        if msg:
            if not deliver(conf, st, msg, now):
                st["pending"] = msg  # retried by the next run (every 10 minutes)
                rc = 2
            else:
                st["pending"] = None
    save_state(state_path, st)
    return rc


if __name__ == "__main__":
    sys.exit(main())
