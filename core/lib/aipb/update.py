"""Updating an installed playbook or the core; see DESIGN.md §14.

Code is replaced; user settings (config.env, RULES.md, state.json) are kept and backed up first.
Config schema changes ship as migrations in the new playbook.json:

  "migrations": [{"from": "0.1.0", "rename": {"OLD": "NEW"}, "set_defaults": {"KEY": "value"},
                  "remove": ["KEY"]}]

A migration runs when the installed version <= its "from" < the new version, in the listed order.
Inside one migration: rename, then set_defaults (only keys that are missing), then remove.
If any step fails, the code, settings and schedule are put back as they were.
"""
from __future__ import annotations

import os
import shutil

from . import custom, manager, naming, schedule
from .journal import Journal
from .layout import Layout
from .util import AipbError, file_lock, now_iso, parse_version, read_env, read_json, write_env, write_json

KEPT_FILES = ("config.env", "RULES.md", "state.json")


def _maybe_fail(step: str) -> None:
    """Test hook: AIPB_TEST_UPDATE_FAIL_AT=<step> makes the update fail at that step."""
    if os.environ.get("AIPB_TEST") and os.environ.get("AIPB_TEST_UPDATE_FAIL_AT") == step:
        raise AipbError(f"test failure at {step}")


# --- migrations ----------------------------------------------------------------------------------

def _check_migrations(migs) -> list:
    if migs is None:
        return []
    if not isinstance(migs, list):
        raise AipbError("playbook.json: 'migrations' must be a list.")
    for i, mg in enumerate(migs):
        where = f"playbook.json: migrations[{i}]"
        if not isinstance(mg, dict) or "from" not in mg:
            raise AipbError(f"{where} needs a 'from' version.")
        parse_version(mg["from"])
        extra = set(mg) - {"from", "set_defaults", "rename", "remove", "note"}
        if extra:
            raise AipbError(f"{where}: unknown keys {', '.join(sorted(extra))}.")
        if not isinstance(mg.get("set_defaults", {}), dict) or not isinstance(mg.get("rename", {}), dict):
            raise AipbError(f"{where}: 'set_defaults' and 'rename' must be objects.")
        if not isinstance(mg.get("remove", []), list):
            raise AipbError(f"{where}: 'remove' must be a list.")
    return migs


def applicable(migs: list, old: str, new: str) -> list:
    lo, hi = parse_version(old), parse_version(new)
    return [mg for mg in migs if lo <= parse_version(mg["from"]) < hi]


def apply_migration(cfg: dict, mg: dict) -> tuple:
    """Returns (new config, notes). Keeps the order of existing keys."""
    notes = []
    out = dict(cfg)
    for old, new in mg.get("rename", {}).items():
        if old not in out:
            continue
        if new in out:
            notes.append(f"{old} not renamed: {new} already set; {old} dropped")
            out.pop(old)
            continue
        out = {(new if k == old else k): v for k, v in out.items()}
        notes.append(f"renamed {old} → {new}")
    for k, v in mg.get("set_defaults", {}).items():
        if k not in out:
            out[k] = "" if v is None else str(v)
            notes.append(f"added {k}")
    for k in mg.get("remove", []):
        if out.pop(k, None) is not None:
            notes.append(f"removed {k}")
    return out, notes


# --- playbook ------------------------------------------------------------------------------------

def _backup_dir(pdir: str, old: str) -> str:
    base = os.path.join(pdir, f"backup-{old}")
    path, n = base, 2
    while os.path.exists(path):
        path, n = f"{base}-{n}", n + 1
    return path


def _cron(m: dict | None, config: dict | None = None, override: str | None = None) -> str | None:
    """The cron line a manifest wants given the playbook's settings (schedule_if is resolved against them) and the
    user's own schedule (`aipb schedule set`), which an update keeps."""
    return ((manager.effective(m or {}, config or {}, override)).get("schedule") or {}).get("cron") or None


def _any_cron(m: dict) -> str | None:
    return ((m.get("schedule") or (m.get("schedule_if") or {}).get("schedule")) or {}).get("cron") or None


