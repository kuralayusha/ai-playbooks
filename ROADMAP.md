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

## v0.3 — Email (all autonomy level 0)
- `inbox-digest`, `follow-up`, `reply-drafts` (drafts only, never sends), `bills-deadlines`
- Skill: `inbox-triage`

## v0.4 — Radar and review
- `page-watch`, `job-radar` (RSS/official APIs/career pages only), `ci-triage`, `security-digest`, `weekly-review`
- Skills: `cv-score`, `incident-explain`

## Deliberately out of scope
- **Sending email.** Drafts yes, sending no: a wrong send can't be undone; the human makes the last click.
- **Automatic package upgrades.** Conflicts with "aipb never installs packages"; the security digest gives the command, you run it.
- **Free-form commands from chat (ChatOps).** Text from a channel at 3 a.m. never reaches a shell; only buttons with registered action ids.
- **Banking, trading, social-media automation.** High credential risk, unstable APIs, little assistant value.
- **WhatsApp / SMS.** Business verification or paid APIs; Telegram and ntfy do the job.
- **One "does everything" assistant playbook.** A personal-assistant layer is a thin routing skill above playbooks, not an automation.
- **Anything that listens for inbound requests** (open ports, webhook servers). Inbound is always polling.
- **Collecting data from sites behind a login.** We'd have to store the user's password, and sites usually forbid it.
- **Fixing code and pushing by itself.** ci-triage suggests; code changes happen in a Claude Code session with a human.
- **Aggregating health or financial data.** Concentrating sensitive data multiplies the damage if the server is compromised.
