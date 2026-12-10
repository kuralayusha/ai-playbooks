"""`aipb export`: one anonymized support bundle for a GitHub issue. DESIGN.md §21.

Made locally, sent nowhere. What goes in: versions, OS, channel TYPES, schedule lines, doctor output, what the
user changed in each playbook (hashes, a diff of edited shipped files, setting NAMES), log tails, the knowledge
base report. Everything text-like passes `kb.redact` (IPs, hosts, emails, home paths, user name, tokens, the
values in secrets/ and in channel settings), then the AI prompt masker `ai.mask` runs over the whole bundle.
Nothing from secrets/ is ever written out.
"""
from __future__ import annotations

import difflib
import glob
import json
import os
import re

from . import ai, custom, events, kb, layout, manager, notify, panelctl, preflight
from .layout import Layout
from .util import AipbError, read_env, read_json

NOTICE = ("This file was made locally by `aipb export`. Nothing was sent anywhere. Please read it before you "
          "paste it into a GitHub issue, and delete anything you do not want to share.")
DIFF_MAX_LINES = 200
LOG_TAIL_LINES = 30
KB_MAX_ENTRIES = 5
_SHA = re.compile(r"\b[0-9a-f]{64}\b")


# --- masking -------------------------------------------------------------------------------------

def private_values(L: Layout) -> list:
    """Everything that must never appear: secrets/*.env values, channel settings (addresses, URLs), and the
    values of address- or secret-like keys in playbook settings. Longest first."""
    vals = set(kb._secret_values(L))
    for p in glob.glob(os.path.join(L.config_dir, "channel-*.env")):
        vals |= {v.strip() for v in read_env(p).values() if len(v.strip()) >= 4}
    reg = read_json(L.registry) or {"playbooks": {}}
    for pid in reg["playbooks"]:
        rec = custom.read_record(L.pb(pid)) or {}
        for k, v in read_env(L.pb(pid, "config.env")).items():
            if len(v.strip()) >= 4 and custom.is_sensitive_key(k, rec.get("secret_keys", [])):
                vals.add(v.strip())
    cfg = panelctl._config(L)  # the panel's outside names and the outside steps (they hold domains and paths)
    for name in cfg.get("public_names") or []:
        vals |= {v for v in (name, name.rsplit(":", 1)[0] if name.count(":") == 1 else name) if len(v) >= 4}
    for e in cfg.get("external") or []:
        vals |= {v for v in (e.get("what", ""), e.get("remove", ""), e.get("file", "")) if len(v) >= 4}
    return sorted(vals, key=len, reverse=True)


class Cleaner:
    def __init__(self, L: Layout, known_shas=()):
        self.L = L
        self.values = private_values(L)
        self.known = set(known_shas)  # digests we computed ourselves; any other long hex string is a token

    def text(self, s: str) -> str:
        """redact, then the AI masker. sha256 digests are ours and harmless: they are put aside meanwhile."""
        keep = []

        def hold(m):
            if m.group(0) not in self.known:
                return m.group(0)
            keep.append(m.group(0))
            return f"⟦sha{len(keep) - 1}⟧"
        s = _SHA.sub(hold, s)
        s = kb.redact(s, secrets=self.values)
        s = ai.mask(s, self.values)
        return re.sub("⟦sha(\\d+)⟧", lambda m: keep[int(m.group(1))], s)

    def tree(self, obj, key=""):
        if isinstance(obj, dict):
            return {k: self.tree(v, k) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.tree(v, key) for v in obj]
        if isinstance(obj, str) and key != "sha256":
            return self.text(obj)
        return obj


# --- collecting ----------------------------------------------------------------------------------

def _short(s: str, L: Layout) -> str:
    s = s.replace(L.root, "<root>")
    return s.replace(layout.home(), "~")


def _claude_info() -> dict:
    found = preflight.find_claude()
    logged = None
    if found:
        logged = False
        for p in (os.path.join(layout.home(), ".claude", ".credentials.json"),
                  os.path.join(layout.home(), ".claude.json")):
            try:
                data = read_json(p)
            except OSError:
                data = None
            if isinstance(data, dict) and (data.get("claudeAiOauth") or data.get("oauthAccount")):
                logged = True  # only the fact is kept; nothing from these files is copied
    return {"found": bool(found), "logged_in": logged}


