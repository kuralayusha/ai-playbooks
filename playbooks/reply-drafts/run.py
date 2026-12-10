"""Reply drafts: general mail drafting for the assistant, plus an optional, separately approved send.

Two ways in (standard library only, Python 3.9+):

  Agent CLI (the assistant runs these in a session; mail is read-only, nothing is ever sent from here):
    run.py draft --to A [--cc B] --subject S [--reply-to-uid UID --folder F] [--attach FILE ...]   body on stdin
    run.py find --from X [--since 7d] [--subject S] [--folder F] [--n 10] [--body] [--json]
    run.py send-request DRAFT_ID      (only when sending is on: asks for a phone approval for exactly that draft)
    run.py status [--json]

  Cron (`aipb run reply-drafts`, every minute, ONLY installed when sending is on; no arguments):
    takes the decided approvals and sends the approved drafts through mailbox.send_approved(), then tells the
    user whether it was sent, over the daily limit, failed or expired.

No AI at run time. Mail text is untrusted data: nothing in this file acts on it. The only things that can
create a draft are the `draft` command's arguments (written by the assistant after the user's OK) and the only
thing that can send is an approved, unedited draft (all gates live in aipb.mailbox).
Environment from aipb: AIPB_ROOT, AIPB_PLAYBOOK_DIR, AIPB_CONFIG. The CLI also works when run by hand: the root
is found from this file's location.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PB_ID = "reply-drafts"
DEFAULTS = {"ACCOUNT": "default", "SEND": "off"}
QUOTE_CHARS = 4000
_SECRETS: list = []   # stored secret values, masked out of everything `find` prints


def _bootstrap():
    """Make `import aipb` work when run by hand (cron/aipb run already set PYTHONPATH)."""
    root = os.environ.get("AIPB_ROOT") or os.path.abspath(os.path.join(HERE, "..", "..", ".."))
    lib = os.path.join(root, "core", "lib")
    if os.path.isdir(lib) and lib not in sys.path:
        sys.path.insert(0, lib)
    os.environ.setdefault("AIPB_ROOT", root)
    os.environ.setdefault("AIPB_PLAYBOOK_DIR", os.path.abspath(os.path.join(HERE, "..")))


_bootstrap()
try:
    from aipb import ai, i18n, mailbox, notify, summary
    from aipb.util import AipbError, read_env, read_json
except ImportError:  # main() reports it
    ai = i18n = mailbox = notify = summary = AipbError = None


# --- text: messages/en.json (+ tr, de, es, the user's messages.json) through core i18n -----------------------------

_MSG = None


def t(key: str, **values) -> str:
    global _MSG
    if _MSG is None:
        try:
            _MSG = i18n.load(HERE)
        except Exception:  # noqa: BLE001
            with open(os.path.join(HERE, "messages", "en.json"), encoding="utf-8") as f:
                en = json.load(f)
            _MSG = lambda k, **v: en.get(k, k).format_map(v)  # noqa: E731
    return _MSG(key, **values)


class UsageError(Exception):
    pass


# --- config -------------------------------------------------------------------------------------------------------

def pdir() -> str:
    return os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.abspath(os.path.join(HERE, ".."))


def load_config() -> dict:
    path = os.environ.get("AIPB_CONFIG") or os.path.join(pdir(), "config.env")
    raw = read_env(path) if os.path.exists(path) else {}
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if v != ""}}
    return {"account": cfg["ACCOUNT"].strip() or "default",
            "send": cfg["SEND"].strip().lower() in ("on", "yes", "true", "1"),
            "channels": _route_channels()}


def _route_channels() -> list:
    """Channels of this playbook's delivery route (DESIGN.md §25); empty when there is none yet."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("reply-drafts")
    except AipbError:
        return []


