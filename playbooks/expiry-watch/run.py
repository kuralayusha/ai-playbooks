"""Expiry watch: warn before HTTPS certificates, domain registrations and manual dates run out.

Run by `aipb run expiry-watch` (cron, once a day). Standard library only, no AI. Environment from aipb:
AIPB_CONFIG, AIPB_STATE, AIPB_DATA. Test hooks: EXPIRY_NOW (epoch seconds, replaces the clock),
EXPIRY_RDAP_BASE (replaces https://rdap.org).

Each item (a host, a domain, a manual date) has a state: the expiry date last seen and the smallest
WARN_DAYS step already announced. A warning is sent once per step; a changed date (renewed) starts over.
A warning counts as announced only after a channel accepted it, so a failed delivery is retried next run.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "ai-playbooks-expiry-watch/0.1 (+https://github.com/ai-playbooks)"
RDAP_BASE = "https://rdap.org"
MAX_ITEMS = 50
TIMEOUT = 15                    # seconds per network step
FAILS_BEFORE_ALERT = 3          # days in a row a check must fail before "I can't check this"
RENEW_COOLDOWN = 24 * 3600
ICANN_LOOKUP = "https://lookup.icann.org/en/lookup?name="

DEFAULTS = {"HOSTS": "", "DOMAINS": "", "MANUAL": "", "WARN_DAYS": "30,14,7,3,1", "CERTBOT_RENEW": "off", "HISTORY": "none"}

# The only commands this playbook ever runs (DESIGN.md section 3, level 1 and 2). Anything else is refused.
DIAGNOSTICS = (("systemctl", "list-timers", "--no-pager", "--all"), ("certbot", "certificates"))
REMEDIATIONS = (("certbot", "renew", "--quiet"),)


_T = None


def t(key: str, **values) -> str:
    """User-facing text in the user's language (messages/en.json, messages/<lang>.json, messages.json)."""
    global _T
    if _T is None:
        try:
            from aipb import i18n
            _T = i18n.load() if os.environ.get("AIPB_PLAYBOOK_DIR") else i18n.load(os.path.dirname(os.path.abspath(__file__)))
        except Exception:  # run outside aipb: English text from the catalog, with the user's own wording on top
            _T = _Catalog(os.path.dirname(os.path.abspath(__file__)))
    return _T(key, **values)


def _user_catalog() -> dict:
    """The user's own wording: messages.json in the playbook folder (it survives updates)."""
    root = os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(root, "messages.json"), encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class _Catalog:
    """Minimal stand-in for aipb.i18n when the core library cannot be imported."""

    def __init__(self, here: str):
        self.data = {}
        try:
            with open(os.path.join(here, "messages", "en.json"), encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError, AttributeError):
            pass
        self.data.update(_user_catalog())

    def __call__(self, key: str, **values) -> str:
        try:
            return self.data[key].format(**values)
        except (KeyError, IndexError, ValueError):
            return self.data.get(key, key)


class ConfigError(Exception):
    pass


# --- config --------------------------------------------------------------------------------------

def read_env(path: str) -> dict:
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


def split_list(spec: str) -> list:
    return [p.strip() for p in (spec or "").replace("\n", ",").split(",") if p.strip()]


def parse_hosts(spec: str) -> list:
    """'example.com, mail.example.com:993' -> [('example.com', 443), ('mail.example.com', 993)]."""
    out = []
    for h in split_list(spec):
        h = re.sub(r"^[a-z]+://", "", h, flags=re.I).split("/")[0]
        host, port = h, 443
        if h.startswith("[") and "]" in h:                     # [::1]:8443
            host, _, rest = h[1:].partition("]")
            port = rest[1:] if rest.startswith(":") else 443
        elif h.count(":") == 1:
            host, _, port = h.partition(":")
        try:
            port = int(port)
        except ValueError:
            raise ConfigError(f"HOSTS entry {h!r}: the part after ':' must be a port number, e.g. example.com:993.")
        if not host or not 1 <= port <= 65535:
            raise ConfigError(f"HOSTS entry {h!r} is not valid. Use e.g. example.com or example.com:993.")
        if (host.lower(), port) not in out:
            out.append((host.lower(), port))
    return out


