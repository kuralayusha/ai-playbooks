# Install: Daily brief

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` below means the folder the user downloaded (it contains `core/` and `playbooks/`).
Ask questions in the format of the manager skill ("Talking to the user"): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

Read and follow `core/INSTALL.md` from the same tag as this file (in the URL you were given, replace
`playbooks/daily-brief/INSTALL.md` with `core/INSTALL.md`). If the core is already installed, run
`aipb preflight --json --network open-meteo.com:443` and work through any finding. Come back here when it
says so. You need one working channel: `aipb channel list`. If none, set one up first
(`<root>/core/skill/references/channels.md`), ending with a test message the user confirms.

## 1. Explain what will happen

First, in plain words, what it really is (no jargon, in the user's language):

> This is one automatic message, sent at a time you choose, built from your calendar, the weather, your
> reminders and what happened on your server. It is just a scheduled notification, nothing more.
> Examples of what you can have: "every morning at 07:30"; "at 06:30 on weekdays only"; "a short summary
> every hour from 08:00 to 20:00"; "only the weather and my calendar". Anything here can be changed later
> by just asking me. Every message goes to EVERY channel you select, not just the first.

Then the default, in your own words, short:

> Once a morning you get ONE message: what is on your calendar today, the weather, the reminders due
> today, and whether anything went wrong on the server overnight. Every part is optional. If a part can't
> be fetched, the message says so ("Calendar unavailable: the address didn't answer") instead of
> pretending there is nothing.
> Example, 07:30: "Today: Monday 7 December. CALENDAR 09:00-09:30 Standup, 14:00 Dentist. WEATHER Berlin:
> rain, 3 to 9°C, rain chance up to 70% around 14:00. OVERNIGHT All quiet."

Be honest about these:
- **Calendar repeating events:** the brief reads simple rules (daily, weekly, monthly, yearly, with
  interval, weekdays, count, end date, exceptions). Complex rules ("the second Tuesday of every other
  month", rules with special exceptions) may be missed; the message says when it met one.
- **It reads your calendar through a secret link.** Anyone who has the link can read that calendar, so
  it is stored like a password (only readable by this server's user) and never shown in messages or logs.
  Your calendar provider sees one request per day from this server.
- **Weather** comes from open-meteo.com (free, no account). It learns your city name once and your
  city's coordinates once a day. Nothing else.
- Changes nothing on the server (autonomy 0). It only reads and reports.
- Quiet hours of the core apply: if the brief is due while quiet hours are on, the core decides delivery.

## 2. Ask the questions

**Delivery step (channel; read `<root>/core/skill/references/delivery.md`).** `aipb channel list`; recommend the one they read first thing.

**Time (BRIEF_TIME, default 07:30, in the server's timezone).** Check `TIMEZONE` in `<root>/config/core.env`
matches the user's life; if not, fix it first (the day, "today's" events and reminders follow it).

```
When should the brief arrive?

Option A: 07:30 (recommended)
  What happens: after 07:30 your time, once per day. If the server was off then, it arrives when
  it is back, until 20:00; later than that that day's brief is skipped (a "morning" message at 23:00 is noise).
  Example: server rebooted at 06:50 and cron runs at 07:34: the brief comes at 07:34.
Option B: another time, e.g. 06:00 or 08:15
  What happens: same brief, different hour.
  Example: you leave home at 07:00 and want it before.
Why A: most people read it with their first coffee.   Change it any time by telling me.
```

**Calendar (CALENDAR_URLS, optional, secret).** Skip it if they don't want one.

```
Do you want your calendar in the brief?

Option A: yes, through a secret link from Google, Apple or Outlook (recommended)
  What happens: you copy one private web address from your calendar's settings (I guide you
  click by click, see core/guides/calendar-ics.md). The server reads it once a morning. Read only.
  Example: "09:00 Standup, 14:00 Dentist" appears in the brief.
  Tradeoff: anyone with that link can read the calendar, so it is a secret. If it leaks, you reset it in
  your calendar settings and give me the new one.
Option B: no
  What happens: no calendar part. You can add it later.
