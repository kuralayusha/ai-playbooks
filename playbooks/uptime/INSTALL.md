# Install: Uptime alerts

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` below means the folder the user downloaded (it contains `core/` and `playbooks/`).
Ask questions in the format of the manager skill ("Talking to the user"): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

1. Run `aipb preflight --json`. If `aipb` is not found, use `python3 <release>/core/bin/aipb preflight --json`.
2. Work through every finding as a to-do list: try its `auto`/`agent` remedy (ask before changing the
   system), then offer the `human` step with its guide. Only if that fails, tell the user what they lose
   (`without`). Check `<root>/knowledge/INDEX.md` first if the core already exists.
3. If core is not installed: `aipb init --scope system` when running as root, otherwise
   `aipb init --scope user`. It is idempotent; if it reports a half-finished install, just run it again.

## 1. Explain what this is and what will happen

First, in plain words (use `pitch` from `playbook.json`): a small script that checks the user's websites
every minute and messages them when one stops answering. Nothing more. Then show 3-4 of the `customize`
examples, e.g. "alert after 5 failed checks instead of 3", "treat 401 as working for my API", "pause until
Monday". Say: **anything here can be changed later by just asking.** Examples marked "custom code" are a
small change to the script; it will be marked as customized and kept across updates.

Then say this in your own words, short:

> Every minute, your server will open each address you give me, like a visitor would. If one fails
> several times in a row, you get a message: what failed, since when, and the error in plain words.
> While it stays down you get a reminder (after an hour, then less often), and a message when it is back, with how
> long it was down. One message per change, no spam.
> Example: your shop's API crashes at 03:10. At about 03:13 your phone shows "api.myshop.com is down –
> server answered 502". At 03:40 you get "RESOLVED: api.myshop.com is down (after 30 min)".

Then the honest limit: **this server cannot tell you that it itself died.** If the whole server goes
offline (power, provider, network), nothing runs here to send the alert. If the user cares about that,
suggest a free external check of this server (any outside uptime service pinging one of the addresses).

## 2. Ask the questions

**Addresses to watch (TARGETS, required).** Comma-separated. Tips to share:
- Use the address that proves the service really works: e.g. `https://api.example.com/health` rather
  than only the home page.
- Addresses without `https://` get it added. Passwords or keys in the address (`?key=...`) stay on
  the server: messages, logs and the AI only see `?key=…`.

Check each one quickly (`curl -sS -o /dev/null -w '%{http_code}\n' <url>`); if one fails right now,
tell the user before installing, it would alert within minutes.

**Delivery step (where alerts go; read `<root>/core/skill/references/delivery.md`).** Run `aipb channel list`.
- If one or more channels are configured, ask which to use (several = comma-separated, e.g.
  `telegram,email`).
- If none is configured, read `<root>/core/skill/references/channels.md` and set one up with the user
  first (it ends with a test message the user must confirm).
- Recommend two channels for alerts if the user has them (phone push + email), so one broken channel
  does not hide an outage.
- Tell the user in one sentence: every message goes to EVERY channel selected here (not just the first);
  choosing which channel gets which kind of message is not supported, so all selected channels get all
  of them.

**When to alert (FAILURES_BEFORE_ALERT, default 3).** Ask like this:

```
After how many failed checks in a row should I alert you? (one check per minute)

Option A — 3 (recommended)
  What happens: you hear about it after ~3 minutes of real downtime.
  Example: a 1-minute hiccup during a deploy → no message. A crash → message at ~3 minutes.
Option B — 1
  What happens: alert on the first failure.
  Example: every short network blip or restart wakes you up, even if it fixed itself.
Option C — 10
  What happens: alert after ~10 minutes.
  Example: good for a personal blog where a few minutes don't matter.
Why A: fast enough for real outages, quiet for blips.   You can change this later by telling me.
```

**Keep a history? (HISTORY, default none).**

```
Should I keep a record of every check?

Option A — none (recommended)
  What happens: only the current state is kept. Alerts work the same.
  Example: you get "is down" and "RESOLVED" messages, but can't ask "how fast was my API last week?".
Option B — summary
  What happens: one small line per check (time, address, ok, HTTP status, response time), kept 30 days.
  Example: later you can ask me "how often was the shop down in March?" or "is it getting slower?".
  Size: about 150 KB per address per day, capped at 50 MB.
Why A: nothing to store or clean up. Choose B if you want answers about the past.
```

(`full` also exists: like summary plus the error text of failed checks.)

**AI diagnosis (AI_DIAGNOSIS, default on).**

```
When something goes down, should the alert include a short AI guess at the cause?

Option A — on (recommended if Claude Code works from cron here)
  What happens: once per outage (not every minute), the failure details go to Anthropic through
  Claude Code, and a few lines like "most likely the app process stopped; check X" are added under
  "AI diagnosis (unverified)". It never delays or blocks the alert: if the AI is slow or fails, the
  alert goes out without it. It only writes text; it never changes anything on the server.
  Sent: the address (without passwords or ?key values), the error, HTTP status, response time.
Option B — off
  What happens: alerts contain only the facts.
Why A: it often saves the first minutes of guessing.   You can switch it any time.
```

If the user picks on, run `aipb ai-test`. If it fails, follow its `agent` hint; if it still fails, keep
`on` (it starts working once Claude Code works) but tell the user alerts arrive without the diagnosis
until then.

Keep the rest at defaults unless the user asks; mention they exist: TIMEOUT_SECONDS=10 (wait per check),
EXPECT_STATUS=200-399 (which HTTP answers count as working), KEYWORD (text the page must contain,
catches error pages that still answer 200), REMIND_EVERY_MINUTES=60 (0 = no reminders).

## 3. Install

Write the answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/uptime-answers.env`:

```
TARGETS=https://myshop.com,https://api.myshop.com/health
FAILURES_BEFORE_ALERT=3
HISTORY=none
AI_DIAGNOSIS=on
```

Then:

```
aipb install <release>/playbooks/uptime --answers /tmp/uptime-answers.env
rm /tmp/uptime-answers.env
aipb delivery route set uptime --mode on --channels <the channel(s) from the delivery step>
aipb run uptime
aipb status uptime
```

Read `<root>/playbooks/uptime/logs/run.log`: one line per address, `UP` or `FAIL` with the reason.
Show the user the result in plain words ("all 2 addresses answer, in 120 ms and 340 ms").
- rc=1 → a setting is wrong; the log says which. Fix `<root>/playbooks/uptime/config.env`, run again.
- rc=2 → a notification could not be delivered; check `<root>/logs/notify.log` and the channel
  (`aipb channel test <id>`).
- An address fails although it works in a browser → see "False alarms" in this playbook's SKILL.md.

From now on it runs every minute by itself; nothing else to do.

## 4. Tell the user how to change or remove it

- Change anything (addresses, threshold, AI on/off, reminders): just ask me. Settings live in
  `<root>/playbooks/uptime/config.env` and apply from the next minute.
- Pause (e.g. during maintenance): ask me; I set `PAUSED_UNTIL` in config.env to a date or `forever`.
- Remove: `aipb uninstall uptime` (with history: `--data delete` or `--data archive`, I'll ask which).

Record any problem you had to solve during install in the knowledge base (manager skill).