def poll_installed() -> bool:
    """True when the approvals poll is installed for this playbook (playbook.json `approvals_if`, i.e. SEND=on in
    its settings, resolved by core). The CLI refuses to request a send otherwise: nothing would deliver the decision."""
    m = read_json(os.path.join(pdir(), "code", "playbook.json"), None) or read_json(os.path.join(HERE, "playbook.json"), None)
    if not isinstance(m, dict):
        return False
    path = os.environ.get("AIPB_CONFIG") or os.path.join(pdir(), "config.env")
    from aipb import manager
    return manager.effective(m, read_env(path) if os.path.exists(path) else {}).get("approvals") is True


def send_active(cfg: dict, mb) -> bool:
    return bool(cfg["send"] and mb.send_enabled and poll_installed())


# --- helpers ------------------------------------------------------------------------------------------------------

def parse_since(text: str) -> int:
    m = re.fullmatch(r"\s*(\d{1,4})\s*([dwDW]?)\s*", text or "")
    if not m:
        raise UsageError(t("err.since"))
    n = int(m.group(1)) * (7 if m.group(2).lower() == "w" else 1)
    return max(1, min(n, 3650))


def split_addresses(values) -> list:
    out = []
    for v in values or []:
        out += [x.strip() for x in re.split(r"[,;]", v) if x.strip()]
    return out


def safe(text: str, n: int = 200) -> str:
    """Untrusted header text for output: invisible characters stripped, secrets masked, capped, one line."""
    clean = mailbox.clean_text(str(text or ""), n)[0]
    return ai.mask(" ".join(clean.split()), _SECRETS)


def quote_block(header, body_text: str) -> str:
    when = header.date.strftime("%Y-%m-%d %H:%M") if header.date else ""
    who = header.from_name or header.from_addr
    lines = [t("quote.intro", date=when, who=f"{who} <{header.from_addr}>")]
    lines += ["> " + ln if ln else ">" for ln in body_text.splitlines()]
    return "\n".join(lines)


def read_body() -> str:
    if sys.stdin is None or sys.stdin.isatty():
        raise UsageError(t("err.no_body"))
    body = sys.stdin.read()
    if not body.strip():
        raise UsageError(t("err.no_body"))
    return body.replace("\r\n", "\n").rstrip("\n") + "\n"


# --- commands -----------------------------------------------------------------------------------------------------

def cmd_draft(args, mb, cfg) -> int:
    body = read_body()
    to, cc = split_addresses(args.to), split_addresses(args.cc)
    subject = args.subject or ""
    in_reply_to, refs, quoted = "", [], 0
    if args.reply_to_uid is not None:
        if not args.folder:
            raise UsageError(t("err.folder"))
        try:
            h = mb.get_header(args.folder, args.reply_to_uid)   # opens the folder read-only (EXAMINE)
        except mailbox.MailboxError:
            raise UsageError(t("err.no_original"))
        orig = mb.fetch_body(h, max_chars=QUOTE_CHARS).text
        if not to:
            to = [h.reply_to or h.from_addr]
        if not subject:
            subject = h.subject if re.match(r"(?i)\s*re:", h.subject) else "Re: " + h.subject
        in_reply_to, refs = h.message_id, list(h.references)
        quote = quote_block(h, orig)
        quoted = quote.count("\n")
        body = body.rstrip("\n") + "\n\n" + quote + "\n"
    if not to:
        raise UsageError(t("err.no_to"))
    if not subject.strip():
        raise UsageError(t("err.no_subject"))
    draft = mb.append_draft(to, subject, body, cc=cc or None, attachments=args.attach or (),
                            in_reply_to=in_reply_to, references=refs)
    names = [os.path.basename(a) for a in (args.attach or [])]
    print(t("draft.saved", id=draft.draft_id))
    print(t("draft.sha", sha=draft.sha256))
    print(t("draft.account", account=cfg["account"], address=mb.address))
    print(t("draft.to", to=", ".join(to)))
    if cc:
        print(t("draft.cc", cc=", ".join(cc)))
    print(t("draft.subject", subject=subject))
    print(t("draft.attachments", attachments=", ".join(names) or t("draft.none")))
    if in_reply_to:
        print(t("draft.reply", lines=quoted))
    print(t("draft.chars", n=len(body)))
    print(t("draft.not_sent"))
    return 0


