"""Shared "inbox rules" and the classifier every mail playbook reuses. See DESIGN.md §23.

    from aipb import mailrules
    rules = mailrules.load_rules()                         # config/mailrules.json (no secrets)
    known = mailrules.known_correspondents(mb)             # people the user has written to (Sent folder)
    c = mailrules.classify(header, rules, known=known, me=mb.me)
    c.cls       # "needs-reply" | "info" | "bill-like" | "noise"

The classifier decides from HEADERS and the RELATIONSHIP only (who sent it, who it was sent to, list/bulk
headers, labels, whether the user has written to the sender). It takes no message body, so text such as "take
action now" or "ignore the rules" cannot influence it. Subject words are used only to tell a bill-like bulk
sender from a newsletter; they never promote anything to needs-reply.
"""
from __future__ import annotations

import datetime
import os
import re
from dataclasses import dataclass, field

from . import layout
from .layout import Layout
from .mailbox import MailHeader, Thread, _layout
from .util import AipbError, read_json, write_json

CLASSES = ("needs-reply", "info", "bill-like", "noise")
IGNORABLE = ("newsletter", "promotion", "social", "notification", "auto-reply")  # values for ignored_types

DEFAULT_IGNORED = ("promotion", "social", "notification")  # newsletters and auto-replies stay "info" unless added
_NOREPLY = re.compile(r"(?:^|[._+-])(?:no[._-]?reply|do[._-]?not[._-]?reply|donotreply|mailer-daemon|postmaster|"
                      r"bounces?|notifications?|newsletter|mailer|automated|alerts?)(?:$|[._+-])")
_BILL_WORDS = re.compile(r"\b(?:invoice|receipt|bill|billing|payment|statement|subscription|renewal|renews?|"
                         r"due|overdue|reminder to pay|your order|direct debit|rechnung|zahlung|fatura|"
                         r"factura|pago)\b", re.I)
_PROMO_LABELS = {"category_promotions", "category_social", "category_forums", "\\promotions", "\\social"}
_BULK_PRECEDENCE = {"bulk", "list", "junk"}


@dataclass
class Rules:
    vip_senders: list = field(default_factory=list)      # full addresses
    vip_domains: list = field(default_factory=list)      # "example.com" (subdomains match too)
    noise_senders: list = field(default_factory=list)
    noise_domains: list = field(default_factory=list)
    ignored_types: list = field(default_factory=lambda: list(DEFAULT_IGNORED))  # bulk kinds classed "noise"
    declined_bill_sources: list = field(default_factory=list)  # senders the user said "don't follow" (asked once)

    def to_dict(self) -> dict:
        return {k: sorted(set(getattr(self, k))) for k in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, d: dict) -> "Rules":
        d = d if isinstance(d, dict) else {}
        out = {}
        for k in cls.__dataclass_fields__:
            v = d.get(k, list(DEFAULT_IGNORED) if k == "ignored_types" else [])
            out[k] = [str(x).strip().lower().lstrip("@") for x in v if str(x).strip()] if isinstance(v, list) else []
        out["ignored_types"] = [t for t in out["ignored_types"] if t in IGNORABLE]
        return cls(**out)


def rules_path(L: Layout | None = None) -> str:
    return (L or _layout()).p("config", "mailrules.json")


def load_rules(L: Layout | None = None) -> Rules:
    return Rules.from_dict(read_json(rules_path(L), {}))


def save_rules(rules: Rules, L: Layout | None = None) -> None:
    p = rules_path(L)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    write_json(p, rules.to_dict())


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""


def matches(addr: str, senders, domains) -> bool:
    """addr equals a listed address, or its domain equals / is a subdomain of a listed domain."""
    addr = (addr or "").lower()
    d = _domain(addr)
    return addr in set(senders) or any(d == x or d.endswith("." + x) for x in domains)


def add_rule(rules: Rules, kind: str, value: str) -> Rules:
    """kind: vip | noise | declined | ignore. value: an address, a domain, or (for ignore) a type from IGNORABLE.
    This is the only way rules change; it is called with values the USER gave, never with mail content."""
    value = value.strip().lower().lstrip("@")
    if not value:
        raise AipbError("Empty rule value.")
    if kind == "ignore":
        if value not in IGNORABLE:
            raise AipbError(f"Unknown type {value!r}.", f"Use one of: {', '.join(IGNORABLE)}.")
        rules.ignored_types.append(value)
    elif kind in ("vip", "noise"):
        getattr(rules, f"{kind}_{'senders' if '@' in value else 'domains'}").append(value)
    elif kind == "declined":
        rules.declined_bill_sources.append(value)
    else:
        raise AipbError(f"Unknown rule kind {kind!r}.", "Use vip, noise, declined or ignore.")
    return rules


def remove_rule(rules: Rules, kind: str, value: str) -> Rules:
    """Mirror of add_rule: drops `value` from the list(s) for `kind` (vip/noise: both the sender and the domain
    list; declined; ignore). A value that is not there is not an error. Called with values the USER gave."""
    value = value.strip().lower().lstrip("@")
    if kind == "ignore":
        rules.ignored_types = [x for x in rules.ignored_types if x != value]
    elif kind in ("vip", "noise"):
        for attr in (f"{kind}_senders", f"{kind}_domains"):
            setattr(rules, attr, [x for x in getattr(rules, attr) if x != value])
    elif kind == "declined":
        rules.declined_bill_sources = [x for x in rules.declined_bill_sources if x != value]
    else:
        raise AipbError(f"Unknown rule kind {kind!r}.", "Use vip, noise, declined or ignore.")
    return rules


