"""Notification channels; see DESIGN.md §2 ("channel").

A channel is configured once (`aipb channel add`) and used by every playbook. All channels receive the
same Message and handle their own limits and formatting. Errors carry a plain-language hint and never
contain secret values.
"""
from __future__ import annotations

import json
import os
import smtplib
import socket
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage

from . import style
from .util import AipbError

SEVERITIES = ("info", "warning", "critical", "resolved")
ICON = style.DEFAULT_ICON  # the default map; the live symbol comes from style.icon() (ICONS / ICON_* in core.env)


class ChannelError(AipbError):
    pass


class Message:
    def __init__(self, title: str, body: str = "", severity: str = "info", link: str = "", host: str = ""):
        if severity not in SEVERITIES:
            raise AipbError(f"Unknown severity {severity!r}.", f"Use one of: {', '.join(SEVERITIES)}.")
        self.title, self.body, self.severity, self.link = title.strip(), body.strip(), severity, link
        self.host = host or socket.gethostname()

    def text(self, limit: int = 4000) -> str:
        """Plain text for chat-like channels, cut to the channel's limit."""
        foot = f"\n\n— {self.host} · ai-playbooks"
        head = style.with_icon(self.severity, self.title)
        body = f"\n\n{self.body}" if self.body else ""
        link = f"\n\n{self.link}" if self.link else ""
        full = head + body + link + foot
        if len(full) <= limit:
            return full
        room = limit - len(head) - len(link) - len(foot) - len("\n\n…(truncated)")
        return head + (f"\n\n{self.body[:max(room, 0)]}…(truncated)") + link + foot


def _http(url: str, payload=None, headers=None, method: str = "POST", timeout: int = 15) -> tuple:
    data = json.dumps(payload).encode() if payload is not None else None
    h = {"Content-Type": "application/json", "User-Agent": "ai-playbooks"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ChannelError(f"Could not connect: {reason}",
                           "Check the address and the server's internet/firewall; then try again.")


class Channel:
    id = ""
    name = ""
    guide = ""
    questions: list = []
    network: list = []

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def secrets(self) -> list:
        return [self.cfg.get(q["key"], "") for q in self.questions if q.get("secret") and self.cfg.get(q["key"])]

    def validate(self) -> None:
        pass

    def max_chars(self) -> int:
        """Longest text this channel takes in one message; delivery.py splits bundles on section boundaries."""
        return 4000

    def send(self, msg: Message) -> None:
        raise NotImplementedError


def _smtp_login(s, user: str, password: str) -> None:
    """One PLAIN attempt when the server offers it. `login()` would try the next mechanism after a refusal, and Gmail
    answers that by dropping the connection, which hides the "wrong password" reply."""
    s.ehlo_or_helo_if_needed()
    if "PLAIN" in s.esmtp_features.get("auth", "").upper().split():
        s.user, s.password = user, password
        s.auth("PLAIN", s.auth_plain)
    else:
        s.login(user, password)


class Email(Channel):
    id, name, guide = "email", "Email (SMTP)", "gmail-app-password.md"
    network = ["smtp.gmail.com:465"]
    questions = [
        {"key": "SMTP_HOST", "default": "smtp.gmail.com", "prompt": "Mail server. Gmail: smtp.gmail.com."},
        {"key": "SMTP_PORT", "default": "465", "prompt": "465 (most common). If blocked, try 587 with starttls."},
        {"key": "SMTP_SECURITY", "default": "ssl", "choices": ["ssl", "starttls", "none"],
         "prompt": "ssl for port 465, starttls for 587."},
        {"key": "SMTP_USER", "required": True, "prompt": "Your full email address, e.g. you@gmail.com."},
        {"key": "SMTP_PASSWORD", "required": True, "secret": True,
         "prompt": "For Gmail an *app password* (16 letters), not your normal password. See the guide."},
        {"key": "MAIL_FROM", "prompt": "Sender address. Empty = same as SMTP_USER."},
        {"key": "MAIL_TO", "required": True, "prompt": "Where alerts go. Several: separate with commas."},
    ]

    def validate(self):
        if not str(self.cfg.get("SMTP_PORT", "")).isdigit():
            raise ChannelError("SMTP_PORT must be a number, e.g. 465.")

    def max_chars(self) -> int:
        return 100_000

    def send(self, msg: Message) -> None:
        c = self.cfg
        m = EmailMessage()
        m["Subject"] = style.with_icon(msg.severity, f"[{msg.host}] {msg.title}")
        m["From"] = c.get("MAIL_FROM") or c["SMTP_USER"]
        m["To"] = c["MAIL_TO"]
        m.set_content(msg.text(limit=100_000))
        host, port, sec = c["SMTP_HOST"], int(c["SMTP_PORT"]), c.get("SMTP_SECURITY", "ssl")
        ctx = ssl.create_default_context()
        try:
            # local_hostname avoids a reverse-DNS lookup (getfqdn) that can hang for a minute on some hosts
            me = socket.gethostname() or "localhost"
            if sec == "ssl":
                s = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx, local_hostname=me)
            else:
                s = smtplib.SMTP(host, port, timeout=20, local_hostname=me)
            with s:
                if sec == "starttls":
                    s.starttls(context=ctx)
                if c.get("SMTP_USER") and c.get("SMTP_PASSWORD"):
                    _smtp_login(s, c["SMTP_USER"], c["SMTP_PASSWORD"])
                s.send_message(m)
        except smtplib.SMTPAuthenticationError:
            raise ChannelError("The mail server rejected the username or password.",
                               "For Gmail, use an app password (guide: gmail-app-password.md), not the "
                               "normal password. Check that 2-Step Verification is on.")
        except smtplib.SMTPRecipientsRefused:
            raise ChannelError("The mail server refused the recipient address.", "Check MAIL_TO for typos.")
        except ssl.SSLError:
            raise ChannelError(f"Secure connection failed on port {port}.",
                               "Port 465 needs SMTP_SECURITY=ssl; port 587 needs starttls.")
        except smtplib.SMTPException as e:  # before OSError: SMTPException is an OSError subclass
            raise ChannelError(f"Mail server error: {e}")
        except OSError as e:
            raise ChannelError(f"Could not reach {host}:{port} ({e.__class__.__name__}).",
                               "Some hosting providers block mail ports. Try port 587 with starttls, ask the "
                               "provider to unblock, or use another channel (Telegram, ntfy).")


