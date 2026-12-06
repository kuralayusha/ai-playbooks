"""Where things live. One root folder holds everything; see DESIGN.md §6."""
from __future__ import annotations

import os

SYSTEM_ROOT = "/opt/ai-playbooks"
MARKER = ".aipb-root"
SOURCE_CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def home() -> str:
    return os.path.expanduser("~")


def user_root() -> str:
    return os.path.join(home(), ".ai-playbooks")


def default_root(scope: str) -> str:
    if os.environ.get("AIPB_ROOT"):
        return os.environ["AIPB_ROOT"]
    return SYSTEM_ROOT if scope == "system" else user_root()


def find_root() -> str | None:
    """Root of an existing install: env override, the install this aipb runs from, then known places."""
    env = os.environ.get("AIPB_ROOT")
    if env:
        return env
    candidates = [os.path.dirname(SOURCE_CORE)]
    candidates += [SYSTEM_ROOT, user_root()] if os.geteuid() == 0 else [user_root(), SYSTEM_ROOT]
    for c in candidates:
        if os.path.isfile(os.path.join(c, MARKER)):
            return c
    return None


class Layout:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)

    def p(self, *parts) -> str:
        return os.path.join(self.root, *parts)

    @property
    def marker(self):
        return self.p(MARKER)

    @property
    def registry(self):
        return self.p("registry.json")

    @property
    def journal_dir(self):
        return self.p("journal")

    def journal(self, name: str) -> str:
        return self.p("journal", f"{name}.jsonl")

    @property
    def core(self):
        return self.p("core")

    @property
    def config_dir(self):
        return self.p("config")

    @property
    def core_env(self):
        return self.p("config", "core.env")

    @property
    def secrets_dir(self):
        return self.p("secrets")

    def secret(self, name: str) -> str:
        return self.p("secrets", f"{name}.env")

    @property
    def knowledge(self):
        return self.p("knowledge")

    @property
    def playbooks(self):
        return self.p("playbooks")

    def pb(self, pid: str, *parts) -> str:
        return self.p("playbooks", pid, *parts)

    @property
    def lock(self):
        return self.p(".lock")

    def is_installed(self) -> bool:
        return os.path.isfile(self.marker) and os.path.isfile(self.registry)


def skill_link() -> str:
    return os.path.join(home(), ".claude", "skills", "ai-playbooks")


def bin_link(scope: str) -> str:
    if os.environ.get("AIPB_BIN_DIR"):
        return os.path.join(os.environ["AIPB_BIN_DIR"], "aipb")
    if scope == "system":
        return "/usr/local/bin/aipb"
    return os.path.join(home(), ".local", "bin", "aipb")
