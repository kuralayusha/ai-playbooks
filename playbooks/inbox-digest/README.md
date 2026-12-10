# Inbox digest

One or two messages a day that sort your inbox for you.

```
Inbox: 2 waiting for your reply

NEEDS A REPLY (2)
- Boss: Quarterly numbers (waiting 20 h) [important sender]
- Ann Corp: Lunch on Friday? (waiting 5 h)

LOOKS LIKE A BILL (1)
- Energy: Your invoice is ready (waiting 4 h)

OTHER: 12 message(s) from people or services that need nothing from you right now.

NOISE: 30 skipped (18 promotions, 7 notifications, 5 social).
```

- **Needs a reply:** mail from important senders you named, and from people you have written to before, sent
  directly to you. Who, subject, how long it has been waiting.
- **Looks like a bill:** automated mail whose subject says invoice, receipt, payment, renewal and the like.
- **Other** and **noise** are counted, not listed. Noise is counted by kind (promotions, social, notifications ...).
- **A message is listed once.** The digest remembers how far it has read; mail beyond your item limit
  (default 10, "and 4 more") is not repeated next time.
- **Decided by headers and relationships only** (who sent it, list headers, your Sent folder). The text of a
  message cannot change a class, so "take action now" mail gets no special treatment.
- **Optional AI one-liners** under the needs-reply items, off by default, from sender name and subject only
  (never the body), labelled unverified. If the AI fails you get the plain list and a note.
- **Never changes your mailbox:** read-only IMAP, nothing marked read, moved, labelled or deleted.
- **Quiet hours** of the core are respected; a missed digest is caught up afterwards.
- **Inbox rules** (important senders, noise, kinds to ignore) are set up here, with a preview over your last
  7 days before anything is saved, and are shared with the other mail playbooks. Ask any time: "treat
  newsletters as noise", "always important: my accountant".
- In a session you can also ask "look at today's mail, what should I do?"; the assistant uses the same sorting.

**Install:** open Claude Code on your server and say:

```
Install the inbox-digest playbook from https://github.com/kuralayusha/ai-playbooks
```

Needs a Gmail (or other IMAP) app password: guide `core/guides/gmail-imap.md`.
**Honest limits:** classes are guesses from headers; a real person you never wrote to is "other", and a bill
that does not look like one is missed. The preview and your rules are how you tune it.

Requirements: Linux server, Python 3.9+ with time zone data, AI Playbooks core 0.5.0+, one configured channel.
