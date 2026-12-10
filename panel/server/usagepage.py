"""AI usage for the panel: the three honest layers from `aipb.usage`, cached for a minute (DESIGN.md 26.6).

The remaining Claude quota is never returned or guessed (`quota_remaining` is always null and the page says why).
Reading the transcripts can touch many files, so one scan at a time runs and the answer is kept for a minute.
Provider cards (an API-key usage reader, another agent) appear only when a provider answered."""
from __future__ import annotations

import threading
import time

TTL = 60.0
_lock = threading.Lock()


def usage(panel) -> dict:
    now = time.monotonic()
    hit = getattr(panel, "_usage_cache", None)
    if hit and now - hit[0] < TTL:
        return hit[1]
    with _lock:
        hit = getattr(panel, "_usage_cache", None)
        if hit and time.monotonic() - hit[0] < TTL:
            return hit[1]
        from aipb import api
        data = api.usage_info(panel.L)
        data["providers"] = {k: v for k, v in (data.get("providers") or {}).items()
                             if isinstance(v, dict) and v.get("available") is not False}
        data["quota_remaining"] = None
        panel._usage_cache = (time.monotonic(), data)
        return data


def h_usage(c):
    return usage(c.panel)
