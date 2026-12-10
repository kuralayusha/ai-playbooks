"""Checks for the `requires` and `panel` fields of playbook.json. See DESIGN.md §26.7 and PANEL.md.

Two users:
- `manager.load_manifest` runs `requires_errors` and `panel_errors` at install and update: actions are registered
  there, so a bad block must not get in.
- `aipb panel check` runs `check_dir` on playbook folders (strict; CI runs it on every playbook in the repository).

The running panel is tolerant (an unknown widget becomes an "unsupported" box); strictness lives here.
"""
from __future__ import annotations

import json
import os
import re

from . import jsoncheck, layout, masking
from .util import parse_version, read_json

FIRST_CORE = "0.5.0"      # first core that validates `requires` and `panel`; a manifest using them needs core_min >= this
MAX_BLOCK_BYTES = 16 * 1024
WIDGET_TYPES = ("stat", "status", "table", "list", "series", "bar", "events", "timeline", "kv", "markdown", "form")
SECRET_WORDS = {"token", "password", "passwd", "secret", "key", "apikey", "credential", "credentials", "cookie", "auth"}
GENERIC_NOTE = "no panel block: the panel uses its generic template (summary, settings, schedule, events)"


def looks_secret(name: str) -> bool:
    """TOKEN, PASSWORD, SECRET, KEY and friends as a whole word of the name (`_key`, the row key, is fine)."""
    if name == "_key":
        return False
    words = re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", str(name)).lower())
    return any(w in SECRET_WORDS for w in words)


