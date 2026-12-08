"""Knowledge base: per-server notes about problems and their fixes; see DESIGN.md §10.

  <root>/knowledge/INDEX.md      one line per entry: `- <symptom> → <slug>.md (count N)`
  <root>/knowledge/<slug>.md     a fixed header (below) followed by optional free notes

The header is `---` delimited `key: value` lines. Values are one line; line breaks are stored as `\\n`.
`report()` turns an entry into an anonymized issue text. aipb never posts it anywhere.
"""
from __future__ import annotations

import datetime
import os
import platform
import re
import socket

from .layout import Layout
from .util import AipbError, atomic_write, file_lock, read_env

FIELDS = ("symptom", "environment", "cause", "fix", "verified", "first_seen", "last_seen", "count")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")
INDEX_HEADER = "# Knowledge index\n\nOne line per entry: `symptom → file`. See DESIGN.md §10.\n"
STOPWORDS = {"the", "and", "for", "with", "not", "was", "are", "has", "had", "but", "from", "this", "that",
             "into", "when", "error", "failed", "fails", "cannot", "could", "does", "did", "after", "while"}


def _layout(root: str | None) -> Layout:
    if root:
        return Layout(root)
    from .manager import require_root  # late import: manager may import kb (gc)
    return require_root()


def _today() -> str:
    return datetime.date.today().isoformat()


def _esc(v) -> str:
    return str(v).replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n")


def _unesc(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), v)


def _check_slug(slug: str) -> str:
    if not SLUG_RE.match(slug or "") or slug.lower() == "index":
        raise AipbError(f"Invalid knowledge slug: {slug!r}",
                        "Use 2-61 chars of a-z, 0-9 and '-', e.g. smtp-port-blocked.")
    return slug


# --- reading and writing entries ----------------------------------------------------------------

def _parse(path: str) -> dict:
    """Lenient: reads the header, and also `key: value` lines from hand-written entries."""
    e = {}
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for line in text.splitlines():
        m = re.match(r"^(symptom|environment|cause|fix|verified|first_seen|last_seen|count|date):\s*(.*)$", line)
        if m and m.group(1) not in e:
            e[m.group(1)] = _unesc(m.group(2).strip())
    if "date" in e:
        e.setdefault("first_seen", e["date"])
        e.setdefault("last_seen", e.pop("date"))
    e["verified"] = str(e.get("verified", "")).lower() in ("yes", "true", "1")
    try:
        e["count"] = max(1, int(e.get("count", 1)))
    except ValueError:
        e["count"] = 1
    e.setdefault("first_seen", "")
    e.setdefault("last_seen", e["first_seen"])
    for k in ("symptom", "environment", "cause", "fix"):
        e.setdefault(k, "")
    if text.startswith("---\n"):
        parts = text.split("\n---\n", 1)
        e["notes"] = parts[1] if len(parts) == 2 else ""
    else:
        e["notes"] = text  # hand-written entry: keep its text below the new header
    return e


def _render(e: dict) -> str:
    head = ["---"]
    for k in FIELDS:
        v = e.get(k, "")
        if k == "verified":
            v = "yes" if v else "no"
        head.append(f"{k}: {_esc(v)}")
    head.append("---")
    return "\n".join(head) + "\n" + (e.get("notes") or "")


def entries(root: str | None = None) -> dict:
    """slug → entry dict for every <slug>.md in the knowledge folder."""
    L = _layout(root)
    out = {}
    if not os.path.isdir(L.knowledge):
        return out
    for f in sorted(os.listdir(L.knowledge)):
        if f.endswith(".md") and f != "INDEX.md" and SLUG_RE.match(f[:-3]):
            try:
                out[f[:-3]] = _parse(os.path.join(L.knowledge, f))
            except (OSError, UnicodeDecodeError):
                continue
    return out


