# Create a Telegram bot (for Telegram alerts)

Why: alerts arrive as Telegram messages from your own bot. Only you talk to it. It's free and takes ~2 minutes.
Last verified: not yet (drafted 2026-12-06)

## Before you start
- Telegram installed on your phone or computer, and logged in.

## Steps
1. Open https://t.me/BotFather (it opens Telegram). BotFather is Telegram's official bot for creating bots;
   it has a blue check mark.
2. Press **Start** (or send `/start`).
3. Send `/newbot`.
4. It asks for a **name**: anything, e.g. `My Server`.
5. It asks for a **username**: must end in `bot` and be unique, e.g. `yusha_server_alerts_bot`.
   If it's taken, try another.
6. BotFather replies "Done! Congratulations..." with a line **"Use this token to access the HTTP API:"**
   followed by the token (looks like `123456789:AAH...`). Copy it.
7. Give the token to the assistant (see below).
8. In the same message from BotFather, tap the link to your bot (`t.me/<your_bot_username>`) and press
   **Start**. This lets the bot write to you. The assistant then finds your chat automatically; you don't
   need to look up any id.

## Giving the token to the assistant
- **Recommended:** in a second terminal on the server, run
  `aipb secret set channel-telegram BOT_TOKEN` and paste it there. It's hidden; the AI never sees it.
- **Faster:** paste it into the chat. It works, but the token becomes part of the conversation.

## You'll know it worked when
Your bot sends you "Test from AI Playbooks".

## Common problems
- **The assistant says "No chats yet".** → You haven't pressed Start in your bot's chat (step 8). Do it,
  then tell the assistant.
- **"Telegram didn't accept the bot token".** → Copy it again: in BotFather send `/mybots` → pick your bot →
  **API Token**.
- **Leaked the token?** → In BotFather: `/mybots` → your bot → **API Token** → **Revoke current token**,
  then give the new one to the assistant.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
