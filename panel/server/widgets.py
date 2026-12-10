"""Data for a playbook's declarative `panel` block (DESIGN.md 26.7, PANEL.md).

The browser never says what to read. It asks for a playbook id; this module reads the installed manifest, resolves
each widget's data source on the server and returns ready values. Rules:

- Sources stay inside the playbook's own folder (safefs: no `..`, no symlinks, size caps) or go through the core API.
  Another playbook only with `reads`; the diary timeline only for the diary or with `reads: ["diary"]`.
- Fields that look secret by name are dropped, secret settings are never read, addresses lose passwords and query
  values, and (as for every answer) the app masks known secret values on the way out.
- For a playbook that reads mail, bodies and other long mail text are dropped unless the user opted in (LOG_BODIES_*).
- Tolerant: an unknown widget type becomes an "unsupported" box, a broken one an "invalid" box, an unknown block
  version means no block (the generic page). Strictness lives in `aipb panel check`.

It also registers the one write a block can ask for, `action.run`, in the named-action pipeline of actions.py."""
from __future__ import annotations

import datetime
import fnmatch
import json
import re
import threading

from . import actions, safefs

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
ACTION_ID = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
PATH_RE = re.compile(r"^\$(\.[A-Za-z_][A-Za-z0-9_-]*|\[[0-9]{1,6}\]|\[\*\])*$")
STEP_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)|\[([0-9]+)\]|\[(\*)\]")
HISTORY_RE = re.compile(r"^data/([A-Za-z0-9_.*-]{1,60}\.jsonl)$")
URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s\"'<>]+")
WINDOWS = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
STATUSES = ("ok", "warn", "problem", "paused", "unknown")
MAIL_FIELDS = {"body", "text", "content", "snippet", "html", "message", "output", "detail", "attachments", "problems_text"}

STATE_MAX = 1024 * 1024         # state.json / incidents.json bigger than this is not shown
HISTORY_MAX = 4 * 1024 * 1024   # all history files of one widget together (newest first)
HISTORY_ROWS = 5000
ROWS_MAX = 500
STRING_MAX = 500
SERIES_MAX = 9
BUCKETS = 120
RUN_WAIT = 10.0                 # `action.run` answers "still running" after this
RUN_COOLDOWN = 10.0


# --- cleaning --------------------------------------------------------------------------------------

def _scrub_url(m) -> str:
    url = m.group(0)
    head, sep, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" in authority:
        rest = "***@" + authority.rsplit("@", 1)[1] + rest[len(authority):]
    rest, hsep, frag = rest.partition("#")
    base, qsep, query = rest.partition("?")
    if qsep:
        query = "&".join((p.split("=", 1)[0] + "=…") if "=" in p else "…" for p in query.split("&") if p)
    return head + sep + base + qsep + query + (hsep + "…" if frag else "")


def text(v) -> str:
    """A value from a file as short display text: no passwords or query values in addresses."""
    s = URL_RE.sub(_scrub_url, str(v))
    return s if len(s) <= STRING_MAX else s[:STRING_MAX - 1] + "…"


def clean(v, drop=frozenset(), depth: int = 0):
    from aipb.panelcheck import looks_secret
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v if v == v and abs(v) != float("inf") else None
    if isinstance(v, str):
        return text(v)
    if depth >= 3:
        return "…"
    if isinstance(v, dict):
        return {text(k): clean(x, drop, depth + 1) for k, x in list(v.items())[:100]
                if not looks_secret(str(k)) and str(k).lower() not in drop}
    if isinstance(v, list):
        return [clean(x, drop, depth + 1) for x in v[:100]]
    return text(v)


def _scalar(v):
    """One cell: lists and objects are shown as compact text."""
    if isinstance(v, list):
        return text(", ".join(str(_scalar(x)) for x in v))
    if isinstance(v, dict):
        return text(", ".join(f"{k}: {_scalar(x)}" for k, x in v.items()))
    return v


