# Security digest

One calm message a week about the security updates waiting on your server, and an alert at once when something
exposed needs a fix now. It installs nothing unless you switch that on, and then only the exact list you approve.

```
🟠 Security updates: 4 pending (3 important)
4 security update(s) are waiting (apt); 3 of them touch things that matter most.

Needs your attention:
  - openssh-server 1:8.9p1-3ubuntu0.6 -> 1:8.9p1-3ubuntu0.7 (running now) [high, CVE-2025-1111]
      SSH is how you log in to this server; a flaw here can let strangers in.
  - nginx 1.18.0-6ubuntu14.4 -> 1.18.0-6ubuntu14.5 (running now)
      nginx serves your websites to the internet; a flaw here can be reached by anyone.
  - libssl3 3.0.2-0ubuntu1.15 -> 3.0.2-0ubuntu1.16
      OpenSSL protects almost all encrypted traffic (HTTPS, SSH, mail) ...
Other security updates: tzdata
A reboot is already needed to finish earlier updates (linux-image-5.15.0-100-generic). When it suits you: sudo reboot
```

- **Read-only by default.** It lists pending security updates (`apt list --upgradable`, or `dnf`/`yum updateinfo`),
  needs no root for that, and never runs `apt-get update`. If the system has none of apt, dnf or yum, it says so.
- **Says what matters.** SSH, web servers, OpenSSL, the kernel and similar are called out with a one-line reason why;
  whether a reboot is needed is shown (it never reboots for you).
- **Instant alert** for a high-severity update on a service that is running and reachable from the internet, once per
  package version.
- **CVE details (optional, Ubuntu):** ids and severity from Ubuntu's official security notices (`ubuntu.com`); only package
  names are sent, and the digest goes out without it if the site cannot be reached.
- **Optional AI one-liners:** the AI sees only package names, versions and CVE ids and writes text only; built-in
  sentences are used if it fails. Nothing it says is ever run.
- **Installing is OFF by default (apt only).** Turn it on and each digest or alert also asks on your phone, listing
  every package and version that would change. Only after you tap Approve is exactly that list installed: security
  updates only, never a full upgrade, never removals, your config files are kept, never a reboot. Before it runs, the
  old versions go into a rollback note (with the `apt-get install pkg=oldversion` commands) and disk space and other apt
  activity are checked; afterwards your key services (default sshd, nginx) are checked and a stopped one is reported
  loudly with the rollback commands. A normal user needs a one-time, reviewed permission step (one root-owned helper and one
  sudoers line for that single path; no blanket rule).
- Keeps no history. Uninstall leaves no trace.

## What you can change

Just ask your assistant, in your own words. For example:

- "Send it Fridays at 17:00", or "skip the weekly message when nothing is pending".
- "Don't send instant alerts", or "treat myapp-server as exposed".
- "Also make sure postgresql is still running after an update".
- "Turn on installing security updates with my approval" (and off again).
- "Turn off the CVE lookup and the AI sentences."
- "Send the messages in Turkish" or reword any message (every message is in a text file you can edit).

**Install:** open Claude Code on your server and say:

```
Install the security-digest playbook from https://github.com/kuralayusha/ai-playbooks
```

Requirements: Linux server with apt, dnf or yum, Python 3.9+, AI Playbooks core. Telegram (with the core `approvals`) only
if you want to install updates from your phone.
