"""Response headers, Host and Origin checks, and cleaning of text before it leaves the server (DESIGN.md 26.4, 26.10)."""
from __future__ import annotations

import re

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

COMMON_HEADERS = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"),
)

# C0 and C1 controls except tab and newline, and the bidirectional controls that can reorder text on screen.
_BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f؜‎‏‪-‮⁦-⁩]")


def clean_text(text: str) -> str:
    return _BAD.sub("", text)


def sanitize(value, mask):
    """Walk JSON-ready data: every string passes the secret masker and loses control and bidi characters."""
    if isinstance(value, str):
        return clean_text(mask(value))
    if isinstance(value, list):
        return [sanitize(v, mask) for v in value]
    if isinstance(value, dict):
        return {clean_text(str(k)): sanitize(v, mask) for k, v in value.items()}
    return value


def host_ok(host_header: str, allowed) -> bool:
    return bool(host_header) and host_header.strip().lower() in allowed


def _is_loopback_host(host: str) -> bool:
    return host.startswith(("127.0.0.1:", "localhost:", "[::1]:")) or host in ("127.0.0.1", "localhost", "[::1]")


def origin_ok(origin: str, allowed) -> bool:
    """Origin must be one of our own hosts. Plain http is accepted only for loopback names; any outside name has to
    come over https (a TLS proxy or tunnel in front shows https to the browser)."""
    if not origin or origin == "null":
        return False
    low = origin.lower()
    for scheme in ("http://", "https://"):
        if low.startswith(scheme):
            host = low[len(scheme):]
            return host in allowed and (scheme == "https://" or _is_loopback_host(host))
    return False


def strong_password_problem(password: str):
    """The stricter rule of direct mode, where anyone on the internet can try. None if fine, else a message key:
    14+ characters with 8+ different ones and three kinds (lower, upper, digit, other), or 20+ characters."""
    kinds = sum(bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^a-zA-Z0-9]"))
    if len(password) < 14 or len(set(password)) < 8 or (len(password) < 20 and kinds < 3):
        return "panel.auth.pw_strong"
    return None