def update_playbook(src_dir: str, allow_downgrade: bool = False) -> list:
    L = manager.require_root()
    src = os.path.abspath(src_dir)
    m = manager.load_manifest(src)
    migs = _check_migrations(m.get("migrations"))
    pid, new = m["id"], m["version"]
    notes = []

    with file_lock(L.lock):
        reg = read_json(L.registry)
        cur = reg["playbooks"].get(pid)
        if not cur:
            raise AipbError(f"{pid} is not installed.", f"Install it first: `aipb install {src_dir}`.")
        old = cur["version"]
        if parse_version(new) == parse_version(old):
            return [f"{pid} {old} is already installed. Nothing to do."]
        downgrade = parse_version(new) < parse_version(old)
        if downgrade and not allow_downgrade:
            raise AipbError(f"{pid} {old} is installed; {new} is older.",
                            "Downgrading may not undo config migrations. Only do it if the user asks "
                            "(allow_downgrade).")

        pdir = L.pb(pid)
        code, code_new, code_old = (os.path.join(pdir, n) for n in ("code", ".code-new", ".code-old"))
        old_m = read_json(os.path.join(code, "playbook.json")) or {}
        for p in (code_new, code_old):
            shutil.rmtree(p, ignore_errors=True)  # leftovers of a crashed update

        # 1. Back up user settings. The backup stays inside the playbook folder (removed on uninstall).
        bdir = _backup_dir(pdir, old)
        os.makedirs(bdir)
        for f in KEPT_FILES:
            if os.path.exists(os.path.join(pdir, f)):
                shutil.copy2(os.path.join(pdir, f), os.path.join(bdir, f))
        notes.append(f"backed up settings to {bdir}")

        shipped_before = custom.read_record(pdir)
        # What is really scheduled now (the crontab is the truth, in case settings were edited by hand).
        override = manager.schedule_override(reg, pid)
        old_cron = _cron(old_m, read_env(os.path.join(pdir, "config.env")), override)
        if pid in schedule.backend().markers():
            old_cron = old_cron or _any_cron(old_m)
        else:
            old_cron = None
        new_cron = None  # known after the migration below (schedule_if depends on the migrated settings)
        schedule_touched = False
        try:
            # 2. Replace code: copy next to it first, then swap with two renames.
            shutil.copytree(src, code_new, ignore=manager.COPY_IGNORE)
            new_record = custom.build_record(code_new, m)  # the pristine release, before edits are carried over
            carry_notes = custom.carry_over(code, code_new, shipped_before, bdir)
            _maybe_fail("code")
            os.rename(code, code_old)
            os.rename(code_new, code)
            notes.append(f"replaced code {old} → {new}")
            notes += carry_notes
            custom.write_record(pdir, new_record)

            # 3. Migrate config.env.
            cfg_path = os.path.join(pdir, "config.env")
            cfg = read_env(cfg_path)
            todo = [] if downgrade else applicable(migs, old, new)
            for mg in todo:
                cfg, n = apply_migration(cfg, mg)
                notes += [f"migration from {mg['from']}: {x}" for x in n]
            for q in m.get("questions", []):  # new non-secret settings get their default
                if not q.get("secret") and q["key"] not in cfg and q.get("default") is not None:
                    cfg[q["key"]] = str(q["default"])
                    notes.append(f"new setting {q['key']}={q['default']} (default)")
                elif q.get("required") and not q.get("secret") and q["key"] not in cfg:
                    notes.append(f"new required setting {q['key']} has no value: ask the user")
            _maybe_fail("migrate")
            mode = os.stat(cfg_path).st_mode & 0o777 if os.path.exists(cfg_path) else 0o644
            write_env(cfg_path, cfg, mode)

            # 4. Schedule (re-evaluates schedule_if/approvals_if on the migrated settings). Journaled, so uninstall removes the new line too (undo removes by marker).
            new_cron = _cron(m, cfg, override)
            if new_cron != old_cron:
                schedule_touched = True
                if new_cron:
                    Journal(L.journal(pid), L.root).schedule(pid, new_cron, manager.cron_command(L, f"run {pid}"))
                    notes.append(f"schedule changed: {old_cron or 'none'} → {new_cron}")
                else:
                    schedule.backend().remove(pid)
                    notes.append("schedule removed (the new version has none)")
            _maybe_fail("schedule")

            # 5. Registry last: it says "this version is installed".
            reg["playbooks"][pid].update(version=new, previous_version=old, updated=now_iso())
            _maybe_fail("registry")
            write_json(L.registry, reg)
            manager.sync_poll_schedule(L)  # the new version may have turned approvals on or off
        except BaseException as e:
            _restore_playbook(L, pid, bdir, old_cron, schedule_touched, shipped_before)
            msg = e.message if isinstance(e, AipbError) else f"{e.__class__.__name__}: {e}"
            raise AipbError(f"Update of {pid} to {new} failed: {msg}. Restored {old}.",
                            f"Settings backup: {bdir}.")
        shutil.rmtree(code_old, ignore_errors=True)
    notes.append(f"updated {pid} {old} → {new}")
    return notes