def _write_index(L: Layout, ents: dict) -> None:
    rows = sorted(ents.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
    lines = []
    for slug, e in rows:
        sym = " ".join((e["symptom"] or slug).split())
        if len(sym) > 100:
            sym = sym[:97] + "..."
        lines.append(f"- {sym} → {slug}.md (count {e['count']})")
    atomic_write(os.path.join(L.knowledge, "INDEX.md"), INDEX_HEADER + ("\n" + "\n".join(lines) + "\n" if lines else ""))


def _lock(L: Layout):
    return file_lock(os.path.join(L.knowledge, ".lock"))


def kb_add(slug: str, symptom: str, environment: str = "", cause: str = "", fix: str = "",
           verified: bool = False, root: str | None = None) -> str:
    """Add an entry, or (same slug) count one more sighting. Non-empty new fields replace old ones."""
    L = _layout(root)
    _check_slug(slug)
    if not os.path.isdir(L.knowledge):
        raise AipbError("The knowledge folder is missing.", "Run `aipb init` to finish the core install.")
    path = os.path.join(L.knowledge, f"{slug}.md")
    with _lock(L):
        today = _today()
        if os.path.exists(path):
            e = _parse(path)
            e["count"] += 1
            e["last_seen"] = today
            e["first_seen"] = e["first_seen"] or today
            for k, v in (("symptom", symptom), ("environment", environment), ("cause", cause), ("fix", fix)):
                if v:
                    e[k] = v
            e["verified"] = e["verified"] or bool(verified)
            msg = f"Updated {slug}.md (count {e['count']})."
        else:
            if not symptom:
                raise AipbError("A new knowledge entry needs a symptom.")
            e = {"symptom": symptom, "environment": environment, "cause": cause, "fix": fix,
                 "verified": bool(verified), "first_seen": today, "last_seen": today, "count": 1, "notes": ""}
            msg = f"Added {slug}.md."
        atomic_write(path, _render(e))
        _write_index(L, entries(L.root))
    return msg


# --- finding -------------------------------------------------------------------------------------

def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9_.-]*[a-z0-9]|[a-z0-9]", (text or "").lower())
            if len(w) >= 3 and w not in STOPWORDS}


def kb_find(text: str, limit: int = 5, root: str | None = None) -> list:
    """Entries whose symptom shares words with the error text, best first.

    Score = shared words / symptom words (how much of the known symptom is present), plus a small
    bonus for verified entries and for entries seen often.
    """
    want = _words(text)
    hits = []
    for slug, e in entries(root).items():
        have = _words(e["symptom"]) | _words(slug.replace("-", " "))
        shared = want & have
        if not shared:
            continue
        score = len(shared) / max(len(have), 1) + (0.1 if e["verified"] else 0) + min(e["count"], 10) / 100
        hits.append({"slug": slug, "score": round(score, 3), "symptom": e["symptom"], "fix": e["fix"],
                     "verified": e["verified"], "count": e["count"], "matched": sorted(shared)})
    hits.sort(key=lambda h: (-h["score"], h["slug"]))
    return hits[:limit]


# --- pruning (called from gc) --------------------------------------------------------------------

def _age_days(day: str, today: datetime.date) -> int:
    try:
        return (today - datetime.date.fromisoformat(day)).days
    except ValueError:
        return 10 ** 4  # unknown date: treat as very old


