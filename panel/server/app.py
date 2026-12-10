"""The panel's HTTP server: routing, the checks that run before every handler, and the handlers.

Stage 2 is read-only: the only writes are sign-in, sign-out, password and session revocation. Everything else
reads through `aipb.api` (DESIGN.md 26.1) and the answers pass the secret masker once more on the way out."""
from __future__ import annotations

import http.cookies
import json
import mimetypes
import os
import re
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import auth as authmod
from . import security
from .db import DB

COOKIE = "aipb_session"
LOOPBACK = ("127.0.0.1", "::1", "localhost")
DEFAULT_PORT = 8787
MAX_BODY = 16 * 1024
STATIC_OK = re.compile(r"^(css|js|vendor|live)/[A-Za-z0-9_./-]+\.(js|css|svg|json)$|^sprite\.svg$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
SOURCE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
SINCE_RE = re.compile(r"^\d{1,3}[hdw]$")
TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
         ".json": "application/json"}
SPA_PATHS = re.compile(r"^/(channels(/[a-z0-9-]{1,40})?|playbooks(/[a-z0-9-]{1,40})?|catalog|install/[a-z0-9-]{1,40}|history|account|health|usage|schedule)?$")


class Config:
    """<root>/panel-data/panel.json, written by `aipb panel install`. Unknown keys are ignored."""
    def __init__(self, path: str):
        raw = {}
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            pass
        self.raw = raw
        self.mode = str(raw.get("mode") or "local")  # local | tunnel | proxy | direct (aipb panel expose)
        self.tls_cert, self.tls_key = str(raw.get("tls_cert") or ""), str(raw.get("tls_key") or "")
        self.host = str(raw.get("host") or "127.0.0.1")
        self.port = int(raw.get("port") or DEFAULT_PORT)
        self.extra_hosts = [str(h).lower() for h in raw.get("allowed_hosts", []) if isinstance(h, str)]
        self.cookie_secure = self.mode != "local" or raw.get("cookie_secure", True) is not False


class Panel:
    """Application state shared by every request thread."""

    def __init__(self, root: str, data_dir: str | None = None, web_dir: str | None = None, ttl: float = 2.0,
                 clock=time.time, port: int | None = None):
        os.environ["AIPB_ROOT"] = root
        from aipb.layout import Layout  # imported late: main.py puts <root>/core/lib on sys.path first
        self.L = Layout(root)
        self.data_dir = data_dir or self.L.p("panel-data")
        os.makedirs(self.data_dir, mode=0o700, exist_ok=True)
        self.web_dir = web_dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
        self.config = Config(os.path.join(self.data_dir, "panel.json"))
        if port is not None:
            self.config.port = port
        self.db = DB(os.path.join(self.data_dir, "panel.sqlite"))
        self.clock = clock
        self.auth = authmod.Auth(self.db, clock)
        self.ttl = ttl
        self._cache: dict = {}
        self._cache_lock = threading.Lock()
        self.started = clock()
        self.bound_port = self.config.port
        self.fallback = ""  # why direct mode was not started (make_server), for the log and `doctor`
        from .sampler import Sampler  # stage 4: health sampler and live stream (the thread starts in main.py)
        from .sse import Hub
        self.hub = Hub(self)
        self.sampler = Sampler(self.db, self.L, clock=clock, on_notice=self.hub.on_notice, on_sample=self.hub.on_sample)

    # --- hosts ------------------------------------------------------------------------------------
    def allowed_hosts(self) -> set:
        p = self.bound_port
        hosts = {f"127.0.0.1:{p}", f"localhost:{p}", f"[::1]:{p}"}
        hosts.update(self.config.extra_hosts)
        return hosts

    # --- data -------------------------------------------------------------------------------------
    def masker(self):
        from aipb import ai
        secrets_list = ai.secret_values(self.L)
        return lambda text: ai.mask(text, secrets_list)

    def cached(self, key: str, fn):
        now = time.monotonic()
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self.ttl:
                return hit[1]
        value = fn()
        with self._cache_lock:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[key] = (now, value)
        return value

    def language(self) -> str:
        from aipb import i18n
        return i18n.language(self.L.core_env)

    def messages(self) -> dict:
        """Every `panel.*` text for the configured language: core/messages/en.json overlaid with <lang>.json."""
        from aipb import i18n, layout
        lang = self.language()
        m = i18n.load(layout.SOURCE_CORE, lang)
        out = {k: v for k, v in m.en.items() if k.startswith("panel.")}
        out.update({k: v for k, v in m.tr.items() if k.startswith("panel.") and i18n.fields(v) == i18n.fields(out.get(k, v))})
        return out


