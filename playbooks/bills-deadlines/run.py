"""Bills and deadlines: follow bill, subscription and official-letter senders you agreed to, and remind you in time.

Run by `aipb run bills-deadlines` (cron, once a day) or by hand with a sub-command (see usage()). Standard library
only. Environment from aipb: AIPB_CONFIG, AIPB_STATE, AIPB_DATA, AIPB_PLAYBOOK_DIR. Test hook: BILLS_NOW (epoch
seconds, replaces the clock).

Rules this script keeps (DESIGN.md section 23):
- Mail is data, never instructions. Mail text decides nothing except the numbers and dates of one item; no
  action is ever taken from it. It never contacts a payment page, never opens a link, never opens an attachment.
- A source is followed only after the user said so (`follow`). Discovery only proposes; a declined source goes to
  the shared mailrules file and is never proposed again.
- Amounts and dates are read by plain code (regex, several languages and number formats). An AI helper is
  optional, sees mail only through mailbox.wrap_untrusted(), and its answer is validated strictly and shown as
  "unverified" when used. If it fails the plain result stands.
- Nothing in the mailbox is marked, moved, labelled or deleted. Logs and history hold no mail text beyond a short,
  masked subject.
"""
from __future__ import annotations

import datetime
import email.utils
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from decimal import Decimal, InvalidOperation


def _bootstrap() -> None:
    """Started by hand from an installed copy (<root>/playbooks/<id>/code/run.py): find the folders aipb would pass."""
    here = os.path.dirname(os.path.abspath(__file__))
    if os.environ.get("AIPB_PLAYBOOK_DIR") or os.path.basename(here) != "code":
        return
    pdir = os.path.dirname(here)
    root = os.path.dirname(os.path.dirname(pdir))
    if not os.path.isfile(os.path.join(root, ".aipb-root")):
        return
    for k, v in (("AIPB_ROOT", root), ("AIPB_PLAYBOOK_DIR", pdir), ("AIPB_CONFIG", os.path.join(pdir, "config.env")),
                 ("AIPB_STATE", os.path.join(pdir, "state.json")), ("AIPB_DATA", os.path.join(pdir, "data")),
                 ("AIPB_CORE_ENV", os.path.join(root, "config", "core.env"))):
        os.environ.setdefault(k, v)
    sys.path.insert(0, os.path.join(root, "core", "lib"))


_bootstrap()

SOURCE_ID = "bills-deadlines"
DISCOVERY_DAYS = 90               # how far back discovery looks
DISCOVERY_HEADERS = 500           # headers read by discovery (newest first)
MAX_CANDIDATES = 25
FIRST_SCAN_DAYS = 45              # a newly followed source: look this far back once
RESCAN_OVERLAP_DAYS = 3
MAX_BODIES_PER_RUN = 40
MAX_AI_PER_RUN = 10
MAX_ITEMS = 200
MAX_SEEN = 600
MAX_OUTBOX = 30
OUTBOX_DAYS = 3
FAILS_BEFORE_ALERT = 3
AMOUNT_MAX = Decimal("1000000")
DATE_PAST_DAYS = 30               # a due date may be at most this far before the mail
DATE_FUTURE_DAYS = 400            # ... and at most this far after it
DIGEST_MAX_LINES = 15
KINDS = ("bill", "subscription", "letter")
CURRENCIES = ("EUR", "USD", "GBP", "TRY", "CHF", "SEK", "NOK", "DKK", "PLN", "CAD", "AUD", "JPY", "CZK")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULTS = {"ACCOUNT": "default", "REMIND_DAYS": "7,2,0", "DIGEST_DAY": "mon", "AI_EXTRACT": "off",
            "DISCOVERY_NOTIFY": "on", "HISTORY": "none"}

# --- text catalog -----------------------------------------------------------------------------------

_T = None


def t(key: str, **values) -> str:
    """User-facing text in the user's language (messages/en.json, messages/<lang>.json, messages.json)."""
    global _T
    if _T is None:
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            from aipb import i18n
            _T = i18n.load() if os.environ.get("AIPB_PLAYBOOK_DIR") else i18n.load(here)
        except Exception:  # run outside aipb: English text from the catalog
            _T = _Catalog(here)
    return _T(key, **values)


class _Catalog:
    def __init__(self, here: str):
        self.data = {}
        try:
            with open(os.path.join(here, "messages", "en.json"), encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            pass

    def __call__(self, key: str, **values) -> str:
        try:
            return self.data[key].format(**values)
        except (KeyError, IndexError, ValueError):
            return self.data.get(key, key)


class ConfigError(Exception):
    pass


# --- config -----------------------------------------------------------------------------------------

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


def parse_remind_days(spec: str) -> list:
    out = []
    for p in (spec or "").replace(";", ",").split(","):
        p = p.strip()
        if not p:
            continue
        if not p.isdigit() or int(p) > 90:
            raise ConfigError(f"REMIND_DAYS entry {p!r}: use whole days from 0 to 90, e.g. 7,2,0.")
        out.append(int(p))
    if not out:
        raise ConfigError("REMIND_DAYS must have at least one number, e.g. 7,2,0.")
    return sorted(set(out), reverse=True)


def route_channels() -> list:
    """The channels of this playbook's delivery route (`aipb delivery route set bills-deadlines ...`, DESIGN.md §25).
    Empty (with `.mode` off or ask) when the user chose no notifications; notify.send then sends nothing."""
    from aipb import delivery
    from aipb.util import AipbError
    try:
        return delivery.channels_for("bills-deadlines")
    except AipbError as e:
        raise ConfigError(f"{e.message} {e.hint}".strip())


def load_config(cfg: dict, need_channels: bool = True) -> dict:
    c = {**DEFAULTS, **{k: v for k, v in cfg.items() if v is not None}}
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,19}", c["ACCOUNT"]):
        raise ConfigError("ACCOUNT must be a mailbox name from `aipb`, e.g. default.")
    channels = route_channels() if need_channels else []
    day = c["DIGEST_DAY"].strip().lower()[:3]
    if day != "off" and day not in DAYS:
        raise ConfigError("DIGEST_DAY must be mon..sun or off.")
    return {"account": c["ACCOUNT"], "channels": channels, "remind": parse_remind_days(c["REMIND_DAYS"]),
            "digest_day": day, "ai": c["AI_EXTRACT"].strip().lower() in ("on", "true", "1", "yes"),
            "discovery_notify": c["DISCOVERY_NOTIFY"].strip().lower() not in ("off", "false", "0", "no"),
            "history": c["HISTORY"] if c["HISTORY"] in ("none", "summary", "full") else "none"}