def kb_prune(max_entries: int = 50, stale_days: int = 180, root: str | None = None) -> list:
    """Drop unverified entries not seen for stale_days, then keep the best max_entries. Rewrites INDEX.md.

    "Best" = count weighted by recency: count / (1 + age_in_days / 30); ties go to the most recent.
    """
    L = _layout(root)
    if not os.path.isdir(L.knowledge):
        return []
    notes = []
    today = datetime.date.today()
    with _lock(L):
        ents = entries(L.root)
        for slug, e in list(ents.items()):
            if not e["verified"] and _age_days(e["last_seen"], today) > stale_days:
                os.unlink(os.path.join(L.knowledge, f"{slug}.md"))
                del ents[slug]
                notes.append(f"knowledge: removed {slug} (unverified, not seen for {stale_days} days)")
        if len(ents) > max_entries:
            ranked = sorted(ents.items(), key=lambda kv: (
                -kv[1]["count"] / (1 + _age_days(kv[1]["last_seen"], today) / 30),
                _age_days(kv[1]["last_seen"], today), kv[0]))
            for slug, _ in ranked[max_entries:]:
                os.unlink(os.path.join(L.knowledge, f"{slug}.md"))
                del ents[slug]
                notes.append(f"knowledge: removed {slug} (over the {max_entries}-entry cap)")
        _write_index(L, ents)
    return notes


# --- anonymized report ---------------------------------------------------------------------------

PUBLIC_DOMAINS = {"github.com", "githubusercontent.com", "telegram.org", "ntfy.sh", "anthropic.com", "claude.ai",
                  "claude.com", "discord.com", "slack.com", "gmail.com", "google.com", "googlemail.com",
                  "outlook.com", "office365.com", "debian.org", "ubuntu.com", "python.org", "example.com",
                  "npmjs.com", "npmjs.org", "pypi.org"}
FILE_EXTS = {"py", "pyc", "json", "jsonl", "md", "env", "txt", "log", "sh", "gz", "tar", "tgz", "zip", "conf",
             "cfg", "ini", "yml", "yaml", "toml", "service", "timer", "socket", "lock", "pid", "sock", "html",
             "js", "ts", "css", "csv", "xml", "pem", "crt", "key", "so", "db", "sqlite", "bak", "tmp", "old",
             "new", "local", "list", "rules", "d"}
# Real host names end in a country code or a common TLD; this keeps `os.path` or `aipb.manager` as they are.
GTLDS = {"com", "net", "org", "info", "biz", "dev", "app", "xyz", "cloud", "tech", "site", "online", "host",
         "server", "local", "lan", "internal", "home", "arpa", "corp", "intra", "localdomain", "email", "pro",
         "name", "shop", "store", "page", "blog", "network", "systems", "digital", "space", "website", "eu"}
NOT_CCTLD = {"id", "py", "md", "sh", "so", "db", "rs", "go", "pl", "rb", "js", "ts", "cc", "hh", "fd", "rc", "ok",
             "re", "os", "ip", "tz"}
GENERIC_USERS = {"root", "user", "admin", "claude", "ubuntu", "debian", "ec2-user", "nobody", "home", "users"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HOME_RE = re.compile(r"/(?:home|Users)/[^/\s:'\"`]+")
IPV4_RE = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w.])")
IPV6_RE = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%\w+)?(?![\w:])")
FQDN_RE = re.compile(r"(?<![\w.@-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![\w-])")
TOKEN_RES = [
    re.compile(r"sk-[A-Za-z0-9_-]{10,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{32,}(?![0-9A-Za-z])"),
    re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}"),  # Telegram bot token
]
B64_RE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}(?![A-Za-z0-9+/_-])")


def _secret_values(L: Layout) -> list:
    vals = set()
    if os.path.isdir(L.secrets_dir):
        for f in os.listdir(L.secrets_dir):
            if f.endswith(".env"):
                vals |= {v for v in read_env(os.path.join(L.secrets_dir, f)).values() if len(v) >= 4}
    return sorted(vals, key=len, reverse=True)


def _ipv6(m) -> str:
    s = m.group(0)
    groups = [g for g in s.split("%")[0].split(":")]
    if "::" in s or any(re.search(r"[A-Fa-f]", g) for g in groups) or len(groups) >= 6:
        return "<ip>"
    return s  # e.g. a time like 12:30:45


def _fqdn(m) -> str:
    s = m.group(0)
    low = s.lower()
    labels = low.split(".")
    tld = labels[-1]
    if tld in FILE_EXTS or ".".join(labels[-2:]) in PUBLIC_DOMAINS:
        return s
    if tld not in GTLDS and (len(tld) != 2 or tld in NOT_CCTLD):
        return s
    return "<host>"