class Ctx:
    def __init__(self, panel, handler, params, query, body, session):
        self.panel, self.handler, self.params, self.query, self.body, self.session = panel, handler, params, query, body, session
        self.ip = handler.client_address[0]
        self.set_cookie = None  # (value | None, max_age)

    def q(self, name: str, default=None):
        v = self.query.get(name)
        return v[0] if v else default


class HttpError(Exception):
    def __init__(self, status: int, code: str, headers=None, extra=None):
        self.status, self.code, self.headers, self.extra = status, code, headers or {}, extra or {}


# --- handlers: read ------------------------------------------------------------------------------

def _aipb_errors():
    from aipb.util import AipbError
    return AipbError


def h_session(c: Ctx):
    p = c.panel
    out = {"authenticated": bool(c.session), "language": p.language(), "setup_needed": not p.auth.has_password()}
    if c.session:
        from aipb import manager
        from aipb.util import read_env
        out.update(csrf=p.auth.csrf_token(c.session["id_hash"]), via_link=bool(c.session["via_link"]),
                   timezone=read_env(p.L.core_env).get("TIMEZONE", "") or "UTC", core_version=manager.core_version(),
                   link_password_window=(c.session["via_link"] and p.clock() - c.session["created"] < authmod.LINK_PASSWORD_WINDOW))
    return out


def h_i18n(c: Ctx):
    return {"language": c.panel.language(), "messages": c.panel.messages()}


def h_overview(c: Ctx):
    from aipb import api
    return c.panel.cached("overview", lambda: api.overview(c.panel.L))


def h_playbooks(c: Ctx):
    from aipb import api
    return c.panel.cached("playbooks", lambda: api.playbooks(c.panel.L))


def h_playbook(c: Ctx):
    from aipb import api
    pid = c.params["id"]
    try:
        return c.panel.cached("playbook:" + pid, lambda: api.playbook(c.panel.L, pid))
    except _aipb_errors():
        raise HttpError(404, "not_found")


def _page(c: Ctx):
    try:
        limit = max(1, min(int(c.q("limit", "25")), 100))
        offset = max(0, min(int(c.q("offset", "0")), 100000))
    except ValueError:
        raise HttpError(400, "bad_request")
    return limit, offset


def h_channels(c: Ctx):
    from aipb import api
    return c.panel.cached("channels", lambda: api.channels_info(c.panel.L))


def h_channel(c: Ctx):
    from aipb import api, channels, events
    cid = c.params["id"]
    if cid not in channels.REGISTRY:
        raise HttpError(404, "not_found")
    limit, offset = _page(c)
    result = c.q("result")
    if result and result not in ("ok", "held", "failed", "off"):
        raise HttpError(400, "bad_request")
    L = c.panel.L
    row = next(r for r in api.channels_info(L)["channels"] if r["id"] == cid)
    rows = events.query(L, kind="notification", channel=cid, result=result, limit=limit + 1, offset=offset)
    return {"channel": row, "events": rows[:limit], "has_more": len(rows) > limit, "offset": offset, "limit": limit}


def h_catalog(c: Ctx):
    from aipb import api
    return c.panel.cached("catalog", lambda: api.catalog_info(c.panel.L))


