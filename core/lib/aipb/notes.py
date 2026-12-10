"""Notes (DESIGN.md §24.4, v0.4): "note this down", in collections the user makes (business ideas, to-do, ...).

Used by `aipb notes ...` and the `notes` playbook. Every note that is saved is also written to the timeline
(timeline.emit, source "notes") with a `ref` pointing back at the note, so the day log shows when it was taken.
The note is saved first: if the diary is missing, does not take notes, or cannot be written, the note is kept and
the result says what happened to the log entry. No natural language is read here.

Storage: <root>/state/notes/<collection>.json, a JSON list of {id, text, tags, done, created, updated}; atomic
writes, 0600. Limits: 5000 notes per collection, 5000 characters per note, 50 collections.
"""
from __future__ import annotations

import json
import os
import re
import secrets

from . import layout, timeline
from .layout import Layout
from .util import AipbError, atomic_write, file_lock, read_env, write_env

DEFAULT = "inbox"
MAX_NOTES = 5000
MAX_TEXT = 5000
MAX_COLLECTIONS = 50
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")


def _layout() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed.", "Run `aipb init` first.")
    return Layout(root)


def _dir(L: Layout) -> str:
    return L.p("state", "notes")


def _path(L: Layout, name: str) -> str:
    return os.path.join(_dir(L), f"{name}.json")


def _name(name: str) -> str:
    n = (name or DEFAULT).strip().lower()
    if not _NAME.match(n):
        raise AipbError(f"Invalid collection name {name!r}.", "Use a-z, 0-9 and '-' (up to 30 characters), e.g. business-ideas.")
    return n


