# AI Playbooks

**An assistant for your server that you set up by talking to it.**
Built and tested with [Claude Code](https://claude.com/claude-code).

Open Claude Code on your server and say:

```
Install https://github.com/kuralayusha/ai-playbooks
```

That's all. To start with one specific playbook, say for example:
`Install the uptime playbook from https://github.com/kuralayusha/ai-playbooks`

## What it is

A small helper that lives on your server, watches things for you and sends you a message when something
needs your attention. First it asks what you'd like to call it. Then it checks your server, explains each
thing in plain words, asks a few questions, installs it, sends a test message, and tells you how to change or
remove it. Anything it sets up can be changed later by just telling it: "only message me after 5 failed
checks", "send the morning summary at 7", "make it quieter at night".

Most of what it does is simple: **an automated notification.** A check runs on a schedule; if something is
off, you get a message (email, Telegram, ...). The AI adds a plain-language explanation. It never decides
whether an alert is sent.

Examples of what it can do for you:

- Tell you when your website or API goes down, and again when it is back.
- Tell you when the disk is filling up, before the server stops.
- Warn you before a certificate or domain expires.
- Remind you about things you tell it, and keep your notes in folders you name.
- Keep a day log from what you tell it ("gym 11 to 12:30, then three hours of work"): stated times as you said them,
  guesses marked, no time at all if you gave none. Send you a summary the next morning.
- Bundle several reports into one message, or send them separately, at the times you choose.

## What it is not

- Not a service and not an account: it runs on your own server; nothing is sent to us.
- Not a magic box. It is an AI assistant and **can make mistakes**: check anything important.
- Not hard to remove: one command, and nothing is left behind (see below).

Created by Yusha Kuralay. Free and open source ([MIT](LICENSE)); ideas, feedback and contributions are
welcome through GitHub issues, discussions and pull requests.

## Panel (optional)

A web page on your own server that shows what your assistant is doing and lets you control it, from a computer or a
phone: playbooks and their data, messages and history, server health, AI usage, schedules. Pause something, change a
time or a setting, or set up a new playbook.

![Panel overview](docs/panel-overview.png)
![One playbook in the panel](docs/panel-playbook.png)

- **Turn it on:** tell the assistant "install the panel" (see [core/INSTALL-PANEL.md](core/INSTALL-PANEL.md)).
- **Closed to the internet by default** and always behind a password. Opening it (private network, tunnel, HTTPS
  proxy) is a separate step you approve. These access setups are not yet verified on real services.
- **Not required:** settings and schedules stay in files, so stopping or removing the panel breaks nothing.
- Contributors: [PANEL.md](PANEL.md) describes how a playbook shows its data.

## Commands you may want

- Update: tell the assistant "check for updates", or in a fresh session:
  `Update AI Playbooks from https://github.com/kuralayusha/ai-playbooks`
- What can it do: "*Name*, what can you do" (or `aipb catalog`).
- Remove everything: `aipb uninstall --all --data archive` (keeps a copy of your saved data in your home
  folder) or `--data delete` (removes it too).
- Pin a version instead of "latest": `Follow https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/playbooks/<name>/INSTALL.md`

## How it is built

- **Core = the assistant.** It keeps track of everything installed, fixes problems, and remembers
  what it learned about *your* server.
- **Playbooks = its abilities.** Each one does one job (e.g. "watch my API and tell me when it's down").
- **Channels = how it reaches you.** Email, Telegram, ntfy, Discord/Slack webhooks, set up once, used by every playbook.
- **Delivery = what goes where, and when.** Each playbook install asks: notify you at all? on which channel? how
  often? Reports can be merged into one message or split up, and you can reorder or re-time them later by talking.
- **Timeline = your day log.** The `diary` playbook and others (notes, reminders) write into one log you can read
  back as a day or a week. It holds no health, sleep or mood data.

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

## How the install works

You say "Install https://github.com/kuralayusha/ai-playbooks" (see [INSTALL.md](INSTALL.md), which is
written for the agent). The agent then:

1. Finds the latest release (or the tag you named); never `main`.
2. Asks you to name it, and says a short welcome, before anything is done on the server.
3. Downloads that release (`ai-playbooks-<tag>.tar.gz`) into a temporary folder and checks it against
   the release's `SHA256SUMS`. Nothing is piped into a shell; nothing runs before the check passes.
4. Checks your server (`aipb preflight`), fixes what it can, and tells you plainly what needs you.
5. Installs the core once (`/opt/ai-playbooks` as root, `~/.ai-playbooks` otherwise) and tests whether
   Claude Code can run on its own from cron. Details: [core/INSTALL.md](core/INSTALL.md).
6. Asks the playbook's questions, installs it, sends a test notification, and deletes the download.

There are no automatic updates: the assistant tells you when a newer version exists and updates only
if you agree.

## Repository layout

```
core/         the assistant: aipb CLI, manager skill, channels, delivery, timeline, guides
playbooks/    one folder per playbook (watchers, reports, diary, notes, reminders, ...)
panel/        optional web view (opt-in, see PANEL.md)
scripts/      release and catalog tooling
tests/        unit, install/uninstall snapshot tests, CI matrix
DESIGN.md     how and why it works this way
ROADMAP.md    what is built and what is next
```

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) first: new playbooks start
as an issue, and every playbook must pass the clean-uninstall test.
Security issues: see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
