"""Core operations: init, install, uninstall, run, gc, doctor. See DESIGN.md."""
from __future__ import annotations

import contextlib
import datetime
import getpass
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import time

from . import ai, approvals, catalog, custom, delivery, events, layout, panelcheck, preflight, quiet, schedule, style, summary
from .journal import Journal
from .layout import Layout
from .util import (AipbError, LockBusy, atomic_write, check_id, file_lock, is_within, now_iso, parse_version,
                   read_env, read_json, write_env, write_json)

CORE_GC_MARKER = "core-gc"
CORE_FLUSH_MARKER = "core-flush"    # C3: sends the quiet-hours digest (aipb notify-flush)
LOG_MAX_BYTES = 512 * 1024          # per file; two files kept → ~1 MB per playbook
HISTORY_CHOICES = ("none", "summary", "full")
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", ".git")


def core_version(core_dir: str = layout.SOURCE_CORE) -> str:
    with open(os.path.join(core_dir, "VERSION"), encoding="utf-8") as f:
        return f.read().strip()


def require_root() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed on this server.",
                        "Run `aipb preflight`, then `aipb init`.")
    return Layout(root)


def cron_command(L: Layout, args: str) -> str:
    path_dirs = ["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
    claude = preflight.find_claude()
    if claude:
        path_dirs.insert(0, os.path.dirname(claude))
    env = {"HOME": layout.home(), "PATH": ":".join(dict.fromkeys(path_dirs)),
           "LANG": "C.UTF-8", "AIPB_ROOT": L.root}
    if os.environ.get("AIPB_CRONTAB"):  # tests
        env["AIPB_CRONTAB"] = os.environ["AIPB_CRONTAB"]
    parts = [f"{k}={shlex.quote(v)}" for k, v in env.items()]
    parts += [shlex.quote(sys.executable), shlex.quote(L.p("core", "bin", "aipb")), args, ">/dev/null 2>&1"]
    return " ".join(parts)


# --- core ------------------------------------------------------------------------------------

def init(scope: str, claude: str | None = None) -> str:
    if claude:
        if not (os.path.isfile(claude) and os.access(claude, os.X_OK)):
            raise AipbError(f"{claude} is not an executable file.", "Pass the output of `command -v claude`.")
        os.environ["AIPB_CLAUDE"] = claude
    if scope == "system" and os.geteuid() != 0:
        raise AipbError("System scope needs root.", "Run as root, or use --scope user.")
    root = layout.default_root(scope)
    L = Layout(root)
    if L.is_installed():
        return f"Core is already installed at {root} (version {read_json(L.registry)['core_version']})."
    if os.path.isdir(root) and os.listdir(root) and not os.path.isfile(L.marker):
        raise AipbError(f"{root} exists and was not created by AI Playbooks.",
                        "Move it away, or set AIPB_ROOT to another folder.")
    os.makedirs(root, exist_ok=True)
    os.chmod(root, 0o755 if scope == "system" else 0o700)
    if not os.path.isfile(L.marker):
        atomic_write(L.marker, "This folder is managed by AI Playbooks (aipb). Do not put other files here.\n")
    os.makedirs(L.journal_dir, exist_ok=True)
    os.makedirs(L.p("logs"), exist_ok=True)

    with file_lock(L.lock):
        J = Journal(L.journal("core"), L.root)
        J.owned_dir(L.core)
        if os.path.realpath(layout.SOURCE_CORE) != os.path.realpath(L.core):
            shutil.copytree(layout.SOURCE_CORE, L.core, dirs_exist_ok=True, ignore=COPY_IGNORE)
        J.owned_dir(L.config_dir)
        J.owned_dir(L.secrets_dir, 0o700)
        J.owned_dir(L.knowledge)
        J.owned_dir(L.playbooks)
        J.file(L.p("knowledge", "INDEX.md"),
               "# Knowledge index\n\nOne line per entry: `symptom → file`. See DESIGN.md §10.\n")
        J.file(L.core_env, "\n".join([f"SCOPE={scope}", f"OWNER={getpass.getuser()}",
                                      f"TIMEZONE={preflight._timezone()}", "LANGUAGE=auto",
                                      f"CLAUDE={preflight.find_claude() or ''}", ""]))
        J.symlink(layout.skill_link(), L.p("core", "skill"))
        blink = layout.bin_link(scope)
        if os.access(os.path.dirname(blink), os.W_OK) or not os.path.exists(os.path.dirname(blink)):
            J.symlink(blink, L.p("core", "bin", "aipb"))
        J.schedule(CORE_GC_MARKER, "17 4 * * *", cron_command(L, "gc"))
        J.schedule(CORE_FLUSH_MARKER, "*/10 * * * *", cron_command(L, "notify-flush"))
        # Written last: a registry means "core install finished".
        J.file(L.registry, json.dumps({"schema": 1, "core_version": core_version(), "scope": scope,
                                       "owner": getpass.getuser(), "created": now_iso(), "playbooks": {}},
                                      indent=2, sort_keys=True) + "\n")
    return f"Core {core_version()} installed at {root}."


# --- playbooks -------------------------------------------------------------------------------

def load_manifest(src: str) -> dict:
    m = read_json(os.path.join(src, "playbook.json"))
    if m is None:
        raise AipbError(f"No playbook.json in {src}.")
    for k in ("id", "name", "version", "core_min", "entry", "description"):
        if not m.get(k):
            raise AipbError(f"playbook.json is missing '{k}'.")
    check_id(m["id"])
    parse_version(m["version"])
    if parse_version(m["core_min"]) > parse_version(core_version()):
        raise AipbError(f"{m['id']} needs core {m['core_min']}, this is {core_version()}.",
                        "Update core first.")
    if not os.path.isfile(os.path.join(src, m["entry"])):
        raise AipbError(f"Entry file {m['entry']} not found in {src}.")
    data = m.setdefault("data", {})
    data.setdefault("history_default", "none")
    data.setdefault("retention_days", 30)
    data.setdefault("max_mb", 20)
    if data["history_default"] not in HISTORY_CHOICES:
        raise AipbError(f"data.history_default must be one of {HISTORY_CHOICES}.")
    m.setdefault("timeout_seconds", 300)
    if not 1 <= int(m["timeout_seconds"]) <= 3600:
        raise AipbError("timeout_seconds must be between 1 and 3600.")
    m.setdefault("questions", [])
    m.setdefault("network", [])
    if int(m.setdefault("autonomy_max", 0)) not in (0, 1, 2):
        raise AipbError("autonomy_max must be 0, 1 or 2.")
    if not isinstance(m.setdefault("approvals", False), bool):
        raise AipbError("approvals must be true or false.")
    if "schedule" in m and len(m["schedule"].get("cron", "").split()) != 5:
        raise AipbError("schedule.cron must be a 5-field cron expression.")
    _check_delivery_keys(m)
    _check_conditionals(m)
    catalog.check_manifest(m, lambda msg: (_ for _ in ()).throw(AipbError(f"playbook.json: {msg}")))
    _check_panel_fields(m, src)
    return m


def _check_panel_fields(m: dict, src: str) -> None:
    """`requires` and `panel` (DESIGN.md §26.7). Strict here because actions are registered at install; the running
    panel is tolerant of blocks edited later."""
    problems = []
    msg = panelcheck.needs_core(m)
    if msg:
        problems.append(msg)
    problems += panelcheck.requires_errors(m, src)
    problems += panelcheck.panel_errors(m, src)[0]
    if problems:
        shown = "\n  - ".join(problems[:10]) + (f"\n  - ... and {len(problems) - 10} more" if len(problems) > 10 else "")
        raise AipbError(f"playbook.json: `requires` or `panel` is not valid:\n  - {shown}",
                        f"Fix it, then check with `aipb panel check {m['id']}`. See PANEL.md.")


def _check_delivery_keys(m: dict) -> None:
    """`delivery`, `digest_sections`, `timeline` (DESIGN.md §24, §25)."""
    d = m.setdefault("delivery", {})
    if not isinstance(d, dict) or d.get("kind", "alert") not in delivery.KINDS:
        raise AipbError(f"playbook.json: delivery.kind must be one of {', '.join(delivery.KINDS)}.")
    secs = m.setdefault("digest_sections", [])
    if not isinstance(secs, list):
        raise AipbError("playbook.json: digest_sections must be a list.")
    seen = set()
    for s_ in secs:
        sid = s_.get("id") if isinstance(s_, dict) else None
        if not sid or not delivery.ID_RE.match(str(sid)) or sid == "status" or sid in seen:
            raise AipbError("playbook.json: each digest section needs a unique id (a-z, 0-9, '-'; not 'status').")
        seen.add(sid)
    t = m.setdefault("timeline", {})
    if not isinstance(t, dict) or not isinstance(t.get("emits", []), list):
        raise AipbError("playbook.json: timeline.emits must be a list of event names.")
    if "CHANNELS" in {q.get("key") for q in m.get("questions", [])}:
        raise AipbError("playbook.json: the CHANNELS question was removed in v0.4; channels and schedules of messages "
                        "are set in the delivery step (`aipb delivery route set`).")


def _check_conditionals(m: dict) -> None:
    """`schedule_if` / `approvals_if` (DESIGN.md §13, §18): see `conditions_met`."""
    keys = {q["key"] for q in m["questions"] if not q.get("secret")} | {"HISTORY"}

    def conds(name: str, spec) -> dict:
        if not isinstance(spec, dict):
            raise AipbError(f"playbook.json: {name} must be an object.")
        c = {k: v for k, v in spec.items() if k != "schedule"}
        if not c:
            raise AipbError(f"playbook.json: {name} needs at least one KEY: value condition.")
        for k, v in c.items():
            if k not in keys:
                raise AipbError(f"playbook.json: {name} refers to '{k}', which is not a non-secret question key.")
            if not isinstance(v, str):
                raise AipbError(f"playbook.json: {name}.{k} must be a string.")
        return c

    if "schedule_if" in m:
        if "schedule" in m:
            raise AipbError("playbook.json: use either schedule or schedule_if, not both.")
        conds("schedule_if", m["schedule_if"])
        sch = m["schedule_if"].get("schedule")
        if not isinstance(sch, dict) or len(str(sch.get("cron", "")).split()) != 5:
            raise AipbError("playbook.json: schedule_if.schedule.cron must be a 5-field cron expression.")
    if "approvals_if" in m:
        if m.get("approvals") is True:
            raise AipbError("playbook.json: use either approvals or approvals_if, not both.")
        conds("approvals_if", m["approvals_if"])


def conditions_met(spec: dict, config: dict) -> bool:
    """All `KEY: value` pairs of spec (the key "schedule" excepted) equal the config value, compared as
    trimmed, case-insensitive text (an unset key counts as empty)."""
    return all(str(config.get(k) or "").strip().lower() == str(v).strip().lower()
               for k, v in spec.items() if k != "schedule")


def effective(m: dict, config: dict, override_cron: str | None = None) -> dict:
    """The manifest with `schedule_if` / `approvals_if` resolved against the playbook's settings: a copy whose
    "schedule" and "approvals" are what holds right now. Everything that installs or checks schedules uses this.
    `override_cron`: the user's own schedule (`aipb schedule set`); it replaces the cron of whatever schedule holds."""
    out = dict(m)
    if "schedule_if" in m and conditions_met(m["schedule_if"], config):
        out["schedule"] = m["schedule_if"]["schedule"]
    if "approvals_if" in m and conditions_met(m["approvals_if"], config):
        out["approvals"] = True
    if override_cron and out.get("schedule"):
        out["schedule"] = dict(out["schedule"], cron=override_cron)
    return out


def schedule_override(reg: dict, pid: str) -> str | None:
    """The user's own cron for an installed playbook (kept in registry.json; `aipb update` keeps it), or None."""
    return ((reg.get("playbooks", {}).get(pid) or {}).get("schedule_override") or {}).get("cron") or None


def installed_effective(L: Layout, pid: str) -> dict:
    """effective() for an installed playbook, from its stored manifest, config.env and schedule override."""
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    return effective(m, read_env(L.pb(pid, "config.env")), schedule_override(read_json(L.registry) or {}, pid))


def resolve_answers(m: dict, answers: dict) -> tuple:
    known = {q["key"] for q in m["questions"]} | {"HISTORY"}
    unknown = sorted(set(answers) - known)
    if unknown:
        raise AipbError(f"Unknown answer keys: {', '.join(unknown)}", f"Known keys: {', '.join(sorted(known))}")
    config, secrets, missing = {}, {}, []
    for q in m["questions"]:
        val = answers.get(q["key"], q.get("default"))
        if val in (None, "") and q.get("required"):
            missing.append(q["key"])
            continue
        (secrets if q.get("secret") else config)[q["key"]] = "" if val is None else str(val)
    if missing:
        raise AipbError(f"Missing required answers: {', '.join(missing)}")
    history = answers.get("HISTORY", m["data"]["history_default"])
    if history not in HISTORY_CHOICES:
        raise AipbError(f"HISTORY must be one of {', '.join(HISTORY_CHOICES)}.")
    config["HISTORY"] = history
    level = config.get("AUTONOMY")
    if level not in (None, ""):
        if level not in ("0", "1", "2"):
            raise AipbError(f"AUTONOMY must be 0, 1 or 2, not {level!r}.")
        if int(level) > int(m["autonomy_max"]):
            raise AipbError(f"AUTONOMY {level} is higher than this playbook allows ({m['autonomy_max']}).",
                            "Pick a lower level; the playbook's maximum is part of its safety design.")
    return config, secrets


POLL_MARKER = "core-poll"


def sync_poll_schedule(L: Layout) -> None:
    """`aipb poll` runs every minute only while at least one installed playbook declares approvals (§18).
    Added through the core journal; removed (and forgotten by the journal) with the last such playbook."""
    reg = read_json(L.registry) or {"playbooks": {}}
    want = any(installed_effective(L, p).get("approvals") is True for p in reg["playbooks"])
    backend = schedule.backend()
    have = POLL_MARKER in backend.markers()
    if want and not have:
        Journal(L.journal("core"), L.root).schedule(POLL_MARKER, "* * * * *", cron_command(L, "poll"))
    elif have and not want:
        backend.remove(POLL_MARKER)
        Journal(L.journal("core"), L.root).forget_schedule(POLL_MARKER)


def install(src: str, answers_path: str | None, answers: dict | None = None) -> str:
    """Install the playbook in folder `src`. Answers come from a KEY=VALUE file (the CLI) or a dict (the panel)."""
    L = require_root()
    src = os.path.abspath(src)
    m = load_manifest(src)
    pid = m["id"]
    answers = read_env(answers_path) if answers_path else dict(answers or {})
    if answers_path and not os.path.isfile(answers_path):
        raise AipbError(f"Answers file not found: {answers_path}")
    config, secrets = resolve_answers(m, answers)

    with file_lock(L.lock):
        reg = read_json(L.registry)
        cur = reg["playbooks"].get(pid)
        if cur:
            if cur["version"] == m["version"]:
                return f"{pid} {m['version']} is already installed. Nothing to do."
            raise AipbError(f"{pid} {cur['version']} is installed; this is {m['version']}.",
                            f"Use `aipb update {src}` to update and keep your settings.")
        if os.path.exists(L.journal(pid)):
            raise AipbError(f"A half-finished install of {pid} exists.",
                            f"Run `aipb uninstall {pid} --data delete` first.")

        J = Journal(L.journal(pid), L.root)
        pdir = L.pb(pid)
        J.owned_dir(pdir)
        shutil.copytree(src, os.path.join(pdir, "code"), ignore=COPY_IGNORE)
        os.makedirs(os.path.join(pdir, "data"), exist_ok=True)
        os.makedirs(os.path.join(pdir, "logs"), exist_ok=True)
        write_env(os.path.join(pdir, "config.env"), config)
        custom.write_record(pdir, custom.build_record(os.path.join(pdir, "code"), m))  # inside the owned dir
        if secrets:
            J.file(L.secret(pid), "", 0o600)
            write_env(L.secret(pid), secrets, 0o600)
        em = effective(m, config)  # schedule_if / approvals_if against the answers just given
        if em.get("schedule"):
            J.schedule(pid, em["schedule"]["cron"], cron_command(L, f"run {pid}"))
        reg["playbooks"][pid] = {"name": m["name"], "version": m["version"], "installed": now_iso(),
                                 "history": config["HISTORY"]}
        write_json(L.registry, reg)
        sync_poll_schedule(L)
    hint = (f" Next: the delivery step (`aipb delivery route set {pid} --mode on --channels <id>`)."
            if m.get("delivery", {}).get("kind") else "")
    return f"Installed {pid} {m['version']}.{hint}"


def _has_files(path: str) -> bool:
    for _, _, files in os.walk(path):
        if files:
            return True
    return False


def _root_files(L: Layout, pid: str) -> list:
    """Absolute paths of the root files the playbook's manifest declares as its data. "root_data" files are the
    playbook's alone. "root_data_shared" files are used by several playbooks (e.g. config/mailrules.json) and
    count only for the last installed playbook that declares them; until then uninstall leaves them in place."""
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    rels = list(m.get("root_data", []))
    shared = [r for r in m.get("root_data_shared", []) if r not in rels]
    if shared:
        reg = read_json(L.registry) or {"playbooks": {}}
        others = [read_json(L.pb(o, "code", "playbook.json")) or {} for o in reg["playbooks"] if o != pid]
        rels += [r for r in shared if not any(r in o.get("root_data_shared", []) for o in others)]
    out = []
    for rel in rels:
        p = os.path.normpath(L.p(rel))
        if p == L.root or not is_within(p, L.root):
            continue
        if rel.endswith("/") and os.path.isdir(p):  # a folder: every file in it is the playbook's data
            for base, _, files in os.walk(p):
                out += [os.path.join(base, f) for f in sorted(files)]
        elif os.path.isfile(p):
            out.append(p)
    return out


def _root_data(L: Layout, pid: str) -> list:
    """Root files (see _root_files) that hold something. Empty ones ("", [], {}) do not count."""
    out = []
    for p in _root_files(L, pid):
        with open(p, encoding="utf-8", errors="replace") as f:
            if f.read(4096).strip() not in ("", "[]", "{}"):
                out.append(p)
    return out


def _delete_root_data(L: Layout, pid: str) -> None:
    for p in _root_files(L, pid):
        os.unlink(p)
        d = os.path.dirname(p)
        while d != L.root and is_within(d, L.root) and not os.listdir(d) and os.path.basename(d) != "state":
            os.rmdir(d)
            d = os.path.dirname(d)


def _archive(L: Layout, pid: str) -> str | None:
    pdir = L.pb(pid)
    parts = [p for p in ("data", "config.env", "RULES.md", "state.json") if os.path.exists(os.path.join(pdir, p))]
    extra = _root_data(L, pid)
    if not parts and not extra:
        return None
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = os.path.join(layout.home(), f"ai-playbooks-{pid}-{stamp}.tar.gz")
    with tarfile.open(out, "w:gz") as t:
        for p in parts:
            t.add(os.path.join(pdir, p), arcname=f"{pid}/{p}")
        for p in extra:
            t.add(p, arcname=f"{pid}/root/{os.path.relpath(p, L.root)}")
    os.chmod(out, 0o600)
    return out


def uninstall(pid: str, data: str | None, _locked: bool = False) -> list:
    L = require_root()
    check_id(pid)
    notes = []
    lock = file_lock(L.lock) if not _locked else _nullctx()
    with lock:
        reg = read_json(L.registry)
        if pid not in reg["playbooks"] and not os.path.exists(L.journal(pid)):
            raise AipbError(f"{pid} is not installed.", "See `aipb list`.")
        ddir = L.pb(pid, "data")
        if os.path.isdir(ddir) and _has_files(ddir) and data not in ("delete", "archive"):
            raise AipbError(f"{pid} has saved data.",
                            "Ask the user, then pass --data delete (remove it) or --data archive (keep a .tar.gz copy).")
        shared = _root_data(L, pid)
        if shared and data not in ("delete", "archive"):
            names = ", ".join(os.path.relpath(p, L.root) for p in shared)
            raise AipbError(f"{pid} keeps your data outside its own folder ({names}).",
                            "Ask the user, then pass --data delete (remove it) or --data archive (keep a .tar.gz copy).")
        if data == "archive":
            out = _archive(L, pid)
            if out:
                notes.append(f"archived data to {out}")
        _delete_root_data(L, pid)
        notes += Journal(L.journal(pid), L.root).undo()
        if os.path.exists(L.journal(pid)):
            os.unlink(L.journal(pid))
        reg["playbooks"].pop(pid, None)
        write_json(L.registry, reg)
        approvals.purge(L, pid)
        notes += delivery.forget_playbook(L, pid)
        sync_poll_schedule(L)
        if data == "delete":
            events.forget(L, pid)
    notes.append(f"uninstalled {pid}")
    return notes


def reconfigure(pid: str, changes: dict) -> list:
    """Change non-secret settings of an installed playbook and re-evaluate `schedule_if` / `approvals_if`:
    the playbook's cron line and the core poll are added or removed to match. (Library call; the CLI does not
    expose it yet.) Unknown or secret keys are refused."""
    L = require_root()
    check_id(pid)
    notes = []
    with file_lock(L.lock):
        reg = read_json(L.registry)
        if pid not in reg["playbooks"]:
            raise AipbError(f"{pid} is not installed.", "See `aipb list`.")
        m = read_json(L.pb(pid, "code", "playbook.json")) or {}
        known = {q["key"] for q in m.get("questions", []) if not q.get("secret")}
        bad = sorted(set(changes) - known)
        if bad:
            raise AipbError(f"Cannot change: {', '.join(bad)}.", f"Settings of {pid}: {', '.join(sorted(known))}.")
        path = L.pb(pid, "config.env")
        cfg = read_env(path)
        ovr = schedule_override(reg, pid)
        old_cron = (effective(m, cfg, ovr).get("schedule") or {}).get("cron")
        cfg.update({k: str(v) for k, v in changes.items()})
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
        write_env(path, cfg, mode)
        new_cron = (effective(m, cfg, ovr).get("schedule") or {}).get("cron")
        J = Journal(L.journal(pid), L.root)
        if new_cron != old_cron:
            if new_cron:
                J.schedule(pid, new_cron, cron_command(L, f"run {pid}"))
                notes.append(f"schedule added: {new_cron}")
            else:
                schedule.backend().remove(pid)
                J.forget_schedule(pid)
                notes.append("schedule removed")
        sync_poll_schedule(L)
    notes.append(f"updated settings of {pid}")
    return notes


class _nullctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def uninstall_all(data: str | None) -> list:
    root = layout.find_root()
    if not root:
        return ["nothing installed"]
    L = Layout(root)
    if not os.path.isfile(L.marker):
        raise AipbError(f"{root} has no AI Playbooks marker; refusing to delete it.")
    notes = []
    with file_lock(L.lock):
        reg = read_json(L.registry) or {"playbooks": {}}
        if not os.path.isfile(L.registry):
            write_json(L.registry, {"schema": 1, "core_version": "?", "playbooks": {}})
        pids = set(reg.get("playbooks", {}))
        if os.path.isdir(L.journal_dir):
            pids |= {f[:-6] for f in os.listdir(L.journal_dir) if f.endswith(".jsonl") and not f.startswith("core")}
        for pid in sorted(pids):
            notes += uninstall(pid, data, _locked=True)
        from . import panelctl  # the panel (if any) goes first: it keeps its own journal, core-panel
        notes += panelctl.uninstall(L, _locked=True)
        notes += Journal(L.journal("core"), L.root).undo()
    shutil.rmtree(L.root)
    notes.append(f"removed {L.root}")
    return notes


# --- running ---------------------------------------------------------------------------------

def _log(path: str, text: str) -> None:
    if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def playbook_env(L: Layout, pid: str, m: dict) -> dict:
    """The environment a playbook's entry file runs in (also used to render its digest sections)."""
    pdir = L.pb(pid)
    return dict(os.environ, AIPB_ROOT=L.root, AIPB_PLAYBOOK_DIR=pdir,
                AIPB_CONFIG=os.path.join(pdir, "config.env"), AIPB_SECRETS=L.secret(pid),
                AIPB_STATE=os.path.join(pdir, "state.json"), AIPB_DATA=os.path.join(pdir, "data"),
                AIPB_CORE_ENV=L.core_env, PYTHONDONTWRITEBYTECODE="1",
                AIPB_AUTONOMY_MAX=str(m.get("autonomy_max", 0)),
                PYTHONPATH=L.p("core", "lib"))  # playbooks can `from aipb import notify`


def paused_since(L: Layout, pid: str) -> str | None:
    """When the playbook was paused (ISO time), or None when it runs normally."""
    return ((read_json(L.registry) or {}).get("playbooks", {}).get(pid) or {}).get("paused") or None


def _skip_paused(L: Layout, pid: str, pdir: str, since: str) -> int:
    """A paused playbook's run: nothing executes. The summary line says so (written once, not on every cron tick)."""
    line = style.messages(L)("pause.summary", since=since[:10])
    cur = summary.read(pdir)
    if not cur or cur["line"] != line:
        summary.write("unknown", line, pdir)
    events.record("run", pid, L, status="paused")
    return 0


def run(pid: str) -> int:
    L = require_root()
    check_id(pid)
    pdir = L.pb(pid)
    if not os.path.isdir(pdir):
        raise AipbError(f"{pid} is not installed.")
    since = paused_since(L, pid)
    if since:
        return _skip_paused(L, pid, pdir, since)
    m = read_json(os.path.join(pdir, "code", "playbook.json"))
    log = os.path.join(pdir, "logs", "run.log")
    try:
        with file_lock(os.path.join(pdir, ".run.lock"), blocking=False):
            env = playbook_env(L, pid, m)
            started = now_iso()
            t0 = time.monotonic()
            timed_out = False
            try:
                r = subprocess.run([sys.executable, os.path.join(pdir, "code", m["entry"])], env=env, cwd=pdir,
                                   capture_output=True, text=True, timeout=int(m.get("timeout_seconds", 300)))
                rc, out = r.returncode, (r.stdout + r.stderr)
            except subprocess.TimeoutExpired as e:
                timed_out, rc = True, 124
                partial = e.stdout if isinstance(e.stdout, str) else ""
                out = f"timed out after {m.get('timeout_seconds', 300)}s\n{partial}"
            _log(log, f"--- {started} rc={rc}\n{out}")
            write_json(os.path.join(pdir, "last_run.json"),
                       {"started": started, "finished": now_iso(), "rc": rc, "timed_out": timed_out})
            _record_run(L, pid, pdir, started, time.monotonic() - t0, rc, timed_out, out)
            return rc
    except LockBusy:
        _log(log, f"--- {now_iso()} skipped: previous run still in progress")
        events.record("run", pid, L, status="skipped")
        return 0


def _record_run(L: Layout, pid: str, pdir: str, started: str, seconds: float, rc: int, timed_out: bool,
                out: str) -> None:
    """C8: one run event (and one text event with what the run printed). Never raises."""
    try:
        sm = summary.read(pdir) or {}
        events.record("run", pid, L, status="timeout" if timed_out else ("ok" if rc == 0 else "failed"), rc=rc,
                      started=started, duration=round(seconds, 2), summary=sm.get("line"),
                      summary_status=sm.get("status"))
        if out and out.strip():
            events.record("text", pid, L, text=ai.truncate(out.strip(), events.TEXT_MAX * 2))
    except Exception:  # noqa: BLE001
        pass


# --- maintenance ------------------------------------------------------------------------------

def gc() -> list:
    L = require_root()
    notes = []
    reg = read_json(L.registry)
    today = datetime.date.today()
    for pid in reg["playbooks"]:
        m = read_json(L.pb(pid, "code", "playbook.json")) or {}
        data = m.get("data", {})
        ddir = L.pb(pid, "data")
        if not os.path.isdir(ddir):
            continue
        files = sorted(f for f in os.listdir(ddir) if not f.startswith("."))
        keep_days = int(data.get("retention_days", 30))
        for f in list(files):
            try:
                day = datetime.date.fromisoformat(f[:10])
            except ValueError:
                continue
            if (today - day).days > keep_days:
                os.unlink(os.path.join(ddir, f))
                files.remove(f)
                notes.append(f"{pid}: removed {f} (older than {keep_days} days)")
        cap = int(data.get("max_mb", 20)) * 1024 * 1024
        sizes = {f: os.path.getsize(os.path.join(ddir, f)) for f in files}
        total = sum(sizes.values())
        for f in files:  # oldest first
            if total <= cap:
                break
            os.unlink(os.path.join(ddir, f))
            total -= sizes[f]
            notes.append(f"{pid}: removed {f} (size cap {data.get('max_mb', 20)} MB)")
    notes += events.gc(L)
    from . import kb  # late import: kb imports manager
    notes += kb.kb_prune(root=L.root)
    _log(L.p("logs", "core.log"), f"--- {now_iso()} gc: {len(notes)} actions")
    return notes


def doctor(verify_clean: bool = False, fix_orphans: bool = False) -> list:
    issues = []
    try:
        markers = schedule.backend().markers()
    except AipbError as e:
        markers, issues = [], [f"cannot read schedules: {e.message}"]

    if verify_clean:
        for r in {layout.SYSTEM_ROOT, layout.user_root(), os.environ.get("AIPB_ROOT", "")} - {""}:
            if os.path.exists(r):
                issues.append(f"install folder still exists: {r}")
        issues += [f"schedule still present: {m}" for m in markers]
        if os.path.lexists(layout.skill_link()):
            issues.append(f"skill link still present: {layout.skill_link()}")
        for s in ("system", "user"):
            b = layout.bin_link(s)
            if os.path.islink(b) and "ai-playbooks" in os.readlink(b):
                issues.append(f"aipb link still present: {b}")
        return issues

    L = require_root()
    reg = read_json(L.registry)
    expected = {CORE_GC_MARKER, CORE_FLUSH_MARKER}
    for pid in reg["playbooks"]:
        m = read_json(L.pb(pid, "code", "playbook.json"))
        if m is None:
            issues.append(f"{pid}: code folder is missing or broken")
            continue
        m = effective(m, read_env(L.pb(pid, "config.env")), schedule_override(reg, pid))
        if m.get("approvals") is True:
            expected.add(POLL_MARKER)
            if POLL_MARKER not in markers:
                issues.append(f"{pid}: approvals poll schedule is missing from crontab")
        if not os.path.exists(L.journal(pid)):
            issues.append(f"{pid}: journal missing; uninstall may leave traces")
        if m.get("schedule"):
            expected.add(pid)
            if pid not in markers:
                issues.append(f"{pid}: schedule is missing from crontab")
    if any(b.get("enabled", True) for b in delivery.load(L)["bundles"].values()):
        expected.add(delivery.BUNDLE_MARKER)
        if delivery.BUNDLE_MARKER not in markers:
            issues.append("core: the schedule that sends bundles is missing; run `aipb delivery bundle on <id>` or `bundle set` again")
    for pid in reg["playbooks"]:
        if pid not in delivery.load(L)["routes"] and (read_json(L.pb(pid, "code", "playbook.json")) or {}).get("delivery", {}).get("kind"):
            issues.append(f"{pid}: no delivery route yet; run the delivery step (`aipb delivery route set {pid} ...`)")
    from . import panelctl, panelexpose
    if panelctl.is_installed(L):
        expected |= set(panelctl.MARKERS)
        issues += panelexpose.issues(L)
    for f in os.listdir(L.journal_dir):
        if f.endswith(".jsonl") and not f.startswith("core") and f[:-6] not in reg["playbooks"]:
            issues.append(f"{f[:-6]}: half-finished install; run `aipb uninstall {f[:-6]} --data delete`")
    if CORE_GC_MARKER not in markers:
        issues.append("core: daily cleanup schedule is missing")
    # Installs from before C3 have no flush job; it matters only once quiet hours are on (`aipb quiet set` adds it).
    if CORE_FLUSH_MARKER not in markers and quiet.settings(L)["on"]:
        issues.append("core: quiet-hours digest schedule is missing; run `aipb quiet set <start> <end>` again")
    orphans = [m for m in markers if m not in expected]
    for o in orphans:
        if fix_orphans:
            schedule.backend().remove(o)
            issues.append(f"removed orphan schedule: {o}")
        else:
            issues.append(f"orphan schedule (no playbook): {o}; `aipb doctor --fix-orphans` removes it")
    link = layout.skill_link()
    if not (os.path.islink(link) and os.readlink(link) == L.p("core", "skill")):
        issues.append(f"skill link missing or wrong: {link}")
    return issues


def status(pid: str | None = None) -> list:
    L = require_root()
    reg = read_json(L.registry)
    rows = []
    for p, info in sorted(reg["playbooks"].items()):
        if pid and p != pid:
            continue
        last = read_json(L.pb(p, "last_run.json")) or {}
        rows.append({"id": p, "name": info["name"], "version": info["version"], "history": info.get("history"),
                     "last_run": last.get("finished"), "last_rc": last.get("rc"),
                     "paused": bool(info.get("paused")), "paused_since": info.get("paused"),
                     "summary": summary.read(L.pb(p))}  # C4: None when the playbook wrote none
                    | _custom_fields(L, p))
    if pid and not rows:
        raise AipbError(f"{pid} is not installed.")
    return rows


def _custom_fields(L: Layout, pid: str) -> dict:
    st = custom.state(L, pid)
    return {"custom": st["custom"], "tuned": st["tuned"], "customization": st}


def doctor_info(L: Layout | None = None) -> list:
    """Informational lines for `aipb doctor`; never errors. A customized playbook is the user's choice."""
    L = L or require_root()
    out = []
    t = style.messages(L)
    for pid, info in sorted(read_json(L.registry)["playbooks"].items()):
        if info.get("paused"):
            out.append(t("pause.info", id=pid, since=info["paused"][:10]))
        if info.get("schedule_override"):
            out.append(t("schedule.info", id=pid, cron=info["schedule_override"]["cron"]))
        st = custom.state(L, pid, show_values=False)
        if st["custom"] or st["pending_merge"]:
            out.append(f"{pid}: customized ({custom.describe(st)}); updates keep your edits")
    from . import panelctl, panelexpose
    if panelctl.is_installed(L) and (panelctl._config(L).get("mode") or "local") != "local":
        cfg = panelctl._config(L)
        out.append(f"panel: access mode {cfg['mode']} ({panelexpose.public_url(cfg)})")
    return out


def quiet_cmd(action: str, start: str = "", end: str = "") -> str:
    """`aipb quiet set|off|show` (C3). `set` also adds the digest job on installs made before it existed."""
    L = require_root()
    if action == "show":
        return quiet.show(L)
    if action == "off":
        return quiet.off(L)
    if not (start and end):
        raise AipbError("Give a start and an end time.", "Example: aipb quiet set 22:00 08:00")
    msg = quiet.set_hours(L, start, end)
    with file_lock(L.lock):
        if CORE_FLUSH_MARKER not in schedule.backend().markers():
            Journal(L.journal("core"), L.root).schedule(CORE_FLUSH_MARKER, "*/10 * * * *",
                                                        cron_command(L, "notify-flush"))
    return msg


# --- pause and schedule (`aipb pause|resume|schedule`; DESIGN.md §13) -----------------------------

def _installed_entry(reg: dict, pid: str) -> dict:
    info = reg.get("playbooks", {}).get(pid)
    if info is None:
        raise AipbError(f"{pid} is not installed.", "See `aipb list`.")
    return info


def set_paused(pid: str, paused: bool) -> str:
    """`aipb pause <id>` / `aipb resume <id>`: a flag in registry.json. The cron line stays where it is (so uninstall
    stays clean); `run` skips the playbook while the flag is set. Doing it twice is harmless."""
    L = require_root()
    check_id(pid)
    t = style.messages(L)
    with file_lock(L.lock):
        reg = read_json(L.registry)
        info = _installed_entry(reg, pid)
        if paused:
            if info.get("paused"):
                return t("pause.already", id=pid, since=info["paused"][:10])
            info["paused"] = now_iso()
        else:
            if not info.get("paused"):
                return t("resume.not_paused", id=pid)
            was = info.pop("paused")
        write_json(L.registry, reg)
    if not paused:  # drop the "paused" summary line now, instead of waiting for the next run
        cur = summary.read(L.pb(pid))
        if cur and cur["line"] == t("pause.summary", since=was[:10]):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(L.pb(pid), summary.FILE))
    events.record("run", pid, L, status="paused" if paused else "resumed")
    return t("pause.done" if paused else "resume.done", id=pid)