def _schedule_lines(L: Layout) -> list:
    from . import schedule
    try:
        lines = schedule.backend()._read()
    except AipbError as e:
        return [f"(cannot read schedule: {e.message})"]
    out = []
    for l in lines:
        s = l.rstrip()
        if schedule.TAG not in s:
            continue
        head, marker = s.rsplit(schedule.TAG, 1)
        fields = head.split(None, 5)
        spec = " ".join(fields[:5])
        cmd = fields[5] if len(fields) > 5 else ""
        m = re.search(r"bin/aipb'?\s+(.*?)\s*(?:>/dev/null.*)?$", cmd)
        out.append(f"{spec}  aipb {m.group(1) if m else _short(cmd, L)}  # {marker.strip()}")
    return out


def _tail(path: str, n: int) -> list:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-n:]
    except OSError:
        return []


def _diff(L: Layout, pid: str, rec: dict, rel: str) -> str:
    orig = custom.original_text(rec, rel)
    if orig is None:
        return "(no copy of the original is stored for this file, so no diff)"
    try:
        with open(L.pb(pid, "code", rel), encoding="utf-8", errors="replace") as f:
            now = f.read()
    except OSError:
        return "(file cannot be read)"
    lines = list(difflib.unified_diff(orig.splitlines(), now.splitlines(), f"shipped/{rel}", f"yours/{rel}",
                                      lineterm="", n=2))
    if len(lines) > DIFF_MAX_LINES:
        lines = lines[:DIFF_MAX_LINES] + [f"[... {len(lines) - DIFF_MAX_LINES} more diff lines cut ...]"]
    return "\n".join(lines)


def collect(playbook: str | None = None, root: str | None = None) -> dict:
    L = Layout(root) if root else manager.require_root()
    reg = read_json(L.registry)
    if playbook and playbook not in reg["playbooks"]:
        raise AipbError(f"{playbook} is not installed.", "See `aipb list`.")
    f = kb._facts(L)
    core_env = read_env(L.core_env)
    data = {"notice": NOTICE, "core_version": f["core"], "os": f.get("distro", f["system"]),
            "python": f["python"], "scope": core_env.get("SCOPE", "unknown"), "claude": _claude_info(),
            "playbooks": [], "channels": notify.configured(L), "schedule": _schedule_lines(L)}
    for pid, info in sorted(reg["playbooks"].items()):
        if playbook and pid != playbook:
            continue
        st = custom.state(L, pid)
        rec = custom.read_record(L.pb(pid)) or {}
        mod = [dict(m, diff=_diff(L, pid, rec, m["path"])) for m in st["files_modified"]]
        data["playbooks"].append({
            "id": pid, "version": info["version"], "state": custom.tag(st) or "unchanged", "tracked": st["tracked"],
            "files_modified": mod, "files_removed": st["files_removed"], "files_added": st["files_added"],
            "pending_merge": st["pending_merge"], "translations": st["translations"],
            "custom_wording": st["custom_wording"], "config_changed": st["config_changed"],
            "run_log_tail": _tail(L.pb(pid, "logs", "run.log"), LOG_TAIL_LINES)})
    try:
        issues = manager.doctor()
        data["doctor"] = issues or ["All good."]
        data["doctor_info"] = manager.doctor_info(L)
    except AipbError as e:
        data["doctor"] = [f"doctor failed: {e.message}"]
        data["doctor_info"] = []
    data["panel"] = _panel(L)
    ents = kb.entries(L.root)
    latest = sorted(ents, key=lambda s: (ents[s]["last_seen"], s), reverse=True)[:KB_MAX_ENTRIES]
    data["knowledge"] = [kb.report(s, root=L.root) for s in latest]
    return data


