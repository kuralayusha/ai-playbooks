# Reminders

Say it in a Claude Code session, get it on time, on your phone.

```
You:      Remind me tomorrow at 9 to call the dentist.
Claude:   So: Tuesday 8 Dec, 09:00 Berlin time, "Call the dentist". Right?
You:      Yes.
...
ℹ️ Call the dentist
   Due Tue 8 Dec 2026, 09:00 CET.
   To snooze: tell the assistant in a session, or run `aipb remind snooze 3f9a1c 60`.

ℹ️ Take the laundry out
   It was due Tue 8 Dec 2026, 09:00 CET (overdue by 2 h).      (the server was off)
```

- **Exact, confirmed times.** The assistant turns your words into an explicit time and says it back with
  the weekday and your timezone before saving, so "Friday" can't silently become the wrong Friday. The
  code itself never guesses dates.
- **Once or repeating:** daily, weekly, monthly (the 31st becomes the last day in short months), weekdays,
  or every N minutes/hours/days. Daylight saving changes never move a 09:00 reminder.
- **Doesn't get lost:** if the server was off, or no channel worked, the reminder goes out as soon as it
  can, once, saying how late it is. It is retried every minute until a channel accepts it.
- **Respects quiet hours** like every other message. Every reminder goes to every channel you selected.
- **No AI at run time**, nothing sent anywhere except your own channel. Autonomy 0.
- Commands for you or the assistant: `aipb remind add|list|rm|snooze`.
- Removing the playbook asks what to do with pending reminders (delete or keep a copy).

## What you can change

Each of these is one sentence to the assistant:

- **Where it goes:** one or several channels (each reminder goes to all of them).
- **When:** once, daily, weekdays, weekly, monthly, or every N minutes/hours/days; snooze or move any reminder.
- **The snooze line:** on or off (`SNOOZE_HINT`).
- **Language and wording:** `LANGUAGE` in `core.env` (times, repeat words and the lines in your language); your
  own words for any line in `messages.json`.
- **Something new** (only inside working hours, a checklist inside a reminder): a small code change.

**Install:** open Claude Code on your server and say: *"Install the reminders playbook from
`<release>/playbooks/reminders` (read its INSTALL.md)."*

**Honest limits:** reminders are only as reliable as your server, your phone and its silent mode; use a
proper alarm for anything that must not be missed. Reminders are stored unencrypted on the server.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+, one configured channel. Claude Code is
used only in your session.