def schedule_info(L: Layout, pid: str, reg: dict | None = None, count: int = 5) -> dict:
    """What `aipb schedule show` says: the cron in force, where it comes from, and the next runs (server time)."""
    reg = reg or read_json(L.registry) or {"playbooks": {}}
    info = _installed_entry(reg, pid)
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    cfg = read_env(L.pb(pid, "config.env"))
    default = (effective(m, cfg).get("schedule") or {}).get("cron")
    ovr = schedule_override(reg, pid)
    cron = (effective(m, cfg, ovr).get("schedule") or {}).get("cron")
    runs = []
    if cron:
        try:
            runs = [d.astimezone().isoformat(timespec="minutes") for d in schedule.next_runs(cron, count)]
        except AipbError:
            pass
    return {"id": pid, "cron": cron, "source": "none" if not cron else ("override" if ovr else "default"),
            "default_cron": default, "override_set": (info.get("schedule_override") or {}).get("set"),
            "paused": bool(info.get("paused")), "next_runs": runs,
            "timezone": preflight._timezone()}


AI_OVERLAP_MINUTES = 10
AI_MANY_TIMES = 12   # a playbook that fires more often than this a day only asks the AI when something happens


def schedule_notes(L: Layout, pid: str, cron: str, reg: dict | None = None) -> list:
    """Advice about a schedule, as data: [{"level": "warn", "kind": "ai_overlap", "other", "time", "message"}].
    "warn" is the panel's attention level (icon and words, never an error and never a blocker): AI jobs close together
    can hit the AI usage limit together (DESIGN.md §26.6). A playbook that fires often only asks the AI when something
    happens, so it is left out."""
    reg = reg or read_json(L.registry) or {"playbooks": {}}
    t = style.messages(L)
    mine = schedule.daily_times(cron)
    if len(mine) > AI_MANY_TIMES:
        return []
    out = []
    for other, _ in sorted(reg["playbooks"].items()):
        if other == pid:
            continue
        em = installed_effective(L, other)
        c2 = (em.get("schedule") or {}).get("cron")
        if not c2 or "ai" not in em:
            continue
        theirs = schedule.daily_times(c2)
        if len(theirs) > AI_MANY_TIMES:
            continue
        for a in mine:
            hit = next((b for b in theirs if min(abs(a - b), 1440 - abs(a - b)) <= AI_OVERLAP_MINUTES), None)
            if hit is not None:
                when = f"{hit // 60:02d}:{hit % 60:02d}"
                out.append({"level": "warn", "kind": "ai_overlap", "other": other, "time": when,
                            "message": t("schedule.warn.overlap", id=pid, other=other, time=when, minutes=AI_OVERLAP_MINUTES)})
                break
    return out