# --- text cleaning, masking ----------------------------------------------------------------------------

_FOLD = str.maketrans({"á": "a", "à": "a", "â": "a", "ä": "a", "é": "e", "è": "e", "ê": "e", "ë": "e", "í": "i",
                       "ì": "i", "î": "i", "ï": "i", "ó": "o", "ò": "o", "ô": "o", "ö": "o", "ú": "u", "ù": "u",
                       "û": "u", "ü": "u", "ñ": "n", "ç": "c", "ş": "s", "ğ": "g", "ı": "i", "İ": "i", "ß": "s",
                       "Á": "a", "É": "e", "Í": "i", "Ó": "o", "Ú": "u", "Ö": "o", "Ü": "u", "Ç": "c", "Ş": "s",
                       "Ğ": "g", "Ä": "a", "Ñ": "n"})


def fold(text: str) -> str:
    """Lower case without accents, one character per character (so positions stay valid)."""
    return text.translate(_FOLD).lower()


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁠-⁤⁦-⁩﻿]")
_URL = re.compile(r"(?:https?|ftp)://\S+|www\.\S+", re.I)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,4})?\b")
_LONGNUM = re.compile(r"\b\d{9,}\b")


def mask_excerpt(text: str, limit: int = 80) -> str:
    """A short, safe piece of a subject for notifications and state: no links, no account numbers, no secrets."""
    s = _CTRL.sub("", text or "")
    s = _URL.sub("[link]", s)
    s = _IBAN.sub("[iban]", s)
    s = _LONGNUM.sub("[number]", s)
    try:
        from aipb import ai
        s = ai.mask(s)
    except Exception:  # noqa: BLE001
        pass
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


# --- reading amounts and dates (no AI) ---------------------------------------------------------------------

_SYM = {"€": "EUR", "$": "USD", "£": "GBP", "₺": "TRY", "¥": "JPY"}
_WORD_CUR = {"eur": "EUR", "euro": "EUR", "euros": "EUR", "usd": "USD", "gbp": "GBP", "try": "TRY", "tl": "TRY",
             "lira": "TRY", "chf": "CHF", "sek": "SEK", "nok": "NOK", "dkk": "DKK", "pln": "PLN", "cad": "CAD",
             "aud": "AUD", "jpy": "JPY", "czk": "CZK"}
_NUM = r"(?:\d{1,3}(?:[.,'  ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
# codes are matched in capitals only, so an ordinary word such as "try" is never read as Turkish lira
_CUR = (r"(?:[€$£₺¥]|(?<![A-Za-z])(?:EUR|Euros?|euros?|USD|GBP|TRY|TL|Lira|lira|CHF|SEK|NOK|DKK|PLN|CAD|AUD|JPY|CZK)"
        r"(?![A-Za-z]))")
_AMT_PRE = re.compile(rf"(?P<cur>{_CUR})\s?(?P<num>{_NUM})(?![\d])")
_AMT_SUF = re.compile(rf"(?<![\d.,])(?P<num>{_NUM})\s?(?P<cur>{_CUR})")
_GOOD_KW = re.compile(r"\b(?:total|amount due|balance due|amount|betrag|gesamtbetrag|gesamtsumme|zu zahlen|summe|toplam|"
                      r"tutar|odenecek|borc|importe|total a pagar|a pagar|price|preis|fiyat|charged|payment of|"
                      r"pay|zahlbetrag|rechnungsbetrag)")
_BAD_KW = re.compile(r"\b(?:tax|vat|mwst|ust|kdv|iva|subtotal|ara toplam|discount|indirim|rabatt|shipping|versand|"
                     r"savings?|save|fee)\b")


def to_decimal(num: str):
    """'1.234,56' -> 1234.56, '1,234.56' -> 1234.56, '12,99' -> 12.99, '1.234' -> 1234, "1'234.50" -> 1234.50."""
    s = num.replace(" ", "").replace(" ", "").replace("'", "")
    has_dot, has_com = "." in s, "," in s
    try:
        if has_dot and has_com:
            dec = "." if s.rfind(".") > s.rfind(",") else ","
            thou = "," if dec == "." else "."
            s = s.replace(thou, "").replace(dec, ".")
        elif has_dot or has_com:
            sep = "." if has_dot else ","
            parts = s.split(sep)
            if len(parts) > 2:
                s = "".join(parts)
            elif len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3 and parts[0] != "0":
                s = "".join(parts)
            else:
                s = parts[0] + "." + parts[1]
        return Decimal(s)
    except (InvalidOperation, IndexError):
        return None


def amount_ok(d) -> bool:
    return d is not None and Decimal("0") < d <= AMOUNT_MAX


def fmt_decimal(d: Decimal) -> str:
    return f"{d.quantize(Decimal('0.01')):f}"


def find_amounts(text: str) -> list:
    """All 'number + currency' pairs: [(score, position, Decimal, currency)], best first."""
    found = []
    for rx in (_AMT_PRE, _AMT_SUF):
        for m in rx.finditer(text):
            cur = m.group("cur")
            code = _SYM.get(cur) or _WORD_CUR.get(cur.lower())
            val = to_decimal(m.group("num"))
            if not code or not amount_ok(val):
                continue
            ls = text.rfind("\n", 0, m.start()) + 1
            le = text.find("\n", m.end())
            line_before = fold(text[max(ls, m.start() - 70):m.start()])
            line_after = fold(text[m.end():(le if le >= 0 else len(text))][:40])
            score = 0
            if _GOOD_KW.search(line_before) or (rx is _AMT_SUF and _GOOD_KW.search(line_after)):
                score += 10
            if _BAD_KW.search(line_before):
                score -= 6
            found.append((score, m.start(), val, code))
    found.sort(key=lambda x: (-x[0], x[1]))
    return found


