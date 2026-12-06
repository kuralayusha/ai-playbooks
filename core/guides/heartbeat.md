# Get told when your whole server dies (healthchecks.io heartbeat)

Why: a dead server cannot send you a message. An outside service can notice that its pings stopped, and tell you.
Last verified: not yet (drafted 2026-12-06)

## Before you start
- An email address (or a Telegram account) where you want to be warned.
- Time: about 5 minutes. The free plan is enough.
- Good to know: healthchecks.io will see that your server exists and when it is up. Nothing else is sent.
- Docs if you get lost: https://healthchecks.io/docs/

## Steps
1. Open https://healthchecks.io/accounts/signup/ and sign up with your email. Confirm the email they send.
2. After login you land on "My Checks". Click **"Add Check"** (or open the example check and edit it).
3. **Name:** type your server's name, e.g. `my-server`.
4. **Schedule:** choose **"Simple"**. Set **Period** to `10 minutes` and **Grace Time** to `5 minutes`.
   (Self-check pings every 10 minutes. If nothing arrives for about 15 minutes, you are warned.)
5. Click **"Save"**.
6. Copy the **ping URL** shown on the check's page, it looks like `https://hc-ping.com/xxxxxxxx-xxxx-...`.
   Treat it as a password: anyone with it can fake "alive".
7. Choose how you get warned: open https://healthchecks.io/integrations/ and make sure **"Email"** is
   listed (it is by default). For Telegram click **"Add Integration"** next to "Telegram" and follow
   its steps; then open your check and tick the integration under **"Integrations"**.
8. Tell the assistant you are ready. It asks you to run `aipb secret set self-check HEARTBEAT_URL` in a
   second terminal; paste the ping URL there (the input is hidden, the assistant never sees it).

## You'll know it worked when
After the assistant runs self-check once, your check on healthchecks.io turns **green** ("up", last ping
a few seconds ago). To test the alarm, stop self-check's cron for 20 minutes or ask the assistant to
pause it: you should receive a "down" message.

## Common problems
- **The check stays grey ("new")** → no ping arrived yet. Wait for the next 10-minute run or ask the
  assistant to run `aipb run self-check`; then look at its log line `heartbeat failed (...)`.
- **"heartbeat failed ... HTTP 404"** → the ping URL has a typo or the check was deleted. Copy it again.
- **"heartbeat failed ... URLError"** → the server cannot reach the internet or blocks that host.
- **Warned although the server is fine** → the period or grace is shorter than 10 / 5 minutes, or a
  long outage of your own internet connection. Set Period 10 min, Grace 5 min.
- **No warning mail arrives** → check the spam folder, and that the "Email" integration is ticked on the check.
- **After removing self-check you get "down" messages** → delete the check at https://healthchecks.io/checks/.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