def block_bytes(block) -> int:
    return len(json.dumps(block, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fmt(errs: list) -> list:
    return [f"{p}: {m}" if p else m for p, m in errs]


def _guide_exists(gid: str, src: str | None) -> bool:
    places = [os.path.join(layout.SOURCE_CORE, "guides", gid + ".md")]
    if src:
        places.append(os.path.join(src, "guides", gid + ".md"))
    return any(os.path.isfile(p) for p in places)


# --- requires ----------------------------------------------------------------------------------

def requires_errors(m: dict, src: str | None = None) -> list:
    """Problems with `requires` as readable lines (empty when absent or fine)."""
    if "requires" not in m:
        return []
    req = m["requires"]
    errs = [("requires" + (("." + p) if p else ""), msg) for p, msg in jsoncheck.validate(req, jsoncheck.load("requires-1"))]
    out = _fmt(errs)
    if not isinstance(req, dict):
        return out
    if out:  # the schema already failed; the cross-checks below assume a well-formed block
        return out
    if "min_core" in req and req["min_core"] != m.get("core_min"):
        out.append(f"requires.min_core ({req['min_core']}) must equal core_min ({m.get('core_min')}); "
                   "core_min is the source of truth, so leave min_core out if unsure.")
    questions = {q.get("key"): q for q in m.get("questions", []) if isinstance(q, dict)}
    for i, s in enumerate(req.get("secrets", [])):
        if "store" not in s and not (questions.get(s["key"]) or {}).get("secret"):
            out.append(f"requires.secrets[{i}]: '{s['key']}' has no `store`, so it must be a question with "
                       "`secret: true` in this playbook.json.")
        if s.get("guide") and not _guide_exists(s["guide"], src):
            out.append(f"requires.secrets[{i}].guide: no guide named '{s['guide']}' (core/guides/ or the playbook's guides/).")
    for i, h in enumerate(req.get("human_steps", [])):
        if not _guide_exists(h["guide"], src):
            out.append(f"requires.human_steps[{i}].guide: no guide named '{h['guide']}' (core/guides/ or the playbook's guides/).")
    return out


def untrusted_input(m: dict) -> list:
    """The kinds of untrusted content a manifest declares (`mail`, `web`, `user`); [] when none or malformed."""
    req = m.get("requires") if isinstance(m, dict) else None
    ui = req.get("untrusted_input") if isinstance(req, dict) else None
    return [x for x in ui if isinstance(x, str)] if isinstance(ui, list) else []


def needs_core(m: dict) -> str | None:
    """A message when the manifest uses the new fields but its core_min is older than FIRST_CORE."""
    if ("requires" in m or "panel" in m) and parse_version(m["core_min"]) < parse_version(FIRST_CORE):
        return (f"`requires` and `panel` are checked from core {FIRST_CORE}; set core_min to {FIRST_CORE} or higher "
                f"(it is {m['core_min']}).")
    return None


# --- panel -------------------------------------------------------------------------------------

def _strings(node, path: str = ""):
    """(path, text) for every string value in a block."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, f"{path}[{i}]")


def _sources(widget: dict):
    """(path suffix, source object) pairs of one widget."""
    if isinstance(widget.get("source"), dict):
        yield "source", widget["source"]
    for i, it in enumerate(widget.get("items") or []):
        if isinstance(it, dict) and isinstance(it.get("source"), dict):
            yield f"items[{i}].source", it["source"]


def _row_key_ok(source) -> bool:
    """`_key` exists only for rows built from an object under `[*]` in state.json/incidents.json (`$.pages[*]`, or
    deeper, `$.backups[*].test`, where it is still the key of the object under `[*]`)."""
    return isinstance(source, dict) and "state" in source and "[*]" in str(source.get("path", ""))


def panel_errors(m: dict, src: str | None = None) -> tuple:
    """(errors, notes) for the `panel` block of manifest m. Errors fail `panel check` and install; notes are advice.
    `src` is the playbook folder, used only for path-safety and secret-value checks."""
    if "panel" not in m:
        return [], []
    block = m["panel"]
    errs: list = []
    notes: list = []
    pid = m.get("id", "")
    if not isinstance(block, dict):
        return ["panel: must be an object."], notes
    if block_bytes(block) > MAX_BLOCK_BYTES:
        errs.append(f"panel: the block is {block_bytes(block)} bytes; the limit is {MAX_BLOCK_BYTES} (16 KB).")

    widgets = block.get("widgets") if isinstance(block.get("widgets"), list) else []
    bad_paths = []
    for i, w in enumerate(widgets):
        t = w.get("type") if isinstance(w, dict) else None
        if isinstance(w, dict) and t not in WIDGET_TYPES:
            errs.append(f"widgets[{i}].type: unknown widget type {_q(t)}; the catalog is closed: {', '.join(WIDGET_TYPES)}.")
            bad_paths.append(f"widgets[{i}]")
    for p, msg in jsoncheck.validate(block, jsoncheck.load("panel-1")):
        if not any(p == b or p.startswith(b + ".") or p.startswith(b + "[") for b in bad_paths):
            errs.append(f"{p}: {msg}" if p else msg)

    questions = {q.get("key"): q for q in m.get("questions", []) if isinstance(q, dict)}

    def question_problem(key: str, where: str, allow_secret: bool) -> None:
        q = questions.get(key)
        if q is None:
            errs.append(f"{where}: '{key}' is not a question in this playbook.json.")
        elif q.get("secret") and not allow_secret:
            errs.append(f"{where}: '{key}' is a secret question; secrets never appear in sources or responses.")
        elif looks_secret(key) and not q.get("secret"):
            errs.append(f"{where}: '{key}' looks like a secret by name; mark its question `secret: true` or rename it.")

    settings = block.get("settings") if isinstance(block.get("settings"), list) else []
    for i, key in enumerate(settings):
        if isinstance(key, str):
            question_problem(key, f"settings[{i}]", allow_secret=True)

    reads = {x for x in (block.get("reads") or []) if isinstance(x, str)}
    if pid in reads:
        errs.append(f"reads: '{pid}' is this playbook; reads lists other playbooks only.")

    for i, a in enumerate(block.get("actions") or []):
        run = a.get("run") if isinstance(a, dict) else None
        if isinstance(run, str) and run.startswith("aipb run "):
            target = run[len("aipb run "):]
            if target not in ("{playbook}", pid):
                errs.append(f"actions[{i}].run: v1 allows only `aipb run {pid}` (this playbook); got `{run}`.")
    ids = [a.get("id") for a in block.get("actions") or [] if isinstance(a, dict)]
    if len(ids) != len(set(ids)):
        errs.append("actions: two actions share an id.")

    for i, w in enumerate(widgets):
        if not isinstance(w, dict):
            continue
        base = f"widgets[{i}]"
        srcs = list(_sources(w))
        for suffix, s in srcs:
            where = f"{base}.{suffix}"
            if "config" in s and isinstance(s["config"], list):
                for key in s["config"]:
                    if isinstance(key, str):
                        question_problem(key, f"{where}.config", allow_secret=False)
            if "timeline" in s and pid != "diary" and "diary" not in reads:
                errs.append(f"{where}: the timeline is the user's day log; add \"diary\" to the block's `reads` list.")
            for other in (s.get("summary") or {}).get("playbook"), (s.get("incidents") or {}).get("playbook"), \
                    (s.get("events") or {}).get("source"):
                if other and other != pid and other not in reads:
                    errs.append(f"{where}: reads data of '{other}'; add it to the block's `reads` list.")
            st = s.get("state") or s.get("history")
            if isinstance(st, str) and (".." in st or st.startswith("/") or "secrets" in st.split("/")):
                errs.append(f"{where}: the file name must stay inside the playbook's own folder.")
            if "history" in s and not (s.get("x") and s.get("y")) and w.get("type") == "series":
                errs.append(f"{where}: a series needs `x` (time field) and `y` (value field).")
        fields = []
        for k in ("field", "primary", "secondary", "status", "label", "value"):
            if isinstance(w.get(k), str):
                fields.append((k, w[k]))
        for j, c in enumerate(w.get("columns") or []):
            if isinstance(c, dict) and isinstance(c.get("key"), str):
                fields.append((f"columns[{j}].key", c["key"]))
        if isinstance(w.get("sort"), dict) and isinstance(w["sort"].get("key"), str):
            fields.append(("sort.key", w["sort"]["key"]))
        for suffix, s in srcs:
            for k in ("x", "y", "group"):
                if isinstance(s.get(k), str):
                    fields.append((f"{suffix}.{k}", s[k]))
        for j, it in enumerate(w.get("items") or []):
            if isinstance(it, dict) and isinstance(it.get("field"), str):
                fields.append((f"items[{j}].field", it["field"]))
        for name, value in fields:
            if looks_secret(value):
                errs.append(f"{base}.{name}: '{value}' looks like a secret by name and may not be shown.")
        uses_key = [n for n, v in fields if v == "_key" and not n.startswith("items")]
        if uses_key and not any(_row_key_ok(s) for _, s in srcs):
            errs.append(f"{base}.{uses_key[0]}: `_key` is the row key of an object under `[*]`; the source must be "
                        "a `state` file with a path containing `[*]`.")
        if w.get("type") == "form":
            if not settings:
                errs.append(f"{base}: a form needs `settings` in the block (which questions the user may edit).")
            for key in w.get("keys") or []:
                if key not in settings:
                    errs.append(f"{base}.keys: '{key}' is not in the block's `settings`.")

    # leak scan: a stored secret value, or something that masks like one, must not sit in the block
    secrets = []
    root = layout.find_root()
    if root and os.path.isfile(os.path.join(root, layout.MARKER)):
        secrets = masking.secret_values(layout.Layout(root))
    for path, text in _strings(block):
        masked = masking.mask(text, secrets)
        if masked != text:
            at = next((i for i, (x, y) in enumerate(zip(masked, text)) if x != y), 0)
            errs.append(f"{path}: contains something that looks like a secret or token (near: ...{text[max(0, at - 15):at + 25]}...); "
                        "rephrase it, and never put a real secret in a block.")

    for key in settings:
        q = questions.get(key) or {}
        if q.get("secret"):
            notes.append(f"settings: '{key}' is a secret question: the panel shows it write-only.")
    return errs, notes


def widget_errors(m: dict, widget) -> list:
    """The errors of one widget under manifest m's rules, for the running panel (which draws the rest of the block).
    Problems elsewhere in the block do not count against this widget."""
    block = m.get("panel") if isinstance(m.get("panel"), dict) else {}
    keys = {q.get("key") for q in m.get("questions", []) if isinstance(q, dict)}
    one = {"version": 1, "widgets": [widget]}
    settings = [k for k in block.get("settings") or [] if k in keys]
    reads = [r for r in block.get("reads") or [] if isinstance(r, str) and r != m.get("id")]
    if settings:
        one["settings"] = settings
    if reads:
        one["reads"] = reads
    return panel_errors({**m, "panel": one})[0]


def _q(v) -> str:
    return json.dumps(v, ensure_ascii=False)[:40]


# --- whole playbook ----------------------------------------------------------------------------

def check_dir(src: str, pid_hint: str = "") -> dict:
    """Strict check of one playbook folder. Never raises for a bad playbook: problems go in `errors`."""
    res = {"id": pid_hint or os.path.basename(os.path.normpath(src)), "source": src, "errors": [], "notes": [],
           "panel": False, "widgets": 0, "actions": 0, "bytes": 0, "requires": False}
    try:
        m = read_json(os.path.join(src, "playbook.json"))
    except (OSError, ValueError) as e:
        res["errors"].append(f"playbook.json cannot be read: {e}")
        return res
    if not isinstance(m, dict):
        res["errors"].append("playbook.json is missing or is not a JSON object.")
        return res
    res["id"] = str(m.get("id") or res["id"])
    res["requires"] = "requires" in m
    try:
        msg = needs_core(m)
    except Exception:  # noqa: BLE001 - core_min itself is invalid; load_manifest reports that
        msg = None
    if msg:
        res["errors"].append(msg)
    res["errors"] += requires_errors(m, src)
    if "panel" not in m:
        res["notes"].append(GENERIC_NOTE)
        return res
    res["panel"] = True
    block = m["panel"]
    if isinstance(block, dict):
        res["widgets"] = len(block.get("widgets") or []) if isinstance(block.get("widgets"), list) else 0
        res["actions"] = len(block.get("actions") or []) if isinstance(block.get("actions"), list) else 0
        res["bytes"] = block_bytes(block)
    errs, notes = panel_errors(m, src)
    res["errors"] += errs
    res["notes"] += notes
    return res


def summary_for_catalog(m: dict) -> dict:
    """The short `panel` summary that goes into core/catalog.json: widget types and whether there are actions."""
    block = m.get("panel")
    if not isinstance(block, dict):
        return {}
    types = []
    for w in block.get("widgets") or []:
        t = w.get("type") if isinstance(w, dict) else None
        if t in WIDGET_TYPES and t not in types:
            types.append(t)
    return {"version": block.get("version"), "widgets": sorted(types), "has_actions": bool(block.get("actions"))}