def when(v):
    """Seconds since the epoch for an ISO time, a date or a number; None when it is neither."""
    if isinstance(v, bool) or v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v) if 0 < v < 4e9 else None
    try:
        d = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.timestamp()


def number(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


# --- the playbook being looked at -------------------------------------------------------------------

class Source:
    """Everything needed to resolve the sources of one playbook's block or extension."""

    def __init__(self, L, pid: str, now: float | None = None):
        from aipb.util import read_json
        self.L, self.pid = L, pid
        self.now = now if now is not None else datetime.datetime.now(datetime.timezone.utc).timestamp()
        self.registry = (read_json(L.registry) or {}).get("playbooks", {})
        self.manifest = self.manifest_of(pid)
        qs = self.manifest.get("questions")
        self.questions = [q for q in qs if isinstance(q, dict) and isinstance(q.get("key"), str)] if isinstance(qs, list) else []

    def manifest_of(self, pid: str) -> dict:
        raw, _ = safefs.read(self.L.pb(pid), "code/playbook.json", STATE_MAX)
        try:
            m = json.loads(raw.decode("utf-8")) if raw is not None else {}
        except (ValueError, UnicodeDecodeError, RecursionError):
            m = {}
        return m if isinstance(m, dict) else {}

    def drop_for(self, pid: str) -> frozenset:
        from aipb import events
        from aipb.util import read_env
        return frozenset() if events.content_ok(read_env(self.L.core_env), pid, self.L) else frozenset(MAIL_FIELDS)

    def settings(self) -> dict:
        from aipb.util import read_env
        raw, _ = safefs.read(self.L.pb(self.pid), "config.env", STATE_MAX)
        return read_env(self.L.pb(self.pid, "config.env")) if raw is not None else {}

    def other(self, pid) -> str:
        pid = pid or self.pid
        if pid != self.pid and pid not in self.registry:
            return ""
        return pid

    def json_file(self, pid: str, name: str):
        raw, big = safefs.read(self.L.pb(pid), name, STATE_MAX)
        if big:
            raise TooLarge()
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return None

    # --- one function per source kind; each returns (kind, data) -------------------------------------
    def resolve(self, src: dict):
        if "summary" in src:
            return "object", self.summary(self.other(src["summary"].get("playbook")))
        if "state" in src:
            return self.state(src["state"], src.get("path", "$"))
        if "history" in src:
            return "rows", self.history(src)
        if "incidents" in src:
            return "rows", self.incidents(src["incidents"])
        if "events" in src:
            return "rows", self.events(src["events"])
        if "timeline" in src:
            return "rows", self.timeline(src["timeline"])
        if "config" in src:
            return "object", self.config(src["config"])
        raise ValueError("unknown source")

    def summary(self, pid: str):
        from aipb import summary
        if not pid or safefs.read(self.L.pb(pid), summary.FILE, STATE_MAX)[0] is None:
            return None
        s = summary.read(self.L.pb(pid))
        return clean(s) if s else None

    def state(self, name: str, path: str):
        if name not in ("state.json", "incidents.json") or not PATH_RE.match(path) or len(path) > 200:
            raise ValueError("bad state source")
        data = self.json_file(self.pid, name)
        if data is None:
            return "rows" if path.endswith("[*]") else "object", None
        nodes = [(None, data)]                                  # (row key, value)
        for key, idx, star in STEP_RE.findall(path[1:]):
            nxt = []
            for rk, v in nodes:
                if star:
                    if isinstance(v, dict):
                        nxt += [(k, x) for k, x in v.items()]
                    elif isinstance(v, list):
                        nxt += [(None, x) for x in v]
                elif key and isinstance(v, dict) and key in v:
                    nxt.append((rk, v[key]))
                elif idx and isinstance(v, list) and int(idx) < len(v):
                    nxt.append((rk, v[int(idx)]))
            nodes = nxt[:ROWS_MAX * 4]
        drop = self.drop_for(self.pid)
        if "[*]" not in path:
            v = clean(nodes[0][1], drop) if nodes else None
            if isinstance(v, list):
                return "rows", [x if isinstance(x, dict) else {"value": x} for x in v][:ROWS_MAX]
            return "object", v
        rows = []
        for rk, v in nodes[:ROWS_MAX]:
            v = clean(v, drop)
            row = dict(v) if isinstance(v, dict) else {"value": v}
            if rk is not None:
                row["_key"] = text(rk)
            rows.append(row)
        return "rows", rows

    def history(self, src: dict) -> list:
        m = HISTORY_RE.match(str(src.get("history", "")))
        if not m or ".." in m.group(1):
            raise ValueError("bad history source")
        base = self.L.pb(self.pid)
        names = sorted((n for n in safefs.listdir(base, ("data",)) if fnmatch.fnmatchcase(n, m.group(1)) and not n.startswith(".")),
                       reverse=True)
        limit = min(int(src.get("limit") or HISTORY_ROWS), HISTORY_ROWS)
        x = src.get("x") or "at"
        since = self.now - WINDOWS[src["window"]] if src.get("window") in WINDOWS else None
        drop = self.drop_for(self.pid)
        out, left = [], HISTORY_MAX
        for name in names[:400]:
            if left <= 0 or len(out) >= limit:
                break
            raw, cut = safefs.read(base, "data/" + name, left, tail=True)
            if raw is None:
                continue
            left -= len(raw)
            lines = raw.decode("utf-8", "replace").split("\n")
            if cut:
                lines = lines[1:]                               # the first line is a torn one
            old = False
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict):
                    continue
                t = when(row.get(x))
                if since is not None and (t is None or t < since):
                    old = True
                    continue
                out.append(clean(row, drop))
                if len(out) >= limit:
                    break
            if old and since is not None:
                break                                           # older files only hold older rows
        out.reverse()                                           # oldest first
        return out

    def incidents(self, q: dict) -> list:
        from aipb import incidents
        pid = self.other(q.get("playbook"))
        if not pid:
            return []
        state, drop = q.get("state", "open"), self.drop_for(pid)
        rows = []
        if state in ("open", "all"):
            st = self.json_file(pid, incidents.STATE_FILE)
            found = st.get("incidents") if isinstance(st, dict) else None
            for inc in (found or {}).values() if isinstance(found, dict) else []:
                if isinstance(inc, dict):
                    rows.append({"title": inc.get("title", ""), "severity": inc.get("severity", ""), "state": "open",
                                 "opened_at": inc.get("opened_at"), "detail": inc.get("detail", "")})
        if state in ("resolved", "all"):
            for r in incidents.history(root=self.L.root, playbook=pid)[-200:]:
                opened, closed = number(r.get("opened_at")), number(r.get("resolved_at"))
                rows.append({"title": r.get("title", ""), "severity": r.get("severity", ""), "state": "resolved",
                             "opened_at": r.get("opened_at"), "resolved_at": r.get("resolved_at"), "detail": r.get("detail", ""),
                             "duration_s": round(closed - opened) if opened is not None and closed is not None else None})
        rows.sort(key=lambda r: when(r.get("resolved_at") or r.get("opened_at")) or 0, reverse=True)
        return [clean(r, drop) for r in rows[:int(q.get("limit") or 100)]]

    def events(self, q: dict) -> list:
        from aipb import events
        pid = self.other(q.get("source"))
        if not pid:
            return []
        kinds = {"text" if k == "log" else k for k in q.get("kind") or []}
        levels = set(q.get("level") or [])
        limit = min(int(q.get("limit") or 20), 50)
        out = []
        for e in events.query(self.L, source=pid, limit=1000):
            if (kinds and e.get("kind") not in kinds) or (levels and e.get("severity") not in levels):
                continue
            title = e.get("title") or e.get("summary") or e.get("reason") or ""
            if e.get("kind") == "text":
                title = str(e.get("text", "")).split("\n")[0]
            out.append(clean({"at": e.get("ts"), "kind": e.get("kind"), "level": e.get("severity", ""), "title": title,
                              "result": e.get("result") or e.get("status") or e.get("action") or "", "channel": e.get("channel", "")}))
            if len(out) >= limit:
                break
        return out

    def timeline(self, q: dict) -> list:
        from aipb import timeline
        rows = [r for r in timeline.active(self.L) if not q.get("category") or r.get("category") == q["category"]]
        rows.sort(key=lambda r: (str(r.get("date")), str(r.get("start") or ""), str(r.get("created_at"))), reverse=True)
        return [clean({"at": f"{r.get('date')}T{r['start']}" if r.get("start") else r.get("date"), "title": r.get("text", ""),
                       "category": r.get("category", ""), "date": r.get("date"), "source": r.get("source", "")})
                for r in rows[:int(q.get("limit") or 20)]]

    def config(self, keys: list) -> dict:
        from aipb.panelcheck import looks_secret
        cfg = self.settings()
        by_key = {q["key"]: q for q in self.questions}
        return {k: text(cfg.get(k, by_key[k].get("default") or "")) for k in keys
                if k in by_key and not by_key[k].get("secret") and not looks_secret(k)}


