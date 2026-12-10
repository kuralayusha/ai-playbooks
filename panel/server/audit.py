"""The panel's audit record of changes (DESIGN.md 26.4, 26.8): who (session), when, from which IP, which action, which
target, and a masked before/after of non-secret values. Lives in panel.sqlite next to the sign-in lines that
`auth.Auth.audit` writes, and is shown together with them. A secret never reaches it: `secret.set` records only the key
name, every other value passes the secret masker, and long values are cut."""
from __future__ import annotations

import json

TABLE = """
CREATE TABLE IF NOT EXISTS audit_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, session TEXT NOT NULL, ip TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT NOT NULL, ok INTEGER NOT NULL, critical INTEGER NOT NULL,
    result TEXT NOT NULL, change TEXT NOT NULL);
"""
VALUE_MAX = 200
CHANGES_MAX = 20
KEEP = 5000  # rows; the oldest go first (the file is derived data, deletable)


def ensure(db) -> None:
    with db.lock:
        db.conn.executescript(TABLE)


def _cut(value, mask) -> str:
    text = "" if value is None else str(value)
    text = mask(text) if mask else text
    return text if len(text) <= VALUE_MAX else text[:VALUE_MAX] + "..."


def changes(pairs, mask=None) -> list:
    """[(what, before, after), ...] -> JSON-ready list with masked, shortened text."""
    return [{"what": str(w)[:60], "before": _cut(b, mask), "after": _cut(a, mask)} for w, b, a in list(pairs)[:CHANGES_MAX]]


def record(db, now: float, session: str, ip: str, action: str, target: str, ok: bool, critical: bool = False,
           result: str = "", change=None) -> None:
    db.run("INSERT INTO audit_actions(ts, session, ip, action, target, ok, critical, result, change) VALUES(?,?,?,?,?,?,?,?,?)",
           (now, (session or "")[:16], ip, action[:60], (target or "")[:80], 1 if ok else 0, 1 if critical else 0,
            result[:80], json.dumps(change or [], ensure_ascii=False)))
    n = db.one("SELECT COUNT(*) AS n FROM audit_actions")["n"]
    if n > KEEP + 200:
        db.run("DELETE FROM audit_actions WHERE id IN (SELECT id FROM audit_actions ORDER BY id LIMIT ?)", (n - KEEP,))


def recent(db, limit: int = 25, offset: int = 0, current_session: str = "") -> dict:
    """Newest first: panel actions and sign-in lines in one list. `kind` is "action" or "auth"."""
    rows = db.all(
        "SELECT * FROM (SELECT ts, session, ip, action, target, ok, critical, result, change, 'action' AS kind FROM audit_actions "
        "UNION ALL SELECT ts, session, ip, action, target, 1 AS ok, 0 AS critical, detail AS result, '[]' AS change, 'auth' AS kind FROM audit) "
        "ORDER BY ts DESC LIMIT ? OFFSET ?", (limit + 1, offset))
    out = []
    for r in rows[:limit]:
        try:
            ch = json.loads(r["change"])
        except ValueError:
            ch = []
        out.append({"ts": r["ts"], "session": r["session"], "mine": bool(current_session) and r["session"] == current_session[:16],
                    "ip": r["ip"], "action": r["action"], "target": r["target"], "ok": bool(r["ok"]),
                    "critical": bool(r["critical"]), "result": r["result"], "changes": ch, "kind": r["kind"]})
    return {"entries": out, "has_more": len(rows) > limit, "offset": offset, "limit": limit}
