"""Language and look of the core's own messages: core text catalogs and notification icons. DESIGN.md §22.

    from aipb import style
    t = style.messages(L)                  # core texts in the user's language; L may be None
    style.icon("critical")                 # "🔴" by default, or what ICONS / ICON_<SEVERITY> in core.env say
    style.legend_lines()                   # one plain line per severity, for `aipb legend`

core.env: LANGUAGE=auto|<code>, ICONS=default|plain|off, ICON_INFO= ICON_WARNING= ICON_CRITICAL= ICON_RESOLVED=
(a non-empty ICON_<SEVERITY> wins in every style). Reading never raises for a missing or broken file.
"""
from __future__ import annotations

import os
import re

from . import i18n, layout
from .util import AipbError, file_lock, read_env, write_env

SEVERITIES = ("info", "warning", "critical", "resolved")
DEFAULT_ICON = {"info": "ℹ️", "warning": "🟠", "critical": "🔴", "resolved": "🟢"}
STYLES = ("default", "plain", "off")
ICON_MAX = 16
LANG_RE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})?$")


def core_env_path(L=None) -> str:
    if L is not None:
        return L.core_env
    env = os.environ.get("AIPB_CORE_ENV")
    if env:
        return env
    root = layout.find_root()
    return os.path.join(root, "config", "core.env") if root else ""


def _env(L=None) -> dict:
    path = core_env_path(L)
    return read_env(path) if path else {}


def messages(L=None) -> i18n.Messages:
    """The core's own texts (core/messages/en.json + <lang>.json) in the configured language."""
    return i18n.load(layout.SOURCE_CORE, i18n.language(core_env_path(L) or None))


def style_name(L=None) -> str:
    s = _env(L).get("ICONS", "").strip().lower()
    return s if s in STYLES else "default"


def icon(severity: str, L=None, t=None) -> str:
    """The symbol in front of a message title ("" when icons are off)."""
    env = _env(L)
    custom = env.get(f"ICON_{severity.upper()}", "").strip()
    if custom:
        return custom
    st = env.get("ICONS", "").strip().lower()
    if st == "off":
        return ""
    if st == "plain":
        return (t or messages(L))(f"icon.plain.{severity}")
    return DEFAULT_ICON.get(severity, "")


def with_icon(severity: str, text: str, L=None) -> str:
    i = icon(severity, L)
    return f"{i} {text}" if i else text


def legend_lines(L=None) -> list:
    t = messages(L)
    return [with_icon(sev, t(f"legend.{sev}"), L) for sev in ("critical", "warning", "resolved", "info")]


def show_lines(L=None) -> list:
    t = messages(L)
    out = [t("icons.style", style=style_name(L))]
    for sev in SEVERITIES:
        out.append(f"  {sev}: {icon(sev, L, t) or t('icons.none')}")
    return out


def _edit(L, change) -> None:
    with file_lock(L.lock):
        env = read_env(L.core_env)
        change(env)
        write_env(L.core_env, env)


def set_icon(L, severity: str, value: str) -> str:
    if severity not in SEVERITIES:
        raise AipbError(f"Unknown severity {severity!r}.", f"Use one of: {', '.join(SEVERITIES)}.")
    value = value.strip()
    if "\n" in value or "\r" in value or len(value) > ICON_MAX:
        raise AipbError("An icon must be a short single-line text.", f"At most {ICON_MAX} characters, for example 🔴.")
    _edit(L, lambda env: env.__setitem__(f"ICON_{severity.upper()}", value))
    return "\n".join(show_lines(L))


def set_style(L, name: str) -> str:
    if name == "reset":
        def change(env):
            for k in [k for k in env if k == "ICONS" or k.startswith("ICON_")]:
                del env[k]
        _edit(L, change)
    elif name in STYLES:
        _edit(L, lambda env: env.__setitem__("ICONS", name))
    else:
        raise AipbError(f"Unknown icon style {name!r}.", f"Use one of: {', '.join(STYLES)}, reset.")
    return "\n".join(show_lines(L))


# --- language ----------------------------------------------------------------------------------

def language_show(L) -> str:
    t = messages(L)
    raw = read_env(L.core_env).get("LANGUAGE", "").strip().lower()
    lang = i18n.language(L.core_env)
    base = lang.split("-")[0]
    have = base == "en" or os.path.isfile(os.path.join(layout.SOURCE_CORE, "messages", f"{base}.json"))
    line = t("language.show", lang=lang, setting=raw or "auto")
    if not have:
        line += " " + t("language.core_missing")
    if lang != "en":
        on = read_env(L.core_env).get("AI_TRANSLATE", "").strip().lower() in ("on", "1", "yes", "true")
        line += " " + t("language.ai_on" if on else "language.ai_off")
    return line


def language_set(L, value: str) -> str:
    v = (value or "").strip().lower()
    if v != "auto" and not LANG_RE.match(v):
        raise AipbError(f"{value!r} is not a language code.",
                        "Use a short code such as en, tr, de, es, fr or pt-br, or `auto`.")
    _edit(L, lambda env: env.__setitem__("LANGUAGE", v))
    return language_show(L)


def check_core() -> list:
    """Problems of the core's own catalogs (see i18n.check)."""
    return i18n.check(layout.SOURCE_CORE)