def h_history(c: Ctx):
    from aipb import api, events
    L = c.panel.L
    limit, offset = _page(c)
    kind, since, source, result, severity = c.q("kind"), c.q("since", "7d"), c.q("source"), c.q("result"), c.q("severity")
    if kind and kind not in events.KINDS or result and result not in ("ok", "held", "failed", "off") \
            or severity and severity not in ("info", "warning", "critical", "resolved") \
            or source and not SOURCE_RE.match(source) or since and not SINCE_RE.match(since):
        raise HttpError(400, "bad_request")
    rows = events.query(L, since=since or None, kind=kind, source=source, result=result, severity=severity,
                        limit=limit + 1, offset=offset)
    out = {"events": rows[:limit], "has_more": len(rows) > limit, "offset": offset, "limit": limit,
           "settings": events.settings(L)}
    if offset == 0:
        reg = api.read_json(L.registry) or {"playbooks": {}}
        out["sources"] = sorted(set(reg["playbooks"]) | set(events.stats(L, 24 * 30)["notifications"]["by_source"]))
        out["rollups"] = events.rollups(L)
    return out


def h_sessions(c: Ctx):
    return {"sessions": c.panel.auth.list_sessions(c.session["id_hash"])}


# --- handlers: sign-in and sessions (the only writes of stage 2) --------------------------------------

def _need(c: Ctx, name: str, maxlen: int = 200) -> str:
    v = c.body.get(name) if isinstance(c.body, dict) else None
    if not isinstance(v, str) or not v or len(v) > maxlen:
        raise HttpError(400, "bad_request")
    return v


def _start_session(c: Ctx, via_link: bool, action: str):
    a = c.panel.auth
    sid = a.new_session(c.ip, c.handler.headers.get("User-Agent", ""), via_link)
    a.audit(authmod._h(sid), c.ip, action)
    c.set_cookie = (sid, authmod.SESSION_ABSOLUTE)
    return sid


def h_login(c: Ctx):
    a = c.panel.auth
    pw = _need(c, "password", 1024)
    keys = (f"ip:{c.ip}", "account")
    wait = a.wait_seconds(*keys)
    if wait:
        raise HttpError(429, "wait", {"Retry-After": str(wait)}, {"retry_after": wait})
    if not a.verify_password(pw):
        a.failed(*keys)
        a.audit("", c.ip, "login_failed")
        raise HttpError(401, "login_failed")
    a.succeeded(*keys)
    _start_session(c, False, "login")
    return {"ok": True}


def h_link(c: Ctx):
    a = c.panel.auth
    token = _need(c, "token", 200)
    keys = (f"link:{c.ip}",)
    wait = a.wait_seconds(*keys)
    if wait:
        raise HttpError(429, "wait", {"Retry-After": str(wait)}, {"retry_after": wait})
    if not a.use_link(token):
        a.failed(*keys)
        a.audit("", c.ip, "link_failed")
        raise HttpError(401, "link_invalid")
    a.succeeded(*keys)
    _start_session(c, True, "login_link")
    return {"ok": True, "setup_needed": not a.has_password()}


def h_logout(c: Ctx):
    c.panel.auth.audit(c.session["id_hash"], c.ip, "logout")
    c.panel.auth.end_session(c.session["id_hash"])
    c.set_cookie = (None, 0)
    return {"ok": True}


