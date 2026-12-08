"""Customization tracking: what shipped with a playbook release and what the user changed since. DESIGN.md §20.

At install and update, `<playbook folder>/shipped.json` records the sha256 of every file copied from the
release, the defaults of every question, and a compressed copy of each small text file (so a support export
can show a diff and the assistant can merge). Everything else is computed on demand by `state()`:

  custom = a shipped file was edited or removed, or the user added a file     ("customized")
  tuned  = only settings in config.env differ from the defaults              ("tuned", normal)

Nothing here is an error. It is the user's server.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import zlib

from .layout import Layout
from .util import now_iso, read_env, read_json, write_json

SHIPPED = "shipped.json"
ORIG_MAX_BYTES = 256 * 1024
# In the playbook folder, these are expected to differ or exist: they are settings, state and bookkeeping.
EXPECTED_TOP = {"code", "data", "logs", "state", "config.env", "state.json", "summary.json", "incidents.json",
                "last_run.json", "messages.json", "messages", "RULES.md", SHIPPED}
LANG_FILE = re.compile(r"^[a-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?\.json$")
SENSITIVE_PARTS = {"token", "secret", "pass", "password", "passwd", "pwd", "key", "auth", "cred", "credentials",
                   "mail", "email", "address", "addr", "url", "uri", "host", "hostname", "server", "webhook", "chat",
                   "phone", "user", "username", "login", "domain", "ip", "to", "from", "recipient", "recipients",
                   "account", "cc", "bcc", "sender", "smtp", "path", "dir", "file"}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def walk(base: str) -> list:
    """Relative posix paths of all files under base, without bytecode caches."""
    out = []
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".pyc"):
                continue
            out.append(os.path.relpath(os.path.join(dirpath, f), base).replace(os.sep, "/"))
    return sorted(out)


def _text_blob(path: str) -> str | None:
    try:
        if os.path.getsize(path) > ORIG_MAX_BYTES:
            return None
        with open(path, "rb") as f:
            raw = f.read()
        raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def _unblob(blob: str) -> str:
    return zlib.decompress(base64.b64decode(blob)).decode("utf-8")


def defaults_of(m: dict) -> dict:
    """Question defaults as strings; None = the question has no default (a required answer, not a tuning)."""
    d = {}
    for q in m.get("questions", []):
        if q.get("secret"):
            continue
        d[q["key"]] = None if q.get("default") is None else str(q["default"])
    d["HISTORY"] = m.get("data", {}).get("history_default", "none")
    return d


def build_record(code_dir: str, m: dict) -> dict:
    files, orig = {}, {}
    for rel in walk(code_dir):
        p = os.path.join(code_dir, rel)
        files[rel] = sha256_file(p)
        blob = _text_blob(p)
        if blob is not None:
            orig[rel] = blob
    return {"schema": 1, "version": m["version"], "recorded": now_iso(), "files": files, "orig": orig,
            "defaults": defaults_of(m), "secret_keys": sorted(q["key"] for q in m.get("questions", [])
                                                              if q.get("secret"))}


def write_record(pdir: str, record: dict) -> None:
    write_json(os.path.join(pdir, SHIPPED), record)


def read_record(pdir: str) -> dict | None:
    rec = read_json(os.path.join(pdir, SHIPPED))
    return rec if isinstance(rec, dict) and isinstance(rec.get("files"), dict) else None


def original_text(rec: dict, rel: str) -> str | None:
    blob = (rec.get("orig") or {}).get(rel)
    try:
        return _unblob(blob) if blob else None
    except (ValueError, zlib.error):
        return None


def is_sensitive_key(key: str, secret_keys=()) -> bool:
    if key in secret_keys:
        return True
    return any(p in SENSITIVE_PARTS for p in re.split(r"[_\-\s]+", key.lower()))


def safe_value(key: str, value: str, secret_keys=()) -> str | None:
    """The value if it is fine to show (not a secret, address or anything the anonymizer would change)."""
    from . import kb  # late import: keeps this module light
    if is_sensitive_key(key, secret_keys) or len(value) > 80 or "@" in value or "://" in value:
        return None
    return value if kb.redact(value, secrets=[]) == value else None


def _is_noise(rel: str) -> bool:
    return rel.endswith((".new", ".mine"))


def _merge_target(rel: str) -> str:
    return rel[:-4] if rel.endswith(".new") else rel[:-5]


def state(L: Layout, pid: str, show_values: bool = True) -> dict:
    """Customization state of one installed playbook, computed from disk now."""
    pdir = L.pb(pid)
    code = os.path.join(pdir, "code")
    rec = read_record(pdir)
    out = {"tracked": rec is not None, "custom": False, "tuned": False, "files_modified": [], "files_removed": [],
           "files_added": [], "translations": [], "custom_wording": False, "config_changed": [],
           "pending_merge": []}
    if rec is None:
        return out
    now_files = {rel: sha256_file(os.path.join(code, rel)) for rel in walk(code)} if os.path.isdir(code) else {}
    for rel, h in sorted(rec["files"].items()):
        if rel not in now_files:
            out["files_removed"].append(rel)
        elif now_files[rel] != h:
            out["files_modified"].append({"path": rel, "sha256": now_files[rel]})
    for rel, h in sorted(now_files.items()):
        if rel in rec["files"]:
            continue
        if _is_noise(rel):
            if _merge_target(rel) in now_files:
                out["pending_merge"].append(_merge_target(rel))
        elif re.fullmatch(r"messages/[^/]+", rel) and LANG_FILE.match(rel.split("/", 1)[1]):
            out["translations"].append(rel.split("/", 1)[1][:-5])
        elif rel == "messages.json":
            out["custom_wording"] = True
        else:
            out["files_added"].append({"path": f"code/{rel}", "sha256": h})
    for e in sorted(os.listdir(pdir)):  # extras beside code/: unexpected names only
        p = os.path.join(pdir, e)
        if e in EXPECTED_TOP or e.startswith(("backup-", ".")) or e.endswith((".tmp", ".new", ".mine")):
            if e == "messages.json":
                out["custom_wording"] = True
            elif e == "messages" and os.path.isdir(p):
                for f in sorted(os.listdir(p)):
                    if LANG_FILE.match(f) and f != "en.json":
                        out["translations"].append(f[:-5])
            continue
        if os.path.isfile(p):
            out["files_added"].append({"path": e, "sha256": sha256_file(p)})
        elif os.path.isdir(p):
            for rel in walk(p):
                out["files_added"].append({"path": f"{e}/{rel}", "sha256": sha256_file(os.path.join(p, rel))})
    if os.path.isfile(os.path.join(pdir, "messages.json")):
        out["custom_wording"] = True
    out["translations"] = sorted(set(out["translations"]))
    out["pending_merge"] = sorted(set(out["pending_merge"]))
    cfg = read_env(os.path.join(pdir, "config.env"))
    defaults, secret_keys = rec.get("defaults", {}), rec.get("secret_keys", [])
    for k, v in cfg.items():
        if k in defaults:
            if defaults[k] is None or v == defaults[k]:
                continue
        elif k in secret_keys:
            continue
        item = {"key": k, "differs": True}
        if show_values:
            shown = safe_value(k, v, secret_keys)
            if shown is not None:
                item["value"] = shown
                if defaults.get(k) is not None:
                    item["default"] = defaults[k]
        out["config_changed"].append(item)
    out["custom"] = bool(out["files_modified"] or out["files_removed"] or out["files_added"])
    out["tuned"] = bool(out["config_changed"]) and not out["custom"]
    return out


def tag(st: dict) -> str:
    if st.get("custom"):
        return "customized"
    if st.get("tuned"):
        return "tuned"
    return ""


def describe(st: dict) -> str:
    """One plain sentence for doctor and status."""
    bits = []
    if st["files_modified"]:
        bits.append(f"{len(st['files_modified'])} file(s) edited")
    if st["files_removed"]:
        bits.append(f"{len(st['files_removed'])} file(s) removed")
    if st["files_added"]:
        bits.append(f"{len(st['files_added'])} file(s) added")
    if st["pending_merge"]:
        bits.append(f"{len(st['pending_merge'])} update(s) waiting to be merged by hand: "
                    + ", ".join(f"{p}.new" for p in st["pending_merge"]))
    return ", ".join(bits)


# --- update: keep the user's edits ---------------------------------------------------------------

def carry_over(code_old: str, code_new: str, rec: dict | None, backup_dir: str) -> list:
    """Called by `aipb update` with code_new holding the pristine new release.
    Edited shipped files stay as the user left them, the release version is saved as <file>.new. Files the
    user added are copied over. Without a record (installed before tracking) the old code is saved in the
    backup folder instead, because nothing can be told apart. Returns plain-language notes."""
    import shutil
    notes = []
    if rec is None:
        shutil.copytree(code_old, os.path.join(backup_dir, "code"), dirs_exist_ok=True)
        notes.append("this install has no record of the original files, so your edits (if any) cannot be told "
                     f"apart; the previous code is saved in {backup_dir}/code")
        return notes
    old_files = set(walk(code_old))
    for rel in sorted(old_files):
        src, dst = os.path.join(code_old, rel), os.path.join(code_new, rel)
        shipped_hash = rec["files"].get(rel)
        user_hash = sha256_file(src)
        if shipped_hash is None:  # added by the user (or a leftover .new/.mine)
            if os.path.exists(dst) and not _is_noise(rel):
                if sha256_file(dst) != user_hash:
                    os.replace(dst, dst + ".new")
                    _copy(src, dst)
                    notes.append(f"{rel}: you added a file with the same name as one in the new release; "
                                 f"yours is kept, the release version is {rel}.new (needs a manual merge)")
            elif not os.path.exists(dst):
                _copy(src, dst)
                if not _is_noise(rel):
                    notes.append(f"kept your added file {rel}")
            continue
        if user_hash == shipped_hash:
            continue  # untouched: the new release replaces it
        if rel == "playbook.json":  # the manifest must match the release; yours is kept next to it
            _copy(src, dst + ".mine")
            notes.append("playbook.json: you had edited it; the new release's version is used (it drives "
                         "schedule and settings) and yours is saved as playbook.json.mine")
            continue
        if not os.path.exists(dst):
            _copy(src, dst)
            notes.append(f"{rel}: you edited it and the new release no longer ships it; your version is kept")
            continue
        new_hash = sha256_file(dst)
        if new_hash == user_hash:
            continue
        if new_hash == shipped_hash:
            _copy(src, dst)
            notes.append(f"{rel}: kept your edited version (the new release did not change this file)")
        else:
            os.replace(dst, dst + ".new")
            _copy(src, dst)
            notes.append(f"{rel}: NEEDS A MANUAL MERGE. You edited it and the release changed it too. "
                         f"Your version is kept; the new release's version is saved as {rel}.new. "
                         "Ask the assistant to merge them.")
    return notes


def _copy(src: str, dst: str) -> None:
    import shutil
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
