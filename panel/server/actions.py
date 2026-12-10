"""Named write actions of the panel (DESIGN.md 26.8). This is the only place the panel changes anything.

Every write is one entry of `ACTIONS`: a fixed name, fixed parameters, and a function from the `aipb` library (the one
the CLI uses, so locks and validation are shared). There is no shell, no generic "run command", and no parameter that is a
path or a command line. Anything else is refused before it runs. A request goes through these steps:

  1. the name must be registered, the parameters must be exactly the declared ones with the declared types
  2. critical actions (`secret.set`, `channel.remove`, `install.form`) need the password again (DESIGN.md 26.4)
  3. the action runs between a journal `intent` and `done` record (`journal/core-panel.jsonl`, undo skips them)
  4. the audit record gets one line: session, IP, action, target, a masked before/after of non-secret values

Refusals are audited too (without values). Secrets are written, never returned, never audited, never journaled."""
from __future__ import annotations

import re
import threading

from . import audit as auditmod
from . import auth as authmod

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,59}$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
TEST_COOLDOWN = 10.0   # seconds between two test messages on one channel
VALUE_MAX = 500
SECRET_MAX = 2000
TOKEN_RE = re.compile(r"^[0-9a-f]{20}$")
JOURNAL = "core-panel"


class ActionError(Exception):
    """A refusal that the browser gets as `{"error": code, ...extra}` with this HTTP status."""
    def __init__(self, status: int, code: str, extra=None):
        super().__init__(code)
        self.status, self.code, self.extra = status, code, extra or {}


# --- parameter checks (each returns the cleaned value or raises ActionError 400) ---------------------------

def _bad(code="bad_params", **extra):
    return ActionError(400, code, extra)


def p_id(v):
    if not isinstance(v, str) or not ID_RE.match(v):
        raise _bad()
    return v


def p_cron(v):
    if not isinstance(v, str) or not v.strip() or len(v) > 100 or "\n" in v:
        raise _bad()
    return v.strip()


def p_bool(v):
    if not isinstance(v, bool):
        raise _bad()
    return v


def p_choice(*options):
    def check(v):
        if v not in options:
            raise _bad()
        return v
    return check


def p_ids(v):
    if not isinstance(v, list) or len(v) > 10:
        raise _bad()
    return [p_id(x) for x in v]


def p_key(v):
    if not isinstance(v, str) or not KEY_RE.match(v):
        raise _bad()
    return v


def p_secret_value(v):
    if not isinstance(v, str) or not v or len(v) > SECRET_MAX or any(c in v for c in "\n\r\x00"):
        raise _bad("bad_secret")
    return v


def p_settings(v):
    if not isinstance(v, dict) or not v or len(v) > 40:
        raise _bad()
    out = {}
    for k, val in v.items():
        if not isinstance(k, str) or not KEY_RE.match(k) or not isinstance(val, str):
            raise _bad()
        out[k] = val
    return out


def p_answers(v):
    """Answers of an install form: like p_settings, but nothing chosen is fine. Values are checked per question later."""
    if not isinstance(v, dict) or len(v) > 40:
        raise _bad()
    for k, val in v.items():
        if not isinstance(k, str) or not KEY_RE.match(k) or not isinstance(val, str) or len(val) > SECRET_MAX:
            raise _bad()
    return dict(v)


def p_token(v):
    if not isinstance(v, str) or not TOKEN_RE.match(v):
        raise _bad()
    return v


# --- context handed to each action -------------------------------------------------------------------------

class Run:
    def __init__(self, panel, params: dict):
        self.panel, self.L, self.params = panel, panel.L, params
        self.mask = panel.masker()
        self.target = ""
        self.changes: list = []     # (what, before, after) of non-secret values
        self.journal: dict = {}     # small non-secret facts for the journal line

    def installed(self, pid: str) -> dict:
        from aipb.util import read_json
        reg = read_json(self.L.registry) or {"playbooks": {}}
        if pid not in reg["playbooks"]:
            raise ActionError(404, "not_found")
        return reg["playbooks"][pid]


