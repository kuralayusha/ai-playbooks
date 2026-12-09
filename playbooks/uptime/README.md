# Uptime alerts

Watch your websites and APIs. Get a message when one goes down, a reminder while it stays down, and a
message when it is back, with how long it was down.

```
🔴 api.myshop.com/health is down
What failed: Answered with HTTP 502 (Bad Gateway); expected 200-399.
Since: 2026-12-06 03:10 CET (3 min ago, 3 failed checks in a row)

🟢 RESOLVED: api.myshop.com/health is down (after 30 min)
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

## What you can change

Just tell your assistant, in your own words, for example:

- "Alert me after 5 failed checks instead of 3."
- "Add shop.example.com/health, and stop watching the old blog."
- "Treat the answer 401 as working for my API", or "the page must contain the word Welcome".
- "Pause all checks until Monday 08:00."
- "Check every 5 minutes instead of every minute." (a small change to the script, marked as customized and
  kept across updates)

**Install:** open Claude Code on your server and say:

```
Install the uptime playbook from https://github.com/kuralayusha/ai-playbooks
```

**Honest limit:** a server cannot report its own death. If the machine running this goes offline, no
alert can come from it. Add an external check that watches this server from the outside if that matters.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+. Claude Code only for the AI diagnosis.
