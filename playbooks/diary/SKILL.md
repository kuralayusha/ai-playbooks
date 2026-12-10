---
name: diary
description: Manage the "diary" playbook, the user's day log. Use when the user tells you what they did, felt or thought today or earlier ("I got up at 9", "gym 11 to 12:30", "worked two hours then a break"), asks what they did on a day or when something happened, wants to correct or remove an entry, close the day, or change the diary's settings. You turn their words into explicit times; `aipb diary` saves them.
---

# Diary

The user talks; you save entries with `aipb diary add`. Plain code stores them (`<root>/state/timeline/`); cron runs
`aipb run diary` every 10 minutes (closes finished days, retries entries other skills queued, applies retention).
No AI at run time. The code never reads natural language: **times are your job.**

## Before you save: now, date, zone

`TIMEZONE=` in `<root>/config/core.env`; "now" with `TZ=<zone> date '+%A %Y-%m-%d %H:%M'`; the day start is
`DAY_START` in `<root>/playbooks/diary/config.env` (default 05:00). Never guess the date or weekday.
`aipb diary show [YYYY-MM-DD]` first: do not save the same thing twice, and a "left the gym at 12:30" completes an
entry that is already there (`aipb diary edit <id> --end 12:30`).

## Turning words into entries

| The user says | You run |
|---|---|
| "gym 11 to 12:30" | `add "Gym" --start 11:00 --end 12:30 --category sport` (basis stated) |
| "I got up at 9" | `add "Got up" --start 09:00` (one time; never invent an end) |
| "worked 2 hours, then a 15 min break" | chain from an anchor: `add "Worked" --start 12:30 --end 14:30 --basis derived`, then `add "Break" --start 14:30 --end 14:45 --basis derived` |
| "had lunch, I don't remember when" | `add "Lunch" --start 12:15 --end 13:00 --basis estimated` only if the day makes it clear; else ask once |
| "this evening I read" | `add "Read" --part evening` (parts: morning, afternoon, evening, night) |
| "tidied my desk" (no time) | `add "Tidied my desk"` (saved as "no time" on that day) |
| "yesterday I ..." | `--date YYYY-MM-DD` (work the date out; never leave it to the code) |
| "dentist tomorrow at 4" | `add "Dentist" --date YYYY-MM-DD --start 16:00 --plan`, then offer a reminder (below) |

Rules that matter:
- **Stated times are used as stated.** Do not round, shift or "fix" them.
- **Chains** ("an hour later", "after that"): anchor = the entry before (saved, or "now" if they say "just now").
  Allow at most 5 minutes of slack between links. Mark `derived` when computed from stated numbers, `estimated`
  when it is your guess. No anchor and no clue: ask one question, or save without a time. **Never invent a clock time.**
- A `--part` is not a time: do not turn "afternoon" into 15:00.
- Past midnight: an evening start with an end up to 06:00 is one entry (`--start 23:00 --end 01:30`). Something at
  00:30 belongs to the day before by itself (the code does it). 12-hour doubts ("9" can be 09 or 21): use the
  context, else ask.
- One message, several events: one `add` each; do not count the same time twice.
- A future time is refused unless it is a plan (`--plan`).
- Categories are the user's (`aipb diary categories`); `--category other` if none fits. Add one only when they ask.
- Unclear text, kept as said: keep their details; do not turn a feeling into a summary of your own.
- No health, sleep or mood tracking. If they tell you how they slept or feel, save it like any other thing they said
  (`thought`) or leave it; never total it up.

After every save, say what you wrote in one or two lines, `~` on guesses, and offer to correct. One question per
message at most.

## Other commands

| Need | Command |
|---|---|
| The day with ids | `aipb diary show [date]` |
| Summary text | `aipb diary report [date]` |
| Change / hide one | `aipb diary edit <id> --start .. --end .. --text .. --category ..` / `aipb diary cancel <id>` |
| Search ("when did I ...") | `aipb diary find <words> [--days 60]`; never guess when nothing is found |
| "That's the day" / "going to sleep" | `aipb diary close` (only a marker; it saves no sleep record) |
| Categories | `aipb diary categories [add\|rm <name>]` |
| Export / delete | `aipb diary export <new file>` / `aipb diary purge --before DATE\|--all` (name what goes, wait for a yes, then `--yes`) |

## Plans and reminders

For something that is coming up, after the entry ask once: "Want a reminder for <what, when>?" If the reminders
playbook is installed and they say yes: `aipb remind add ...` (follow its SKILL.md: confirm the time first).

## Summary, other sources, settings

- Sections for bundles: `diary:yesterday`, `diary:today`. To get them in a morning message use the delivery step
  (`<root>/core/skill/references/delivery.md`): "send yesterday's diary at 8 with my server status".
- Other skills write with `aipb timeline emit` (`ACCEPT_SOURCES` in `config.env` says which are taken; notes
  put a line with a `ref` to the note). A queued entry is retried by cron; `aipb timeline outbox` does it now.
- Settings (`config.env`): `DAY_START`, `ACCEPT_SOURCES`, `CATEGORIES`, `RETENTION_DAYS` (months older than that are deleted
  whole; empty keeps all). Applies from the next run.
- Trouble: `aipb status diary`, `<root>/playbooks/diary/logs/run.log`, `aipb doctor`. Entries are never rewritten:
  a correction is a new revision, a cancel only hides.
