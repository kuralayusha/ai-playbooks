"""Messages in the user's language, for scripts that run without an AI.

A playbook keeps its user-facing text in catalogs next to its code:

    messages/en.json    required, the source of truth: {"key": "text with {placeholders}"}
    messages/<lang>.json   optional translations (the assistant writes one at install time)
    messages.json       optional, the user's own wording; wins over everything (flat key -> text)
                        (installed playbooks keep the code, and so the catalogs, in <playbook>/code/messages/;
                        messages.json stays in <playbook>/)

    from aipb import i18n
    t = i18n.load()                      # reads AIPB_PLAYBOOK_DIR and LANGUAGE from core.env
    title = t("down.title", name="shop") # a missing key falls back to en, then to the key itself

LANGUAGE in config/core.env is a code such as "tr" or "de-AT"; "auto" or empty means en. A translation that
does not fit (missing placeholder, bad format) is ignored for that one message and the English text is used,
so a wrong translation can never stop an alert. `check()` finds such problems before they matter.
"""
import json
import os
import re
import string

from .util import read_env

_FIELD = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


def language(core_env: str = None) -> str:
    """The configured language code, lower-case; 'en' for auto/empty/unreadable."""
    path = core_env or os.environ.get("AIPB_CORE_ENV", "")
    lang = (read_env(path).get("LANGUAGE", "") if path else "").strip().lower()
    return lang if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})?", lang) else "en"


def fields(text: str) -> set:
    return set(_FIELD.findall(text))


def catalog_dir(pdir: str) -> str:
    """Where the catalogs live: an installed playbook keeps its code in <pdir>/code/, a repo checkout or the
    core folder has messages/ directly under it."""
    for cand in (os.path.join(pdir, "code", "messages"), os.path.join(pdir, "messages")):
        if os.path.isfile(os.path.join(cand, "en.json")):
            return cand
    return os.path.join(pdir, "messages")


class Messages:
    def __init__(self, pdir: str, lang: str = "en"):
        self.lang = lang
        mdir = catalog_dir(pdir)
        self.custom = _read_json(os.path.join(pdir, "messages.json"))  # the user's wording, in the playbook folder
        self.en = _read_json(os.path.join(mdir, "en.json"))
        self.tr = {}
        for code in dict.fromkeys([lang, lang.split("-")[0]]):
            if code != "en":
                self.tr.update({k: v for k, v in _read_json(os.path.join(mdir, f"{code}.json")).items()
                                if k not in self.tr})

    def _fill(self, text: str, values: dict):
        try:
            return text.format_map(_Safe(values)) if fields(text) <= set(values) else None
        except (ValueError, IndexError, KeyError, AttributeError):
            return None

    def t(self, key: str, **values) -> str:
        for source in (self.custom, self.tr, self.en):
            if key in source:
                out = self._fill(source[key], values)
                if out is not None:
                    return out
        return key

    __call__ = t


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def load(pdir: str = None, lang: str = None) -> Messages:
    return Messages(pdir or os.environ.get("AIPB_PLAYBOOK_DIR", "."), lang or language())


def check(pdir: str) -> list:
    """Problems in a playbook's catalogs, as plain sentences. Empty list = fine."""
    problems = []
    mdir = catalog_dir(pdir)
    en = _read_json(os.path.join(mdir, "en.json"))
    if not en:
        return ["messages/en.json is missing or empty."]
    files = sorted(f for f in os.listdir(mdir) if f.endswith(".json") and f != "en.json")
    files.append("../messages.json") if os.path.exists(os.path.join(pdir, "messages.json")) else None
    for f in files:
        cat = _read_json(os.path.join(mdir, f))
        for key, text in cat.items():
            if key not in en:
                problems.append(f"{f}: '{key}' does not exist in en.json.")
            elif fields(text) != fields(en[key]):
                problems.append(f"{f}: '{key}' must use exactly the placeholders {sorted(fields(en[key]))}.")
        if not f.startswith(".."):
            missing = sorted(set(en) - set(cat))
            if missing:
                problems.append(f"{f}: {len(missing)} message(s) not translated yet (English is used): {', '.join(missing[:5])}"
                                + (" ..." if len(missing) > 5 else ""))
    return problems
