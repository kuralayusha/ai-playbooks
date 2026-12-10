"""Channel configuration and sending. Playbooks call `send()`; people use `aipb channel ...`.

Non-secret settings: <root>/config/channel-<id>.env   Secrets: <root>/secrets/channel-<id>.env (0600)
"""
from __future__ import annotations

import datetime
import json
import os
import uuid

from . import channels, events, layout, quiet, style

try:  # optional: a missing or broken AI module must never stop an alert
    from . import translate
except Exception:  # noqa: BLE001
    translate = None
from .layout import Layout
from .util import AipbError, LockBusy, atomic_write, file_lock, now_iso, read_env, write_env


def _layout() -> Layout:
    root = layout.find_root()
    if not root or not Layout(root).is_installed():
        raise AipbError("AI Playbooks core is not installed.", "Run `aipb init` first.")
    return Layout(root)


def _paths(L: Layout, cid: str) -> tuple:
    return L.p("config", f"channel-{cid}.env"), L.secret(f"channel-{cid}")


def load(cid: str, L: Layout | None = None):
    L = L or _layout()
    cls = channels.get(cid)
    cfg_path, sec_path = _paths(L, cid)
    if not os.path.exists(cfg_path):
        raise AipbError(f"Channel {cid} is not set up.", f"Set it up with `aipb channel add {cid}`.")
    cfg = {**read_env(cfg_path), **read_env(sec_path)}
    return cls(cfg)


def configured(L: Layout | None = None) -> list:
    L = L or _layout()
    return sorted(f[len("channel-"):-4] for f in os.listdir(L.config_dir)
                  if f.startswith("channel-") and f.endswith(".env"))


def add(cid: str, answers: dict) -> str:
    L = _layout()
    cls = channels.get(cid)
    known = {q["key"] for q in cls.questions}
    unknown = sorted(set(answers) - known)
    if unknown:
        raise AipbError(f"Unknown keys for {cid}: {', '.join(unknown)}", f"Known: {', '.join(sorted(known))}")
    cfg_path, sec_path = _paths(L, cid)
    existing = {**read_env(cfg_path), **read_env(sec_path)}  # e.g. secrets set earlier with `aipb secret set`
    cfg, sec, missing = {}, {}, []
    for q in cls.questions:
        v = answers.get(q["key"]) or existing.get(q["key"]) or q.get("default") or ""
        if not v and q.get("required"):
            missing.append(q["key"])
        if q.get("choices") and v and v not in q["choices"]:
            raise AipbError(f"{q['key']} must be one of: {', '.join(q['choices'])}.")
        (sec if q.get("secret") else cfg)[q["key"]] = v
    if missing:
        raise AipbError(f"Missing for {cid}: {', '.join(missing)}",
                        f"See the guide: core/guides/{cls.guide}" if cls.guide else "")
    cls({**cfg, **sec}).validate()
    write_env(cfg_path, cfg)
    if not os.path.exists(sec_path):
        atomic_write(sec_path, "", 0o600)
    write_env(sec_path, sec, 0o600)
    return f"Channel {cid} saved. Next: `aipb channel test {cid}`."


def remove(cid: str, detach: bool = False) -> str:
    """Remove a channel. Routes and bundles that send to it are listed first and the removal is refused until the
    user decides (`detach=True` = take the channel out of all of them; one left without a channel is switched off)."""
    from . import delivery
    L = _layout()
    channels.get(cid)
    users = delivery.users_of_channel(L, cid)
    if users and not detach:
        raise AipbError(f"{cid} is still used by: {', '.join(users)}.",
                        "Ask the user: move them to another channel (`aipb delivery route set` / `bundle set`), "
                        "or remove the channel with --detach (what only used this channel is switched off).")
    extra = ""
    if users:
        extra = " " + "; ".join(delivery.detach_channel(L, cid)) + "."
    gone = False
    for p in _paths(L, cid):
        if os.path.exists(p):
            os.unlink(p)
            gone = True
    return (f"Channel {cid} removed." if gone else f"Channel {cid} was not set up.") + extra


def _mask(text: str, secrets: list) -> str:
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    return text


def _log(L: Layout, line: str) -> None:
    path = L.p("logs", "notify.log")
    if os.path.exists(path) and os.path.getsize(path) > 256 * 1024:
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{now_iso()} {line}\n")