Why A: the calendar is usually the most useful part.
```

Walk through `<root>/core/guides/calendar-ics.md`. The address is a secret: never ask for it in the chat
unless they choose to; recommend `aipb secret set daily-brief CALENDAR_URLS` in their own terminal. Several
addresses: separated by a space (one line). Before saving, you may check one with
`curl -s -o /dev/null -w '%{http_code}' '<address>'` only if the user pasted it themselves (200 = fine).

**Weather (WEATHER_CITY, optional) and UNITS (metric or imperial, default metric).** Ask for the city;
the brief looks it up once. If the city is not found, try the English name or only the city.

**More schedules: do NOT ask, offer them as examples** ("it can also come at several times, every N hours,
or on some days only; tell me if you want that"). If the user wants them, set (in `config.env`):
`BRIEF_TIMES=07:00,18:00`, or `BRIEF_EVERY_HOURS=1` with `BRIEF_FROM=08:00` `BRIEF_TO=20:00` (not both),
`BRIEF_DAYS=weekdays` (or `weekends`, or `mon,wed,fri`), `SECTIONS=weather,calendar` (any of
`calendar,weather,reminders,overnight`). A missed time is caught up until the next one, never in a pile.

**Reminders** need no question: if another playbook keeps `<root>/state/reminders.json` (a list of
`{"id","text","due"}`), the brief shows what is due today. If the file does not exist, that part is skipped.

**AI priorities (BRIEF_AI, default off) and BRIEF_AI_INCLUDE_CALENDAR (default off).** Explain plainly:

```
Do you want Claude to add "top 3 for today" at the top?

Option A: off (recommended to start)
  What happens: the brief is assembled by fixed rules. Nothing leaves the server except to the
  channel and the weather/calendar services.
  Example: you read the plain lists yourself.
Option B: on, without calendar details
  What happens: one AI call per morning (counts toward the daily AI limit). The AI gets the weather line,
  today's reminders, the overnight status lines and only the NUMBER of calendar events. It writes
  3 lines, labelled "unverified". If the AI fails, the brief goes out without them and says so.
  Example: "1. Call the plumber 2. Dentist 14:00 ..." only if those are in what it was given.
Option C: on, with calendar details
  What happens: like B, plus event titles and times go to the AI provider (Anthropic, through Claude Code).
  Example: it can say "Prepare for the 09:30 meeting with Anna"; so Anna's name is sent.
Privacy tradeoff: masking removes passwords, keys and tokens, not names, places or appointments.
  Reminders and overnight lines are sent in B and C as they are written. Choose C only if you are fine
  with that text going to the AI provider.
Why A: it works fully without it.   Change it any time by telling me.
```

## 3. Install

Write answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/daily-brief-answers.env`. Do not put the
calendar address in it if the user prefers `aipb secret set` (then leave `CALENDAR_URLS` out):

```
BRIEF_TIME=07:30
WEATHER_CITY=Berlin
UNITS=metric
BRIEF_AI=off
```

Then:

```
aipb install <release>/playbooks/daily-brief --answers /tmp/daily-brief-answers.env
rm /tmp/daily-brief-answers.env
aipb delivery route set daily-brief --mode on --channels <the channel(s) from the delivery step>
aipb secret set daily-brief CALENDAR_URLS     # the user, in their own terminal; skip if no calendar
aipb run daily-brief
aipb status daily-brief
```

The first run sends the first brief at once (so the user sees it), with a note that from tomorrow it comes at
BRIEF_TIME. Read `<root>/playbooks/daily-brief/logs/run.log`: `brief built: sections ok=[...] failed=[...]`
(never the content). Confirm the user got it, then check each part:
- "Calendar unavailable: ..." → follow the guide's "Common problems"; fix and force a new brief by clearing
  `last_brief` in `<root>/playbooks/daily-brief/state.json` (ask first), then `aipb run daily-brief`.
- "Weather unavailable: I couldn't find a place" → another spelling of the city.
- Times wrong → check `TIMEZONE` in `<root>/config/core.env`.
- rc=1 → a setting is wrong; the log says which. rc=2 → the message could not be delivered; it is retried every
  10 minutes the same day (`aipb channel test <id>`).

Cron runs every 10 minutes (:04, :14 ...); the brief itself is once a day, the other runs do nothing.

## 4. Tell the user how to change or remove it

- Change time(s), days, parts, city, units, channel, AI on/off, calendar address: just ask me (`config.env`; the calendar
  address is in the secrets folder). Applies from the next brief.
- Remove: `aipb uninstall daily-brief --data delete`. If they gave a secret calendar link, suggest resetting
  it in the calendar settings if they no longer trust this server with it.

Record any problem you had to solve in the knowledge base (manager skill).