class TooLarge(Exception):
    pass


# --- widgets ----------------------------------------------------------------------------------------

def localize(v, lang: str) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return str(v.get(lang) or v.get("en") or "")
    return ""


def _rows(kind: str, data) -> list:
    if data is None:
        return []
    if kind == "rows":
        return data
    return [data] if isinstance(data, dict) else [{"value": data}]


def _newest_first(src: dict) -> bool:
    return any(k in src for k in ("incidents", "events", "timeline"))


def _value(S: Source, src: dict, field, agg: str):
    """(value, found) for stat, status and kv."""
    kind, data = S.resolve(src)
    if data is None:
        return None, False
    if "summary" in src:
        field = field or "line"
    if "config" in src:
        field = field or src["config"][0]
    if kind == "object":
        if not isinstance(data, dict):
            return data, True
        if field:
            return _scalar(data.get(field)), data.get(field) not in (None, "")
        return (len(data), True) if agg == "count" else (_scalar(data), bool(data))
    rows = data
    if agg == "count" or (not field and "incidents" in src):
        return len(rows), True
    if not rows:
        return None, False
    if agg == "last":
        row = rows[0] if _newest_first(src) else rows[-1]
        v = _scalar(row.get(field or "value"))
        return v, v is not None
    nums = [n for n in (number(r.get(field or "value")) for r in rows) if n is not None]
    if not nums:
        return None, False
    res = {"sum": sum, "min": min, "max": max, "avg": lambda x: sum(x) / len(x)}[agg](nums)
    return round(res, 2), True


