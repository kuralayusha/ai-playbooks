# Let the assistant read your Gmail (IMAP, read-only)

Why: the mail playbooks (digest, follow-up, drafts, bills) read your mailbox over IMAP. The assistant only
looks: it does not mark mail as read, move, label or delete anything. It can save *drafts*; it sends
nothing unless you turn that on separately.
Last verified: not yet (drafted 2026-12-09)

## Before you start
- You need **2-Step Verification** on and an **app password**. If you already made one for email alerts
  (guide: `gmail-app-password.md`), you can reuse it; it works for IMAP and SMTP. Otherwise create one there first.
- Work or school Gmail? Your admin may have turned IMAP or app passwords off. Ask the assistant for options.

## Steps
1. Open https://mail.google.com/mail/u/0/#settings/fwdandpop
2. Under **IMAP access**, choose **Enable IMAP** and click **Save Changes**.
   (If you don't see the "Forwarding and POP/IMAP" tab, open Settings → "See all settings" first.)
3. Give the app password to the assistant (see below).

## Giving the password to the assistant
- **Recommended:** in a second terminal on the server run
  `aipb secret set mailbox-default MAIL_PASSWORD` and paste it there. It's hidden; the AI never sees it.
- Tell the assistant your full address (you@gmail.com). Several accounts: use another name instead of `default`.

## Network (for playbook authors and the preflight check)
A playbook that uses the mailbox must declare, in `playbook.json` `"network"`, and pass to
`aipb preflight --network`:
- `imap.gmail.com:993` (reading, saving drafts)
- `smtp.gmail.com:465` (only if sending is turned on; `smtp.gmail.com:587` when SMTP_SECURITY is `starttls`)

Another provider: set `IMAP_HOST`/`SMTP_HOST` (and ports); `mailbox.network(cfg)` returns the host list to declare.

## You'll know it worked when
The assistant lists the subjects of your last few emails, and they are still unread in Gmail afterwards.

## Common problems
- **"The mail server rejected the login."** → Wrong or deleted app password, or IMAP is off. → Re-check step 2;
  create a new app password. Changing your Google password deletes all app passwords.
- **"Could not reach imap.gmail.com:993."** → The hosting provider blocks mail ports. → Ask the provider to unblock them.
- **Drafts end up in the wrong folder.** → Your Gmail is not in English. → Tell the assistant the folder names (DRAFTS_FOLDER, SENT_FOLDER).

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
