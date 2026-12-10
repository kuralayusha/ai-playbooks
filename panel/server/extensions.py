"""Local widget extensions (DESIGN.md 26.7, tier 2): the user's own view, in `<root>/panel-ext/<id>/`.

    extension.json  {"version": 1, "playbook": "uptime", "title": "My view",
                     "sources": {"targets": {"state": "state.json", "path": "$.targets[*]"}}, "script": "widget.js",
                     "style": "widget.css", "height": 240}
    widget.js       plain script; `aipb.onData((data) => ...)` receives {name: rows or object} for the declared sources

The folder is outside the core, the panel and every playbook, so no update overwrites it. The code runs only inside
`GET /ext/<id>/frame`: a sandboxed iframe with an opaque origin (the sandbox is also in the response's CSP, so opening
the address directly is just as confined), `default-src 'none'` (no fetch, no images, no forms, no frames), and the
panel's own CSP stops the frame from navigating anywhere else. It gets data only by postMessage from the panel page,
which only ever holds what the server resolved for the declared sources. Everything here reads with safefs."""
from __future__ import annotations

import base64
import json
import re

from . import safefs, security

EXT_DIR = "panel-ext"
ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
FILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}\.(js|css)$")
FRAME_RE = re.compile(r"^/ext/([a-z][a-z0-9-]{0,39})/frame$")
MANIFEST_MAX = 16 * 1024
SCRIPT_MAX = 64 * 1024
STYLE_MAX = 16 * 1024
DATA_MAX = 256 * 1024
MAX_PER_PLAYBOOK = 8
MAX_SOURCES = 8

FRAME_CSP = ("sandbox allow-scripts; default-src 'none'; script-src data:; style-src data:; frame-ancestors 'self'; "
             "base-uri 'none'; form-action 'none'")

BASE_CSS = """:root{--bg:#f4f4f4;--surface:#fff;--fg:#111;--fg-muted:#595959;--border:#767676;color-scheme:light}
:root[data-theme="dark"]{--bg:#1b1b1b;--surface:#0f0f0f;--fg:#f2f2f2;--fg-muted:#a8a8a8;--border:#8c8c8c;color-scheme:dark}
body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.5 system-ui,sans-serif;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.3rem .5rem;border-bottom:1px solid var(--border)}
"""

# Our part of the frame. It runs before the user's script and is the only thing that talks to the panel page.
BOOT_JS = """(function () {
  "use strict";
  try { delete window.RTCPeerConnection; delete window.webkitRTCPeerConnection; delete window.RTCDataChannel; } catch (e) {}
  var host = window.parent, listeners = [], pending = {}, current = null;
  function send(msg) { host.postMessage(msg, "*"); }
  window.aipb = Object.freeze({
    onData: function (fn) { listeners.push(fn); if (current) fn(current); },
    request: function (name) {
      return new Promise(function (resolve, reject) { pending[name] = [resolve, reject]; send({ type: "aipb:get", name: name }); });
    }
  });
  window.addEventListener("message", function (e) {
    var m = e.data;
    if (e.source !== host || !m || typeof m !== "object") return;
    if (m.type === "aipb:data") {
      document.documentElement.setAttribute("data-theme", m.theme === "dark" ? "dark" : "light");
      document.documentElement.lang = String(m.lang || "en");
      current = m.data;
      listeners.forEach(function (fn) { fn(current); });
    } else if (m.type === "aipb:theme") {
      document.documentElement.setAttribute("data-theme", m.theme === "dark" ? "dark" : "light");
    } else if (m.type === "aipb:reply" && pending[m.name]) {
      var p = pending[m.name];
      delete pending[m.name];
      if (m.error) p[1](new Error(m.error)); else p[0](m.value);
    }
  });
  window.addEventListener("load", function () {
    send({ type: "aipb:ready" });
    if (window.ResizeObserver) new ResizeObserver(function () {
      send({ type: "aipb:height", height: Math.ceil(document.body.getBoundingClientRect().height) + 4 });
    }).observe(document.body);
  });
})();
"""


def _dir(L, eid: str) -> str:
    return L.p(EXT_DIR, eid)


def load(L, eid: str):
    """(manifest, "") or (manifest or None, problem). A problem never raises: the page shows it."""
    if not ID_RE.match(eid):
        return None, "bad_id"
    raw, big = safefs.read(_dir(L, eid), "extension.json", MANIFEST_MAX)
    if raw is None:
        return None, "too_large" if big else "no_manifest"
    try:
        m = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "bad_manifest"
    if not isinstance(m, dict) or m.get("version") != 1 or not isinstance(m.get("playbook"), str):
        return None, "bad_manifest"
    sources = m.get("sources", {})
    script, style = m.get("script", "widget.js"), m.get("style")
    if not isinstance(sources, dict) or len(sources) > MAX_SOURCES or not all(NAME_RE.match(k) for k in sources) \
            or not isinstance(script, str) or not FILE_RE.match(script) or not script.endswith(".js") \
            or style is not None and not (isinstance(style, str) and FILE_RE.match(style) and style.endswith(".css")):
        return m, "bad_manifest"
    return m, ""