def _threshold(value, th: dict):
    n = number(value)
    if n is None or not th:
        return None
    below = th.get("direction") == "below"
    hit = lambda limit: limit is not None and (n <= limit if below else n >= limit)  # noqa: E731
    return "problem" if hit(th.get("problem")) else "warn" if hit(th.get("warn")) else "ok"


def w_stat(S, w, out, lang):
    value, found = _value(S, w["source"], w.get("field"), w.get("agg", "last"))
    out.update(value=value, format=w.get("format", "text"), unit=w.get("unit", ""),
               status=_threshold(value, w.get("thresholds")) if found else None)
    if "summary" in w["source"] and w.get("field") == "updated":
        out["format"] = w.get("format", "relative_time")
    return found


def w_status(S, w, out, lang):
    field = w.get("field") or ("status" if "summary" in w["source"] else None)
    value, found = _value(S, w["source"], field, "last")
    if not found:
        return False
    mapping = w.get("map") or {}
    key = str(value).lower() if isinstance(value, bool) else str(value)
    status = mapping.get(key) or (key if not mapping and key in STATUSES else "unknown")
    note = ""
    if "summary" in w["source"]:
        sm = S.summary(S.other(w["source"]["summary"].get("playbook"))) or {}
        note = sm.get("line", "")
        if sm.get("stale"):
            status = "unknown"
    out.update(status=status, note=note)
    return True