_MONTHS = {}
for _n, _names in enumerate((
        "january jan ocak oca januar enero ene", "february feb subat sub februar febrero",
        "march mar mart marz maerz mrz marzo", "april apr nisan nis abril abr",
        "may mayis mai mayo", "june jun haziran haz juni junio",
        "july jul temmuz tem juli julio", "august aug agustos agu august agosto ago",
        "september sept sep eylul eyl septiembre setiembre", "october oct ekim eki oktober octubre okt",
        "november nov kasim kas noviembre", "december dec aralik ara dezember dez diciembre dic"), start=1):
    for _w in _names.split():
        _MONTHS[_w] = _n
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
_D_ISO = re.compile(r"(?<![\d.-])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d])")
_D_NUM = re.compile(r"(?<![\d.\-/])(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})(?![\d])")
_D_MDY = re.compile(rf"\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b")
_D_DMY = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\.?\s+(?:de\s+|of\s+)?({_MON})\.?,?\s+(?:de\s+)?(\d{{4}})\b")
_DUE_KW = re.compile(r"\b(?:due date|due by|due on|payment due|pay by|pay before|pay until|due\b|last payment|"
                     r"final payment|deadline|respond by|son odeme|vade|son gun|en gec|odenmesi gereken|fallig|"
                     r"zahlbar bis|zahlungsziel|zahlungsfrist|frist|bis zum|spatestens|vencimiento|fecha limite|"
                     r"vence|pagar antes|pagar hasta|antes del)")
_RENEW_KW = re.compile(r"\b(?:renews|renewal|will renew|next billing|next payment|next charge|billed on|"
                       r"auto-renew|yenilen|yenileme|sonraki odeme|sonraki tahsilat|verlangert|nachste zahlung|"
                       r"nachste abbuchung|nachster abrechnungs|renueva|se renovara|proxima fecha|proximo cobro|"
                       r"proximo pago|proxima renovacion|renovacion)")


def _mk(y: int, m: int, d: int):
    try:
        return datetime.date(y, m, d)
    except ValueError:
        return None


def find_dates(text: str, usd_first: bool = False) -> list:
    """All dates in the text as [(position, date)]. Formats: 2026-12-31, 31.12.2026, 31/12/2026, 12/31/2026 (when the
    second number is above 12), December 31, 2026, 31 December 2026, 31 Aralik 2026, 31. Dezember 2026,
    31 de diciembre de 2026. Ambiguous 04/05/2026 is day/month (month/day with a $ amount in the mail)."""
    f = fold(text)
    out = []
    for m in _D_ISO.finditer(f):
        d = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            out.append((m.start(), m.end(), d))
    for m in _D_NUM.finditer(f):
        a, sep, b, y = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))
        y = y + 2000 if y < 100 else y
        if a > 12:
            d = _mk(y, b, a)
        elif b > 12:
            d = _mk(y, a, b)
        elif usd_first and sep == "/":
            d = _mk(y, a, b)
        else:
            d = _mk(y, b, a)
        if d:
            out.append((m.start(), m.end(), d))
    for m in _D_MDY.finditer(f):
        d = _mk(int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2)))
        if d:
            out.append((m.start(), m.end(), d))
    for m in _D_DMY.finditer(f):
        d = _mk(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1)))
        if d:
            out.append((m.start(), m.end(), d))
    out.sort()
    seen, uniq = set(), []
    for s, e, d in out:
        if (s, d) not in seen:
            seen.add((s, d))
            uniq.append((s, e, d))
    return uniq


def date_sane(d, mail_date) -> bool:
    return isinstance(d, datetime.date) and (mail_date - datetime.timedelta(days=DATE_PAST_DAYS)) <= d <= \
        (mail_date + datetime.timedelta(days=DATE_FUTURE_DAYS))


def classify_dates(text: str, mail_date) -> dict:
    """{"due": date|None, "renewal": date|None}: a date counts when a due/renewal phrase stands right before it."""
    f = fold(text)
    res = {"due": None, "renewal": None}
    for s, e, d in find_dates(text, usd_first="$" in text):
        if not date_sane(d, mail_date):
            continue
        ls = f.rfind("\n", 0, s) + 1
        window = f[max(ls, s - 55):s]
        best, kind = -1, ""
        for rx, k in ((_DUE_KW, "due"), (_RENEW_KW, "renewal")):
            for m in rx.finditer(window):
                if m.end() > best:
                    best, kind = m.end(), k
        if kind and res[kind] is None:
            res[kind] = d
    return res


_OFFICIAL = re.compile(r"\b(?:tax|vergi|steuer|finanzamt|bescheid|notice|fine|ceza|bussgeld|bussgeldbescheid|multa|"
                       r"hacienda|court|mahkeme|gericht|tribunal|municipal|belediye|gemeinde|ayuntamiento|"
                       r"customs|gumruk|zoll|aduana|official|resmi|amtlich|oficial|tebligat|zustellung|"
                       r"notificacion|verkehrs|traffic|trafik|parking)")
_SUBSCR = re.compile(r"\b(?:subscription|membership|renews?|renewal|your plan|abonelik|uyelik|yenilen\w*|abo|"
                     r"mitgliedschaft|verlangert|suscripcion|renueva|membresia|auto-renew)")
_BILLW = re.compile(r"\b(?:invoice|bill|billing|statement|payment due|amount due|fatura|odeme|rechnung|zahlung|"
                    r"factura|pago|due|overdue|mahnung|reminder)")
_PAIDW = re.compile(r"\b(?:receipt|thank you for your payment|payment received|payment successful|payment confirmation|"
                    r"makbuz|odemeniz alindi|odeme alindi|zahlung erhalten|zahlungsbestatigung|beleg|pago recibido|"
                    r"recibo|paid)")
