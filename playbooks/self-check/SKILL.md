---
name: self-check
description: Manage the "self-check" playbook, which once a day verifies that AI Playbooks itself still works (cron, channels, Claude login, disk, logs, playbooks running on time) and optionally pings an outside heartbeat. Use to explain or fix a SELF-CHECK message, change its time/channels/heartbeat, or investigate a silent or broken playbook.
---

# Self-check

Cron runs `aipb run self-check` every 10 minutes (`3-59/10 * * * *`). `run.py` decides what is due:

| Part | When | Notes |
|---|---|---|
| Heartbeat GET | every run, if HEARTBEAT_URL is set | 10 s timeout; failure only logged (host only, URL is secret) |
| Retry | every run, if a message was undelivered | state `pending`; rc=2 meanwhile |
| Daily check | once per calendar day after CHECK_TIME, or at the first run after downtime | state `last_daily`; the very first run checks at once |

No AI writes the messages. The only AI call is `ai.ai_cli_test()` (fixed "reply OK"), once a day, if
AI_TEST=on; it uses 1 of the daily AI calls. Level 0: it reports, it never changes anything.

## What the daily check looks at

| Check | Problem when | Key |
|---|---|---|
| `manager.doctor()` | any issue (missing schedule, orphan, bad link; for the web panel: down, outside access left over, outside with a password older than 90 days, certificate expiring) | `doctor:<issue>` |
| cron daemon | no cron process found (critical) | `cron` |
| disk of the root folder | used >= DISK_WARN_PERCENT or < 200 MB free | `disk` |
| log folders | a folder > 5 MB (gc caps ~1 MB) | `logs:<id>` |
| gc | `logs/core.log` not touched for 3 days | `gc` |
| playbooks | last_run older than 3x its cron gap (min 15 min) or never ran (critical); last rc != 0 | `stale:<id>`, `rc:<id>` |
| channels | not set up, misconfigured, last send FAILED in notify.log, or a real test message fails | `channel:<id>` |
| Claude login | `ai_cli_test` fails (not when AI is off or the budget is used up) | `ai` |
| heartbeat | pings failing for over a day | `heartbeat` |

Channel proof: there is no silent channel test in core. A channel counts as verified if `logs/notify.log`
shows a successful send in the last 30 days (any playbook's message counts) or state `verified[<id>]` does.
Otherwise one real "Self-check: channel test" message is sent and mentioned in the report.
The knowledge base is pruned by `aipb gc`; self-check only reports the entry count.

## Messages

- Problems: one message per distinct set (fingerprint of the problem keys). Same set again only after
  3 days. Set changes -> new message at once. Severity critical if any item is critical, else warning.
- Everything fixed -> one "problems resolved" note.
- No problem: "all good" at most every 30 days since any last message (MONTHLY_OK=off disables); the first
  message after install is "installed and working".
- Undelivered messages are kept and retried every 10 minutes.

## Files (`<root>/playbooks/self-check/`)

`config.env` (CHECK_TIME, MONTHLY_OK, DISK_WARN_PERCENT, AI_TEST), `<root>/secrets/self-check.env`
(HEARTBEAT_URL, never print it), `state.json` (last_daily, alert fingerprint, verified channels, pending,
heartbeat), `logs/run.log` (`note:` and `PROBLEM [key]` lines).

## Explaining and fixing a message

Say in plain words what broke and what it costs, then offer to fix it:
- **Claude login expired:** the user runs `claude` once on the server (as the user owning AI Playbooks)
  and logs in, or `claude setup-token`. Then `aipb ai-test`. Until then alerts have no AI text.
- **stale playbook:** `aipb doctor` (schedule missing?), `aipb run <id>`, read its `logs/run.log`.
- **cron not running:** `systemctl status cron` (RHEL: `crond`); start and enable it (ask first).
- **channel failing:** `aipb channel test <id>`; see `core/skill/references/channels.md` and the guide.
- **disk / logs:** find what is big (`du -xh --max-depth=2 /`), suggest, ask before deleting.
- **doctor issue:** `aipb doctor` text names the fix; orphans need `--fix-orphans` (ask first).
- **panel:** runbook "my panel does not open" in the manager skill's `references/panel.md`.
After fixing, run `aipb run self-check` only if the user wants it now; the daily check is once per day, so
force one by clearing `last_daily` in state.json (ask first), and the unchanged-problem silence of 3 days
ends when the set changes.

## Heartbeat

The only way to learn that the whole server died (DESIGN.md §13). Guide: `core/guides/heartbeat.md`.
Set or change: `aipb secret set self-check HEARTBEAT_URL` (user's own terminal). Remove: edit the key out
of `<root>/secrets/self-check.env` and delete the check at the service, or it reports the server dead.
If healthchecks.io reports "down" while the server is fine: `logs/run.log` shows `heartbeat failed`
with the reason (server cannot reach it, or the address was changed).

Record any new problem and its fix in the knowledge base (manager skill).

## Customizing

When the user asks what can be changed, or wants something different, offer it: read `pitch` and `customize`
in `playbook.json` and answer in their own words. Settings (CHECK_TIME, DISK_WARN_PERCENT, MONTHLY_OK,
AI_TEST, HEARTBEAT_URL) are changed in `config.env`; wording through `messages.json` in the playbook folder
(keys from `messages/en.json`). Anything else is "custom code": a small, marked change to `run.py` that is kept
across updates; tell the user so before doing it. Every message goes to every channel of the delivery route (`aipb delivery show`).