def _forget(panel) -> None:
    """Drop the short read cache so the next page load shows the change."""
    with panel._cache_lock:
        panel._cache.clear()


# --- the actions ---------------------------------------------------------------------------------------------

def a_pause(r: Run, paused: bool):
    pid = r.params["id"]
    r.target = pid
    info = r.installed(pid)
    was = bool(info.get("paused"))
    from aipb import manager
    msg = manager.set_paused(pid, paused)
    r.changes.append(("paused", "yes" if was else "no", "yes" if paused else "no"))
    return {"message": msg, "paused": paused,
            "undo": {"action": "playbook.resume" if paused else "playbook.pause", "params": {"id": pid}} if was != paused else None}


def a_playbook_pause(r: Run):
    return a_pause(r, True)


def a_playbook_resume(r: Run):
    return a_pause(r, False)


def a_schedule_set(r: Run):
    from aipb import manager
    pid, cron, reset = r.params["id"], r.params.get("cron"), r.params.get("reset", False)
    r.target = pid
    r.installed(pid)
    if bool(cron) == bool(reset):
        raise _bad()  # exactly one of: a new cron, or reset to the playbook's own
    before = manager.schedule_info(r.L, pid)
    if not before["default_cron"]:
        raise ActionError(400, "no_schedule")
    msg, warnings = manager.schedule_set(pid, cron, reset=bool(reset))
    after = manager.schedule_info(r.L, pid)
    r.changes.append(("cron", before["cron"], after["cron"]))
    r.journal = {"cron_set": bool(cron)}
    undo = None
    if before["cron"] != after["cron"]:
        undo = ({"action": "schedule.set", "params": {"id": pid, "cron": before["cron"]}} if before["source"] == "override"
                else {"action": "schedule.set", "params": {"id": pid, "reset": True}})
    return {"message": msg, "warnings": warnings, "schedule": after, "undo": undo}


def a_route_set(r: Run):
    from aipb import delivery
    pid, mode = r.params["id"], r.params["mode"]
    channels, kind = r.params.get("channels", []), r.params.get("kind")
    r.target = pid
    r.installed(pid)
    old = delivery.load(r.L)["routes"].get(pid)
    warnings = delivery.route_set(pid, mode, channels, kind)
    new = delivery.load(r.L)["routes"].get(pid)
    fmt = lambda x: "none" if not x else f"{x['mode']}: {', '.join(x['channels']) or '-'}"  # noqa: E731
    r.changes.append(("route", fmt(old), fmt(new)))
    undo = {"action": "route.set", "params": {"id": pid, "mode": old["mode"], "channels": list(old["channels"]),
                                              "kind": old.get("kind", "alert")}} if old else None
    return {"message": "route_saved", "warnings": warnings, "route": new, "undo": undo}


def a_channel_test(r: Run):
    from aipb import channels, notify
    from aipb.util import AipbError
    cid = r.params["id"]
    r.target = cid
    try:
        channels.get(cid)
    except AipbError:
        raise ActionError(404, "not_found")
    if cid not in notify.configured(r.L):
        raise ActionError(409, "channel_not_set_up")
    now = r.panel.clock()
    with r.panel.test_lock:
        last = r.panel.test_times.get(cid, 0.0)
        if now - last < TEST_COOLDOWN:
            raise ActionError(429, "wait", {"retry_after": int(TEST_COOLDOWN - (now - last)) + 1})
        r.panel.test_times[cid] = now
    try:
        notify.test(cid)
    except AipbError as e:
        raise ActionError(502, "channel_failed", {"detail": e.message})
    return {"message": "test_sent", "channel": cid}


