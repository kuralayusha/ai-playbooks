# Install: Self-check (the watcher of the watchers)

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` below means the folder the user downloaded (it contains `core/` and `playbooks/`).
Ask questions in the format of the manager skill ("Talking to the user"): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

Read and follow `core/INSTALL.md` from the same tag as this file (in the URL you were given, replace
`playbooks/self-check/INSTALL.md` with `core/INSTALL.md`). If the core is already installed, run
`aipb preflight --json` and work through any finding. Come back here when it says so.
Self-check needs at least one working channel: `aipb channel list`. If none, set one up first
(`<root>/core/skill/references/channels.md`), ending with a test message the user confirms.

## 1. Explain what will happen

Say this in your own words, short:

> The other playbooks watch your websites and server. Nobody watches them. This one does. Once a day,
> quietly, it checks that the assistant itself still works: that messages can still reach you, that
> cron (the server's alarm clock) is running, that Claude is still logged in, that the disk is not
> full, and that every playbook has actually run on time. If something broke silently, you hear about it.
> It stays quiet otherwise, apart from one short "all good" note a month, so silence never leaves you
> wondering.
> Example: your Claude login expires in March. Without this, your alerts just lose their AI
> explanation and nobody notices. With it, the next morning you get: "Claude can no longer answer by
> itself. Run `claude` once to log in again."

Then say plainly what it really is (the `pitch` in `playbook.json`: a small script that checks once a day
and tells you only when something is wrong, nothing more) and show 3-4 examples of what they can ask for
(`customize` in `playbook.json`), for example: "check at 8 in the morning", "warn me at 80% disk instead of
90%", "no monthly all-good note", "add an outside heartbeat". Say: **anything here can be changed later by
just asking.** Settings are changed in config. A wish that needs new behaviour is a small change to the
script ("custom code"): say it will be marked as customized and kept across updates.
Say in one plain sentence: every message goes to EVERY channel they select, so pick channels they will
actually see.
Why it matters (say it, it is the reason to recommend this one first): it is part of the recommended
starter set, because it notices when the Claude login expires or a channel stops working, and its optional
outside heartbeat tells you when the whole server died. Without it, those failures stay silent.

Be honest about three things:
- **It uses no AI to write its messages.** The only AI contact is one fixed "reply OK" call per day to
  prove the login works (it counts as 1 of the daily AI calls). No data of yours is sent.
- **It cannot detect that the whole server died.** Nothing running on a dead server can send a message
  (DESIGN.md §13). Only an outside service can notice the silence: see the heartbeat question below.
- It changes nothing on the server (autonomy 0). It only reports.

## 2. Ask the questions

**Delivery step (where messages go; read `<root>/core/skill/references/delivery.md`).** Run `aipb channel list`; ask which to use, several allowed
(`telegram,email`). Recommend the channel the user reads fastest.

**When the daily check runs (CHECK_TIME, default 06:23, server time).**

```
At what time of day should I do the daily check?

Option A: 06:23 (recommended)
  What happens: a quiet early hour, shortly before you wake. If the server was off then, the check
  simply runs when it is back (the same day).
  Example: a problem that appeared overnight is waiting for you with your morning coffee.
Option B: another time, e.g. 18:00
  What happens: same check, different hour.
  Example: you want bad news after work, not before it.
Why A: it is quiet and you see problems at the start of the day.   Change it any time by telling me.
```

**Monthly "all good" note (MONTHLY_OK, default on).**

```
Do you want one short "all good" note a month?

Option A: on (recommended)
  What happens: if nothing was wrong, you get one note a month with a few numbers (disk, playbooks).
  Example: on the 1st you read "SELF-CHECK: all good". If that note ever stops coming, you know to look.
Option B: off
  What happens: complete silence unless something is wrong.
  Example: you never hear from it for a year and cannot tell whether it works or died.
Why A: silence should never be ambiguous.   You can change this later by telling me.
```

**Heartbeat (HEARTBEAT_URL, optional, secret).** Explain honestly:

```
Do you want an outside service to notice if this whole server dies?

Option A: yes, with a free healthchecks.io account (recommended if the server matters to you)
  What happens: every 10 minutes this server "pings" a secret web address. If the pings stop for
  ~15 minutes, healthchecks.io sends YOU a message (email or Telegram). It runs outside, so it
  still works when the server, its power or its network is gone.
  Example: your hosting provider reboots the machine and it never comes back. Nobody here can tell
  you, but at 03:15 healthchecks.io does.
  Cost/tradeoff: you need an account at an outside service (free tier is enough, up to 20 checks). That
  service learns that your server exists and when it is up. Nothing else is sent.
Option B: no
  What happens: a dead server stays silent until you notice yourself.
  Example: the site is down all weekend and you find out on Monday.
Why A: it is the only protection against total failure.   You can add or remove it later by telling me.
```

If yes: open `<root>/core/guides/heartbeat.md` and walk the user through it (create the check with a
10-minute period and 5-minute grace). The ping address is a secret (anyone with it can fake
"alive"), so never ask for it in the chat unless they choose to. After install:
`aipb secret set self-check HEARTBEAT_URL` (the user runs it in a second terminal, hidden input).

**Disk warning (DISK_WARN_PERCENT, default 90)** and **Claude login test (AI_TEST, default on)**: keep
the defaults; mention them. AI_TEST=off skips the daily "reply OK" call (the login is then not watched).

## 3. Install

Write the answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/self-check-answers.env`:

```
CHECK_TIME=06:23
MONTHLY_OK=on
```

Then:

```
aipb install <release>/playbooks/self-check --answers /tmp/self-check-answers.env
rm /tmp/self-check-answers.env
aipb delivery route set self-check --mode on --channels <the channel(s) from the delivery step>
aipb run self-check
aipb status self-check
```

The first run does the whole check at once. Read `<root>/playbooks/self-check/logs/run.log`: lines
`note:` (what was checked) and `PROBLEM [key]`. The user should receive "SELF-CHECK: installed and
working", or the problem list; also possibly "Self-check: channel test" (a real test message, sent once
per channel that was not used for 30 days). Confirm they arrived.
- rc=1 → a setting is wrong; the log says which (`<root>/playbooks/self-check/config.env`).
- rc=2 → a message could not be delivered; it is retried every 10 minutes. See `<root>/logs/notify.log`
  and `aipb channel test <id>`.
- A problem was found: explain it in plain words and offer to fix it now (that is what it is for).

If the user wants the heartbeat, now run `aipb secret set self-check HEARTBEAT_URL` with them, then
`aipb run self-check` and check in healthchecks.io that the check turned green.

Cron runs it every 10 minutes (offset to :03, :13 ...); the real check happens once a day, the other
runs only send the heartbeat and retry an undelivered message. That is normal and costs almost nothing.

## 4. Tell the user how to change or remove it

- Change time, channels, monthly note, disk limit, heartbeat: just ask me (`config.env`; the heartbeat
  address is in the secrets folder). Applies from the next run.
- Remove: `aipb uninstall self-check`. If the heartbeat was on, remind them to delete the check at
  healthchecks.io too, or it will report the server as dead.

Record any problem you had to solve during install in the knowledge base (manager skill).