def _source_problem(manifest: dict, source) -> bool:
    """The same rules as a panel block (own playbook only: an extension has no `reads`)."""
    from aipb import panelcheck
    if not isinstance(source, dict):
        return True
    kind = "events" if any(k in source for k in ("events", "timeline", "incidents")) else "stat"
    return bool(panelcheck.widget_errors({**manifest, "panel": {}}, {"type": kind, "title": "x", "source": source}))


def _checked(L, pid: str, eid: str):
    """(manifest, problem) for an extension of this playbook; (None, "") when it belongs to another one."""
    from .widgets import Source
    m, problem = load(L, eid)
    if m is None or m.get("playbook") != pid:
        return None, problem if m is None else ""
    if not problem:
        pb = Source(L, pid).manifest
        if any(_source_problem(pb, s) for s in m.get("sources", {}).values()):
            problem = "bad_source"
        else:
            raw, big = safefs.read(_dir(L, eid), m.get("script", "widget.js"), SCRIPT_MAX)
            if raw is None:
                problem = "too_large" if big else "no_script"
    return m, problem


def listing(L, pid: str, lang: str) -> list:
    from .widgets import localize
    out = []
    for eid in sorted(safefs.listdir(L.root, (EXT_DIR,))):
        if not ID_RE.match(eid):
            continue
        m, problem = _checked(L, pid, eid)
        if m is None:
            continue
        try:
            height = max(80, min(int(m.get("height") or 240), 800))
        except (TypeError, ValueError):
            height = 240
        out.append({"id": eid, "title": (localize(m.get("title"), lang) or eid)[:120], "height": height, "problem": problem,
                    "sources": sorted(m.get("sources", {})) if not problem else []})
        if len(out) >= MAX_PER_PLAYBOOK:
            break
    return out


def data(L, pid: str, eid: str, now: float):
    """{"data": {name: value}} for the declared sources, or None when there is no such working extension."""
    from .widgets import Source
    if not ID_RE.match(eid):
        return None
    m, problem = _checked(L, pid, eid)
    if m is None or problem:
        return None
    S, out, size = Source(L, pid, now), {}, 0
    for name, source in m.get("sources", {}).items():
        try:
            value = S.resolve(source)[1]
        except Exception:  # noqa: BLE001
            value = None
        size += len(json.dumps(value, ensure_ascii=False))
        out[name] = value if size <= DATA_MAX else None
    return {"id": eid, "data": out}


def _data_url(mime: str, content: bytes) -> str:
    return f"data:{mime};charset=utf-8;base64,{base64.b64encode(content).decode('ascii')}"


def document(L, eid: str):
    """The HTML of one extension frame, or None."""
    from aipb.util import read_json
    m, problem = load(L, eid)
    if m is None or problem or m["playbook"] not in (read_json(L.registry) or {}).get("playbooks", {}):
        return None
    script, _ = safefs.read(_dir(L, eid), m.get("script", "widget.js"), SCRIPT_MAX)
    if script is None:
        return None
    style = b""
    if m.get("style"):
        style = safefs.read(_dir(L, eid), m["style"], STYLE_MAX)[0] or b""
    css = BASE_CSS.encode("utf-8") + style
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Custom widget</title>"
            f"<link rel=\"stylesheet\" href=\"{_data_url('text/css', css)}\">"
            f"<script src=\"{_data_url('text/javascript', BOOT_JS.encode('utf-8'))}\"></script></head>"
            f"<body><div id=\"root\"></div><script src=\"{_data_url('text/javascript', script)}\"></script></body></html>")


def frame(handler, panel, path: str) -> str:
    """GET /ext/<id>/frame. Its own headers: the panel's common ones forbid framing and allow more than a frame may do."""
    from .app import HttpError
    hit = FRAME_RE.match(path)
    if not hit:
        raise HttpError(404, "not_found")
    if not handler._session():
        raise HttpError(401, "unauthenticated")
    html = document(panel.L, hit.group(1))
    if html is None:
        raise HttpError(404, "not_found")
    body = html.encode("utf-8")
    handler.send_response(200)
    for key, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                       ("Cache-Control", "no-store"), ("Content-Security-Policy", FRAME_CSP),
                       ("X-Frame-Options", "SAMEORIGIN"), ("X-DNS-Prefetch-Control", "off")):
        handler.send_header(key, value)
    for key, value in security.COMMON_HEADERS:
        if key not in ("Content-Security-Policy", "X-Frame-Options", "Cross-Origin-Opener-Policy"):
            handler.send_header(key, value)
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(body)
    handler._status = 200
    return "ext.frame"
