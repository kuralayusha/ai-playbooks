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

**Install:** open Claude Code on your server and say: *"Install the self-check playbook from
`<release>/playbooks/self-check` (read its INSTALL.md)."*

**Honest limit:** without the heartbeat, a dead server stays silent.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+, one configured channel.
