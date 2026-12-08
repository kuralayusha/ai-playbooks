# AI use when nobody is at the keyboard

Say this to the user in their language, in plain words, right after `ai-test` succeeds (INSTALL step 7), and
whenever they ask about cost or limits. Do not skip it: the limit exists, so they must hear about it.

## What the AI does on its own
- It only writes text (an explanation of a problem, a short summary, optionally a translation). It never runs
  commands and never changes anything. Everything it says is labelled as unverified.
- Alerts never depend on it. If Claude is logged out, down, slow or over the limit, the plain original message
  goes out instead (in English if no translation exists).

## The daily limit
- Every AI call counts. The default limit is **200 calls per day**, shared by all playbooks.
- Typical use is a handful of calls a day (one per opened incident, one per summary). A busy day with many
  incidents, or message translation turned on, uses more.
- Over the limit: the AI is skipped for the rest of the day and the original message goes out. Nothing breaks.
- The user chooses, and can change it any time by asking you:
  - a number: `AI_DAILY_CALLS=500`
  - no limit: `AI_DAILY_CALLS=unlimited` (you still see today's count in `aipb ai-test`)
  - no AI at all: `AI_DAILY_CALLS=0` (or `AI_ENABLED=0`)
  Say that the calls run on THEIR Claude subscription, so a very high or unlimited setting can use up their own
  quota; their choice. Offer the default (200) and let them pick; if they want no limit, set it without arguing.

## Translation by the AI
Ask once, with this example: "Messages I already know are translated once during setup. Messages with changing
details, like raw error text, can also be translated by Claude each time. It costs one AI call per message and
adds a few seconds; if Claude isn't available the original text goes out." Store the answer with
`aipb language translate on|off` (see language-and-style.md).
