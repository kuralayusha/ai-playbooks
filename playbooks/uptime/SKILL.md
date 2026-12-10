---
name: uptime
description: Manage the "uptime" playbook, which checks the user's websites/APIs every minute and sends "is down", "STILL OPEN" and "RESOLVED" alerts. Use to add or remove watched addresses, change alert thresholds or reminders, pause checks, read check logs or history, or investigate a false alarm or a missing alert.
---

# Uptime alerts

Every minute cron runs `aipb run uptime`. `run.py` opens each address (HTTP GET, redirects followed),
counts failures in a row per address, and sends one message per change through `aipb notify`:

| Message | When | Severity |
|---|---|---|
| "<address> is down" | failures in a row reach FAILURES_BEFORE_ALERT | critical |
| STILL OPEN | first after REMIND_EVERY_MINUTES, then x2, x6, x24 of it (0 = never) | warning |
| RESOLVED | first good check after an alert, with how long it was down | resolved |

The incident lifecycle is core `incidents` (key `uptime:<address>`, file `incidents.json`); `summary.json`
holds the one-line status for `aipb status` (`3 up, slowest 420 ms` / `1 of 3 down: ...`).

A failure that fixes itself before the threshold sends nothing. If no channel accepted a DOWN alert,
it is retried every minute until one does (run exit code 2 meanwhile).

**Limit to tell the user honestly:** this server cannot report its own death. If the whole machine or its
network goes away, no alert can be sent from here. For that, suggest an external check that pings one
of their public addresses from outside (any hosted uptime service), or a heartbeat they trust.

## What you can change (offer it when asked)

`playbook.json` has a `pitch` (what this really is) and `customize` (examples in the user's words). When the
user asks what is possible, or seems unsure, offer 3-4 of them; they are all done by editing `config.env`
(threshold, addresses, EXPECT_STATUS, KEYWORD, reminders, pause) except the ones marked "custom code" (e.g.
another check interval, a morning summary): those are a small, honest change to `run.py` or the schedule; say
so, make it, and it is marked as customized and kept across updates. Every message goes to every channel of the delivery route (`aipb delivery show`); there is no per-severity routing (core quiet hours hold only non-critical messages).

## Files

`<root>` is `/opt/ai-playbooks` or `~/.ai-playbooks`; the playbook lives in `<root>/playbooks/uptime/`.

| File | What |
|---|---|
| `config.env` | settings (below); edit directly, applies from the next minute |
| `state.json` | per address: consecutive_failures, down_since, last_error (counters only; v0.1 incident fields are migrated into `incidents.json` once) |
| `incidents.json` | open incidents (core): opened_at, announced, reminders; removed when resolved |
| `logs/run.log` | each run: one `UP`/`FAIL` line per address with status, ms and the error in words |
| `data/YYYY-MM-DD.jsonl` | history, only if HISTORY is summary/full: `{"at","target","ok","status","ms"}` |
| `<root>/logs/notify.log` | which channel accepted or refused each message |

## Settings (config.env)

| Key | Default | Meaning |
|---|---|---|
| TARGETS | — | comma-separated addresses; `https://` added if missing; max 50 |
| (channels, whether, when) | - | not a setting: `aipb delivery route set uptime --mode on|ask|off --channels <ids>` (`references/delivery.md`) |
| FAILURES_BEFORE_ALERT | 3 | failed checks in a row before DOWN (~minutes) |
| TIMEOUT_SECONDS | 10 | wait per check, 1-30 |
| EXPECT_STATUS | 200-399 | HTTP codes that count as working, e.g. `200,204` or `200-299,401` |
| KEYWORD | empty | text the page must contain (case-sensitive); catches error pages with HTTP 200 |
| REMIND_EVERY_MINUTES | 60 | first STILL OPEN reminder after this long, then growing; 0 = no reminders |
| AI_DIAGNOSIS | on | `on`/`off`: add an AI guess to DOWN alerts |
| PAUSED_UNTIL | empty | `2026-12-24 18:00` (server time) or `forever`: no checks, no alerts until then |
| HISTORY | none | `none`, `summary` or `full` (full adds the error text) |

After an edit run `aipb run uptime` and read the end of `logs/run.log`. rc=1 means a setting is invalid;
the log names it. Removing an address also forgets its state; adding one starts it as "up".

Switching HISTORY back to `none` stops writing but keeps old files; offer to delete them
(ask first). Old files are deleted by the daily cleanup after 30 days anyway (50 MB cap).

## Pause and remove

- Maintenance window: set `PAUSED_UNTIL` to the end time, or `forever`. Empty value resumes. A target
  that was DOWN before the pause gets its RESOLVED message on the first good check after it.
- Stop watching one address: remove it from TARGETS.
- Remove completely: `aipb uninstall uptime` (if `data/` has files: ask delete vs. archive, then
  `--data delete|archive`).

## Reading the log for the user

Summarize, don't paste: "api.myshop.com failed 4 times since 03:10, each time HTTP 502; the home page
was fine." `state.json` has `down_since` (epoch seconds) for "since when". With history on, answer
questions like "how often was it down this week" or "average response time" from the JSONL files.

## False alarms: work through these

1. **Run it now and read the error:** `aipb run uptime`, then the last lines of `logs/run.log`.
2. **Compare from this server:** `curl -sS -o /dev/null -w '%{http_code} %{time_total}s\n' -A 'ai-playbooks-uptime/0.1' <url>`.
   Works in a browser but not here → the problem is between this server and the site:
   - HTTP 403/429 → a firewall/CDN (e.g. Cloudflare bot protection) blocks the server's IP or user agent.
     Ask the user to allow the server's IP, or use a health endpoint that isn't protected.
   - DNS lookup failed → check `getent hosts <host>`; the server's resolver may be broken.
   - Timeouts only sometimes → raise TIMEOUT_SECONDS (e.g. 20) and/or FAILURES_BEFORE_ALERT (e.g. 5).
3. **Certificate errors** are real problems (visitors see them too), except on internal hosts with
   their own CA. Do not disable verification; for an internal host suggest checking its `http://` health
   address instead, and say why.
4. **Expected non-2xx answers** (an API root that returns 401 or 404 by design): set EXPECT_STATUS,
   e.g. `200-399,401`. Better: point TARGETS at a real health endpoint.
5. **KEYWORD mismatch** after a site redesign: update or clear KEYWORD.
6. **Redirect to a login page** counts as working if it ends in 200; add a KEYWORD to catch it.
7. **Many addresses down at once, including well-known sites** → this server's own network is the
   problem; the alerts are still honest about what the server sees.
8. **Flapping** (down/RESOLVED repeating): raise FAILURES_BEFORE_ALERT; then look for the real cause.

## Missing alerts

- `aipb status uptime`: last run time and rc. No recent run → `aipb doctor` (schedule missing?).
- rc=2 → delivery failed: read `<root>/logs/notify.log`, then `aipb channel test <id>`.
- `incidents.json` has an entry with `announced: false` → the down message was not delivered yet; it retries every minute.
- PAUSED_UNTIL set? Does `aipb delivery show` list a channel that is still configured (`aipb channel list`)?

## AI diagnosis

Level 0 only: it writes text, it never runs anything. Called once per DOWN alert (never on reminders,
recoveries or every check), in a separate thread with its own time limit; the alert goes out without it
if the AI is missing, slow, over its cap or failing. It receives the address without passwords or query
values (`?key=…`), the error, HTTP status, response time and how many other targets are up/down.
It is marked "AI diagnosis (unverified)" in the alert. Check `aipb ai-test` if it never appears.

Record any new problem and its fix in the knowledge base (manager skill).
