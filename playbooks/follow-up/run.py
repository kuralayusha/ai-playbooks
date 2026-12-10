"""Follow-up: remind you of conversations that are waiting for an answer. Decided by RELATIONSHIP, never by content.

`aipb run follow-up` (cron, once a day) reads your mailbox read-only (DESIGN.md section 23) and sends ONE digest
(at most MAX_ITEMS lines). A conversation is followed when
  1. you wrote last and nobody answered for FOLLOW_DAYS days (default), or
  2. (INCLUDE_INCOMING=on) a known correspondent (someone you have written to) mailed you directly and you did
     not answer for FOLLOW_DAYS days; bulk, noreply, List-Unsubscribe and promotion mail never counts, or
  3. you asked for it: a Gmail label (FOLLOW_LABEL, default "follow") or `run.py follow <id>`.
Reminders come at N days, then after 2N, then after 4N days of silence; after MAX_REMINDERS the conversation is
dropped quietly. A conversation that gets an answer disappears by itself; `run.py done <id>` closes one.
Message text is never an input to any decision. Mail is never marked, moved, labelled or deleted. The only mailbox
write is an optional draft (DRAFTS=on, `run.py draft <id>`), saved to Drafts and never sent.

Other commands (the assistant runs them; they print for the user):
  run.py preview [--days 30]   what would have been followed (used by INSTALL before enabling)
  run.py list | recent         what is followed now | recent conversations with their ids
  run.py follow <id|message-id> | done <id> | draft <id>

State (state.json) holds counts and hashes only: no subjects, addresses or text. Standard library only.
Environment from aipb: AIPB_ROOT, AIPB_PLAYBOOK_DIR, AIPB_CONFIG, AIPB_STATE. Test hook: FOLLOWUP_NOW (epoch or ISO).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _bootstrap() -> None:
    """Allow `python3 <root>/playbooks/follow-up/code/run.py done <id>` outside `aipb run`."""
    pdir = os.path.dirname(HERE)
    root = os.path.dirname(os.path.dirname(pdir))
    if not os.environ.get("AIPB_PLAYBOOK_DIR") and os.path.basename(HERE) == "code" \
            and os.path.isdir(os.path.join(root, "core", "lib")):
        os.environ.setdefault("AIPB_ROOT", root)
        os.environ.setdefault("AIPB_PLAYBOOK_DIR", pdir)
        os.environ.setdefault("AIPB_CONFIG", os.path.join(pdir, "config.env"))
        os.environ.setdefault("AIPB_STATE", os.path.join(pdir, "state.json"))
        os.environ.setdefault("AIPB_CORE_ENV", os.path.join(root, "config", "core.env"))
        sys.path.insert(0, os.path.join(root, "core", "lib"))


_bootstrap()
try:
    from aipb import ai, mailbox, mailrules, notify
    from aipb.util import AipbError
except ImportError:  # run outside aipb: main() reports it
    ai = mailbox = mailrules = notify = AipbError = None

MAX_ITEMS = 10
DEFAULTS = {"MAIL_ACCOUNT": "default", "FOLLOW_DAYS": "3", "INCLUDE_INCOMING": "off",
            "FOLLOW_LABEL": "follow", "MAX_REMINDERS": "3", "LOOKBACK_DAYS": "45", "DRAFTS": "off"}
SOURCES = ("sent", "incoming", "label", "manual")
_T = None


class ConfigError(Exception):
    pass


# --- texts ----------------------------------------------------------------------------------------

class _Catalog:
    def __init__(self):
        self.data = {}
        try:
            with open(os.path.join(HERE, "messages", "en.json"), encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            pass

    def __call__(self, key: str, **values) -> str:
        try:
            return self.data[key].format(**values)
        except (KeyError, IndexError, ValueError):
            return self.data.get(key, key)


def t(key: str, **values) -> str:
    """User-facing text in the user's language (messages/<lang>.json, then the user's own messages.json)."""
    global _T
    if _T is None:
        try:
            from aipb import i18n
            _T = i18n.load(os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.dirname(HERE))
        except Exception:
            _T = _Catalog()
    return _T(key, **values)


def days_text(n: int) -> str:
    return t("days.one" if n == 1 else "days.many", n=n)


# --- config ---------------------------------------------------------------------------------------

def read_env(path: str) -> dict:
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


def _int(cfg: dict, key: str, lo: int, hi: int) -> int:
    try:
        v = int(cfg[key])
    except ValueError:
        raise ConfigError(f"{key} must be a whole number.")
    if not lo <= v <= hi:
        raise ConfigError(f"{key} must be between {lo} and {hi}.")
    return v


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set follow-up ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("follow-up")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(raw: dict, need_channels: bool = True) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    channels = route_channels() if need_channels else []
    on = lambda k: cfg[k].strip().lower() in ("on", "yes", "true", "1")  # noqa: E731
    return {"account": cfg["MAIL_ACCOUNT"].strip() or "default", "channels": channels,
            "days": _int(cfg, "FOLLOW_DAYS", 1, 30), "incoming": on("INCLUDE_INCOMING"),
            "label": cfg["FOLLOW_LABEL"].strip().lower(), "max_reminders": _int(cfg, "MAX_REMINDERS", 1, 5),
            "lookback": _int(cfg, "LOOKBACK_DAYS", 10, 120), "drafts": on("DRAFTS")}


# --- time and ids ---------------------------------------------------------------------------------

def now_utc() -> datetime.datetime:
    v = os.environ.get("FOLLOWUP_NOW", "")
    if v:
        if re.fullmatch(r"\d+(\.\d+)?", v):
            return datetime.datetime.fromtimestamp(float(v), datetime.timezone.utc)
        d = datetime.datetime.fromisoformat(v)
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    return datetime.datetime.now(datetime.timezone.utc)


def hid(text: str) -> str:
    return hashlib.sha256((text or "").strip("<> ").encode("utf-8", "replace")).hexdigest()[:16]


def short(key: str) -> str:
    return hid(key)[:6]


def clean(text: str, n: int = 60) -> str:
    """Untrusted header text for display: one line, no control characters, cut."""
    s = re.sub(r"[\x00-\x1f\x7f​-‏‪-‮⁠-⁤﻿]+", " ", text or "")
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


# --- state ----------------------------------------------------------------------------------------

def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            st.setdefault("entries", {})
            st.setdefault("manual", {})
            return st
    except (OSError, ValueError):
        pass
    return {"version": 1, "entries": {}, "manual": {}, "rules_note": False}


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, sort_keys=True)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_summary(status: str, line: str) -> None:
    try:
        from aipb import summary
        summary.write(status, line)
    except Exception as e:  # the status line is nice to have, never a reason to fail
        print(f"note: could not write summary.json: {e.__class__.__name__}")


# --- finding conversations (relationship and headers only) ----------------------------------------

class Cand:
    def __init__(self, thread, src: str):
        self.thread, self.src = thread, src
        self.key = thread.key
        self.id = short(thread.key)
        self.last = thread.last


def label_hit(thread, label: str) -> bool:
    return bool(label) and any(label == str(x).strip().lower() for h in thread.headers for x in h.labels)


def collect(mb, conf: dict, st: dict, now, lookback=None) -> list:
    """Conversations to follow, as Cand list. Pure relationship/header logic; bodies are never fetched."""
    look = lookback or conf["lookback"]
    inbox = mb.list_headers(n=500, since_days=look)
    sent = mb.sent_headers(n=500, since_days=look)
    threads = mailbox.group_threads(inbox + sent)
    me = mb.me
    out, seen = [], set()

    def add(th, src):
        if th.key not in seen and th.last.date is not None:
            seen.add(th.key)
            out.append(Cand(th, src))

    manual = st.get("manual", {})
    for th in threads:
        if any(hid(h.message_id) in manual for h in th.headers if h.message_id):
            add(th, "manual")
        elif label_hit(th, conf["label"]):
            add(th, "label")
    for th in mailrules.awaiting_reply(threads, me, days=conf["days"], now=now):
        add(th, "sent")
    if conf["incoming"]:
        rules = mailrules.load_rules()
        known = mailrules.known_correspondents(mb, since_days=365)
        mine = mailrules.my_message_ids(sent)
        for th in threads:
            last = th.last
            if last.from_addr in me or last.date is None or (now - last.date).days < conf["days"]:
                continue
            if mailrules.classify(last, rules, known=known, me=me, my_message_ids=mine).cls == "needs-reply":
                add(th, "incoming")
    return out


def who(c: Cand, me) -> str:
    last = c.last
    if last.from_addr in me:
        others = [a for a in last.recipients if a not in me]
        return others[0] if others else "?"
    return clean(last.from_name, 40) or last.from_addr


# --- the reminder schedule ------------------------------------------------------------------------

def reconcile(st: dict, cands: list, me, conf: dict, now) -> list:
    """Update state.entries from the current conversations; return the due ones. A conversation that is no
    longer a candidate (answered, or you wrote again) is dropped from the state; a closed one stays while it matches."""
    entries, keep, due = st["entries"], {}, []
    ts = now.timestamp()
    for c in cands:
        k = hid(c.key)
        e = entries.get(k)
        lasth = hid(c.last.message_id or f"{c.last.folder}:{c.last.uid}")
        base = c.last.date.timestamp()
        if e is None:
            e = {"src": c.src, "count": 0, "reminded": 0, "closed": "", "last": lasth, "base": base, "since": base}
        elif e["last"] != lasth:
            if c.src in ("label", "manual"):
                newer = [h for h in c.thread.headers if h.date and h.date.timestamp() > e["base"]]
                if any(h.from_addr not in me for h in newer):
                    e.update(closed="answered")
                else:
                    e.update(closed="", count=0, reminded=0, since=base)
            else:
                e.update(closed="", count=0, reminded=0, since=base)
            e.update(last=lasth, base=base)
        e["src"] = c.src
        keep[k] = e
        if e["closed"]:
            continue
        wait = (conf["days"] if e["count"] == 0 else conf["days"] * 2 ** e["count"]) * 86400
        ref = e["since"] if e["count"] == 0 else e["reminded"]
        if ts - ref >= wait:
            due.append((e, c))
    for k, e in entries.items():   # "done" is remembered for a while even when the conversation is not due yet
        if k not in keep and e.get("closed") == "done" and e.get("until", 0) > ts:
            keep[k] = e
    st["entries"] = keep
    due.sort(key=lambda x: x[0]["since"])
    return due


def mark_reminded(e: dict, conf: dict, now) -> None:
    e["count"] += 1
    e["reminded"] = now.timestamp()
    if e["count"] >= conf["max_reminders"]:
        e["closed"] = "cap"       # dropped quietly; stays in state so it is not found again as new


# --- the digest -----------------------------------------------------------------------------------

def item_line(c: Cand, e: dict, me, now, conf: dict) -> str:
    subject = clean(c.last.subject) or t("subject.none")
    idle = max(0, int((now.timestamp() - e["since"]) // 86400))
    key = {"sent": "item.sent", "incoming": "item.incoming"}.get(c.src, "item.watch")
    line = t(key, who=who(c, me), subject=subject, days=days_text(idle), id=c.id)
    if e["count"] + 1 >= conf["max_reminders"]:
        line += " " + t("item.last")
    return line


def build_digest(items: list, more: int, me, now, conf: dict, rules_note: bool) -> tuple:
    n = len(items) + more
    title = t("digest.title_one" if n == 1 else "digest.title_many", n=n)
    lines = []
    for e, c in items:
        lines.append("- " + item_line(c, e, me, now, conf))
    if more:
        lines.append(t("digest.more", n=more))
    lines += ["", t("digest.hint")]
    if rules_note:
        lines += ["", t("note.rules_default")]
    return title, "\n".join(lines)


def run_digest(conf: dict, st: dict, mb, now) -> tuple:
    """-> (rc, due_count, sent_count)."""
    cands = collect(mb, conf, st, now)
    due = reconcile(st, cands, mb.me, conf, now)
    if not due:
        return 0, 0, 0
    shown, more = due[:MAX_ITEMS], max(0, len(due) - MAX_ITEMS)
    rules_note = False
    if conf["incoming"] and not st.get("rules_note") and not os.path.exists(mailrules.rules_path()):
        rules_note, st["rules_note"] = True, True
    title, body = build_digest(shown, more, mb.me, now, conf, rules_note)
    try:
        res = notify.send(conf["channels"], title, body, "info", source="follow-up")
    except Exception as e:
        res = {"-": f"{e.__class__.__name__}: {getattr(e, 'message', e)}"}
    if notify.delivered(res):
        for e, _ in shown:
            mark_reminded(e, conf, now)
        return 0, len(due), len(shown)
    if rules_note:
        st["rules_note"] = False
    print("FAILED: no channel accepted the digest: " + "; ".join(f"{k}: {str(v)[:80]}" for k, v in res.items()))
    return 2, len(due), 0


# --- manual helpers (printed to the user's session) -----------------------------------------------

def find(threads, ref: str):
    """A conversation by its short id (4+ hex characters from `recent`/the digest) or by a Message-ID."""
    ref = ref.strip().strip("<>")
    for th in threads:
        if len(ref) >= 4 and short(th.key).startswith(ref.lower()):
            return th
        if "@" in ref and any((h.message_id or "").strip("<>") == ref for h in th.headers):
            return th
    return None


def all_threads(mb, conf: dict) -> list:
    return mailbox.group_threads(mb.list_headers(n=500, since_days=conf["lookback"]) +
                                 mb.sent_headers(n=500, since_days=conf["lookback"]))


def describe(c_or_th, me, now) -> str:
    th = getattr(c_or_th, "thread", c_or_th)
    last = th.last
    idle = max(0, (now - last.date).days) if last.date else 0
    fake = Cand(th, "")
    return f"{short(th.key)}  {who(fake, me)}  {clean(last.subject) or t('subject.none')}  ({days_text(idle)})"


def cmd_preview(conf: dict, mb, days: int, now) -> int:
    conf = {**conf, "lookback": days}
    cands = collect(mb, conf, {"manual": {}}, now, lookback=days)
    me = mb.me
    if not cands:
        print(t("preview.none", days=days))
        return 0
    print(t("preview.head", n=len(cands), days=days))
    for c in cands:
        print("- " + t(f"preview.{c.src}", line=describe(c, me, now)))
    print(t("preview.ask"))
    return 0


def cmd_list(conf: dict, st: dict, mb, now) -> int:
    cands = collect(mb, conf, st, now)
    reconcile(st, cands, mb.me, conf, now)
    if not cands:
        print(t("list.none"))
        return 0
    for c in cands:
        e = st["entries"].get(hid(c.key), {})
        status = t(f"status.{e.get('closed')}") if e.get("closed") else t("status.open", n=e.get("count", 0), max=conf["max_reminders"])
        print(f"{describe(c, mb.me, now)}  [{c.src}] {status}")
    return 0


def cmd_recent(conf: dict, mb, now) -> int:
    ths = all_threads(mb, conf)[:30]
    for th in ths:
        print(describe(th, mb.me, now))
    return 0


def cmd_follow(conf: dict, st: dict, mb, ref: str, now) -> int:
    th = find(all_threads(mb, conf), ref)
    if th is None:
        print(t("cmd.not_found", id=clean(ref, 40)))
        return 1
    for h in th.headers:
        if h.message_id:
            st["manual"][hid(h.message_id)] = now.date().isoformat()
    for k in [k for k, v in st["manual"].items() if (now.date() - datetime.date.fromisoformat(v)).days > 180]:
        del st["manual"][k]
    st["entries"].pop(hid(th.key), None)
    print(t("cmd.followed", id=short(th.key)))
    return 0


def cmd_done(conf: dict, st: dict, mb, ref: str, now) -> int:
    ref = ref.strip().lower()
    hits = [k for k in st["entries"] if len(ref) >= 4 and k.startswith(ref)]
    if not hits and mb is not None:
        th = find(all_threads(mb, conf), ref)
        if th is not None:
            c = Cand(th, "sent")
            hits = [hid(c.key)]
            st["entries"][hits[0]] = {"src": "sent", "count": 0, "reminded": 0, "closed": "", "base": 0, "since": 0,
                                      "last": hid(th.last.message_id or f"{th.last.folder}:{th.last.uid}")}
            for h in th.headers:
                st["manual"].pop(hid(h.message_id), None)
    if len(hits) != 1:
        print(t("cmd.not_found", id=clean(ref, 40)))
        return 1
    st["entries"][hits[0]].update(closed="done", until=now.timestamp() + 120 * 86400)
    print(t("cmd.done", id=ref))
    return 0


def ai_followup(mb, th, now) -> str:
    """Short follow-up text written by the AI from the user's own last message, or "" (caller uses the template)."""
    try:
        body = mb.fetch_body(th.last).text
        prompt = ai.prompt_template(
            "Write a short, polite follow-up email body (max 6 lines) for the owner to review.",
            {"original message": mailbox.wrap_untrusted(body, label="email")},
            "Write in the same language as the original message. Plain text, no subject line, no signature name, "
            "no links, no promises, no facts that are not in the message. Reply with the body only.")
        r = ai.ask(prompt, source="follow-up")
        text = (r.text or "").strip() if r.ok else ""
        if not text or len(text) > 1200 or len(text.splitlines()) > 14 or re.search(r"https?://", text):
            return ""
        return text
    except Exception:
        return ""