def a_settings_set(r: Run):
    from aipb import manager
    from aipb.util import read_env, read_json
    pid, values = r.params["id"], r.params["values"]
    r.target = pid
    r.installed(pid)
    m = read_json(r.L.pb(pid, "code", "playbook.json")) or {}
    known = {q["key"]: q for q in m.get("questions", []) if not q.get("secret")}
    errors = {}
    for key, val in values.items():
        q = known.get(key)
        if q is None:
            errors[key] = "unknown_setting"        # a secret, HISTORY or something that is not a question
        elif len(val) > VALUE_MAX or any(c in val for c in "\n\r\x00"):
            errors[key] = "bad_value"
        elif "***" in val:
            errors[key] = "masked_value"           # the masked display value was sent back
        elif q.get("choices") and val not in q["choices"]:
            errors[key] = "bad_value"
        elif q.get("required") and not val.strip():
            errors[key] = "required"
        elif key == "AUTONOMY" and (val not in ("0", "1", "2") or int(val) > int(m.get("autonomy_max", 0))):
            errors[key] = "bad_value"
    if errors:
        raise ActionError(400, "invalid_settings", {"fields": errors})
    cur = read_env(r.L.pb(pid, "config.env"))
    notes = manager.reconfigure(pid, values)
    for key, val in values.items():
        if str(cur.get(key, "")) != val:
            r.changes.append((key, cur.get(key, ""), val))
    r.journal = {"keys": sorted(values)}
    undo = {"action": "settings.set", "params": {"id": pid, "values": {k: str(cur.get(k, "")) for k in values}}}
    return {"message": "settings_saved", "notes": notes, "changed": [c[0] for c in r.changes], "undo": undo}


def a_secret_set(r: Run):
    """Write-only: the value goes to the file and nowhere else; the answer says only that it is set."""
    from aipb import channels, manager, notify
    from aipb.util import AipbError, read_json
    scope, sid, key, value = r.params["scope"], r.params["id"], r.params["key"], r.params["value"]
    r.target = f"{scope}:{sid}"
    if scope == "playbook":
        r.installed(sid)
        m = read_json(r.L.pb(sid, "code", "playbook.json")) or {}
        if key not in {q["key"] for q in m.get("questions", []) if q.get("secret")}:
            raise ActionError(400, "unknown_setting")
        try:
            manager.secret_store(r.L, sid, key, value)
        except AipbError as e:
            raise ActionError(400, "refused", {"detail": e.message.replace(value, "***")})
    else:
        try:
            cls = channels.get(sid)
        except AipbError:
            raise ActionError(404, "not_found")
        if key not in {q["key"] for q in cls.questions if q.get("secret")}:
            raise ActionError(400, "unknown_setting")
        if sid not in notify.configured(r.L):
            raise ActionError(409, "channel_not_set_up")
        try:
            notify.add(sid, {key: value})
        except AipbError as e:
            raise ActionError(400, "refused", {"detail": e.message.replace(value, "***")})
    r.changes.append((f"secret {key}", "", "(written; the value is not recorded)"))
    r.journal = {"key": key}
    return {"message": "secret_saved", "set": True}


def a_channel_remove(r: Run):
    from aipb import channels, delivery, notify
    from aipb.util import AipbError
    cid, detach = r.params["id"], r.params.get("detach", False)
    r.target = cid
    try:
        channels.get(cid)
    except AipbError:
        raise ActionError(404, "not_found")
    if cid not in notify.configured(r.L):
        raise ActionError(409, "channel_not_set_up")
    users = delivery.users_of_channel(r.L, cid)
    if users and not detach:
        raise ActionError(409, "channel_in_use", {"users": users})
    msg = notify.remove(cid, detach)
    r.changes.append(("channel", "set up", "removed"))
    if users:
        r.changes.append(("detached from", ", ".join(users), "-"))
    return {"message": "channel_removed", "detail": msg, "users": users}


