---
name: reminders
description: Manage the "reminders" playbook. Use when the user says "remind me ...", asks what reminders they have, wants to change, snooze or delete one, or a reminder did not arrive. Turns their words into an explicit time, confirms it in plain words, then adds it with `aipb remind`.
---

# Reminders

The user says it in a session; you save it as an exact time; cron runs `aipb run reminders` every minute and
sends whatever is due through the configured channels (severity `info`, title = the reminder text; core's
quiet hours apply). Level 0, no AI at run time. The list is `<root>/state/reminders.json` (not in the
playbook folder; daily-brief may read it).

## Adding a reminder: the one rule that matters

Dates and times are **your** job; the code does not understand "tomorrow". Always:

1. Find the user's timezone: `TIMEZONE=` in `<root>/config/core.env`, and "now" with
   `TZ=<that zone> date '+%A %Y-%m-%d %H:%M %Z'` (never guess the date or weekday from memory).
2. Turn the words into one explicit time. Don't invent what was not said: if the hour is missing ("remind
   me tomorrow to call mum"), ask, or offer a suggestion ("09:00?"). "Evening" etc. needs a clock time.
3. **Say it back in plain words and wait for a yes**: "So: Tuesday 8 Dec, 09:00 Berlin time, 'Call the
   dentist'. Right?" Include the weekday (it catches wrong dates) and the timezone. For repeats say it too:
   "... and then every weekday."
4. Only after the yes: `aipb remind add "<text>" --at "2026-12-08 09:00"` (time in the user's timezone, no
   offset needed) or `--in 90m` for "in an hour and a half". Show the line it prints.

Never add first and ask later. If the user is clearly in a hurry and the request is exact ("in 10 minutes"),
the confirmation can be one short line, but it still comes before the command.

| User says | You run (today is Mon 2026-12-07, Berlin) |
|---|---|
| "tomorrow 9am call dentist" | `--at "2026-12-08 09:00"` after confirming "Tuesday 8 Dec, 09:00" |
| "in 2 hours" | `--in 2h` |
| "every Monday 8:30 team report" | next Monday: `--at "2026-12-14 08:30" --repeat weekly` |
| "weekdays at 7 take pills" | `--at "2026-12-08 07:00" --repeat weekdays` (first one must be a weekday) |
| "the 1st of every month, rent" | `--at "2027-01-01 09:00" --repeat monthly` (ask for the hour) |
| "every 45 minutes during..." | `--repeat every:45m` (minimum every:5m; there are no time windows) |
| "on the 31st each month" | `--repeat monthly`; short months use their last day, March is the 31st again |

Repeats: `daily`, `weekly`, `monthly`, `weekdays` (Mon-Fri), `every:<N>m|h|d`. Wall-clock time is kept across
daylight saving ("daily 09:00" stays 09:00); `every:90m` / `every:2h` are exact elapsed time.
A time that doesn't exist (clocks forward) is delivered one hour later; one that happens twice (clocks back)
means the first time. Say so only if it comes up. A time already in the past is refused: check the year/date.

## Other commands

| Need | Command |
|---|---|
| What is pending | `aipb remind list` (`--json` for scripts); read it out in plain words, soonest first |
| Delete one | `aipb remind rm <id>`; find the id by the text, confirm which one if several match |
| Postpone one | `aipb remind snooze <id> <minutes>`; "an hour" = 60. Once, a repeat keeps its normal schedule |
| Change a time or text | `rm` the old one and `add` a new one (confirm the new time as above) |

Limits: 500 reminders, text up to 300 characters. Text is stored unencrypted: advise against passwords.

## What you can change (offer these examples; the user just asks)

Channels (the delivery route, `aipb delivery route set reminders ...`; every reminder goes to EVERY listed channel, delivered when at least
one accepts), the snooze line (`SNOOZE_HINT`), any repeat above, snoozing/moving a reminder, the language
(`LANGUAGE` in `core.env`; wording in `code/messages/*.json`, the user's own words in `<root>/playbooks/reminders/messages.json`).
Anything else (working-hours window, checklists) is custom code: say so and keep it small.

## How delivery behaves

- Due reminders go out oldest first, at most 20 per run (the rest the next minute).
- If no channel accepts a message, it stays due and is retried every minute (rc=2 in the log; check
  `aipb channel test <id>` and `<root>/logs/notify.log`). It is not marked sent until a channel accepted it.
- After downtime or a broken channel it goes out once, worded "It was due ... (overdue by 2 h)". A repeat
  does not fire for each missed slot; it continues from the next future slot.
- A one-off disappears when delivered (nothing is kept as history). A repeat moves to its next time.
- A snooze delays one delivery; the reminder keeps its due time otherwise.
- `aipb status reminders` shows `summary.json`: counts and the next time, never the text.

## When something is wrong

- **Reminder did not arrive:** `aipb remind list` (is it there? OVERDUE means delivery keeps failing), then
  `aipb status reminders`, `<root>/playbooks/reminders/logs/run.log`, `aipb doctor`, `aipb channel test <id>`.
  If it is late only because of quiet hours, say so.
- **Wrong time came out:** check `TIMEZONE=` in `core.env` (needs a name like `Europe/Berlin`). Existing
  reminders keep their absolute time; re-add them if the zone was wrong.
- **`reminders.json is damaged`:** nothing is overwritten. Read the file, recover the texts and times by
  hand with the user, move the broken file aside (ask first), then re-add them.
- **Removing the playbook** asks what to do with pending reminders: `aipb uninstall reminders --data
  delete|archive`; ask the user which (see the manager skill).

Record any new problem and its fix in the knowledge base (manager skill).