def _panel(L: Layout) -> dict:
    """The panel without anything that names this server: no address, name, certificate path or outside step."""
    if not panelctl.is_installed(L):
        return {"installed": False}
    st = panelctl.status(L)
    cfg = panelctl._config(L)
    history = events.settings(L)
    return {"installed": True, "running": st["running"], "kept_alive_by": st["mode"], "access": st["access"],
            "port": st["port"], "outside_names": len(cfg.get("public_names") or []),
            "outside_steps": len(cfg.get("external") or []),
            "history": {k: history[k] for k in ("notifications", "notification_bodies", "runs", "text", "ai")}}


# --- rendering -----------------------------------------------------------------------------------

def _block(lines) -> str:
    return "```\n" + "\n".join(lines or ["(empty)"]) + "\n```"


def render(d: dict) -> str:
    c = d["claude"]
    claude = "not found" if not c["found"] else f"found, login file {'present' if c['logged_in'] else 'missing'}"
    out = [d["notice"], "", "# aipb support bundle", "",
           f"- aipb core: {d['core_version']}", f"- OS: {d['os']}", f"- Python: {d['python']}",
           f"- Scope: {d['scope']}", f"- Claude Code CLI: {claude}", "", "## Playbooks", ""]
    if not d["playbooks"]:
        out += ["(none installed)", ""]
    for p in d["playbooks"]:
        out += [f"### {p['id']} {p['version']} ({p['state']})", ""]
        if not p["tracked"]:
            out += ["- installed before customization tracking: edits cannot be listed"]
        for m in p["files_modified"]:
            out += [f"- edited: {m['path']}  sha256 {m['sha256']}"]
        out += [f"- removed: {x}" for x in p["files_removed"]]
        out += [f"- added: {a['path']}  sha256 {a['sha256']}" for a in p["files_added"]]
        out += [f"- update waiting for a manual merge: {x}.new" for x in p["pending_merge"]]
        if p["translations"]:
            out += [f"- translations: {', '.join(p['translations'])}"]
        if p["custom_wording"]:
            out += ["- custom wording (messages.json): yes"]
        for k in p["config_changed"]:
            val = f" = {k['value']} (default {k.get('default', 'n/a')})" if "value" in k else " (value not shown)"
            out += [f"- setting differs from default: {k['key']}{val}"]
        for m in p["files_modified"]:
            out += ["", f"Diff of {m['path']} (shipped to yours):", "```diff", m["diff"], "```"]
        out += ["", f"Last {len(p['run_log_tail'])} lines of run.log:", _block(p["run_log_tail"]), ""]
    p = d["panel"]
    out += ["## Panel", ""]
    if not p["installed"]:
        out += ["(not installed)", ""]
    else:
        out += [f"- running: {'yes' if p['running'] else 'no'} (kept alive by {p['kept_alive_by']})",
                f"- access mode: {p['access']}, port {p['port']}",
                f"- outside names: {p['outside_names']}, outside steps recorded: {p['outside_steps']} (not shown)",
                "- history: " + ", ".join(f"{k} {'on' if v else 'off'}" for k, v in p["history"].items()), ""]
    out += ["## Channels (types only)", "", ", ".join(d["channels"]) or "(none)", "",
            "## Schedule", "", _block(d["schedule"]), "", "## Doctor", "", _block(d["doctor"])]
    if d["doctor_info"]:
        out += ["", "Info:", _block(d["doctor_info"])]
    out += ["", "## Knowledge base", ""]
    out += d["knowledge"] or ["(no entries)"]
    return "\n".join(out) + "\n"


def make(playbook: str | None = None, as_json: bool = False, root: str | None = None) -> str:
    L = Layout(root) if root else manager.require_root()
    d = collect(playbook, root=L.root)
    shas = {x["sha256"] for p in d["playbooks"] for k in ("files_modified", "files_added") for x in p[k]}
    C = Cleaner(L, shas)
    if as_json:
        return json.dumps(C.tree(d), indent=2, sort_keys=True) + "\n"
    text = C.text(render(d))
    return text if text.startswith(NOTICE) else NOTICE + "\n\n" + text


def write_out(text: str, path: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    os.fchmod(fd, 0o600)  # also when the file existed with looser permissions
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
