# Install: Security digest

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
Ask questions in the format of the manager skill ("Talking to the user", DESIGN §11): what happens, a concrete
example per option, your recommendation and why, how to change it later.

## 0. Core

Read and follow `core/INSTALL.md` from the same tag as this file: in the URL you were given, replace
`playbooks/security-digest/INSTALL.md` with `core/INSTALL.md`. Come back here when it says so.
This playbook's files are in `<rel>/playbooks/security-digest/`. The Approve buttons (only needed if the user turns
installing on) need a core with `approvals.py` and a Telegram channel.

## 1. Explain what will happen

Say this in your own words, short:

> Once a week, at a day and time you choose, you get one message: how many security updates are waiting on this
> server, which packages, which of them touch things the internet can reach (SSH, the web server, OpenSSL, the kernel),
> a one-line reason why each matters, and whether a reboot is needed. If a high-severity update shows up for something
> exposed, you hear about it right away instead of waiting for the week. By default it only tells you; it installs
> nothing. If you want, it can install the security updates for you, but only the exact list you approve on your phone,
> every single time.
> Example: "4 security updates waiting (3 important). openssh-server 1:8.9p1-3ubuntu0.6 -> ...7 (running now): SSH is how
> you log in; a flaw here can let strangers in. A reboot is needed after the kernel update."

Then say what it really is (its `pitch`): "A small script that looks at your server's pending security updates and sends
you one calm weekly message, plus an alert if something exposed needs a fix now. It installs nothing unless you switch that
on, and then only the exact list you approved on your phone." Give 3-4 examples from `customize`. Add: "Anything here can
be changed later by just asking me."

Honest limits: it reads the update list the server itself fetched (it never runs `apt-get update`), so the numbers are
as fresh as the server's own apt timers. Severity ratings exist for Ubuntu (official security notices) and dnf/yum;
on plain Debian an exposed core service is treated as high when no rating exists. Installing is built for apt only.

## 2. Check

`<aipb> preflight --json`. Also check, and tell the user plainly what you find:
- `command -v apt apt-get dnf yum`: which package manager. **If none of apt, dnf or yum exists, say so now** (Alpine,
  Arch, NixOS ...): this playbook cannot list updates there; do not install it.
- `id -un`: root or a normal user (decides step 5). `<aipb> channel list`: is `telegram` there?
- `apt list --upgradable 2>/dev/null | head` (read-only): does the listing work? dnf: `dnf -q updateinfo list --security`;
  if it fails, `dnf-plugins-core` (or the updateinfo data) is missing: offer to install it with the user's consent.
- `ls -l /var/lib/apt/periodic/update-success-stamp`: if older than a few days, apt's daily refresh is off; say the
  digest will warn about stale data.
- `grep -r Unattended-Upgrade /etc/apt/apt.conf.d/20auto-upgrades`: if on, the server may install these by itself; say so.
- `systemctl is-active ssh sshd nginx`: which key services exist (used for "exposed" and the after-update check).
- Network: only `ubuntu.com:443` and only if ENRICH=on on Ubuntu (`<aipb> preflight --json --network ubuntu.com:443`).

## 3. Ask the questions

**Delivery step (where messages go; read `<root>/core/skill/references/delivery.md`).** `<aipb> channel list`; if none, set one up first (manager skill,
`references/channels.md`). Recommend telegram (needed for the Approve buttons) plus email. Every message goes to every
selected channel; buttons exist only in Telegram.

**When (DIGEST_DAY default mon, DIGEST_TIME default 09:00).** "Pick a day and time you will actually read it. If the server
is off then, it is sent when it is back." Mention `DIGEST_WHEN_CLEAN` (default on): a short "nothing pending" message
weekly proves it still works; off = silence when clean.

**Instant alerts (CRITICAL_ALERTS, default on).**
```
Option on (recommended)
  What happens: when an update that is high severity (or unrated, for SSH/web server/OpenSSL class packages) appears for
  something running and reachable from the internet, you get one critical message at once, once per package version.
  Example: "SECURITY: openssh-server update (...) - SSH is how you log in".
Option off: you only hear about it in the weekly digest.
Why on: the week is long when a flaw is already being exploited.   Change it later by asking me.
```
Optional: EXPOSED_EXTRA (your own packages that face the internet, e.g. `myapp-server`).

