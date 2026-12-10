# Security Policy

AI Playbooks runs on people's servers, driven by their AI agent. A flaw here can mean commands on
someone else's machine, so please report privately.

## Reporting

Use GitHub's **private vulnerability reporting**: the repository's *Security* tab → *Report a vulnerability*.
Please don't open a public issue or PR for security problems.

Include: affected version/tag, the playbook or core file, steps to reproduce, and impact.
You'll get an acknowledgement within 7 days.

## In scope

- Anything that lets untrusted input (email content, web responses, a malicious playbook field) cause
  command execution, file writes outside the install root, or secret disclosure.
- Prompt-injection paths that bypass the autonomy levels described in DESIGN.md §3.
- Uninstall deleting anything it did not create.
- Secrets appearing in logs, history, AI prompts, reports or the `aipb export` support bundle (it is
  anonymized twice and never includes `secrets/`; a leak there is a security bug, please report it privately).

## Supported versions

Only the latest release receives fixes during v0.
