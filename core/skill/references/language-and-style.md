# Language and look of notifications

Scripts run without an AI, so every alert text must already exist in the user's language when it is sent.
You provide that at install time. Design: DESIGN.md §22.

## 1. Pick the language

- Use the language the user has been writing to you in. Say which one you chose and that it can change any time:
  "I will send notifications in Turkish. Tell me if you prefer another language."
- If it is unclear (mixed languages, one-word messages), ask once. Never guess silently.
- Set it: `aipb language set tr` (a code like `tr`, `de`, `es`, `fr`, `pt-br`). `aipb language auto` goes back
  to English. `aipb language show` tells the current setting and whether the core texts have that language.
- English is always the fallback: a missing or broken translation can never stop an alert.

## 2. Translate every playbook (the assistant does this, once per playbook and language)

Do it right after the language is known, for each installed playbook (`aipb list`), and again whenever you
install or update a playbook. The catalogs live in the playbook's code folder:

1. Read `<root>/playbooks/<id>/code/messages/en.json` (flat `"key": "text with {placeholders}"`).
2. Write `<root>/playbooks/<id>/code/messages/<lang>.json` with the same keys.
   - Keep every `{placeholder}` exactly as it is, same names, same count. Never translate the text inside braces.
   - Keep it short and natural, the way a person writes to a friend. No word-by-word translation.
   - Do not translate brand names, commands (`aipb ...`), file paths, URLs or technical identifiers.
   - Keep emoji and line breaks (`\n`) where they are. Numbers and dates stay neutral (e.g. `2026-12-08 14:30`).
   - Plurals: if the playbook has `x.one` / `x.other` style keys, translate both.
3. Run `aipb i18n check <id>`. Fix every problem it prints (it names the key and the file) and run it again
   until it prints "All messages are translated and consistent." Exit code 1 means problems remain.
4. Show the user 2 example messages in their language and ask whether the tone is right.
5. Tell them: "If you want different wording, say so, or edit `messages.json` (the file next to the `messages`
   folder). It wins over every translation."

`aipb i18n check` (no id) checks the core's own texts; `aipb i18n check --all` checks everything.
`aipb doctor` ends with a note such as "12 message(s) are not translated to 'tr' yet; English is used for
them." That note never blocks anything. When you see it, translate the missing keys.

The core already ships its own texts (reminders of open problems, quiet-hours digest, approval buttons, test
message) in English, Turkish, German and Spanish. For another language, copy `core/messages/en.json` to
`core/messages/<lang>.json` in the installed core folder and translate it the same way. Wording the user prefers
for the core goes into `<root>/core/messages.json` (same flat format).

## 2b. Optional: Claude translates changing messages each time

ASK the user at install, in plain words with an example, whether to turn this on (default is off):
"Messages the playbooks already know are translated once at install (free, always work). Messages with
changing details, like raw error text, can also be translated by Claude each time; it costs one AI call per
message, adds a few seconds, and if Claude is unavailable the original English goes out. Want that?"
Turn it on or off with `aipb language translate on|off` (setting `AI_TRANSLATE` in core.env).

- It only applies when the language is not English; core test messages and digests are never sent to the AI.
- Every failure (AI down, login expired, budget reached, a suspicious answer that lost numbers or URLs)
  sends the original text. If Claude doesn't answer within a minute, the original message goes out (30 seconds
  for critical alerts); change it with `AI_TRANSLATE_TIMEOUT` / `AI_TRANSLATE_TIMEOUT_CRITICAL` in core.env (5-300).
- Repeated identical messages come from a small cache and cost nothing. Each translation counts as one AI
  call against the daily budget (default 200 a day; `unlimited` is possible, see `aipb ai-test`).

## 3. Explain the symbols (at welcome time)

Notifications start with a small symbol for how serious they are. Nobody knows what it means until told.
When the FIRST notification channel is set up:

1. Run `aipb channel test <id>` and ask the user whether the message arrived.
2. Run `aipb legend` and show its output to the user in their language, for example:
   `🔴 Critical: needs you now`, `🟠 Warning: worth a look soon`, `🟢 Resolved: the problem is over`,
   `ℹ️ Info: for your information`. The legend reads the current settings, so it is always correct.
3. Say that this can be changed any time: other symbols, plain text tags like `[WARNING]`, or no symbols.

Playbooks may use their own emoji inside message bodies; the legend explains only the four severities.

## 4. Change the symbols

The user can just ask. You run:

| Wish | Command |
|---|---|
| See what is set | `aipb icons show` |
| Text tags instead of emoji | `aipb icons style plain` (`[INFO] [WARNING] [CRITICAL] [OK]`, translated) |
| No symbols at all | `aipb icons style off` |
| One symbol of their own | `aipb icons set critical 🚨` (severities: info, warning, critical, resolved; a short text works too) |
| Back to the defaults | `aipb icons reset` (or `aipb icons style default` to keep their own symbols) |

A symbol you set wins in every style. Email subjects use the same symbols. After a change, run `aipb legend`
again and show it, so the user sees what their notifications will look like.

## Checklist when you finish

- The language was said out loud to the user and can be changed.
- Every installed playbook has `messages/<lang>.json` and `aipb i18n check --all` is clean.
- The user saw 2 translated example messages, and the symbol legend after the first channel test.
