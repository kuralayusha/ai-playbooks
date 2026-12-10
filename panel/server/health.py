"""Server health for the panel: thresholds, states and the JSON the Server health page draws (DESIGN.md 26.1).

The panel shows, it does not alert: thresholds are read from the server-watch settings when that playbook is
installed (the same numbers that playbook alerts on), else defaults, and the page says which. Nothing here sends
a message or changes a setting."""
from __future__ import annotations

RANGES = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
MAX_POINTS = 360
SERIES = ("cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx")
DEFAULTS = {"DISK_WARN": 85.0, "DISK_CRIT": 95.0, "MEM_WARN": 10.0, "LOAD_WARN": 2.0}


def server_watch_settings(L) -> dict:
    """The raw settings of the installed server-watch playbook; {} when it is not installed."""
    if L is None:
        return {}
    try:
        from aipb.util import read_env, read_json
        reg = read_json(L.registry) or {"playbooks": {}}
        if "server-watch" not in reg.get("playbooks", {}):
            return {}
        return read_env(L.pb("server-watch", "config.env"))
    except Exception:  # noqa: BLE001
        return {}


def _num(raw, default: float, lo: float, hi: float) -> float:
    try:
        v = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return v if lo <= v <= hi else default


def thresholds(L) -> dict:
    """{disk_warn, disk_crit, mem_avail_warn, load_factor, source: 'server-watch'|'default', monitored, paused}."""
    cfg = server_watch_settings(L)
    monitored = bool(cfg) or _installed(L)
    src = cfg if monitored else {}
    warn = _num(src.get("DISK_WARN"), DEFAULTS["DISK_WARN"], 50, 99)
    crit = _num(src.get("DISK_CRIT"), DEFAULTS["DISK_CRIT"], 51, 100)
    if crit <= warn:
        warn, crit = DEFAULTS["DISK_WARN"], DEFAULTS["DISK_CRIT"]
    return {"disk_warn": warn, "disk_crit": crit,
            "mem_avail_warn": _num(src.get("MEM_WARN"), DEFAULTS["MEM_WARN"], 1, 90),
            "load_factor": _num(src.get("LOAD_WARN"), DEFAULTS["LOAD_WARN"], 0.1, 100),
            "source": "server-watch" if monitored else "default", "monitored": monitored, "paused": _paused(L)}


def _installed(L) -> bool:
    if L is None:
        return False
    try:
        from aipb.util import read_json
        return "server-watch" in ((read_json(L.registry) or {}).get("playbooks") or {})
    except Exception:  # noqa: BLE001
        return False


def _paused(L) -> bool:
    if L is None:
        return False
    try:
        from aipb.util import read_json
        return bool(((read_json(L.registry) or {}).get("playbooks") or {}).get("server-watch", {}).get("paused"))
    except Exception:  # noqa: BLE001
        return False


def limits(th: dict, cores: int) -> dict:
    """Numbers the charts draw as reference lines, in the unit of each chart."""
    return {"disk": {"warn": th["disk_warn"], "crit": th["disk_crit"]},
            "mem": {"warn": round(100 - th["mem_avail_warn"], 1)},
            "load": {"warn": round(th["load_factor"] * max(1, cores), 2)}}


def evaluate(s: dict, th: dict) -> dict:
    """State per metric: ok | warn | problem. A metric without a reading is left out."""
    out = {}
    if s.get("disk") is not None:
        out["disk"] = "problem" if s["disk"] >= th["disk_crit"] else "warn" if s["disk"] >= th["disk_warn"] else "ok"
    if s.get("mem") is not None:
        out["mem"] = "warn" if s["mem"] > 100 - th["mem_avail_warn"] else "ok"
    if s.get("load5") is not None:
        out["load"] = "warn" if s["load5"] >= th["load_factor"] * max(1, s.get("cores") or 1) else "ok"
    return out


def _thin(rows: list, limit: int) -> list:
    """At most `limit` points: neighbours are averaged (a missing value stays missing when the whole group lacks it)."""
    if len(rows) <= limit:
        return rows
    k = -(-len(rows) // limit)
    out = []
    for i in range(0, len(rows), k):
        g = rows[i:i + k]
        point = {"ts": g[len(g) // 2]["ts"]}
        for f in SERIES:
            xs = [r[f] for r in g if r.get(f) is not None]
            point[f] = round(sum(xs) / len(xs), 2) if xs else None
        out.append(point)
    return out


def _stats(rows: list) -> dict:
    out = {}
    for f in SERIES:
        pts = [(r[f], r["ts"]) for r in rows if r.get(f) is not None]
        if pts:
            mx = max(pts, key=lambda p: p[0])
            out[f] = {"max": mx[0], "max_ts": mx[1], "min": min(p[0] for p in pts), "avg": round(sum(p[0] for p in pts) / len(pts), 2)}
    return out


def payload(panel, rng: str) -> dict:
    sam = panel.sampler
    cur = sam.latest or sam.sample()
    th = thresholds(panel.L)
    rows = sam.history(RANGES[rng])
    thin = _thin(rows, MAX_POINTS)
    return {"generated": int(panel.clock()), "range": rng, "interval": sam.interval(),
            "streams": panel.hub.count() if getattr(panel, "hub", None) else 0,
            "current": {k: cur.get(k) for k in ("ts", "cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx", "uptime",
                                                 "mem_total", "mem_available", "swap_total", "disk_total", "cores")},
            "states": evaluate(cur, th), "thresholds": th, "limits": limits(th, cur.get("cores") or 1),
            "services": [{"unit": u, "state": st} for u, st in sorted(cur.get("services", {}).items())],
            "services_allowed": len(sam.allowed_units()) if hasattr(sam, "allowed_units") else 0,
            "series": {"ts": [r["ts"] for r in thin], **{f: [r.get(f) for r in thin] for f in SERIES}},
            "points": len(rows), "stats": _stats(rows), "first_ts": rows[0]["ts"] if rows else None}


def h_health(c):
    from .app import HttpError
    rng = c.q("range", "1h")
    if rng not in RANGES:
        raise HttpError(400, "bad_request")
    return payload(c.panel, rng)


from . import schedcal as _schedcal  # noqa: E402
from . import usagepage as _usagepage  # noqa: E402

# name -> (method, pattern, handler, access); app.py adds these to its route table (stage 4)
ROUTES = [
    ("health", "GET", r"/api/health", h_health, "session"),
    ("usage", "GET", r"/api/usage", _usagepage.h_usage, "session"),
    ("schedule", "GET", r"/api/schedule", _schedcal.h_schedule, "session"),
]
