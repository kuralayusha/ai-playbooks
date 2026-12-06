# AI Playbooks

**Prompt-installed automations and a self-healing personal assistant for your Linux server.**
Built and tested with [Claude Code](https://claude.com/claude-code).

> Status: early development (v0). Core installer is being built; no playbooks are released yet.

## The idea

You don't copy-paste scripts. You give one line to the AI agent running on your server:

```
Follow https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<version>/playbooks/<name>/INSTALL.md
```

The agent checks your server, explains in plain words what it will do, asks a few questions,
installs the playbook, sends you a test notification, and tells you how to change or remove it.

- **Core = the assistant.** It keeps track of everything installed, fixes problems, and remembers
  what it learned about *your* server.
- **Playbooks = its abilities.** Each one does one job (e.g. "watch my API and tell me when it's down",
  "summarize yesterday's email every morning").
- **Channels = how it reaches you.** Email, Telegram, ... set up once, used by every playbook.

## Principles

- **Same install everywhere.** The agent runs one tested installer (`aipb`); it doesn't improvise.
  When something breaks, the agent diagnoses and fixes it, and records the fix.
- **Clean uninstall.** Every change is journaled before it happens. Removing a playbook leaves no trace;
  CI proves it by comparing filesystem snapshots.
- **Your data stays small.** Nothing is kept by default. If you choose history, it has a retention period
  and a size cap.
- **Alerts never depend on the AI.** If the AI is down or out of quota, you still get the raw alert.
- **No unattended free-form commands.** When nobody is watching, the AI can only diagnose, or apply fixes
  the playbook explicitly allows.
- **No dependencies.** Bash and the Python 3 standard library. No pip, no npm, no system packages installed for you.

## Requirements

- Linux server (Ubuntu, Debian, RHEL family tested in CI), Python ≥ 3.9, cron
- [Claude Code](https://claude.com/claude-code) on that server
- macOS works experimentally (it must stay awake). On Windows, use WSL; the assistant walks you through it.

**Other agents:** playbooks use the open [Agent Skills](https://agentskills.io) format, so Codex CLI or
Gemini CLI will probably work, but only Claude Code is tested.

## Install

Open Claude Code on your server and paste one line, with the playbook name and a released version tag
(see [Releases](https://github.com/kuralayusha/ai-playbooks/releases)):

```
Follow https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/playbooks/<name>/INSTALL.md
```

for example `.../ai-playbooks/v0.1.0/playbooks/uptime/INSTALL.md`. What the agent then does:

1. Reads the shared first step, [core/INSTALL.md](core/INSTALL.md), from the same tag.
2. Downloads that release (`ai-playbooks-<tag>.tar.gz`) into a temporary folder and checks it against
   the release's `SHA256SUMS`. Nothing is piped into a shell; nothing runs before the check passes.
3. Checks your server (`aipb preflight`), fixes what it can, and tells you plainly what needs you.
4. Installs the core once (`/opt/ai-playbooks` as root, `~/.ai-playbooks` otherwise) and tests whether
   Claude Code can run on its own from cron.
5. Asks the playbook's questions, installs it, sends a test notification, and deletes the download.

Always use a version tag, never `main`. There are no automatic updates: the agent tells you when a newer
version exists and updates only if you agree. To remove everything: ask the agent, or run
`aipb uninstall --all --data archive`.

## Repository layout

```
core/         the assistant: aipb CLI, manager skill, channels, guides
playbooks/    one folder per playbook
tests/        unit, install/uninstall snapshot tests, CI matrix
DESIGN.md     how and why it works this way
```

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) first: new playbooks start
as an issue, and every playbook must pass the clean-uninstall test.
Security issues: see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