**CVE lookup (ENRICH, default on; Ubuntu only).** "It looks up CVE ids and severity for the important packages at
ubuntu.com/security (Canonical's official notices). Only package names are sent. If it cannot be reached, the digest goes
out without." Off = nothing is contacted.

**AI one-liners (AI_EXPLAIN, default on).** Say exactly what leaves the server: package names, new versions, CVE ids and
severity of important pending updates (never hostnames, paths or secrets). The AI only writes a sentence per package,
marked "unverified"; built-in sentences are used if it fails. If on, run `<aipb> ai-test`.

**Installing updates (APPLY, default off).** Explain honestly, then let the user choose; recommend `off` first, and say
they can switch it on any time by asking.
```
Option off (default)
  What happens: you get the digest and alerts only; you install updates yourself (e.g. sudo apt-get upgrade).
Option approve (apt servers only; needs Telegram)
  What happens: with each digest or alert you also get a request on your phone that lists EVERY package and version
  that would change. Only after you tap Approve is exactly that list installed (security updates only; never a full
  upgrade, never removals, your config files are kept, never a reboot). Before it runs, the old versions are saved to a
  rollback note, disk space and other apt/dpkg activity are checked, and afterwards your key services are checked (default
  sshd and nginx, if present); if one stopped you get a loud message with the rollback commands.
  Risk: an update can still break an application; a rolled-back version may be gone from the mirror, so a snapshot or
  backup first is the safest net. Updates that would pull in or remove other packages (often kernels) are left for you.
  Example: "Install 4 security update(s)? openssh-server ... -> ... nginx ... -> ..." [Approve] [Later].
Why off first: you see a few digests before letting it touch the server.
```
If approve: KEEP_SERVICES (default `sshd,nginx`; "what must still be running after an update? add yours, e.g. postgresql"),
APPLY_MAX_PACKAGES (25), APPLY_TIMEOUT_MIN (20), APPLY_MIN_FREE_MB (500). Then do step 5 before finishing.

## 4. Install

Write the answers (KEY=VALUE per line, no quotes), e.g. `/tmp/security-digest-answers.env`:

```
DIGEST_DAY=mon
DIGEST_TIME=09:00
APPLY=off
```

```
<aipb> install <rel>/playbooks/security-digest --answers /tmp/security-digest-answers.env
rm /tmp/security-digest-answers.env
aipb delivery route set security-digest --mode on --channels <the channel(s) from the delivery step>
<aipb> run security-digest
<aipb> status security-digest
```

The first run sends the first digest at once (so the user sees it works). Read `<root>/playbooks/security-digest/logs/run.log`
and tell the user the result plainly. Run `python3 <root>/playbooks/security-digest/code/run.py --check` (with the same
user) to show what it detects. rc=1: a setting is invalid, the log names it. rc=2: a message could not be delivered
(retried next run): `<aipb> channel test <id>`.

## 5. Only if APPLY=approve and the job does not run as root: one-time permission

Root needs nothing. For a normal user, applying needs root, and a sudo rule for `apt-get install *` would be root for
anyone who can run it, so this playbook uses one small root-owned helper and allows only that path. Use the human-step
pattern (core guides): show the user exactly what will change and get a clear yes BEFORE running anything.

```
Why: so an approved update can install without asking for a password, and nothing else can.
What changes (two files, both created by ONE command you review first):
  1. /usr/local/sbin/aipb-security-apply  - a root-owned copy of this playbook's apply_helper.py (about 150 lines, no
     options, reads one JSON list on stdin, re-checks everything itself: security origin, exact versions, no removals,
     nothing outside the list).
  2. /etc/sudoers.d/ai-playbooks-security-digest  - one line:
     alice ALL=(root) NOPASSWD: /usr/local/sbin/aipb-security-apply
Remove it any time: sudo rm /usr/local/sbin/aipb-security-apply /etc/sudoers.d/ai-playbooks-security-digest
After updating this playbook, repeat the command (run.py notices an outdated copy and says so).
```

With the user's OK run ONE command (replace the user and the path; `run.py` prints it ready-made in its "not installed"
message). The sudoers file is checked with `visudo -cf` before it is moved into place:

```
sudo sh -c 'install -o root -g root -m 0755 <root>/playbooks/security-digest/code/apply_helper.py /usr/local/sbin/aipb-security-apply && echo "alice ALL=(root) NOPASSWD: /usr/local/sbin/aipb-security-apply" > /etc/sudoers.d/ai-playbooks-security-digest.tmp && chmod 440 /etc/sudoers.d/ai-playbooks-security-digest.tmp && visudo -cf /etc/sudoers.d/ai-playbooks-security-digest.tmp && mv /etc/sudoers.d/ai-playbooks-security-digest.tmp /etc/sudoers.d/ai-playbooks-security-digest'
```

If you cannot run it (needs a password you do not have), give the user the same command. Then confirm with
`python3 <root>/playbooks/security-digest/code/run.py --check` that "privileges for apply" says `sudo`. Do not use any
other sudo rule and do not give a blanket `NOPASSWD: ALL`.

Suggest a snapshot or backup before the first approved install, and tell the user the first request will arrive with
the next digest or alert (or run `<aipb> run security-digest` after the weekly slot to see it now).

## 6. Tell the user how to change or remove it

- Change anything (day, time, alerts, installing on/off, key services): ask me; it applies from the next run (10 min).
- Switch installing off: `APPLY=off`; open requests then do nothing. There is no pause switch for the digest: remove it.
- Remove: `<aipb> uninstall security-digest` (rollback notes live in the playbook folder and go with it; copy them first
  if the user wants them) and remove the two root files from step 5 if they were added. Delete the download: `rm -rf <work>`.

Record any problem you had to solve during install in the knowledge base (manager skill).
