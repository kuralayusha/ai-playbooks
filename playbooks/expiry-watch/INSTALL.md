# Install: Expiry watch

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` below means the folder the user downloaded (it contains `core/` and `playbooks/`).
Ask questions in the format of the manager skill ("Talking to the user"): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

1. Run `aipb preflight --json --network rdap.org:443`. If `aipb` is not found, use
   `python3 <release>/core/bin/aipb preflight --json --network rdap.org:443`.
2. Work through every finding as a to-do list: try its `auto`/`agent` remedy (ask before changing the
   system), then offer the `human` step with its guide. Only if that fails, tell the user what they lose
   (`without`). Check `<root>/knowledge/INDEX.md` first if the core already exists.
3. If core is not installed: `aipb init --scope system` when running as root, otherwise
   `aipb init --scope user`. It is idempotent; if it reports a half-finished install, just run it again.
4. If rdap.org is not reachable, domain checks will not work; say so and offer MANUAL dates instead.

## 1. Explain what will happen

Say this in your own words, short:

> Once a day, early in the morning, your server will look up when things run out: the HTTPS certificates
> of your websites, your domain names, and any dates you tell me (an API token, a license, a passport).
> When one gets close you get a message: what it is, the date, how many days are left, and what to do.
> You get each warning once (by default 30, 14, 7, 3 and 1 days before), not every day. If it is renewed,
> I notice and start over.
> Example: "HTTPS certificate shop.example.com: 14 days left. Automatic renewal seems set up on this
> server, check that it really ran: sudo certbot certificates".

Then say plainly what it really is (the `pitch` in `playbook.json`: a small script that looks at your
certificates and domain dates once a day and reminds you before they run out, nothing more) and show 3-4
examples of what they can ask for (`customize` in `playbook.json`), for example: "warn me 60, 30 and 7 days
before", "also watch mail.example.com:993", "add my passport, ends 2029-08-15", "renew certbot certificates
yourself". Say: **anything here can be changed later by just asking.** Settings are changed in config. A
wish that needs new behaviour (a different check time, a weekly summary) is a small change to the script
("custom code"): say it will be marked as customized and kept across updates.
Say in one plain sentence: every message goes to EVERY channel they select.

Be honest about the limits:
- **No AI is used at all.** Messages are fixed text, so this works even if Claude Code is down, and
  nothing about your sites is sent to an AI provider.
- Domain dates come from the public registry (RDAP) through `rdap.org`; that service learns which domains
  you watch. Some registries have no RDAP (notably `.tr`): those need a manual date.
- Only the **end date** is checked, not whether your site works (that is the `uptime` playbook).

## 2. Ask the questions

Ask for what they own first, then the rest. All three of HOSTS, DOMAINS, MANUAL may be empty, but at
least one must be filled in.

**Certificates (HOSTS).** Websites or servers with HTTPS, comma-separated; add `:port` if it is not 443.
Examples: `example.com, mail.example.com:993`. Suggest the sites you can see on this server (nginx/apache
configs, `certbot certificates` if it exists) and let the user confirm. Check each quickly with
`curl -sSI https://<host>`; tell the user about hosts that fail right now.

**Domain names (DOMAINS).** The names they pay a registrar for, e.g. `example.com, myshop.io`.
Only the registered name, not `www.` or a sub-domain: `example.com`, not `blog.example.com`. A `.tr`
domain cannot be looked up: put it in MANUAL instead (and tell the user why).

**Other dates (MANUAL).** `name=YYYY-MM-DD`, comma-separated. Prompt for things people forget:
API tokens and keys (GitHub, cloud), a domain at a registrar without RDAP, licenses, SSL from a
provider, passport/ID, insurance, a free-tier that ends. Example:
`GitHub token=2027-03-01, myshop.com.tr=2027-05-20, passport=2029-08-15`.
When one is renewed, the user tells you the new date and you edit it; the old warnings reset by themselves.

**When to warn (WARN_DAYS, default 30,14,7,3,1).**

