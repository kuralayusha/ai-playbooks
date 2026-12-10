# Diary

Tell the assistant about your day. It fills a day log; nothing else is needed.

```
You:      Got up at 9, went to the gym 11 to 12:30, then worked for two hours, took a 15 minute break,
          and called mum in the evening. Had a thought about the logo too.
Claude:   Saved for Wed 9 Dec:
            09:00        Got up
            11:00-12:30  Gym (sport)
            12:30-14:30  Worked (work)          ~ worked out from "two hours"
            ~14:30-14:45 Break
            evening      Called mum (social)
            (no time)    Thought about the logo (thought)
          ~ = I worked these times out, they are not stated. Anything wrong?
```

- **Your times are used as they are.** A range ("11 to 12:30") is a range, one time is one time. When you only
  give lengths ("an hour", "then 15 minutes", "two hours later") the assistant chains them from the entry before and
  marks them `~`. With no time at all, the entry belongs to the day and is shown as "no time". "Evening" stays
  "evening"; it is never turned into a made-up clock time.
- **The day starts when you say** (default 05:00): what you log at 00:30 still belongs to yesterday. A day closes
  when you tell the assistant you are done, or at that time by itself. Closing never locks anything.
- **Other skills can write into it.** Take a note and it appears in the log with the time and a pointer back to
  the note (the `notes` playbook does this).
- **Summaries are optional.** "Yesterday" and "today so far" are text blocks you can put into a morning message,
  together with other parts (server status, reminders): see `aipb delivery` (core/skill/references/delivery.md).
- **Honest about guesses, silent about gaps.** An empty stretch stays empty; a day with nothing says "Nothing
  logged". No nagging when you are quiet for days.
- **Your data, on your server.** `aipb diary export` writes everything to a file; `aipb diary purge` deletes (it
  asks first); a retention setting can delete old months by itself. No AI at run time, nothing leaves the server.
- **Not a health tracker.** No sleep, mood or health categories and no health-data sources, by design.
- Commands for you or the assistant: `aipb diary add|edit|cancel|show|report|find|close|categories|export|purge`.

## What you can change

Each of these is one sentence to the assistant: when the day starts, which sources may write into the log, your
own categories, how long to keep entries, and what goes into the summary and where (the delivery step).

**Install:** open Claude Code on your server and say:

```
Install the diary playbook from https://github.com/kuralayusha/ai-playbooks
```

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.4.0+. Claude Code is used only in your session.
