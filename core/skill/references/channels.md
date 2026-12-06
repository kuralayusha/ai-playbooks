# Setting up a channel

Read this only when the user needs a (new) channel. A channel is set up once and every playbook can use it.

## 1. Help the user choose

`aipb channel list` shows what exists and what's configured. If nothing is configured, ask in the standard
format (SKILL.md → Talking to the user). Plain descriptions you can use:

| Channel | What the user gets | Effort | Good for |
|---|---|---|---|
| telegram | A message from their own bot | ~2 min, guide: telegram-bot.md | Most people; recommended default |
| ntfy | A phone notification, no account | ~2 min, app install, guide: ntfy.md | People who don't use Telegram |
| email | An email | ~5 min, needs a Gmail app password, guide: gmail-app-password.md | Daily digests; weak for urgent alerts |
| webhook | A message in Discord/Slack, or a trigger for n8n etc. | ~3 min, guide: webhook.md | Teams, people who already use these |

Example to offer: "If your API goes down at 3 a.m., Telegram/ntfy buzz your phone; email waits in your inbox
until you look." Suggest two channels for critical playbooks (e.g. telegram + email).

## 2. Set it up

1. `aipb channel questions <id>` → the questions, which are secret, and the guide.
2. Show the guide's steps for the human part (read `<root>/core/guides/<guide>`); give direct links.
3. Secrets: offer the two options (second terminal with `aipb secret set channel-<id> <KEY>` — recommended —
   or paste in chat). If pasted, put it only in the answers file, never repeat it back.
4. Write the non-secret answers to a temp file (KEY=VALUE lines) and run
   `aipb channel add <id> --answers <file>`. Secrets saved earlier with `secret set` are reused automatically.
   Delete the temp file afterwards if it contained a secret.
5. Telegram: after the user pressed Start in their bot, `aipb channel discover telegram` prints `CHAT_ID=...`;
   if several chats appear, ask which one is theirs.
6. `aipb channel test <id>`, then ask the user: "Did 'Test from AI Playbooks' arrive?" Only a yes counts.

## 3. When the test fails

The error includes a hint; follow it. Common fixes, try them yourself first:
- email "Could not reach ...:465" → retry with SMTP_PORT=587 and SMTP_SECURITY=starttls.
  If both fail, the provider blocks mail: suggest telegram/ntfy instead.
- email rejected password → almost always the normal password instead of an app password.
- telegram "chat not found" → user hasn't pressed Start; then discover again.
- Network errors → `aipb preflight --network <host:port>` to see what is reachable.

Record any new problem and its fix in the knowledge base.

## Other commands

`aipb notify --channels a,b --title ... --body ... --severity info|warning|critical|resolved` sends a message
(useful to check formatting). `aipb channel remove <id>` deletes its settings and secrets (ask first).
