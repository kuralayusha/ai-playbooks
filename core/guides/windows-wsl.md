# Run AI Playbooks on a Windows PC (WSL)

Why: playbooks need Linux. Windows can run a real Linux inside it, called WSL. You set it up once.
Last verified: not yet (drafted 2026-12-06)

## Before you start
- Windows 10 (version 2004 or newer) or Windows 11.
- You need to be an administrator on this PC.
- Good to know: WSL only runs while the PC is on and awake. For alerts that must never be missed,
  a small Linux server (from any hosting provider) is a better home.

## Steps
1. Click **Start**, type `PowerShell`.
2. Right-click **Windows PowerShell** → **Run as administrator** → click **Yes**.
3. Type `wsl --install` and press Enter. Wait until it finishes.
4. Restart the PC.
5. After restart, a window called **Ubuntu** opens by itself (if not: Start → type `Ubuntu` → open it).
6. Choose a username and password when asked. The password is hidden while you type; that's normal.
7. Install Claude Code inside this Ubuntu window: https://code.claude.com/docs
8. Start `claude` in the Ubuntu window and paste the playbook's install line again.

Official reference: https://learn.microsoft.com/windows/wsl/install

## You'll know it worked when
The Ubuntu window shows a prompt like `yourname@PC:~$`.

## Common problems
- "Please enable the Virtual Machine Platform Windows feature and ensure virtualization is enabled in the BIOS"
  → virtualization is off in the PC's firmware → the assistant will guide you; it differs per PC maker.
- `wsl --install` only prints help text → WSL is already installed → run `wsl --install -d Ubuntu`.
- Schedules don't run → WSL wasn't running. The assistant can start cron for you (`sudo service cron start`).

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