def a_install_form(r: Run):
    """DESIGN.md 26.9, layer A: install a catalog playbook from its form. Critical: it adds code that runs on a
    schedule. The playbook's files come from `aipb.catalog.source_dir(id)` only, and `preview` must match what the
    dry run showed for the same answers."""
    from aipb import installplan
    pid = r.params["id"]
    r.target = pid
    try:
        done = installplan.install(r.L, pid, r.params["answers"], r.params["channels"], r.params["preview"])
    except installplan.Refusal as e:
        raise ActionError(404 if e.code == "not_found" else 409 if e.code in ("already_installed", "preview_stale")
                          else 400, e.code, e.extra)
    shown = done["plan"]
    r.changes.append(("playbook", "not installed", f"installed {shown['version']}"))
    r.changes.append(("cron", "", shown["cron"] or "-"))
    if done["channels"]:
        r.changes.append(("route", "none", "on: " + ", ".join(done["channels"])))
    r.journal = {"keys": sorted(r.params["answers"]), "version": shown["version"]}
    return {"message": "installed", "id": pid, "warnings": done["warnings"], "channels": done["channels"]}


class Action:
    def __init__(self, name, fn, params, optional=(), critical=False):
        self.name, self.fn, self.params, self.optional, self.critical = name, fn, params, set(optional), critical


ACTIONS = {a.name: a for a in (
    Action("playbook.pause", a_playbook_pause, {"id": p_id}),
    Action("playbook.resume", a_playbook_resume, {"id": p_id}),
    Action("schedule.set", a_schedule_set, {"id": p_id, "cron": p_cron, "reset": p_bool}, optional=("cron", "reset")),
    Action("route.set", a_route_set, {"id": p_id, "mode": p_choice("on", "ask", "off"), "channels": p_ids,
                                      "kind": p_choice("alert", "report")}, optional=("channels", "kind")),
    Action("channel.test", a_channel_test, {"id": p_id}),
    Action("settings.set", a_settings_set, {"id": p_id, "values": p_settings}),
    Action("secret.set", a_secret_set, {"scope": p_choice("playbook", "channel"), "id": p_id, "key": p_key,
                                        "value": p_secret_value}, critical=True),
    Action("channel.remove", a_channel_remove, {"id": p_id, "detach": p_bool}, optional=("detach",), critical=True),
    Action("install.form", a_install_form, {"id": p_id, "answers": p_answers, "channels": p_ids,
                                            "preview": p_token}, critical=True),
)}


# --- the pipeline ------------------------------------------------------------------------------------------

def _ready(panel) -> None:
    if not getattr(panel, "_audit_ready", False):
        auditmod.ensure(panel.db)
        panel.test_lock = threading.Lock()
        panel.test_times = {}
        panel._audit_ready = True


def _journal(panel):
    from aipb.journal import Journal
    return Journal(panel.L.journal(JOURNAL), panel.L.root)