class Telegram(Channel):
    id, name, guide = "telegram", "Telegram", "telegram-bot.md"
    network = ["api.telegram.org:443"]
    questions = [
        {"key": "BOT_TOKEN", "required": True, "secret": True,
         "prompt": "The token BotFather gives you, like 123456:ABC-DEF... See the guide."},
        {"key": "CHAT_ID", "required": True,
         "prompt": "Your chat id. Don't look it up: send /start to your bot, then run "
                   "`aipb channel discover telegram`."},
    ]
    LIMIT = 4096

    def max_chars(self) -> int:
        return self.LIMIT

    def api(self) -> str:
        return os.environ.get("AIPB_TELEGRAM_API", "https://api.telegram.org")

    def _call(self, method: str, payload=None, http_method="POST"):
        status, body = _http(f"{self.api()}/bot{self.cfg['BOT_TOKEN']}/{method}", payload, method=http_method)
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        if status == 401 or status == 404:
            raise ChannelError("Telegram didn't accept the bot token.",
                               "Copy the token again from BotFather (/mybots → your bot → API Token).")
        if status == 403:
            raise ChannelError("The bot is blocked or can't write to this chat.",
                               "Open the chat with your bot in Telegram and press Start (or unblock it).")
        if status == 400 and "chat not found" in data.get("description", "").lower():
            raise ChannelError("Telegram says the chat was not found.",
                               "Send /start to your bot, then run `aipb channel discover telegram`.")
        if not data.get("ok"):
            raise ChannelError(f"Telegram error: {data.get('description') or status}")
        return data["result"]

    def send(self, msg: Message) -> None:
        self._call("sendMessage", {"chat_id": self.cfg["CHAT_ID"], "text": msg.text(self.LIMIT),
                                   "disable_web_page_preview": True})

    # --- approvals (DESIGN.md §18) ---

    def send_with_buttons(self, msg: Message, rows: list) -> dict:
        """rows: [[(label, callback_data), ...], ...]. callback_data is only ever a random token (max 64 bytes)."""
        kb = {"inline_keyboard": [[{"text": lab, "callback_data": data} for lab, data in row] for row in rows]}
        return self._call("sendMessage", {"chat_id": self.cfg["CHAT_ID"], "text": msg.text(self.LIMIT),
                                          "disable_web_page_preview": True, "reply_markup": kb})

    def edit_message(self, message_id, text: str) -> None:
        """Replace the text and remove the buttons."""
        self._call("editMessageText", {"chat_id": self.cfg["CHAT_ID"], "message_id": message_id,
                                       "text": text[:self.LIMIT], "reply_markup": {"inline_keyboard": []}})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def get_updates(self, offset: int = 0, timeout: int = 0) -> list:
        """One short poll. Updates before `offset` are confirmed (Telegram forgets them)."""
        return self._call("getUpdates", {"offset": offset, "timeout": timeout, "limit": 100})

    def discover(self) -> list:
        """Chats that recently wrote to the bot: lets us find CHAT_ID after the user sends /start."""
        seen, out = set(), []
        for u in self._call("getUpdates", http_method="GET"):
            chat = (u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}).get("chat")
            if chat and chat["id"] not in seen:
                seen.add(chat["id"])
                label = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
                out.append({"chat_id": str(chat["id"]), "name": label, "username": chat.get("username", ""),
                            "type": chat.get("type")})
        return out


