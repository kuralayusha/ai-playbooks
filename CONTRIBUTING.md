# Contributing

Thanks for helping. This project installs things on people's servers through their AI agent, so the bar
for safety and cleanliness is high. Please read [DESIGN.md](DESIGN.md) first.

## Before you write code

- **New playbook?** Open an issue with the "Playbook proposal" template first. We agree on scope before code.
  A playbook does one job. If your idea only changes *where* something is delivered or a parameter, it is
  an option on an existing playbook, not a new one.
- **New panel widget or data source?** Open an issue with the "Widget proposal" template first. Read
  [PANEL.md](PANEL.md); the widget set is deliberately closed and playbooks never ship HTML or JavaScript to the panel.
- **Core change?** Open an issue describing the problem. Core changes need a maintainer review (CODEOWNERS).
- **Bug from your server?** Use `aipb kb report <slug>` or the bug template, and attach the output of
  `aipb export` (see below). Remove hostnames, IPs, emails and tokens you still see.

## Scope

- Linux servers, Claude Code. Other agents are welcome to work, but we only test Claude Code.
- No laptop/desktop-specific features, no cloud-scheduled agents (for now).

## Requirements for a playbook PR

1. **`playbook.json` is complete:** id, version, `core_min`, entry, schedule, questions, data classes
   (`history_default`, `retention_days`, `max_mb`), network endpoints it contacts, `autonomy_max`
   and its allowlists.
2. **Dependencies:** Bash and the Python 3.9+ standard library only. Never install system packages.
3. **All side effects go through `aipb`** (files, schedules, links). No direct `crontab` edits, no writes
   outside the playbook's own folder. This is what makes uninstall reliable.
4. **Tests pass on the CI matrix**, including the **clean-uninstall test**: the snapshot diff after
   install → run → uninstall must be empty.
5. **Data:** a playbook's history defaults to `none` (core's event store for the panel is separate, DESIGN.md §8 and §26.5). Secrets never appear in logs or AI prompts (there is a test for this).
6. **Questions follow the format** in DESIGN.md §11: plain words, each option with "what happens" and an
   example, a recommendation with the reason, and how to change it later.
7. **Human steps have a guide** in `core/guides/` (or the playbook's `guides/`): direct links, click-by-click,
   common problems, "last verified" date.
8. **Size limits:** SKILL.md ≤ 150 lines, INSTALL.md ≤ 200 lines.
9. **Unattended autonomy:** playbooks reading untrusted input (email, web pages, user content) are capped
   at level 0. Level 2 remediations must be an explicit allowlist, with attempt limits.
10. **Panel block (when it has one):** `playbook.json` may carry a `panel` block and a structured `requires` block
    (see [PANEL.md](PANEL.md)). If present, they validate against `panel/schema/` (`aipb panel check`), contain no
    HTML, scripts or commands, expose no secret key through a source or `config`, and keep `core_min` consistent. A
    playbook without a block is fine; the panel uses a generic template. Playbooks cannot add widget types.

## Playbook INSTALL.md

Users install with one line: `Follow https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/playbooks/<name>/INSTALL.md`.
Your INSTALL.md is written for the agent and **must start by pointing to `core/INSTALL.md` of the same
tag**. Don't hard-code a tag (you don't know it when you write the file); refer to the URL the agent was
given. Core's step 0 downloads and verifies the release, checks the server and installs core, and leaves
the agent with `<rel>` (the extracted release) and `<aipb>` (the installed CLI). Template:

````markdown
# Install <Playbook name>

> For the AI agent. Talk to the user as described in core/INSTALL.md ("Talking to the user").

