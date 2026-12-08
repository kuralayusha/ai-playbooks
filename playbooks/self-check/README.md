# Self-check

The watcher of the watchers. Once a day it checks that AI Playbooks itself still works, and tells you
only when it does not.

```
🔴 SELF-CHECK: 2 problems with your assistant
1. Claude Code can no longer answer by itself (the login has probably expired).
   What to do: run `claude` once on the server to log in again, then `aipb ai-test`.
2. uptime last ran 3 h ago, but it should run at least every 1 min. It is silently broken.

ℹ️ SELF-CHECK: all good      (once a month, so silence is never ambiguous)
```

- Checks: cron running, `aipb doctor`, every notification channel, Claude login, disk, log sizes, and that
  each playbook ran on time (a playbook that stopped without an error is the worst kind of failure).
- Quiet by design: one message per distinct set of problems, not repeated for 3 days, one note when fixed.
- No AI writes the messages. One fixed "reply OK" call a day proves the Claude login works.
- Changes nothing on your server; it only reports (autonomy 0).
- Optional heartbeat: pings an outside service every 10 minutes (free healthchecks.io works), so you hear
  when the **whole server** dies, the one thing nothing on the server can report. Guide: `core/guides/heartbeat.md`.

## What you can change

Just tell your assistant, in your own words. Examples:

- "Run the daily check at 8 in the morning instead."
- "Warn me when the disk is 80% full instead of 90%."
- "Send problems to Telegram and email." (every message goes to every channel you select)
- "Stop the monthly all-good note." / "Add an outside heartbeat, so I hear when the whole server dies."
- "Use my own wording in the messages." (kept across updates)

Anything that needs new behaviour is a small change to the script ("custom code"); it is marked as
customized and kept across updates.

Why it matters: part of the recommended starter set. It notices when the Claude login expires or a channel
stops working, and its optional outside heartbeat tells you when the whole server died.

**Install:** open Claude Code on your server and say: *"Install the self-check playbook from
`<release>/playbooks/self-check` (read its INSTALL.md)."*

**Honest limit:** without the heartbeat, a dead server stays silent.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+, one configured channel.