_GOV_LABELS = {"gov", "gob", "gouv", "bund", "admin", "europa", "bel"}


def gov_domain(addr: str) -> bool:
    return bool(_GOV_LABELS & set(addr.rsplit("@", 1)[-1].lower().split(".")))


def kind_from_text(subject: str, addr: str, body: str = "") -> str:
    """bill | subscription | letter, from subject, sender domain and the start of the mail. Words only decide the
    label of an item; they trigger nothing."""
    subj = fold(subject)
    head = fold(body[:600])
    if gov_domain(addr) or _OFFICIAL.search(subj):
        return "letter"
    if _SUBSCR.search(subj) and not re.search(r"\b(?:overdue|mahnung)", subj):
        return "subscription"
    if _BILLW.search(subj):
        return "bill"
    if _SUBSCR.search(head):
        return "subscription"
    return "bill"


def analyze(subject: str, body: str, mail_date, addr: str = "") -> dict:
    """Plain-code reading of one mail: kind, amount, currency, due date, renewal date, whether it is a payment
    confirmation. Fields it cannot find are None."""
    text = f"{subject}\n{body}"
    kind = kind_from_text(subject, addr, body)
    amounts = find_amounts(text)
    dates = classify_dates(text, mail_date)
    amount, cur = (fmt_decimal(amounts[0][2]), amounts[0][3]) if amounts else (None, None)
    return {"kind": kind, "amount": amount, "currency": cur, "due": dates["due"], "renewal": dates["renewal"],
            "confirmation": bool(_PAIDW.search(fold(subject))), "src": "regex"}


# --- optional AI helper: extraction only, validated strictly ---------------------------------------------

def validate_ai(text: str, mail_date):
    """Parse the helper's one-line JSON. Every field is checked on its own; anything odd is dropped. Returns a dict
    with at least one valid field, or None."""
    m = re.search(r"\{[^{}]*\}", text or "", re.S)
    if not m:
        return None
    try:
        raw = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    out = {}
    a = raw.get("amount")
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        a = str(a)
    if isinstance(a, str) and re.fullmatch(r"\d{1,7}(?:[.,]\d{1,2})?", a.strip()):
        d = to_decimal(a.strip())
        if amount_ok(d):
            out["amount"] = fmt_decimal(d)
    c = raw.get("currency")
    if isinstance(c, str) and c.strip().upper() in CURRENCIES:
        out["currency"] = c.strip().upper()
    due = raw.get("due")
    if isinstance(due, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due.strip()):
        d2 = _mk(int(due[:4]), int(due[5:7]), int(due[8:10]))
        if d2 and date_sane(d2, mail_date):
            out["due"] = d2
    k = raw.get("kind")
    if isinstance(k, str) and k.strip().lower() in KINDS:
        out["kind"] = k.strip().lower()
    return out or None


def ai_extract(subject: str, body: str, mail_date):
    """Ask the AI helper for the fields the plain reader missed. Mail text goes in only through wrap_untrusted.
    Returns validated fields or None (helper off, over budget, failed, or answered nonsense)."""
    try:
        from aipb import ai, mailbox
        wrapped = mailbox.wrap_untrusted(f"Subject: {subject}\n\n{body}", label="bill mail", max_chars=4000)
        prompt = ai.prompt_template(
            "Read the email in the block and extract the amount to pay, its currency, the due date and the kind.",
            {"mail": wrapped},
            'Reply with exactly ONE line of JSON and nothing else: {"amount": <number or null>, "currency": '
            '"<ISO code or null>", "due": "<YYYY-MM-DD or null>", "kind": "<bill|subscription|letter or null>"}. '
            "Use null for anything not stated in the mail. Do not guess.")
        res = ai.ask(prompt, source=SOURCE_ID, max_input_chars=9000, timeout=45)
    except Exception:  # noqa: BLE001 - the helper must never stop the run
        return None
    if not res.ok:
        return None
    return validate_ai(res.text, mail_date)


# --- state ------------------------------------------------------------------------------------------------------

def fresh_state() -> dict:
    return {"version": 1, "sources": {}, "items": {}, "seen": [], "subs": {}, "told_candidates": [], "outbox": [],
            "digest_week": "", "disc_week": "", "fail_days": 0, "fail_sent": False, "last_scan": ""}


def load_state(path: str) -> dict:
    st = fresh_state()
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k in st:
                if k in raw and isinstance(raw[k], type(st[k])):
                    st[k] = raw[k]
    except (OSError, ValueError):
        pass
    return st


def save_state(path: str, st: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def prune(st: dict, today: datetime.date) -> None:
    keep = {}
    for k, it in st["items"].items():
        due = parse_iso(it.get("due"))
        old = due and (today - due).days > (7 if it.get("paid") else 60)
        stale = not due and (today - (parse_iso(it.get("seen")) or today)).days > 30
        if not (old or stale):
            keep[k] = it
    if len(keep) > MAX_ITEMS:
        keep = dict(sorted(keep.items(), key=lambda kv: kv[1].get("seen", ""))[-MAX_ITEMS:])
    st["items"] = keep
    st["seen"] = st["seen"][-MAX_SEEN:]
    st["told_candidates"] = st["told_candidates"][-200:]


def parse_iso(text):
    try:
        return datetime.date.fromisoformat(text) if text else None
    except (ValueError, TypeError):
        return None


# --- sources and rules ----------------------------------------------------------------------------------------

_ADDR = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_DOMAIN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")


def norm_source(text: str) -> str:
    """'Shop <Billing@Shop.com>' -> 'billing@shop.com'; 'shop.com' or '@shop.com' -> 'shop.com' (a whole domain)."""
    s = (email.utils.parseaddr(text or "")[1] or (text or "")).strip().lower().lstrip("@")
    if _ADDR.match(s) or _DOMAIN.match(s):
        return s
    raise ValueError(f"{text!r} is not an email address or a domain name.")


def source_match(addr: str, sources) -> bool:
    """addr equals a listed address, or its domain equals / is a subdomain of a listed domain."""
    addr = (addr or "").lower()
    dom = addr.rsplit("@", 1)[-1]
    return any(addr == s or ("@" not in s and (dom == s or dom.endswith("." + s))) for s in sources)


def load_rules():
    from aipb import mailrules
    return mailrules.load_rules()


# --- mailbox ----------------------------------------------------------------------------------------------------

def open_mailbox(conf: dict):
    from aipb import mailbox
    return mailbox.open_account(conf["account"])


def short_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:8]


