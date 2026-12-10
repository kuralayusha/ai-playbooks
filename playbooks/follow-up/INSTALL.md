# Install: Follow-up

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` is the folder the user downloaded (it contains `core/` and `playbooks/`). Ask every question in
the manager skill's format ("Talking to the user", DESIGN section 11): what happens, a concrete example per
option, your recommendation and why, how to change it later.

## 0. Make sure the core is installed

Follow `core/INSTALL.md` from the same tag as this file. If the core is installed, run `aipb preflight --json`
and work through findings. This playbook needs the mailbox foundation (DESIGN section 23), so the core must be
the release that ships `mailbox.py`; `aipb install` says so if not. It needs one working channel
(`aipb channel list`, else set one up with a test message the user confirms).

## 1. Explain what will happen

> In plain words: once a day I look at your mailbox, without changing anything, and send you one list of
> conversations that are waiting: you wrote and nobody answered. For example: "You wrote to Ann (Invoice
> question) 3 days ago, no answer yet." I decide this by who wrote and who answered, never by what a mail
> says, so a stranger's "urgent action required" is never on the list. I never send mail.

Be honest about:
- **Read-only.** Mail is opened without marking it read; I never move, label or delete anything.
- **No AI in the daily list.** Only if you turn drafts on and ask me for one, the text of your own last message
  goes to the AI to word a short follow-up (secrets masked). Otherwise a fixed template is used. Drafts are saved
  in Drafts, never sent.
- **What I keep:** a small file with counts, dates and scrambled ids. No subjects, addresses or text.

## 2. Ask the questions

**Mail account.** Run `python3 -c "import sys; sys.path.insert(0,'<root>/core/lib'); from aipb import mailbox; print(mailbox.accounts())"`
(with `AIPB_ROOT=<root>`). If an account exists, use it (MAIL_ACCOUNT, normally `default`). If the list is empty,
follow `<root>/core/guides/gmail-imap.md`: the user types the app password themselves with
`aipb secret set mailbox-default MAIL_PASSWORD` (never paste it in chat), then call `mailbox.configure("default",
{"MAIL_USER": "<address>"})` and confirm by listing the subjects of the last 3 mails (nothing becomes read).

**Delivery step (where the list goes; read `<root>/core/skill/references/delivery.md`).** `aipb channel list`; recommend the channel they read fastest.

**Days to wait (FOLLOW_DAYS, default 3).**
```
How long should a conversation stay unanswered before I remind you?
Option A: 3 days (recommended)   Example: you write on Monday, Thursday's list has it.
Option B: 7 days                 Example: people you write to are slow, you do not want a weekly nag.
Option C: 1 day                  Example: quick sales or support threads.
Why A: long enough that people can reply, short enough that nothing gets forgotten.
Later reminders come after 2x and 4x that time, at most MAX_REMINDERS (3) per conversation, then I stop quietly.
Change later: just ask me.
```

**People who wrote to me too? (INCLUDE_INCOMING, default off).**
```
Should I also remind you about mail you did not answer?
Option A: off (recommended to start)   What happens: only your own unanswered mail is listed.
Option B: on   What happens: mail from people you have written to before, sent directly to you, that you did
  not answer within the days above. Newsletters, noreply senders, mailing lists, promotions and mail with a
  failed sender check never count. Example: your accountant asked something on Monday and you forgot.
Why A first: look at the preview before widening it.   Change later: just ask me.
```
If they choose on and `<root>/config/mailrules.json` is missing, say once that default inbox rules apply and that
the inbox-digest playbook can set VIPs and noise senders.

Mention without asking: a Gmail label named `follow` (FOLLOW_LABEL) puts any conversation on the list, and
"follow this" in a session does the same. DRAFTS (default off): offer once, "I can prepare a short follow-up
draft in your Drafts when you ask; it is never sent." Set DRAFTS=on only on a clear yes.

## 3. Preview before enabling (required)

Write the answers to `/tmp/follow-up-answers.env` (KEY=VALUE, no quotes), then show what the last 30 days would
have produced, without installing anything or writing any state:

```
AIPB_ROOT=<root> PYTHONPATH=<root>/core/lib AIPB_CONFIG=/tmp/follow-up-answers.env \
  AIPB_PLAYBOOK_DIR=<release>/playbooks/follow-up \
  python3 <release>/playbooks/follow-up/run.py preview --days 30
```

Show the lines in plain words ("I would have followed these 5 conversations - right?"). Each line is an id, a
person, a subject and the days of silence. Ask: right list? If it is too long, raise the days or leave
INCLUDE_INCOMING off; if something obvious is missing, check the days and the Sent folder name
(`SENT_FOLDER` in the mailbox config). Do not install until the user says it looks right. This output is for the
user's screen only: do not save it or copy it into the knowledge base.

## 4. Install and test

```
aipb install <release>/playbooks/follow-up --answers /tmp/follow-up-answers.env
rm /tmp/follow-up-answers.env
aipb delivery route set follow-up --mode on --channels <the channel(s) from the delivery step>
aipb run follow-up
aipb status follow-up
```
The first run sends the list if anything is due (nothing is sent when nothing waits). Read
`<root>/playbooks/follow-up/logs/run.log` on trouble: rc=1 is a setting or the mailbox login (the message says
which); rc=2 means no channel accepted the message and the next run tries again.

## 5. Show the user how to use it

Say in a session: "follow this" / "I'm done with <person>" / "what are you following?". The rules for you are in
`<root>/playbooks/follow-up/code/SKILL.md`. Quiet hours (`aipb quiet`) hold the list until morning.

## 6. Change or remove

Change days, label, drafts or the incoming option by asking me (`config.env`, from the next run). Remove with
`aipb uninstall follow-up --data delete|archive`. The mailbox account stays for the other mail playbooks; so does the shared `config/mailrules.json`
unless this is the last mail playbook (then core asks, same `--data` answer).

Record any problem you had to solve in the knowledge base (manager skill), without mail content.