def execute(panel, session: dict, ip: str, name: str, body) -> dict:
    """Run one action for a signed-in session. Returns the answer dict or raises ActionError."""
    _ready(panel)
    sid = session["id_hash"]
    now = panel.clock()

    def refuse(err: ActionError, target: str = "", critical: bool = False):
        auditmod.record(panel.db, now, sid, ip, name if NAME_RE.match(name) else "?", target, False, critical, err.code)
        raise err

    spec = ACTIONS.get(name)
    if spec is None:
        refuse(ActionError(404, "unknown_action"))
    if not isinstance(body, dict) or set(body) - {"params", "password"}:
        refuse(ActionError(400, "bad_params"), critical=spec.critical)
    raw = body.get("params", {})
    if not isinstance(raw, dict) or set(raw) - set(spec.params) or (set(spec.params) - spec.optional) - set(raw):
        refuse(ActionError(400, "bad_params"), critical=spec.critical)
    try:
        params = {k: spec.params[k](v) for k, v in raw.items()}
    except ActionError as e:
        refuse(e, critical=spec.critical)
    target = str(params.get("id", ""))

    if spec.critical:  # DESIGN.md 26.4: the password again, with the same back-off as sign-in
        a = panel.auth
        keys = (f"ip:{ip}", "account")
        wait = a.wait_seconds(*keys)
        if wait:
            refuse(ActionError(429, "wait", {"retry_after": wait}), target, True)
        pw = body.get("password")
        if not isinstance(pw, str) or not pw or len(pw) > 1024 or not a.verify_password(pw):
            a.failed(*keys)
            refuse(ActionError(403, "reauth_required"), target, True)
        a.succeeded(*keys)

    run = Run(panel, params)
    from aipb.util import AipbError
    J = _journal(panel)
    try:
        with J.action(name, target=target, session=sid[:16], ip=ip):
            try:
                result = spec.fn(run)
            except AipbError as e:
                raise ActionError(400, "refused", {"detail": e.message, "hint": e.hint})
    except ActionError as e:
        refuse(e, run.target or target, spec.critical)
    except Exception as e:  # noqa: BLE001
        auditmod.record(panel.db, now, sid, ip, name, run.target or target, False, spec.critical, "error")
        raise e
    _forget(panel)
    auditmod.record(panel.db, now, sid, ip, name, run.target or target, True, spec.critical, "ok",
                    auditmod.changes(run.changes, run.mask))
    return {"ok": True, "action": name, **result}


# --- HTTP handlers (registered in app.py; they take the server's Ctx) -----------------------------------------

def _http_error():
    from .app import HttpError
    return HttpError


def h_action(c):
    HttpError = _http_error()
    try:
        return execute(c.panel, c.session, c.ip, c.params["name"], c.body)
    except ActionError as e:
        headers = {"Retry-After": str(e.extra["retry_after"])} if "retry_after" in e.extra else None
        raise HttpError(e.status, e.code, headers, e.extra)


def h_preview(c):
    """What a cron expression means: the next five runs and advice (never a blocker). Read-only."""
    from aipb import manager, schedule
    from aipb.util import AipbError
    HttpError = _http_error()
    pid, cron = c.q("id", ""), c.q("cron", "")
    if not ID_RE.match(pid) or not cron or len(cron) > 100:
        raise HttpError(400, "bad_request")
    try:
        info = c.panel.cached("preview:" + pid, lambda: manager.schedule_info(c.panel.L, pid))
    except AipbError:
        raise HttpError(404, "not_found")
    try:
        spec = schedule.parse_cron(cron)["spec"]
        runs = [d.astimezone().isoformat(timespec="minutes") for d in schedule.next_runs(spec, 5)]
        if not runs:
            raise AipbError("That schedule never fires (for example 31 February).")
        notes = manager.schedule_notes(c.panel.L, pid, spec)
    except AipbError as e:
        return {"valid": False, "message": e.message, "hint": e.hint}
    return {"valid": True, "cron": spec, "next_runs": runs, "notes": notes, "timezone": info["timezone"],
            "unchanged": spec == info["cron"]}


def h_audit(c):
    HttpError = _http_error()
    _ready(c.panel)
    try:
        limit = max(1, min(int(c.q("limit", "25")), 100))
        offset = max(0, min(int(c.q("offset", "0")), 100000))
    except ValueError:
        raise HttpError(400, "bad_request")
    return auditmod.recent(c.panel.db, limit, offset, c.session["id_hash"])


ROUTES = [
    ("action", "POST", r"/api/actions/(?P<name>[A-Za-z0-9._-]{1,40})", h_action, "session"),
    ("schedule.preview", "GET", r"/api/schedule/preview", h_preview, "session"),
    ("audit", "GET", r"/api/audit", h_audit, "session"),
]
from . import install as _install  # noqa: E402  (stage 5: install pages; read-only, the install is `install.form`)
ROUTES.extend(_install.ROUTES)