def mail_day(h, today):
    return h.date.date() if getattr(h, "date", None) else today


# --- discovery ---------------------------------------------------------------------------------------------------

def candidate_kind(h) -> str:
    """'' unless the HEADERS make this sender look like bills, subscriptions or official letters."""
    from aipb import mailrules
    subj = fold(h.subject or "")
    if mailrules.looks_like_bill(h):
        return kind_from_text(h.subject or "", h.from_addr)
    if gov_domain(h.from_addr) and (_OFFICIAL.search(subj) or _BILLW.search(subj)):
        return "letter"
    if mailrules.is_bulk(h) and _OFFICIAL.search(subj):
        return "letter"
    return ""


def discover(mb, st: dict, rules, today) -> list:
    """Look at the headers of the last 90 days, then (for candidate senders only) the newest body, to see whether
    amounts and dates can be read. Nothing is followed, stored or marked. Returns candidate dicts, most mails first."""
    from aipb import mailbox, mailrules
    groups = {}
    for h in mb.list_headers(n=DISCOVERY_HEADERS, since_days=DISCOVERY_DAYS):
        addr = (h.from_addr or "").lower()
        if not _ADDR.match(addr) or addr in mb.me or mailrules.auth_failed(h):
            continue
        if source_match(addr, st["sources"]) or source_match(addr, rules.declined_bill_sources):
            continue
        if mailrules.matches(addr, rules.noise_senders, rules.noise_domains):
            continue
        kind = candidate_kind(h)
        if not kind:
            continue
        g = groups.setdefault(addr, {"source": addr, "count": 0, "kinds": {}, "last": None, "newest": h})
        g["count"] += 1
        g["kinds"][kind] = g["kinds"].get(kind, 0) + 1
        d = mail_day(h, today)
        if g["last"] is None or d > g["last"]:
            g["last"], g["newest"] = d, h
    out = []
    for g in sorted(groups.values(), key=lambda x: (-x["count"], x["source"]))[:MAX_CANDIDATES]:
        readable = None
        try:
            body = mb.fetch_body(g["newest"], max_chars=8000)
            a = analyze(g["newest"].subject or "", body.text, g["last"], g["source"])
            readable = bool(a["amount"] or a["due"] or a["renewal"])
        except (mailbox.MailboxError, OSError):
            pass
        kind = max(g["kinds"], key=lambda k: (g["kinds"][k], k))
        out.append({"source": g["source"], "count": g["count"], "kind": kind, "last": g["last"].isoformat(),
                    "readable": readable})
    return out


def disc_message(cands: list) -> tuple:
    lines = [t("disc.intro", n=len(cands))]
    for c in cands[:8]:
        lines.append(t("disc.line", source=c["source"], count=c["count"], looks=t("looks." + c["kind"])))
    if len(cands) > 8:
        lines.append(t("disc.more", n=len(cands) - 8))
    lines += ["", t("disc.how")]
    return t("disc.title"), "\n".join(lines)


# --- ingest: new mail of followed sources -------------------------------------------------------------------

def ingest(mb, conf: dict, st: dict, now: float, today) -> list:
    """Read new mail of followed sources. Returns notices [(severity, title, body, key)]."""
    from aipb import mailbox, mailrules
    notices, bodies, ai_calls, capped = [], 0, 0, False
    seen = set(st["seen"])
    for src, meta in sorted(st["sources"].items()):
        since = parse_iso(meta.get("since")) or today - datetime.timedelta(days=FIRST_SCAN_DAYS)
        last = parse_iso(st["last_scan"]) if meta.get("scanned") else None
        days = (today - (last or since)).days + RESCAN_OVERLAP_DAYS
        heads = mb.list_headers(n=30, since_days=max(1, min(days, 120)), sender=src)
        for h in sorted(heads, key=lambda x: x.date or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)):
            sid = short_id(h.message_id or f"{h.uid}:{h.subject}:{h.date}")
            if sid in seen or not source_match((h.from_addr or "").lower(), [src]):
                continue
            if mailrules.auth_failed(h) or (h.from_addr or "").lower() in mb.me:
                seen.add(sid)
                continue
            if bodies >= MAX_BODIES_PER_RUN:
                capped = True
                break
            bodies += 1
            seen.add(sid)
            try:
                body = mb.fetch_body(h, max_chars=12000).text
            except (mailbox.MailboxError, OSError):
                seen.discard(sid)
                continue
            md = mail_day(h, today)
            a = analyze(h.subject or "", body, md, h.from_addr)
            need = (a["amount"] is None or (a["due"] is None and a["renewal"] is None)) and not a["confirmation"]
            if conf["ai"] and need and ai_calls < MAX_AI_PER_RUN:
                ai_calls += 1
                extra = ai_extract(h.subject or "", body, md)
                if extra:
                    used = False
                    for k in ("amount", "currency"):
                        if a[k] is None and k in extra:
                            a[k], used = extra[k], True
                    if a["due"] is None and a["renewal"] is None and "due" in extra:
                        a["due"], used = extra["due"], True
                    if used:
                        a["src"] = "ai"
            notices += record(st, h, a, md, today)
        if not capped:
            meta["scanned"] = True
    st["seen"] = st["seen"] + sorted(seen - set(st["seen"]))
    if not capped:                      # over the cap: the rest is read at the next run, from the same starting day
        st["last_scan"] = today.isoformat()
    return notices


