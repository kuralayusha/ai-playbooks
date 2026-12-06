# AI Playbooks — Design

This document explains how the system works and why. Contributors should read it before opening a PR.

## 1. Scope

- **Target:** a Linux server (always on), with Claude Code installed.
- **Not in scope (for now):** laptops/desktops (sleep, launchd), cloud-scheduled agents, chat-only AI.
- **Tested agent:** Claude Code only. The skill format is the open Agent Skills standard, so other
  agents may work, but we don't claim it.

## 2. Vocabulary

| Term | Meaning |
|---|---|
| **core** | The assistant itself: the `aipb` CLI, the manager skill, channels, guides, knowledge base. |
| **playbook** | One installable ability that does one job. |
| **channel** | A way to reach the user (email, Telegram). Configured once, shared by all playbooks. |
| **journal** | Append-only record of every change made to the system, written *before* the change. |
| **knowledge base** | Per-server notes about problems the assistant met and how it fixed them. |

Rule of thumb for "new playbook or option?": if the **purpose, trigger or data source** changes, it's a
new playbook. If only **where/how it's delivered** or a **parameter** changes, it's an option.
Shared helpers move into core only when a **second** playbook needs them.

## 3. Two modes: user present vs. unattended

**User present** (install, changes, troubleshooting in a Claude Code session):
the agent is solution-oriented. The tested installer (`aipb`) runs the happy path. When something fails,
the agent diagnoses, fixes, retries, and records the fix in the knowledge base. It asks before anything
irreversible (deleting data, changing services the playbook doesn't own) and hands the user only the steps
that truly need a human (consent, 2FA, creating a password).

**Unattended** (cron at 3 a.m.): graded autonomy, chosen by the user, capped by the playbook.

| Level | What the AI may do |
|---|---|
| 0 | Write the notification text. Nothing else. |
| 1 | Run read-only diagnostics from the playbook's allowlist (`df`, `journalctl`, `systemctl status`, `curl`). |
| 2 | Apply remediations from the playbook's allowlist (e.g. restart one named service), max N attempts, always reported. |
| — | Free-form commands: **never** unattended. |

Playbooks that read untrusted input (email, web content) are capped at level 0: that input could contain
instructions (prompt injection), and nobody is watching.

**Alerts never depend on the AI.** If the AI call fails, times out or is over budget, the raw alert is sent.

## 4. The installer does the work, not the prose

All system changes go through one entry point, `aipb`. INSTALL.md files are short: they tell the agent
what to explain, what to ask, and which `aipb` commands to run. Branching (cron vs. systemd, root vs. user,
paths) lives in `aipb`, so the same INSTALL.md works everywhere and the path can be tested in CI without an AI.

```
aipb preflight [--json] [--network host:port,...]   detect environment, verdict
aipb init --scope system|user                        install core (idempotent)
aipb install <playbook-dir> --answers <file>         install a playbook
aipb uninstall <id> --data delete|archive            remove a playbook
aipb uninstall --all --data delete|archive           remove everything
aipb list | status [<id>]                            what's installed, last runs
aipb run <id>                                        what cron calls (lock, timeout, log)
aipb secret set <name>                               hidden input, never seen by the AI
aipb gc                                              retention, size caps, log rotation (daily)
aipb doctor [--verify-clean] [--fix-orphans]         consistency checks
aipb ai-test                                         can the agent run headless from cron?
```

## 5. Environment detection (preflight)

Done by a script, not guessed by the AI. Output: JSON with `blockers`, `warnings`, and facts.

| Check | Outcome |
|---|---|
| OS | Linux → continue. Anything else → blocker. |
| Distro | Debian/Ubuntu/RHEL family → supported. Others → "untested" warning. |
| Privileges | root → system scope (`/opt/ai-playbooks`). Otherwise user scope (`~/.ai-playbooks`). |
| Scheduler | cron (binary + daemon). systemd timers: planned. Neither → blocker. |
| Container | Docker/LXC → warning (cron may not run, data may not persist). |
| Python | ≥ 3.9 or blocker (we suggest the install command; we never install packages). |
| Claude Code | Absolute path of `claude` (cron's PATH is minimal). Missing → AI features off. |
| Network | Optional TCP checks for hosts a playbook needs (SMTP is blocked by some providers). |
| Disk, timezone | Low disk → warning. Timezone recorded for schedules. |
| Existing install | Version, half-finished install detection. |

## 6. Layout on the server

```
/opt/ai-playbooks/           (or ~/.ai-playbooks/)
  .aipb-root                 marker; nothing is ever deleted without it
  registry.json              installed playbooks (machine format; humans use `aipb list`)
  journal/                   core.jsonl, <id>.jsonl
  core/                      code (replaced on update)
  config/core.env            shared settings
  secrets/                   0700; <name>.env files 0600; never logged, never sent to the AI
  knowledge/                 INDEX.md + one file per learned problem
  playbooks/<id>/
    code/                    replaced on update
    config.env, RULES.md     user settings, preserved on update
    state.json               small, fixed size
    data/                    history (only if the user chose it)
    logs/                    rotated, size-capped
```

Outside the root, core creates only: a skill link (`~/.claude/skills/ai-playbooks`), an `aipb` link
(`/usr/local/bin` or `~/.local/bin`), and marked cron lines (`# ai-playbook:<id>`). All journaled.

Only **one** skill is linked into the agent: the core manager. With 1 or 20 playbooks installed, the
agent's always-loaded context is the same ~100 tokens. It opens a playbook's SKILL.md only when needed.

## 7. Journal and uninstall

Before every change, `aipb` appends an `intent` record; after it, a `done` record. Uninstall replays the
journal **in reverse**, including `intent`-only records, so a crash halfway through install still
uninstalls cleanly. Undo handlers tolerate items that are already gone, and refuse to delete anything
outside the root except the exact links and cron lines they recorded.

`aipb` never installs system packages, so uninstall never has to guess whether something else uses them.
Data is never deleted silently: `--data delete|archive` is required when a playbook has data.
CI proves "no trace": snapshot the filesystem and crontab, install, run, uninstall, compare. Diff must be empty.

## 8. Data

| Class | Kept? | Limit |
|---|---|---|
| config | always | small |
| secret | always, 0600, separate dir | never in logs or prompts |
| state | always | fixed size, overwritten |
| log | always | 1 MB per playbook, own rotation |
| history | **user's choice**, default `none` | retention days + size cap from playbook.json |

History is stored as daily JSONL files (`data/YYYY-MM-DD.jsonl`), written atomically, so retention is
"delete old files". Raw sensitive content (email bodies) is never stored by default. Before data is sent to
the AI, secrets and token-like strings are masked, and the user is told during install what goes to the
AI provider. If free disk falls below the threshold, history writing pauses and the user is told once.

## 9. Keeping the AI's context small

- One linked skill (the manager); playbook SKILL.md files are read on demand.
- INSTALL.md is read once at install, never again.
- Size limits enforced in CI: SKILL.md ≤ 150 lines, INSTALL.md ≤ 200 lines.
- At runtime the script pre-filters data and sends one compact prompt. The AI doesn't browse the disk.
- Per-call token limit, daily call cap, timeout. Over the cap → raw notification.
- No ever-growing memory: RULES.md and the knowledge base have caps and get consolidated, not appended.

## 10. Knowledge base (self-improvement)

```
knowledge/INDEX.md               one line per entry: symptom → file
knowledge/<slug>.md              symptom, environment, cause, fix, verified, date, count
```

On an error the agent reads INDEX.md first and reuses a known fix. A new problem it solves becomes an entry.
Max 50 entries; similar entries are merged; unverified entries unused for 6 months are dropped.
Local patches to playbook code live in `local/patches/` with a knowledge entry, and are re-checked on update.
`aipb report` (planned) turns an entry into an anonymized issue text (no hostnames, IPs, emails, tokens)
that the user may choose to post upstream. Fixes seen on many servers move into preflight or the scripts.

## 11. Talking to the user

Every question follows one format: what is being asked, each option with **what happens** and a
**concrete example**, the recommendation and why, and how to change it later. Technical terms get a
one-sentence explanation. The agent speaks the user's language; the repository is English.

## 12. Steps that need a human

First the agent does everything it can, then reduces the human part to the minimum:
device-flow logins (the agent starts `gh auth login`, the user only opens the link and approves),
auto-discovery after the human step (e.g. Telegram `chat_id` after the user sends `/start`).

Guides live in `core/guides/`, one per task, written for someone doing it for the first time:
why it's needed, prerequisites, click-by-click steps with **direct links**, how to tell it worked,
common problems, and a "last verified" date. If the screen looks different, the user can paste a
screenshot and the agent guides from what it sees.

Secrets: the user chooses between pasting into the chat (fast, but it goes into the conversation) or
running `aipb secret set <name>` in a second terminal (recommended; the agent never sees it).

## 13. Scheduling

Cron triggers often (e.g. every 15 minutes); the playbook checks "is it due in the user's timezone, and
hasn't it run today?" against its state. This handles timezones, daylight saving time, and catch-up after
the server was down at the scheduled time. Runs are serialized per playbook with a lock and have a timeout.

A server cannot report its own death. Playbooks that watch the server itself say so plainly and suggest an
optional external heartbeat.

## 14. Distribution and updates

- Users install from a **pinned tag**, never `main`. Each release ships checksums that `aipb` verifies.
- No automatic updates. On update the agent shows the changelog and asks.
- Code is replaced; user config is preserved; config schema changes ship as migrations, after a backup.
- A playbook declares the minimum core version it needs.

## 15. Testing

1. **Unit tests** (every commit): counters, retention, masking, schedule math.
2. **Install tests** (every commit, Docker matrix: Ubuntu 22.04/24.04, Debian 12, Rocky 9):
   snapshot → install with an answers file (no AI) → run against mock services → uninstall → empty diff.
3. **Resilience:** double install, upgrade keeps config, kill mid-install then uninstall, disk full,
   network down, wrong SMTP password, missing AI → raw alert still sent.
4. **Agent tests** (before releases): real Claude Code follows INSTALL.md in a container; end state must
   match the scripted install. This is what the "Tested with Claude Code" badge means.
