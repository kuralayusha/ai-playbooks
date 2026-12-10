# Install: Backup guard

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/backup-guard/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/backup-guard/`. It needs a core that includes `incidents.py`
(`<root>/core/lib/aipb/incidents.py`); if that file is missing, update core first.

## 1. Explain what will happen

Say this in your own words, short:

> This does NOT make backups. It checks the ones you already have, three ways. Every morning it looks for the
> newest backup and asks: is it recent, and is it a believable size? Once a week it also OPENS each newest
> backup, read-only, to prove it is not corrupt. A backup that cannot be opened is not a backup.
> You get ONE message when something is wrong, reminders later, and one when it is fixed. If you want, you also
> get one calm message after the weekly test saying "all fine", so silence never leaves you guessing.
> Example: your nightly database dump silently stops after a disk fills up. Two mornings later you read
> "Backup too old: db (newest is 49 h old, limit 26 h)". Without this you would find out on restore day.

Then say what it really is, in plain words (its `pitch` in `playbook.json`): "A small script that looks at the
backups you already have every morning and once a week opens the newest one to prove it is readable. It makes no
backups and changes nothing." Give 3-4 examples from its `customize` list, e.g. "you can tell me the dump may be 30
hours old", "move the test to another day", "change the wording or language of the messages". Add: "Anything here can be
changed later by just asking me." Say which examples are small code changes (marked "custom code") rather than settings.

Be honest about the limits:
- **Files are only read.** Nothing is extracted, moved, repaired or deleted; backups are never modified. The only
  places it touches are the paths you list (below) and its own folder in the assistant's data. Symlinks that lead
  out of a listed folder are ignored.
- **Level 0 only:** it cannot fix anything. If a backup is missing it tells you; you or I fix the job.
- The open test proves a file is **readable and complete** (archive listing, checksums, database integrity). It does
  not prove the data is right or that a full restore works. Do a real restore drill once or twice a year.
- **borg and restic repositories are not opened.** Use type `dir`: only freshness (newest file inside the repository
  folder) and total size are checked. Run `borg check` / `restic check` yourself, or ask me to schedule it later.
- Backups bigger than MAX_TEST_MB are checked for age and size but not opened; the weekly message says so.
- AI (optional): when a problem opens, a short guess at the cause is added. It is text only and may be wrong.

## 2. Check

`<aipb> preflight --json` (no network needed). Then, as the user the cron job runs as (that is you, now), check the
folders can be read, once the user has told you the paths (step 3): `ls -ld <folder>` and `test -r <file>`. The
job runs as this account, so a backup owned by root with mode 0600 is invisible to a normal user. If so, say it
plainly and offer: install as root (`--scope system`), or a group read permission set by the user. Do not
change permissions yourself without asking. Optional: `pg_restore --version` (used for `pg_dump` custom files; without
it only the file header is checked, and the weekly message says "contents not listed").

## 3. Find the backups first (ask before you look)

Most people do not remember where their backups are. Offer to look, and ask before listing anything:

```
May I take a read-only look for your existing backups?

Option A - yes, look (recommended)
  What happens: I list file names, sizes and dates (never contents) in the usual places: /var/backups, your home
  folder and its backup-like sub-folders (backup, backups, dumps), mounted extra disks, and the cron jobs and
  systemd timers whose command mentions dump, tar, rsync, borg, restic, pg_dump, mysqldump or sqlite.
  Example: I find /var/backups/db/db-2026-12-06.sql.gz, written every night at 03:10 by a cron line.
Option B - no, I will tell you the paths
  What happens: I only use what you name.
