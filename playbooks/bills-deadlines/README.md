# Bills and deadlines

Never miss a due date hidden in your inbox. It finds the senders that mail you bills, subscription receipts and official
letters, asks you once per sender whether to follow it, and then reminds you before each due date.

```
Bill from power@example.com: due in 7 days

Amount: 84.20 EUR
Due date: 2026-12-20
From the mail "Your invoice for November" (2026-12-07).

Already paid? Tell your assistant: bill 3fa1c9d2 is paid. Then I stop reminding you.
I never open links, attachments or payment pages. Pay only on the sender's own website or app, opened by yourself.
```

- **You decide what is followed.** A discovery pass looks at the last 90 days of mail headers, then at one body per candidate
  sender, and your assistant asks: "I saw these sources: X (3 mails, looks like a bill), Y (looks like a subscription
  receipt). Follow them?" A declined sender is never asked about again. A weekly run only tells you when new candidates
  exist; it never starts following by itself.
- **Plain pattern matching first.** Amounts and dates in Turkish, English, German and Spanish formats (`1.234,56 TL`,
  `$1,234.56`, `31 Aralik 2026`, `31. Dezember 2026`, `31 de diciembre de 2026`, `31.12.2026`). Dates and amounts are
  sanity-checked. An AI helper is optional (off by default) and its results are marked "unverified, check the mail".
- **Reminders** 7, 2 and 0 days before (configurable), once when overdue, never for items you marked paid.
- **Subscriptions:** renewal dates, and "price went from 9.99 to 11.99 EUR" when two mails differ.
- **One weekly list** of what is coming up and what is overdue. Quiet hours are respected.
- **Safe by construction:** read-only mailbox, no link is ever opened, no attachment, no payment page; mail text can never
  trigger an action. Stores sender, kind, amount, due date, message-id and a short masked subject, no bodies.
  Messages in English, Turkish, German and Spanish.

## What you can change

Just tell your assistant, in your own words:

- "Remind me 14, 3 and 0 days before instead."
- "Stop following that sender" / "also follow the water company."
- "I paid the electricity bill."
- "Send the weekly list on Friday."
- "Let the AI helper try mails you cannot read." (off by default)

**Install:** open Claude Code on your server and say:

```
Install the bills-deadlines playbook from https://github.com/kuralayusha/ai-playbooks
```

**Honest limits:** unusual layouts, scanned PDFs and amounts only inside attachments are not read (attachments are never
opened); then you get "check the mail". It reminds, it does not pay.

Requirements: Linux server, Python 3.9+, AI Playbooks core with the mailbox module, a Gmail app password with IMAP on
(guide: `core/guides/gmail-imap.md`).