def _read(L: Layout, name: str) -> list:
    try:
        with open(_path(L, name), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except ValueError:
        raise AipbError(f"The collection {name} is damaged.", f"Look at {_path(L, name)}; nothing was changed.")
    return data if isinstance(data, list) else []


def _write(L: Layout, name: str, rows: list) -> None:
    os.makedirs(_dir(L), mode=0o700, exist_ok=True)
    atomic_write(_path(L, name), json.dumps(rows, ensure_ascii=False, indent=1) + "\n", 0o600)


def collections() -> list:
    """[(name, count)] sorted by name."""
    L = _layout()
    if not os.path.isdir(_dir(L)):
        return []
    out = []
    for f in sorted(os.listdir(_dir(L))):
        if f.endswith(".json"):
            out.append((f[:-5], len(_read(L, f[:-5]))))
    return out


def create(name: str) -> str:
    L = _layout()
    n = _name(name)
    with file_lock(L.lock):
        if os.path.exists(_path(L, n)):
            return f"Collection {n} already exists."
        if len(collections()) >= MAX_COLLECTIONS:
            raise AipbError(f"There are already {MAX_COLLECTIONS} collections.", "Remove one you do not use.")
        _write(L, n, [])
    return f"Collection {n} created."


def remove_collection(name: str, confirm: bool = False) -> str:
    L = _layout()
    n = _name(name)
    rows = _read(L, n)
    if not os.path.exists(_path(L, n)):
        raise AipbError(f"No collection {n}.", "See `aipb notes collections`.")
    if rows and not confirm:
        raise AipbError(f"{n} holds {len(rows)} note(s); removing it deletes them for good.",
                        "Tell the user, and after a yes run it again with --yes.")
    os.unlink(_path(L, n))
    if n == default_collection(L):
        set_default(DEFAULT)
    return f"Collection {n} removed ({len(rows)} note(s))."


def default_collection(L: Layout) -> str:
    """Where a note without a folder goes: the one the user chose, else `inbox`."""
    return read_env(L.core_env).get("NOTES_DEFAULT") or DEFAULT


def set_default(name: str) -> str:
    L = _layout()
    n = _name(name)
    if n != DEFAULT and n not in [c for c, _ in collections()]:
        create(n)
    with file_lock(L.lock):
        cfg = read_env(L.core_env)
        cfg["NOTES_DEFAULT"] = n
        write_env(L.core_env, cfg, os.stat(L.core_env).st_mode & 0o777)
    return f"Notes without a folder now go to {n}."


def add(text: str, collection: str | None = None, tags: list | None = None, at: str | None = None, now=None) -> dict:
    """Save a note, then log it on the timeline. Returns the note plus `log`: the emit result (saved, skipped,
    queued, duplicate) so the assistant can tell the user whether the day log got the entry."""
    L = _layout()
    n = _name(collection or default_collection(L))
    text = (text or "").strip()
    if not text:
        raise AipbError("The note is empty.")
    if len(text) > MAX_TEXT:
        raise AipbError(f"The note is longer than {MAX_TEXT} characters.", "Split it into several notes.")
    tags = [t.strip().lower() for t in (tags or []) if t.strip()][:10]
    t = timeline.now_local(L, now)
    with file_lock(L.lock):
        if not os.path.exists(_path(L, n)):
            if n != DEFAULT:
                raise AipbError(f"There is no collection {n}.", f"Create it first: `aipb notes collections add {n}`. "
                                                                 f"Existing: {', '.join(c for c, _ in collections()) or 'none'}.")
        rows = _read(L, n)
        if len(rows) >= MAX_NOTES:
            raise AipbError(f"{n} already holds {MAX_NOTES} notes.", "Start another collection or remove old notes.")
        rec = {"id": "n-" + secrets.token_hex(4), "text": text, "tags": tags, "done": False,
               "created": t.replace(microsecond=0).isoformat(), "updated": t.replace(microsecond=0).isoformat()}
        rows.append(rec)
        _write(L, n, rows)
    first = text.splitlines()[0]
    label = f"Note in {n}: {first[:120]}" + ("…" if len(first) > 120 or "\n" in text else "")
    try:
        log = timeline.emit("notes", label, at=at, category="idea" if "idea" in timeline.settings(L)["categories"] else "other",
                            ref={"kind": "note", "id": f"{n}/{rec['id']}"}, key=f"note:{rec['id']}", now=now)
    except AipbError as e:  # the note is safe; only the log line failed
        log = {"status": "failed", "why": e.message}
    return {**rec, "collection": n, "log": log}


def _locate(L: Layout, ref: str) -> tuple:
    """(collection, rows, index) for "<collection>/<id>" or a bare id (searched in every collection)."""
    if "/" in ref:
        c, i = ref.split("/", 1)
        c = _name(c)
        rows = _read(L, c)
        for k, r in enumerate(rows):
            if r["id"] == i:
                return c, rows, k
    else:
        for c, _ in collections():
            rows = _read(L, c)
            for k, r in enumerate(rows):
                if r["id"] == ref:
                    return c, rows, k
    raise AipbError(f"No note {ref}.", "Find it with `aipb notes list` or `aipb notes find`.")


def list_notes(collection: str | None = None, limit: int = 20) -> list:
    L = _layout()
    names = [_name(collection)] if collection else [c for c, _ in collections()]
    out = []
    for c in names:
        for r in _read(L, c):
            out.append({**r, "collection": c})
    out.sort(key=lambda r: r["created"], reverse=True)
    return out[:max(limit, 1)]


def find(query: str, collection: str | None = None) -> list:
    words = [w for w in query.lower().split() if w]
    if not words:
        raise AipbError("Give a word to look for.")
    out = []
    for r in list_notes(collection, limit=10 ** 6):
        hay = (r["text"] + " " + " ".join(r["tags"])).lower()
        if all(w in hay for w in words):
            out.append(r)
    return out


def edit(ref: str, text: str | None = None, tags: list | None = None, done: bool | None = None) -> dict:
    L = _layout()
    with file_lock(L.lock):
        c, rows, k = _locate(L, ref)
        if text is not None:
            if not text.strip() or len(text) > MAX_TEXT:
                raise AipbError(f"A note needs 1 to {MAX_TEXT} characters.")
            rows[k]["text"] = text.strip()
        if tags is not None:
            rows[k]["tags"] = [t.strip().lower() for t in tags if t.strip()][:10]
        if done is not None:
            rows[k]["done"] = done
        rows[k]["updated"] = timeline.now_local(L).replace(microsecond=0).isoformat()
        _write(L, c, rows)
        return {**rows[k], "collection": c}


def move(ref: str, to: str) -> str:
    L = _layout()
    dest = _name(to)
    with file_lock(L.lock):
        c, rows, k = _locate(L, ref)
        if not os.path.exists(_path(L, dest)):
            raise AipbError(f"There is no collection {dest}.", f"Create it first: `aipb notes collections add {dest}`.")
        rec = rows.pop(k)
        target = _read(L, dest)
        if len(target) >= MAX_NOTES:
            raise AipbError(f"{dest} is full.")
        target.append(rec)
        _write(L, dest, target)
        _write(L, c, rows)
    return f"Moved {rec['id']} from {c} to {dest}. (Its day-log line still points at the old place.)"


def remove(ref: str) -> str:
    L = _layout()
    with file_lock(L.lock):
        c, rows, k = _locate(L, ref)
        rec = rows.pop(k)
        _write(L, c, rows)
    return f"Removed {rec['id']} from {c}."


def export(collection: str, out_path: str, fmt: str = "md") -> str:
    """Write one collection to a new file (0600): the user's way out to any other app. Refuses to overwrite."""
    L = _layout()
    n = _name(collection)
    if fmt not in ("md", "json"):
        raise AipbError("Format must be md or json.")
    if not os.path.exists(_path(L, n)):
        raise AipbError(f"No collection {n}.")
    if os.path.exists(out_path):
        raise AipbError(f"{out_path} already exists.", "Pick a new file name; nothing is overwritten.")
    rows = _read(L, n)
    if fmt == "json":
        body = json.dumps(rows, ensure_ascii=False, indent=1) + "\n"
    else:
        body = f"# {n}\n\n" + "\n".join(
            f"- [{'x' if r['done'] else ' '}] {r['text']}" + (f"  _{' '.join('#' + t for t in r['tags'])}_" if r["tags"] else "")
            + f"  ({r['created'][:10]})" for r in rows) + "\n"
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    return f"Wrote {len(rows)} note(s) to {out_path} (only you can read it)."


def line(r: dict) -> str:
    first = r["text"].splitlines()[0]
    tags = f"  #{' #'.join(r['tags'])}" if r["tags"] else ""
    return f"{r['collection']}/{r['id']}  {'[x] ' if r['done'] else ''}{first[:100]}{tags}"
