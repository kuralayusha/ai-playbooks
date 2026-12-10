"""How the panel is reached (`aipb panel expose`), the facts to look at first (`aipb panel preflight`) and the panel's
part of `aipb doctor` (DESIGN.md 26.3, 26.10 rows 8 and 10).

Four modes: `local` (default, SSH tunnel), `tunnel` (a private network or tunnel on this server), `proxy` (a reverse
proxy with TLS on this server) and `direct` (the panel itself listens on the network, TLS only). In the first three the
panel stays on 127.0.0.1. aipb only changes the panel's own settings; tunnel, proxy and firewall software is set up by
the assistant with the user's approval and written down here (`expose record`), so it is listed again when the panel is
closed or removed. This module never calls sudo and never changes anything outside the AI Playbooks folder.

Any failure while switching puts the panel back on `local`."""
from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

from . import ai, kb, panelctl, schedule, style, units
from .journal import Journal
from .layout import Layout
from .util import AipbError, atomic_write, file_lock

MODES = ("local", "tunnel", "proxy", "direct")
CERT_DAYS = 397
CERT_WARN_DAYS = 14
PASSWORD_MAX_DAYS = 90
SOFTWARE = ("nginx", "caddy", "tailscale", "cloudflared")
PROCESS_NAMES = {"nginx": ("nginx",), "caddy": ("caddy",), "tailscale": ("tailscaled",), "cloudflared": ("cloudflared",)}
_NAME = re.compile(r"^(?P<host>(?=.{1,253}(?::|$))[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
                   r"|\[[0-9a-f:]{2,45}\])(:(?P<port>\d{1,5}))?$")
_TUNNEL_TOKEN = re.compile(r"eyJ[A-Za-z0-9_=-]{20,}|tskey-[A-Za-z0-9-]{10,}")


# --- names and hosts -----------------------------------------------------------------------------

def parse_name(name: str) -> tuple:
    """`panel.example.com`, `203.0.113.5:8787`, `[2001:db8::1]` -> (host, port or None). Anything else is refused."""
    m = _NAME.match((name or "").strip().lower())
    host = m.group("host") if m else ""
    port = int(m.group("port")) if m and m.group("port") else None
    if not m or (port is not None and not 0 < port < 65536) or host.startswith("127.") or host in ("0.0.0.0", "[::]", "[::1]") \
            or host.endswith(".localhost"):
        raise AipbError(f"{name!r} is not a usable address.",
                        "Give only the name or IP you type into the browser, e.g. panel.example.com (no https://, no path).")
    return host, port


def allowed_hosts(mode: str, names: list, panel_port: int) -> list:
    """The Host header values the panel will answer for, besides loopback."""
    out = []
    for n in names:
        host, port = parse_name(n)
        if mode == "direct":
            if port not in (None, panel_port):
                raise AipbError(f"{n}: in direct mode the port is the panel's own port, {panel_port}.")
            out.append(f"{host}:{panel_port}")
        elif port in (None, 443):  # a browser leaves out the default https port
            out += [host, f"{host}:443"]
        else:
            out.append(f"{host}:{port}")
    return list(dict.fromkeys(out))


def public_url(cfg: dict) -> str:
    """The address the owner types, from panel.json."""
    mode, names, port = cfg.get("mode") or "local", cfg.get("public_names") or [], cfg.get("port", panelctl.DEFAULT_PORT)
    if mode == "local" or not names:
        return f"http://127.0.0.1:{port}/"
    name = names[0]
    if mode == "direct" and parse_name(name)[1] is None:
        name = f"{name}:{port}"
    return f"https://{name}/"


def _save(L: Layout, cfg: dict) -> None:
    atomic_write(os.path.join(panelctl.data_dir(L), "panel.json"), json.dumps(cfg, indent=2, sort_keys=True) + "\n", 0o600)


def _local_config(cfg: dict) -> dict:
    out = {k: v for k, v in cfg.items() if k not in ("public_names", "tls_cert", "tls_key", "cookie_secure")}
    out.update(host="127.0.0.1", mode="local", allowed_hosts=[])
    return out


def tls_dir(L: Layout) -> str:
    return os.path.join(panelctl.data_dir(L), "tls")


# --- certificates ---------------------------------------------------------------------------------

