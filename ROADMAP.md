# Roadmap

Order: prove the core on safe server work first, then everyday-assistant features, then email (untrusted
input, most risk), then radar/review playbooks.

## v0.1 — Server watch
- `uptime` ✅ — URLs/APIs down/recovered, plain-language errors
- `server-watch` — CPU/RAM/disk/service anomalies → diagnosis → suggested fix; level 2: restart allowlisted services
- `self-check` — watches the assistant itself (Claude login, channel creds, cron) + optional external heartbeat
- `expiry-watch` — TLS certs, domains (RDAP, manual date fallback), tokens; certbot renew if present
- Core **C1 incident lifecycle**: opened → reminders (growing interval) → resolved with duration (shared by uptime, server-watch, backup-guard)

## v0.2 — Assistant feel ✅ released (v0.2.2: names, languages, help, customization flags, support export)
- Core **C2 approve from phone**: Telegram buttons via polling (no open port); a button only triggers a pre-registered, single-use, expiring action id from the playbook's allowlist; sender chat id is checked
- Core **C3 quiet hours**: outside hours only `critical` goes out; the rest is batched for the morning
- Core **C4 shared status**: each playbook writes a one-line summary; `aipb status --json` returns all
- `backup-guard` — backups exist, are fresh, and actually open (does not make backups)
- `daily-brief` ✅ — one morning message: calendar (ICS), weather (open-meteo), reminders, overnight events
- `disk-janitor` — finds what grew, proposes cleanup from a fixed action list, applies after approval
- `reminders` — say it in a session, get it on time

## v0.3 — Email, radar and review ✅ built (the former v0.3 and v0.4, merged; real-agent tests wait for the first stable release)

Email playbooks (read/draft by default; sending is an opt-in, see `reply-drafts`):

- `inbox-digest` — periodic digest of the inbox. Setup includes the shared **inbox rules** (VIP senders/domains, noise, ignored types) that the other email playbooks reuse; no separate triage skill
- `follow-up` — decided by relationship, never by message content, so "take action now" spam can't trigger it:
  - default: threads where you wrote last and got no answer after N days (default 3)
  - optional: mail from people you have written to before (bulk, `noreply`, `List-Unsubscribe` and promotion-labelled mail excluded)
  - manual: "follow this" in a session, or a `follow` label
  - setup previews the last 30 days ("I would have followed these 5 — right?")
- `reply-drafts` — general mail drafting, not only replies: "draft a mail to X about Y, attach these files". Attachments only from a folder the user allowed. Drafts only by default
  - **Optional sending (off by default, separate permission):** every mail needs its own approval (Telegram button, single-use and expiring, C2). What is sent is byte-identical to the approved draft; any edit voids the approval. Nothing inside an incoming mail can trigger a send. Daily send limit (default 10, configurable) as a safety net
- `bills-deadlines` — general: when bill/subscription-like senders are found, ask "I saw these sources: X, Y, Z — follow them?"; a declined source is not asked again

Radar and review:

- `page-watch` — public pages only; says in one sentence what changed
- `ci-triage` — reads the failing run, explains the cause, proposes a fix. If the user wants, it applies the fix on a separate branch/PR (never the default branch) and opens a PR. Works away from the computer too: the user can ask from the phone, and the run needs an explicit approval with clear warnings (what changes, which branch, what is not verified). The user merges
- `security-digest` — weekly summary of security updates for the server. If the user wants, it applies them: security updates only, after showing exactly what will change, with per-run approval and a note on how to roll back
- `weekly-review` — weekly summary: incidents opened/closed and their causes, what each playbook caught, what is about to expire. Also answers history questions ("why did the site go down 3 times last month?"); this replaces a separate `incident-explain`