def parse_domains(spec: str) -> list:
    out = []
    for d in split_list(spec):
        d = re.sub(r"^[a-z]+://", "", d, flags=re.I).split("/")[0].strip(".").lower()
        if not re.fullmatch(r"[a-z0-9._-]+\.[a-z0-9-]{2,}", d) and not re.fullmatch(r"[a-z0-9._-]+\.xn--[a-z0-9-]+", d):
            raise ConfigError(f"DOMAINS entry {d!r} is not a domain name. Use e.g. example.com (no https://, no path).")
        if d not in out:
            out.append(d)
    return out


def parse_manual(spec: str) -> list:
    """'GitHub token=2027-03-01, passport=2029-08-15' -> [('GitHub token', date), ('passport', date)]."""
    out = []
    for part in split_list(spec):
        name, eq, day = part.rpartition("=")
        name, day = name.strip(), day.strip()
        if not eq or not name:
            raise ConfigError(f"MANUAL entry {part!r} must look like name=YYYY-MM-DD, e.g. passport=2029-08-15.")
        try:
            when = datetime.date.fromisoformat(day)
        except ValueError:
            raise ConfigError(f"MANUAL entry {part!r}: {day!r} is not a date. Use YYYY-MM-DD, e.g. 2027-03-01.")
        if name in [n for n, _ in out]:
            raise ConfigError(f"MANUAL has the name {name!r} twice.")
        out.append((name, when))
    return out


def parse_warn_days(spec: str) -> list:
    try:
        days = sorted({int(p) for p in split_list(spec)}, reverse=True)
    except ValueError:
        raise ConfigError(f"WARN_DAYS must be whole numbers like 30,14,7,3,1, got {spec!r}.")
    if not days or days[-1] < 0 or days[0] > 3650:
        raise ConfigError("WARN_DAYS needs at least one number between 0 and 3650, e.g. 30,14,7,3,1.")
    return days


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set expiry-watch ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("expiry-watch")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(cfg: dict) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in cfg.items() if v != ""}}
    channels = route_channels()
    hosts, domains, manual = parse_hosts(cfg["HOSTS"]), parse_domains(cfg["DOMAINS"]), parse_manual(cfg["MANUAL"])
    total = len(hosts) + len(domains) + len(manual)
    if total == 0:
        raise ConfigError("Nothing to watch: fill at least one of HOSTS, DOMAINS or MANUAL.")
    if total > MAX_ITEMS:
        raise ConfigError(f"{total} items; at most {MAX_ITEMS} are supported by one install.")
    return {"hosts": hosts, "domains": domains, "manual": manual, "channels": channels,
            "warn": parse_warn_days(cfg["WARN_DAYS"]),
            "renew": cfg["CERTBOT_RENEW"].strip().lower() in ("on", "yes", "true", "1"),
            "history": cfg["HISTORY"] if cfg["HISTORY"] in ("none", "summary", "full") else "none"}


# --- time ----------------------------------------------------------------------------------------

def utc_text(ts: float, with_time: bool) -> str:
    d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    return d.strftime("%Y-%m-%d %H:%M UTC") if with_time else d.strftime("%Y-%m-%d")