def w_table(S, w, out, lang):
    rows = _rows(*S.resolve(w["source"]))
    cols = [{"key": c["key"], "label": localize(c["label"], lang), "format": c.get("format", "text"), "align": c.get("align", "start")}
            for c in w["columns"]]
    sort = w.get("sort")
    if sort:
        k = sort["key"]

        def order(r):
            v = r.get(k)
            n = number(v)
            return (0, n, "") if n is not None else (1, 0, str(v).lower())
        have = [r for r in rows if r.get(k) not in (None, "")]
        rows = sorted(have, key=order, reverse=sort.get("order") == "desc") + [r for r in rows if r.get(k) in (None, "")]
    elif "history" in w["source"]:
        rows = rows[::-1]
    out.update(columns=cols, page_size=w.get("page_size", 25), total=len(rows),
               rows=[{c["key"]: _scalar(r.get(c["key"])) for c in cols} for r in rows[:ROWS_MAX]])
    return bool(rows)


def w_list(S, w, out, lang):
    rows = _rows(*S.resolve(w["source"]))
    if "history" in w["source"]:
        rows = rows[::-1]
    items = []
    for r in rows[:w.get("limit", 10)]:
        status = str(r.get(w["status"])) if w.get("status") else None
        items.append({"primary": _scalar(r.get(w["primary"])), "secondary": _scalar(r.get(w["secondary"])) if w.get("secondary") else None,
                      "status": status if status in STATUSES else ("unknown" if status is not None else None)})
    out.update(items=items, primary=w["primary"], secondary=w.get("secondary", ""))
    return bool(items)


def w_series(S, w, out, lang):
    src = dict(w["source"])
    src.setdefault("window", "24h")
    x, y, group = src["x"], src["y"], src.get("group")
    points: dict = {}
    for r in S.history(src):
        t, v = when(r.get(x)), number(r.get(y))
        if t is None or v is None:
            continue
        points.setdefault(str(_scalar(r.get(group))) if group else "", []).append((t, v))
    if not points:
        return False
    names = sorted(points)[:SERIES_MAX]
    stamps = sorted({t for n in names for t, _ in points[n]})
    count = min(BUCKETS, len(stamps))
    lo, hi = stamps[0], stamps[-1]
    width = (hi - lo) / count if hi > lo else 1.0
    index = lambda t: min(count - 1, int((t - lo) / width))  # noqa: E731
    used = sorted({index(t) for t in stamps})
    series = []
    for n in names:
        sums: dict = {}
        for t, v in points[n]:
            a = sums.setdefault(index(t), [0.0, 0])
            a[0] += v
            a[1] += 1
        values = [v for _, v in points[n]]
        series.append({"label": n, "data": [round(sums[i][0] / sums[i][1], 2) if i in sums else None for i in used],
                       "last": max(points[n])[1], "max": max(values), "min": min(values)})
    out.update(ts=[round(lo + width * (i + 0.5)) if hi > lo else round(lo) for i in used], series=series,
               more=len(points) - len(names), unit=w.get("unit", ""), format=w.get("format", "number"), style=w.get("style", "line"),
               window=src["window"])
    return True


def w_bar(S, w, out, lang):
    rows = _rows(*S.resolve(w["source"]))
    items = []
    for r in rows:
        v = number(r.get(w["value"]))
        if v is not None:
            items.append({"label": _scalar(r.get(w["label"])), "value": v})
    items.sort(key=lambda i: i["value"], reverse=True)
    items = items[:w.get("limit", 10)]
    top = number(w.get("max")) or max((i["value"] for i in items), default=0)
    out.update(items=items, max=top, format=w.get("format", "number"))
    return bool(items)


