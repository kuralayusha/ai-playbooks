# Uptime alerts

Watch your websites and APIs. Get a message when one goes down, a reminder while it stays down, and a
message when it is back, with how long it was down.

```
🔴 DOWN: api.myshop.com/health
What failed: Answered with HTTP 502 (Bad Gateway); expected 200-399.
Since: 2026-12-06 03:10 CET (3 min ago, 3 failed checks in a row)

🟢 RECOVERED: api.myshop.com/health (down 30 min)
```

- Checks every minute from your own server. Alerts after a few failures in a row (default 3), so short
  blips don't wake you up. One message per change, no spam.
- Errors in plain words: "certificate expired", "DNS lookup failed", "nothing is listening on port 443",
  "page loaded but does not contain 'Welcome'".
- Goes to the channels you already use: Telegram, ntfy, email, Discord/Slack/webhooks.
- Optional AI diagnosis: once per outage, a few lines on the likely cause, marked as unverified. Text only;
  it never changes anything, and the alert never waits for it.
- Optional history (off by default): one line per check, for "how often was it down this month?".
- Pause for maintenance; remove without a trace (`aipb uninstall uptime`).

**Install:** open Claude Code on your server and say: *"Install the uptime playbook from
`<release>/playbooks/uptime` (read its INSTALL.md)."*

**Honest limit:** a server cannot report its own death. If the machine running this goes offline, no
alert can come from it. Add an external check that watches this server from the outside if that matters.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+. Claude Code only for the AI diagnosis.
