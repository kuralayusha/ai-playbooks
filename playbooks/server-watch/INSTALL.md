# Install: Server watch

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/server-watch/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/server-watch/`. It needs a core that includes `incidents.py`
(`<root>/core/lib/aipb/incidents.py`); if that file is missing, update core first.

## 1. Explain what this is and what will happen

First, in plain words (use `pitch` from `playbook.json`): a small script that looks at the server's health every
5 minutes and messages the user when something stays wrong, and again when it is fixed. By default it only looks.
Then show 3-4 of the `customize` examples, e.g. "warn me at 75% disk instead of 85%", "stop alerting about
cloud-init", "restart nginx by itself if it crashes". Say: **anything here can be changed later by just asking.**
Examples marked "custom code" are a small change to the script; it will be marked as customized and kept across
updates.

Then say this in your own words, short:

> Every 5 minutes your server checks itself: processor load, memory, swap, every disk (space and file
> slots), failed services, the services you name, stuck processes, and programs the system killed because
> memory ran out. A problem has to last about 15 minutes before you hear about it, so short spikes stay quiet.
> Then you get ONE message, a reminder after 30 min, 2 h, 6 h and daily, and a message when it is fixed with
> how long it lasted.
> Example: a log folder fills `/var` to 96% at 03:00. At about 03:15 your phone shows "DISK: /var is 96% full"
> with the biggest folders. At 09:00 you fix it and get "RESOLVED (after 6 h)".

Honest limit: **this server cannot report its own death.** If the whole machine goes offline nothing here can
alert. Suggest the `uptime` playbook or an outside service watching a public address.

## 2. Check

`<aipb> preflight --json`. Also check, as the user the cron job runs as (that is you, in this session):
- `systemctl is-system-running` works? If not (container, no systemd), tell the user failed-service checks and
  SERVICES will be skipped and say so once in the alerts; everything else works.
- Can the kernel log be read? `journalctl -k -n 1 --no-pager` (no "insufficient permissions" message). If not,
  OOM kills are only seen through `dmesg` (often blocked too). Fix, with the user's OK:
  `sudo usermod -aG systemd-journal $(id -un)` (takes effect at the next login of that user; cron picks it up
  after the next session starts or a reboot). Otherwise it degrades gracefully and says so once.

## 3. Ask the questions

**Delivery step (where alerts go; read `<root>/core/skill/references/delivery.md`).** `<aipb> channel list`; if none, set one up first (manager skill,
`references/channels.md`, ends with a test the user confirms). Recommend two (phone push + email).
Tell the user in one sentence: every message goes to EVERY channel selected here (not just the first); choosing
which channel gets which kind of message is not supported, so all selected channels get all of them.

**Services that are already failed (IGNORE_UNITS, default: ignore them).** Run
`systemctl --failed --no-legend --plain --no-pager`. If it lists units, explain in plain words: "These services
were already broken before I started watching, e.g. `cloud-init.service` (a first-boot helper some providers
leave failed) or `systemd-networkd-wait-online.service`. If I alerted about them now, your very first message
would be about a problem you already had." Recommend ignoring them: write their names comma-separated into
IGNORE_UNITS (e.g. `cloud-init.service,systemd-networkd-wait-online.service`). Offer to look at any of them
first (`systemctl status <name>`) if the user would rather fix it. Ignored units never alert, even if they fail
again, until removed from IGNORE_UNITS (ask me any time). Anything that fails later and is not on the list alerts
as usual. Nothing failed = leave it empty.

**How much may I do on my own? (AUTONOMY, default 1).** Ask like this:

```
How much may the assistant do when something goes wrong, while you are not watching?

Option 0 - only tell me
  What happens: you get the alert with the numbers. Nothing is run besides the checks themselves.
  Example: "DISK: /var is 96% full". You open a session and look yourself.
Option 1 - look around, read-only (recommended)
  What happens: when a problem opens, the script runs a fixed list of harmless commands (disk usage by folder,
  top processes, status and last log lines of the failing service) once, and adds the result to the alert.
  It never changes anything.
  Example: "DISK: /var is 96% full" + "biggest: /var/log/app 5 GB", so you already know where to look.
Option 2 - also restart named services
  What happens: like 1, and if a service you list (RESTART_ALLOW) is down for the whole waiting time, it is
  restarted with `systemctl restart <name>`: at most 2 tries per incident, 5 minutes apart, then it checks
  and tells you the result. Nothing else is ever changed. Needs permission to restart (see step 5).
  Example: nginx crashes at 03:00; at 03:15 it is restarted, at 03:16 you read "RESTARTED: nginx, now active".
Why 1: you get the clues without giving it any power to change things.
You can change this later by telling me.
```

**Which services must always run? (SERVICES, optional).** Comma list, e.g. `nginx,postgresql,docker`. Offer to
look: `systemctl list-units --type=service --state=running` and suggest the important ones (web server,
database, docker, your app). Names are checked: letters, digits and `@ . _ -` only. Empty is fine: any failed
service is still reported.

**Which services may be restarted? (RESTART_ALLOW, only at level 2).** A subset of SERVICES. Ask per service:
"may I restart this one without asking?" Typical yes: web server, app. Typical no: databases (a restart during a
write can hurt) unless the user insists. Empty = nothing is restarted, even at level 2.

**When to warn (thresholds).** Offer the defaults in one sentence and only dig in if the user wants to:
- DISK_WARN 85 / DISK_CRIT 95: "warn when a 100 GB disk has 15 GB left, critical at 5 GB". Also used for inodes.
- MEM_WARN 10: warn when less than 10% of memory is still available (caches count as available, so a
  busy-but-healthy server is not flagged). On 8 GB: below about 800 MB.
- LOAD_WARN 2.0: the processor queue per core, over 5 minutes. On 4 cores: load 8.
- SUSTAIN_CHECKS 3: a problem must last 3 checks in a row (about 15 min). 1 = alert at once (noisy), 6 = 30 min.
- IGNORE_MOUNTS: a disk to leave out, e.g. an external backup drive that is meant to be full.

**AI explanation (AI_DIAGNOSIS, default on).** Ask like this, and say exactly what leaves the server:

```
When something goes wrong, should the alert include a short AI explanation of the likely cause?

