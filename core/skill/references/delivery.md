# Delivery: where messages go, whether, and when

Every playbook that sends messages has a **route**; the user can also combine messages from several playbooks into
a **bundle**. All of it is in `<root>/config/delivery.json`; you change it with `aipb delivery ...` (it checks the
channel exists, the times are valid and the sections exist). Read this at install time (the "delivery step") and
whenever the user says "send X to Y", "at 8 instead", "put these in one message", "stop notifying me about Z".

## The delivery step (every INSTALL.md points here)

Ask in this order, one at a time, in the standard option format (SKILL.md → Talking to the user), with a concrete
example per option and your recommendation:

1. **Notifications at all?** `on` (send to my channels) · `ask` (nothing is pushed; I ask you when I want to know) ·
   `off` (never). For an alert playbook (`kind: alert` in `aipb catalog --json`) say what `off` costs: "If the
   server goes down, you will not be told; `aipb status` still shows it." Respect the answer.
2. **Which channel(s)?** `aipb channel list`. None set up: `references/channels.md`, ending with a test message the
   user confirms. Several channels = a copy on each. Recommend the one they read fastest.
3. **When or how often?** Alerts go at once. For a report (`kind: report`) the playbook has its own times (see its
   INSTALL.md); to get it *inside a bundle* instead, use step 4.
4. **Alone or together?** `aipb delivery show` lists the routes and bundles. If another message already goes to the
   same channel at about the same time, offer one message: "Two messages arrive around 08:00. Want one, with both
   parts?" Never force it. A bundle needs sections: `aipb sections list`.

Then set it: `aipb delivery route set <playbook> --mode on --channels telegram[,email]` (or `--mode ask|off`).
Print any `note:` lines the command gives to the user in plain words. End the step with this box (own words):

> You can change all of this later by telling me, for example: "send the server alerts to Discord", "move the
> morning message to 07:30", "put yesterday's diary and the server status in one message", "put the server part
> first", "no more messages from uptime".

## Bundles

A bundle is one message built from sections (`<playbook>:<section>`; `<playbook>:status` is every playbook's
one-line status; others are declared in the playbook's `digest_sections`).

| The user says | You run |
|---|---|
| "send me yesterday's diary and server status at 8, on Discord" | `aipb delivery bundle set morning --title "Morning" --channels discord --times 08:00 --members diary:yesterday,server-watch:status` |
| "add my reminders to it" | `aipb delivery bundle add morning reminders:upcoming` |
| "put the server part first" | `aipb delivery bundle move morning server-watch:status 1` |
| "take notes out" | `aipb delivery bundle remove-member morning notes:recent` |
| "every 3 hours from 8 to 20" | `... bundle set <id> ... --every-hours 3 --from 08:00 --to 20:00` (not with `--times`) |
| "weekdays only" | `--days weekdays` (`weekends`, `daily`, or `mon,wed,fri`) |
| "send even when there is nothing new" | `--send-empty` (default: an empty bundle is skipped) |
| "pause it" / "remove it" | `bundle off <id>` / `bundle rm <id>` |
| "what would it look like?" | `aipb delivery bundle preview <id>` (builds it, sends nothing) |

`bundle set` replaces channels, times and members you pass; the title and the members stay if you leave them out.
The core job that sends bundles (`core-bundles`, every 5 minutes) exists only while an enabled bundle does.

Behaviour to tell the user when it matters: a section that fails is named in the message and the rest still goes;
a bundle longer than the channel allows (Discord 2000 characters, Telegram 4096) is cut between sections into
numbered messages; a time missed because the server was off is sent late, until the next time of the bundle (the
last one until midnight); a time inside quiet hours is held and arrives when they end.

## Lifecycle

- **Uninstall a playbook:** its route and its places in bundles go with it (the command says what it removed). A
  bundle left with no sections is removed. Tell the user.
- **Remove a channel:** `aipb channel remove <id>` refuses while a route or bundle still uses it and lists them.
  Ask: move them to another channel (`route set` / `bundle set`), or `--detach` (what only used that channel is
  switched off, and you say which).
- **Doctor:** `aipb doctor` reports an installed playbook with no route yet. Run the delivery step for it.

## Not covered

Per-severity routing (one channel for warnings, another for critical) does not exist; a route has one channel list.
Section commands are read-only text; they never send. A new kind of section is custom code in the playbook's
`run.py --section <id>` (say so and keep it small).