def send(channel_ids, title: str, body: str = "", severity: str = "info", link: str = "",
         source: str = "", quiet_ok: bool = False) -> dict:
    """Send to every listed channel. Returns {channel: "ok" | error text}. Never raises for a channel failure,
    so one broken channel can't stop the others. During quiet hours (quiet.py) only `critical` (or quiet_ok=True)
    is delivered; the rest is held for the digest and every channel answers "held"."""
    L = _layout()
    if getattr(channel_ids, "mode", "on") != "on":  # delivery route set to off/ask: the user chose "no push" (§25)
        _log(L, f"{source or '-'} {severity} not sent (route is {channel_ids.mode})")
        events.notification("-", "off", source, severity, title, body, link, L)
        return {"-": "off"}
    if isinstance(channel_ids, str):
        channel_ids = [c.strip() for c in channel_ids.split(",") if c.strip()]
    if not channel_ids:
        raise AipbError("No channel given.", f"Set up one with `aipb channel add`. Configured: {configured(L)}")
    msg = channels.Message(title, body, severity, link)  # also validates the severity
    if source != DIGEST_SOURCE:  # --- quiet hours (C3)
        if quiet.is_quiet(L):
            if severity != "critical" and not quiet_ok:
                _hold(L, channel_ids, title, body, severity, link, source)
                for cid in channel_ids:
                    events.notification(cid, "held", source, severity, title, body, link, L)
                return {cid: "held" for cid in channel_ids}
        else:
            _flush_quietly(L)  # first send after quiet hours ended
    try:
        # AI_TRANSLATE=on only; otherwise unchanged. Any failure sends the original text.
        title2, body2 = translate.apply(L, msg.title, msg.body, source, severity) if translate else (msg.title, msg.body)
    except Exception:  # noqa: BLE001
        title2, body2 = msg.title, msg.body
    if (title2, body2) != (msg.title, msg.body):
        msg = channels.Message(title2, body2, severity, link, host=msg.host)
    results = {}
    for cid in channel_ids:
        secrets = []
        try:
            ch = load(cid, L)
            secrets = ch.secrets()
            ch.send(msg)
            results[cid] = "ok"
        except AipbError as e:
            results[cid] = _mask(e.message + (f" Hint: {e.hint}" if e.hint else ""), secrets)
        except Exception as e:  # a bug in one channel must not hide the alert from the others
            results[cid] = _mask(f"Unexpected error: {e.__class__.__name__}: {e}", secrets)
        _log(L, f"{source or '-'} {severity} {cid}: {'ok' if results[cid] == 'ok' else 'FAILED ' + results[cid]}")
        events.notification(cid, results[cid], source, severity, msg.title, msg.body, link, L)
    return results


def is_held(result) -> bool:
    """True when `send()` kept the message for the quiet-hours digest (every channel answered "held")."""
    vals = list(result.values()) if isinstance(result, dict) else []
    return bool(vals) and all(v == "held" for v in vals)


def delivered(result) -> bool:
    """True when the message is the user's business now: at least one channel answered "ok", or it was "held"
    (accepted; it arrives in the digest after quiet hours), or the route is off ("off": the user chose no push; nothing
    to retry). A playbook that retries on failure must use this:
    retrying a held message would only hold it again, every run. Use `== "ok"` only when it matters that the
    text really reached a person now (e.g. a channel test)."""
    vals = list(result.values()) if isinstance(result, dict) else []
    return any(v == "ok" for v in vals) or is_held(result) or (bool(vals) and all(v == "off" for v in vals))


def test(cid: str) -> str:
    t = style.messages()
    res = send([cid], t("test.title"), t("test.body"), "info", source="test")
    if res[cid] != "ok":
        raise AipbError(f"Test message on {cid} failed: {res[cid]}")
    return (f"Test message sent on {cid}. Ask the user to confirm it arrived. "
            "Then run `aipb legend` and show the user what the symbols mean (references/language-and-style.md).")


def discover(cid: str) -> list:
    """Telegram only: list chats that wrote to the bot, so nobody has to look up a chat id."""
    if cid != "telegram":
        raise AipbError(f"Discover is only available for telegram, not {cid}.")
    L = _layout()
    cfg_path, sec_path = _paths(L, "telegram")
    cfg = {**read_env(cfg_path), **read_env(sec_path)}
    if not cfg.get("BOT_TOKEN"):
        raise AipbError("Save the bot token first.",
                        "Ask the user to run `aipb secret set channel-telegram BOT_TOKEN` (hidden input).")
    return channels.Telegram(cfg).discover()


# --- quiet hours: held messages and the digest (DESIGN.md §19) -----------------------------------
DIGEST_SOURCE = "aipb-digest"
HELD_MAX_ENTRIES = 500
HELD_MAX_BYTES = 256 * 1024
HELD_BODY_MAX = 600       # per message; callers already built the text, we only bound its size
DIGEST_BODY_MAX = 160


def _held_path(L: Layout, create: bool = True) -> str:
    d = L.p("state")  # inside the owned root: `uninstall --all` removes it with everything else
    if create:
        os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, "held.jsonl")


