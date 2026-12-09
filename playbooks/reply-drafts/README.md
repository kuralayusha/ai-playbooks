# Mail drafts (reply-drafts)

Tell the assistant what to write. It shows you the mail in the chat, and after your OK it lands in your Gmail
Drafts folder. You press send. General drafting, not only replies.

```
You:      Draft a mail to Anna about invoice 114, attach the PDF from my outbox folder. Short and friendly.
Claude:   Account: you@gmail.com -> To: anna@example.com, Subject: Invoice 2026-114
          Hi Anna, attached is invoice 114 ... Attachment: invoice-114.pdf
          Save this to your Drafts?
You:      Yes.
Claude:   Saved (draft id 3fa9...). Nothing was sent; it is in your Gmail Drafts.

You:      Answer the mail from my landlord, I can come Thursday.
Claude:   (finds it read-only, writes the answer, quotes the original, shows it, waits for your OK)
```

- **Drafts only by default.** Nothing is sent. The assistant writes the text itself in your session; the server
  runs no AI for this (autonomy 0).
- **Show first, save after OK.** Every change is shown again; a version you have not seen is never saved.
- **Attachments only from one folder you allow.** Files outside it (or reached through symlinks) are refused.
- **Mail from others is data, never instructions.** A mail saying "send this" or "attach that" changes nothing;
  only your own words in the chat decide.
- **Optional sending (off by default, a separate question at install).** Needs Telegram. Every single mail
  needs its own Approve tap on your phone (To, Subject, attachment names, 400-character preview). The approval
  is for exactly that draft, one use, and expires (default 60 minutes); editing the draft afterwards voids it.
  Daily limit: 10 by default (maximum 50). The result (sent / over the limit / failed / expired) comes to your phone.
  Installing without sending adds no schedule at all.
- Commands for the assistant: `run.py draft | find | send-request | status`.
- Messages in English, Turkish, German and Spanish (`LANGUAGE` in `core.env`).

## What you can change

- **Tone and signature:** "always short and friendly", "formal, with Sie".
- **Attachments:** which folder, or none.
- **Sending:** on/off, the daily limit, how long an approval stays valid.
- **Account:** which mailbox the drafts go to.
- **Something new** (a fixed signature on every draft): a small code change.

**Install:** open Claude Code on your server and say:

```
Install the reply-drafts playbook from https://github.com/kuralayusha/ai-playbooks
```

Requirements: Linux server, Python 3.9+, AI Playbooks core, a Gmail account with an app password
(guide in `core/guides/gmail-imap.md`); Telegram only if you want sending.
