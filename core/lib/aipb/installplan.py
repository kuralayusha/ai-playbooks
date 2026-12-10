"""Installing from the panel (DESIGN.md §26.9): can this playbook be installed from a form, what would that change
(a dry run), doing it, and otherwise a copy-ready prompt for the user's own assistant.

Two layers:
  form    no secrets, no human steps, no assistant needed, a channel is set up, and the playbook's files are on this
          server (`catalog.source_dir`). The install is `manager.install`, journaled as from the CLI.
  prompt  everything else. The text holds the answers already chosen and never a secret.

Callers give a catalog id and answers. A path or a URL is never accepted, and nothing is downloaded."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import sys

from . import ai, catalog, channels, delivery, layout, manager, notify, schedule, style
from .journal import Journal
from .layout import Layout
from .util import AipbError, file_lock, parse_version, read_json

REPO_URL = "https://github.com/kuralayusha/ai-playbooks"
RELEASES_URL = REPO_URL + "/releases"
VALUE_MAX = 500


class Refusal(Exception):
    """A request that is not carried out: a stable `code` and small non-secret details."""
    def __init__(self, code: str, **extra):
        super().__init__(code)
        self.code, self.extra = code, extra


def platform_id() -> str:
    return "macos" if sys.platform == "darwin" else "linux"


def _registry(L: Layout) -> dict:
    return (read_json(L.registry) or {}).get("playbooks", {})


def _load(pid: str) -> tuple:
    """(catalog entry, full manifest or None, source folder or None). Unknown ids are refused."""
    row = catalog.find(pid)
    if row is None:
        raise Refusal("not_found")
    src = catalog.source_dir(pid)
    m = None
    if src:
        try:
            m = manager.load_manifest(src)
        except (AipbError, ValueError, TypeError, KeyError):
            src = None
    return row, m, src


def blockers(L: Layout, row: dict, src: str | None) -> list:
    """Why the form install is not offered for a playbook that is not installed yet (empty = it is offered)."""
    out = []
    pid, req = row["id"], row.get("requires")
    if os.path.exists(L.journal(pid)) or os.path.exists(L.pb(pid)):
        out.append("half_installed")
    if not isinstance(req, dict):
        out.append("no_requires")
        req = {}
    if req.get("agent_needed") or req.get("secrets") or req.get("human_steps"):
        out.append("agent_needed")
    if any(q.get("secret") and q.get("required") for q in row.get("questions", [])):
        out.append("secret_required")
    try:
        if row.get("core_min") and parse_version(row["core_min"]) > parse_version(manager.core_version()):
            out.append("core_old")
    except AipbError:
        out.append("core_old")
    if row.get("platforms") and platform_id() not in row["platforms"]:
        out.append("platform")
    have = notify.configured(L)
    ch = req.get("channels") or {}
    if len(have) < max(1, ch.get("min", 1)):
        out.append("no_channel")
    elif ch.get("types") and not set(ch["types"]) & set(have):
        out.append("channel_type")
    elif ch.get("buttons") and "telegram" not in have:
        out.append("buttons")
    if not src:
        out.append("no_source")
    return out


def spec(L: Layout, pid: str) -> dict:
    """Everything the panel needs to draw the page: the mode, the reasons, the questions and the channels."""
    row, m, src = _load(pid)
    info = _registry(L).get(pid)
    questions = row.get("questions", [])
    have = notify.configured(L)
    data = (m or {}).get("data", {})
    out = {"id": pid, "name": row["name"], "version": row["version"], "summary": row["summary"],
           "installed": info is not None, "releases_url": RELEASES_URL,
           "questions": [q for q in questions if not q.get("secret")],
           "secrets": [{"key": q["key"], "prompt": q.get("prompt", ""), "required": bool(q.get("required"))}
                       for q in questions if q.get("secret")],
           "delivery": row.get("delivery", ""),
           "channels": [{"id": c, "name": channels.REGISTRY[c].name} for c in have if c in channels.REGISTRY],
           "history_default": row.get("history_default", "none"), "history_contents": data.get("history_contents", "")}
    if info is not None:
        newer = catalog.newer(row["version"], info.get("version", ""))
        out.update(mode="installed", reasons=[], installed_version=info.get("version", ""), update_available=newer,
                   update_prompt=update_prompt(L, row, info.get("version", "")) if newer else "")
        return out
    reasons = blockers(L, row, src)
    out.update(mode="prompt" if reasons else "form", reasons=reasons)
    return out


def check_answers(questions: list, answers: dict, autonomy_max: int = 2, need_required: bool = True) -> dict:
    """Field errors {key: code}; empty when fine. Secret questions are never accepted here."""
    known = {q["key"]: q for q in questions}
    errors = {}
    for key, val in answers.items():
        q = known.get(key)
        if key == "HISTORY":
            if val not in manager.HISTORY_CHOICES:
                errors[key] = "bad_value"
        elif q is None or q.get("secret"):
            errors[key] = "unknown_setting"
        elif len(val) > VALUE_MAX or any(c in val for c in "\n\r\x00"):
            errors[key] = "bad_value"
        elif val and q.get("choices") and val not in q["choices"]:
            errors[key] = "bad_value"
        elif key == "AUTONOMY" and val and (val not in ("0", "1", "2") or int(val) > autonomy_max):
            errors[key] = "bad_value"
    if need_required:
        for key, q in known.items():
            if q.get("required") and not q.get("secret") and key not in errors \
                    and not str(answers.get(key, q.get("default")) or "").strip():
                errors[key] = "required"
    return errors


def _check_channels(L: Layout, row: dict, chosen: list) -> list:
    """The channels of the new route. A playbook without messages of its own takes none."""
    if not row.get("delivery"):
        if chosen:
            raise Refusal("bad_channels")
        return []
    have = notify.configured(L)
    ids = list(dict.fromkeys(chosen))
    need = (row.get("requires") or {}).get("channels") or {}
    if any(c not in have for c in ids):
        raise Refusal("channel_not_set_up")
    if len(ids) < max(1, need.get("min", 1)):
        raise Refusal("need_channel", n=max(1, need.get("min", 1)))
    if need.get("types") and not set(need["types"]) & set(ids):
        raise Refusal("channel_type", types=", ".join(need["types"]))
    if need.get("buttons") and "telegram" not in ids:
        raise Refusal("channel_type", types="telegram")
    return ids


def _source_files(src: str) -> list:
    """The file names `manager.install` copies (the same ignore rules), relative to the playbook's code folder."""
    out = []
    skip = ("__pycache__", "*.pyc", "tests", ".git")
    for base, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if not any(fnmatch.fnmatch(d, p) for p in skip))
        out += [os.path.relpath(os.path.join(base, f), src) for f in sorted(files)
                if not any(fnmatch.fnmatch(f, p) for p in skip)]
    return out


