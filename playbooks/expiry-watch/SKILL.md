---
name: expiry-watch
description: Manage the "expiry-watch" playbook, which warns before HTTPS certificates, domain registrations and manually listed dates (API tokens, licenses, passport) run out. Use to add or remove watched hosts/domains/dates, record a renewal, change warning steps, turn the certbot renew attempt on or off, read the log or history, or investigate a missing or wrong warning.
---

# Expiry watch

Once a day (07:23 server time) cron runs `aipb run expiry-watch`. `run.py` finds the end date of every item,
and sends one message per WARN_DAYS step crossed. No AI is used anywhere; messages are fixed text.

| Item | Source of the date |
|---|---|
| HOSTS | TLS handshake (`host` or `host:port`), `notAfter` of the certificate. Expired or untrusted certificates are read anyway, without trusting them |
| DOMAINS | RDAP: `rdap.org/domain/<name>` redirects to the registry, event `expiration`. `.tr` has no RDAP |
| MANUAL | `name=YYYY-MM-DD` in config; counted in whole days from today (server time) |

| Message | When | Severity |
|---|---|---|
| `<item>: N days left` | first run at or below a WARN_DAYS step, once per step (a jump goes straight to the newest step) | warning above 3 days, critical at 3 or less |
| `EXPIRED: <item>` | end date passed | critical |
| `RENEWED: <item>` | the date changed after a warning was sent; steps start over | resolved |
| `Certificate problem: <host>` | self-signed, unknown issuer or incomplete chain, name mismatch; once per distinct problem, plus "solved" | critical |
| `Cannot check <item>` | the check failed 3 days in a row (temporary failures stay quiet) | warning |
| `Cannot check <domain> automatically` | `.tr`, RDAP 404, or no public date: add a MANUAL date. Sent once | warning |
| `Renewal attempt: <host>` | CERTBOT_RENEW=on tried and reported | resolved or by days left |

A message counts as announced only after a channel accepted it. If delivery failed the run exits 2 and the same
message (with fresh numbers) is built again the next day.

## Files

`<root>/playbooks/expiry-watch/`:

| File | What |
|---|---|
| `config.env` | settings; edit directly, applies from the next run |
| `state.json` | per item `expiry_id`, `alerted` (smallest step announced, -1 = expired), `problem_sent`, `fail_days`, `last_attempt` |
| `logs/run.log` | each run: one `OK`/`INFO`/`FAIL` line per item with days left |
| `data/YYYY-MM-DD.jsonl` | history, only if HISTORY is summary/full |
| `summary.json` | one line for `aipb status`: next expiry, how many are inside the WARN_DAYS window; status warn/problem (3 days or less) |

## Settings (config.env)

| Key | Default | Meaning |
|---|---|---|
| HOSTS | empty | `example.com, mail.example.com:993`; max 50 items in total |
| DOMAINS | empty | `example.com, myshop.io` (registered name only) |
| MANUAL | empty | `GitHub token=2027-03-01, passport=2029-08-15` (names may contain spaces, not commas) |
| WARN_DAYS | 30,14,7,3,1 | whole numbers, each warns once |
| (channels, whether, when) | - | not a setting: `aipb delivery route set expiry-watch --mode on|ask|off --channels <ids>` (`references/delivery.md`) |
| CERTBOT_RENEW | off | `on`/`off`, see below |
| HISTORY | none | `none`, `summary` or `full` (full adds error text) |

At least one of HOSTS, DOMAINS, MANUAL is required. After an edit run `aipb run expiry-watch` and read the end
of `logs/run.log`; rc=1 means a setting is invalid and the log names it. A removed item's state is forgotten.

## Common requests

- **"I renewed X"**: HOSTS and DOMAINS pick up the new date by themselves on the next run (RDAP may lag a day).
  For MANUAL, change the date in config.env, run once: the user gets RENEWED and the steps restart.
- **Test the warnings** without waiting: `EXPIRY_NOW=<epoch> aipb run expiry-watch` simulates another day
  (it still writes state, so tell the user and reset by removing the item from `state.json`).
- **Switch off one warning step**: edit WARN_DAYS. Already-announced steps are not repeated.
- **Registrar guide**: the message links to the ICANN lookup for the name; if the user does not know the
  registrar, run `whois`/RDAP read-only and tell them.

## CERTBOT_RENEW (autonomy level 2, one allowed repair)

Off by default: then nothing on the server is ever changed. On: for a TLS item that answers on an address of
this server (or whose name `certbot certificates` lists), with days left at or below the largest WARN_DAYS step,
and not tried in the last 24 h, `run.py` runs exactly `certbot renew --quiet` (via `sudo -n` when not root),
one run per day at most, then checks the host again and reports renewed or not. Anything else is refused in
code (`run_allowed`). Read-only helpers it may run: `systemctl list-timers --no-pager --all`, `certbot certificates`,
only to word the advice ("auto-renew seems set up" or the renew steps).
If it never works: `sudo -n true` (a password-protected sudo cannot renew); `sudo certbot renew --dry-run` shows
the real reason (port 80 closed, DNS changed, web server config). Reload the web server after a renewal.

## When a check fails

1. `aipb run expiry-watch`, then the log line. `refused the connection`: nothing listens on that port;
   `DNS lookup failed`: wrong name; `not a TLS port`: that port speaks plain text (e.g. 25 without STARTTLS,
   not supported).
2. Compare: `openssl s_client -connect host:443 -servername host </dev/null 2>/dev/null | openssl x509 -noout -dates`.
3. A certificate behind a CDN shows the CDN's certificate, not the origin's; tell the user.
4. Internal hosts with a private CA show "unknown issuer": say so; the end date is still checked. Do not disable
   verification (the date is read separately anyway).
5. RDAP lookups of a very new or privacy-protected domain can lack an expiry date: use MANUAL.

## Missing warnings

`aipb status expiry-watch` (last run, rc); rc=2 means delivery failed (`<root>/logs/notify.log`). Check that the
date in the log is right and that the step was not already announced (`alerted` in state.json).

Record any new problem and its fix in the knowledge base (manager skill).

## Customizing

When the user asks what can be changed, or wants something different, offer it: read `pitch` and `customize`
in `playbook.json` and answer in their own words. Settings (HOSTS, DOMAINS, MANUAL, WARN_DAYS,
CERTBOT_RENEW) are changed in `config.env`; wording through `messages.json` in the playbook folder (keys from
`messages/en.json`). A different check time or a weekly summary is "custom code": a small, marked change that is
kept across updates; tell the user so before doing it. Every message goes to every channel of the delivery route (`aipb delivery show`).
