---
name: daily-brief
description: Manage the "daily-brief" playbook, which sends one morning message (calendar from a secret iCal link, weather, reminders due today, overnight server status, optional AI top 3). Use to explain or fix a brief, a missing part ("Calendar unavailable"), change its time, city, units, calendar or AI setting, or force a new brief.
---

# Daily brief

Cron runs `aipb run daily-brief` every 10 minutes (`4-59/10 * * * *`). `run.py` decides what is due:

| Part | When | Notes |
|---|---|---|
| Retry | every run, if the last brief was not delivered | state `pending`; same local day only, then dropped; rc=2 meanwhile |
| Brief | at each time of the day (zone: TIMEZONE in `core.env`): BRIEF_TIME, or BRIEF_TIMES, or BRIEF_EVERY_HOURS in BRIEF_FROM..BRIEF_TO; only on BRIEF_DAYS | state `last_slot` + `last_brief` (date); a missed time is caught up until the next time, the last one until 20:00 (or +1h if later); the very first run sends at once |

Level 0: it reads and reports, changes nothing. Severity `info` (core handles quiet hours).

## Sections (all optional, each degrades alone)

| Section | Source | Shown when | If it fails |
|---|---|---|---|
| CALENDAR | `CALENDAR_URLS` (secret, space/comma separated; `webcal://` ok) | set | "Calendar unavailable: <reason>" (other calendars still shown) |
| WEATHER | open-meteo geocoding (once, cached in state `geo`) + forecast | `WEATHER_CITY` set | "Weather unavailable: <reason>" |
| REMINDERS | `<root>/state/reminders.json` (list, or `{"reminders": [...]}`, items `{id,text,due}`) | file exists | file absent: skipped silently; unreadable: "Reminders unavailable" |
| OVERNIGHT | `manager.status()` rows' `summary {status,line,updated,stale}`, `incidents.json` of other playbooks | always | "Overnight unavailable" |
| TOP 3 | one `ai.ask` | `BRIEF_AI=on` | brief sent without it: "AI priorities unavailable: <reason>" |

Calendar: events of today in the user's zone (all-day first, then by time); if today is empty, tomorrow's
first event. Parser: line folding, UTC / TZID / floating / all-day, DTEND or DURATION, RRULE
DAILY/WEEKLY/MONTHLY/YEARLY (INTERVAL, BYDAY incl. `1MO`/`-1FR` monthly, BYMONTHDAY, COUNT, UNTIL), EXDATE,
RECURRENCE-ID overrides, cancelled events. Not read: BYSETPOS, BYWEEKNO, HOURLY, WKST (weeks start Monday).
Such events show only their first occurrence and the brief says "N repeating event(s) use a rule I can't
read". Windows zone names: a short table; unknown zones fall back to the user's zone.

Overnight: problems first (`PROBLEM`/`warning` lines from summaries; a row without summary counts only if
its last run failed), then open incidents (opened since the last brief, or older and still open) and
"resolved since the last brief" (compared with the incident list saved at the last brief). Else "All quiet".

## What you can change (offer these examples; the user just asks)

| The user says | Set in `config.env` |
|---|---|
| "at 06:30" | `BRIEF_TIME=06:30` |
| "morning and evening" | `BRIEF_TIMES=07:00,18:00` (replaces BRIEF_TIME) |
| "every hour, 08 to 20" | `BRIEF_EVERY_HOURS=1` `BRIEF_FROM=08:00` `BRIEF_TO=20:00` (1-12 h; not with BRIEF_TIMES) |
| "weekdays only" | `BRIEF_DAYS=weekdays` (`weekends`, `daily`, or `mon,wed,fri`) |
| "just weather and calendar" | `SECTIONS=weather,calendar` |
| "in Turkish" / own wording | `LANGUAGE=tr` in `core.env`; any line: `<root>/playbooks/daily-brief/messages.json` |

Hourly briefs show the same day's parts each time; the OVERNIGHT part then covers the time since the last
brief. A new kind of part (stock price, commute) is custom code in `run.py`: say so, and keep it small.
Every message goes to EVERY channel of the delivery route (`aipb delivery route set daily-brief ...`). Texts live in `code/messages/en.json`; `aipb`'s i18n check
(`i18n.check`) finds a translation that does not fit.

## AI privacy

`BRIEF_AI` off by default. On: facts = date, weather line, today's reminders, overnight lines, and the NUMBER
of calendar events. Titles/times only if `BRIEF_AI_INCLUDE_CALENDAR=on`. `ai.ask` masks secrets and token-like
strings, not names or appointments; tell the user that plainly before turning either on. The answer is
labelled "unverified" and shows only if the call succeeded.

## Files (`<root>/playbooks/daily-brief/`)

`config.env` (BRIEF_TIME, BRIEF_TIMES, BRIEF_EVERY_HOURS, BRIEF_FROM, BRIEF_TO, BRIEF_DAYS, SECTIONS,
WEATHER_CITY, UNITS, BRIEF_AI, BRIEF_AI_INCLUDE_CALENDAR),
`<root>/secrets/daily-brief.env` (CALENDAR_URLS: never print, never paste into chat), `state.json`
(`last_brief`, `last_brief_at`, `pending`, `geo`, `open_incidents`), `logs/run.log` (only
`brief built: sections ok=[..] failed=[..]`, never content or addresses).

## Fixing things

- **Force a new brief now:** clear `last_brief` in `state.json` (ask first), then `aipb run daily-brief`.
- **Calendar refused (404/403/410):** the link was reset or copied wrongly. Guide: `core/guides/calendar-ics.md`.
  New address: `aipb secret set daily-brief CALENDAR_URLS` (user's terminal).
- **"not with a calendar":** they copied the web page link, not the `.ics` one.
- **Event missing / wrong hour:** likely a complex repeat rule (footer says so) or a calendar time zone the
  parser doesn't know; check `TIMEZONE` in `core.env`. Don't promise perfect repeat handling.
- **No brief arrived:** `aipb status daily-brief`, `run.log`; rc=2 = delivery failing (`aipb channel test <id>`);
  after 20:00 a missed day is skipped by design.
- **Weather city not found:** another spelling; changing `WEATHER_CITY` re-looks it up automatically.
- **Reminders section missing:** the reminders playbook is not installed or has no file yet; that's normal.

Record any new problem and its fix in the knowledge base (manager skill).