def schedule_warnings(L: Layout, pid: str, cron: str, reg: dict | None = None) -> list:
    """The messages of `schedule_notes`. Advice only; it never blocks."""
    return [n["message"] for n in schedule_notes(L, pid, cron, reg)]


def schedule_set(pid: str, spec: str | None, reset: bool = False) -> tuple:
    """`aipb schedule set <id> "<cron>"` / `--reset`. Validates, changes the cron line through the journal, and keeps
    the choice in registry.json (so `aipb update` and settings changes do not undo it). Returns (message, warnings)."""
    L = require_root()
    check_id(pid)
    t = style.messages(L)
    with file_lock(L.lock):
        reg = read_json(L.registry)
        info = _installed_entry(reg, pid)
        m = read_json(L.pb(pid, "code", "playbook.json")) or {}
        cfg = read_env(L.pb(pid, "config.env"))
        default = (effective(m, cfg).get("schedule") or {}).get("cron")
        if not default:
            raise AipbError(f"{pid} has no schedule to change: it runs only when asked.",
                            "Only playbooks that run on a schedule can be rescheduled.")
        if reset or not spec:
            spec = None
        else:
            spec = schedule.parse_cron(spec)["spec"]
            if not schedule.next_runs(spec, 1):
                raise AipbError("That schedule never fires (for example 31 February).")
            if spec == default:
                spec = None
        old = schedule_override(reg, pid) or default
        new = spec or default
        if new != old:
            Journal(L.journal(pid), L.root).schedule(pid, new, cron_command(L, f"run {pid}"))
        if spec:
            info["schedule_override"] = {"cron": spec, "set": now_iso(), "default": default}
        else:
            info.pop("schedule_override", None)
        write_json(L.registry, reg)
        warns = schedule_warnings(L, pid, new, reg)
    events.record("run", pid, L, status="rescheduled", summary=new)
    if spec:
        return t("schedule.set", id=pid, cron=spec, old=old), warns
    return t("schedule.reset", id=pid, cron=default), warns


