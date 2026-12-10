# Page watch

Watch public web pages and get one sentence when something changes: the price dropped, it is back in stock,
a new announcement appeared.

```
Blue kettle - Example Shop: Price dropped from 49.90 € to 39.90 €.

Page: https://shop.example/kettle
Checked: 2026-12-09 08:07 CET
```

- **You list the pages**, each with what you care about in plain words (`price`, `stock`, or anything), an
  optional text snippet near the value ("Price:"), and how often to look (30 minutes to days).
- **Prices and stock are read by rule**, no AI needed. Other text changes get one AI sentence (only the changed
  lines, secrets masked), or a plain "Page changed: <title>" with the before/after lines if the AI is off.
- **Calm by design:** a cooldown per page, one message when a page cannot be opened and one when it is back,
  and a page that changes on every visit is muted automatically, with a hint how to narrow it down.
- **Polite and safe:** public pages only (no logins, no cookies, private and internal addresses refused),
  `robots.txt` is obeyed (a disallowed page is skipped and you are told), size and time limits.
- Keeps only the last snapshot per page (a hash and a short excerpt). Optional history, off by default.

## What you can change

Just tell your assistant, in your own words, for example:

- "Watch this shop page and tell me when the price drops or it is back in stock."
- "On the news page, only tell me about new announcements, at most once a day."
- "Check the appointment page every hour, the others once a day."
- "This page changes every time; only look at the text after \"Price:\"."
- "Stop watching the old page."
- "Send one evening summary instead of single messages." (custom code: marked as customized, kept across updates)

**Install:** open Claude Code on your server and say:

```
Install the page-watch playbook from https://github.com/kuralayusha/ai-playbooks
```

**Honest limits:** it reads the HTML the server sends. Pages that need JavaScript, a login or a captcha to show
their content cannot be watched. The schedule runs hourly, so one hour is the shortest practical interval.
Some shops block servers; then the page is reported as unreachable, not worked around.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.4.0+. Claude Code only for the optional AI sentence.