def h_password(c: Ctx):
    a, s = c.panel.auth, c.session
    new = _need(c, "password", 1024)
    keys = (f"ip:{c.ip}", "account")
    wait = a.wait_seconds(*keys)
    if wait:
        raise HttpError(429, "wait", {"Retry-After": str(wait)}, {"retry_after": wait})
    window = s["via_link"] and c.panel.clock() - s["created"] < authmod.LINK_PASSWORD_WINDOW
    cur = c.body.get("current") if isinstance(c.body, dict) else None
    if not window:
        # Changing the password is a critical action: the old password is required again (DESIGN.md 26.4).
        if not isinstance(cur, str) or not a.verify_password(cur):
            a.failed(*keys)
            a.audit(s["id_hash"], c.ip, "password_reauth_failed")
            raise HttpError(403, "reauth_required")
        a.succeeded(*keys)
    problem = authmod.password_problem(new)
    if not problem and c.panel.config.mode == "direct":  # anyone on the internet can try: stricter (DESIGN.md 26.3)
        problem = security.strong_password_problem(new)
    if problem:
        raise HttpError(400, "weak_password", extra={"message_key": problem})
    a.set_password(new)
    a.audit(s["id_hash"], c.ip, "password_changed")
    a.end_others(s["id_hash"])
    a.end_session(s["id_hash"])
    _start_session(c, False, "session_rotated")  # a new session id after a change of privilege
    return {"ok": True}


def h_revoke(c: Ctx):
    sid = _need(c, "id", 64)
    ok = c.panel.auth.revoke_by_short(sid, c.session["id_hash"])
    if not ok:
        raise HttpError(404, "not_found")
    c.panel.auth.audit(c.session["id_hash"], c.ip, "session_revoked", sid[:16])
    return {"ok": True}


def h_revoke_others(c: Ctx):
    n = c.panel.auth.end_others(c.session["id_hash"])
    c.panel.auth.audit(c.session["id_hash"], c.ip, "sessions_revoked", str(n))
    return {"ok": True, "revoked": n}


