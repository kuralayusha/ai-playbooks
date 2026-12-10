# Install: Diary

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` is the folder the user downloaded (it contains `core/` and `playbooks/`). Ask questions in the format
of the manager skill ("Talking to the user"): what happens, a concrete example per option, your recommendation, how
to change it later.

## 0. Make sure the core is installed

Read and follow `core/INSTALL.md` from the same tag as this file. If the core is installed, run
`aipb preflight --json` and work through any finding. The diary needs core 0.4.0 or newer (`aipb version`).
Check the timezone, because every time is read in it: `aipb preflight --json` shows `facts.timezone`. Say it back
("I will read your times as Europe/Berlin time, right?"); if wrong, fix `TIMEZONE=` in `<root>/config/core.env`
(a name like `Europe/Berlin`) after they agree. No channel is needed unless they want a summary (step 3).

## 1. Explain what will happen

> In plain words: you tell me what you did, in your own words, in any session on this server, and I write it
> into a day log. Examples: "got up at 9, gym 11 to 12:30"; "worked two hours, took a 15 minute break"; "had an
> idea about the logo". If you give a time I use it; if you only give lengths I work the times out and mark them
> with ~; if there is no time it is saved as something that happened that day. Anything can be changed later by
> asking me.
>
> In detail: a small program on your server stores the entries in a file. I only turn your words into exact times
> and entries. No AI runs by itself, and nothing leaves the server. Other tools (like notes) can add lines to the
> same log, and you can have a summary of yesterday sent to you.

Be honest about three things: **the log is stored unencrypted** on this server (anyone with access to your account
can read it; do not put passwords in it); **times I work out are guesses** and are marked; **it is not a health
tracker**: there is no sleep, mood or health data, by design.

## 2. Ask the questions

**When a day starts (DAY_START, default 05:00).**

```
At what time should a new day start? (what you log after midnight but before that belongs to the day before)

Option A: 05:00 (recommended)
  What happens: a 00:30 entry counts for yesterday evening; at 05:00 the old day closes by itself.
  Example: you code until 01:00; it is still "Tuesday" in your diary.
Option B: another time, e.g. 03:00 or 00:00
  Example: you go to bed at 22:00 and get up at 04:00; 04:00 would suit you better.
Why A: most people are asleep at 05:00.   You can change this any time by telling me.
```

**Who may write into the log (ACCEPT_SOURCES, default `user,notes,reminders`).** Say: "what you tell me always goes
in; notes and reminders can add a line when they happen. Other tools are skipped unless you allow them (`*` allows
all)." **Your categories (CATEGORIES).** Show the default list (work, coding, learning, sport, meals, social, errands,
travel, leisure, chores, idea, thought, plan, other) and ask if they want to add or drop any. **Keeping entries
(RETENTION_DAYS, default empty = forever).**

```
Should old entries be deleted by themselves?

Option A: keep everything (recommended for a diary)
  Example: in a year you can still look up "when did I start the redesign?".
Option B: delete months older than N days, e.g. 365
  Example: you only want the recent past kept on the server.
You can export everything to a file any time (`aipb diary export`) and delete on request.
```

## 3. Install and test

Write the answers (KEY=VALUE per line, no quotes), e.g. `/tmp/diary-answers.env`:

```
DAY_START=05:00
ACCEPT_SOURCES=user,notes,reminders
RETENTION_DAYS=
```

```
aipb install <release>/playbooks/diary --answers /tmp/diary-answers.env
rm /tmp/diary-answers.env
aipb diary add "Diary works" --start <the time now, HH:MM>
aipb diary show
aipb status diary
```

The diary sends nothing by itself, so there is no route to set. Then ask whether they want a summary:

```
Do you want a summary of your day sent to you?

Option A: yes, yesterday's summary every morning at 08:00 (recommended if you will read it)
  Example: at 08:00 your phone shows "Yesterday: 11:00-12:30 Gym, ... Time: work 4 h".
Option B: not now
  Example: you just want the log; you ask me "what did I do on Monday?" when you want it.
```

For A follow `<root>/core/skill/references/delivery.md` (which channel? at what time? alone, or together with other
parts such as the server status or your reminders?), e.g.
`aipb delivery bundle set morning --title "Morning" --channels telegram --times 08:00 --members diary:yesterday`
and show `aipb delivery bundle preview morning`. Ask only; do not set a channel up without a yes.
The daily brief (`daily-brief`) sends its own message and cannot take extra parts: never offer to add the diary to
it. If it is installed, say that the diary summary arrives as a second message.

Check: `aipb doctor`; read `<root>/playbooks/diary/logs/run.log` on trouble (rc=1 = the log cannot be read;
rc=2 = entries from other tools are queued and could not be written yet).

## 4. Show the user how to use it

Tell them: just say what you did, any time. Explain the `~` and "no time". Mention they can ask "what did I do on
Monday?", "when did I last go to the gym?", "change the gym to 11:30", "close the day". The rules you follow are in
`<root>/playbooks/diary/code/SKILL.md`.

## 5. Change or remove

- Change: day start, sources, categories, retention, the summary (time, channel, parts): just ask me.
- Remove: `aipb uninstall diary --data delete|archive`. The log lives outside the playbook folder, so removing asks:
  ask the user (manager skill), do not choose. `delete` drops the log; `archive` leaves a `.tar.gz` in their home
  folder. Its place in any bundle goes away by itself (the command says so). `aipb uninstall --all` asks the same.

Record any problem you had to solve in the knowledge base (manager skill).