def make_certificate(L: Layout, names: list) -> tuple:
    """A self-signed certificate for direct mode, made with the system's openssl (stdlib cannot make one)."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise AipbError("openssl was not found, so no certificate can be made.",
                        "Pass your own with --cert and --key, or use another access mode.")
    san = ["DNS:localhost", "IP:127.0.0.1"]
    for n in names:
        host = parse_name(n)[0].strip("[]")
        try:
            ipaddress.ip_address(host)
            san.append("IP:" + host)
        except ValueError:
            san.append("DNS:" + host)
    os.makedirs(tls_dir(L), mode=0o700, exist_ok=True)
    cert, key = os.path.join(tls_dir(L), "cert.pem"), os.path.join(tls_dir(L), "key.pem")
    r = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", str(CERT_DAYS), "-keyout", key,
                        "-out", cert, "-subj", "/CN=aipb-panel", "-addext", "subjectAltName=" + ",".join(san)],
                       capture_output=True, text=True, timeout=60, preexec_fn=lambda: os.umask(0o077))
    if r.returncode != 0:
        raise AipbError("openssl could not make a certificate: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1])
    os.chmod(key, 0o600)
    return cert, key


def cert_days_left(path: str):
    """Whole days until the certificate expires (negative when it has), or None when it cannot be read."""
    try:
        info = ssl._ssl._test_decode_cert(path)  # the stdlib's only certificate reader
        return int((ssl.cert_time_to_seconds(info["notAfter"]) - time.time()) // 86400)
    except (OSError, ValueError, KeyError, ssl.SSLError, AttributeError):
        return None


def fingerprint(path: str) -> str:
    with open(path, encoding="ascii") as f:
        pem = f.read()
    first = pem[pem.index("-----BEGIN CERTIFICATE-----"):].split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----"
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(first)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _check_certificate(cert: str, key: str) -> None:
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, password=lambda: "")
    except (OSError, ssl.SSLError, ValueError) as e:
        raise AipbError(f"The certificate and key cannot be used: {e}",
                        "Both must be PEM files this user can read; the key must not have a passphrase.")
    left = cert_days_left(cert)
    if left is not None and left < 0:
        raise AipbError("That certificate has expired.", "Renew it, or leave out --cert/--key to make a new one.")


# --- password and reachability --------------------------------------------------------------------

def _check_password(L: Layout, password: str) -> dict:
    env = {**os.environ, "AIPB_ROOT": L.root}
    r = subprocess.run([sys.executable, panelctl.main_py(L), "check-password", "--root", L.root], input=password + "\n",
                       capture_output=True, text=True, env=env, timeout=60)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise AipbError("The installed panel could not check the password.",
                        "If the panel is older than the core, run `aipb panel update --from <folder>` first.")


def url_test(name: str, tries: int = 3):
    """Ask https://<name>/api/session the way a browser would. None when our panel answered, else the reason.
    It runs from this server, so it proves name, certificate and forwarding, not the firewall on the way in."""
    test = os.environ.get("AIPB_TEST_PANEL_URL", "")  # tests only, and only a loopback stand-in is accepted
    local = urlsplit(test).hostname in ("127.0.0.1", "localhost", "::1")
    base = test if local else f"https://{name}"
    reason = ""
    for i in range(tries):
        try:
            req = urllib.request.Request(base + "/api/session", headers={"Host": name, "User-Agent": "aipb-panel-check"})
            with urllib.request.urlopen(req, timeout=8) as r:
                answer = json.loads(r.read(4096).decode("utf-8"))
            if isinstance(answer, dict) and "setup_needed" in answer:
                return None
            reason = "something else answered at that address, not this panel"
        except ValueError:
            reason = "something else answered at that address (a web page, not the panel)"
        except OSError as e:
            reason = str(getattr(e, "reason", None) or e)[:200]
        if i + 1 < tries:
            time.sleep(1)
    return reason


# --- changing the mode ----------------------------------------------------------------------------

def preview(L: Layout, mode: str, names: list) -> list:
    """What `expose set <mode>` would open, in the user's language. Changes nothing."""
    t = style.messages(L)
    cfg = panelctl._config(L)
    port = cfg.get("port", panelctl.DEFAULT_PORT)
    if mode != "local":
        if not names:
            raise AipbError("Give the address with --name.", "Example: --name panel.example.com")
        allowed_hosts(mode, names, port)
    lines = [t("expose.preview." + mode, port=port, names=", ".join(names))]
    if mode != "local":
        lines.append(t("expose.preview.shows"))
    if mode == "direct":
        lines += [t("expose.direct.warning"), t("expose.direct.firewall", port=port)]
    return lines


def _restart(L: Layout) -> None:
    panelctl.stop_panel(L)
    panelctl.start_panel(L)


def _verify(L: Layout, mode: str, names: list, skip_url_test: bool) -> None:
    if os.path.exists(os.path.join(panelctl.data_dir(L), "fallback")):
        raise AipbError("The panel could not start in direct mode (see panel-data/panel.log).")
    if mode in ("tunnel", "proxy") and not skip_url_test:
        for n in names:
            reason = url_test(n)
            if reason:
                raise AipbError(f"https://{n}/ does not reach the panel: {reason}.")