def secret_set(name: str, key: str) -> str:
    L = require_root()
    if not name.replace("-", "").isalnum() or not key.replace("_", "").isalnum():
        raise AipbError("Invalid secret name or key.")
    value = os.environ.get("AIPB_SECRET_VALUE") if os.environ.get("AIPB_TEST") else None
    if value is None:
        value = getpass.getpass(f"{key} (input hidden): ")
    if not value:
        raise AipbError("Empty value; nothing saved.")
    return secret_store(L, name, key, value)


def secret_store(L: Layout, name: str, key: str, value: str) -> str:
    """Write one secret value (0600). Shared by `aipb secret set` and the panel's write-only `secret.set` action;
    the value is never returned or logged."""
    if not name.replace("-", "").isalnum() or not key.replace("_", "").isalnum():
        raise AipbError("Invalid secret name or key.")
    if not value or "\n" in value or "\r" in value or "\x00" in value:
        raise AipbError("A secret must be one non-empty line.")
    path = L.secret(name)
    with file_lock(L.lock):
        cur = read_env(path)
        cur[key] = value
        if not os.path.exists(path):
            atomic_write(path, "", 0o600)
        write_env(path, cur, 0o600)
    return f"Saved {key} in {path} (only readable by {getpass.getuser()})."


def ai_test() -> dict:
    claude, how = preflight.locate_claude()
    if not claude:
        return {"ok": False, "reason": "Claude Code CLI not found.",
                "agent": "Find it with `command -v claude`, then `aipb init --claude <path>`; or offer to install it.",
                "human": f"Install Claude Code: {preflight.CLAUDE_DOCS}"}
    try:
        r = subprocess.run([claude, "-p", "Reply with exactly the word OK and nothing else."],
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "claude": claude, "reason": "No answer within 120 seconds.",
                "agent": "Check network access to the API and retry once; then check `claude` interactively."}
    ok = r.returncode == 0 and "OK" in r.stdout
    res = {"ok": ok, "claude": claude, "found_by": how, "rc": r.returncode}
    if not ok:
        res["reason"] = (r.stderr or r.stdout).strip()[-500:]
        res["agent"] = ("If the error is about login/auth: headless runs need a saved login for this user. "
                        "Ask the user to run `claude` once and log in, or `claude setup-token` for a long-lived "
                        "token. Then run `aipb ai-test` again.")
        res["without"] = "Alerts are sent as plain text, without the AI's diagnosis or summary."
    return res