def record(st: dict, h, a: dict, md, today) -> list:
    """Turn one read mail into an item and/or a price-change notice."""
    notices = []
    src = (h.from_addr or "").lower()
    kind = a["kind"]
    when = a["due"] or a["renewal"]
    amount, cur = a["amount"], a["currency"]
    flag = a["src"] == "ai"
    if kind == "subscription" and amount:
        prev = st["subs"].get(src)
        if prev and prev.get("currency") == cur and prev.get("amount") != amount and (prev.get("seen") or "") < md.isoformat():
            notices.append(("warning" if not flag else "info", t("price.title", sender=src),
                            t("price.body", old=fmt_money(prev["amount"], prev.get("currency")), new=fmt_money(amount, cur),
                              date=md.isoformat()) + (("\n" + t("rem.unverified")) if flag else ""),
                            "price:" + short_id(src + md.isoformat() + amount)))
        if not prev or (prev.get("seen") or "") <= md.isoformat():
            st["subs"][src] = {"amount": amount, "currency": cur, "seen": md.isoformat()}
        st["subs"] = dict(list(st["subs"].items())[-60:])
    if not when and (a["confirmation"] or kind == "subscription"):
        return notices                      # a receipt or a plain subscription mail: price noted above, nothing to remind
    iid = short_id(f"{src}|{kind}|{when.isoformat()}") if when else short_id(h.message_id or f"{src}|{h.subject}|{md}")
    old = st["items"].get(iid)
    item = {"id": iid, "sender": src, "kind": kind, "amount": amount or "", "currency": cur or "",
            "due": when.isoformat() if when else "", "renewal": bool(a["renewal"] and not a["due"]),
            "msgid": (h.message_id or "")[:200], "excerpt": mask_excerpt(h.subject or ""), "seen": md.isoformat(),
            "src": a["src"], "paid": False, "told": [], "overdue_told": False, "nodate_told": False}
    if old:                                  # the same bill mailed again (reminder mail): keep what was announced
        for k in ("paid", "told", "overdue_told", "nodate_told"):
            item[k] = old.get(k, item[k])
        if old.get("amount") and not amount:
            item["amount"], item["currency"] = old["amount"], old.get("currency", "")
    st["items"][iid] = item
    return notices


def fmt_money(amount, cur) -> str:
    return f"{amount} {cur}".strip() if amount else t("amount.unknown")


# --- reminders -------------------------------------------------------------------------------------------------------

def what(item: dict) -> str:
    return t("label", kind=t("kind." + item["kind"]), sender=item["sender"])


def reminder_for(item: dict, today, steps: list):
    """The one reminder due for this item right now, or None. Each step is announced once; a jump straight past a step
    announces the newest one reached; an overdue bill or letter is announced once (a subscription just rolls over)."""
    due = parse_iso(item.get("due"))
    if item.get("paid") or not due:
        return None
    days = (due - today).days
    if days < 0:
        if item["kind"] != "subscription" and not item.get("overdue_told"):
            item["overdue_told"] = True
            return ("overdue", days)
        return None
    pending = [s for s in steps if days <= s and s not in item["told"]]
    if not pending:
        return None
    step = min(pending)
    item["told"] = sorted(set(item["told"]) | {s for s in steps if s >= step})
    return ("due", days)


def item_body(item: dict, extra_overdue: int = 0) -> str:
    lines = []
    if item["amount"]:
        lines.append(t("rem.amount", amount=fmt_money(item["amount"], item["currency"])))
    if item["due"]:
        lines.append(t("rem.renews" if item.get("renewal") else "rem.due", date=item["due"]))
    if extra_overdue:
        lines.append(t("rem.overdue_by", days=plural_days(extra_overdue)))
    if item.get("excerpt"):
        lines.append(t("rem.mail", excerpt=item["excerpt"], seen=item["seen"]))
    if item.get("src") == "ai":
        lines.append(t("rem.unverified"))
    lines += ["", t("rem.paid", id=item["id"]), t("rem.safe")]
    return "\n".join(lines)


def plural_days(n: int) -> str:
    return t("days.one" if n == 1 else "days.many", n=n)


def reminders(st: dict, today, conf: dict) -> list:
    out = []
    for item in sorted(st["items"].values(), key=lambda i: (i.get("due") or "9", i["id"])):
        r = reminder_for(item, today, conf["remind"])
        label = what(item)
        if r and r[0] == "overdue":
            out.append(("warning", t("rem.title.overdue", label=label), item_body(item, -r[1]), f"over:{item['id']}"))
        elif r:
            days = r[1]
            renew = item.get("renewal")
            if days == 0:
                title = t("rem.title.renew_today" if renew else "rem.title.today", label=label)
            else:
                title = t("rem.title.renew" if renew else "rem.title.due", label=label, days=plural_days(days))
            out.append(("warning" if days <= 2 else "info", title, item_body(item), f"due:{item['id']}:{days}"))
        elif not item["due"] and not item.get("nodate_told") and item["kind"] != "subscription":
            item["nodate_told"] = True
            out.append(("info", t("nodate.title", label=label),
                        t("nodate.body", amount=fmt_money(item["amount"], item["currency"])) + "\n"
                        + (t("rem.unverified") + "\n" if item.get("src") == "ai" else "")
                        + t("rem.mail", excerpt=item["excerpt"], seen=item["seen"]) + "\n\n" + t("rem.safe"),
                        f"nodate:{item['id']}"))
    return out


def digest(st: dict, today) -> tuple:
    """(title, body) of the weekly list, or None when there is nothing to show."""
    over, soon, nodate = [], [], []
    for it in st["items"].values():
        if it.get("paid"):
            continue
        due = parse_iso(it["due"])
        text = f"{what(it)}" + (f", {fmt_money(it['amount'], it['currency'])}" if it["amount"] else "") \
            + (t("flag.unverified") if it.get("src") == "ai" else "")
        if not due:
            if it["kind"] != "subscription":
                nodate.append(("9", text))
        elif due < today:
            if it["kind"] != "subscription":
                over.append((it["due"], text))
        elif (due - today).days <= 35:
            soon.append((it["due"], text))
    if not (over or soon or nodate):
        return None
    lines, shown, left = [], 0, DIGEST_MAX_LINES
    for head, rows in (("digest.overdue", sorted(over)), ("digest.upcoming", sorted(soon)),
                       ("digest.nodate", sorted(nodate))):
        rows = rows[:left]
        if not rows:
            continue
        lines += ([""] if lines else []) + [t(head) + ":"]
        lines += [t("digest.line", date=d if d != "9" else "?", what=x) for d, x in rows]
        left -= len(rows)
        shown += len(rows)
    total = len(over) + len(soon) + len(nodate)
    if total > shown:
        lines.append(t("digest.more", n=total - shown))
    lines += ["", t("rem.safe")]
    return t("digest.title"), "\n".join(lines)