## v0.4 — Delivery layer, diary, notes ✅ built, released with v0.5 (spec: DESIGN.md §24, §25)
- Core **C7 delivery** (routes and bundles): every install asks "notify me? where? when?"; reports can be sent separately or merged into one message, reordered by talking. Replaces the per-playbook `CHANNELS` key (own timing keys such as `BRIEF_TIME` stay for now). **Breaking change** (pre-stable, no fallback): reinstall after `aipb update`
- Core **C6 sections** (a playbook offers a text block for summaries) and **C5 timeline** (one append-only event log other skills can write to)
- `diary` — tell the assistant about your day; it fills a day log from stated, derived or estimated times (guesses marked `~`), or no time at all. Day closes on your word or at 05:00; summary at 08:00 (both asked at setup). No health/sleep/mood data
- `notes` — user-made collections (folders), written to the timeline when a note is taken; export to JSON/Markdown works, sinks into the user's own apps come later

## v0.5 — Panel ✅ built (spec: DESIGN.md §26, PANEL.md; optional, opt-in)
Known gaps: the form install works only when the playbook files are on the server (otherwise the panel gives a prompt to
copy); tunnel/proxy access is not yet verified on real services; `export` and `doctor` do not list local widget
extensions or broken `panel` blocks.

A web view and remote control for everything the assistant does, usable from a phone. **Not a source of truth**: cron and
settings stay in files, so nothing breaks if the panel is stopped or removed. Lives in `panel/` of this repository.
- **Core prerequisites** (stage 1): **C8 events** (one event store: notifications, runs, masked log lines, AI call metadata;
  30 days in detail, then monthly rollups; mail bodies off by default, attachments never stored), `aipb pause|resume`,
  `aipb schedule set|show`, `aipb api` (one JSON read surface), `requires` and `panel` fields in `playbook.json`,
  `aipb panel check`, AI usage reader (aipb counter, Claude Code token counters, limit events; never "remaining quota")
- **Panel**: read-only pages first (overview, channels, my playbooks, catalog, history), then control (pause/resume with undo,
  schedule editor, route changes, settings forms, channel test, audit log), live server health (SSE), AI usage, form install
  and copy-ready install prompts, a `panel` block for every playbook, sandboxed local widget extensions
- **Access** (default loopback; password always required): SSH tunnel, private network/tunnel (Tailscale, Cloudflare Tunnel),
  reverse proxy with TLS, direct bind as a last resort; `aipb panel expose` is journaled and falls back to loopback on failure
- **Design**: black/white/grey, light and dark, WCAG 2.2 AA, state never by colour alone, vendored Preact + htm, no build step, no dependencies
- **Breaking changes:** none planned. `core_min` is raised for playbooks that add `requires` or `panel`. Core events are on by
  default once the user accepts the setup question (the one deliberate exception to "history defaults to none", DESIGN.md §8)
- Real-agent and real-channel tests stay deferred to the first stable release

## Later
- `job-radar` (RSS/official APIs/career pages only), skill `cv-score`

## Deliberately out of scope
- **Sending email by default.** Off unless the user turns it on; then each mail is individually approved (see v0.3 `reply-drafts`).
- **Unattended package upgrades.** `aipb` itself never installs packages; `security-digest` may apply security updates only when the user asks and approves that run.
- **Free-form commands from chat (ChatOps).** Text from a channel at 3 a.m. never reaches a shell; only buttons with registered action ids.
- **Banking, trading, social-media automation.** High credential risk, unstable APIs, little assistant value.
- **WhatsApp / SMS.** Business verification or paid APIs; Telegram and ntfy do the job.
- **One "does everything" assistant playbook.** A personal-assistant layer is a thin routing skill above playbooks, not an automation.
- **Anything that listens for inbound requests** (open ports, webhook servers), except the opt-in panel (v0.5), which binds to loopback by default and always requires a password. Channel input stays polling.
- **Collecting data from sites behind a login.** We'd have to store the user's password, and sites usually forbid it.
- **Fixing code and pushing without approval.** ci-triage fixes only on request, on a separate branch/PR, with an explicit approval; never the default branch.
- **Aggregating health or financial data.** Concentrating sensitive data multiplies the damage if the server is compromised.
