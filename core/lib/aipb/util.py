"""Small helpers: errors, atomic writes, env files, locks, versions."""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import tempfile


class AipbError(Exception):
    """An error with a plain-language message and an optional hint for the user/agent."""

    def __init__(self, message: str, hint: str = "", code: int = 1):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


class LockBusy(AipbError):
    pass


ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def check_id(pid: str) -> str:
    if not ID_RE.match(pid or "") or pid.startswith("core"):
        raise AipbError(f"Invalid playbook id: {pid!r}",
                        "Ids are 2-41 chars of a-z, 0-9 and '-', and may not start with 'core'.")
    return pid


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def atomic_write(path: str, data: str, mode: int = 0o644) -> None:
    """Write via temp file + rename, so readers never see a half-written file."""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path: str, obj, mode: int = 0o644) -> None:
    atomic_write(path, json.dumps(obj, indent=2, sort_keys=True) + "\n", mode)


def read_env(path: str) -> dict:
    """Parse KEY=VALUE lines. No shell semantics: what you write is what you get."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v
    except FileNotFoundError:
        pass
    return out


def write_env(path: str, values: dict, mode: int = 0o644) -> None:
    lines = []
    for k, v in values.items():
        v = "" if v is None else str(v)
        if "\n" in v or "\r" in v:
            raise AipbError(f"Value for {k} contains a line break, which is not allowed.")
        lines.append(f"{k}={v}")
    atomic_write(path, "\n".join(lines) + ("\n" if lines else ""), mode)


@contextlib.contextmanager
def file_lock(path: str, blocking: bool = True):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        raise LockBusy(f"Another aipb process holds {path}.", "Wait for it to finish and try again.")
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def parse_version(v: str) -> tuple:
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except (ValueError, AttributeError):
        raise AipbError(f"Invalid version string: {v!r}")


def is_within(path: str, root: str) -> bool:
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")
