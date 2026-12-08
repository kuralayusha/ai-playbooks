# Backup guard

Does a backup exist, is it fresh, and does it actually open? It does not make backups: it watches the ones
you already have, and tells you in plain words when one is missing, old, suspiciously small or broken.

```
Backup too old: db
The newest backup is older than you allowed.
Newest: db-2026-12-05.dump from 2026-12-05 03:10, 118.4 MB.
newest is 49 h old, limit 26 h.
Suggestion: The backup job may have stopped or failed. Check its schedule (cron) and its last log.

Possible causes (AI guess, unverified, text only, nothing was run):
Likely the job stopped or the disk is full (12% free). Suggestion (unverified): check cron and df -h.

RESOLVED: Backup too old: db (after 1 d 4 h)
```

- **Every morning:** finds the newest backup you named (a file, a glob like `/var/backups/site-*.tar.gz`, or a
  folder) and checks its age, that it is not empty, not below your minimum size, and not less than half the
  size of the one before it.
- **Once a week:** opens the newest backup, read-only, to prove it is complete: tar listing with checksums, zip
  CRC test, SQLite `integrity_check`, gzip test, `pg_restore --list` or a PostgreSQL dump sanity check. Nothing is
  extracted to disk and nothing is modified. Big files are skipped with a clear note (default over 2 GB).
- One message when a problem opens, reminders at growing intervals, one message when it is fixed. After the
  weekly test you may get one calm "all fine" line, so silence never means "unknown".
- Level 0: it only reads and reports. The optional AI adds a short guess at the cause (disk full, cron stopped,
  permissions); it is text only and never blocks the alert.
- Your assistant helps you find the backups you already have (read-only look at the usual folders and cron jobs).

## What you can change

Just ask your assistant, in your own words. For example:

- "The database dump may be 30 hours old, and under 20 MB is wrong." (age and size limits per backup)
- "Also watch /srv/photos-backup/*.zip." (add, rename or remove a backup)
- "Run the weekly open test on Saturday", or every day, or never.
- "Don't send the weekly all-fine message."
- "Send the messages in Turkish" or "say it shorter" (every message is in a text file you can reword).
- Another check time, or a backup type it does not know yet: a small change to the script (custom code).

**Install:** open Claude Code on your server and say: *"Install the backup-guard playbook from
`<release>/playbooks/backup-guard` (read its INSTALL.md)."*

**Honest limits:** an open test proves a backup is readable and complete, not that a full restore works: do a
restore drill now and then. borg and restic repositories are not opened (only the age and size of the newest file
in the folder); run `borg check` or `restic check` for those. Age is the file's modification time.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+. `pg_restore` is optional. Claude Code only for
the AI hint.