## Step 0: core
Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/<name>/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/<name>/`.

## 1. Explain
<What it does, in 2-3 plain sentences. What it sends to the AI provider, and what it stores.>

## 2. Check
`<aipb> preflight --json --network <host:port,...>` <only the hosts this playbook needs>

## 3. Ask
<Each question from playbook.json in the DESIGN.md §11 format. Secrets: `<aipb> secret set ...`.>
<Channel: if `<aipb> channel list` shows none configured, set one up (manager skill, references/channels.md).>
<Delivery: a playbook that sends messages declares `delivery.kind` (alert or report) and has no CHANNELS question.
After the install, run the delivery step (manager skill, references/delivery.md): notify at all? which channel?
when? alone or in a bundle? It ends with `<aipb> delivery route set <id> --mode on --channels ...`.>

## 4. Install and test
`<aipb> install <rel>/playbooks/<name> --answers <file>`, then `<aipb> run <id>`; confirm the user got
the test notification.

## 5. Finish
Tell the user how to change settings and how to remove it (`<aipb> uninstall <id> --data ...`).
Delete the download: `rm -rf <work>`.
````

## Panel changes

Changes under `panel/` need maintainer review (CODEOWNERS). Keep `panel/schema/`, its mirror `core/schema/`, `PANEL.md` and the examples in step (edit only `panel/schema/`, then run
`python3 scripts/sync_schema.py`; `--check` exits 1 if the mirror is stale),
add a hostile-input test for every new rendered value (mail subjects, page titles and log lines are attacker text), and
keep the Playwright + axe-core run green in both themes (test tooling only; the panel itself has no build step and no
dependencies beyond its vendored libraries). See DESIGN.md section 26.

## Releases (maintainers)

Bump `core/VERSION`, commit, then tag `v<version>` and push the tag. `.github/workflows/release.yml`
runs the tests, builds `ai-playbooks-<tag>.tar.gz`, `panel-<tag>.tar.gz` (the optional web panel) and `SHA256SUMS`
with `scripts/release.py` (`git archive` of the tagged commit without `tests/`, `panel/tests/`, `.github/`, `scripts/`)
and publishes the release.
Try it locally with `python3 scripts/release.py <version>` (output in `dist/`).

## Security rules (non-negotiable)

- No code downloaded at runtime. No `curl | bash`. No obfuscated code. No telemetry.
- Every network endpoint the playbook contacts is declared in `playbook.json`.
- Secrets only through `aipb secret`. Files with secrets are 0600.
- Report vulnerabilities privately, see [SECURITY.md](SECURITY.md). Don't open a public issue.

## AI-assisted contributions

Welcome. You are still the author: you ran the tests, you read and understand every line, and the PR
template checkbox says so. Unreviewed bulk output will be closed.

## Process

- Fork, branch, PR against `main`. Fill in the PR template.
- Sign off your commits (`git commit -s`), certifying the [DCO](https://developercertificate.org/).
- Keep PRs small: one playbook or one core change per PR.
- Versioning is semver. The `aipb` CLI and `playbook.json` schema are the public interface; breaking
  changes only in a major version, with a migration.
- Maintainers run the real-agent install tests before release; you don't need to pay for API usage.
- Out-of-scope PRs may be closed politely, with a reason.

## Running tests

```
python3 -m unittest discover -s tests -v
```

The install tests run in a sandbox (fake `HOME`, fake crontab). CI also runs them in containers with a real crontab.

## Code of conduct

This project follows the [Contributor Covenant 2.1](https://www.contributor-covenant.org/version/2/1/code_of_conduct/).
Report problems to the maintainer privately through GitHub.

## Reporting a problem with `aipb export`

`aipb export [--playbook ID] [--out FILE]` prints one Markdown bundle you can paste into a GitHub issue. It is
made on your server and sent nowhere; read it first. It contains: aipb, OS and Python versions; whether Claude
Code is found; each installed playbook's version and whether you changed it (which shipped files you edited or
added, their sha256, a short diff, and the names of settings that differ from the defaults); the types of your
notification channels; the schedule lines aipb owns; `aipb doctor`; the last 30 lines of each playbook's
`run.log`; and the anonymized knowledge-base entries. It is safe because every part passes the same
anonymizer as `aipb kb report` (IPs, host names, emails, home paths, your user name, tokens, every value stored in
`secrets/` and in channel settings) and then the AI-prompt masker over the whole text. Nothing from `secrets/`
is written out. Editing a playbook is fine: it only shows up as "customized" so we can reproduce your case.
