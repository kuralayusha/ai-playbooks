# Weekly review

One message a week (Sunday evening by default): what went wrong, how long it lasted, what is still open and what
is about to run out. It also lets your agent answer "why did the site go down 3 times last month?".

```
Weekly review: Sunday 29 November to Sunday 6 December

INCIDENTS THIS WEEK
- 2 opened, 1 closed, 22 h 10 min in total with something wrong.
- Disk / is 96% full (server-watch): opened Wednesday 2 December 09:00, over after 2 h 10 min
  From the alert: Disk / is 96% full (40 GB used)
- nginx is down (server-watch): opened Saturday 5 December 22:00, still open after 20 h

WHAT EACH PLAYBOOK CAUGHT
- server-watch: 2 incident(s), 22 h 10 min in total. Now: [problem] nginx down

ENDING IN THE NEXT 30 DAYS
- Sunday 20 December: Renew the domain

THINGS TO LOOK AT
- nginx is down is still open: 20 h so far.
```

- **Facts come from code, never from the AI.** Optional AI short read (off by default) is labelled unverified; if
  it fails, the same facts are sent.
- **A calm week** gets a short "quiet week" message. During quiet hours it waits.
- **Reads only local data** the other playbooks record (incident records, one-line status, your reminders).
  It fixes nothing, and nothing is sent anywhere but your channels.
- **History questions:** your agent can query a small rolling record (default 8 weeks, you choose 2 to 52) through a
  read-only command: `run.py ask --since 30d --key shop --json`. It prints masked facts and the limits of the
  record; the agent explains them. It says "cause not recorded" instead of guessing.
- **Limits:** it sees only playbooks that use the shared incident records (server-watch, backup-guard); a problem
  you were never alerted about is not recorded. Short problems are covered through core's resolved-incident
  history (12 weeks by default), which also reaches back to before this playbook was installed.
- Languages: en, tr, de, es. Uninstall leaves no trace.

## What you can change

Just ask your assistant, for example: "Friday at 17:00 instead", "keep 12 weeks", "let Claude write a short
read on top", "send it to Telegram and email", or your own wording.