def _restore_playbook(L: Layout, pid: str, bdir: str, old_cron: str | None, schedule_touched: bool,
                      shipped_before: dict | None = None) -> None:
    pdir = L.pb(pid)
    code, code_new, code_old = (os.path.join(pdir, n) for n in ("code", ".code-new", ".code-old"))
    if os.path.isdir(code_old):
        shutil.rmtree(code, ignore_errors=True)
        os.rename(code_old, code)
    shutil.rmtree(code_new, ignore_errors=True)
    for f in KEPT_FILES:
        b = os.path.join(bdir, f)
        if os.path.exists(b):
            shutil.copy2(b, os.path.join(pdir, f))
    sp = os.path.join(pdir, custom.SHIPPED)
    if shipped_before is None:
        if os.path.exists(sp):
            os.unlink(sp)  # it did not exist before this update
    else:
        write_json(sp, shipped_before)
    if schedule_touched:
        if old_cron:
            schedule.backend().add(pid, old_cron, manager.cron_command(L, f"run {pid}"))
        else:
            schedule.backend().remove(pid)


# --- core ----------------------------------------------------------------------------------------

def update_core(src_core_dir: str, allow_downgrade: bool = False) -> list:
    """Replace <root>/core with a new core folder (the one with VERSION, bin/, lib/). Everything else stays."""
    L = manager.require_root()
    src = os.path.abspath(src_core_dir)
    for need in ("VERSION", os.path.join("bin", "aipb"), os.path.join("lib", "aipb")):
        if not os.path.exists(os.path.join(src, need)):
            raise AipbError(f"{src} does not look like an aipb core folder (missing {need}).")
    new = manager.core_version(src)
    old = manager.core_version(L.core)
    if parse_version(new) == parse_version(old):
        return [f"Core {old} is already installed. Nothing to do."]
    if parse_version(new) < parse_version(old):
        if not allow_downgrade:
            raise AipbError(f"Core {old} is installed; {new} is older.", "Only downgrade if the user asks.")
    if os.path.realpath(src) == os.path.realpath(L.core):
        raise AipbError("The source is the installed core itself.")

    with file_lock(L.lock):
        reg = read_json(L.registry)
        needs = [f"{pid} (needs {m['core_min']})" for pid in reg["playbooks"]
                 for m in [read_json(L.pb(pid, "code", "playbook.json")) or {}]
                 if m.get("core_min") and parse_version(m["core_min"]) > parse_version(new)]
        if needs:
            raise AipbError(f"Core {new} is too old for: {', '.join(needs)}.")
        core, core_new, core_old = L.core, L.p(".core-new"), L.p(".core-old")
        for p in (core_new, core_old):
            shutil.rmtree(p, ignore_errors=True)
        try:
            shutil.copytree(src, core_new, ignore=manager.COPY_IGNORE)
            os.chmod(core_new, os.stat(core).st_mode & 0o777)
            _maybe_fail("core")
            os.rename(core, core_old)
            os.rename(core_new, core)
            naming.reapply(L)  # the user's assistant name lives in the skill description
            reg["core_version"] = new
            reg["core_previous_version"] = old
            _maybe_fail("core-registry")
            write_json(L.registry, reg)
        except BaseException as e:
            if os.path.isdir(core_old):
                shutil.rmtree(core, ignore_errors=True)
                os.rename(core_old, core)
            shutil.rmtree(core_new, ignore_errors=True)
            msg = e.message if isinstance(e, AipbError) else f"{e.__class__.__name__}: {e}"
            raise AipbError(f"Core update to {new} failed: {msg}. Restored {old}.")
        shutil.rmtree(core_old, ignore_errors=True)
    return [f"updated core {old} → {new}"]
