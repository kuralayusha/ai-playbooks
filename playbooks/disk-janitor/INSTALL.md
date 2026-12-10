# Install: Disk janitor

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/disk-janitor/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/disk-janitor/`. The Approve buttons need a core that includes
`approvals.py` (`<root>/core/lib/aipb/approvals.py`) and a Telegram channel. If either is missing the playbook
still works: it sends the plan as text with the command for the user to run (say this plainly).

## 1. Explain what will happen

Say this in your own words, short:

> Every 15 minutes it checks how full your disk is. Below 80% it stays silent. Above, it looks at what is big
> (read-only), and sends you a short plan: what could be cleaned, about how much space you get back, what the risk
> is, and the exact command. On your phone you tap Approve for the ones you want. Only then is anything deleted,
> and you get a message with how many GB came back. There is a fixed list of cleanups; it cannot run anything else.
> Example: `/` reaches 91%. You get "Shrink the system journal: about 1.2 GB. Risk: oldest log entries are gone
> for good", tap Approve, and a minute later read "/: 91% -> 82% full, 1.2 GB freed".

Then say what it really is, in plain words (its `pitch` in `playbook.json`): "A small script that checks your disks
every 15 minutes. When one gets fuller than you set, it works out what is big and sends you a plan of safe cleanups
from a fixed list. It deletes something only after you tap Approve on Telegram, and it cannot run anything that is
not on that list." Give 3-4 examples from its `customize` list, e.g. "tell me at 70% instead of 80%", "never offer
Docker cleanup", "change the wording or language of the messages". Add: "Anything here can be changed later by just
asking me." Say which examples are small code changes (marked "custom code") rather than settings.

Honest limits: a disk that fills within minutes can be full before the 15-minute check; cleanup only frees what
is on the fixed list, the real cause (a growing database, backups) is shown to you but not touched.

## 2. Check

`<aipb> preflight --json`. Also check:
- `<aipb> channel list`: is `telegram` there? It decides the default level (2 with Telegram, otherwise 1).
- `df -hP` and `id -un`: which disks exist, who runs the job (root or a normal user).
- Which tools exist: `command -v journalctl apt-get docker npm pip3`. Only offer actions whose tool exists.

## 3. Ask the questions

**Delivery step (where messages go; read `<root>/core/skill/references/delivery.md`).** `<aipb> channel list`; if none, set one up first (manager skill,
`references/channels.md`). Recommend telegram (needed for buttons) plus email.
Say it plainly: every message goes to EVERY channel the user selects, but the Approve and Later buttons exist only in
Telegram. What happens in each case:

```
Telegram is selected (with or without other channels)
  What happens: each proposal arrives in Telegram with [Approve] [Later] buttons; tapping Approve runs exactly that
  cleanup. The other channels get the same plan as text.
Only other channels (email, ntfy, ...) and no Telegram
  What happens: no buttons exist, so nothing is ever run for you. You get the plan as text with the exact command
  per cleanup (marked "To do it yourself"); you copy the one you want into your terminal. It repeats at most once a day.