class Ntfy(Channel):
    id, name, guide = "ntfy", "ntfy (phone push)", "ntfy.md"
    network = ["ntfy.sh:443"]
    questions = [
        {"key": "NTFY_SERVER", "default": "https://ntfy.sh", "prompt": "Keep the default unless you host ntfy yourself."},
        {"key": "NTFY_TOPIC", "required": True, "secret": True,
         "prompt": "A long, hard-to-guess name, like aipb-k7Qm2xV9. Anyone who knows it can read your alerts."},
        {"key": "NTFY_TOKEN", "secret": True, "prompt": "Only if your ntfy server needs a login. Usually empty."},
    ]
    PRIORITY = {"info": 3, "warning": 4, "critical": 5, "resolved": 3}
    TAGS = {"info": ["information_source"], "warning": ["warning"], "critical": ["rotating_light"],
            "resolved": ["white_check_mark"]}

    def max_chars(self) -> int:
        return 3800

    def send(self, msg: Message) -> None:
        payload = {"topic": self.cfg["NTFY_TOPIC"], "title": f"[{msg.host}] {msg.title}",
                   "message": (msg.body or msg.title)[:3800], "priority": self.PRIORITY[msg.severity],
                   "tags": self.TAGS[msg.severity]}
        if msg.link:
            payload["click"] = msg.link
        headers = {"Authorization": f"Bearer {self.cfg['NTFY_TOKEN']}"} if self.cfg.get("NTFY_TOKEN") else {}
        status, body = _http(self.cfg.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/", payload, headers)
        if status in (401, 403):
            raise ChannelError("The ntfy server needs a login or the token is wrong.", "Check NTFY_TOKEN.")
        if status == 429:
            raise ChannelError("ntfy rate limit reached.", "Too many messages; they will go through later.")
        if status >= 300:
            raise ChannelError(f"ntfy error {status}: {body[:200]}")


class Webhook(Channel):
    id, name, guide = "webhook", "Webhook (Discord, Slack, n8n, ...)", "webhook.md"
    questions = [
        {"key": "WEBHOOK_URL", "required": True, "secret": True,
         "prompt": "The webhook address you copied. It contains a key, so it's stored as a secret."},
        {"key": "WEBHOOK_FORMAT", "default": "generic", "choices": ["generic", "discord", "slack"],
         "prompt": "discord or slack for those apps; generic sends JSON for n8n, Zapier, Home Assistant, ..."},
    ]

    def validate(self):
        if not self.cfg.get("WEBHOOK_URL", "").startswith(("https://", "http://")):
            raise ChannelError("WEBHOOK_URL must start with https://")

    def max_chars(self) -> int:
        return {"discord": 2000, "slack": 3900}.get(self.cfg.get("WEBHOOK_FORMAT", "generic"), 10_000)

    def send(self, msg: Message) -> None:
        fmt = self.cfg.get("WEBHOOK_FORMAT", "generic")
        if fmt == "discord":
            payload = {"content": msg.text(2000), "username": "ai-playbooks"}
        elif fmt == "slack":
            payload = {"text": msg.text(3900)}
        else:
            payload = {"source": "ai-playbooks", "host": msg.host, "severity": msg.severity, "title": msg.title,
                       "body": msg.body, "link": msg.link, "text": msg.text(10_000)}
        status, body = _http(self.cfg["WEBHOOK_URL"], payload)
        if status in (401, 403, 404):
            raise ChannelError(f"The webhook address was refused ({status}).",
                               "The webhook may have been deleted; create it again and update WEBHOOK_URL.")
        if status == 429:
            raise ChannelError("Rate limited by the webhook receiver.", "Will go through on the next try.")
        if status >= 300:
            raise ChannelError(f"Webhook error {status}: {body[:200]}")


REGISTRY = {c.id: c for c in (Email, Telegram, Ntfy, Webhook)}


def get(cid: str):
    if cid not in REGISTRY:
        raise AipbError(f"Unknown channel {cid!r}.", f"Available: {', '.join(REGISTRY)}.")
    return REGISTRY[cid]
