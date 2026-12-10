# Install: Reminders

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` below means the folder the user downloaded (it contains `core/` and `playbooks/`).
Ask questions in the format of the manager skill ("Talking to the user"): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

Read and follow `core/INSTALL.md` from the same tag as this file (in the URL you were given, replace
`playbooks/reminders/INSTALL.md` with `core/INSTALL.md`). If the core is already installed, run
`aipb preflight --json` and work through any finding. Come back here when it says so.
Reminders need at least one working channel: `aipb channel list`. If none, set one up first
(`<root>/core/skill/references/channels.md`), ending with a test message the user confirms. A phone channel
(Telegram, ntfy) is the natural fit: a reminder should reach you where you are.

Also check the timezone, because every reminder time is read in it: `aipb preflight --json` shows
`facts.timezone`. Say it back to the user ("I will read times as Europe/Berlin time, correct?"). If it is
wrong, change `TIMEZONE=` in `<root>/config/core.env` (a name like `Europe/Berlin`, not `CET`) after they agree.

## 1. Explain what will happen

Say this in your own words, short:

> In plain words: you tell me "remind me ..." and your server sends that text to your phone or inbox at
> the exact time. It is just a small list plus a check every minute; nothing smart runs on the server.
> Examples: "remind me in 90 minutes to take the laundry out"; "every weekday at 7 take my pills"; "on
> the 1st of every month, pay the rent"; "snooze that one by an hour". Anything here can be changed later by
> just asking me. Every reminder goes to EVERY channel you select, so two channels means one copy on each.
>
> In detail: from now on you can tell me, in any Claude Code session on this server: "remind me to call the dentist
> tomorrow at 9". I turn that into an exact time, say it back to you ("So: Tuesday 8 Dec, 09:00 Berlin
> time, right?") and only then save it. Every minute the server checks the list, and at the time you
> get a message on your phone. It can repeat (every day, every weekday, every month ...).
> Example: you are in the middle of work, say "remind me in 90 minutes to take the laundry out", and
> 90 minutes later your phone buzzes with exactly that.

Be honest about three things:
- **No AI runs by itself.** The assistant only helps you in the session (turning words into a time). The
  server's check each minute is plain code and sends nothing to an AI provider.
- **If the server is off at the time**, the reminder is not lost: it goes out as soon as the server is
  back, worded "overdue by 2 h". If you use the whole-server heartbeat in self-check, you also learn
  about that. Reminders are not for life-or-death timing: a dead server or phone in silent mode can miss them.
- **Reminders are stored on this server** in a small file, without encryption, until delivered; the
  text goes to your channel provider (Telegram, ntfy, email) when it is sent. Don't put passwords in one.

## 2. Ask the questions

**Delivery step (where reminders go; read `<root>/core/skill/references/delivery.md`).** Run `aipb channel list`; ask which to use. One channel is
enough. Every reminder is sent to EVERY channel listed (two channels = a copy on each, which suits "phone
and email"); it counts as delivered when at least one accepted it, and a channel that was down at that moment
does not get a late copy. Recommend the channel the user reads fastest.

**Snooze line (SNOOZE_HINT, default on).**

```
Should each reminder end with a line about how to snooze it?

Option A: on (recommended)
  What happens: under the reminder you read "To snooze: tell the assistant in a session, or run
  `aipb remind snooze 3f9a1c 60`".
  Example: the laundry reminder comes while you are busy; later in a session you say "snooze the laundry
  one by an hour" and it comes again.
Option B: off
  What happens: just the reminder.
  Example: you only ever tick things off and never postpone.
Why A: the id is hard to guess later, and the line costs one line.   You can change this any time by telling me.
```

Quiet hours: if the core has quiet hours set up, reminders respect them like every other info message
(outside your hours they wait for the morning). Mention this once, so a 3 a.m. reminder arriving at 7 is no surprise.

## 3. Install and test

Write the answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/reminders-answers.env`:

```
SNOOZE_HINT=on
```

Then, as a real end-to-end test with the user (it should arrive within about two minutes):

```
aipb install <release>/playbooks/reminders --answers /tmp/reminders-answers.env
rm /tmp/reminders-answers.env
aipb delivery route set reminders --mode on --channels <the channel(s) from the delivery step>
aipb remind add "Reminders work" --in 2m
aipb remind list
aipb status reminders
```

Confirm the message arrived, titled "Reminders work". Cron runs the playbook every minute; you can also
run `aipb run reminders` by hand. Read `<root>/playbooks/reminders/logs/run.log` on trouble:
- rc=1 → a setting is wrong; the log says which (`<root>/playbooks/reminders/config.env`).
- rc=2 → no channel accepted the message. It is retried every minute and goes out as soon as it works
  (then marked "overdue"). See `<root>/logs/notify.log` and `aipb channel test <id>`.
- Nothing arrives and no error → `aipb doctor` (is the schedule in the crontab?), then `aipb remind list`.

## 4. Show the user how to use it

Tell them how: just say it in a session ("remind me ..."). Mention that you always repeat the exact time
back and wait for a yes, because a misunderstood "Friday" would be a missed reminder. The rules you follow
are in `<root>/playbooks/reminders/code/SKILL.md`. Mention that the list can be seen any time
("what reminders do I have?") and that daily-brief, if installed, will include today's reminders.

## 5. Tell the user how to change or remove it

- Change channels or the snooze line: just ask me (`config.env`). Applies from the next minute.
- Remove: `aipb uninstall reminders --data delete|archive`. Pending reminders live outside the playbook's
  folder, so removing the playbook ASKS: ask the user (as in the manager skill), do not choose for them.
  `delete` drops them; `archive` leaves a `.tar.gz` copy in their home folder. With no pending reminders
  no question is needed. `aipb uninstall --all` asks the same and then removes everything.

Record any problem you had to solve during install in the knowledge base (manager skill).
