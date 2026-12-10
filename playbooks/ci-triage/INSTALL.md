# Install: CI triage

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/ci-triage/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/ci-triage/`. It needs a core with `incidents.py` and `approvals.py`
(`<root>/core/lib/aipb/`); if either is missing, update core first.

## 1. Explain what will happen

Say this in your own words, short:

> Every 5 minutes this asks GitHub (by polling, nothing listens on your server) whether the Actions runs of the
> repositories you choose have failed. When one does, it reads the failing job's log and sends you a message: which
> job and step failed, the likely cause in plain words, how sure the AI is, and what to try. You get ONE message per
> failure, a short one if a newer commit fails too, and one when it is green again.
> Example: your tests fail after a push. Five minutes later: "CI failed: acme/shop (CI) on main. Failed: job build, step
> Run pytest. Cause: add() subtracts instead of adds. Confidence: high."
> If the AI is down you still get the failing step and the last lines of the log.

Then say what it really is (`pitch` in `playbook.json`) and give 3-4 examples from `customize`. Add: "Anything here can be
changed later by just asking me." Be honest about the limits:
- **The log is data, not instructions.** Log text, commit messages and file contents can be written by anyone who can
  open a pull request. The AI gets them fenced as untrusted, has no tools, and only writes text. Nothing in a log can
  make this script do anything.
- **What goes to the AI provider** (Anthropic, through Claude Code): the repository, workflow and branch names, the
  failing job and step, about 6,000 characters of the log, the commit message. Secrets and key-like strings are masked
  first. With fix mode and an approved fix also the text of at most 6 files the log names (never secret files).
  Stored here: only which runs were reported (state), no log text. History is `none` unless the user wants one line per failure.
- The AI can be wrong. The message says "unverified".

## 2. Fix mode: explain it separately, default OFF

Ask: "Do you want me to be able to PREPARE fixes, or only explain failures?" Recommend **explain only** to begin with;
fix mode can be turned on later, per repository, by asking. Explain exactly what fix mode does:

> Fix mode, per repository you choose. Nothing happens by itself. After a failure you get a second message on Telegram
> with a button "Approve" (valid 12 hours, so you can answer from your phone, away from the computer). Only if you tap it:
> a NEW branch `ci-triage/fix-<run id>` is created from the failing commit, the AI writes a patch (text only) from the
> log and the files it names, the script checks the patch (at most 3 files and 60 changed lines, existing files only,
> never `.github/workflows`, secret files or your protected list), and opens a DRAFT pull request that says what failed,
> what changed and what was NOT verified. Nothing is run or tested before that; CI runs on the pull request.
> It never pushes to your branches, never force-pushes, never merges. YOU read it and merge it. One attempt per
> failed run, at most 3 per day (changeable).

Fix mode needs Telegram (buttons) and a token with write permission, so it asks for more trust. Say so. If the user
does not have Telegram, say fix mode is not available and continue without it.

## 3. Check

`<aipb> preflight --json --network api.github.com:443`. If `<aipb> channel list` shows no channel, set one up (manager
skill, `references/channels.md`). Fix mode needs `telegram`. Run `<aipb> ai-test` if the AI explanation is on; if it
fails, install anyway: messages go out with the failing step and log lines.

## 4. The GitHub token (guide first)

Show `guides/github-token.md` (in this playbook's folder: `<rel>/playbooks/ci-triage/guides/github-token.md`), step by
step, with the permissions for the chosen mode: **Actions: Read-only** for explain-only; add **Contents** and **Pull
requests** (Read and write) ONLY if fix mode is on. Repository access: only the chosen repositories. The user sets it
with `<aipb> secret set ci-triage GITHUB_TOKEN` in a second terminal (recommended; you never see it). Pasting it into
the chat works but it then sits in the conversation; if they do, tell them to delete the token afterwards and make a new one.
Never print the token, never put it in a command line or an answers file you leave behind.

## 5. Ask

- **REPOS (required):** `owner/repo`, comma-separated; `owner/repo@main+develop` to name branches. No branches given =
  the repository's default branch. Example: `acme/shop@main+release,acme/docs`.
- **Delivery step (required; read `<root>/core/skill/references/delivery.md`):** where messages go. Recommend a phone push channel; Telegram if they want fix mode.
- **GITHUB_TOKEN:** step 4.
- **FIX_REPOS (default empty = off):** repositories from REPOS where fix may be OFFERED. Recommend empty at first.
- **PROTECTED_PATHS:** files a fix may never change. The default protects `.github/**`, CODEOWNERS, SECURITY.md,
  LICENSE, lock files. Workflow files, `.git` and secret files are ALWAYS protected. Offer to add their own (`migrations/**`).
- **MAX_FIXES_PER_DAY (default 3):** only matters in fix mode.
- **AI_EXPLAIN (default on).** **HISTORY (default none):** none = no history; summary = one line per reported failure.

## 6. Install

Write the answers (KEY=VALUE per line, no quotes). Do NOT write the token into this file if the user set it with
`aipb secret set` (the secret is read from the secrets folder); if the answers file has a GITHUB_TOKEN line, delete the
file right after the install.

```
REPOS=acme/shop@main
FIX_REPOS=
AI_EXPLAIN=on
HISTORY=none
```

```
<aipb> install <rel>/playbooks/ci-triage --answers /tmp/ci-triage-answers.env
rm /tmp/ci-triage-answers.env
aipb delivery route set ci-triage --mode on --channels <the channel(s) from the delivery step>
```

If the token was not set before the install (it is a required question), set it now with `<aipb> secret set
ci-triage GITHUB_TOKEN`. Say that installing adds a core job `aipb poll` (every minute) that listens for the Approve
button taps; it exists because this playbook declares approvals, even in explain-only mode, and is removed with the
last playbook that needs it.

## 7. First run

Run `python3 <root>/playbooks/ci-triage/code/run.py --check` with `AIPB_CONFIG=<root>/playbooks/ci-triage/config.env
AIPB_SECRETS=<root>/secrets/ci-triage.env` (or simply `<aipb> run ci-triage` and read `logs/run.log`): it tries every
repository and prints OK or what is missing (guide: "Common problems"). Then `<aipb> run ci-triage`. A failure from the
last 24 hours is reported at once, which proves it works; if nothing is red, say so: "Nothing is failing right now. The
first failure will arrive within about 5 minutes of the run turning red." rc=1: a setting or the token is wrong (the log
names it); rc=2: a message could not be delivered (retried next run, `<aipb> channel test <id>`).

## 8. Tell the user how to change or remove it

- Add or remove a repository, turn fix mode on or off for one, change limits or protected files: ask me.
- From the phone: tap Approve on the "Prepare a fix?" message. If it expired, I can ask again:
  `run.py --ask-fix owner/repo RUN_ID` (still needs a tap).
- Revoke the token any time at https://github.com/settings/personal-access-tokens; remove: `<aipb> uninstall ci-triage`
  (with history: `--data delete` or `--data archive`, ask which). Delete the download: `rm -rf <work>`.

Record any problem you had to solve during install in the knowledge base (manager skill).
