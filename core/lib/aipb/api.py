"""The read-only JSON surface: `aipb api <overview|playbooks|playbook|channels|catalog|usage|events>`.

One set of functions for the command line and for the panel (DESIGN.md §26), so both always agree. Every function
takes the install layout and returns plain JSON-ready data. Rules:

- Read only. Nothing here changes a file, a schedule or a setting, and nothing calls the AI or the network.
- No secret value is ever returned: secret settings are reported as {"set": true|false}, other values and texts
  pass through the AI-prompt masker first.
- Keys and codes are stable and machine-friendly (`kind`, `status`); wording for people belongs to the caller.
"""
from __future__ import annotations

from . import ai, catalog, channels, custom, delivery, events, incidents, manager, notify, quiet, usage
from .layout import Layout
from .util import AipbError, read_env, read_json

COMMANDS = ("overview", "playbooks", "playbook", "channels", "catalog", "usage", "events")


def _generated() -> str:
    return events._now().isoformat()


def _mask_value(L: Layout, text) -> str:
    return ai.mask(str(text), ai.secret_values(L))


# --- incidents ----------------------------------------------------------------------------------

def open_incidents(L: Layout, pid: str | None = None) -> list:
    """Incidents that are open right now (announced or waiting for their first delivery), oldest first."""
    out = []
    reg = read_json(L.registry) or {"playbooks": {}}
    for p in sorted(reg["playbooks"]):
        if pid and p != pid:
            continue
        st = read_json(L.pb(p, incidents.STATE_FILE), None)
        for key, inc in sorted(((st or {}).get("incidents") or {}).items()):
            if not isinstance(inc, dict):
                continue
            out.append({"playbook": p, "key": key, "title": _mask_value(L, inc.get("title", "")),
                        "severity": inc.get("severity", ""), "opened_at": inc.get("opened_at"),
                        "announced": bool(inc.get("announced")), "status": inc.get("status", "open"),
                        "detail": _mask_value(L, inc.get("detail", ""))})
    return sorted(out, key=lambda r: r["opened_at"] or 0)


# --- playbooks ----------------------------------------------------------------------------------

def _route(d: dict, pid: str):
    r = d["routes"].get(pid)
    return {"mode": r["mode"], "channels": list(r["channels"]), "kind": r.get("kind", "alert")} if r else None


def playbooks(L: Layout) -> dict:
    reg = read_json(L.registry) or {"playbooks": {}}
    d = delivery.load(L)
    inc = open_incidents(L)
    rows = []
    for row in manager.status():
        pid = row["id"]
        sch = manager.schedule_info(L, pid, reg, count=1)
        rows.append({"id": pid, "name": row["name"], "version": row["version"], "history": row["history"],
                     "paused": row["paused"], "paused_since": row["paused_since"],
                     "custom": row["custom"], "tuned": row["tuned"],
                     "last_run": row["last_run"], "last_rc": row["last_rc"], "summary": row["summary"],
                     "schedule": {"cron": sch["cron"], "source": sch["source"], "default_cron": sch["default_cron"],
                                  "next_run": sch["next_runs"][0] if sch["next_runs"] else None},
                     "open_incidents": sum(1 for i in inc if i["playbook"] == pid),
                     "route": _route(d, pid)})
    return {"generated": _generated(), "playbooks": rows}


def _settings(L: Layout, pid: str, m: dict) -> list:
    cfg = read_env(L.pb(pid, "config.env"))
    have = read_env(L.secret(pid))
    out = []
    for q in m.get("questions", []):
        item = {"key": q["key"], "prompt": q.get("prompt", ""), "required": bool(q.get("required")),
                "secret": bool(q.get("secret"))}
        for k in ("choices", "default"):
            if k in q:
                item[k] = q[k]
        if q.get("secret"):
            item["set"] = bool(have.get(q["key"]))
        else:
            item["value"] = _mask_value(L, cfg.get(q["key"], q.get("default", "")))
        out.append(item)
    out.append({"key": "HISTORY", "secret": False, "required": False, "choices": list(manager.HISTORY_CHOICES),
                "value": cfg.get("HISTORY", "none"), "prompt": ""})
    return out


def playbook(L: Layout, pid: str) -> dict:
    reg = read_json(L.registry) or {"playbooks": {}}
    if pid not in reg["playbooks"]:
        raise AipbError(f"{pid} is not installed.", "See `aipb api playbooks`.")
    row = next(r for r in playbooks(L)["playbooks"] if r["id"] == pid)
    m = read_json(L.pb(pid, "code", "playbook.json")) or {}
    sch = manager.schedule_info(L, pid, reg)
    d = delivery.load(L)
    return {"generated": _generated(), **row,
            "description": m.get("description", ""), "pitch": m.get("pitch", ""),
            "network": m.get("network", []), "ai": m.get("ai"), "autonomy_max": m.get("autonomy_max", 0),
            "data": m.get("data", {}), "delivery_kind": (m.get("delivery") or {}).get("kind"),
            "settings": _settings(L, pid, m), "schedule": sch,
            "route": _route(d, pid), "customization": custom.state(L, pid, show_values=False),
            "incidents": open_incidents(L, pid),
            "incident_history": incidents.history(root=L.root, playbook=pid)[-10:],
            "events": events.query(L, source=pid, limit=20)}


# --- channels -----------------------------------------------------------------------------------

