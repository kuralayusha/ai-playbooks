"""Write-ahead journal of every system change; see DESIGN.md §7.

Each step appends an 'intent' record before acting and a 'done' record after. Undo replays all steps
(intent-only ones too) in reverse, so even a crashed install can be removed cleanly.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading

from . import schedule, units
from .util import AipbError, is_within


def _maybe_crash(op: str) -> None:
    """Test hook: AIPB_TEST_CRASH_AT=<op> kills the process right after the intent is recorded."""
    if os.environ.get("AIPB_TEST_CRASH_AT") == op:
        os._exit(99)


_ACTION_LOCK = threading.Lock()  # panel threads number their action records one at a time


class Journal:
    def __init__(self, path: str, root: str):
        self.path = path
        self.root = root

    def _records(self) -> list:
        recs = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        recs.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # torn last line after a crash
        except FileNotFoundError:
            pass
        return recs

    def steps(self) -> list:
        """One entry per step (by seq), keeping the latest state."""
        by_seq = {}
        for r in self._records():
            by_seq[r["seq"]] = r
        return [by_seq[k] for k in sorted(by_seq)]

    def _append(self, rec: dict) -> None:
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    @contextlib.contextmanager
    def step(self, op: str, **data):
        seq = len(self.steps()) + 1
        rec = {"seq": seq, "op": op, **data}
        self._append({**rec, "state": "intent"})
        _maybe_crash(op)
        yield
        self._append({**rec, "state": "done"})

    @contextlib.contextmanager
    def action(self, name: str, **data):
        """A record of something done *through* the journal's owner that changes no system object by itself (a panel
        action: pause, schedule, route, settings). 'intent' before, 'done' after, 'failed' if it raised. Undo skips it,
        so removing the owner leaves nothing behind. Safe to call from several threads of one process."""
        with _ACTION_LOCK:
            seq = len(self.steps()) + 1
            rec = {"seq": seq, "op": "action", "action": name, **data}
            self._append({**rec, "state": "intent"})
        try:
            yield
        except BaseException:
            with _ACTION_LOCK:
                self._append({**rec, "state": "failed"})
            raise
        with _ACTION_LOCK:
            self._append({**rec, "state": "done"})

    # --- typed helpers -------------------------------------------------------------------------

    def owned_dir(self, path: str, mode: int = 0o755) -> None:
        """A directory inside the root that we own completely (removed with its contents on undo)."""
        if not is_within(path, self.root):
            raise AipbError(f"Refusing to own a directory outside the root: {path}")
        with self.step("dir", path=path):
            os.makedirs(path, exist_ok=True)
            os.chmod(path, mode)

    def ensure_dir(self, path: str) -> None:
        """A directory outside the root (e.g. ~/.claude/skills). Undo removes it only if we created it and it's empty."""
        if os.path.isdir(path):
            return
        parent = os.path.dirname(path)
        self.ensure_dir(parent)
        with self.step("ensure_dir", path=path):
            os.makedirs(path, exist_ok=True)

    def file(self, path: str, content: str, mode: int = 0o644) -> None:
        if not is_within(path, self.root):
            raise AipbError(f"Refusing to write a file outside the root: {path}")
        from .util import atomic_write
        with self.step("file", path=path):
            atomic_write(path, content, mode)

    def symlink(self, path: str, target: str) -> None:
        if os.path.lexists(path):
            if os.path.islink(path) and os.readlink(path) == target:
                return
            raise AipbError(f"{path} already exists and is not our link.",
                            "Move it away or tell the assistant what it is before continuing.")
        self.ensure_dir(os.path.dirname(path))
        with self.step("symlink", path=path, target=target):
            os.symlink(target, path)

    def schedule(self, marker: str, spec: str, command: str) -> None:
        with self.step("schedule", marker=marker, spec=spec):
            schedule.backend().add(marker, spec, command)

    def unit(self, name: str, path: str, content: str) -> None:
        """A systemd user unit: written, enabled and started now; undo disables, stops and deletes it."""
        if not name.endswith(".service") or os.path.basename(path) != name:
            raise AipbError(f"Invalid unit name {name!r}.")
        self.ensure_dir(os.path.dirname(path))
        with self.step("unit", name=name, path=path):
            from .util import atomic_write
            atomic_write(path, content, 0o644)
            units.systemctl("daemon-reload", check=True)
            units.systemctl("enable", "--now", name, check=True)

    def forget_schedule(self, marker: str) -> None:
        """The schedule was removed on purpose while its owner lives on (e.g. core-poll): drop its step so
        the journal looks as if it never happened. Remaining steps are renumbered."""
        keep = [r for r in self._records() if not (r.get("op") == "schedule" and r.get("marker") == marker)]
        order = sorted({r["seq"] for r in keep})
        renum = {old: i + 1 for i, old in enumerate(order)}
        text = "".join(json.dumps({**r, "seq": renum[r["seq"]]}, sort_keys=True) + "\n" for r in keep)
        from .util import atomic_write
        atomic_write(self.path, text, os.stat(self.path).st_mode & 0o777 if os.path.exists(self.path) else 0o644)

    # --- undo --------------------------------------------------------------------------------

    def undo(self) -> list:
        """Reverse every step. Returns human-readable notes. Tolerates items that are already gone."""
        notes = []
        for s in reversed(self.steps()):
            op, path = s["op"], s.get("path")
            try:
                if op == "dir":
                    if not is_within(path, self.root):
                        notes.append(f"skipped (outside root): {path}")
                    elif os.path.isdir(path):
                        shutil.rmtree(path)
                        notes.append(f"removed {path}")
                elif op == "file":
                    if is_within(path, self.root) and os.path.lexists(path):
                        os.unlink(path)
                        notes.append(f"removed {path}")
                elif op == "symlink":
                    if os.path.islink(path) and os.readlink(path) == s["target"]:
                        os.unlink(path)
                        notes.append(f"removed link {path}")
                    elif os.path.lexists(path):
                        notes.append(f"left alone (changed by someone else): {path}")
                elif op == "ensure_dir":
                    if os.path.isdir(path) and not os.listdir(path):
                        os.rmdir(path)
                        notes.append(f"removed empty {path}")
                elif op == "schedule":
                    if schedule.backend().remove(s["marker"]):
                        notes.append(f"removed schedule {s['marker']}")
                elif op == "unit":
                    with contextlib.suppress(AipbError, OSError):
                        units.systemctl("disable", "--now", s["name"])
                    if os.path.lexists(path):
                        os.unlink(path)
                        notes.append(f"removed unit {s['name']}")
                    with contextlib.suppress(AipbError, OSError):
                        units.systemctl("daemon-reload")
                elif op == "action":
                    pass  # a record of a panel action, nothing to undo
                elif op == "skill_name":
                    pass  # the name lives in core.env and the skill copy; both are removed with their folders
                else:
                    notes.append(f"unknown step {op}, skipped")
            except OSError as e:
                notes.append(f"could not undo {op} {path}: {e}")
        return notes