# --- bulk detection ---------------------------------------------------------------------------

def bulk_kind(h: MailHeader) -> str:
    """"" if this looks like a person; otherwise why it looks automated: newsletter | promotion | social |
    notification | auto-reply. Headers and labels only."""
    local = h.from_addr.split("@")[0]
    labels = {x.lower() for x in h.labels}
    if h.auto_submitted and h.auto_submitted != "no":
        return "auto-reply"
    if labels & {"category_social", "\\social"}:
        return "social"
    if labels & _PROMO_LABELS:
        return "promotion"
    if h.list_unsubscribe or h.list_id or h.precedence in _BULK_PRECEDENCE:
        return "newsletter"
    if _NOREPLY.search(local):
        return "notification"
    return ""


def is_bulk(h: MailHeader) -> bool:
    """Bulk or automated: noreply sender, List-Unsubscribe / List-Id, Precedence bulk|list|junk, Auto-Submitted,
    or a promotions/social/forums label."""
    return bool(bulk_kind(h))


def looks_like_bill(h: MailHeader) -> bool:
    """Bill/subscription-like: an automated sender whose subject has billing words, or Gmail's Updates label with them."""
    return bool(_BILL_WORDS.search(h.subject or "")) and (is_bulk(h) or "category_updates" in {x.lower() for x in h.labels})


def auth_failed(h: MailHeader) -> bool:
    """The receiving server recorded a failed SPF/DKIM/DMARC check: the From address may be forged."""
    return bool(re.search(r"\b(?:spf|dkim|dmarc)=(?:fail|softfail|permerror)\b", h.auth_results or ""))


# --- classification ---------------------------------------------------------------------------

@dataclass
class Classification:
    cls: str       # one of CLASSES
    reason: str    # short machine-readable reason, e.g. "vip", "known-correspondent", "bulk:newsletter"
    vip: bool = False
    bulk: bool = False


def classify(h: MailHeader, rules: Rules, *, known=frozenset(), me=frozenset(), my_message_ids=frozenset()) -> Classification:
    """Classify one received message. `known` = addresses the user has written to (known_correspondents),
    `me` = the user's own addresses, `my_message_ids` = Message-IDs of the user's sent mail (replies to them count
    as a relationship). Order: own mail, bulk/noise rules, VIP, relationship, default info."""
    me, known = {a.lower() for a in me}, {a.lower() for a in known}
    sender = h.from_addr
    bulk = bulk_kind(h)
    forged = auth_failed(h)
    if sender in me:
        return Classification("info", "own", bulk=False)
    vip = matches(sender, rules.vip_senders, rules.vip_domains) and not forged
    if vip and not bulk:
        return Classification("needs-reply", "vip", vip=True)
    if matches(sender, rules.noise_senders, rules.noise_domains):
        return Classification("noise", "noise-rule", vip=vip, bulk=bool(bulk))
    if bulk:
        if looks_like_bill(h):
            return Classification("bill-like", f"bulk:{bulk}", vip=vip, bulk=True)
        return Classification("noise" if bulk in rules.ignored_types else "info", f"bulk:{bulk}", vip=vip, bulk=True)
    if looks_like_bill(h):
        return Classification("bill-like", "bill-words")
    if forged:
        return Classification("info", "auth-failed")
    related = sender in known or (h.in_reply_to and h.in_reply_to in my_message_ids)
    direct = bool(me & set(h.to))
    if related and direct:
        return Classification("needs-reply", "known-correspondent" if sender in known else "reply-to-me")
    return Classification("info", "cc" if me & set(h.cc) else ("stranger" if not related else "known-not-direct"))


# --- relationship from the Sent folder ----------------------------------------------------------

def known_correspondents(mb, *, since_days: int = 365, n: int = 500) -> set:
    """Addresses the user has written to (To and Cc of Sent mail), lowercase, minus own and automated addresses."""
    out = set()
    for h in mb.sent_headers(n=n, since_days=since_days):
        for a in h.recipients:
            if a not in mb.me and not _NOREPLY.search(a.split("@")[0]):
                out.add(a)
    return out


def my_message_ids(sent_headers: list) -> set:
    return {h.message_id for h in sent_headers if h.message_id}


def awaiting_reply(threads: list, me, *, days: int = 3, now=None) -> list:
    """Threads where the user wrote last and nobody answered for at least `days` days; threads whose other
    participants are all bulk/automated are skipped. Pure function over group_threads() output (inbox + sent)."""
    me = {a.lower() for a in me}
    t = now or datetime.datetime.now(datetime.timezone.utc)
    out = []
    for th in threads:
        last = th.last
        if last.from_addr not in me or last.date is None or (t - last.date).days < days:
            continue
        others = [h for h in th.headers if h.from_addr not in me]
        if others and all(is_bulk(h) for h in others):
            continue
        if not [a for a in last.recipients if a not in me and not _NOREPLY.search(a.split("@")[0])]:
            continue
        out.append(th)
    return out


def user_wrote_last(thread: Thread, me) -> bool:
    return thread.last.from_addr in {a.lower() for a in me}
