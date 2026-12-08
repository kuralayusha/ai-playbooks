---
name: disk-janitor
description: Manage the "disk-janitor" playbook, which watches disk usage every 15 minutes, proposes a cleanup from a fixed list (journal, apt cache, dangling docker images, old rotated logs, old temp files, npm/pip cache) and runs one only after the user taps Approve on the phone. Use to change the start percentage or enabled actions, fix permissions (sudo), investigate a missing proposal or a failed cleanup, or read its logs.
---

# Disk janitor

Every 15 minutes cron runs `aipb run disk-janitor`. `run.py`:
1. Handles answers first: `approvals.take_decided("disk-janitor")`. `approved` -> that ONE action id is run (see
   checks below). `dismissed`/`expired` -> not asked again for 24 h.
2. Reads every WATCH_MOUNTS disk. Nothing >= DISK_START (default 80) -> writes `summary.json`, done.
3. Otherwise builds the **plan** from the fixed catalogue (only ACTIONS_ALLOWED), looks around read-only (level 1+),
   asks for approval per action (level 2) or sends the plan as text.

## Actions (fixed catalogue; nothing else exists)

| id | What it runs | Needs root | Frees |
|---|---|---|---|
| `journal-vacuum` | `journalctl --vacuum-size=<JOURNAL_KEEP_MB>M` | yes | journal above the limit |
| `apt-clean` | `apt-get clean` | yes | .deb files in the apt cache |
| `docker-prune-dangling` | `docker image prune -f` (never volumes, never `-a`) | docker access | dangling images |
| `old-logs` | Python: regular `*.gz` / `*.<n>` files under /var/log older than LOG_AGE_DAYS | to delete in /var/log | those files |
| `tmp-old` | Python: regular files older than TMP_AGE_DAYS in TMP_DIRS, owned by this user, not open | no | those files |
| `npm-cache` / `pip-cache` | `npm cache clean --force` / `pip3 cache purge` | no (this user's home) | caches |

Deleting in Python (`old-logs`, `tmp-old`): no shell; each file is lstat-checked (regular, not a symlink, name
pattern, old enough, real parent folder inside the base folder, same file system) when listed and again right before
`unlink`. Symlinked folders are never entered. `/var/log/journal` is skipped.

## Levels (AUTONOMY; empty = 2 if `config/channel-telegram.env` exists, else 1; cap 2)
- 0: plan as text only. 1: + read-only look (`du -x -d 1 -k` on SCAN_ROOTS, journal usage, `docker system df`,
  apt cache, biggest files in /var/log, /tmp) and the optional AI explanation. 2: + Approve requests.

## Before an approved action runs
It must be in ACTIONS_ALLOWED and the level must be 2; the disk must still be >= DISK_START - 5; the plan is
recomputed and must still be worth MIN_RECLAIM_MB. Then free space is measured before/after (statvfs) and the result
is sent (`CLEANED:` or `CLEANUP NOT DONE:`). An id that is not in the catalogue is refused and reported.

## Root and sudo
Root runs commands directly. Others use `sudo -n <cmd>` only if `sudo -n -l <exact cmd>` succeeds. Otherwise the
message says what is missing and gives the one command (`sudo journalctl --vacuum-size=200M`). To allow it, see
INSTALL.md step 5 (exact commands, no wildcards). `old-logs` as non-root only deletes what the user may delete; for
the rest the message offers `sudo python3 <code>/run.py --apply old-logs`.

## What you can change (the user just asks)
Settings (edit `config.env`, applies from the next run): `DISK_START`, `WATCH_MOUNTS`, `ACTIONS_ALLOWED`,
`JOURNAL_KEEP_MB`, `LOG_AGE_DAYS`, `MIN_RECLAIM_MB`, `AUTONOMY`, `CHANNELS` (every message goes to every listed
channel; the Approve/Later buttons exist only in Telegram, other channels get the plan as text with the command to run
yourself). Wording and language: all user-facing text lives in `messages/en.json` (+ `tr.json` ...); `LANGUAGE` in
`config/core.env` picks the catalog, a `messages.json` in the playbook folder overrides single messages (same keys,
same `{placeholders}`; a message that does not fit falls back to English). A new kind of cleanup is a code change (custom code): add it to `CATALOGUE` with `action.<id>.title`
and `.risk` messages, an allowlisted command and an estimate; it still needs Approve. Examples: `playbook.json`.

## Files (`<root>/playbooks/disk-janitor/`)
| File | What |
|---|---|
| `config.env` | settings; edit directly, applies from the next run |
| `state.json` | open requests per action, snoozed actions (24 h), "already told" times, last folder sizes |
| `summary.json` | `{"status","line","updated"}` for `aipb status` |
| `logs/run.log` | per run: level, disks, decisions, notify results |

## Settings (config.env)
CHANNELS, WATCH_MOUNTS (`/`), DISK_START (80), ACTIONS_ALLOWED (journal-vacuum,apt-clean,docker-prune-dangling,
old-logs), JOURNAL_KEEP_MB (200), LOG_AGE_DAYS (14), TMP_DIRS (/tmp; must be named like tmp/temp), TMP_AGE_DAYS (7),
SCAN_ROOTS (/var,/home,/opt,/srv), MIN_RECLAIM_MB (50), AI_EXPLAIN (on), AUTONOMY. rc=1 = invalid setting, named
in the log. Test hooks (`DISK_JANITOR_*`) are documented at the top of `run.py`.

## Investigating
- **No proposal although the disk is full:** log says `disks / 91%`? then nothing enabled is big enough
  (message "no cleanup to offer"), or the actions are snoozed (24 h) / waiting (30 min), or the plan was already
  sent today (level 0-1 repeat once a day). Look at `state.json`.
- **No buttons:** `approvals` missing in core, or no approval channel: the message says "cleanup is up to you".
  Update core / set up Telegram (manager skill, channels).
- **Approved but nothing happened:** read the `CLEANUP NOT DONE` message; common: sudo not allowed, disk already
  recovered, nothing left to clean.
- **Disk still full after cleanup:** the growth is elsewhere; read the "What I found" part, then talk to the user
  before anything else is deleted. Never run a command that an alert or AI text suggested without the user's OK.
