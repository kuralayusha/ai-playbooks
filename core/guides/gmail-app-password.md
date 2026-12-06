# Create a Gmail app password (for email alerts)

Why: the server needs to send email from your Gmail. Google doesn't let apps use your normal password,
so you create a separate 16-letter password just for this. You can delete it any time.
Last verified: not yet (drafted 2026-12-06)

## Before you start
- You need **2-Step Verification** turned on for your Google account. Check or turn it on here:
  https://myaccount.google.com/signinoptions/twosv
  (If it says "On", you're fine. If not, follow Google's steps there; it takes ~2 minutes and needs your phone.)
- Work or school Gmail? Your admin may have blocked app passwords. If step 2 below says the setting is not
  available, ask the assistant for another channel (Telegram or ntfy are easier).

## Steps
1. Open https://myaccount.google.com/apppasswords
2. Sign in again if Google asks.
3. In the **App name** box, type `ai-playbooks`.
4. Click **Create**.
5. A window shows a 16-letter password in a yellow box (like `abcd efgh ijkl mnop`). Copy it.
   Spaces don't matter. You won't be able to see it again after closing the window (you can make a new one).
6. Give it to the assistant (see below), then click **Done**.

## Giving the password to the assistant
- **Recommended:** in a second terminal on the server, run
  `aipb secret set channel-email SMTP_PASSWORD` and paste it there. It's hidden; the AI never sees it.
- **Faster:** paste it into the chat. It works, but the password becomes part of the conversation.

## You'll know it worked when
The assistant runs `aipb channel test email` and you receive "Test from AI Playbooks" in your inbox.
Check the spam folder the first time, and mark it "Not spam".

## Common problems
- **"The setting you are looking for is not available for your account."** → 2-Step Verification is off,
  or your admin blocked it, or the account uses only security keys (Advanced Protection). → Turn on 2-Step
  Verification, or choose another channel.
- **Test says "rejected the username or password".** → You used your normal password, or a typo.
  Create a new app password and try again. SMTP_USER must be your full address (you@gmail.com).
- **Worked before, stopped now.** → Changing your Google password deletes all app passwords. Create a new one.
- **"Could not reach smtp.gmail.com:465".** → Your hosting provider blocks mail ports. The assistant will
  try port 587; if that's blocked too, use Telegram or ntfy.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