Why Telegram: one tap from anywhere, nothing runs without it.   Telegram can be added later by just asking me.
```

**Which disks (WATCH_MOUNTS, default `/`) and when to start (DISK_START, default 80).** "80 means: on a 100 GB disk
you hear from me when 20 GB are left." Higher = fewer messages, less time to react.

**Which cleanups may I ever offer? (ACTIONS_ALLOWED).** Explain each with its risk, then let the user choose.
Anything not chosen is never offered, even if someone presses a button.

```
Option journal-vacuum (recommended)
  What happens: the system journal (the server's own log) is cut down to JOURNAL_KEEP_MB, default 200 MB.
  Risk: the oldest entries are deleted for good; something that happened weeks ago is harder to investigate.
  Example: journal 1.4 GB -> 200 MB, about 1.2 GB free.
Option apt-clean (recommended)
  What happens: `apt-get clean` deletes downloaded package files (.deb) in the apt cache.
  Risk: none for installed programs; a package is downloaded again if you reinstall it.
  Example: 600 MB of old downloads gone.
Option docker-prune-dangling (only if docker is installed)
  What happens: `docker image prune -f` removes untagged leftover images that no container uses.
  Risk: volumes (your data), containers and tagged images are never touched; the next build can be slower.
  Example: 3 old build leftovers, 1.1 GB.
Option old-logs (recommended)
  What happens: rotated logs under /var/log (names ending .gz or a number, like syslog.3.gz) older than
  LOG_AGE_DAYS (14) are deleted by the script itself, file by file, never through a shell.
  Risk: old logs are gone for good; current logs are not touched.
  Example: 40 old compressed logs, 800 MB.
Option tmp-old (off by default)
  What happens: files older than TMP_AGE_DAYS (7) in TMP_DIRS (/tmp), owned by the user running the job and not
  open in any program, are deleted. Folders, sockets and links are left alone.
  Risk: a program that expected an old temp file has to recreate it.
  Example: a forgotten 2 GB export in /tmp.
Option npm-cache / pip-cache (off by default)
  What happens: empties npm's or pip's download cache of the user running the job.
  Risk: the next install downloads again and is slower once.
  Example: 1.5 GB of cached packages.
Why these defaults: the first four are the usual culprits and the least harmful.   Change this later by asking me.
```

Optional: JOURNAL_KEEP_MB, LOG_AGE_DAYS, TMP_DIRS (`/tmp` or `/var/tmp`; names must look like tmp/temp), TMP_AGE_DAYS,
SCAN_ROOTS (what to measure for "what grew"), MIN_RECLAIM_MB (50: do not bother me for less).

**How much may I do? (AUTONOMY).** Leave empty for the default unless the user wants otherwise:

```
Option 2 - Approve buttons on the phone (recommended, needs Telegram)
  What happens: each proposal comes with buttons; tapping Approve runs exactly that cleanup, once; unanswered it
  expires after 30 minutes and is not asked again for 24 hours.
  Example: "Free about 1.2 GB: Shrink the system journal" [Approve] [Dismiss].
Option 1 - plan and findings as text
  What happens: you get the plan, the findings and the commands; nothing is run. You run what you want.
  Example: you copy `sudo apt-get clean` into your terminal.
Option 0 - plan only (no look-around, no AI)
Why 2: you decide with one tap, from anywhere.   You can change it later.
```

**AI explanation (AI_EXPLAIN, default on).** Say exactly what leaves the server: the disk name and percent, the
proposed actions with sizes and risks, and folder names and sizes found (secrets and token-like strings masked; folder
and file names can still reveal project names). The AI only writes a few sentences marked "unverified"; it cannot
choose or run anything. If it fails, the plan is sent without it. If on, run `<aipb> ai-test`.

## 4. Install

Write the answers (KEY=VALUE per line, no quotes), e.g. `/tmp/disk-janitor-answers.env`:

```
DISK_START=80
ACTIONS_ALLOWED=journal-vacuum,apt-clean,old-logs
AI_EXPLAIN=on
```

```
<aipb> install <rel>/playbooks/disk-janitor --answers /tmp/disk-janitor-answers.env
rm /tmp/disk-janitor-answers.env
aipb delivery route set disk-janitor --mode on --channels <the channel(s) from the delivery step>
<aipb> run disk-janitor
<aipb> status disk-janitor
```

Read `<root>/playbooks/disk-janitor/logs/run.log` (level, `disks /:42%`) and tell the user the result plainly. If a
disk is already above DISK_START, they get the plan now: explain it and let them try the first Approve together.
- rc=1: a setting is invalid, the log names it. Fix `config.env`, run again.
- rc=2: a message could not be delivered (retried next run): `<root>/logs/notify.log`, `<aipb> channel test <id>`.

## 5. Root and sudo

Several cleanups need root. Check who runs the job (`id -un`).
- **Root:** nothing to do.
- **Normal user:** commands run with `sudo -n` only if `sudo -n -l <exact command>` succeeds. Test each enabled
  action, e.g. `sudo -n -l journalctl --vacuum-size=200M` (exit 0 = allowed). If denied, explain and offer the
  minimal rule: exactly the enabled commands, no wildcards, nothing else:

```
Why: so an approved cleanup can run without asking for a password.
What changes: one new file /etc/sudoers.d/ai-playbooks-disk-janitor. This user may run exactly these commands as
  root without a password: journalctl --vacuum-size=200M, apt-get clean (and docker image prune -f if chosen).
Remove it any time: sudo rm /etc/sudoers.d/ai-playbooks-disk-janitor (also when uninstalling).
```

  With the user's OK run ONE command (checked temp file; replace the user, the full paths from `command -v`, and keep
  only enabled actions):

```
sudo sh -c 'f=/etc/sudoers.d/ai-playbooks-disk-janitor; echo "alice ALL=(root) NOPASSWD: /usr/bin/journalctl --vacuum-size=200M, /usr/bin/apt-get clean" > $f.tmp && chmod 440 $f.tmp && visudo -cf $f.tmp && mv $f.tmp $f'
```

  If it needs a password you do not have, give the user the same command. `old-logs` and `tmp-old` are done by the
  script itself: as a normal user it can delete only what that user may delete; for /var/log it says so and gives
  `sudo python3 <root>/playbooks/disk-janitor/code/run.py --apply old-logs`. Without sudo rights nothing fails silently.

## 6. Tell the user how to change or remove it

- Change anything (start percentage, actions, level): ask me; it applies from the next run (15 min).
- Pause: set DISK_START=99 (there is no pause switch).
- Remove: `<aipb> uninstall disk-janitor` (it keeps no history; no `--data` needed unless asked) and remove the
  sudoers file if one was added. Delete the download: `rm -rf <work>`.

Record any problem you had to solve during install in the knowledge base (manager skill).
