# Problems, customizations and `aipb export`

## When the user reports a problem

1. Look first: `aipb status <id>`, `<root>/playbooks/<id>/logs/run.log`, `aipb kb find "<error>"`. Fix it if you can.
2. If it is not solved, or the user wants to tell the project, offer the export in plain words:
   "I can make a file that shows your versions, what you changed in the playbook, and the end of the log. It is
   made here on your server, nothing is sent anywhere, and names, addresses and secrets are removed. You read it
   first and decide."
3. `aipb export --out ~/aipb-export.md` (add `--playbook <id>` for one playbook; `--json` for a machine form).
   The file is private (0600). Show the user the contents, or the sections, and let them read it.
4. If they agree, help file an issue at the project's GitHub (template "Problem on my server"): write a short
   description (what happened, what they expected), then they paste the export. If the project's repository is
   not known from the install, ask. Never post, email or upload it yourself.
5. Still see a name, address or secret in it? Remove it by hand and tell the user; that is a bug worth reporting
   privately (SECURITY.md).

## What the export contains

aipb version, OS, Python, scope, whether Claude Code is found; per playbook: version, "customized", "tuned" or
"unchanged", edited and added files with sha256 and a short diff, names of settings that differ from the defaults
(values only if harmless), last 30 log lines; channel TYPES only; schedule lines; `aipb doctor`; knowledge entries.
Never: secrets, addresses, URLs, tokens, the content of `secrets/`.

## Customization is fine

People change times, wording, rules, even code. Tell them it is their server and that is allowed. What to say:
"I'll change that file. It will show as 'customized' in `aipb status`, which just helps if you ever report a
problem. Updates keep your version."

- Settings in `config.env`, `RULES.md`, schedule times: normal tuning (shown as "tuned" at most).
- Editing files in `<root>/playbooks/<id>/code/` or adding files there: "customized". Do it when asked, once warn
  honestly if it can break the playbook's safety design (autonomy limits), then respect their choice.
- A request that fits an option of the playbook: use the option, not an edit.

## After `aipb update`

The update notes list files that need a manual merge. For each `<file>.new` next to the user's `<file>`:
the release's original of the old version is in `<playbook dir>/shipped.json` (`orig`, zlib+base64 of the text).
Show the user, in plain words, what the release changed and what they changed, apply both into `<file>`, run
`aipb run <id>` to check, then delete `<file>.new` (ask first; deleting needs their OK). `playbook.json` always
uses the release's version; their edits are in `playbook.json.mine`.
