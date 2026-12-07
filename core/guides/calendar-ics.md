# Get the secret iCal address of your calendar

Why: the daily brief reads your calendar through a private web address (an "iCal" or ".ics" link). It only
reads; it cannot change or delete anything.
Last verified: not yet (drafted 2026-12-07)

**Warning: this address is a secret.** Anyone who has it can read every event in that calendar, without a
password. Don't paste it into a chat, a ticket or a screenshot. Set it with
`aipb secret set daily-brief CALENDAR_URLS` in your own terminal (hidden input). If it ever leaks, reset it
(see each section below) and set the new one.

## Before you start
- Use a computer (some of these settings are not in the phone apps).
- You can give several calendars, separated by a space.

## Google Calendar
1. Open https://calendar.google.com on a computer.
2. On the left, under "My calendars", hover over the calendar, click the three dots, then "Settings and sharing".
   (Direct page: https://calendar.google.com/calendar/u/0/r/settings)
3. Scroll to "Integrate calendar".
4. Copy **"Secret address in iCal format"** (it ends in `basic.ics`). Do not use "Public address".
5. To cancel it later: on the same line click "Reset" (the old address stops working at once).

## Apple Calendar (iCloud)
1. On a Mac, open the Calendar app. In the sidebar, right-click the calendar (or click the broadcast
   icon next to it) and choose "Share Calendar...".
2. Tick **"Public Calendar"**. Calendar shows a web address starting with `webcal://`. Click "Copy Link".
3. That `webcal://` address works as it is. It is called "public" only because it needs no password: the link is
   long and random, but treat it as a secret.
4. To cancel: untick "Public Calendar".
- iCloud on the web has the same switch: https://www.icloud.com/calendar, click the share icon next to a calendar.

## Outlook / Microsoft 365 (outlook.com or work account)
1. Open https://outlook.live.com/calendar (work account: https://outlook.office.com/calendar).
2. Click the gear icon, then "View all Outlook settings". Direct page:
   https://outlook.live.com/mail/0/options/calendar/SharedCalendars
3. Open "Calendar", then "Shared calendars".
4. Under "Publish a calendar": pick the calendar, set permissions to **"Can view all details"**
   (or "Can view when I'm busy" if you only want times), click "Publish".
5. Copy the **ICS** link (not the HTML link).
6. To cancel: click "Cancel publishing" on the same page.
- Work or school accounts: your administrator may have switched publishing off. Then there is no link; ask
  them, or use another calendar.

## You'll know it worked when
The assistant fetches the address and tells you how many events it found for today, and your next brief
shows them.

## Common problems
- **"the address was refused (HTTP 404)", or 403 / 410** → the link was reset, cancelled or copied incompletely
  → copy it again.
- **"answered, but not with a calendar"** → you copied the HTML or "public" page link → use the one that ends
  in `.ics` (Outlook: the ICS link; Google: "Secret address in iCal format").
- **"the address didn't answer"** → the server had no internet for a moment, or the provider is down → it
  tries again with tomorrow's brief.
- **An event is missing** → complex repeating events ("second Tuesday of every other month", rules the brief
  doesn't read) may be missed. The brief says when it met such a rule.
- **Times are off by hours** → the calendar uses a time zone the brief doesn't know; tell the assistant which one.
- **Work calendar blocked** → some companies forbid publishing. Don't work around your IT rules.

## If your screen looks different
Paste a screenshot into the chat (with the address hidden); the assistant will guide you from what it sees.