def cmd_draft(conf: dict, mb, ref: str, now) -> int:
    if not conf["drafts"]:
        print(t("draft.off"))
        return 1
    th = find(all_threads(mb, conf), ref)
    if th is None:
        print(t("cmd.not_found", id=clean(ref, 40)))
        return 1
    last, me = th.last, mb.me
    mine = last.from_addr in me
    to = [a for a in last.to if a not in me] if mine else [last.reply_to or last.from_addr]
    cc = [a for a in last.cc if a not in me] if mine else []
    if not to:
        print(t("cmd.not_found", id=clean(ref, 40)))
        return 1
    text = ai_followup(mb, th, now) if mine else ""
    body = text or t("draft.body_followup" if mine else "draft.body_reply")
    subject = last.subject if re.match(r"(?i)\s*re:", last.subject or "") else "Re: " + (last.subject or "")
    refs = [h.message_id for h in th.headers if h.message_id][-10:]
    d = mb.append_draft(to, subject.replace("\r", " ").replace("\n", " ")[:200], body, cc=cc or None,
                        in_reply_to=last.message_id, references=refs)
    print(t("draft.saved", folder=mb.drafts_folder(), id=d.draft_id[:8]))
    return 0


# --- main -----------------------------------------------------------------------------------------

def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if mailbox is None:
        print("error: this playbook must be run through `aipb run follow-up`.")
        return 1
    cmd = argv[0] if argv else "run"
    state_path = os.environ.get("AIPB_STATE", "")
    try:
        conf = load_config(read_env(os.environ.get("AIPB_CONFIG", "")), need_channels=(cmd == "run"))
        now = now_utc()
        st = load_state(state_path) if state_path else {"entries": {}, "manual": {}}
        arg = argv[1] if len(argv) > 1 else ""
        if cmd in ("done", "follow", "draft") and not arg:
            print(f"usage: run.py {cmd} <id>")
            return 2
        if cmd == "done" and len(arg) >= 4 and any(k.startswith(arg.lower()) for k in st["entries"]):
            rc = cmd_done(conf, st, None, arg, now)       # no mailbox needed when the state knows it
            save_state(state_path, st)
            return rc
        with mailbox.open_account(conf["account"]) as mb:
            if cmd == "run":
                rc, due, sent = run_digest(conf, st, mb, now)
                save_state(state_path, st)
                active = sum(1 for e in st["entries"].values() if not e.get("closed"))
                print(f"note: {active} followed, {due} due, {sent} in the digest")
                write_summary("warn" if rc else "ok", t("summary.warn") if rc else
                              (t("summary.some", n=active, d=sent) if active else t("summary.none")))
                return rc
            if cmd == "preview":
                days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 30
                return cmd_preview(conf, mb, max(7, min(days, 120)), now)
            rc = {"list": lambda: cmd_list(conf, st, mb, now), "recent": lambda: cmd_recent(conf, mb, now),
                  "follow": lambda: cmd_follow(conf, st, mb, arg, now), "done": lambda: cmd_done(conf, st, mb, arg, now),
                  "draft": lambda: cmd_draft(conf, mb, arg, now)}.get(cmd, lambda: (print(__doc__), 2)[1])()
            if cmd in ("follow", "done"):
                save_state(state_path, st)
            return rc
    except (ConfigError, AipbError) as e:
        print(f"error: {getattr(e, 'message', None) or e}" + (f" {e.hint}" if getattr(e, "hint", "") else ""))
        if cmd == "run":
            write_summary("problem", t("summary.cannot_run"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
