# Install AI Playbooks (for the AI agent)

> **For the AI agent.** The user gave you the link to this repository, for example
> "Install https://github.com/kuralayusha/ai-playbooks" or "Install the uptime playbook from
> https://github.com/kuralayusha/ai-playbooks". Follow this file. The user sees only what you tell them,
> in their own language and plain words.

## 1. Find the release to install

Only released, checksummed versions are installed, never `main`.

- The user named a tag (`v0.2.1`, or a link containing one): use it.
- Otherwise the latest release:
  `curl -fsSL https://api.github.com/repos/kuralayusha/ai-playbooks/releases/latest`, field `tag_name`
  (no `curl`: `wget -qO- <url>` or Python `urllib`). No release found: tell the user and stop.

## 2. Follow the core installer

Read `https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/core/INSTALL.md` and follow it
from the top. It is a step-by-step wizard that starts with asking what to call you and a short hello (before anything is done on the
server), then downloads `ai-playbooks-<tag>.tar.gz` and `SHA256SUMS` from
`https://github.com/kuralayusha/ai-playbooks/releases/download/<tag>/`, verifies the checksum, checks the
server, installs the core and tests that the AI can run on its own. Nothing is piped into a shell.

## 3. What to install after the core

- The user named a playbook (`<name>`): continue with `<rel>/playbooks/<name>/INSTALL.md`.
- No playbook named: run `aipb catalog`, show what exists with its `pitch` and `customize` examples,
  and ask with your question tool what to add (step 4 of the wizard), or whether the core alone is enough.

## If the core is already installed

`aipb version` shows the installed core. If this is an update request ("Update AI Playbooks from ..."),
follow "Updates" in `core/skill/references/help.md` instead of installing again. Never reinstall over an
existing install.

## Pinning a version

A user who wants an exact version can give the tag directly:
`Follow https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/playbooks/<name>/INSTALL.md`