def w_feed(S, w, out, lang):
    src = w["source"]
    rows = S.resolve(src)[1]
    if "incidents" in src:
        rows = [{"at": r.get("resolved_at") or r.get("opened_at"), "title": r.get("title", ""), "level": r.get("severity", ""),
                 "kind": "incident", "result": r.get("state", ""), "detail": r.get("detail", ""),
                 "duration_s": r.get("duration_s")} for r in rows]
    out.update(items=rows[:100], group_by=w.get("group_by", "day") if w["type"] == "timeline" else "none")
    return bool(rows)


def w_kv(S, w, out, lang):
    items = []
    for it in w["items"]:
        value, found = _value(S, it["source"], it.get("field"), "last")
        items.append({"label": localize(it["label"], lang), "value": value if found else None, "format": it.get("format", "text")})
    out["items"] = items
    return True


def w_markdown(S, w, out, lang):
    out["content"] = w["content"]
    return True


def w_form(S, w, out, lang):
    out["keys"] = w.get("keys") or [k for k in (S.manifest.get("panel") or {}).get("settings", []) if isinstance(k, str)]
    return True


RENDER = {"stat": w_stat, "status": w_status, "table": w_table, "list": w_list, "series": w_series, "bar": w_bar,
          "events": w_feed, "timeline": w_feed, "kv": w_kv, "markdown": w_markdown, "form": w_form}


def widget(S: Source, block: dict, w, i: int, lang: str) -> dict:
    from aipb import panelcheck
    out = {"i": i, "type": "?", "title": "", "span": 1, "state": "unsupported"}
    if not isinstance(w, dict):
        return out
    kind = w.get("type")
    out.update(type=text(kind)[:40], title=localize(w.get("title"), lang)[:120], span=2 if w.get("span") == 2 else 1,
               description=localize(w.get("description"), lang)[:120], empty_text=localize(w.get("empty"), lang)[:120])
    if not isinstance(kind, str) or kind not in RENDER:
        return out
    if panelcheck.widget_errors(S.manifest, w):          # the same rules as `aipb panel check`, again: the file may have changed
        out["state"] = "invalid"
        return out
    try:
        found = RENDER[kind](S, w, out, lang)
        out["state"] = "ok" if found else "empty"
        sources = [w.get("source")] + [it.get("source") for it in w.get("items") or []]
        if not found and any(s and "history" in s for s in sources) and (S.settings().get("HISTORY") or "none") == "none":
            out["state"] = "history_off"
    except TooLarge:
        out["state"] = "too_large"
    except Exception:  # noqa: BLE001 - one widget must never take the page down
        out["state"] = "invalid"
    return out


def registered_actions(S: Source) -> dict:
    """{id: action} the installed manifest declares and v1 allows: exactly `aipb run <own id>`."""
    block = S.manifest.get("panel")
    out = {}
    declared = block.get("actions") if isinstance(block, dict) and block.get("version") == 1 else None
    for a in declared[:8] if isinstance(declared, list) else []:
        if isinstance(a, dict) and isinstance(a.get("id"), str) and ACTION_ID.match(a["id"]) \
                and a.get("run") in (f"aipb run {S.pid}", "aipb run {playbook}"):
            out.setdefault(a["id"], a)
    return out


def view(L, pid: str, lang: str, now: float | None = None) -> dict:
    """The whole block of one installed playbook, resolved."""
    from aipb import custom
    from . import extensions
    S = Source(L, pid, now)
    lang = lang.split("-")[0]
    out = {"id": pid, "block": False, "problem": "", "widgets": [], "actions": [], "reads": [], "custom_block": False,
           "extensions": extensions.listing(L, pid, lang)}
    block = S.manifest.get("panel")
    if block is None:
        return out
    if not isinstance(block, dict) or block.get("version") != 1 or not isinstance(block.get("widgets"), list):
        out["problem"] = "version" if isinstance(block, dict) and block.get("version") not in (1, None) else "invalid"
        return out
    changed = custom.state(L, pid, show_values=False)
    out.update(block=True, custom_block=any(f["path"] == "playbook.json" for f in changed["files_modified"]),
               reads=[r for r in block.get("reads") or [] if isinstance(r, str) and ID_RE.match(r)][:8],
               widgets=[widget(S, block, w, i, lang) for i, w in enumerate(block["widgets"][:24])],
               actions=[{"id": a["id"], "label": localize(a.get("label"), lang)[:120] or a["id"], "confirm": a.get("confirm") is not False}
                        for a in registered_actions(S).values()])
    return out