def _load_held(path: str) -> tuple:
    """(entries, dropped). A {"dropped": n} line counts messages thrown away by the size cap."""
    entries, dropped = [], 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if "dropped" in rec:
                    dropped += int(rec["dropped"])
                elif "id" in rec and "title" in rec:
                    entries.append(rec)
    except FileNotFoundError:
        pass
    return entries, dropped


def _save_held(path: str, entries: list, dropped: int) -> None:
    lines = [json.dumps(e, sort_keys=True) for e in entries]
    size = sum(len(l.encode("utf-8")) + 1 for l in lines)
    while lines and (len(lines) > HELD_MAX_ENTRIES or size > HELD_MAX_BYTES):
        size -= len(lines.pop(0).encode("utf-8")) + 1  # oldest first
        dropped += 1
    if not lines and not dropped:
        if os.path.exists(path):
            os.unlink(path)
        return
    head = [json.dumps({"dropped": dropped})] if dropped else []
    atomic_write(path, "\n".join(head + lines) + "\n", 0o600)


def _hold(L: Layout, channel_ids: list, title: str, body: str, severity: str, link: str, source: str) -> None:
    rec = {"id": uuid.uuid4().hex, "ts": quiet.now_utc().replace(microsecond=0).isoformat(),
           "source": source or "-", "severity": severity, "title": title.strip(),
           "body": body.strip()[:HELD_BODY_MAX], "link": link, "channels": list(channel_ids)}
    path = _held_path(L)
    with file_lock(path + ".lock"):
        entries, dropped = _load_held(path)
        _save_held(path, entries + [rec], dropped)
    _log(L, f"{source or '-'} {severity} held (quiet hours)")


def held_count(L: Layout | None = None) -> int:
    """Messages waiting for the digest (including ones the size cap already dropped)."""
    entries, dropped = _load_held(_held_path(L or _layout(), create=False))
    return len(entries) + dropped


def _digest(L: Layout, entries: list, dropped: int) -> tuple:
    s = quiet.settings(L)
    t = style.messages(L)
    by_source = {}
    for e in entries:
        by_source.setdefault(e["source"], []).append(e)
    total = len(entries) + dropped
    form = "one" if total == 1 else "other"
    window = f" ({quiet.fmt(s['start'])}-{quiet.fmt(s['end'])})" if s["on"] else ""
    out = [t(f"digest.head.{form}", count=total, window=window)]
    if dropped:
        out.append(t("digest.dropped", count=dropped))
    for src in sorted(by_source):
        out += ["", f"{src}: {len(by_source[src])}"]
        for e in by_source[src]:
            try:
                stamp = quiet.local(datetime.datetime.fromisoformat(e["ts"]), s["tz"]).strftime("%H:%M")
            except (ValueError, KeyError):
                stamp = "--:--"
            lines = (e.get("body") or "").strip().splitlines()
            first = lines[0][:DIGEST_BODY_MAX] if lines else ""
            out.append(f"- {stamp} {t('sev.' + e['severity'])}: {e['title']}" + (f" - {first}" if first else ""))
    return t(f"digest.title.{form}", count=total), "\n".join(out)


def flush_held(now=None) -> dict:
    """Send ONE digest of everything held, once quiet hours are over. Returns
    {"status": "empty" | "quiet" | "busy" | "sent" | "failed", "count": n, "results": {...}}.
    Held messages are removed only after at least one channel accepted the digest.
    `now`: epoch seconds or datetime (default: the clock)."""
    L = _layout()
    if quiet.is_quiet(L, now):
        return {"status": "quiet", "count": held_count(L)}
    path = _held_path(L, create=False)
    if not os.path.exists(path):
        return {"status": "empty", "count": 0}
    try:
        with file_lock(path + ".flush", blocking=False):
            with file_lock(path + ".lock"):
                entries, dropped = _load_held(path)
            if not entries and not dropped:
                return {"status": "empty", "count": 0}
            targets = []
            for e in entries:
                targets += [c for c in e.get("channels", []) if c not in targets]
            targets = targets or configured(L)
            title, body = _digest(L, entries, dropped)
            results = send(targets, title, body, "info", source=DIGEST_SOURCE) if targets else {}
            count = len(entries) + dropped
            if not any(v == "ok" for v in results.values()):
                return {"status": "failed", "count": count, "results": results}
            gone = {e["id"] for e in entries}
            with file_lock(path + ".lock"):  # keep whatever arrived while we were sending
                new, new_dropped = _load_held(path)
                _save_held(path, [e for e in new if e["id"] not in gone], max(new_dropped - dropped, 0))
            return {"status": "sent", "count": count, "results": results}
    except LockBusy:
        return {"status": "busy", "count": 0}


def _flush_quietly(L: Layout) -> None:
    """Called from send(): nearly free when nothing is held, never raises."""
    try:
        if os.path.exists(_held_path(L, create=False)):
            flush_held()
    except Exception as e:
        _log(L, f"flush failed: {e.__class__.__name__}")