Why A: the cron line shows what really runs, not what you remember.   You can ask me to look again any time.
```

If yes, run only read-only commands: `ls -lt`, `find <dir> -maxdepth 3 -type f -mtime -10 -printf '%TY-%Tm-%Td %s %p\n'`,
`crontab -l`, `sudo -n cat /etc/cron.d/*` only if allowed, `systemctl list-timers --no-pager`. Never open or print
file contents, and never print a password that appears in a cron line (mask it, tell the user). Show the user what
you found as a short list: what, where, how old, how big. Say plainly if a job exists but no output is found
(that is already a finding). Then propose one entry per backup job, and confirm each with the user.

## 4. Ask the questions

**What to watch (BACKUPS).** One entry per backup: `name|path-or-glob|type|max_age_hours|min_size_mb`, entries
separated by `;`. Explain each part with an example:

- **name:** a label for messages, e.g. `site-files`.
- **path-or-glob:** an absolute path, or a pattern for files that get a new name each day. `*` means "anything":
  `/var/backups/site-*.tar.gz` matches `site-2026-12-06.tar.gz`. The NEWEST match is the one that is judged.
  Be specific so that checksum files (`*.sha256`) or logs in the same folder do not match.
- **type:** `tar` (.tar .tar.gz .tgz), `zip`, `sqlite` (.db, .sqlite), `pg_dump` (PostgreSQL custom `.dump` or
  plain `.sql` / `.sql.gz`), `gzip` (a single `.gz`, e.g. `mysqldump | gzip`), `file` (anything: only age and size),
  `dir` (a folder: the newest file inside counts; for rsync copies and borg/restic repositories).
- **max_age_hours:** how old the newest backup may be before you are alarmed. It must be a little MORE than the
  gap between backups. Example: a nightly backup at 03:00 -> `26` (a day plus 2 hours of slack for a slow run).
  Weekly backup -> `192` (8 days). Hourly -> `3`. Too tight = false alarms; too loose = late alarms.
- **min_size_mb:** below this size the backup is "suspiciously small". Use about half of the usual size, rounded
  down. Example: usual 120 MB -> `50`. `0` or empty = no minimum. (A drop of more than half compared to the
  previous backup is always reported as a warning, and a 0-byte file is always an error.)

Full example: `site|/var/backups/site-*.tar.gz|tar|26|50;db|/var/backups/db/*.dump|pg_dump|26|5`.
Check every entry yourself before installing: `ls -l <pattern>` shows what matches and the newest one; do a
dry run of the open test on it (run step 6 once). Names must be unique; a path may not contain `..`, `|` or `;`.

**Delivery step (where alerts go; read `<root>/core/skill/references/delivery.md`).** `<aipb> channel list`; if none, set one up (manager skill,
`references/channels.md`). Recommend a phone push channel.
Every message goes to EVERY channel the user selects here, so choose only the ones they will actually read.

**Open-test day (OPEN_TEST_DAY, default sunday).**

```
On which day should I open your backups to check they are not corrupt?

Option A - sunday (recommended)
  What happens: once a week every newest backup is read completely (not extracted) and tested.
  Example: Sunday morning the server is quiet, so reading a 5 GB archive disturbs nobody.
Option B - another weekday, or daily
  What happens: same test on that day; daily = every morning (more disk reading, fastest warning).
  Example: daily suits small databases only.
Option C - off
  What happens: only age and size are checked. A broken but fresh backup would go unnoticed.
Why A: weekly is enough to catch rot while old backups still exist.   You can change it any time.
```

The first run (right after install) also opens each backup once, so you see at once that it works.

**Weekly all-fine message (WEEKLY_OK, default on).** One short message after each weekly test when everything is
fine, e.g. "Backups checked: 2 fine: site-files: tar, 3 h old, 1.2 GB, opened fine". Off = silence unless
something is wrong. Recommend on: it proves the checker itself is alive.

**Large backups (MAX_TEST_MB, default 2048).** Reading a 100 GB file can take an hour. Over this many MB the file
is not opened (age and size are still checked) and the weekly message says "not opened". Raise it only if the
server has time and idle disk; each open test is also stopped after 120 s (advanced setting TEST_TIMEOUT).

**AI hint (AI_HINTS, default on).** Say exactly what leaves the server: when a problem opens, ONE call to
Anthropic through Claude Code with the backup's name, type, folder path (home shortened to `~`), the problem, its
age and size, and the free disk percentage of that folder. Never file contents. Secrets and key-like strings are
masked first. The answer is text only and is marked "unverified"; if it is slow or fails, the alert goes out
without it. If on, run `<aipb> ai-test`; if it fails keep `on` but tell the user the hint is missing until fixed.

**History (HISTORY, default none).** none = only current state (recommended); summary = one line per backup per day
(age, size, problems, opened or not), 90 days, up to 5 MB, answers "when did the dumps start shrinking?".

## 5. Install

Write the answers (KEY=VALUE per line, no quotes), e.g. `/tmp/backup-guard-answers.env`:

```
BACKUPS=site|/var/backups/site-*.tar.gz|tar|26|50;db|/var/backups/db/*.dump|pg_dump|26|5
OPEN_TEST_DAY=sunday
WEEKLY_OK=on
MAX_TEST_MB=2048
AI_HINTS=on
HISTORY=none
```

```
<aipb> install <rel>/playbooks/backup-guard --answers /tmp/backup-guard-answers.env
rm /tmp/backup-guard-answers.env
aipb delivery route set backup-guard --mode on --channels <the channel(s) from the delivery step>
<aipb> run backup-guard
<aipb> status backup-guard
```

## 6. First run

Read `<root>/playbooks/backup-guard/logs/run.log`: one line per backup (`OK`/`BAD`, age, size, "opened ok") and the
incident actions. Tell the user the result plainly ("site: 3 h old, 1.2 GB, opens fine; db: 31 h old, limit 26: you
will get an alert"). A fresh install sends one "Backups checked" message if everything is fine: confirm the user
saw it. rc=1: a setting is wrong, the log names it (fix `config.env`, run again). rc=2: a message could not be
delivered; it is retried every day (`<root>/logs/notify.log`, `<aipb> channel test <id>`).
If an alert is a false alarm, adjust `max_age_hours` or the pattern instead of ignoring it.

## 7. Tell the user how to change or remove it

- Change anything (add a backup, limits, test day): ask me; it applies from the next run (daily at 06:41).
- Removing a backup from the list leaves its old backups alone; nothing is ever deleted by this playbook.
- Remove: `<aipb> uninstall backup-guard` (with history: `--data delete` or `--data archive`, ask which).
  Delete the download: `rm -rf <work>`.

Record any problem you had to solve during install in the knowledge base (manager skill).