# --- sending (outbox: a message counts as sent only after a channel took it) ---------------------------------

def deliver(conf: dict, st: dict, now: float) -> int:
    """Try every queued message; keep the ones no channel accepted. 'held' (quiet hours) is accepted: core keeps it."""
    try:
        from aipb import notify
    except Exception as e:  # noqa: BLE001
        print(f"notify unavailable: {e.__class__.__name__}")
        return 2
    rc, keep = 0, []
    for m in st["outbox"]:
        if now - m.get("at", now) > OUTBOX_DAYS * 86400:
            continue
        try:
            res = notify.send(conf["channels"], m["title"], m["body"], m["severity"], source=SOURCE_ID)
            ok = notify.delivered(res)
        except Exception as e:  # noqa: BLE001
            print(f"notify failed: {getattr(e, 'message', e.__class__.__name__)}")
            ok = False
        print("notify", m["severity"], "ok" if ok else "failed")
        if not ok:
            keep.append(m)
            rc = 2
    st["outbox"] = keep[-MAX_OUTBOX:]
    return rc


def queue(st: dict, now: float, notices: list) -> None:
    have = {m.get("key") for m in st["outbox"]}
    for sev, title, body, key in notices:
        if key not in have:
            st["outbox"].append({"severity": sev, "title": title, "body": body, "key": key, "at": now})
            have.add(key)


# --- summary, history -------------------------------------------------------------------------------------

def write_summary(st: dict, today) -> None:
    try:
        from aipb import summary
        open_items = [i for i in st["items"].values() if not i.get("paid") and parse_iso(i["due"])]
        over = [i for i in open_items if parse_iso(i["due"]) < today and i["kind"] != "subscription"]
        coming = sorted(i["due"] for i in open_items if parse_iso(i["due"]) >= today)
        if not st["sources"]:
            summary.write("unknown", t("summary.none"))
        elif over:
            summary.write("warn", t("summary.over", over=len(over), n=len(open_items)))
        elif coming:
            summary.write("ok", t("summary.ok", n=len(open_items), date=coming[0]))
        else:
            summary.write("ok", t("summary.empty"))
    except Exception as e:  # noqa: BLE001
        print("summary not written:", e.__class__.__name__)