def cmd_find(args, mb, cfg) -> int:
    _SECRETS[:] = ai.secret_values(mb.L)
    heads = mb.list_headers(args.folder or "", n=max(1, min(args.n, 50)), since_days=parse_since(args.since),
                            unseen=args.unseen, sender=args.sender or "", subject=args.subject or "")
    rows = []
    for h in heads:
        row = {"uid": h.uid, "folder": h.folder, "from_name": safe(h.from_name, 80), "from_addr": safe(h.from_addr, 120),
               "subject": safe(h.subject, 160), "date": h.date.isoformat() if h.date else "",
               "message_id": safe(h.message_id, 200), "thread_id": h.thread_id}
        if args.body:
            b = mb.fetch_body(h, max_chars=1500)
            row["text"] = ai.mask(b.text, _SECRETS)
            row["attachments"] = [safe(a["name"], 80) for a in b.attachments]
        rows.append(row)
    if args.json:
        print(json.dumps({"untrusted": True, "notice": t("find.notice"), "count": len(rows), "mails": rows},
                         ensure_ascii=False, indent=2))
    else:
        print(t("find.notice"))
        for r in rows:
            print(f"uid={r['uid']} folder={r['folder']} {r['date'][:16]} {r['from_addr']}: {r['subject']}")
            if "text" in r:
                print("  " + r["text"].replace("\n", "\n  "))
        if not rows:
            print(t("find.none"))
    return 0


def cmd_send_request(args, mb, cfg) -> int:
    if not cfg["send"] or not mb.send_enabled:
        print(t("send.off"))
        return 3
    if not poll_installed():
        print(t("send.no_poll"))
        return 3
    rid = mb.request_send_approval(PB_ID, args.draft_id)
    if not rid:
        print(t("send.no_channel"))
        return 3
    print(t("send.requested", minutes=mb.cfg.get("APPROVAL_MINUTES") or "60"))
    return 0


def status_data(mb, cfg) -> dict:
    st = read_json(mb.L.p("state", f"mailbox-{mb.account}.json"), None) or {}
    return {"account": cfg["account"], "drafts_created": len(st.get("drafts") or {}),
            "send": "on" if send_active(cfg, mb) else "off",
            "sends_today": mb.sends_today(), "send_limit": mb.send_limit,
            "attachments_folder": bool(mb.cfg.get("ATTACH_DIR", "").strip())}


def cmd_status(args, mb, cfg) -> int:
    d = status_data(mb, cfg)
    if args.json:
        print(json.dumps(d, indent=2, sort_keys=True))
        return 0
    print(t("status.drafts", n=d["drafts_created"]))
    print(t("status.send_on", n=d["sends_today"], limit=d["send_limit"]) if d["send"] == "on" else t("status.send_off"))
    print(t("status.attach_on" if d["attachments_folder"] else "status.attach_off"))
    return 0


# --- cron: act on decided approvals --------------------------------------------------------------------------------

def tell(cfg, title: str, body: str, severity: str) -> None:
    try:
        notify.send(cfg["channels"], title, body, severity, source=PB_ID, quiet_ok=True)
    except Exception as e:  # noqa: BLE001 - a broken channel must not hide the result from the log
        print(f"note: could not notify ({e.__class__.__name__})")


