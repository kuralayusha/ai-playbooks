# Server watch

Keeps an eye on your server's health, and tells you when something stays wrong, in plain words.

```
🔴 DISK: /var is 96% full
/var is 96% full (3.8 GB free). Warn at 85%, critical at 95%.

Read-only diagnostics (collected by the script):
$ du /var
    9000 MB  /var
    5000 MB  /var/log

AI diagnosis (unverified, text only, nothing was run because of it):
The log folder is the main growth. Suggestion (unverified): check which log keeps growing.

🟢 RESOLVED: DISK: /var is 96% full (after 1 h 35 min)
```

- Every 5 minutes: CPU load (against your cores), available memory, swap, disk space and inodes per disk,
  failed systemd services, services you list, stuck (zombie) processes, and programs killed for lack of memory.
- A problem must last a few checks (default 3, about 15 minutes) before you hear about it, so spikes stay quiet.
  Then: one message, reminders after 30 min, 2 h, 6 h, 24 h, and one message when it is fixed, with how long it lasted.
- You choose how much the assistant may do on its own:
  **0** only tell you; **1** (recommended) also look around read-only and include what it found, plus an optional
  AI explanation; **2** also restart services you named, at most twice per incident.
- The AI only writes text. Nothing it says is ever run. If it is missing or fails, the alert goes out without it.
- Works where it can: without permission to read the kernel log or without systemd, it says so once and keeps
  checking everything else.
- History is off by default (optional one line per check). Uninstall leaves no trace.

**Install:** open Claude Code on your server and say: *"Install the server-watch playbook from
`<release>/playbooks/server-watch` (read its INSTALL.md)."*

**Honest limit:** a server cannot report its own death. Pair it with an outside check (the `uptime` playbook
watching a public address, or an external service) if you need to know when the whole machine is gone.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+. Claude Code only for the AI explanation.
