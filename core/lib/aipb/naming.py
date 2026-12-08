"""The assistant's name (`aipb name`). See DESIGN.md §20.

The name is stored as ASSISTANT_NAME in config/core.env. It is also written into the `description` line of the
*installed* manager skill (<root>/core/skill/SKILL.md), so Claude Code loads the skill whenever the user says the
name, in any session on this machine. The copy in the repository stays generic. `aipb update-core` calls
`reapply` after replacing core, so the name survives updates.
"""
from __future__ import annotations

import os
import re
import unicodedata

from . import manager
from .journal import Journal
from .util import AipbError, atomic_write, file_lock, read_env, write_env

KEY = "ASSISTANT_NAME"
MAX_LEN = 30
# Marks the sentence we add to the description, so it can be found and replaced again.
MARK = " Also use when the user addresses the assistant by name, i.e. says "
_TAIL_RE = re.compile(re.escape(MARK) + r".*$")


def validate(name: str) -> str:
    name = (name or "").strip()
    ok = (1 <= len(name) <= MAX_LEN
          and any(unicodedata.category(c)[0] in "LN" for c in name)
          and all(unicodedata.category(c)[0] in "LNM" or c in " -" for c in name))
    if not ok:
        raise AipbError(f"'{name}' is not a usable name.",
                        f"Use 1-{MAX_LEN} characters: letters (any language), digits, spaces and hyphens.")
    return name


def _skill_file(L) -> str:
    return L.p("core", "skill", "SKILL.md")


def describe(name: str) -> str:
    return (f'{MARK}"{name}" or "{name}, ..." (for example "{name}, what can you do", "{name} help", '
            f'"{name}, check for updates"), because that is the name the user gave to this assistant.')


def _rewrite_description(text: str, name: str | None) -> str:
    """Return SKILL.md text whose frontmatter description ends with the name sentence (or without it)."""
    out, fences, seen = [], 0, False
    for line in text.split("\n"):
        if line.strip() == "---":
            fences += 1
        elif fences == 1 and line.startswith("description:") and not seen:
            seen = True
            line = _TAIL_RE.sub("", line).rstrip()
            if name:
                line += describe(name)
        out.append(line)
    if not seen:
        raise AipbError("The installed skill has no description line to extend.")
    return "\n".join(out)


def _apply(L, name: str | None) -> None:
    path = _skill_file(L)
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        old = f.read()
    new = _rewrite_description(old, name)
    if new != old:
        atomic_write(path, new, os.stat(path).st_mode & 0o777)


def current(L) -> str:
    return read_env(L.core_env).get(KEY, "")


def reapply(L) -> None:
    """After `update-core` replaced the skill: put the user's name back into its description."""
    name = current(L)
    if name:
        _apply(L, name)


def _store(L, name: str) -> None:
    with file_lock(L.lock):
        J = Journal(L.journal("core"), L.root)
        cfg = read_env(L.core_env)
        previous = cfg.get(KEY, "")
        if name:
            cfg[KEY] = name
        else:
            cfg.pop(KEY, None)
        mode = os.stat(L.core_env).st_mode & 0o777 if os.path.exists(L.core_env) else 0o644
        with J.step("skill_name", path=_skill_file(L), name=name, previous=previous):
            write_env(L.core_env, cfg, mode)
            _apply(L, name or None)


def set_name(name: str) -> str:
    name = validate(name)
    _store(manager.require_root(), name)
    return (f'Your assistant is now called {name}. In any Claude Code session on this computer, '
            f'just say "{name}, ..." and it answers.')


def clear() -> str:
    _store(manager.require_root(), "")
    return "The assistant name was removed; the skill answers to its generic description again."


def show() -> str:
    n = current(manager.require_root())
    return n or "(no name set; `aipb name set <Name>` gives the assistant one)"
