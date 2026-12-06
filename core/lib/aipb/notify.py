"""Channel configuration and sending. Playbooks call `send()`; people use `aipb channel ...`.

Non-secret settings: <root>/config/channel-<id>.env   Secrets: <root>/secrets/channel-<id>.env (0600)
"""
from __future__ import annotations

import os

from . import channels, layout
from .layout import Layout
from .util import AipbError, atomic_write, now_iso, read_env, write_env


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


def remove(cid: str) -> str:
    L = _layout()
    channels.get(cid)
    gone = False
    for p in _paths(L, cid):
        if os.path.exists(p):
            os.unlink(p)
            gone = True
    return f"Channel {cid} removed." if gone else f"Channel {cid} was not set up."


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
         source: str = "") -> dict:
    """Send to every listed channel. Returns {channel: "ok" | error text}. Never raises for a channel failure,
    so one broken channel can't stop the others."""
    L = _layout()
    if isinstance(channel_ids, str):
        channel_ids = [c.strip() for c in channel_ids.split(",") if c.strip()]
    if not channel_ids:
        raise AipbError("No channel given.", f"Set up one with `aipb channel add`. Configured: {configured(L)}")
    msg = channels.Message(title, body, severity, link)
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
    return results


def test(cid: str) -> str:
    res = send([cid], "Test from AI Playbooks",
               "If you can read this, this channel works. Nothing else to do.", "info", source="test")
    if res[cid] != "ok":
        raise AipbError(f"Test message on {cid} failed: {res[cid]}")
    return f"Test message sent on {cid}. Ask the user to confirm it arrived."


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