# --- the one write: run a registered action ----------------------------------------------------------

def _run_playbook(pid: str, box: dict, busy: set, lock) -> None:
    from aipb import manager
    try:
        box["rc"] = manager.run(pid)
    except Exception as e:  # noqa: BLE001
        box["error"] = getattr(e, "message", type(e).__name__)
    finally:
        with lock:
            busy.discard(pid)


_run_lock = threading.Lock()


def a_action_run(r):
    """`action.run`: the browser sends a playbook id and an action id, nothing else. What runs is `manager.run(id)`."""
    pid, aid = r.params["id"], r.params["action"]
    r.target = f"{pid}:{aid}"
    info = r.installed(pid)
    act = registered_actions(Source(r.L, pid)).get(aid)
    if act is None:
        raise actions.ActionError(404, "unknown_action")
    if act.get("confirm") is not False and not r.params.get("confirmed"):
        raise actions.ActionError(400, "confirm_required")
    if info.get("paused"):
        raise actions.ActionError(409, "paused")
    panel, now = r.panel, r.panel.clock()
    with _run_lock:
        if not hasattr(panel, "run_busy"):
            panel.run_busy, panel.run_times = set(), {}
        if pid in panel.run_busy:
            raise actions.ActionError(409, "already_running")
        last = panel.run_times.get(pid, 0.0)
        if now - last < RUN_COOLDOWN:
            raise actions.ActionError(429, "wait", {"retry_after": int(RUN_COOLDOWN - (now - last)) + 1})
        panel.run_times[pid] = now
        panel.run_busy.add(pid)
    box: dict = {}
    th = threading.Thread(target=_run_playbook, args=(pid, box, panel.run_busy, _run_lock), daemon=True)
    th.start()
    th.join(RUN_WAIT)
    r.changes.append(("run", "", aid))
    r.journal = {"action_id": aid}
    if th.is_alive():
        return {"message": "run_started", "state": "running"}
    if "error" in box:
        raise actions.ActionError(500, "run_failed", {"detail": box["error"]})
    return {"message": "run_done", "state": "done", "rc": box.get("rc")}


def p_action_id(v):
    if not isinstance(v, str) or not ACTION_ID.match(v):
        raise actions.ActionError(400, "bad_params")
    return v


actions.ACTIONS["action.run"] = actions.Action("action.run", a_action_run,
                                               {"id": actions.p_id, "action": p_action_id, "confirmed": actions.p_bool},
                                               optional=("confirmed",))


# --- HTTP ----------------------------------------------------------------------------------------

def _installed(c) -> str:
    from aipb.util import read_json
    from .app import HttpError
    pid = c.params["id"]
    if pid not in (read_json(c.panel.L.registry) or {}).get("playbooks", {}):
        raise HttpError(404, "not_found")
    return pid


def h_view(c):
    pid = _installed(c)
    return c.panel.cached("panelview:" + pid, lambda: view(c.panel.L, pid, c.panel.language(), c.panel.clock()))


def h_extension(c):
    from . import extensions
    from .app import HttpError
    pid = _installed(c)
    data = extensions.data(c.panel.L, pid, c.params["ext"], c.panel.clock())
    if data is None:
        raise HttpError(404, "not_found")
    return data


ROUTES = [
    ("playbook.panel", "GET", r"/api/playbooks/(?P<id>[a-z0-9][a-z0-9-]{1,40})/panel", h_view, "session"),
    ("playbook.extension", "GET", r"/api/playbooks/(?P<id>[a-z0-9][a-z0-9-]{1,40})/ext/(?P<ext>[a-z][a-z0-9-]{0,39})",
     h_extension, "session"),
]