# --- language, icons, translations (A2; logic in style.py and i18n.py) -----------------------------

def catalog_dir(L: Layout, pid: str) -> str:
    """Folder whose messages/ holds a playbook's catalogs: its code folder (where install puts them)."""
    for d in (L.pb(pid, "code"), L.pb(pid)):
        if os.path.isfile(os.path.join(d, "messages", "en.json")):
            return d
    return L.pb(pid, "code")


def i18n_check(target: str | None, every: bool = False) -> list:
    """Plain-language catalog problems: `target` = playbook id, None = the core; every = core + all playbooks."""
    from . import i18n, style
    L = require_root()
    reg = read_json(L.registry)
    if target and target not in reg["playbooks"]:
        raise AipbError(f"{target} is not installed.", "See `aipb list`.")
    out = []
    if every or not target:
        out += [f"core: {p}" for p in style.check_core()]
    for pid in sorted(reg["playbooks"] if every else ([target] if target else [])):
        out += [f"{pid}: {p}" for p in i18n.check(catalog_dir(L, pid))]
    return out


def i18n_notes(L: Layout) -> list:
    """Non-blocking notes for `aipb doctor`: messages missing in the chosen language (English is used)."""
    from . import i18n
    lang = i18n.language(L.core_env)
    if lang == "en":
        return []
    dirs = [layout.SOURCE_CORE] + [catalog_dir(L, pid) for pid in read_json(L.registry)["playbooks"]]
    total = 0
    for d in dirs:
        en = i18n._read_json(os.path.join(d, "messages", "en.json"))
        have = {}
        for code in dict.fromkeys([lang.split("-")[0], lang]):
            have.update(i18n._read_json(os.path.join(d, "messages", f"{code}.json")))
        total += len(set(en) - set(have))
    if not total:
        return []
    return [f"{total} message(s) are not translated to '{lang}' yet; English is used for them. "
            "Ask the assistant to translate them (references/language-and-style.md)."]