Option A - on (recommended if Claude Code works from cron here)
  What happens: once per incident (not every 5 minutes), Claude Code sends text to Anthropic and its answer is
  added under "AI diagnosis (unverified)". At level 0 that text is only the problem and its numbers (e.g.
  "disk /var 96% full"). At level 1-2 it also contains the compact output of the read-only commands: folder
  sizes, the top processes (names, users, cpu/memory), a service's status and its last ~25 log lines.
  Passwords, tokens and key-like strings are masked first, but log lines can still mention file names,
  user names or host names: tell the user that.
  It only writes text; nothing it says is ever run. If it is slow or fails, the alert goes out without it.
Option B - off
  What happens: nothing goes to Anthropic. Alerts still carry the numbers (and at level 1+ the raw findings).
Why A: it turns raw numbers into "what to check first".   You can switch it any time.
```

If on, run `<aipb> ai-test`; if it fails, follow its hint, and keep `on` but say the explanation is missing
until it works. The daily AI cap (200 calls by default, or unlimited) is shared with other playbooks; each opened incident uses one.

**History (HISTORY, default none).** none = only current state (recommended); summary = one small line per
check (time, load, memory, swap, disk percentages, failed units, zombies), 30 days, up to 20 MB, answers
"was the disk growing last week?". full = also the list of problems.

## 4. Install

Write the answers (KEY=VALUE per line, no quotes), e.g. `/tmp/server-watch-answers.env`:

```
IGNORE_UNITS=cloud-init.service
AUTONOMY=1
SERVICES=nginx,postgresql
RESTART_ALLOW=
AI_DIAGNOSIS=on
HISTORY=none
```

```
<aipb> install <rel>/playbooks/server-watch --answers /tmp/server-watch-answers.env
rm /tmp/server-watch-answers.env
aipb delivery route set server-watch --mode on --channels <the channel(s) from the delivery step>
<aipb> run server-watch
<aipb> status server-watch
```

Read `<root>/playbooks/server-watch/logs/run.log`: one summary line (load, memory, disks...) and any `BAD` lines.
Tell the user the result plainly ("load 0.4 on 4 cores, memory 62% available, / at 41%, 0 failed services").
- rc=1: a setting is invalid; the log names it. Fix `<root>/playbooks/server-watch/config.env`, run again.
- rc=2: a message could not be delivered (retried every 5 minutes); `<root>/logs/notify.log`, `<aipb> channel test <id>`.
- If something is already wrong on this server right now, say so: it alerts after about 15 minutes.

## 5. Restart permission (only for level 2)

Restarting a service needs root. Check who runs the job: `id -un`.
- **Root:** nothing to do.
- **Normal user** (user-scope install): it uses `sudo -n systemctl restart <name>` and only when sudo allows exactly
  that without a password. Check: `sudo -n -l systemctl restart nginx` (exit 0 = allowed). Do not assume the
  assistant's account has sudo: test it. If it is not allowed, explain and offer the minimal rule, which gives
  this user the right to restart only the named services, nothing else (no wildcards, no other commands):

```
Why: so the server can restart nginx by itself at 3 a.m. without you.
What changes: one new file /etc/sudoers.d/ai-playbooks-server-watch. This user may run exactly
  `systemctl restart nginx` as root without a password; nothing else.
Remove it any time: sudo rm /etc/sudoers.d/ai-playbooks-server-watch (also do this when uninstalling).
```

  With the user's OK, run ONE command (a checked temp file, so a typo can never break sudo; replace the user,
  the systemctl path from `command -v systemctl`, and list each allowed service once):

```
sudo sh -c 'f=/etc/sudoers.d/ai-playbooks-server-watch; echo "alice ALL=(root) NOPASSWD: /usr/bin/systemctl restart nginx, /usr/bin/systemctl restart php8.2-fpm" > $f.tmp && chmod 440 $f.tmp && visudo -cf $f.tmp && mv $f.tmp $f'
```

  If this needs a password the assistant doesn't have, give the user that same command to run themselves.
  Verify: `sudo -n -l systemctl restart nginx`. Without it, level 2 does not fail silently: the first time a
  restart is needed the user gets "could not restart nginx, no permission" with the fix.

## 6. Tell the user how to change or remove it

- Change anything (services, thresholds, level, AI on/off): just ask me; it applies from the next run (5 min).
- Too noisy or during maintenance: ask me to raise SUSTAIN_CHECKS or IGNORE_MOUNTS (there is no pause switch).
- Remove: `<aipb> uninstall server-watch` (with history: `--data delete` or `--data archive`, ask which),
  and remove the sudoers file if one was added (`sudo rm /etc/sudoers.d/ai-playbooks-server-watch`).
  Delete the download: `rm -rf <work>`.

Record any problem you had to solve during install in the knowledge base (manager skill).