def channels_info(L: Layout) -> dict:
    have = set(notify.configured(L))
    d = delivery.load(L)
    week = events.query(L, since="7d", kind="notification", limit=5000)
    rows = []
    for cid, cls in channels.REGISTRY.items():
        mine = [r for r in week if r.get("channel") == cid]
        row = {"id": cid, "name": cls.name, "configured": cid in have, "network": list(cls.network),
               "guide": f"core/guides/{cls.guide}" if cls.guide else "",
               "used_by": {"routes": sorted(p for p, r in d["routes"].items() if cid in r["channels"]),
                           "bundles": sorted(b for b, v in d["bundles"].items() if cid in v["channels"])},
               "notifications_7d": {"total": len(mine), "ok": sum(1 for r in mine if r.get("result") == "ok"),
                                    "held": sum(1 for r in mine if r.get("result") == "held"),
                                    "failed": sum(1 for r in mine if r.get("result") == "failed")},
               "last_ok": next((r["ts"] for r in mine if r.get("result") == "ok"), None),
               "last_failed": next((r["ts"] for r in mine if r.get("result") == "failed"), None)}
        if cid in have:
            cfg = read_env(L.p("config", f"channel-{cid}.env"))
            sec = read_env(L.secret(f"channel-{cid}"))
            row["settings"] = [{"key": q["key"], "secret": True, "set": bool(sec.get(q["key"]))} if q.get("secret")
                               else {"key": q["key"], "secret": False, "value": _mask_value(L, cfg.get(q["key"], ""))}
                               for q in cls.questions]
        rows.append(row)
    return {"generated": _generated(), "channels": rows,
            "quiet": {k: v for k, v in quiet.settings(L).items()}, "held": notify.held_count(L),
            "bundles": sorted(d["bundles"])}


# --- catalog, usage, events ---------------------------------------------------------------------

def catalog_info(L: Layout | None = None) -> dict:
    """The catalog as it is today (core/catalog.json, or the live manifests of a repository checkout)."""
    return {"schema": 1, "playbooks": catalog.rows()}


def usage_info(L: Layout) -> dict:
    out = usage.read(L)
    return out


def events_info(L: Layout, since=None, until=None, kind=None, source=None, channel=None, severity=None,
               result=None, limit: int = 100, offset: int = 0, rollups: bool = False) -> dict:
    out = {"generated": _generated(), "settings": events.settings(L),
           "events": events.query(L, since, until, kind, source, channel, severity, result, limit, offset),
           "stats_24h": events.stats(L, 24), "bytes": events.usage_bytes(L)}
    if rollups:
        out["rollups"] = events.rollups(L)
    return out


# --- overview -----------------------------------------------------------------------------------

def overview(L: Layout) -> dict:
    """Everything the first screen needs, and `attention`: what to look at first (empty = all is well)."""
    pbs = playbooks(L)["playbooks"]
    inc = open_incidents(L)
    ch = channels_info(L)
    attention = []
    for i in inc:
        attention.append({"kind": "incident", "playbook": i["playbook"], "key": i["key"], "severity": i["severity"],
                          "title": i["title"]})
    for p in pbs:
        sm = p["summary"]
        if p["paused"]:
            continue
        if sm and sm["status"] in ("problem", "warn") and not p["open_incidents"]:
            attention.append({"kind": "summary_" + sm["status"], "playbook": p["id"], "title": sm["line"]})
        if sm and sm["stale"]:
            attention.append({"kind": "summary_stale", "playbook": p["id"], "title": sm["line"]})
        if p["last_rc"] not in (0, None):
            attention.append({"kind": "run_failed", "playbook": p["id"], "rc": p["last_rc"]})
    if not any(c["configured"] for c in ch["channels"]):
        attention.append({"kind": "no_channel"})
    for c in ch["channels"]:
        if c["configured"] and c["notifications_7d"]["failed"] and not c["last_ok"]:
            attention.append({"kind": "channel_failing", "channel": c["id"]})
    try:
        issues = manager.doctor()
    except AipbError as e:
        issues = [e.message]
    attention += [{"kind": "doctor", "title": _mask_value(L, x)} for x in issues]
    cfg = ai._config(L)
    reg = read_json(L.registry) or {}
    return {"generated": _generated(), "core_version": manager.core_version(), "scope": reg.get("scope"),
            "language": read_env(L.core_env).get("LANGUAGE", "auto"),
            "state": "attention" if attention else "ok", "attention": attention,
            "playbooks": {"total": len(pbs), "paused": sum(1 for p in pbs if p["paused"]),
                          "customized": sum(1 for p in pbs if p["custom"])},
            "channels": {"configured": [c["id"] for c in ch["channels"] if c["configured"]], "held": ch["held"]},
            "incidents_open": inc,
            "last_24h": events.stats(L, 24),
            "ai": {"enabled": ai.enabled(cfg), "today": ai.budget_status(L, cfg)},
            "events": {"bytes": events.usage_bytes(L), "settings": events.settings(L)}}


def run(L: Layout, what: str, pid: str | None = None, **filters):
    """Dispatch for the CLI. `filters` are the events options."""
    if what == "overview":
        return overview(L)
    if what == "playbooks":
        return playbooks(L)
    if what == "playbook":
        if not pid:
            raise AipbError("Give a playbook id.", "Example: aipb api playbook uptime")
        return playbook(L, pid)
    if what == "channels":
        return channels_info(L)
    if what == "catalog":
        return catalog_info(L)
    if what == "usage":
        return usage_info(L)
    if what == "events":
        return events_info(L, **filters)
    raise AipbError(f"Unknown api command {what!r}.", f"Use one of: {', '.join(COMMANDS)}.")
