# AI Playbooks — Design

This document explains how the system works and why. Contributors should read it before opening a PR.

## 1. Scope

- **Target:** a Linux server (always on), with Claude Code installed.
- **Also works, with warnings:** macOS (experimental), Windows through WSL. See §5.
- **Not in scope (for now):** cloud-scheduled agents, chat-only AI.
- **Tested agent:** Claude Code only. The skill format is the open Agent Skills standard, so other
  agents may work, but we don't claim it.

## 2. Vocabulary

| Term | Meaning |
|---|---|
| **core** | The assistant itself: the `aipb` CLI, the manager skill, channels, guides, knowledge base. |
| **skill** | A portable capability (input → output) with no server needed: works in a chat, in Claude Code, or inside a playbook. See §16. |
| **playbook** | One installable automation that does one job on a server; it may use skills. |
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
aipb kb add|find|prune|report ...                    knowledge base (§10)
aipb update <playbook-dir> [--allow-downgrade]       update a playbook, keep settings (§14)
aipb update-core <core-dir> [--allow-downgrade]      update core (§14)
aipb export [--out F] [--playbook ID] [--json]       anonymized support bundle for a GitHub issue (§21)
aipb poll                                            fetch Telegram button presses once (§18; cron runs it)
aipb name [show|set <Name>|clear]                    the assistant's name (§20)
aipb catalog [--json]                                playbooks: installed or not, with examples (§20)
```

## 5. Environment detection (preflight)

Done by a script, not guessed by the AI. Output: JSON with `findings` and `facts`.

**Every finding comes with a remedy ladder, not just a verdict:**

| Field | Meaning |
|---|---|
| `auto` | what `aipb` already did, or does by itself |
| `agent` | what the AI should try (asking first if it changes the system) |
| `human` | the smallest step only a person can do, with a guide |
| `without` | what the user loses if it stays unsolved — we degrade, we don't just stop |

Only a problem with no path forward even with help is a `blocker`. Everything else is a `warning` the
agent works through.

| Check | Outcome |
|---|---|
| OS | Linux → supported. macOS → experimental (core tests run on macOS in CI; warn about sleep). WSL → works, warn that it stops with Windows. Native Windows → blocker, with the WSL guide as the way forward. Others → untested warning. |
| Distro | Debian/Ubuntu/RHEL family → tested in CI. Others → "untested" warning. |
| Privileges | root → system scope (`/opt/ai-playbooks`). Otherwise user scope (`~/.ai-playbooks`). |
| Scheduler | cron installed + running. Not running → agent starts it. Missing → agent installs it (with consent). systemd timers / launchd: later, if needed. |
| Container | Docker/LXC → warning (check cron and volumes). |
| Python | ≥ 3.9, else agent offers to install a newer one. |
| Claude Code | Searched in: config, PATH, known install folders (npm, nvm, bun, volta, Homebrew), **the agent's own process tree** (the installer is usually run by Claude Code itself), the user's login shell. Still missing → agent asks / offers install; meanwhile alerts go out as plain text. |
| Network | Optional TCP checks for hosts a playbook needs (some providers block SMTP). |
| Disk, timezone | Low disk → warning, history pauses. Timezone recorded for schedules. |
| Existing install | Version, half-finished install detection (`aipb init` finishes it). |

Why Linux first: the core relies on cron, POSIX permissions and file locks. macOS has all of these, so it
mostly works; what it lacks is being always on. Native Windows has none of them, so instead of porting we
point to WSL, which is a real Linux.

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
Files outside the playbook's folder are declared in `playbook.json`: `"root_data"` (the playbook's own, e.g.
reminders: `state/reminders.json`) and `"root_data_shared"` (used by several playbooks, e.g. the mail playbooks'
`config/mailrules.json`). A shared file is never touched while another installed playbook still declares it; the
last one that does is asked like for any data (`--data delete|archive`; empty files do not count).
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

**Exception for the panel (§26.5).** Core's **event store** (notification titles, run history, masked log lines, AI call
metadata) is `on` by default once the user has accepted the single setup question ("everything, 30 days in detail, then
summaries; recommended"), because a panel with no history cannot answer "what happened last night". The rule above is
unchanged for **playbook** history: `data.history_default` stays `none` in every manifest. Why this is acceptable: the
store is masked at write time, capped by age and size (default 30 days detail, 24 months of rollups, 200 MB), kept 0600 in the
root and removed by uninstall; message bodies of mail-sourced playbooks are off by default and attachments are never stored.

## 9. Keeping the AI's context small

- One linked skill (the manager); playbook SKILL.md files are read on demand.
- INSTALL.md is read once at install, never again.
- Size limits enforced in CI: SKILL.md ≤ 150 lines, INSTALL.md ≤ 200 lines.
- At runtime the script pre-filters data and sends one compact prompt. The AI doesn't browse the disk.
- Runtime calls go through `aipb.ai.ask()` (`ai.py`), which never raises; on any problem it returns
  `ok=False` with a reason and the playbook sends the raw alert. Per call it:
  - skips the call if `AI_ENABLED=0` in `config/core.env`;
  - masks every value from `secrets/*.env` (4+ chars) and token-like strings (keys, `password=`, bearer
    tokens, URL passwords, long hex/base64), then cuts the prompt to 12,000 chars (head + tail kept);
  - counts against a daily cap (`AI_DAILY_CALLS`, default 200 or the word `unlimited`, in `state/ai-budget.json`, locked; the install explains it and the user picks);
  - runs `claude -p` with no tools (`--tools "" --strict-mcp-config --permission-mode dontAsk
    --max-turns 1`), stdin closed, a 90 s timeout that kills the whole process group;
  - logs one line to `logs/ai.log` (source, ok, duration, sizes, reason), never the prompt or answer.
- `ai.prompt_template()` fences the data as untrusted, asks for ≤ ~12 plain-text lines, and makes the model
  label actions "Suggestion (unverified)" and never claim it ran anything.
- No ever-growing memory: RULES.md and the knowledge base have caps and get consolidated, not appended.

## 10. Knowledge base (self-improvement)

```
knowledge/INDEX.md               one line per entry: - <symptom> → <slug>.md (count N), most seen first
knowledge/<slug>.md              header: symptom, environment, cause, fix, verified, first_seen, last_seen, count
```

Code: `core/lib/aipb/kb.py`. On an error the agent runs `aipb kb find "<error text>"` (symptom words
overlapping the error, verified and often-seen entries ranked higher) and reuses a known fix. A new problem it
solves becomes an entry with `aipb kb add <slug> ...`; the same slug again increments `count` and `last_seen`.
The agent reuses a similar entry's slug instead of adding a near-duplicate. `aipb gc` prunes: unverified
entries not seen for 180 days are dropped, then at most 50 are kept (count weighted by recency).
Local patches to playbook code live in `local/patches/` with a knowledge entry, and are re-checked on update.
`aipb kb report <slug>` prints an anonymized issue text: IPs, host names, emails, home paths, secret values
from `secrets/` and token-like strings are replaced; core version, OS and Python version are added. aipb never
posts it; the user decides. Fixes seen on many servers move into preflight or the scripts.

## 11. Talking to the user

Setup is a wizard, not a chat. Questions go through the agent's question tool (tabs with short headers for the
questions of one step); numbered text is only the fallback for agents without one. Each option says **what
happens** with a **concrete example**, the recommendation comes first, and everything can be changed later.
Instructions written for the agent are never read out to the user. The agent speaks the user's language; the
repository is English.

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

## 12b. Channels

Built-in: **email** (SMTP), **telegram**, **ntfy**, **webhook** (formats: generic JSON, discord, slack).
Every channel takes the same message (title, body, severity `info|warning|critical|resolved`, link) and
handles its own limits (Telegram 4096, Discord 2000 chars), priorities and formatting.
Sending to several channels never stops at the first failure; failures are logged without secrets.
Telegram's chat id is discovered automatically after the user presses Start in their bot.
Candidates later: Pushover, Matrix; WhatsApp/SMS/Signal are hard (business verification or paid APIs).

## 13. Scheduling

Cron triggers often (e.g. every 15 minutes); the playbook checks "is it due in the user's timezone, and
hasn't it run today?" against its state. This handles timezones, daylight saving time, and catch-up after
the server was down at the scheduled time. Runs are serialized per playbook with a lock and have a timeout.

**Conditional schedule.** A playbook whose schedule exists only for one setting declares it in `playbook.json`
instead of shipping a second manifest:
`"schedule_if": {"SEND": "on", "schedule": {"cron": "* * * * *"}}`. Every key except `schedule` is a
`KEY: value` condition on a non-secret question key (all must hold; compared as trimmed, case-insensitive text; an
unset key counts as empty). `schedule_if` and a plain `schedule` are mutually exclusive. The condition is evaluated
against the playbook's settings (`config.env`) at install, again on `aipb update` (after migrations, against the
crontab as it really is), and by `manager.reconfigure(pid, {"KEY": "value"})`, the supported way to change a
setting later (library call; no CLI command yet): the playbook's cron line is added through the journal or removed
(and forgotten by the journal) to match. `aipb doctor` checks the effective schedule. Uninstall removes whatever
exists, so the snapshot diff stays empty in both states. An older core ignores the field, so a playbook using it
must set `core_min` to the first core that has it.

A server cannot report its own death. Playbooks that watch the server itself say so plainly and suggest an
optional external heartbeat.

## 14. Distribution and updates

- Users install from a **pinned tag**, never `main`. Each release ships checksums that `aipb` verifies.
- No automatic updates. On update the agent shows the changelog and asks.
- Code is replaced; user config is preserved; config schema changes ship as migrations, after a backup.
  `aipb update <dir>` (`core/lib/aipb/update.py`): copies `config.env`, `RULES.md`, `state.json` to
  `playbooks/<id>/backup-<old>/`, swaps `code/` (copy next to it, then two renames), applies the new
  playbook.json's `"migrations": [{"from": "0.1.0", "rename": {"OLD": "NEW"}, "set_defaults": {...},
  "remove": [...]}]` whose `from` is ≥ the installed and < the new version (listed order; inside one:
  rename, set_defaults for missing keys only, remove), re-registers the schedule through the journal if the
  cron spec changed (so uninstall still removes it), and writes the registry last. Any failure restores
  code, settings and schedule. Downgrades are refused unless `--allow-downgrade`; they run no migrations.
- `aipb update-core <dir>` replaces `<root>/core` only, refuses downgrades, and refuses a core older than an
  installed playbook's `core_min`.
- A playbook declares the minimum core version it needs.

## 15. Testing

1. **Unit tests** (every commit): counters, retention, masking, schedule math.
2. **Install tests** (every commit, Docker matrix: Ubuntu 22.04/24.04, Debian 12, Rocky 9):
   snapshot → install with an answers file (no AI) → run against mock services → uninstall → empty diff.
3. **Resilience:** double install, upgrade keeps config, kill mid-install then uninstall, disk full,
   network down, wrong SMTP password, missing AI → raw alert still sent.
4. **Agent tests** (before releases): real Claude Code follows INSTALL.md in a container; end state must
   match the scripted install. This is what the "Tested with Claude Code" badge means.

## 16. Skills vs. playbooks (planned, after the first playbook)

A **skill** is a capability: "score this CV against this job ad". It takes input and returns output.
No schedule, no channel, no state, no `aipb`. A **playbook** is an automation: "for every new job ad,
tailor the CV, score it, save a PDF, notify me". It needs a server.

```
skills/<name>/        portable: SKILL.md (+ optional scripts with a plain-text fallback)
playbooks/<name>/     automation: playbook.json lists the skills it uses ("skills": ["cv-score"])
```

A playbook **uses** a skill, it doesn't copy it: the logic lives in one place, and the person in a chat
and the server automation run the same file. `aipb install` copies the listed skills with the playbook.

Three ways to use a skill (each skill page on the website offers them):

1. **Use once:** paste the link (or the copied text) into any AI chat; it lasts for that conversation.
2. **Add to Claude:** download the skill as a .zip and upload it in Claude's settings (guide with clicks);
   from then on it triggers by itself in any chat.
3. **Automate on a server:** install the playbook that uses it (only shown if one exists).

Rules for skills:
- No server assumptions: no `aipb`, no fixed paths; ask the user for missing inputs; fixed output format.
- Scripts are optional; there is always a plain-text path (e.g. scoring), because chats may not run code.
- Consistent results: scoring skills define an explicit rubric (criteria, weights, what earns points)
  and justify each score against it. Tested by running the same input several times through the API
  and checking the spread.
- "Tested in claude.ai on <date>" label, with a short manual checklist per skill.
- Scope guard: a skill is added only if it comes from a playbook or is a building block for one.
  This repository is not a prompt collection.

## 17. Incident lifecycle (`incidents.py`)

Watching playbooks (server-watch, later backup-guard) share one way to talk about a problem that lasts:
**one message when it opens, reminders at growing intervals, one message when it is over, with how long it
lasted.** The playbook decides *when something is wrong* (its own "N checks in a row"); core decides *what to
say and when*.

```python
act = incidents.update("disk:/", ok, title="Disk / is 96% full", detail=text_or_callable,
                       severity="critical", channels=["telegram"], source="server-watch")
```

- Reminders: 30 min, then 2 h, 6 h, 24 h after the previous message; the last interval repeats. Never sooner
  (`remind_after_minutes`, empty = none). A higher severity while open sends one "WORSE" message.
- Delivery retry: an open or resolved message stays pending until at least one channel accepts it and is retried
  on every call (same idea as uptime's `alert_pending`). A problem that clears before anyone was told is dropped
  without a "resolved". Reminders count from the moment the open message was really delivered.
- State: `incidents.json` next to the playbook's `state.json` (so it lives in the playbook folder and uninstall
  removes it), or an explicit `state_file=`; atomic writes, 0600, no write when nothing changed, entries removed
  when resolved.
- `detail` may be a function called only when a message is actually sent (slow extras such as an AI diagnosis
  are not computed for nothing). The function receives `open | reminder | escalated | resolved`.
  What it returned for the open / reminder / escalated message is stored (masked, flattened, max 500 chars) as
  the record's `detail`, so an AI diagnosis survives in the record. A plain string `detail` is stored the same way.
- History: when an announced incident resolves, core appends one compact record (`key`, `playbook`, `title`,
  `severity`, `opened_at`, `resolved_at`, `detail` masked, max 300 chars) to `<root>/state/incident-history.jsonl`
  (next to the incident file when `state_file=` is given; `history_file=` overrides). 0600, locked + atomic,
  pruned on every write to `INCIDENT_HISTORY_WEEKS` (core.env, default 12, 1-260) and to 5000 lines / 1 MB (oldest
  first). Incidents that cleared before anyone was told are not recorded. Read it with
  `incidents.history(since=None, playbook=None, key=None)` (oldest first; `since` filters on `resolved_at`; never
  raises). `held` counts as delivered for the open/resolved messages (see §19), so quiet hours do not cause re-holds.
- `update()` never raises: problems come back as `Action(kind="error")`. `uptime` keeps its own logic for now.

## 18. Approve from the phone (`approvals.py`)

A playbook may ask "Vacuum the journal?" and act only after a tap on the user's phone. This is the one
inbound path from a chat to the server, so it is deliberately narrow. Each rule below has a test in
`tests/test_approvals.py`.

```python
rid = approvals.request("disk-janitor", "journal-vacuum", "Vacuum the journal?", "Frees ~1.2 GB.")  # "" if no Telegram
for d in approvals.take_decided("disk-janitor"):   # each decided request once: {"id","action_id","decision","decided_at"}
    ...                                            # decision: approved | dismissed | expired
approvals.poll()                                   # what `aipb poll` runs
```

1. **A button never carries a command.** The playbook registers an *action id* (a short string such as
   `journal-vacuum`, from its own allowlist) in a pending request on the server. The button's callback data is
   only `<random token>.<a|d>` (approve / later); the action id never leaves the server. What an action id *does* is
   decided by the playbook's own code, never by anything received from Telegram.
2. **Requests are bound, expiring and single-use.** A request is tied to one playbook and one action id, expires
   after `ttl_minutes` (default 30, max 24 h) and decides once. Expired, used, unknown or malformed tokens change
   nothing; they are logged (no message text, no token) and the callback gets the toast "Expired or already used".
   Expired requests are reported to the playbook as `expired`, so it can say so.
3. **Only the owner's chat is heard.** A callback counts only if `callback_query.from.id` **and**
   `callback_query.message.chat.id` equal the telegram channel's `CHAT_ID` (and the message is the one we sent).
   Anything else is ignored and gets no reply. **Free-text messages are ignored entirely**: not parsed, not
   answered (the log only notes that an update was not a button press).
4. **Polling only.** `getUpdates` with a stored `offset` and `timeout=0`; no open port, no webhook. Confirmed
   updates are never processed twice. `aipb poll` is serialized with a non-blocking lock.
5. **State** is `<root>/state/approvals.json`, mode 0600, written atomically, under a lock. Decided and expired
   entries are pruned after 7 days; the file holds at most 500 entries (`request()` returns `""` beyond that).
   It holds titles and ids, never secrets. Uninstalling a playbook removes its entries (and the file when empty).
6. **The poll schedule exists only when needed.** A playbook declares `"approvals": true` in `playbook.json`, or
   `"approvals_if": {"SEND": "on"}` (same `KEY: value` conditions as `schedule_if`, §13) when it needs approvals
   only while a setting holds; the condition is re-evaluated on install, update and `manager.reconfigure`.
   Installing the first one adds the core schedule `core-poll` (`* * * * *`, `aipb poll`) through the core journal;
   uninstalling the last removes it and its journal step, so the snapshot diff after uninstall stays empty.
7. **Degrades silently.** No Telegram configured or reachable → `request()` returns `""`, never raises; the
   playbook falls back to a plain notification. After a decision the original message is edited ("Approved at
   14:05", "Dismissed", "Expired") and its buttons removed.

## 19. Quiet hours and shared status (`quiet.py`, `summary.py`)

**Quiet hours (C3).** `aipb quiet set 22:00 08:00 | off | show`; stored as `QUIET_START` / `QUIET_END` in
`config/core.env`, judged on the wall clock of `TIMEZONE` (zoneinfo, so DST is followed; server local time if the
zone is empty or unknown). Windows may cross midnight; empty or equal start/end = off, which is the default.

- During quiet hours `notify.send` delivers only `critical` immediately. `info|warning|resolved` are appended
  to `state/held.jsonl` (0600, at most 500 entries / 256 KB, bodies cut to 600 chars; the oldest are dropped and
  counted) and every channel answers `"held"`. `quiet_ok=True` (CLI `aipb notify --quiet-ok`) delivers anyway.
  Callers have already built the text, so held messages carry no more than what would have been sent.
- **Return contract.** `send()` returns `{channel: "ok" | error text | "held"}`. `notify.delivered(result)` is
  True when any channel said `ok` or the message was `held` (accepted: it arrives after quiet hours);
  `notify.is_held(result)` is True when it was held. A playbook that retries on failure MUST use `delivered()`:
  retrying a held message only holds it again on every run. Use `== "ok"` only where the text must have reached
  a person now (e.g. a channel test). A `critical` message and `quiet_ok=True` are never held.
- When quiet hours end, `notify.flush_held(now=None)` sends ONE digest (grouped by source, count, time, severity,
  title, first line of body). Held messages are removed only after a channel accepted it. Triggers: the core job
  `core-flush` (every 10 minutes, `aipb notify-flush`, installed by `init` and journaled like `core-gc`;
  `aipb quiet set` adds it on older installs) and the first `notify.send` after the window ended.
- Tests may set `AIPB_NOW` (epoch seconds); it is honored only when `AIPB_TEST` is set.

**Shared status (C4).** A playbook may write `<playbook dir>/summary.json`:
`{"status": "ok|warn|problem|unknown", "line": "<one line, max 120 chars>", "updated": "<ISO time>"}`, normally
with `summary.write(status, line)` (reads `AIPB_PLAYBOOK_DIR`, atomic). `aipb status [id] [--json]` adds
`summary` to each row (`status`, `line`, `updated`, `stale`; `null` when absent); `stale` is true when `updated` is
older than 3 days or unreadable. Text output shows `[status] line`. The file lives in the playbook folder, so
uninstall removes it.

## 20. Install entry, name, welcome, catalog (`naming.py`, `catalog.py`)

**Install entry.** A user says "Install https://github.com/kuralayusha/ai-playbooks" (optionally "the
`<name>` playbook"). Root `INSTALL.md` (agent-facing) resolves the latest release tag, then hands over to
`core/INSTALL.md`. The pinned `Follow <raw url>/INSTALL.md` form still works.

**Name first.** Before anything is done on the server the assistant asks for a name (default offer: Aipb),
then says the welcome from `core/guides/welcome.md` in the user's language (who made it, open source, "AI
can make mistakes", how to remove everything, how to get help and updates). `aipb name set <Name>` stores
`ASSISTANT_NAME` in `config/core.env` (1-30 chars: letters of any language, digits, spaces, hyphens) and
appends a sentence to the `description` of the *installed* skill (`<root>/core/skill/SKILL.md`), so Claude
Code loads the skill whenever the user says the name, in any session. The repository copy stays generic.
The change is a journal step (`skill_name`); `name clear` restores the generic text; `update-core` calls
`naming.reapply`, so a core update keeps the name. Uninstall removes both files with their folders.

**Catalog.** `aipb catalog [--json]` lists playbooks with installed/not (and version), a summary, and the
optional manifest fields `pitch` (plain "what it really is", at most 400 chars) and `customize` (at most 8
examples of at most 160 chars). An installed core has no `playbooks/` folder, so releases ship
`core/catalog.json`, generated by `scripts/build_catalog.py`; a test fails when it is stale. When core runs
from a repository or release folder, the live manifests are read instead. After changing any
`playbook.json`, run `python3 scripts/build_catalog.py`.

## 21. Customization flags and the support export (`custom.py`, `support.py`)

It is the user's server: editing a playbook's files, or even its code, is allowed and never an error. Core only
makes it visible, so a bug report can say what differs from the release.

- **What shipped.** Install and update write `playbooks/<id>/shipped.json` (inside the journaled playbook folder,
  so uninstall removes it): sha256 of every file copied from the release, the defaults of every question
  (`HISTORY` included, secrets excluded), the names of secret questions, and a compressed copy of each small text
  file (for diffs and merges). Installs from before this have no record: they are reported as "not tracked".
- **State, computed on demand** (`custom.state`): `files_modified`, `files_removed`, `files_added` (in `code/` and
  unexpected files beside it; `state`, `logs`, `data`, `config.env`, `summary.json`, `incidents.json`,
  `state.json`, `RULES.md` are expected to change), `translations` (`messages/<lang>.json` that did not ship),
  `custom_wording` (`messages.json`), `pending_merge`, `config_changed` (keys whose value differs from a question
  default; keys of questions with no default are required answers, not tuning). Values are shown only for keys
  that are not secret, not address-like (names such as `*_MAIL`, `*_URL`, `*_HOST`, `*_TOKEN`) and unchanged by
  `kb.redact`. `custom` = any file modified, removed or added ("customized"); config-only differences are
  `tuned`. Shown as a tag in `aipb list|status`, as `custom`, `tuned` and `customization` in `--json`, and as an
  `info:` line (never an issue, exit code unchanged) in `aipb doctor`.
- **Update never overwrites an edit.** A shipped file the user changed keeps the user's version; if the release
  changed it too, the release version is saved as `<file>.new` and the update notes say, in plain words, which
  files need a manual merge (the assistant does it, using `shipped.json`'s copy as the base). `playbook.json`
  always takes the release's version (it drives schedule and settings); the user's is saved as `.mine`. Files
  the user added are carried over. A legacy install (no record) gets its old code copied to `backup-<old>/code`.
- **`aipb export`** writes one Markdown (or `--json`) bundle to stdout or `--out FILE` (0600): versions, OS,
  scope, whether `claude` is found and a login file exists, each playbook's customization (hashes, a diff capped
  at 200 lines per edited shipped file, setting names), channel types only, tagged cron lines with paths
  shortened, doctor output, the last 30 lines of each `run.log`, and `kb report` for the 5 latest entries.
  Pipeline: collect, `kb.redact` (with every value in `secrets/` and `config/channel-*.env` and the value of
  address- or secret-like settings), then `ai.mask` over the whole bundle. Our own sha256 digests are set aside
  for that last pass, so any other long hex string is still masked. The first line says it was made locally,
  nothing was sent, and to read it before pasting. aipb never posts it.

## 22. Language and look of notifications (`style.py`, `core/messages/`)

Scripts have no AI at run time, so texts must already exist in the user's language. `LANGUAGE` in
`config/core.env` (`auto` = English; `aipb language show|set <code>|auto`, code checked by the `i18n.language`
pattern) selects it. The core's own texts (incident lifecycle, quiet-hours digest, approval buttons and results,
test message, quiet-hours and legend wording, duration units) live in `core/messages/en.json` plus shipped
`tr`, `de`, `es`; `style.messages(L)` loads them with `i18n.load(<core dir>)`, which is `<root>/core` once
installed. English output is the catalog text itself, so it stays identical. Missing keys or broken translations
fall back to English (`i18n.py`). Playbooks keep their own catalogs in `<playbook>/code/messages/`; the assistant
translates them at install time (`core/skill/references/language-and-style.md`). `aipb i18n check [id|--all]`
prints plain-language problems (exit 1 if any); `aipb doctor` adds a non-blocking note with the number of
untranslated messages.

Severity symbols come from `style.icon()`: `ICONS=default|plain|off` plus `ICON_INFO|WARNING|CRITICAL|RESOLVED`
overrides in `core.env` (a non-empty override wins in every style; `plain` = translated tags such as `[WARNING]`).
Chat text and email subjects use the same function. `aipb icons show|set|style|reset` edits them,
`aipb legend` prints one plain line per severity from the CURRENT settings, in the user's language, and
`aipb channel test` points the assistant to it so the user learns the symbols at welcome time.

## 23. Mailbox (`mailbox.py`, `mailrules.py`)

Shared foundation for the email playbooks (inbox-digest, follow-up, reply-drafts, bills-deadlines). Code against
this section; you should not need the source. Tests: `tests/test_mailbox.py`.

**Rules that hold for every mail playbook**
1. **Read-only IMAP.** Folders are opened with EXAMINE and bodies fetched with BODY.PEEK, so nothing becomes read.
   The connection wrapper has no STORE/COPY/EXPUNGE/DELETE; the only write is APPEND of a new draft to Drafts.
2. **Mail is data, never instructions.** No API function takes mail text and acts on it. The classifier takes
   headers and relationships only. Mail text goes into an AI prompt only through `wrap_untrusted()` (and such a
   playbook has `autonomy_max` 0).
3. **Sending is a separate, gated capability, off by default** (see below).
4. Secrets only via `aipb secret`; the log (`logs/mailbox.log`) holds counts and outcomes, never bodies, subjects or addresses.

**Account config** (like channels): `config/mailbox-<account>.env` (non-secret) and `secrets/mailbox-<account>.env`
(0600, `MAIL_PASSWORD` = app password, set with `aipb secret set mailbox-<account> MAIL_PASSWORD`). Default account
`default`. Keys: `MAIL_USER`, `MAIL_FROM`, `IMAP_HOST/PORT` (imap.gmail.com/993), `SMTP_HOST/PORT/SECURITY`
(smtp.gmail.com/465/ssl), `INBOX_FOLDER`, `SENT_FOLDER`, `DRAFTS_FOLDER` (auto-detected by `\Sent`/`\Drafts`),
`SEND_ENABLED` (false), `SEND_DAILY_LIMIT` (10, hard max 50), `ATTACH_DIR` (empty = no attachments), `ATTACH_MAX_MB`
(10, max 20), `APPROVAL_MINUTES` (60). Guide: `core/guides/gmail-imap.md`. **Declare in playbook.json `network`**:
`imap.gmail.com:993` (+ `smtp.gmail.com:465`, or `:587` for starttls, if sending); `mailbox.network(cfg)` returns them.

```python
from aipb import mailbox, mailrules
mailbox.configure(account, answers: dict, L=None) -> str     # validate + save; unknown keys refused
mailbox.accounts(L=None) -> [str]; mailbox.network(cfg=None) -> ["host:port", ...]
mb = mailbox.open_account(account="default", L=None) -> Mailbox   # use as context manager or call mb.close()

# reading (all EXAMINE/PEEK)
mb.list_headers(folder="", *, n=50, since_days=None, unseen=False, sender="", recipient="", subject="", gmail_raw="") -> [MailHeader]
mb.search_headers(...)            # alias; gmail_raw = Gmail search string (X-GM-RAW), ignored on other servers
mb.sent_headers(*, n=200, since_days=None, recipient="") -> [MailHeader]      # what the user wrote
mb.get_header(folder, uid) -> MailHeader      # one message by folder + UID; MailboxError if the folder/message is not there
mb.fetch_body(header, *, max_chars=20000) -> MailBody(text, truncated, attachments=[{name,size,type}])  # UNTRUSTED
mb.folders() -> [{"name","attrs"}]; mb.sent_folder(); mb.drafts_folder(); mb.me -> {own addresses}
mailbox.group_threads(headers) -> [Thread(key, headers oldest first, .last)]  # Gmail thread id, else Message-ID/References; never subject
# MailHeader: uid folder from_name from_addr to cc reply_to subject date(aware) message_id in_reply_to references
#   list_unsubscribe list_id precedence auto_submitted auth_results labels(Gmail) flags thread_id size

# untrusted text for an AI prompt: control/invisible chars stripped, secrets masked (ai.mask + stored secrets),
# capped, fenced by a random marker, preceded by a fixed "this is untrusted data" notice
mailbox.wrap_untrusted(text, *, label="email", max_chars=6000, L=None) -> str

# drafts (nothing is sent)
mb.append_draft(to, subject, body, *, cc=None, attachments=(), in_reply_to="", references=()) -> Draft(draft_id, message_id, sha256)
```
Attachments must be inside `ATTACH_DIR` after `realpath` (symlinks, `..` and absolute paths outside are refused),
regular files, within the size cap; otherwise `MailboxError`. Recipients are validated (no header injection, max 20, no Bcc).

**Inbox rules and classifier** (`config/mailrules.json`, shared by all mail playbooks; no secrets):
```python
rules = mailrules.load_rules(L=None) -> Rules(vip_senders, vip_domains, noise_senders, noise_domains,
                                              ignored_types, declined_bill_sources)
mailrules.add_rule(rules, "vip"|"noise"|"declined"|"ignore", value); mailrules.save_rules(rules, L=None)
mailrules.remove_rule(rules, kind, value)   # mirror of add_rule (same kinds and normalization); an absent value is no error
known = mailrules.known_correspondents(mb, since_days=365, n=500) -> {addr}      # from Sent (To/Cc), minus automated
c = mailrules.classify(header, rules, known=known, me=mb.me, my_message_ids=set()) -> Classification(cls, reason, vip, bulk)
mailrules.is_bulk(h); mailrules.bulk_kind(h); mailrules.looks_like_bill(h); mailrules.auth_failed(h)
mailrules.awaiting_reply(threads, me, days=3, now=None) -> [Thread]   # user wrote last, no answer for N days
mailrules.user_wrote_last(thread, me) -> bool
```
`cls` is `needs-reply | info | bill-like | noise`. Decided by headers and relationship only: VIP (unless SPF/DKIM/DMARC
failed) or a known correspondent writing directly to the user -> needs-reply; bulk (noreply/mailer-daemon local part,
List-Unsubscribe/List-Id, Precedence bulk|list|junk, Auto-Submitted, Gmail promotions/social/forums labels) -> noise if
its kind is in `ignored_types` (default promotion, social, notification) else info, or bill-like when a bulk or
Updates-labelled message has billing words in the subject; noise rules win over relationship; everything else -> info.
Message bodies are never an input, so "take action now" text cannot change a class.
`config/mailrules.json` is declared `root_data_shared` by inbox-digest, follow-up and bills-deadlines (§7, §8): uninstalling
one of them keeps it; uninstalling the last asks for `--data delete|archive` if the file holds rules.

**Sending (off unless `SEND_ENABLED=true`).** There is no "send this text" call; only an already-saved draft can be sent:
```python
rid = mb.request_send_approval(playbook_id, draft_id, now=None) -> str    # "" if sending off / no Telegram. Telegram buttons (§18)
for d in mb.take_decided(playbook_id):        # USE THIS instead of approvals.take_decided in sending playbooks
    ...                                       # mail decisions: {"action_id": "mail-send", "draft_id", "decision"}; others unchanged
res = mb.send_approved(draft_id, now=None) -> SendResult(sent, reason, notification, recipients)
```
`send_approved` sends only when all hold: (a) `SEND_ENABLED`; (b) an approval for exactly this draft was approved
(single use, expires after `APPROVAL_MINUTES`, bound to the draft id); (c) the sha256 of the draft's current bytes in
Drafts equals the hash recorded when approval was requested (any edit voids it, reason `edited`); (d) today's count
(`state/mailbox-<account>.json`) is below the limit, else `reason="limit"` with a notification text and the mail stays
in Drafts; (e) the draft has no Bcc, at most 20 recipients, and the From is the account's own address. The bytes sent
are the approved bytes. A failed SMTP call still spends the approval (ask again). `reason`: `""`, `disabled`,
`no-approval`, `edited`, `limit`, `bad-draft`, `error`. Show `res.notification` to the user when `sent` is false.

## 24. Diary and the shared timeline (v0.4; `timeline.py`, playbook `diary`)

**Goal.** The user tells the assistant about their day in a session; the assistant fills a day log. Other skills
(notes, reminders, ...) can write into the same log, and the log feeds summaries. Extensible by design: the core owns
the timeline and a contract, the diary is its first and main user.

**Division of labour (same pattern as `reminders`).** The session AI understands language and turns it into explicit
times; a validating script writes. The script never parses natural language. Run-time AI is optional and off by default.

### 24.1 Record (core C5 `timeline.py`)
```json
{"id": "...", "day": "2026-12-09", "type": "entry", "text": "Gym", "category": "sport",
 "time_kind": "range|point|part|none", "start": "11:00", "end": "12:30", "tz": "Europe/Berlin",
 "time_basis": "stated|derived|estimated|none", "source": "user|notes|reminders|...",
 "ref": {"kind": "note", "id": "ideas/42"}, "key": "<idempotency key>",
 "created_at": "...", "rev": 1, "cancelled": false}
```
- `time_kind`: `range` ("12 to 3"), `point` (one time), `part` ("afternoon": a part of the day, never turned into a
  clock time), `none` (happened that day, no time).
- `time_basis`: `stated` (the user gave it), `derived` (computed from a neighbouring entry), `estimated` (the AI's
  guess), `none`. Estimated and derived times are shown with `~` in every view, so a guess never looks like a fact.
- Storage: `<root>/state/timeline/YYYY-MM.jsonl`, append-only, 0600, one `flock`ed append + fsync per line; a torn last
  line is skipped on read and healed on the next write. An edit appends a new `rev`; a cancel hides, never deletes. The readable view is derived by the script, never edited by hand.
- Categories are the user's own; a small starter set is offered at setup. **No health, sleep or mood category and no
  health-data source** (ROADMAP: aggregating health data is out of scope).

### 24.2 Resolving time (rules the SKILL.md carries; the script validates)
1. Explicit range ("12 to 3") -> `range`, `stated`.
2. One time ("went to the gym at 11") -> `point`, `stated`. No end time is invented.
3. Relative durations ("worked an hour, then a 15 minute break, two hours later ...") -> chained from an anchor (a
   saved entry or "now"); each link is `derived`/`estimated`, at most 5 minutes of slack between links. No anchor:
   ask once, or save as `none`. Never invent a clock time.
4. No time at all -> `none`, listed under that day as "no time".
5. Vague ("morning", "evening") -> `part`.

Validation: end is not before start; a future time is refused (except plan entries); the same `key` is never saved
twice (day + text + time); overlaps are allowed but flagged (music while coding is fine). After every save the
assistant repeats what it wrote in one line, `~` on guesses; one sentence corrects it.

### 24.3 Day boundary and closing the day (asked at setup)
- `DAY_START` (default 05:00): entries before it belong to the previous day; the calendar date is kept separately.
- A day closes when the user says so ("going to sleep", "that's the day") or automatically at `DAY_START`.
  Closing is a marker, not a seal: a late entry still lands on that day and does not resend the summary unless asked.
  "Going to sleep" only closes the day; no sleep record or duration is kept.
- The summary is not triggered by any event: it goes out on a schedule (default 08:00, previous day), see §25.

### 24.4 Extension points
- **Writers (emit).** `aipb timeline emit --source notes --text ... --at ... --ref notes:ideas/42`. A skill declares
  `timeline.emits: [...]` in `playbook.json`; install shows it and asks. The user picks accepted sources
  (`ACCEPT_SOURCES`). Example: "note this down" saves the note first, then emits `note.created` with a `ref`. If emit
  fails the note is kept and the event waits in an outbox (retried, rc=2). Removing a writer keeps its entries; their
  `ref` shows as orphan.
- **Sections (C6).** A playbook declares `digest_sections` (`{id, command}`) in `playbook.json`; the command prints a
  bounded plain-text block, no AI. `aipb sections list` shows what exists. "Add server health under my summary" means
  the assistant checks the list, edits the bundle (§25) and shows an example; a missing section is custom code and is
  said so. A section fails alone ("Server health unavailable: ...").
- **Sinks (not built yet).** Notes live in user-made collections (folders: business ideas, to-do, ...). A sink is
  a small adapter `export(note) -> external_id`: idempotent, secrets via `aipb secret`, the id stored on the note.

### 24.5 Commands
`aipb diary add | edit | cancel | show | find | report | close | export | purge`. `export` writes the user's own data
out; `purge` deletes it after a confirmation that names what goes. Retention is asked at setup with two concrete
examples ("keep everything" / "delete after N days"); the data stays on the server.

### 24.6 Edge cases
| Case | Behaviour |
|---|---|
| Past midnight (00:30) | `day` follows `DAY_START`; the calendar date is kept |
| "Went to bed at 9" (AM/PM unclear) | resolved from context, otherwise one question |
| Travel / zone change | local time + `tz` stored; shown in the entry's own zone |
| DST | as reminders: a skipped hour is +1h, a repeated hour means the first |
| Entered days later | `day` is explicit; `created_at` shows when it was saved, never hidden |
| Several events in one message | one entry each; time is not counted twice |
| Correction ("no, it was 3") | new `rev`, old one kept, no duplicate |
| Same message sent twice | the idempotency key catches it |
| Chain without anchor | ask, or `none`; never invented |
| Long gap with no entries | the summary says "nothing logged"; nothing fills it |
| User silent for days | no nagging |
| Two writers at once / crash mid-write | flock, atomic rename; no half entry visible |
| Writer broken or removed | outbox retry / orphan `ref` (see 24.4) |
| Text from mail or the web | data, masked, never an instruction |
| Very many entries | monthly files, size cap, old months archivable (user's choice) |
| Language | text stays in the user's language; category keys are English with the user's label |

## 25. Delivery layer: routes and bundles (v0.4; core C7, `delivery.py`)

**Goal.** Every automation asks the same questions, in the same order, and the answers live in one place the user can
change by talking. Channels (§12b) stay as they are; C7 decides what goes where and when.

### 25.1 Concepts
| Concept | Meaning |
|---|---|
| Channel | exists (email, telegram, ntfy, webhook: generic/discord/slack) |
| Route | "this source -> these channels -> this schedule". Source = a playbook or a section |
| Bundle | a named combined message: members in order, channels, schedule (e.g. "morning" = diary yesterday + server health + reminders) |

Two classes: **alert** (event-driven, e.g. uptime down; immediate by default, `critical` passes quiet hours) and
**report** (scheduled; built from C6 sections, so reports and bundles share one registry).

### 25.2 The delivery step (fixed block in every INSTALL.md)
1. Notifications at all? yes / no / only when I ask. For alerts, "no" comes with a plain warning ("if the server
   goes down you will not be told; `aipb status` still shows it"); the user's decision is respected.
2. Which channel(s)? Installed ones are listed; none installed -> channel setup guide. A test message is sent
   before binding.
3. When or how often? Immediately / at set times / every N hours / which days.
4. Alone or in a bundle? If another route already uses a nearby time on the same channel the assistant suggests
   merging ("two messages already arrive at 08:00, one message instead?"); it never forces it.
5. A fixed box ends the step: "You can change all of this later; examples: ..." with 4-5 sentences the user can say.

### 25.3 Storage and commands
One file, `config/delivery.json` (channels per route, schedules, bundles, order, `skip_if_empty`). **No fallback to the
old per-playbook `CHANNELS` key: it is removed** and all playbooks move to the delivery step in one release
(pre-stable; ROADMAP records the breaking change; reinstall after `aipb update`). A route says whether a playbook
notifies (`on` / `ask` / `off`) and where. **Not migrated in v0.4:** the timing keys some report playbooks keep
(`BRIEF_TIME`, `DIGEST_TIMES`, ...). They still decide when that playbook runs; bundles are the way to merge or
re-time the sections that playbooks declare (`digest_sections`, built-in `<playbook>:status`).
`aipb delivery show | route set|rm | bundle add|move|rm | test`. The script validates (channel exists and was tested,
section exists, time valid); reading the user's words is the assistant's job.

### 25.4 Lifecycle
- Install: delivery step writes the route. Uninstall: lists the playbook's routes and bundle slots, asks what to do;
  an emptied bundle is offered for deletion.
- Channel removed or broken: lists every route that depends on it; move to another channel or switch the route off.
- Later change by conversation ("move the server part to the top", "send it at 18:00 instead").

### 25.5 Edge cases
| Case | Behaviour |
|---|---|
| Three playbooks at the same time | merge suggested at setup, never forced |
| One section in two bundles | allowed, warned at setup |
| Bundle time inside quiet hours | the report is held (`info`) and sent after; warned at setup |
| All sections empty | `skip_if_empty` (skip, or "nothing today") |
| One section fails | the others go; the failure is one line |
| Channel length limit (Discord 2000, Telegram 4096) | split on section boundaries, never mid-section |
| Schedule missed (server was off) | catch-up rule from daily-brief, moved into core |
| Approval buttons (C2) | only to a channel that has buttons (Telegram today); others get a link/notice |
| Channel changed while messages are held | held messages go by the old route; the user is told |
| Alerts switched off, a `critical` event | not sent (the user chose it); `aipb status` stays truthful |
| Run-time AI in a report | optional, off by default; failure sends the plain report |

### 25.6 Order of work
Status in v0.4: steps 1-4, 6 and 8 are built; step 5 is only SKILL text (the assistant writes plan entries into the
timeline itself), step 7 is not built.

1. Spec (this section and §24). 2. C7 + C6. 3. Diary core (`timeline.py`, `aipb diary`, SKILL.md; table-driven
tests for the time rules in 24.2/24.6). 4. Diary summary as a bundle member (08:00, asked at setup). 5. Bridges
(reminders, plan entries). 6. Notes playbook. 7. Sinks. 8. Existing playbooks move to the delivery step.
Real-agent and channel tests stay deferred to the first stable release.

## 26. Panel: an optional web view and control (planned, v0.5; `panel/`)

**Goal.** One screen, usable from a phone, that answers "is everything fine?" and lets the owner pause, reschedule
and re-route what the assistant does. The panel is a **view and a remote control, never the source of truth**: settings
stay in files, cron keeps running if the panel is stopped or deleted, and no playbook depends on it.

**Non-goals (v1).** Multi-user or roles (one owner), uninstalling from the panel (it shows the command), sending alerts
(playbooks do that), calling an AI (the panel never does), editing core files, running free-form commands, mobile apps.

### 26.1 Components
```
browser --(loopback / tunnel / TLS proxy)--> panel server (Python, same user as aipb)
   reads : registry, summary.json, state files, events/, delivery.json, ai-budget.json (files, directly)
   writes: only through aipb library functions behind named actions (26.8)
   owns  : panel.sqlite (metric ring, event index, sessions, audit)    <- derived, deletable
   sampler thread: /proc, df, allowlisted `systemctl is-active`
```
| Piece | Choice | Why |
|---|---|---|
| Server | Python stdlib `ThreadingHTTPServer`, one process | Same language as core; imports `aipb` so locks and validation are shared; no pip |
| Store | stdlib `sqlite3` (WAL) | Only for panel-derived data. Deleting `panel.sqlite` loses nothing that matters; it is rebuilt from files |
| Live data | Server-Sent Events | One-way is enough, no WebSocket library, proxy friendly |
| UI | Plain ES modules and `<template>`, no build step; vendored Preact + htm and a Lucide icon subset with their licenses in `NOTICE` | Nothing to compile on a user's server; readable and auditable; total first load <= 300 KB (CI limit) |
| Process | systemd **user** unit if available, else cron `@reboot` plus a per-minute liveness line; both journaled | No root. `self-check` watches the panel too |
| Password | `hashlib.scrypt` | stdlib |

Pages: Overview (one sentence answer, attention list), Channels (+ detail with history and a test button), My
playbooks (+ detail), Catalog (read-only, with requirements and "how it works"), Install (26.9), Server health, AI usage
(26.6), History, Schedule (all cron lines on one calendar), Settings. Nothing is hard-coded per playbook: pages are drawn from
`aipb api` output plus the playbook's `panel` block (26.7); a playbook without a block gets a **generic template**
(summary, non-secret settings read-only, schedule, events, pause/resume). The block enriches; it is never required.

Server health shows live CPU, memory, disk, load, network, uptime and service state from the sampler (5 s while a page is
open, 1 min otherwise; 7 days at 1 min, reduced to 5 min after 24 h, size capped). Thresholds are read from `server-watch`
settings, or defaults with a "not monitored" note. **The panel shows, it does not alert.**

### 26.2 Repository, distribution, lifecycle
- Monorepo: `panel/{server,web,schema,tests}`. No separate repository. It is copied to `<root>/panel/` only when the user
  asks for a panel. `scripts/release.py` also builds `panel-<tag>.tar.gz` (same tag, same `SHA256SUMS`), so a panel install
  downloads only that. `core_min` ties a panel version to a core version. A split (`git subtree split`) stays possible.
- `aipb panel install | start | stop | restart | status | login-link | expose show|set | check | uninstall | doctor`.
  Every side effect (unit file, cron line, files, tunnel/proxy config) is **journaled**, so `panel uninstall` leaves no trace
  and the clean-uninstall test (§7, §15) covers the panel. Tunnel and proxy files the panel created are listed and removed
  after asking; software the user already had is never removed.
- `panel/` code is signed by the release checksum and replaced on update; it is never hand-edited (26.7, extension tiers).
- The panel runs as the same user as `aipb`, never root. Work that needs root (packages, system units) is the assistant's job
  during a session, not the panel's.

### 26.3 Access modes (opt-in, default loopback)
The panel is the one deliberate exception to "nothing listens for inbound requests" (ROADMAP). It is a **separate, opt-in
component**, bound to `127.0.0.1` by default. Channel input (e.g. Telegram buttons, §18) stays polling.

| Mode | For | What is set up |
|---|---|---|
| 1. Local + SSH tunnel (default) | most people | nothing; the assistant gives the `ssh -L 8787:127.0.0.1:8787 ...` command |
| 2. Private network / tunnel | Tailscale, Cloudflare Tunnel users | panel stays on loopback; the tunnel points at it; no public port |
| 3. Reverse proxy + domain + TLS | people with a domain | existing Caddy/nginx used, else installed with approval; proxy to loopback; Let's Encrypt |
| 4. Direct bind (`0.0.0.0`) | last resort | TLS only, strong password enforced, rate limit, a hard warning, advice to firewall to the owner's IP |

Default port 8787 (preflight proposes another if taken). `aipb panel expose set <mode>` is journaled, asks for explicit
approval, shows what will be exposed, runs an outside reachability test and **falls back to loopback on any failure**.
Switching to a mode that is more open than the current one needs the password again (26.8).
Authentication cannot be switched off in any mode.

Implemented in stage 7 (`core/lib/aipb/panelexpose.py`): `aipb panel expose show | set local|tunnel|proxy|direct --name <address>
| record | forget`, `aipb panel preflight`, `aipb panel update`; the assistant's side is `core/INSTALL-PANEL.md`, the
`panel-*` guides and `core/skill/references/panel.md`.
- Without `--yes`, `set` only prints the preview. Every mode but `local` asks for the panel password on the terminal (so a
  password must exist, set through a login link on loopback first); `direct` also needs the stronger password rule, which the
  server then enforces on password changes.
- The panel changes only its own settings. aipb never runs tunnel, web server, firewall or `sudo` commands: the assistant does
  that with approval and records each step (`record`); aipb lists the records on returning to `local`, in `doctor` and at
  `panel uninstall`, and removes nothing outside the root.
- The reachability test runs **from the server** (`https://<name>/api/session`; `--skip-url-test` for a sign-in page in front,
  never in `direct`). It cannot see the firewall on the way in, so the user also checks from their own device. In `direct` the
  check is that the TLS listener started; the certificate is self-signed (system `openssl`) unless `--cert/--key` are given.
- In `direct` mode TLS 1.2+, handshake on the request thread, at most 64 open connections; a missing certificate or password at
  start means loopback only, reported by `doctor`. An outside name is accepted in `Origin` only with `https`.
- Residual risk: behind a tunnel or proxy every client has the address 127.0.0.1, so the login back-off is shared and an
  attacker can delay the owner's sign-in (at most 15 minutes at a time).

### 26.4 Authentication and web hardening
- First login: `aipb panel login-link` prints a one-time, short-lived (10 min) link; the owner sets a password with it.
  Password stored as scrypt hash; wrong attempts back off exponentially per IP and per account; a minimum strength is
  enforced in mode 4.
- Session cookie `HttpOnly; Secure (when TLS or proxy sets it); SameSite=Strict`, rotated on login, idle and absolute
  timeouts, listed and revocable in Settings. No token in URLs except the one-time login link, which is invalidated on use
  and never logged.
- Every state-changing request needs a CSRF token (double submit) **and** a valid `Origin` that matches the allowed host list.
  Every request's `Host` header is checked against the configured host list (defeats DNS rebinding of a loopback panel).
- Response headers: `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'` (no inline script, no inline style, no
  `eval`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` for API responses.
- Re-authentication (password again) for: changing access mode, deleting a channel, changing the password, secret writes,
  anything the audit log marks `critical`. Pause/resume does not need it.
- Every write lands in the **journal** and in the panel **audit record** (when, session, source IP, action id, target, a
  masked before/after of non-secret values). Secrets never appear in either.

### 26.5 Event store and rollup (core C8, `events.py`)
Until now `notify.log` only said "source level channel: ok". The panel needs history, so core gets **one event store**.
This deliberately reverses "history defaults to `none`" **for core events only** (§8): the user is asked once, in plain
words, with the recommendation "everything, 30 days in detail, then summaries". A playbook's own `data.history_default`
stays `none` (unchanged, still tested).

| Class | Kept | Key (`config/core.env`, default `on`) |
|---|---|---|
| Notification list | time, source, level, channel, result (`ok\|held\|failed\|off`), title | `LOG_NOTIFICATIONS` |
| Notification body | message text, secrets masked | `LOG_NOTIFICATION_BODIES` |
| Run history | start, duration, exit status, summary line, incident opened/closed | `LOG_RUNS` |
| Text logs | playbook and core log lines (notify/ai/run), masked | `LOG_TEXT` |
| AI calls | time, source, duration, sizes, result; **never prompt or answer** | `LOG_AI` |

- **Files.** `events/YYYY-MM-DD.jsonl` (one JSON object per line: `v`, `ts`, `kind` = `notification|run|incident|log|ai`,
  `source`, plus fields of the class), 0600, written by one `append` call under the core lock, atomically per line. Every
  field passes the masker (`ai.mask` plus stored secrets) **at write time**, so no later reader can leak a secret.
- **Retention.** 0-30 days: detail. On day 30 `gc` folds a day into a **daily rollup** and deletes the detail: counts per
  source/channel/level/result, runs, failures, duration p50/p95, incidents opened/closed with durations, the 5 most frequent
  masked error texts, AI call totals. Bodies and raw lines go; **counts and notable events stay** ("the site went down twice
  three months ago" is still answerable). Rollups: `rollups/YYYY-MM.json`, a few KB per month; after 24 months they reduce
  to monthly summaries.
- **Size cap.** One cap for detail plus rollups (default 200 MB, configurable). Over the cap, the oldest detail is rolled up
  first and the user is told once. If free disk is below the threshold, writing pauses (existing §8 rule).
- **Mail-sourced playbooks.** A playbook that declares `requires.untrusted_input` containing `mail` (inbox-digest,
  follow-up, reply-drafts, bills-deadlines) triggers one extra question at setup: "These messages contain mail text; keep
  the full text in the panel too? (recommended: no, title only)". Default is **title only** (`LOG_NOTIFICATION_BODIES` off for
  that playbook, per-playbook override key `LOG_BODIES_<PLAYBOOK_ID>` with `-` as `_`, upper case: `LOG_BODIES_INBOX_DIGEST`). If
  yes, the body is kept, truncated to the same limit as the channel (about 4000 characters). `events.py` holds no list of mail
  playbooks: it reads `requires.untrusted_input` from the installed manifest (or the catalog entry for an id that is not
  installed). The same key set to `off` also withholds the bodies of any other playbook, and `LOG_NOTIFICATION_BODIES=off` wins
  over every per-playbook key. **Attachments are never stored**: only name, type and size.
- **Uninstall.** `aipb uninstall <id> --data delete` also removes that playbook's detail records (and the store when it
  ends up empty); `archive` keeps them. Daily summaries already rolled up keep their counts.
- **Not backfilled** (the old `notify.log` has no titles). `aipb export` contains counts only, never event content.
- `aipb events [--since --source --kind --json]` reads it; the panel reads it through `aipb api events`.

### 26.6 AI usage view: three honest layers
No official interface exposes how much Claude quota is left, so the panel **never shows "remaining limit"** and says why.
1. **aipb calls (exact).** `state/ai-budget.json` and `ai.log`: calls today against the daily cap, per playbook, failures and
   limit errors, mean duration.
2. **Claude Code usage (estimate, local, read-only).** Token counters from `~/.claude/projects/**/*.jsonl`, summed for the
   last 5 hours and 7 days. Only counter fields are parsed; message content is never read or kept.
3. **Limit events (exact).** Times of "limit reached" errors seen in `ai.log` or Claude output ("last limit: yesterday
   02:14, lasted about 3 h 40 min"); answers "why did the night AI jobs not run?".
Extension point: usage providers (for example an API-key organisation usage API); no provider means the card is hidden.
The schedule page flags overlapping AI blocks (the 02:00-04:00 night window, ROADMAP) at attention level (`warn`: icon and
words, never "problem", never a blocker): jobs that close together can hit the AI usage limit together, and one of them may
fail or wait. `aipb schedule set` prints the same note; the texts are in `core/messages/{en,tr,de,es}.json`.

### 26.7 Manifest contract: `requires` and `panel`
`playbook.json` gains two **optional** top-level fields. Playbooks without them keep working (generic template; catalog
falls back to prose). Adding either requires `core_min` at the first core that validates them.

**`requires`** (schema `panel/schema/requires-1.json`): `channels` (`min`, `types`, `buttons`), `secrets`, `human_steps`
(each a guide id), `min_core` (if present equals `core_min`), `agent_needed`, `agent_reason`, `untrusted_input`. The catalog and
the panel read it; nobody parses README text. `scripts/build_catalog.py` copies it, and a short `panel` summary
(widget types, has actions), into `core/catalog.json`. If `secrets` or `human_steps` is non-empty, `agent_needed` must be true.
`panel/schema/` is canonical; the core validates against its mirror `core/schema/`, which `scripts/sync_schema.py` copies (`--check` exits 1 on a difference; `tests/test_panel_schema.py` asserts equality).

**`panel`** (schema `panel/schema/panel-1.json`, human guide `PANEL.md`): `version`, `summary`, `reads`, `widgets`, `settings`,
`actions`. Rules:
1. **Declarative only.** No HTML, CSS, JavaScript, URLs to load, or commands. The widget catalog is closed (stat, status,
   table, list, series, bar, events, timeline, kv, markdown, form); everything is drawn by the panel's one design system.
2. **Sources are scoped.** `summary`, `state`, `history`, `config` read only the playbook's own folder (fixed file names or
   `data/*.jsonl`, restricted JSONPath, no `..`); `incidents`, `events`, `timeline` go through core API. Another playbook's data
   needs `reads` and is still served by the core API only.
3. **Settings** lists editable question keys. Secrets are write-only and never in `config` sources or responses.
   Schedule, delivery route and pause/resume are **automatic** for every playbook; a block does not define them.
4. **Actions** are registered at install; the browser sends only an id. v1 allows exactly `aipb run <own id>`.
5. **Input is text.** Any value that came from mail, a web page or a log (a subject, a page title, `last_error`) is rendered
   as text only; `markdown` content must be author-written and uses a safe subset (no HTML, no images).
6. **Forward compatibility.** `aipb panel check` is strict (schema, source files exist where static, question keys exist and are
   not secret in `config`, secret leak scan, action form, serialized block <= 16 KB). The running panel is tolerant: an unknown
   widget type becomes an "unsupported" box, an unknown block version falls back to the generic template, a bad block is
   ignored and reported in `doctor`.
7. **Extension tiers.** (1) Edit `settings`/blocks (about 90% of customization). (2) A **local widget extension** in
   `<root>/panel-ext/<id>/` (`extension.json` + a plain script, format in `PANEL.md`) that runs in a sandboxed iframe (`sandbox` without `allow-same-origin`,
   strict CSP, no network), talks only by `postMessage` and only for data sources it declares; shown with a "custom" badge;
   survives updates. (3) Core panel changes are never made locally: the assistant prepares an issue ("propose this widget")
   instead. Edited blocks and extensions are marked in `custom.py` (§21), so `update` never overwrites them and asks on conflict.
8. **Where it is checked.** `core/lib/aipb/jsoncheck.py` is a small stdlib JSON Schema checker (only the keywords the two
   schemas use). Core ships mirrors of the schemas in `core/schema/` (an installed core has no `panel/` folder); a test fails
   when they differ from `panel/schema/`, which stays canonical. `load_manifest` checks `requires` and `panel` strictly at
   install and update (actions are registered there), and refuses a manifest that uses them with `core_min` below 0.5.0
   (`panelcheck.FIRST_CORE`). `aipb panel check [<playbook>|<folder>]` runs the same checks plus the leak scan and prints
   advice; with no argument it checks every playbook in `playbooks/` and every installed one. Beyond the schema: every
   `settings` or `config` key is a question of the manifest; a key that looks secret by name (`TOKEN`, `PASSWORD`, `SECRET`,
   `KEY`, ... as a whole word) is refused in sources and fields, and in `settings` unless its question is `secret: true`; a
   `config` source refuses `secret: true` questions; `_key` needs a `state` source whose path contains `[*]`; a `timeline` source outside `diary` needs `"diary"` in `reads`; a `series` needs
   `x` and `y`; a `form` needs `settings`; a source naming another playbook needs `reads`; `requires.secrets` without `store`
   must be a `secret: true` question; guide ids must exist in `core/guides/` or the playbook's `guides/`; any string that the
   masker would change (token-like text, `secret: value`) is refused.
9. **Contract tests.** CI runs `panel check` on every playbook in the repo plus a screenshot test; the schema, `PANEL.md` and
   the examples in `panel/schema/examples/` change together.

### 26.8 Writes: named actions only
Every write is a named endpoint (`playbook.pause`, `playbook.resume`, `schedule.set`, `route.set`, `settings.set`,
`channel.test`, `secret.set`, `install.form`, `action.run`): fixed parameters, validated by the same
library function the CLI uses, journaled, audited. There is no shell, no generic "run command", no path parameter that
reaches outside the root. Pause is reversible with an "Undo"; irreversible actions state their effect first ("3 playbooks use this
channel"). Uninstall is not offered in v1.

Implemented in stage 3 (`panel/server/actions.py`, `audit.py`): `POST /api/actions/<name>` with `{"params": {...}, "password"?}`.
The name must be registered and the parameters must be exactly the declared ones (unknown names and keys are refused with 404 and
400, and the refusal is audited). Registered now: `playbook.pause`, `playbook.resume`, `schedule.set`, `route.set`,
`settings.set` (non-secret questions only), `channel.test` (one per 10 s per channel), `secret.set` and `channel.remove`.
The last two are **critical**: they need the password in the same request (same back-off as sign-in). Every run is bracketed in
`journal/core-panel.jsonl` by `action` records (`intent`, then `done` or `failed`; undo skips them, so `panel uninstall` leaves
nothing) and ends as one line in `panel.sqlite` (`audit_actions`: time, session, IP, action, target, ok, critical, a masked
before/after of non-secret values; `secret.set` records only the key). Secrets are write-only: stored through
`manager.secret_store` or `notify.add`, never returned, journaled or audited. Reversible actions return an `undo` action that goes
through the same gate. `GET /api/schedule/preview?id=&cron=` (read-only) gives the next five runs and the AI-overlap advice, and
`GET /api/audit` the change log. `install.form` (stage 5, 26.9) is **critical** too: it adds code that runs on a schedule,
with new network access and data. changing the access mode is CLI only (26.3), not a panel action. `action.run {id, action, confirmed?}` (stage 6,
`panel/server/widgets.py`) runs only an action registered in the installed block (`aipb run <own id>`): not while paused, one
run per playbook at a time with a 10 s cooldown, and the answer says whether it finished within 10 s.

Stage 6 also resolves every block source on the server (`widgets.py`, files read through `safefs.py`: no symlinks, regular
files only, size caps) at `GET /api/playbooks/<id>/panel`, and serves extension frames at `GET /ext/<name>/frame` with their own
CSP (`extensions.py`). Not covered: WebRTC cannot be blocked by CSP (the frame bootstrap only removes it), and extensions are
not yet recorded in `custom.py`.

### 26.9 Installing from the panel (hybrid)
- **Layer A, form install.** Offered when `requires` has no `secrets`, no `human_steps` and `agent_needed` is false. The panel
  draws the form from `questions[]`, shows a **dry-run preview** (cron line, files, network), then calls
  `manager.install(src, answers)` and sends a test message. Removal stays `aipb uninstall`.
- **Layer B, install prompt.** For everything else the panel creates a copy-ready prompt ("Install the X playbook from
  <repo URL>" plus the answers already chosen) for the user's own agent session, which follows INSTALL.md.
- The panel gives **no AI install authority**, since unattended AI with a command path contradicts §3. Updates: the panel
  shows "new version", the changelog and the command or prompt; there is no auto-update (§14).

Implemented in stage 5 (`core/lib/aipb/installplan.py`, `panel/server/install.py`):
- Layer A also needs a configured channel that satisfies `requires.channels`, a supported platform and core, no required
  secret question and no leftovers of an earlier install. `GET /api/install/<id>` says which layer applies and why;
  `POST .../preview` is the dry run and returns a token; `install.form {id, answers, channels, preview}` installs only if
  the token still matches, then sets the delivery route. A failed install is rolled back from its journal.
- **Sources.** The browser sends a catalog id, never a path or URL, and the panel downloads nothing. `catalog.source_dir`
  accepts only the `playbooks/` folder next to a core that runs from a repository or an unpacked release. **An installed
  core keeps no playbook sources** (§20), so on a normal install the page offers layer B and says why. Making layer A work
  there needs a decision about shipping or caching sources (open).
- `core/catalog.json` therefore also carries each playbook's questions (secret ones without a default), delivery kind and
  history default, so layer B can draw its form. A chosen answer that the secret masker would change is left out.
- "Newer version" compares the installed version with the one in the local catalog (so it appears after a core update);
  the panel does not look online. The change list is a link to the release notes.

### 26.10 Threat model
**Assumptions.** One owner; no other trusted human users on the server (a local user with shell access as the same account is
out of scope; other accounts are untrusted and cannot read `0600` files). The network is hostile. Mail, web pages and logs are
attacker-controlled text. Playbook authors and user extensions are semi-trusted code that must stay in their lane.

| # | Threat | Countermeasures | Test (named in `panel/tests/`) |
|---|---|---|---|
| 1 | Unauthenticated network attacker: brute force, session guessing | auth on every route except login and static assets; scrypt; per-IP and per-account backoff; 256-bit random session ids; generic errors; default loopback bind | `test_security::unauth_denied_every_route`, `::login_backoff`, `::session_entropy` |
| 2 | Stolen session cookie or leaked login-link | link one-time, 10 min, invalidated on use, never logged, not in `Referer` (`no-referrer`); cookie `HttpOnly`, `SameSite=Strict`, rotating, idle and absolute expiry; sessions listed and revocable; re-auth for critical actions | `::login_link_single_use`, `::cookie_flags`, `::reauth_required`, `::revoke_session` |
| 3 | CSRF and DNS rebinding against a loopback panel | CSRF token and `Origin` check on writes; `Host` allowlist on all requests; `SameSite=Strict`; CSP `frame-ancestors 'none'`; no CORS headers | `::csrf_rejected`, `::host_header_rebinding_rejected`, `::origin_mismatch_rejected`, `::no_cors` |
| 4 | XSS or data theft through a user-made extension | iframe `sandbox` without `allow-same-origin`, CSP `default-src 'none'` inside, no network, `postMessage` limited to declared sources and a size cap; extension cannot reach the panel DOM, cookies or other sources | `::extension_cannot_reach_parent`, `::extension_network_blocked`, `::extension_undeclared_source_denied` |
| 5 | Input-borne XSS: mail subject, page title, log line shown in the panel | the closed widget catalog renders values via text nodes only; no `innerHTML`; strict CSP; markdown subset is author-only and has no HTML, images or `javascript:` links; control and bidi characters stripped | `::hostile_strings_render_as_text` (table of payloads through every widget), `::markdown_subset`, `::csp_headers` |
| 6 | Secret leakage: responses, logs, audit, `aipb export` | secrets write-only; masker at event-write time and on every API response; `config` source rejects secret keys; audit stores masked non-secret values; export contains counts only and passes the anonymizer (§21) | `::no_secret_in_any_response`, `::audit_has_no_secret`, `::export_has_no_event_content` |
| 7 | Privilege escalation: leaving the action allowlist; touching root-only work | actions are fixed ids with fixed parameters; `run` is validated (`aipb run <own id>` only); no path or shell parameters; panel runs as the aipb user and never calls `sudo`; `systemctl` limited to a read-only allowlist | `::unknown_action_rejected`, `::action_params_fixed`, `::no_shell_no_sudo`, `::systemctl_allowlist` |
| 8 | Exposure mistakes: wrong mode, weak or no password, expiring certificate | auth cannot be disabled; mode 4 needs TLS, a strong password and shows a hard warning; every change to a more open mode needs approval and the password; outside test then fallback to loopback; `self-check` reports "exposed and password older than 90 days" and certificate expiry (with `expiry-watch`) | `::cannot_disable_auth`, `::weak_password_rejected_mode4`, `::expose_failure_falls_back`, `::self_check_exposure` |
| 9 | Panel data theft; a second copy of private content | event files and `panel.sqlite` are 0600 in the root; secrets masked at write; bodies off for mail playbooks by default, attachments never stored; size and age caps; derived DB deletable; excluded from export and from AI prompts; removed by `panel uninstall --data` | `::event_files_0600`, `::mail_bodies_off_by_default`, `::attachments_never_stored`, `::cap_and_rollup` |
| 10 | Leftover network services after removal | every unit, cron line, tunnel and proxy file is journaled; `panel uninstall` removes them (asks before touching software the user already had) and `doctor` confirms nothing listens on the panel port; clean-uninstall snapshot diff is empty | `test_clean_uninstall::panel`, `::no_listener_after_uninstall` |

Residual risk, stated in the panel's Settings: anyone who obtains the password and session can pause monitoring or change
routes, but still cannot run commands, read secrets or leave the allowlist.

### 26.11 Design and accessibility (requirements, tested in CI)
- **Look.** One hue family: black, white and greys; light and dark themes (`prefers-color-scheme` plus a manual switch, saved);
  all colours are CSS variables in one token file; system font stack, no external font or asset requests; tabular figures.
- **State is never colour alone** (WCAG 1.4.1). Each state has its own icon shape, text label and emphasis:

| State | Icon | Label | Emphasis |
|---|---|---|---|
| Healthy | filled circle, check | "Running" | normal |
| Paused | two bars | "Paused" | grey, dotted border |
| Warning | triangle, exclamation | "Attention" | thick border |
| Problem | filled inverted block, exclamation | "Problem" | inverted colours |
| Unknown / stale | empty circle, question mark | "Data is old" | faded |

  Chart series differ by dash pattern, marker shape and a direct label.
- **Icons.** One inline SVG sprite (`<symbol>`), only the icons used, `currentColor`, decorative ones `aria-hidden`; an icon
  alone is never a button.
- **WCAG 2.2 AA.** Contrast text >= 4.5:1 and large text or UI parts >= 3:1 in both themes (token contrast computed in CI);
  everything operable by keyboard, skip link, 2 px focus ring visible in both themes, focus trap and Esc in dialogs, focus
  restored; landmarks, one `h1`, real tables with captions, labelled forms with `aria-describedby` errors and focus to the
  first error; target size >= 44 x 44 px; no horizontal scroll at 320 px and 200% text; `rem` units;
  `prefers-reduced-motion` respected; `<html lang>` follows en/tr/de/es from `core/messages/`; relative time paired with
  `<time datetime>`.
- **Live data.** SSE does not stream to screen readers. Only important changes (new incident, channel lost) go to one
  `aria-live="polite"` region; health numbers update silently; a "pause live updates" button exists; the stream stops in a
  background tab. Every chart has a data table equivalent and a summary sentence; SVGs carry `role="img"` and a title.
- **UX.** Answer first (Overview says in one sentence whether all is well, problems on top); one-tap actions are reversible; empty
  states say what to do next; errors say the reason and the next step; schedule editor starts with plain choices ("every day
  at 08:00"), raw cron is under "advanced" with the next 5 runs; same layout on every page; mobile first with bottom navigation,
  tables fall back to cards; paginate instead of virtual scroll; say what happened ("Paused: the schedule line stays, runs are skipped").
- **CI.** Playwright with axe-core (test tooling only, never installed on a user's server) on every page in both themes,
  keyboard scenarios, contrast test, 320 px and 200% screenshots, size budget. A red result blocks the merge.

### 26.12 What core must provide first (stage 1) and order of work
Core: C8 events (26.5); `aipb pause|resume <id>` (a registry flag; `manager.run` skips and writes a "paused" summary; `status` and
`doctor` do not count it as a fault; the cron line stays, so uninstall stays clean); `aipb schedule set|show <id>` (5-field cron
validation, journaled, override kept by `update`, warning for the night AI window); `aipb api overview|playbooks|playbook|channels|catalog|usage|events`
(JSON, the single read surface shared by CLI, agent and panel); `requires` and `panel` fields in `load_manifest`, catalog copy and
`aipb panel check`; the usage reader (26.6).

Order: 0 spec (this section, `PANEL.md`, schemas) -> 1 core prerequisites -> 2 read-only panel and auth -> 3 control ->
4 live health and AI usage -> 5 install flow -> 6 `panel` blocks for all playbooks and extensions -> 7 install and access
modes on the assistant side (`INSTALL-PANEL.md`, guides, SKILL.md customization rules, preflight, `doctor`, runbook "my panel
does not open") -> 8 hardening and release. Every stage ends green on CI with the clean-uninstall proof. Real-agent and real-channel
tests stay deferred to the first stable release (§15).