def _b64(m) -> str:
    s = m.group(0)
    if re.search(r"[a-z]", s) and re.search(r"[A-Z]", s) and re.search(r"\d", s):
        return "<token>"
    return s


_HOSTS = None


def _host_names() -> set:
    """This machine's names, computed once. Never socket.getfqdn(): it does a reverse-DNS lookup that can
    block for a minute on machines with a slow or broken resolver (seen on macOS CI runners)."""
    global _HOSTS
    if _HOSTS is None:
        _HOSTS = {n for n in (socket.gethostname(), platform.node(), os.environ.get("HOSTNAME", "")) if n}
    return _HOSTS


def redact(text: str, root: str | None = None, secrets: list | None = None) -> str:
    """Remove what could identify the server or its owner, or give access to it."""
    if secrets is None:
        secrets = _secret_values(_layout(root))
    for v in secrets:
        text = text.replace(v, "<secret>")
    for r in TOKEN_RES:
        text = r.sub("<token>", text)
    text = EMAIL_RE.sub("<email>", text)
    text = HOME_RE.sub("/home/USER", text)
    for h in _host_names():
        if h and h not in ("localhost", "localhost.localdomain") and len(h) >= 3:
            text = re.sub(rf"(?<![\w-]){re.escape(h)}(?![\w-])", "<host>", text, flags=re.I)
            short = h.split(".")[0]
            if len(short) >= 3 and short.lower() not in GENERIC_USERS:
                text = re.sub(rf"(?<![\w-]){re.escape(short)}(?![\w-])", "<host>", text, flags=re.I)
    text = IPV4_RE.sub("<ip>", text)
    text = IPV6_RE.sub(_ipv6, text)
    text = FQDN_RE.sub(_fqdn, text)
    text = B64_RE.sub(_b64, text)
    user = os.environ.get("USER") or ""
    try:
        import pwd
        user = user or pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError):
        pass
    if len(user) >= 3 and user.lower() not in GENERIC_USERS:
        text = re.sub(rf"(?<![\w-]){re.escape(user)}(?![\w-])", "USER", text)
    return text


def _facts(L: Layout) -> dict:
    from . import preflight
    from .manager import core_version
    f = {"python": platform.python_version(), "system": platform.system()}
    preflight._platform_findings(f)
    try:
        f["core"] = core_version(L.core)
    except OSError:
        f["core"] = "unknown"
    return f


def report(slug: str, root: str | None = None) -> str:
    """Anonymized markdown issue text for one entry. Shown to the user to review; never posted by aipb."""
    L = _layout(root)
    _check_slug(slug)
    path = os.path.join(L.knowledge, f"{slug}.md")
    if not os.path.isfile(path):
        raise AipbError(f"No knowledge entry {slug!r}.", "See <root>/knowledge/INDEX.md.")
    e = _parse(path)
    f = _facts(L)
    body = "\n".join([
        f"## Problem\n\n{e['symptom'] or '(no symptom recorded)'}\n",
        f"## Environment\n\n- aipb core: {f['core']}\n- OS: {f.get('distro', f['system'])}\n"
        f"- Python: {f['python']}\n" + (f"- Notes: {e['environment']}\n" if e["environment"] else ""),
        f"## Cause\n\n{e['cause'] or '(unknown)'}\n",
        f"## Fix\n\n{e['fix'] or '(none yet)'}\n",
        f"## Status\n\nVerified: {'yes' if e['verified'] else 'no'}. Seen {e['count']} time(s) on this server.\n",
    ])
    secrets = _secret_values(L)
    return redact(f"# {slug}\n\n{body}\n<!-- Generated by `aipb kb report`; anonymized. "
                  f"Review before posting. -->\n", secrets=secrets)