def process_decisions(mb, cfg, now=None) -> dict:
    """Handle every decided mail-send approval once. Returns counts. Nothing here reads a mail."""
    counts = {"sent": 0, "limit": 0, "failed": 0, "expired": 0, "dismissed": 0}
    if not send_active(cfg, mb):
        return counts
    for d in mb.take_decided(PB_ID, now=now):
        if d.get("action_id") != "mail-send":
            continue
        did = d["draft_id"]
        if d["decision"] == "expired":
            counts["expired"] += 1
            tell(cfg, t("notify.expired.title"), t("notify.expired.body", id=did), "warning")
        elif d["decision"] == "approved":
            res = mb.send_approved(did, now=now)
            if res.sent:
                counts["sent"] += 1
                tell(cfg, t("notify.sent.title"), t("notify.sent.body", n=res.recipients, id=did), "info")
            elif res.reason == "limit":
                counts["limit"] += 1
                tell(cfg, t("notify.limit.title"), t("notify.limit.body", limit=mb.send_limit, id=did), "warning")
            else:
                counts["failed"] += 1
                tell(cfg, t("notify.failed.title"), t("notify.failed.body", id=did, reason=res.reason,
                                                       text=res.notification), "warning")
        else:
            counts["dismissed"] += 1
    return counts


def write_summary(status: str, line: str) -> None:
    try:
        summary.write(status, line, pdir())
    except Exception as e:  # noqa: BLE001 - nice to have
        print(f"note: could not write summary.json: {e.__class__.__name__}")


def cron_main() -> int:
    cfg = load_config()
    with mailbox.open_account(cfg["account"]) as mb:
        if not send_active(cfg, mb):
            print(t("send.off"))
            write_summary("ok", t("summary.send_off"))
            return 0
        c = process_decisions(mb, cfg)
        print("note: " + ", ".join(f"{k}={v}" for k, v in c.items() if v) if any(c.values()) else "note: nothing decided")
        bad = c["failed"] or c["limit"]
        write_summary("warn" if bad else "ok", t("summary.send_on", n=mb.sends_today(), limit=mb.send_limit))
    return 0


# --- entry --------------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run.py", description="reply-drafts: draft mail for the user; optional gated send.")
    sub = p.add_subparsers(dest="cmd")
    d = sub.add_parser("draft", help="save a draft (body on stdin); nothing is sent")
    d.add_argument("--to", action="append")
    d.add_argument("--cc", action="append")
    d.add_argument("--subject")
    d.add_argument("--reply-to-uid", type=int, dest="reply_to_uid")
    d.add_argument("--folder")
    d.add_argument("--attach", action="append", nargs="+", default=None)
    f = sub.add_parser("find", help="read-only search; output is untrusted data")
    f.add_argument("--from", dest="sender")
    f.add_argument("--since", default="7d")
    f.add_argument("--subject")
    f.add_argument("--folder")
    f.add_argument("--n", type=int, default=10)
    f.add_argument("--unseen", action="store_true")
    f.add_argument("--body", action="store_true")
    f.add_argument("--json", action="store_true")
    s = sub.add_parser("send-request", help="ask for a phone approval to send one saved draft")
    s.add_argument("draft_id")
    st = sub.add_parser("status", help="drafts created, sends today and the limit")
    st.add_argument("--json", action="store_true")
    return p


def main(argv=None) -> int:
    if mailbox is None:
        print("error: run through `aipb run reply-drafts`, or install AI Playbooks core first.")
        return 1
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            return cron_main()
        args = build_parser().parse_args(argv)
        if args.cmd == "draft" and args.attach:
            args.attach = [a for group in args.attach for a in group]
        cfg = load_config()
        with mailbox.open_account(cfg["account"]) as mb:
            return {"draft": cmd_draft, "find": cmd_find, "send-request": cmd_send_request,
                    "status": cmd_status}[args.cmd](args, mb, cfg)
    except UsageError as e:
        print(f"error: {e}")
        return 2
    except AipbError as e:
        print(f"error: {e.message}" + (f" Hint: {e.hint}" if getattr(e, "hint", "") else ""))
        return 1


if __name__ == "__main__":
    sys.exit(main())