def set_mode(L: Layout, mode: str, names=(), cert: str | None = None, key: str | None = None, password: str | None = None,
             skip_url_test: bool = False) -> list:
    """Switch the access mode. Anything but `local` needs the panel password again. Returns lines to show."""
    panelctl._need_installed(L)
    if mode not in MODES:
        raise AipbError(f"Unknown access mode {mode!r}.", "Modes: " + ", ".join(MODES))
    names = [n.strip().lower() for n in names or ()]
    t = style.messages(L)
    cfg = panelctl._config(L)
    port = cfg.get("port", panelctl.DEFAULT_PORT)
    if mode == "local":
        if names or cert or key:
            raise AipbError("Local mode takes no --name, --cert or --key.")
        new = _local_config(cfg)
    else:
        if not names:
            raise AipbError("Give the address with --name.", "Example: --name panel.example.com")
        hosts = allowed_hosts(mode, names, port)
        if skip_url_test and mode == "direct":
            raise AipbError("The test cannot be skipped in direct mode.")
        if (cert or key) and (mode != "direct" or not (cert and key)):
            raise AipbError("--cert and --key go together, and only in direct mode.",
                            "With a tunnel or proxy the certificate belongs to that software.")
        answer = _check_password(L, password or "")
        if not answer.get("set"):
            raise AipbError("The panel has no password yet.", "Run `aipb panel login-link`, open it and set one first.")
        if answer.get("wait"):
            raise AipbError(f"Too many wrong passwords. Wait {answer['wait']} seconds.")
        if not answer.get("ok"):
            raise AipbError("That is not the panel password. Nothing changed.")
        if mode == "direct" and not answer.get("strong"):
            raise AipbError(t("expose.direct.weak_password"), "Change it on the panel's Account page, then try again.")
        new = _local_config(cfg)
        new.update(mode=mode, allowed_hosts=hosts, public_names=names, cookie_secure=True)
    J = Journal(L.journal(panelctl.JOURNAL), L.root)
    with J.action("panel.expose", mode=mode), file_lock(os.path.join(panelctl.data_dir(L), "start.lock")):
        try:
            if mode == "direct":
                if cert:
                    cert, key = os.path.abspath(cert), os.path.abspath(key)
                else:
                    cert, key = make_certificate(L, names)
                _check_certificate(cert, key)
                new.update(host="0.0.0.0", tls_cert=cert, tls_key=key)
            _save(L, new)
            _restart(L)
            _verify(L, mode, names, skip_url_test)
        except BaseException as e:
            reason = e.message if isinstance(e, AipbError) else str(e) or type(e).__name__
            _save(L, _local_config(cfg))
            shutil.rmtree(tls_dir(L), ignore_errors=True)
            back = t("expose.fallback")
            try:
                _restart(L)
            except (AipbError, OSError) as again:
                back += f" ({getattr(again, 'message', again)})"
            if not isinstance(e, Exception):
                raise
            with contextlib.suppress(AipbError, OSError):
                kb.kb_add("panel-expose-failed", f"`aipb panel expose set {mode}` failed", cause=reason[:300],
                          fix="The panel went back to local mode. Follow core/skill/references/panel.md.", root=L.root)
            hint = back + (" " + t("expose.external.left") if externals(L) else "")
            raise AipbError(reason, hint)
    if mode != "direct":
        shutil.rmtree(tls_dir(L), ignore_errors=True)
    lines = [t("expose.done." + mode, url=public_url(new), port=port)]
    if mode == "direct":
        lines += [t("expose.direct.fingerprint", fingerprint=fingerprint(new["tls_cert"])),
                  t("expose.outside_test", command=f"curl -k {public_url(new)}api/session")]
        lines += [t("expose.direct.firewall", port=port)]
    elif mode != "local":
        lines.append(t("expose.outside_test", command=f"curl {public_url(new)}api/session"))
        if skip_url_test:
            lines.append(t("expose.test_skipped"))
    left = externals(L)
    if mode == "local" and left:
        lines.append(t("expose.external.left"))
        lines += _external_lines(left)
    return lines


# --- things set up outside the folder -------------------------------------------------------------

def externals(L: Layout) -> list:
    """Recorded outside settings that still exist (an entry with a file disappears with the file)."""
    out = []
    for i, e in enumerate(panelctl._config(L).get("external") or [], 1):
        if not e.get("file") or os.path.lexists(e["file"]):
            out.append(dict(e, n=i))
    return out