def parse_iso_time(text: str) -> float:
    """RDAP dates like 2027-05-01T12:00:00Z, ...00.123Z or ...+03:00 -> epoch seconds."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?$",
                 text.strip())
    if not m:
        raise ValueError(f"unreadable date {text!r}")
    y, mo, d, hh, mm, ss, tz = m.groups()
    dt = datetime.datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0),
                           tzinfo=datetime.timezone.utc)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        dt -= sign * datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return dt.timestamp()


def days_from_ts(expiry: float, now: float) -> int:
    return int((expiry - now) // 86400)       # negative = already expired


def plural_days(n: int) -> str:
    return t("days.one" if n == 1 else "days.many", n=n)


def when_text(days: int) -> str:
    if days < 0:
        return t("when.expired", days=plural_days(-days))
    if days == 0:
        return t("when.today")
    return t("when.future", days=plural_days(days))


# --- TLS -----------------------------------------------------------------------------------------

def _der(buf: bytes, pos: int):
    """Read one DER element header: returns (tag, content_start, content_end)."""
    tag, first = buf[pos], buf[pos + 1]
    if first & 0x80:
        n = first & 0x7F
        length, start = int.from_bytes(buf[pos + 2:pos + 2 + n], "big"), pos + 2 + n
    else:
        length, start = first, pos + 2
    return tag, start, start + length


def not_after_from_der(der: bytes) -> float:
    """notAfter of an X.509 certificate, read straight from the DER bytes (the standard library only
    exposes it for certificates that passed verification)."""
    _, start, _ = _der(der, 0)                       # Certificate
    _, pos, end = _der(der, start)                   # tbsCertificate
    tag, s, e = _der(der, pos)
    if tag == 0xA0:                                  # optional [0] version
        pos = e
    for _ in range(3):                               # serial, signature algorithm, issuer
        _, _, pos = _der(der, pos)
    _, vstart, _ = _der(der, pos)                    # validity
    _, _, after_start = _der(der, vstart)            # skip notBefore
    tag, s, e = _der(der, after_start)               # notAfter
    text = der[s:e].decode("ascii")
    if tag == 0x17:                                  # UTCTime YYMMDDHHMMSSZ
        yy = int(text[:2])
        text = ("19" if yy >= 50 else "20") + text
    return datetime.datetime(int(text[0:4]), int(text[4:6]), int(text[6:8]), int(text[8:10]), int(text[10:12]),
                             int(text[12:14]), tzinfo=datetime.timezone.utc).timestamp()


def _handshake(host: str, port: int, ctx: ssl.SSLContext, want_der: bool):
    with socket.create_connection((host, port), timeout=TIMEOUT) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as s:
            if want_der:
                return not_after_from_der(s.getpeercert(binary_form=True))
            return ssl.cert_time_to_seconds(s.getpeercert()["notAfter"])


def explain_verify_error(e: ssl.SSLCertVerificationError, host: str) -> tuple:
    """-> (expired, problem sentence or '', fix hint wanted). Expiry itself is reported through the date."""
    code, detail = getattr(e, "verify_code", 0), (getattr(e, "verify_message", "") or str(e)).rstrip(".")
    if code == 10 or "expired" in detail.lower():
        return True, "", False
    if code in (18, 19) or "self-signed" in detail.lower() or "self signed" in detail.lower():
        return False, t("tls.self_signed", host=host), True
    if code in (20, 21) or "issuer" in detail.lower():
        return False, t("tls.chain", host=host), True
    if code in (62, 64) or "hostname" in detail.lower() or "ip address mismatch" in detail.lower():
        return False, t("tls.name_mismatch", host=host, detail=detail), False
    if code == 9:
        return False, t("tls.not_yet", host=host, detail=detail), False
    return False, t("tls.untrusted", host=host, detail=detail), False


def describe_net_error(exc: BaseException, host: str, port: int) -> str:
    if isinstance(exc, socket.gaierror):
        return t("net.dns", host=host)
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return t("net.timeout", host=host, port=port, seconds=TIMEOUT)
    if isinstance(exc, ConnectionRefusedError):
        return t("net.refused", host=host, port=port)
    if isinstance(exc, ssl.SSLError):
        return t("net.ssl", host=host, port=port, reason=getattr(exc, "reason", None) or exc)
    return t("net.other", host=host, port=port, error=exc)


def check_tls(host: str, port: int) -> dict:
    """-> {ok, expiry (epoch)|None, problem, error}."""
    res = {"ok": False, "expiry": None, "problem": "", "problem_hint": False, "error": ""}
    try:
        res["expiry"] = _handshake(host, port, ssl.create_default_context(), False)
        res["ok"] = True
        return res
    except ssl.SSLCertVerificationError as e:
        expired, problem, hint = explain_verify_error(e, host)
        res["problem"], res["problem_hint"] = problem, hint
    except (OSError, ssl.SSLError) as e:
        res["error"] = describe_net_error(e, host, port)
        return res
    # The certificate failed verification (expired, untrusted, ...): read the date anyway, without trusting it.
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        res["expiry"] = _handshake(host, port, ctx, True)
        res["ok"] = True
    except Exception as e:
        res["error"] = describe_net_error(e, host, port) if isinstance(e, (OSError, ssl.SSLError)) \
            else t("tls.unreadable", host=host, error=e)
    return res


# --- RDAP ----------------------------------------------------------------------------------------

def check_rdap(domain: str, base: str) -> dict:
    """-> {ok, expiry, registrar, notice, error}. notice = 'nothing to look up' (not a failure)."""
    res = {"ok": False, "expiry": None, "registrar": "", "notice": "", "error": ""}
    if domain.endswith(".tr"):
        res["notice"] = t("rdap.tr", domain=domain)
        return res
    url = f"{base.rstrip('/')}/domain/{urllib.parse.quote(domain)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rdap+json, application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:      # redirects (rdap.org -> registry) are followed
            data = json.loads(r.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            tld = domain.rsplit(".", 1)[-1]
            res["notice"] = t("rdap.not_found", domain=domain, tld=tld)
        else:
            res["error"] = t("rdap.http", domain=domain, code=e.code)
        return res
    except Exception as e:
        res["error"] = t("rdap.failed", domain=domain, error=getattr(e, "reason", e))
        return res
    for ev in data.get("events", []) if isinstance(data, dict) else []:
        if str(ev.get("eventAction", "")).lower() == "expiration" and ev.get("eventDate"):
            try:
                res["expiry"] = parse_iso_time(ev["eventDate"])
            except ValueError as e:
                res["error"] = t("rdap.bad_date", domain=domain, error=e)
                return res
    for ent in data.get("entities", []) if isinstance(data, dict) else []:
        if "registrar" in ent.get("roles", []):
            try:
                for row in ent["vcardArray"][1]:
                    if row[0] == "fn":
                        res["registrar"] = str(row[3])
            except (KeyError, IndexError, TypeError):
                pass
    if res["expiry"] is None:
        res["notice"] = t("rdap.no_expiry", domain=domain)
        return res
    res["ok"] = True
    return res


# --- certbot (read-only checks, and the one allowed repair) --------------------------------------

def sudo_prefix() -> list:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    return ["sudo", "-n"] if shutil.which("sudo") else []


def run_allowed(argv: tuple, repair: bool = False, timeout: int = 120):
    """Run one command from the allowlist; anything else is a bug and raises. -> (rc, output) or (None, reason)."""
    if argv not in (REMEDIATIONS if repair else DIAGNOSTICS):
        raise ValueError(f"command not allowed: {argv}")
    if shutil.which(argv[0]) is None:
        return None, t("run.not_installed", cmd=argv[0])
    cmd = (sudo_prefix() if argv[0] == "certbot" else []) + list(argv)
    env = dict(os.environ, PATH=os.environ.get("PATH", "") + ":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, t("run.failed", cmd=argv[0], error=e.__class__.__name__)
    return r.returncode, (r.stdout + r.stderr)


class Server:
    """What this server tells us about certificate renewal. Looked up lazily, once per run."""

    def __init__(self):
        self._auto = None
        self._managed = None

    def auto_renew(self) -> str:
        """'' if no sign of automatic renewal, else a short description of what was found."""
        if self._auto is None:
            found = ""
            rc, out = run_allowed(DIAGNOSTICS[0])
            if rc == 0 and re.search(r"certbot|acme|lego|renew", out, re.I):
                found = t("auto.timer")
            elif any(os.path.exists(p) for p in ("/etc/cron.d/certbot", "/etc/letsencrypt/renewal-hooks")) \
                    and shutil.which("certbot"):
                found = t("auto.cron")
            self._auto = found
        return self._auto

    def managed_names(self) -> set:
        """Names certbot manages here (from `certbot certificates`, read-only; empty if not readable)."""
        if self._managed is None:
            self._managed = set()
            rc, out = run_allowed(DIAGNOSTICS[1])
            if rc == 0:
                for line in out.splitlines():
                    if line.strip().startswith("Domains:"):
                        self._managed |= {d.lower() for d in line.split(":", 1)[1].split()}
        return self._managed

    def is_local(self, host: str) -> bool:
        if host.lower() in self.managed_names():
            return True
        try:
            addrs = {a[4][0] for a in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
        except OSError:
            return False
        for a in addrs:
            fam = socket.AF_INET6 if ":" in a else socket.AF_INET
            try:
                with socket.socket(fam, socket.SOCK_STREAM) as s:   # bind works only for addresses this machine owns
                    s.bind((a, 0))
                return True
            except OSError:
                continue
        return False


# --- messages ------------------------------------------------------------------------------------

def severity_for(days: int) -> str:
    return "critical" if days <= 3 else "warning"


def tls_todo(host: str, local: bool, auto: str, days: int) -> str:
    if not local:
        return t("todo.tls.remote", host=host)
    if auto:
        return t("todo.tls.auto_late" if days <= 14 else "todo.tls.auto", auto=auto)
    return t("todo.tls.none")


def what_text(item: dict) -> str:
    return t({"tls": "what.tls", "domain": "what.domain", "manual": "what.manual"}[item["kind"]], name=item["name"])


def band_message(item: dict, days: int, expiry_text: str, todo: str, extra: str = "") -> tuple:
    """-> (severity, title, body)."""
    sev = severity_for(days)
    kind = item["kind"]
    what = what_text(item)
    if days < 0:
        title = t("band.title.expired", what=what)
        consequence = t(f"band.consequence.expired.{kind}")
    else:
        title = t("band.title.left", what=what, left=plural_days(days) if days else t("days.less"))
        consequence = t(f"band.consequence.{kind}")
    head = t("band.head", what=what, when=when_text(days), date=expiry_text)
    body = "\n\n".join(p for p in (head + " " + consequence, extra, todo) if p)
    return sev, title, body


def domain_todo(domain: str, registrar: str) -> str:
    who = t("todo.domain.who_known", registrar=registrar) if registrar else \
        t("todo.domain.who_unknown", url=ICANN_LOOKUP + domain)
    return t("todo.domain", who=who)


def manual_todo() -> str:
    return t("todo.manual")


# --- state ---------------------------------------------------------------------------------------

def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and isinstance(st.get("items"), dict):
            return st
    except (FileNotFoundError, ValueError):
        pass
    return {"version": 1, "items": {}}


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def fresh() -> dict:
    return {"expiry_id": None, "alerted": None, "renewed_pending": False, "problem_sent": "",
            "fail_days": 0, "fail_sent": False, "notice_sent": "", "last_attempt": None, "last_days": None}


def due_band(days: int, warn: list):
    """The most urgent WARN_DAYS step already crossed (-1 = expired), or None if still before the first one."""
    if days < 0:
        return -1
    crossed = [t for t in warn if days <= t]
    return min(crossed) if crossed else None


# --- one item ------------------------------------------------------------------------------------

def decide(item: dict, s: dict, res: dict, conf: dict, now: float, server: Server, attempt=None) -> list:
    """Update one item's state from a check result. -> [(kind, severity, title, body, link)] to deliver.
    State that says 'announced' is only written by ack() after a channel accepted the message."""
    out = []
    kind, name = item["kind"], item["name"]
    attempt_ok, attempt_note = attempt if attempt else (False, "")
    if res.get("notice"):                                            # nothing to look up: say so once
        s["fail_days"] = 0
        if s["notice_sent"] != res["notice"]:
            out.append(("notice", "warning", t("notice.title", name=name), res["notice"], ""))
        return out
    if not res["ok"]:                                                # a failed check is only news after a few days
        s["fail_days"] += 1
        if s["fail_days"] >= FAILS_BEFORE_ALERT and not s["fail_sent"]:
            out.append(("unreachable", "warning", t("unreachable.title", name=name),
                        t("unreachable.body", error=res["error"], n=s["fail_days"]), ""))
        return out
    s["fail_days"], s["fail_sent"] = 0, False

    days, expiry_text, expiry_id = res["days"], res["text"], res["expiry_id"]
    s["last_days"] = days
    if s["expiry_id"] is not None and s["expiry_id"] != expiry_id:    # the date changed: renewed (or replaced)
        if s["alerted"] is not None:
            s["renewed_pending"] = True
        s["alerted"] = None
    s["expiry_id"] = expiry_id

    if s["renewed_pending"]:
        out.append(("renewed", "resolved", t("renewed.title", what=what_text(item)),
                    t("renewed.body", what=what_text(item), date=expiry_text, days=plural_days(max(days, 0)))
                    + (f"\n{attempt_note}" if attempt_note else ""), ""))
        attempt_note = ""

    problem = res.get("problem", "")
    if problem and problem != s["problem_sent"]:
        out.append(("problem", "critical", t("problem.title", name=name),
                    problem + (" " + t("problem.hint") if res.get("problem_hint") else ""), ""))
    elif not problem and s["problem_sent"]:
        out.append(("problem_gone", "resolved", t("problem_gone.title", name=name),
                    t("problem_gone.body", name=name), ""))

    band = due_band(days, conf["warn"])
    if band is not None and (s["alerted"] is None or band < s["alerted"]):
        if kind == "tls":
            todo = tls_todo(item["host"], res.get("local", False), res.get("auto", ""), days)
        elif kind == "domain":
            todo = domain_todo(item["name"], res.get("registrar", ""))
        else:
            todo = manual_todo()
        sev, title, body = band_message(item, days, expiry_text, todo, attempt_note)
        link = ICANN_LOOKUP + item["name"] if kind == "domain" else ""
        out.append((f"band:{band}", sev, title, body, link))
    elif attempt_note and not any(k == "renewed" for k, *_ in out):
        sev = "resolved" if attempt_ok else severity_for(days)
        out.append(("attempt", sev, t("attempt.title", name=name), attempt_note, ""))
    return out


def ack(s: dict, kind: str, res: dict, message: str = "") -> None:
    """A channel accepted the message: remember it was announced."""
    if kind.startswith("band:"):
        band = int(kind.split(":", 1)[1])
        s["alerted"] = band if s["alerted"] is None else min(s["alerted"], band)
    elif kind == "renewed":
        s["renewed_pending"] = False
    elif kind == "problem":
        s["problem_sent"] = res.get("problem", "")
    elif kind == "problem_gone":
        s["problem_sent"] = ""
    elif kind == "notice":
        s["notice_sent"] = res.get("notice", "")
    elif kind == "unreachable":
        s["fail_sent"] = True


# --- running -------------------------------------------------------------------------------------

def build_items(conf: dict) -> list:
    items = []
    for host, port in conf["hosts"]:
        name = host if port == 443 else f"{host}:{port}"
        items.append({"key": f"tls:{host}:{port}", "kind": "tls", "name": name, "host": host, "port": port})
    for d in conf["domains"]:
        items.append({"key": f"domain:{d}", "kind": "domain", "name": d})
    for n, when in conf["manual"]:
        items.append({"key": f"manual:{n}", "kind": "manual", "name": n, "date": when})
    return items


def run_check(item: dict, now: float, server: Server, rdap_base: str) -> dict:
    kind = item["kind"]
    if kind == "manual":
        today = datetime.datetime.fromtimestamp(now).date()
        days = (item["date"] - today).days
        return {"ok": True, "days": days, "text": item["date"].isoformat(), "expiry_id": item["date"].isoformat()}
    res = check_tls(item["host"], item["port"]) if kind == "tls" else check_rdap(item["name"], rdap_base)
    if res["ok"]:
        res["days"] = days_from_ts(res["expiry"], now)
        res["text"] = utc_text(res["expiry"], kind == "tls")
        res["expiry_id"] = utc_text(res["expiry"], True)
    return res


def try_renew(conf: dict, items: list, results: dict, state: dict, server: Server, now: float) -> dict:
    """The one repair. Only with CERTBOT_RENEW=on, only for certificates of this server inside the first
    WARN_DAYS step, at most once per 24 h per certificate, one `certbot renew --quiet` per run.
    -> {item key: (renewed, plain-words note)}."""
    if not conf["renew"]:
        return {}
    first = max(conf["warn"])
    due = []
    for it in items:
        r = results[it["key"]]
        if it["kind"] != "tls" or not r["ok"] or r["days"] > first:
            continue
        last = state[it["key"]].get("last_attempt")
        if last is not None and now - last < RENEW_COOLDOWN:
            continue
        if server.is_local(it["host"]):
            due.append(it)
    if not due:
        return {}
    for it in due:
        state[it["key"]]["last_attempt"] = now
    rc, out = run_allowed(REMEDIATIONS[0], repair=True)
    tail = " ".join((out or "").split())[-300:]
    notes = {}
    for it in due:
        before = results[it["key"]]
        again = run_check(it, now, server, "")
        if again["ok"] and again["expiry_id"] != before["expiry_id"]:
            results[it["key"]] = {**again, "local": True, "auto": before.get("auto", "")}
            notes[it["key"]] = (True, t("renew.ok", date=again["text"]))
        else:
            why = t("renew.why.error", tail=tail) if rc not in (0, None) else \
                (t("renew.why.nostart", output=out) if rc is None else t("renew.why.nochange"))
            notes[it["key"]] = (False, t("renew.fail", why=why))
    return notes


def write_history(ddir: str, mode: str, now: float, rows: list) -> None:
    if mode == "none" or not ddir or not rows:
        return
    day = datetime.datetime.fromtimestamp(now).date().isoformat()
    at = datetime.datetime.fromtimestamp(now).astimezone().replace(microsecond=0).isoformat()
    lines = ""
    for it, r in rows:
        row = {"at": at, "kind": it["kind"], "name": it["name"], "ok": r["ok"] or bool(r.get("notice")),
               "expiry": r.get("expiry_id"), "days_left": r.get("days")}
        if mode == "full" and (r.get("error") or r.get("notice") or r.get("problem")):
            row["error"] = r.get("error") or r.get("notice") or r.get("problem")
        lines += json.dumps(row, ensure_ascii=False) + "\n"
    os.makedirs(ddir, exist_ok=True)
    fd = os.open(os.path.join(ddir, f"{day}.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, lines.encode("utf-8"))
    finally:
        os.close(fd)


def _delivered(result) -> bool:
    """A channel result that counts as accepted: 'ok', or 'held' (quiet hours keep it for the digest)."""
    return result in ("ok", "held")


def send(conf: dict, title: str, body: str, severity: str, link: str) -> bool:
    try:
        from aipb import notify
        res = notify.send(conf["channels"], title, body, severity, link=link, source="expiry-watch")
    except Exception as e:
        print(f"notify failed: {getattr(e, 'message', e)}")
        return False
    print("notify", severity, res)
    return any(_delivered(v) for v in res.values())


def summarize(conf: dict, items: list, results: dict, state: dict) -> tuple:
    """(status, one line) for aipb status. summary.py carries no structured data (status + line only), so the
    upcoming dates are in the line: the next expiry and how many are inside the warning window."""
    window = max(conf["warn"])
    live = [(results[it["key"]]["days"], it["name"], results[it["key"]]["text"]) for it in items
            if results[it["key"]]["ok"] and not results[it["key"]].get("notice")]
    unreadable = sum(1 for it in items if state[it["key"]]["fail_days"] >= FAILS_BEFORE_ALERT)
    if not live:
        return "unknown", t("summary.none") if not items else t("summary.unreadable", n=len(items))
    live.sort()
    days, name, date = live[0]
    inside = sum(1 for d, *_ in live if d <= window)
    line = t("summary.next", name=name, date=date.split(" ")[0], when=when_text(days), n=inside, window=window)
    if unreadable:
        line += t("summary.unreadable_extra", n=unreadable)
    if severity_for(days) == "critical":
        return "problem", line
    return ("warn" if inside or unreadable else "ok"), line


def write_summary(status: str, line: str) -> None:
    try:
        from aipb import summary
        summary.write(status, line)
    except Exception as e:
        print("summary not written:", e.__class__.__name__, e)


def main() -> int:
    now = float(os.environ["EXPIRY_NOW"]) if os.environ.get("EXPIRY_NOW") else time.time()
    try:
        conf = load_config(read_env(os.environ["AIPB_CONFIG"]))
    except ConfigError as e:
        print(f"config error: {e}")
        return 1
    rdap_base = os.environ.get("EXPIRY_RDAP_BASE") or RDAP_BASE
    state_path = os.environ["AIPB_STATE"]
    st = load_state(state_path)
    items = build_items(conf)
    state = {it["key"]: {**fresh(), **st["items"].get(it["key"], {})} for it in items}   # drops removed items
    st["items"] = state
    server = Server()

    results = {it["key"]: run_check(it, now, server, rdap_base) for it in items}
    for it in items:
        r = results[it["key"]]
        if it["kind"] == "tls" and r["ok"]:
            r["local"] = server.is_local(it["host"])
            r["auto"] = server.auto_renew() if r["local"] else ""
    notes = try_renew(conf, items, results, state, server, now)

    messages = []
    for it in items:
        r = results[it["key"]]
        line = (f"OK   {it['name']} ({it['kind']}) {when_text(r['days'])} [{r['text']}]" if r["ok"] else
                f"INFO {it['name']} ({it['kind']}) {r.get('notice')}" if r.get("notice") else
                f"FAIL {it['name']} ({it['kind']}) {r['error']}")
        if r.get("problem"):
            line += f" PROBLEM: {r['problem']}"
        print(line)
        for kind, sev, title, body, link in decide(it, state[it["key"]], r, conf, now, server, notes.get(it["key"])):
            messages.append((it, kind, sev, title, body, link))
    save_state(state_path, st)        # attempts and counters are safe even if sending fails below

    rc = 0
    for it, kind, sev, title, body, link in messages:
        if send(conf, title, body, sev, link):
            ack(state[it["key"]], kind, results[it["key"]])
        else:
            rc = 2                    # not acknowledged: the same message is built again on the next run
    save_state(state_path, st)
    write_summary(*summarize(conf, items, results, state))
    write_history(os.environ.get("AIPB_DATA", ""), conf["history"], now, [(it, results[it["key"]]) for it in items])
    return rc


if __name__ == "__main__":
    sys.exit(main())
