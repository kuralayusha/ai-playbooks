"""Hiding secrets in text. Kept apart from `ai.py` so that recording and sending an alert never needs the AI layer."""
from __future__ import annotations

import glob
import os
import re

from .layout import Layout
from .util import read_env

# --- masking -----------------------------------------------------------------------------------

_KEYS = r"password|passwd|pwd|pass|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|auth|credentials?"
_PATTERNS = [
    # key=value / key: value  → keep the key, hide the value
    (re.compile(r"(?i)\b((?:\w*[_-])?(?:" + _KEYS + r"))(\s*[:=]\s*)([\"']?)([^\s\"'&,;]+)"),
     lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}***"),
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{8,}"), lambda m: f"{m.group(1)}{m.group(2)}***"),
    (re.compile(r"(://[^/\s:@]+:)[^/\s@]+@"), lambda m: f"{m.group(1)}***@"),  # https://user:pass@host
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "***"),                            # OpenAI / Anthropic keys
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "***"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "***"),                     # Slack
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "***"),                               # AWS access key id
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "***"),  # JWT
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "***"),
]
# Long hex/base64 blobs (>= 32 chars). Must mix letters and digits, so long words and paths survive.
_BLOB = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}")


def _is_blob(s: str) -> bool:
    return len(s) >= 32 and bool(re.search(r"[0-9]", s)) and bool(re.search(r"[A-Za-z]", s))


def _blob(m) -> str:
    s = m.group(0)
    if "/" in s:  # likely a path: judge each part, so /usr/lib/x86_64-linux-gnu/... survives
        return "/".join("***" if _is_blob(part) else part for part in s.split("/"))
    return "***" if _is_blob(s) else s


def secret_values(L: Layout) -> list:
    """Every value in <root>/secrets/*.env that is long enough to be worth masking, longest first."""
    vals = set()
    for p in glob.glob(os.path.join(L.secrets_dir, "*.env")):
        try:
            env = read_env(p)
        except OSError:
            continue
        for v in env.values():
            v = v.strip()
            for cand in (v, v.strip("\"'")):
                if len(cand) >= 4:
                    vals.add(cand)
    return sorted(vals, key=len, reverse=True)


def mask(text: str, secret_list=()) -> str:
    """Replace known secret values, then token-like strings, with ***."""
    for s in secret_list:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    for rx, repl in _PATTERNS:
        text = rx.sub(repl, text)
    return _BLOB.sub(_blob, text)
