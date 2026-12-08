# Daily brief

One morning message: what is today.

```
Today: Monday 7 December

CALENDAR
- All day: Mum's birthday
- 09:00-09:30 Standup (Room 2)
- 14:00-15:00 Dentist

WEATHER
- Berlin: Rain, 3 to 9°C (now 6°C)
- Rain chance up to 70% around 14:00.

REMINDERS
- 17:00 Call the plumber

OVERNIGHT
- warning server-watch: disk 91% full
- opened at 03:12, still open: Disk / is 96% full
```

- **Calendar** from a secret iCal address (Google, Apple, Outlook): today's events, or tomorrow's first one if today
  is empty. Guide with direct links: `core/guides/calendar-ics.md`. Simple repeat rules are understood
  (daily, weekly, monthly, yearly, interval, weekdays, count, end, exceptions); **complex rules may be missed**
  and the message says when it met one.
- **Weather** from open-meteo.com (free, no key): temperature, rain chance, one line.
- **Reminders** due today, if the reminders playbook keeps its list on this server.
- **Overnight:** problems and warnings from your other playbooks first; "all quiet" otherwise.
- **A part that fails is named** ("Calendar unavailable: the address didn't answer"), never silently dropped.
- **Optional AI "top 3"**, off by default and labelled unverified. Calendar details go to the AI only if you
  switch that on separately; masking hides keys and passwords, not names or appointments.
- Once per day after your chosen time (default 07:30); catches up if the server was off, until 20:00.
  Every message goes to every channel you selected.
- Changes nothing on your server (autonomy 0). Keeps no history.

## What you can change

Anything below is one sentence to the assistant ("send it at 06:30", "only on weekdays"); nothing is fixed.

- **When:** one time (`BRIEF_TIME`), several (`BRIEF_TIMES=07:00,18:00`), or every N hours inside a window
  (`BRIEF_EVERY_HOURS=1`, `BRIEF_FROM=08:00`, `BRIEF_TO=20:00`).
- **Which days:** `BRIEF_DAYS=daily|weekdays|weekends|mon,wed,fri`.
- **Which parts:** `SECTIONS=calendar,weather,reminders,overnight` (any subset).
- **Language and wording:** `LANGUAGE` in `core.env`; your own words for any line in `messages.json`.
- **Something new** (a stock price, a commute time): a small code change, which the assistant can make.

**Install:** open Claude Code on your server and say: *"Install the daily-brief playbook from
`<release>/playbooks/daily-brief` (read its INSTALL.md)."*

**Honest limits:** the calendar link is a secret anyone holding it can read; the brief cannot see calendars that
forbid publishing; it cannot tell you the server itself died (see `self-check` and its heartbeat).

Requirements: Linux server, Python 3.9+ with time zone data, AI Playbooks core 0.1.0+, one configured channel.
