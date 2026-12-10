# Install: Weekly review

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/weekly-review/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/weekly-review/`.

## 1. Explain what will happen

Say this in your own words, short:

> Once a week, by default on Sunday evening, you get one message: which problems came up on your server this
> week and how long each lasted, what the alerts said about the cause, what each of your other helpers caught,
> what is still open, and what is about to run out in the next 30 days, plus a short list of things to look at.
> A calm week gets a short "quiet week" message. It also keeps a small record of past problems so you can ask me
> later, "why did the site go down 3 times last month?" and I answer from that record.
> It only reads what your other helpers already recorded. It fixes nothing and sends nothing but this message.

Then say what it really is, in plain words (its `pitch` in `playbook.json`). Give 3-4 examples from its
`customize` list. Add: "Anything here can be changed later by just asking me." Say which examples are small code
changes (marked "custom code").

Honest limits (say them plainly):
- It can only report problems that your other helpers record as incidents (server-watch and backup-guard do;
  the `uptime` playbook keeps its own alerts and is not included yet).
- It starts watching when installed. The first review comes at the next scheduled time, and resolved incidents that core
  recorded before that are included (older ones do not exist).
- Short problems are covered too: core keeps a record of resolved incidents (12 weeks by default,
  `INCIDENT_HISTORY_WEEKS` in core.env), so a problem that starts and ends between two checks still shows up, with
  exact times. A problem you were never alerted about (it cleared before the alert went out) is not recorded.
- The reminders you set with me are listed in "ending in the next 30 days". Dates from expiry-watch are not
  shared with it yet; it says so in the message.

## 2. Check

`<aipb> preflight --json`. Also `<aipb> status --json`: which playbooks are installed. If none of server-watch or
backup-guard is installed, say that the review will mostly be quiet until one is, and offer to install it.

## 3. Ask the questions

**Delivery step (where it goes; read `<root>/core/skill/references/delivery.md`).** `<aipb> channel list`; if none, set one up first (manager skill,
`references/channels.md`). Recommend the channel they read on a Sunday evening (e.g. telegram or email).

**When (REVIEW_DAY default sunday, REVIEW_TIME default 18:00).**

```
Option A: Sunday 18:00 (recommended)
  What happens: one message at the end of the week covering the last 7 days.
  Example: Sunday 6 Dec 18:00 covers Sunday 29 Nov 18:00 to Sunday 6 Dec 18:00.
Option B: another day and time, e.g. friday 17:00
  What happens: the same message, at the end of your work week.
  Example: "Friday 17:00" so you see problems before the weekend.
Quiet hours: if the time falls inside your quiet hours (aipb quiet show), it waits until they end and is sent
  once. Up to 2 days late; after that that week is skipped.
Why A: most people have time to read it, and the week is complete.   Change it any time by telling me.
```

**How long to remember (KEEP_WEEKS, default 8).** This is what "what happened last month?" is answered from.

```
Option A: 8 weeks (recommended)
  What happens: for each problem it saw, a short record is kept for 8 weeks: title, which helper, when it
  opened and closed, and the first 300 characters of the alert (secrets and token-like text are masked).
  A few dozen KB at most. Nothing else is kept.
  Example: in early January you can still ask about the problems of mid-November.
Option B: more (up to 52), e.g. 26
  What happens: same records, kept for half a year. Still small.
  Example: "how often did the disk fill up since summer?"
Option C: 2 (the minimum)
  What happens: only enough for the weekly review itself. Questions about last month cannot be answered.
Why A: covers "last month" with room; it is not a full history and it stays small.   Change it any time by telling me.
```

**AI read (REVIEW_AI, default off).**

```
Option A: off (recommended to start)
  What happens: the review is built by fixed rules. Nothing leaves the server except the message.
  Example: you read the plain lists yourself.
Option B: on
  What happens: one AI call per review (counts toward the daily AI limit). The AI gets the incident titles,
  durations, which helper reported them, the first 300 masked characters of each alert, counts, status lines and
  reminder titles due in the next 30 days. It writes up to 6 lines labelled "unverified" on top of the facts. If
  the AI fails, the same facts go out without it and the message says so. Never in a quiet week.
  Example: "Disk was the story: it filled twice, both times after the Sunday backup."
Privacy tradeoff: masking removes passwords, keys and tokens, not names, hostnames or reminder text.
Why A: it works fully without it.   Change it any time by telling me.
```

## 4. Install and test

Write answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/weekly-review-answers.env`:

```
REVIEW_DAY=sunday
REVIEW_TIME=18:00
KEEP_WEEKS=8
REVIEW_AI=off
```

Then:

```
<aipb> install <rel>/playbooks/weekly-review --answers /tmp/weekly-review-answers.env
rm /tmp/weekly-review-answers.env
aipb delivery route set weekly-review --mode on --channels <the channel(s) from the delivery step>
<aipb> run weekly-review
<aipb> status weekly-review
python3 <root>/playbooks/weekly-review/code/run.py send-now
```

`run` only starts watching (no message, by design). `send-now` sends a review for the last 7 days so the user
sees what it looks like (mostly empty at first: say so); confirm they received it. If the route is wrong (`aipb delivery show`)
the log says so (rc=1); rc=2 means delivery failed and is retried (`<aipb> channel test <id>`).

## 5. Tell the user how to change or remove it

- Change day, time, history length, channel, AI on/off: just ask me (`config.env`). Applies from the next run.
- Ask me about the past any time ("why did the site go down 3 times last month?"); I look it up with a read-only
  command and explain it. I say how far back the record reaches.
- Remove: `<aipb> uninstall weekly-review --data delete`. That also removes the recorded history.

Delete the download: `rm -rf <work>`. Record any problem you had to solve in the knowledge base (manager skill).
