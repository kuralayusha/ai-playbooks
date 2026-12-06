# Get a webhook address (Discord, Slack, n8n, ...)

Why: a webhook is a private web address; anything sent to it appears in your Discord/Slack channel or starts
your automation. The address contains a key, so treat it like a password.
Last verified: not yet (drafted 2026-12-06)

## Discord
You need "Manage Webhooks" permission in the server (you have it if it's your server).
1. In Discord, open your server → click the server name at the top → **Server Settings**.
2. **Integrations** → **Webhooks** → **New Webhook**.
3. Click the new webhook, set a name (e.g. `Server alerts`) and pick the channel.
4. Click **Copy Webhook URL**. Format: `discord`.
Help page: https://support.discord.com/hc/en-us/articles/228383668

## Slack
1. Open https://api.slack.com/apps → **Create New App** → **From scratch**.
2. Name it `ai-playbooks`, pick your workspace → **Create App**.
3. In the left menu: **Incoming Webhooks** → switch **Activate Incoming Webhooks** on.
4. **Add New Webhook** (at the bottom) → pick the channel → **Allow**.
5. Copy the **Webhook URL** (starts with `https://hooks.slack.com/`). Format: `slack`.
Help page: https://api.slack.com/messaging/webhooks

## n8n, Zapier, Home Assistant, Make, ...
Create a "Webhook" trigger in that tool and copy its **production** URL. Format: `generic`.
You'll receive JSON with: `source`, `host`, `severity` (info/warning/critical/resolved), `title`, `body`,
`link`, `text`.

## Giving the address to the assistant
- **Recommended:** run `aipb secret set channel-webhook WEBHOOK_URL` in a second terminal (hidden).
- **Faster:** paste it into the chat.

## You'll know it worked when
"Test from AI Playbooks" appears in the channel (or your automation runs).

## Common problems
- **"The webhook address was refused (404)".** → The webhook was deleted. Create a new one.
- **Nothing in Slack.** → The app was removed from the channel; add a new webhook for that channel.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