```
How many days before the end should I warn you? Each step warns once.

Option A — 30,14,7,3,1 (recommended)
  What happens: a calm first warning a month ahead, then sharper ones. From 3 days on it is marked urgent.
  Example: a domain ending 20 March: messages on 18 Feb, 6 Mar, 13 Mar, 17 Mar and 19 Mar.
Option B — 60,30,14,7,3,1
  What happens: starts two months ahead.
  Example: good for a passport or anything that takes weeks to renew.
Option C — 7,1
  What happens: only a late warning and a last call.
  Example: fine for a certificate that renews itself and where you just want a safety net.
Why A: enough time to act without being nagged.   You can change this later by telling me.
```

**Delivery step (where warnings go; read `<root>/core/skill/references/delivery.md`).** Run `aipb channel list`. If channels exist, ask which to use
(several = comma-separated). If none is configured, read `<root>/core/skill/references/channels.md` and
set one up first (it ends with a test message the user must confirm). Renewal warnings are easy to miss
when they arrive once, so recommend a second channel (phone push + email) if they have it.

**Renew certificates by itself (CERTBOT_RENEW, default off).** First look read-only: `certbot --version`,
`systemctl list-timers | grep -i certbot`. Then ask:

```
When a certificate of THIS server is close to its end, should I try to renew it myself?

Option A — off (recommended unless auto-renew is broken or missing)
  What happens: I only warn you. Nothing on the server is touched.
  Example: certbot's own timer renews at 30 days left; you only hear from me if that did not happen.
Option B — on
  What happens: when a certificate of this server has 30 days or less left, I run exactly one command,
  `certbot renew --quiet` (with `sudo -n` if I am not root), at most once a day per certificate, then
  check again and tell you whether it worked and what to do if not. I never run anything else.
  Example: certbot's timer silently stopped; 2 days later you get "I ran certbot renew and the
  certificate was renewed, it now ends on 2027-04-12" instead of an outage.
Why A: certbot usually does this itself, and a warning plus the fix steps is the safe default.
You can switch it any time by telling me.
```

If the user picks on, check that it can work: `sudo -n true` (or running as root) and `certbot
certificates`. If sudo needs a password, say so: it will report the problem instead of renewing.

**Keep a history? (HISTORY, default none).**

```
Should I keep a record of every daily check?

Option A — none (recommended)
  What happens: only the current state is kept. Warnings work the same.
  Example: you get the 14-day warning, but cannot later ask "how long did that certificate last?".
Option B — summary
  What happens: one small line per item per day (name, end date, days left), kept up to a year.
  Example: later you can ask me "when did my certificate renew last year?". About 5 KB per month.
Why A: nothing to store.   Choose B if you want answers about the past.
```

## 3. Install

Write the answers to a file (KEY=VALUE per line, no quotes), e.g. `/tmp/expiry-answers.env`:

```
HOSTS=example.com,mail.example.com:993
DOMAINS=example.com
MANUAL=GitHub token=2027-03-01,myshop.com.tr=2027-05-20
WARN_DAYS=30,14,7,3,1
CERTBOT_RENEW=off
HISTORY=none
```

Then:

```
aipb install <release>/playbooks/expiry-watch --answers /tmp/expiry-answers.env
rm /tmp/expiry-answers.env
aipb delivery route set expiry-watch --mode on --channels <the channel(s) from the delivery step>
aipb run expiry-watch
aipb status expiry-watch
```

Read `<root>/playbooks/expiry-watch/logs/run.log`: one line per item (`OK`, `INFO` or `FAIL`) with days left.
Tell the user in plain words ("2 certificates and 1 domain checked; the nearest end is the domain,
in 212 days"). A first run sends a message only if something is already inside a warning step: say that
before running, so it is not a surprise.
- rc=1: a setting is wrong; the log says which. Fix `<root>/playbooks/expiry-watch/config.env`, run again.
- rc=2: a message could not be delivered; check `<root>/logs/notify.log` and `aipb channel test <id>`.
  It is retried at the next run (next day).
- A `FAIL` line for a host that works in a browser: see this playbook's SKILL.md ("When a check fails").

## 4. Tell the user how to change or remove it

- It runs once a day at 07:23 server time; nothing else to do. A quiet day sends nothing.
- Change anything (add a domain, renew a manual date, other warning steps): just ask me. Settings live in
  `<root>/playbooks/expiry-watch/config.env` and apply from the next run (`aipb run expiry-watch`).
- Remove: `aipb uninstall expiry-watch` (with history: `--data delete` or `--data archive`, I'll ask which).

Record any problem you had to solve during install in the knowledge base (manager skill).