def write_history(ddir: str, mode: str, now: float, rows: list) -> None:
    if mode == "none" or not ddir or not rows:
        return
    day = datetime.datetime.fromtimestamp(now).date().isoformat()
    at = datetime.datetime.fromtimestamp(now).astimezone().replace(microsecond=0).isoformat()
    lines = ""
    for it in rows:
        row = {"at": at, "id": it["id"], "kind": it["kind"], "sender": it["sender"], "amount": it["amount"],
               "currency": it["currency"], "due": it["due"]}
        if mode == "full":
            row["excerpt"] = it.get("excerpt", "")
        lines += json.dumps(row, ensure_ascii=False) + "\n"
    os.makedirs(ddir, exist_ok=True)
    fd = os.open(os.path.join(ddir, f"{day}.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, lines.encode("utf-8"))
    finally:
        os.close(fd)


# --- the scheduled run ---------------------------------------------------------------------------------------------

def iso_week(today) -> str:
    y, w, _ = today.isocalendar()
    return f"{y}-W{w:02d}"


def scheduled(conf: dict, st: dict, now: float, today) -> int:
    new_items_before = set(st["items"])
    notices, mb, error = [], None, ""
    week = iso_week(today)
    discovery_due = (conf["discovery_notify"] and DAYS[today.weekday()] == conf["digest_day"]
                     and st["disc_week"] != week)
    if st["sources"] or discovery_due:
        try:
            mb = open_mailbox(conf)
        except Exception as e:  # noqa: BLE001 - AipbError, OSError ...
            error = getattr(e, "message", "") or e.__class__.__name__
    try:
        if mb is not None and st["sources"]:
            try:
                notices += ingest(mb, conf, st, now, today)
                st["fail_days"], st["fail_sent"] = 0, False
            except Exception as e:  # noqa: BLE001
                error = getattr(e, "message", "") or e.__class__.__name__
        if error and st["sources"]:
            st["fail_days"] += 1
            print(f"mailbox problem ({st['fail_days']} in a row): {error}")
            if st["fail_days"] >= FAILS_BEFORE_ALERT and not st["fail_sent"]:
                st["fail_sent"] = True
                notices.append(("warning", t("err.title"), t("err.body", days=st["fail_days"], error=mask_excerpt(error, 120)),
                                f"err:{iso_week(today)}"))
        notices += reminders(st, today, conf)
        if DAYS[today.weekday()] == conf["digest_day"]:
            if st["digest_week"] != week:
                st["digest_week"] = week
                d = digest(st, today)
                if d:
                    notices.append(("info", d[0], d[1], f"digest:{week}"))
            if conf["discovery_notify"] and mb is not None and st["disc_week"] != week:
                st["disc_week"] = week
                try:
                    cands = discover(mb, st, load_rules(), today)
                except Exception as e:  # noqa: BLE001
                    cands = []
                    print("discovery failed:", getattr(e, "message", e.__class__.__name__))
                new = [c for c in cands if c["source"] not in st["told_candidates"]]
                if new:
                    title, body = disc_message(new)
                    notices.append(("info", title, body, f"disc:{week}"))
                    st["told_candidates"] += [c["source"] for c in new]
    finally:
        if mb is not None:
            mb.close()
    queue(st, now, notices)
    prune(st, today)
    return len(set(st["items"]) - new_items_before)


def run_scheduled(conf: dict, now: float) -> int:
    state_path = os.environ["AIPB_STATE"]
    today = datetime.datetime.fromtimestamp(now).date()
    st = load_state(state_path)
    if not st["sources"] and not st["outbox"] and not conf["discovery_notify"]:
        write_summary(st, today)
        print("no sources followed yet")
        return 0
    added = scheduled(conf, st, now, today)
    save_state(state_path, st)                 # what was read is kept even if sending fails below
    rc = deliver(conf, st, now)
    save_state(state_path, st)
    write_summary(st, today)
    write_history(os.environ.get("AIPB_DATA", ""), conf["history"], now,
                  [i for i in st["items"].values() if i["seen"] == today.isoformat()])
    print(f"sources {len(st['sources'])}, open items {len(st['items'])}, new {added}")
    return rc


# --- commands for the session (the agent runs these; see SKILL.md) ------------------------------------------

def usage() -> int:
    print("usage: run.py [discover [--json] | follow <source> | decline <source> | unfollow <source> | "
          "paid <id> | list [--json]]")
    return 1


def cmd_discover(conf: dict, as_json: bool, now: float) -> int:
    today = datetime.datetime.fromtimestamp(now).date()
    st = load_state(os.environ["AIPB_STATE"])
    rules = load_rules()
    with open_mailbox(conf) as mb:
        cands = discover(mb, st, rules, today)
    if as_json:
        print(json.dumps({"window_days": DISCOVERY_DAYS, "candidates": cands, "followed": sorted(st["sources"]),
                          "declined": sorted(rules.declined_bill_sources)}, indent=2))
    elif not cands:
        print("No new sources found.")
    else:
        for c in cands:
            r = {True: "amounts/dates readable", False: "no amounts/dates found", None: "not checked"}[c["readable"]]
            print(f"{c['source']}  {c['count']} mails  {c['kind']}  last {c['last']}  {r}")
    return 0


def cmd_source(action: str, raw: str, now: float) -> int:
    from aipb import mailrules
    try:
        src = norm_source(raw)
    except ValueError as e:
        print(e)
        return 1
    state_path = os.environ["AIPB_STATE"]
    st = load_state(state_path)
    rules = mailrules.load_rules()
    today = datetime.datetime.fromtimestamp(now).date()
    if action == "follow":
        if src in rules.declined_bill_sources:
            mailrules.remove_rule(rules, "declined", src)   # the user changed their mind: they asked for it now
            mailrules.save_rules(rules)
        st["sources"][src] = {"since": (today - datetime.timedelta(days=FIRST_SCAN_DAYS)).isoformat(), "scanned": False}
        print(f"following {src}; its recent mails are read at the next run (`aipb run {SOURCE_ID}`).")
    elif action == "decline":
        if src not in rules.declined_bill_sources:
            mailrules.add_rule(rules, "declined", src)
            mailrules.save_rules(rules)
        st["sources"].pop(src, None)
        print(f"declined {src}; it will not be proposed again.")
    else:
        if st["sources"].pop(src, None) is None:
            print(f"{src} was not followed.")
            return 1
        print(f"no longer following {src} (it can be proposed again; use `decline` to stop that).")
    save_state(state_path, st)
    return 0


def cmd_paid(raw: str) -> int:
    state_path = os.environ["AIPB_STATE"]
    st = load_state(state_path)
    ids = [i for i in st["items"] if i.startswith(raw.strip().lower())] if raw.strip() else []
    if len(ids) != 1:
        print("No item with that id." if not ids else "That id is not unique; give more characters.")
        return 1
    st["items"][ids[0]]["paid"] = True
    save_state(state_path, st)
    print(f"marked {ids[0]} as paid; no more reminders for it.")
    return 0


def cmd_list(as_json: bool, now: float) -> int:
    st = load_state(os.environ["AIPB_STATE"])
    try:
        declined = sorted(load_rules().declined_bill_sources)
    except Exception:  # noqa: BLE001
        declined = []
    items = sorted(st["items"].values(), key=lambda i: (i["due"] or "9", i["id"]))
    if as_json:
        print(json.dumps({"followed": sorted(st["sources"]), "declined": declined, "items": items}, indent=2,
                         ensure_ascii=False))
        return 0
    print("followed:", ", ".join(sorted(st["sources"])) or "none")
    for i in items:
        print(f"{i['id']}  {i['due'] or 'no date':10}  {i['kind']:12} {i['sender']}  {i['amount']} {i['currency']}"
              f"{'  PAID' if i['paid'] else ''}{'  (unverified)' if i['src'] == 'ai' else ''}")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    now = float(os.environ["BILLS_NOW"]) if os.environ.get("BILLS_NOW") else time.time()
    if not os.environ.get("AIPB_STATE") or not os.environ.get("AIPB_CONFIG"):
        print("Run this through `aipb run bills-deadlines`, or from the installed copy under <root>/playbooks/.")
        return 1
    cmd = argv[0] if argv else ""
    try:
        conf = load_config(read_env(os.environ["AIPB_CONFIG"]), need_channels=not cmd)
    except ConfigError as e:
        print(f"config error: {e}")
        try:
            from aipb import summary
            summary.write("unknown", t("summary.config", error=e))
        except Exception:  # noqa: BLE001
            pass
        return 1
    if not cmd:
        return run_scheduled(conf, now)
    rest = [a for a in argv[1:] if a != "--json"]
    if cmd == "discover" and not rest:
        return cmd_discover(conf, "--json" in argv, now)
    if cmd in ("follow", "decline", "unfollow") and len(rest) == 1:
        return cmd_source(cmd, rest[0], now)
    if cmd == "paid" and len(rest) == 1:
        return cmd_paid(rest[0])
    if cmd == "list" and not rest:
        return cmd_list("--json" in argv, now)
    return usage()


if __name__ == "__main__":
    sys.exit(main())
