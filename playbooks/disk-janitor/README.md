# Disk janitor

When a disk gets fuller than you set, it finds what is big, proposes a cleanup, and runs it only after you tap
**Approve** on your phone. Then it tells you how much space came back.

```
🟠 DISK: / is 91% full
/ is 91% full (9.0 GB free). Cleanup starts being proposed at 80%.

What I found (read-only):
  Biggest under /var:  14.2 GB /var/lib/docker, 6.1 GB /var/log
  Journal: Archived and active journals take up 1.4G in the file system.

Cleanup options:
1. Shrink the system journal (journal-vacuum): about 1.2 GB can be freed
   Risk: Deletes the oldest entries of the system log until it is under 200 MB. Deleted history cannot be restored.
   Command: journalctl --vacuum-size=200M
Tap Approve on your phone for the ones you want.

[Approve] [Dismiss]            <- on your phone

🟢 CLEANED: Shrink the system journal
/: 91% -> 82% full, 1.2 GB freed
```

- **Only a fixed list of actions exists:** `journal-vacuum`, `apt-clean`, `docker-prune-dangling` (never volumes),
  `old-logs` (rotated `*.gz`/`*.1` files under `/var/log`), `tmp-old`, `npm-cache`, `pip-cache`. You enable the
  ones you want; the others are never offered. No free-form commands, and the AI never chooses one.
- **You decide, every time.** Nothing is deleted before you approve. The plan is recomputed right before it runs,
  and skipped if the disk has recovered. A request you ignore or dismiss is not repeated for 24 hours.
- **Levels:** 0 plan as text only; 1 also a read-only look at what grew; 2 Approve buttons (default if Telegram is
  set up). Without a phone approval channel you get the plan and the command to run yourself.
- Optional AI explanation of what grew (text only, marked unverified). If it fails, the message goes out without it.
- Keeps no history. Uninstall leaves no trace.

## What you can change

Just ask your assistant, in your own words. For example:

- "Tell me at 70% instead of 80%", or "watch / and /var".
- "Never offer Docker cleanup", or "also allow the npm cache".
- "Keep the journal at 500 MB", "delete logs older than 30 days", "ignore anything under 200 MB".
- "Only send me the text plan, no buttons."
- "Send the messages in Turkish" or "say it shorter" (every message is in a text file you can reword).
- A new kind of cleanup, for example one specific build-cache folder: a small change to the script (custom code);
  it joins the fixed list with its own risk text and still needs your Approve.

Every message goes to every channel you selected. The Approve and Later buttons exist only in Telegram; with other
channels only, you get the plan as text with the command to run yourself.

**Install:** open Claude Code on your server and say: *"Install the disk-janitor playbook from
`<release>/playbooks/disk-janitor` (read its INSTALL.md)."*

Requirements: Linux server, Python 3.9+, AI Playbooks core with `approvals` for the buttons (plain-text plan
otherwise). Some actions need root, or a `sudo` rule for the exact command; it tells you which.