def _cron_line(L: Layout, marker: str, cron: str, args: str) -> str:
    return f"{cron} {manager.cron_command(L, args)} {schedule.TAG}{marker}"


def plan(L: Layout, pid: str, answers: dict, chosen: list) -> dict:
    """The dry run: what installing would add. Changes nothing. `token` ties a later install to exactly this."""
    row, m, src = _load(pid)
    if pid in _registry(L):
        raise Refusal("already_installed")
    reasons = blockers(L, row, src)
    if reasons:
        raise Refusal("form_not_available", reasons=reasons)
    errors = check_answers(m["questions"], answers, int(m.get("autonomy_max", 0)))
    if errors:
        raise Refusal("invalid_settings", fields=errors)
    ids = _check_channels(L, row, chosen)
    try:
        config, _ = manager.resolve_answers(m, answers)
    except AipbError as e:
        raise Refusal("refused", detail=e.message)
    em = manager.effective(m, config)
    cron = (em.get("schedule") or {}).get("cron") or ""
    jobs = []
    if em.get("approvals") is True and manager.POLL_MARKER not in schedule.backend().markers():
        jobs.append(_cron_line(L, manager.POLL_MARKER, "* * * * *", "poll"))
    base = f"playbooks/{pid}/"
    names = _source_files(src)
    files = [{"path": base + "code/", "what": "code", "count": len(names)},
             {"path": base + "config.env", "what": "config"},
             {"path": base + "data/", "what": "data"},
             {"path": base + "logs/", "what": "logs"},
             {"path": f"journal/{pid}.jsonl", "what": "journal"},
             {"path": "registry.json", "what": "registry"}]
    if ids:
        files.append({"path": "config/delivery.json", "what": "delivery"})
    data = m.get("data", {})
    line = _cron_line(L, pid, cron, f"run {pid}") if cron else ""
    out = {"id": pid, "name": row["name"], "version": m["version"], "cron": cron, "cron_line": line,
           "core_jobs": jobs, "files": files, "code_files": names[:40], "network": list(m.get("network", [])),
           "ai": {k: m["ai"][k] for k in ("when", "sends", "fallback") if k in m["ai"]} if isinstance(m.get("ai"), dict) else None,
           "data": {"history": config["HISTORY"], "contents": data.get("history_contents", ""),
                    "retention_days": data.get("retention_days"), "max_mb": data.get("max_mb"),
                    "outside": list(m.get("root_data", [])) + list(m.get("root_data_shared", []))},
           "settings": [{"key": k, "value": v, "chosen": k in answers} for k, v in config.items() if k != "HISTORY"],
           "later_secrets": [q["key"] for q in m["questions"] if q.get("secret")],
           "route": {"channels": ids, "kind": row["delivery"]} if ids else None,
           "approvals": em.get("approvals") is True, "autonomy_max": int(m.get("autonomy_max", 0))}
    seed = json.dumps([pid, m["version"], config, ids, line, jobs, names], sort_keys=True, ensure_ascii=False)
    out["token"] = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]
    return out