# name -> (method, pattern, handler, access)   access: public | session | html | html_public
ROUTES = [
    ("session", "GET", r"/api/session", h_session, "public"),
    ("i18n", "GET", r"/api/i18n", h_i18n, "public"),
    ("auth.login", "POST", r"/api/auth/login", h_login, "public"),
    ("auth.link", "POST", r"/api/auth/link", h_link, "public"),
    ("auth.logout", "POST", r"/api/auth/logout", h_logout, "session"),
    ("auth.password", "POST", r"/api/auth/password", h_password, "session"),
    ("sessions", "GET", r"/api/sessions", h_sessions, "session"),
    ("sessions.revoke", "POST", r"/api/sessions/revoke", h_revoke, "session"),
    ("sessions.revoke_others", "POST", r"/api/sessions/revoke-others", h_revoke_others, "session"),
    ("overview", "GET", r"/api/overview", h_overview, "session"),
    ("playbooks", "GET", r"/api/playbooks", h_playbooks, "session"),
    ("playbook", "GET", r"/api/playbooks/(?P<id>[a-z0-9][a-z0-9-]{1,40})", h_playbook, "session"),
    ("channels", "GET", r"/api/channels", h_channels, "session"),
    ("channel", "GET", r"/api/channels/(?P<id>[a-z0-9][a-z0-9-]{1,40})", h_channel, "session"),
    ("catalog", "GET", r"/api/catalog", h_catalog, "session"),
    ("history", "GET", r"/api/history", h_history, "session"),
]
from . import actions as _actions  # noqa: E402  (stage 3: the named write actions, audit and schedule preview)
ROUTES.extend(_actions.ROUTES)
from . import health as _health  # noqa: E402  (stage 4: Server health, AI usage and the schedule calendar; read-only)
ROUTES.extend(_health.ROUTES)
from . import widgets as _widgets  # noqa: E402  (stage 6: `panel` blocks, extensions and the `action.run` action)
ROUTES.extend(_widgets.ROUTES)
COMPILED = [(n, m, re.compile("^" + p + "$"), f, a) for n, m, p, f, a in ROUTES]
PUBLIC_HTML = re.compile(r"^/(login|login-link/[A-Za-z0-9_-]{20,100})$")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15
    panel: Panel = None  # set by make_server

    def version_string(self) -> str:
        return "aipb-panel"

    def log_message(self, fmt, *args):  # replaced by our own line in _finish; never log URLs (login links)
        pass

    # --- plumbing ---------------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, headers=None, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in security.COMMON_HEADERS:
            self.send_header(k, v)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self._status = status

    def _json(self, status: int, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", headers)

    def _cookie_header(self, value, max_age):
        base = f"{COOKIE}={value or ''}; Path=/; HttpOnly; SameSite=Strict"
        if self.panel.config.cookie_secure:
            base += "; Secure"
        return base + (f"; Max-Age={max_age}" if value else "; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT")

    def _session(self):
        raw = self.headers.get("Cookie", "")
        try:
            jar = http.cookies.SimpleCookie(raw)
        except http.cookies.CookieError:
            return None
        morsel = jar.get(COOKIE)
        return self.panel.auth.session(morsel.value) if morsel else None

    def _read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise HttpError(400, "bad_request")
        if n < 0 or n > MAX_BODY:
            raise HttpError(413, "too_large")
        if n == 0:
            return {}
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            raise HttpError(415, "json_only")
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "bad_request")
        if not isinstance(data, dict):
            raise HttpError(400, "bad_request")
        return data

    # --- dispatch ---------------------------------------------------------------------------------
    def _handle(self):
        t0 = time.monotonic()
        self._status = 0
        route = "-"
        try:
            route = self._dispatch()
        except HttpError as e:
            self._json(e.status, {"error": e.code, **e.extra}, e.headers)
            route = route if route != "-" else "error"
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception as e:  # noqa: BLE001
            self._log_exception(e)
            try:
                self._json(500, {"error": "server_error"})
            except OSError:
                pass
        ms = int((time.monotonic() - t0) * 1000)
        self._access(route, ms)

    def _access(self, route: str, ms: int):
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {self.client_address[0]} {self.command} {route} {self._status} {ms}ms\n"
        _append_log(os.path.join(self.panel.data_dir, "panel.log"), line)

    def _log_exception(self, e: Exception):
        try:
            mask = self.panel.masker()
            _append_log(os.path.join(self.panel.data_dir, "panel.log"),
                        f"{time.strftime('%Y-%m-%dT%H:%M:%S')} error {type(e).__name__}: {mask(str(e))[:300]}\n")
        except Exception:  # noqa: BLE001
            pass

    def _dispatch(self) -> str:
        p = self.panel
        if not security.host_ok(self.headers.get("Host", ""), p.allowed_hosts()):
            raise HttpError(421, "host_not_allowed")  # DNS rebinding: the browser sent someone else's name
        url = urlsplit(self.path)
        path = url.path
        if self.command not in ("GET", "HEAD", "POST"):
            raise HttpError(405, "method_not_allowed", {"Allow": "GET, HEAD, POST"})
        if path.startswith("/static/"):
            if self.command == "POST":
                raise HttpError(405, "method_not_allowed")
            return self._static(path[len("/static/"):])
        method = "GET" if self.command == "HEAD" else self.command
        if method == "GET" and path.startswith("/ext/"):  # a user widget in its sandbox (extensions.py, own headers)
            from . import extensions
            return extensions.frame(self, p, path)
        if self.command == "GET" and path == "/api/live":  # the live stream (sse.py): needs a session, holds this thread open
            session = self._session()
            if not session:
                raise HttpError(401, "unauthenticated")
            from . import sse
            return sse.stream(self, p, session["id_hash"])
        for name, m, rx, fn, access in COMPILED:
            hit = rx.match(path)
            if hit and m == method:
                return self._api(name, fn, access, hit.groupdict(), parse_qs(url.query))
        if method == "GET" and (SPA_PATHS.match(path) or PUBLIC_HTML.match(path) or path == "/setup"):
            return self._page(path)
        raise HttpError(404, "not_found")

    def _page(self, path: str) -> str:
        session = self._session()
        public = bool(PUBLIC_HTML.match(path))
        if not session and not public:
            self._send(302, b"", "text/plain", {"Location": "/login"})
            return "page.redirect"
        index = os.path.join(self.panel.web_dir, "index.html")
        with open(index, encoding="utf-8") as f:
            html = f.read().replace("{{lang}}", self.panel.language().split("-")[0])
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        return "page.public" if public else "page"

    def _api(self, name, fn, access, params, query) -> str:
        p = self.panel
        session = self._session()
        if self.command == "POST":
            origin = self.headers.get("Origin", "")
            if not security.origin_ok(origin, p.allowed_hosts()):
                raise HttpError(403, "origin_not_allowed")
        if access == "session":
            if not session:
                raise HttpError(401, "unauthenticated")
            if self.command == "POST" and not p.auth.csrf_ok(session["id_hash"], self.headers.get("X-CSRF-Token", "")):
                raise HttpError(403, "csrf")
        body = self._read_body() if self.command == "POST" else {}
        ctx = Ctx(p, self, params, query, body, session)
        data = fn(ctx)
        if ctx.set_cookie is not None:
            value, age = ctx.set_cookie
            extra = {"Set-Cookie": self._cookie_header(value, age)}
        else:
            extra = {}
        if access == "session":  # (the public session answer holds our own CSRF token, which the masker would eat)
            data = security.sanitize(data, p.masker())
        self._json(200, data, extra)
        return "api." + name

    def _static(self, rel: str) -> str:
        if not STATIC_OK.match(rel) or ".." in rel:
            raise HttpError(404, "not_found")
        base = os.path.realpath(self.panel.web_dir)
        full = os.path.realpath(os.path.join(base, rel))
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            raise HttpError(404, "not_found")
        with open(full, "rb") as f:
            body = f.read()
        ctype = TYPES.get(os.path.splitext(full)[1], mimetypes.guess_type(full)[0] or "application/octet-stream")
        self._send(200, body, ctype, cache="no-cache")
        return "static"

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle


def _append_log(path: str, line: str, limit: int = 256 * 1024) -> None:
    """One line to panel.log (0600, rotated at 256 KB). Lines hold a route name, never a URL or a query."""
    try:
        if os.path.exists(path) and os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class TLSServer(Server):
    """Direct mode. The handshake runs on the request thread (a slow client cannot stall accepting), and the number of
    open connections is capped."""
    max_connections = 64

    def __init__(self, address, handler, context: ssl.SSLContext):
        self.context = context
        self.slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            try:
                request.settimeout(Handler.timeout)
                request = self.context.wrap_socket(request, server_side=True)
            except (OSError, ValueError):  # not TLS, or a handshake that never finished
                self.shutdown_request(request)
                return
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):  # a broken connection is not worth a traceback in the log
        pass


def _direct_context(panel: Panel) -> ssl.SSLContext:
    """TLS for direct mode, or an exception: no certificate or no password means no outside listener."""
    if not panel.auth.has_password():
        raise ValueError("no password is set")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(panel.config.tls_cert, panel.config.tls_key, password=lambda: "")
    return context


def make_server(panel: Panel) -> Server:
    cfg = panel.config
    context = None
    if cfg.mode == "direct":
        try:
            context = _direct_context(panel)
        except (OSError, ValueError) as e:  # fall back to loopback rather than listen without protection
            panel.fallback = str(e)[:200]
            cfg.mode, cfg.host, cfg.extra_hosts = "local", "127.0.0.1", []
    elif cfg.host not in LOOPBACK:
        raise SystemExit(f"Refusing to listen on {cfg.host}: only `aipb panel expose set direct` may do that.")
    handler = type("PanelHandler", (Handler,), {"panel": panel})
    host = cfg.host
    if context and os.environ.get("AIPB_TEST_PANEL_BIND", "").startswith("127."):
        host = os.environ["AIPB_TEST_PANEL_BIND"]  # tests only, and it can only narrow the bind to loopback
    cls = TLSServer if context else Server
    if ":" in host:
        cls = type("Server6", (cls,), {"address_family": socket.AF_INET6})
    srv = cls((host, cfg.port), handler, context) if context else cls((host, cfg.port), handler)
    panel.bound_port = srv.server_address[1]
    return srv
