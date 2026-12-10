"""Password, sessions, one-time login links and login back-off (DESIGN.md 26.4). Stdlib only (hashlib.scrypt)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
LINK_TTL = 600                 # a login link lives 10 minutes and works once
SESSION_IDLE = 12 * 3600       # signed out after 12 hours without use
SESSION_ABSOLUTE = 7 * 86400   # and after 7 days whatever happens
LINK_PASSWORD_WINDOW = 900     # a session born from a login link may set a password without the old one for 15 min
BACKOFF_FREE = 3               # wrong attempts that cost nothing; then 2, 4, 8 ... seconds, at most 15 minutes
BACKOFF_MAX = 900
MIN_PASSWORD = 10
COMMON = {"password12", "1234567890", "passwordpassword", "qwertyuiop", "aipbpanel1", "letmein123"}


def _h(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32,
                        maxmem=64 * 1024 * 1024)
    b = lambda x: base64.b64encode(x).decode()  # noqa: E731
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b(salt)}${b(dk)}"


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(got, want)
    except (ValueError, TypeError):
        return False


def password_problem(password: str):
    """None if fine, else a message key (panel.auth.pw_*)."""
    if len(password) < MIN_PASSWORD:
        return "panel.auth.pw_short"
    if len(set(password)) < 4 or password.lower() in COMMON:
        return "panel.auth.pw_weak"
    return None


class Auth:
    def __init__(self, db, clock=time.time):
        self.db = db
        self.now = clock
        if not self.db.get("csrf_secret"):
            self.db.put("csrf_secret", secrets.token_hex(32))

    # --- password ---------------------------------------------------------------------------------
    def has_password(self) -> bool:
        return bool(self.db.get("password"))

    def set_password(self, password: str) -> None:
        self.db.put("password", hash_password(password))
        self.db.put("password_set_at", str(self.now()))

    def verify_password(self, password: str) -> bool:
        stored = self.db.get("password")
        if not stored:
            hash_password(password)  # same cost either way, so timing does not say whether a password exists
            return False
        return check_password(password, stored)

    # --- back-off ---------------------------------------------------------------------------------
    def wait_seconds(self, *keys: str) -> int:
        """Seconds the caller must still wait (0 = go ahead) for the worst of these keys."""
        now = self.now()
        worst = 0
        for k in keys:
            row = self.db.one("SELECT until FROM attempts WHERE key=?", (k,))
            if row and row["until"] > now:
                worst = max(worst, int(row["until"] - now) + 1)
        return worst

    def failed(self, *keys: str) -> None:
        now = self.now()
        for k in keys:
            row = self.db.one("SELECT fails FROM attempts WHERE key=?", (k,))
            fails = (row["fails"] if row else 0) + 1
            wait = 0 if fails <= BACKOFF_FREE else min(BACKOFF_MAX, 2 ** (fails - BACKOFF_FREE))
            self.db.run("INSERT INTO attempts(key, fails, until, last) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                        "fails=excluded.fails, until=excluded.until, last=excluded.last", (k, fails, now + wait, now))

    def succeeded(self, *keys: str) -> None:
        for k in keys:
            self.db.run("DELETE FROM attempts WHERE key=?", (k,))

    # --- one-time login links --------------------------------------------------------------------
    def new_link(self) -> str:
        token = secrets.token_urlsafe(32)
        now = self.now()
        self.db.run("DELETE FROM links WHERE expires < ? OR used = 1", (now - 3600,))
        self.db.run("INSERT INTO links(id_hash, created, expires, used) VALUES(?,?,?,0)", (_h(token), now, now + LINK_TTL))
        return token

    def use_link(self, token: str) -> bool:
        """True exactly once per valid, unexpired link."""
        with self.db.lock:
            row = self.db.one("SELECT used, expires FROM links WHERE id_hash=?", (_h(token or ""),))
            if not row or row["used"] or row["expires"] < self.now():
                return False
            self.db.run("UPDATE links SET used=1 WHERE id_hash=?", (_h(token),))
            return True

    # --- sessions ---------------------------------------------------------------------------------
    def new_session(self, ip: str, agent: str, via_link: bool = False) -> str:
        sid = secrets.token_urlsafe(32)  # 256 bits
        now = self.now()
        self.db.run("DELETE FROM sessions WHERE expires < ?", (now,))
        self.db.run("INSERT INTO sessions(id_hash, created, last_seen, expires, ip, agent, via_link) VALUES(?,?,?,?,?,?,?)",
                    (_h(sid), now, now, now + SESSION_ABSOLUTE, ip, agent[:120], 1 if via_link else 0))
        return sid

    def session(self, sid: str):
        """The live session row for this cookie value, or None (unknown, expired or idle too long)."""
        if not sid or len(sid) > 200:
            return None
        row = self.db.one("SELECT * FROM sessions WHERE id_hash=?", (_h(sid),))
        if not row:
            return None
        now = self.now()
        if row["expires"] < now or row["last_seen"] + SESSION_IDLE < now:
            self.db.run("DELETE FROM sessions WHERE id_hash=?", (row["id_hash"],))
            return None
        if now - row["last_seen"] > 60:
            self.db.run("UPDATE sessions SET last_seen=? WHERE id_hash=?", (now, row["id_hash"]))
        return row

    def end_session(self, id_hash: str) -> bool:
        cur = self.db.run("DELETE FROM sessions WHERE id_hash=?", (id_hash,))
        return cur.rowcount > 0

    def end_others(self, keep_hash: str) -> int:
        return self.db.run("DELETE FROM sessions WHERE id_hash<>?", (keep_hash,)).rowcount

    def list_sessions(self, current_hash: str) -> list:
        rows = self.db.all("SELECT id_hash, created, last_seen, ip, agent FROM sessions WHERE expires>? ORDER BY last_seen DESC",
                           (self.now(),))
        return [{"id": r["id_hash"][:16], "created": r["created"], "last_seen": r["last_seen"], "ip": r["ip"],
                 "agent": r["agent"], "current": r["id_hash"] == current_hash} for r in rows]

    def revoke_by_short(self, short: str, current_hash: str) -> bool:
        row = self.db.one("SELECT id_hash FROM sessions WHERE substr(id_hash,1,16)=? AND id_hash<>?", (short[:16], current_hash))
        return bool(row) and self.end_session(row["id_hash"])

    # --- CSRF -------------------------------------------------------------------------------------
    def csrf_token(self, id_hash: str) -> str:
        key = bytes.fromhex(self.db.get("csrf_secret"))
        return hmac.new(key, ("csrf:" + id_hash).encode(), hashlib.sha256).hexdigest()

    def csrf_ok(self, id_hash: str, given: str) -> bool:
        return bool(given) and hmac.compare_digest(self.csrf_token(id_hash), given)

    # --- audit ------------------------------------------------------------------------------------
    def audit(self, session_hash: str, ip: str, action: str, target: str = "", detail: str = "") -> None:
        """One line per change or sign-in. Never a password, a token or a secret value."""
        self.db.run("INSERT INTO audit(ts, session, ip, action, target, detail) VALUES(?,?,?,?,?,?)",
                    (self.now(), (session_hash or "")[:16], ip, action, target[:80], detail[:200]))