def _rollback(L: Layout, pid: str) -> None:
    """Undo an install that failed halfway, so the panel never leaves the user with a half-installed playbook."""
    with file_lock(L.lock):
        if pid in _registry(L) or not os.path.exists(L.journal(pid)):
            return
        Journal(L.journal(pid), L.root).undo()
        if os.path.exists(L.journal(pid)):
            os.unlink(L.journal(pid))


def install(L: Layout, pid: str, answers: dict, chosen: list, token: str) -> dict:
    """Install exactly what `plan` showed, then set the delivery route."""
    shown = plan(L, pid, answers, chosen)
    if shown["token"] != token:
        raise Refusal("preview_stale")
    src = catalog.source_dir(pid)
    try:
        message = manager.install(src, None, answers)
    except BaseException:
        _rollback(L, pid)
        raise
    warnings = []
    ids = (shown["route"] or {}).get("channels", [])
    if ids:
        try:
            warnings = delivery.route_set(pid, "on", ids, shown["route"]["kind"])
        except AipbError as e:
            warnings = [f"{e.message} {e.hint or ''}".strip()]
    return {"message": message, "warnings": warnings, "plan": shown, "channels": ids}


# --- layer B: the prompt ----------------------------------------------------------------------------------

def prompt(L: Layout, pid: str, answers: dict, chosen: list) -> str:
    """A copy-ready install request for the user's own assistant. Chosen answers only, never a secret: secret
    questions are refused, and a value that the secret masker would change is left out."""
    row, _, _ = _load(pid)
    questions = row.get("questions", [])
    errors = check_answers(questions, answers, need_required=False)
    if errors:
        raise Refusal("invalid_settings", fields=errors)
    have = notify.configured(L)
    if any(c not in have for c in chosen):
        raise Refusal("channel_not_set_up")
    t = style.messages(L)
    known = ai.secret_values(L)
    picked = []
    defaults = {q["key"]: str(q.get("default") or "") for q in questions}
    defaults["HISTORY"] = row.get("history_default", "none")
    for key, val in answers.items():
        if not val.strip() or val == defaults.get(key):
            continue
        line = f"{key}={val}"
        if ai.mask(line, known) != line:
            line = t("install.prompt.left_out", setting=key)
        picked.append("- " + line)
    lines = [t("install.prompt.first", name=row["name"], id=pid, url=REPO_URL), t("install.prompt.core")]
    if picked or chosen:
        lines += ["", t("install.prompt.chosen")] + picked
        if chosen:
            lines.append("- " + t("install.prompt.channels", channels=", ".join(dict.fromkeys(chosen))))
    req = row.get("requires") or {}
    wanted = [(s.get("store") or pid, s["key"]) for s in req.get("secrets", [])]
    wanted += [(pid, q["key"]) for q in questions if q.get("secret") and (pid, q["key"]) not in wanted]
    if wanted:
        lines += ["", t("install.prompt.secrets")] + [f"- aipb secret set {store} {key}" for store, key in wanted]
    lines += ["", t("install.prompt.ask")]
    return "\n".join(lines)


def update_prompt(L: Layout, row: dict, installed_version: str) -> str:
    t = style.messages(L)
    return t("install.prompt.update", url=REPO_URL, name=row["name"], id=row["id"], new=row["version"],
             old=installed_version)
