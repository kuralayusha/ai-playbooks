# Install: Page watch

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

First, in plain words (use `pitch` from `playbook.json`): a small script that opens the public web pages the user
lists and messages them one sentence when something they care about changes. Then show 3-4 of the `customize`
examples. Say: **anything here can be changed later by just asking.** Examples marked "custom code" are a small
change to the script; it will be marked as customized and kept across updates.

Then say this in your own words, short:

> For each page you give me, I open it from your server on its own schedule, like a visitor would, and
> compare it with the last time. If the part you care about changed, you get one sentence: "Price dropped
> from 49.90 to 39.90", "Back in stock", or what the new announcement is about.
> Only public pages: no logins, no cookies. I obey each site's robots.txt; if a site asks robots not to open a
> page, I skip it and tell you. I keep only the last version of each page, as a fingerprint plus a short
> excerpt, nothing else.
> Limits: pages that need JavaScript, a login or a captcha to show their content cannot be watched. Some
> shops block servers; then I tell you the page cannot be opened, I do not try to get around it.

## 2. Ask the questions

**Pages to watch (PAGES, required).** For each page ask: the address, and "what do you care about?" in plain words.
Translate the answer into the entry format `url :: care :: hint :: every` (entries joined by ` ;; `):
- price or cost -> `price`; available or in stock -> `stock`; anything else -> `any` (default) or their own words.
- If they name a spot ("the number after Price:", "the line under Next appointment"), use it as the hint: plain
  text, or `/regex/` if you need a pattern (group 1 = the value). Keep hints short and stable.
- Interval per page if it differs from the default (`30m`, `6h`, `1d`).
Open each page once yourself (`curl -sS -A 'ai-playbooks-page-watch/0.1' -o /dev/null -w '%{http_code}\n' <url>`,
and read `<scheme>://<host>/robots.txt`). If it answers 403/429, needs JavaScript (almost no text in the HTML) or
robots.txt disallows it, tell the user before installing; do not suggest a workaround. A page with a login is out of
scope. Max 40 pages. Addresses with `user:pass@` are refused.

**Delivery step (where messages go; read `<root>/core/skill/references/delivery.md`).** Run `aipb channel list`; ask which to use (several = comma-separated).
If none is configured, read `<root>/core/skill/references/channels.md` and set one up first (it ends with a test
message the user must confirm). A phone push channel fits this playbook best: changes are not emergencies.

**How often (CHECK_EVERY, default 6h).**

```
How often should I look at a page, when you did not give it its own interval?

Option A - 6h (recommended)
  What happens: each page is opened four times a day.
  Example: a price drop at noon reaches you by evening at the latest.
Option B - 1h
  What happens: hourly, the fastest this playbook runs.
  Example: for a sold-out item or an appointment page that fills quickly.
Option C - 1d
  What happens: once a day.
  Example: a news or announcements page you only read in the evening.
Why A: fast enough for prices and announcements, gentle on the site.   Per-page intervals and this
default can be changed later by telling me.
```

**Quiet time after a message (COOLDOWN, default 6h).**

```
After I tell you about a page, how long should I stay quiet about it?

Option A - 6h (recommended)
  What happens: a page that keeps changing sends at most one message per 6 hours. Changes in between are
  not lost: if the page still differs afterwards, you hear about it then.
  Example: a flash sale that changes the price three times in an hour gives you one message.
Option B - 0 (none)
  What happens: a message for every change that is seen.
  Example: for a rare, important page such as an appointment portal.
Why A: it protects you from a flapping page.   You can change it any time.
```

**Keep a history? (HISTORY, default none).**

```
Should I keep a record of what I told you?

Option A - none (recommended)
  What happens: only the last snapshot per page is kept (a fingerprint and a short excerpt).
  Example: you get the messages, but cannot later ask "how did the price move this month?".
Option B - summary
  What happens: one line per reported event (time, page, one-sentence summary), kept 90 days, capped at 5 MB.
  Example: later you can ask "when did this page last change?" or "how often did the price drop?".
Why A: nothing to store or clean up. Choose B if you want answers about the past. (`full` adds the
removed/added lines.)
```

**AI sentence (AI_SUMMARY, default on).**

```
When a page's text changed in a way no rule can describe, should an AI write the one-sentence summary?

Option A - on (recommended if Claude Code works from cron here)
  What happens: only the changed lines (at most 6 removed and 6 added, secrets masked) and the page title go to
  Anthropic through Claude Code. The AI has no tools and only writes a sentence, marked as unverified.
  Prices, stock and short values never use it. If the AI is slow or over its limit, the message goes out as
  "Page changed: <title>" with the before/after lines.
Option B - off
  What happens: always the plain message with the before/after lines.
Why A: "New: opening hours for the holidays" reads better than a diff.   You can switch it any time.
```

If the user picks on, run `aipb ai-test`; if it fails, follow its `agent` hint, otherwise keep `on` and say the plain
message is used until it works.

Keep the rest at defaults unless the user asks; mention they exist: FAILS_BEFORE_ALERT=3 (visits failing in a row
before "cannot open"), NOISY_AFTER=5 (a page that differs this many visits in a row is muted and explained),
TIMEOUT_SECONDS=15, PAUSED_UNTIL.

## 3. Install

Write the answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/page-watch-answers.env`:

```
PAGES=https://shop.example/kettle :: price :: Price: :: 1d ;; https://example.com/news
CHECK_EVERY=6h
COOLDOWN=6h
HISTORY=none
AI_SUMMARY=on
```

Then:

```
aipb install <release>/playbooks/page-watch --answers /tmp/page-watch-answers.env
rm /tmp/page-watch-answers.env
aipb delivery route set page-watch --mode on --channels <the channel(s) from the delivery step>
aipb run page-watch
aipb status page-watch
```

Read `<root>/playbooks/page-watch/logs/run.log`: one line per page, `OK` or `FAIL` with the reason. The first run
sends one "Now watching ..." message and records the starting version of each page; confirm the user got it and
show what it says in plain words.
- rc=1 -> a setting is wrong; the log says which. Fix `<root>/playbooks/page-watch/config.env`, run again.
- rc=2 -> a message was not delivered; check `<root>/logs/notify.log` and `aipb channel test <id>`.
- A page reports "skipped", "cannot open" or "no readable text" -> see Troubleshooting in this playbook's SKILL.md.

From now on it runs every hour by itself and checks only the pages that are due.

## 4. Tell the user how to change or remove it

- Change anything (pages, what to care about, intervals, cooldown, AI on/off): just ask me. Settings live in
  `<root>/playbooks/page-watch/config.env` and apply from the next run.
- Pause: ask me; I set `PAUSED_UNTIL`. Remove a page: ask me.
- Remove: `aipb uninstall page-watch` (with history: `--data delete` or `--data archive`, I'll ask which).

Record any problem you had to solve during install in the knowledge base (manager skill).
