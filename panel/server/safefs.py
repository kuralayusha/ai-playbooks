"""Reading files that a playbook or the user wrote, without ever leaving the folder they belong to.

Every path component below `base` is opened with O_NOFOLLOW, so a symlink (to /etc/passwd, to another playbook, to the
secrets folder) is refused instead of followed. Only regular files are read, never a FIFO or a device, and never more
than the given number of bytes."""
from __future__ import annotations

import os
import stat

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _name_ok(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part and "\x00" not in part


def open_dir(base: str, parts=()) -> int | None:
    """A file descriptor of base/parts..., or None. The caller closes it."""
    try:
        fd = os.open(base, _DIR)
        for part in parts:
            if not _name_ok(part):
                os.close(fd)
                return None
            try:
                nxt = os.open(part, _DIR, dir_fd=fd)
            finally:
                os.close(fd)
            fd = nxt
        return fd
    except OSError:
        return None


def read(base: str, rel: str, limit: int, tail: bool = False) -> tuple:
    """(bytes or None, truncated) for the regular file base/rel. `tail` gives the last `limit` bytes of a big file;
    otherwise a file over the limit gives (None, True)."""
    parts = rel.split("/")
    if not all(_name_ok(p) for p in parts):
        return None, False
    dfd = open_dir(base, parts[:-1])
    if dfd is None:
        return None, False
    try:
        fd = os.open(parts[-1], _FILE, dir_fd=dfd)
    except OSError:
        return None, False
    finally:
        os.close(dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, False
        cut = st.st_size > limit
        if cut and not tail:
            return None, True
        if cut:
            os.lseek(fd, st.st_size - limit, os.SEEK_SET)
        chunks, left = [], limit
        while left > 0:
            chunk = os.read(fd, min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks), cut
    except OSError:
        return None, False
    finally:
        os.close(fd)


def listdir(base: str, parts=()) -> list:
    fd = open_dir(base, parts)
    if fd is None:
        return []
    try:
        return os.listdir(fd)
    except OSError:
        return []
    finally:
        os.close(fd)