def _external_lines(items: list) -> list:
    return [f"  {e['n']}. {e['what']}" + (f" [{e['file']}]" if e.get("file") else "") + f" -> undo: {e['remove']}"
            for e in items]


def record(L: Layout, what: str, remove: str, file: str | None = None) -> str:
    """Write down something set up outside aipb (a tunnel, a proxy site file, a firewall rule) and how to undo it."""
    panelctl._need_installed(L)
    secrets = ai.secret_values(L)
    for text in (what, remove, file or ""):
        if "\n" in text or len(text) > 300 or _TUNNEL_TOKEN.search(text) or ai.mask(text, secrets) != text:
            raise AipbError("That text looks like it holds a secret, or it is too long.",
                            "Describe the step without tokens or keys.")
    if not what.strip() or not remove.strip():
        raise AipbError("Give --what and --remove.")
    with file_lock(L.lock):
        cfg = panelctl._config(L)
        entry = {"what": what.strip(), "remove": remove.strip()}
        if file:
            entry["file"] = os.path.abspath(file)
        with Journal(L.journal(panelctl.JOURNAL), L.root).action("panel.expose.record"):
            cfg.setdefault("external", []).append(entry)
            _save(L, cfg)
    return f"Recorded as number {len(cfg['external'])}."


def forget(L: Layout, n: int) -> str:
    panelctl._need_installed(L)
    with file_lock(L.lock):
        cfg = panelctl._config(L)
        items = cfg.get("external") or []
        if not 1 <= n <= len(items):
            raise AipbError(f"There is no recorded item {n}.", "See `aipb panel expose show`.")
        with Journal(L.journal(panelctl.JOURNAL), L.root).action("panel.expose.forget"):
            gone = items.pop(n - 1)
            _save(L, cfg)
    return f"Forgot: {gone['what']}"


def info(L: Layout) -> dict:
    panelctl._need_installed(L)
    cfg = panelctl._config(L)
    mode = cfg.get("mode") or "local"
    port = cfg.get("port", panelctl.DEFAULT_PORT)
    out = {"mode": mode, "listen": f"{cfg.get('host', '127.0.0.1')}:{port}", "url": public_url(cfg),
           "names": cfg.get("public_names") or [], "tls": mode == "direct", "external": externals(L),
           "ssh": f"ssh -L {port}:127.0.0.1:{port} <user>@<this server>"}
    if mode == "direct":
        out["certificate_days_left"] = cert_days_left(cfg.get("tls_cert", ""))
    return out


def show_lines(L: Layout) -> list:
    t = style.messages(L)
    i = info(L)
    port = i["listen"].rsplit(":", 1)[1]
    lines = [t("expose.show.mode", mode=i["mode"], text=t("expose.mode." + i["mode"])),
             t("expose.show.address", url=i["url"], listen=i["listen"])]
    if i["mode"] != "direct":
        lines.append(t("expose.show.ssh", command=i["ssh"], url=f"http://127.0.0.1:{port}/"))
    if i.get("certificate_days_left") is not None:
        lines.append(t("expose.show.cert", days=i["certificate_days_left"]))
    if i["external"]:
        lines.append(t("expose.show.external"))
        lines += _external_lines(i["external"])
    return lines


# --- preflight ------------------------------------------------------------------------------------

def primary_ip() -> str:
    """The address this server would use to reach the outside. A UDP `connect` sends nothing."""
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return ""


def listening_ports(paths=("/proc/net/tcp", "/proc/net/tcp6")):
    """TCP ports something is listening on, or None when this system does not tell."""
    out, seen = set(), False
    for p in paths:
        try:
            with open(p, encoding="ascii") as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        seen = True
        for row in rows:
            parts = row.split()
            if len(parts) > 3 and parts[3] == "0A":
                out.add(int(parts[1].rsplit(":", 1)[1], 16))
    return out if seen else None


def _ufw_enabled(path: str = "/etc/ufw/ufw.conf"):
    try:
        with open(path, encoding="utf-8") as f:
            return bool(re.search(r"^ENABLED=yes", f.read(), re.M))
    except OSError:
        return None


