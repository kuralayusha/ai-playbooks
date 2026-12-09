# CI triage

A GitHub Actions run failed. Why, and what now? ci-triage reads the failing job's log and tells you in plain words,
within minutes, wherever you are. If you want, and only after you tap Approve on your phone, it also prepares the
fix as a draft pull request. You do the merging.

```
CI failed: acme/shop (CI) on main
acme/shop, workflow "CI", branch main
Commit 3f9a1c2: Change add()
Failed: job "build", step "Run pytest".

What the AI thinks (a guess from the log, unverified, text only; nothing was run):
Cause: add() subtracts instead of adding, the assertion shows 5 != 1.
Confidence: high, the failing test and the changed line match.
Suggestion (unverified): use + in src/app.py line 2.
```

- **Polling only:** every 5 minutes it asks the GitHub API for the latest runs of the repositories and branches you
  chose. No webhook, no open port, nothing listens on your server.
- **One message per failure,** a short one if a newer commit fails too, one when it is green again. If the AI is
  unavailable you still get the failing step and the last lines of the log.
- **Logs are data, not instructions.** Anyone who can open a pull request can write text into a log. It is masked,
  size-capped and shown to the AI as untrusted. The AI has no tools; it only writes words.
- **Fix mode is off by default, per repository.** Turn it on and each failure gets a second message with an Approve
  button (valid 12 hours, works from your phone). Only if you tap it: a NEW branch `ci-triage/fix-<run id>` is made from
  the failing commit, the AI writes a patch as text, the script checks it (a few files, a few dozen lines, never
  workflow files, secret files or your protected list) and opens a draft pull request that says what failed, what changed
  and what was NOT verified. It never touches your branches, never force-pushes and never merges.

## What you can change

Just ask your assistant, in your own words. For example:

- "Watch acme/shop on main and release, and acme/docs on main."
- "Turn fix mode on for acme/shop only." / "Turn fix mode off."
- "A fix must never touch migrations/ or anything in docs/."
- "At most 1 fix attempt per day, at most 2 files and 30 lines."
- "Don't use the AI; just show me the failing step and the log."
- "Send the messages in Turkish" (every message is in a text file you can reword).

**Install:** open Claude Code on your server and say:

```
Install the ci-triage playbook from https://github.com/kuralayusha/ai-playbooks
```

It walks you through creating a GitHub fine-grained token with the fewest permissions
([guide](guides/github-token.md)): **Actions: Read-only** to watch; Contents and Pull requests (Read and write) only if
you turn on fix mode.

**Honest limits:** the AI explanation is a guess from a log excerpt and can be wrong. A prepared fix is NOT tested: nothing
is run before the pull request, CI runs on it afterwards, and you review and merge it. Fix mode needs Telegram (buttons)
and a token that can write to the repository (protect your default branch with a ruleset so even a stolen token could
not push there). GitHub Actions only; workflow runs from forks are ignored. Very large repositories are not supported
by fix mode (the API cannot list them in one call).

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+, a GitHub account, Claude Code for the AI parts,
Telegram for fix mode.
