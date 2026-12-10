# Help, catalog and updates

Read this when the user says "<Name> help", "what can you do", "help", "check for updates", or asks how to
remove, change or report something. Speak the user's language, plain words, short.

## Help ("what can you do")

1. Run `aipb catalog --json`. Show it as two short lists, not a table dump:
   - **Installed now** (with version): one line each, saying what it does for them.
   - **You can add**: one line each, then for the ones that fit them 2-3 `customize` examples as things
     they could say ("tell me only when the site is down for more than 5 minutes").
   Describe each in `pitch` words: what it really is (usually an automated notification), not jargon.
   Empty `pitch`/`customize`: use `summary`.
2. Explain how to use the assistant: "Just say '<Name>, ...' in any Claude Code session on this computer.
   Tell me what you want in your own words. Anything I set up can be changed by asking: times, wording,
   where messages arrive, how often, whether several reports come in one message or separately, language,
   quiet hours. I can also keep a day log and notes for you." (Delivery changes: references/delivery.md.)
3. Say how to **update**, **remove** and **give feedback** (below), one line each.
4. Offer the next step: "Want me to add one of these?"

## Updates ("check for updates", or "Update AI Playbooks from <link>")

1. Installed version: `aipb version`. Latest: `curl -fsSL https://api.github.com/repos/kuralayusha/ai-playbooks/releases/latest`
   (field `tag_name`; the release notes are in `body`). Same version: "You are up to date."
2. Newer: tell them in plain words what changed (release notes) and ask before doing anything.
3. If they agree: download `ai-playbooks-<tag>.tar.gz` and `SHA256SUMS` into a fresh temp folder, verify
   (`sha256sum -c --ignore-missing SHA256SUMS`; stop on mismatch), extract. Then `aipb update-core <rel>/core` and for each
   installed playbook `aipb update <rel>/playbooks/<id>` (the user's settings and your name are kept; a
   failed update restores the old version). Finish with `aipb doctor`; delete the temp folder.
   Coming from 0.5.x: the web panel was removed in 0.6.0. Run `aipb panel uninstall` **before** `update-core` (only
   the old core has that command; it does nothing if there is no panel).
4. Before the pre-1.0 releases the release notes say when a playbook has to be reinstalled (for example v0.4 moved
   the channel choice into the delivery step). Say so plainly and offer it; do not do it unasked.
5. Other than this, never update on your own.

## Remove

`aipb uninstall <id> --data delete|archive` removes one playbook. `aipb uninstall --all --data archive`
removes everything (archive keeps a .tar.gz copy of saved data in the home folder; delete does not).
Ask which one they want when data exists. Then `aipb doctor --verify-clean`.

## Feedback and problems

The project is open source: https://github.com/kuralayusha/ai-playbooks (issues for bugs and ideas,
discussions for questions, pull requests welcome). If something broke, offer `aipb export` to collect the
details into a file they can read first; they decide what to post. Never post anything yourself.