def preflight(L: Layout | None = None) -> dict:
    """Facts for the access conversation (INSTALL-PANEL.md). Looks only; sends nothing anywhere."""
    from .preflight import _process_running
    ip = primary_ip()
    try:
        public = ipaddress.ip_address(ip).is_global
    except ValueError:
        public = None
    ports = listening_ports()
    cfg = panelctl._config(L) if L else {}
    port = cfg.get("port", panelctl.DEFAULT_PORT)
    software = {n: {"found": bool(shutil.which(n)), "running": _process_running(*PROCESS_NAMES[n])} for n in SOFTWARE}
    facts = {"address": ip, "address_is_public": public,
             "firewall": {"ufw": {"found": bool(shutil.which("ufw")) or _ufw_enabled() is not None, "enabled": _ufw_enabled()},
                          "firewalld": {"found": bool(shutil.which("firewall-cmd")),
                                        "state": units.service_state("firewalld") if shutil.which("firewall-cmd") else "unknown"}},
             "software": software,
             "port_80_in_use": None if ports is None else 80 in ports,
             "port_443_in_use": None if ports is None else 443 in ports,
             "panel_port": port,
             "panel_port_free": None if L and panelctl.is_installed(L) else panelctl._port_free(port),  # None: ours already
             "openssl": bool(shutil.which("openssl")), "domain": None}
    notes = []
    if public is False:
        notes.append("This server's own address is private. It may still be reachable through the provider's network; "
                     "ask the user how they connect to it.")
    if facts["port_80_in_use"] or facts["port_443_in_use"]:
        who = ", ".join(n for n in ("nginx", "caddy") if software[n]["running"]) or "another program"
        notes.append(f"Ports 80/443 are in use by {who}: for proxy mode add a site to it, do not install a second web server.")
    notes.append("A domain cannot be detected: ask whether the user has one and wants to use it.")
    if software["tailscale"]["running"]:
        notes.append("Tailscale is running: `tunnel` mode is the easy way to reach the panel from a phone.")
    return {"facts": facts, "notes": notes, "recommended": "local"}


# --- doctor ---------------------------------------------------------------------------------------

def _password_age_days(L: Layout):
    """None when there is no password, else whole days since it was set."""
    path = os.path.join(panelctl.data_dir(L), "panel.sqlite")
    if not os.path.isfile(path):
        return None
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
            rows = dict(db.execute("SELECT k, v FROM kv WHERE k IN ('password','password_set_at')").fetchall())
        return int((time.time() - float(rows.get("password_set_at", 0))) // 86400) if rows.get("password") else None
    except (sqlite3.Error, ValueError):
        return None


def issues(L: Layout) -> list:
    """The panel's lines for `aipb doctor` (and so for self-check). The texts hold no changing numbers or names,
    so self-check does not repeat the same problem as a new one every day."""
    if not panelctl.is_installed(L):
        return []
    out = []
    cfg = panelctl._config(L)
    mode, host = cfg.get("mode") or "local", cfg.get("host", "127.0.0.1")
    s = panelctl.status(L)
    if not s["running"] and not s["stopped_on_purpose"]:
        out.append("panel: installed but not running; run `aipb panel start` (runbook: references/panel.md)")
    if s["mode"] == "cron":
        try:
            markers = schedule.backend().markers()
            if not set(panelctl.MARKERS) <= set(markers):
                out.append("panel: a cron line that keeps it running is missing; uninstall and install the panel again")
        except AipbError:
            pass
    elif not os.path.isfile(os.path.join(units.user_unit_dir(), panelctl.UNIT)):
        out.append("panel: its systemd user unit is missing; uninstall and install the panel again")
    if host != "127.0.0.1" and mode != "direct":
        out.append("panel: set to listen beyond this server without direct mode; run `aipb panel expose set local`")
    if os.path.exists(os.path.join(panelctl.data_dir(L), "fallback")):
        out.append("panel: direct access could not start, it answers on this server only; see `aipb panel expose show`")
    if mode != "local":
        age = _password_age_days(L)
        if age is None:
            out.append("panel: reachable from outside and no password is set; run `aipb panel login-link`")
        elif age > PASSWORD_MAX_DAYS:
            out.append(f"panel: reachable from outside and the password is older than {PASSWORD_MAX_DAYS} days; "
                       "change it on the Account page")
    if mode == "direct":
        left = cert_days_left(cfg.get("tls_cert", ""))
        if left is None:
            out.append("panel: the certificate cannot be read; run `aipb panel expose set direct` again")
        elif left < 0:
            out.append("panel: the certificate has expired; run `aipb panel expose set direct` again")
        elif left < CERT_WARN_DAYS:
            out.append(f"panel: the certificate expires in less than {CERT_WARN_DAYS} days; "
                       "run `aipb panel expose set direct` again")
    if mode == "local" and externals(L):
        out.append("panel: outside access settings are still recorded although the panel is local; "
                   "see `aipb panel expose show`")
    from .manager import core_version
    if cfg.get("core_version") and cfg["core_version"] != core_version(L.core):
        out.append("panel: its files come from another core version; run `aipb panel update --from <folder>`")
    return out
