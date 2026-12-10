# AI Playbooks: add the web panel (optional)

> **For the AI agent.** Read this when the user said yes to the panel, or asks for "a panel", "a dashboard" or "see it
> in the browser". Talk in their language and plain words, ask in the format of the manager skill, and do every step
> yourself that does not need a human. The core must be installed first (`core/INSTALL.md`).

Ask every question with your question tool, as in `INSTALL.md` ("setup is a wizard"); never print option blocks.

## What to tell the user first

"A web page, for your computer or phone, that shows whether everything is fine and what was sent, and lets you pause,
reschedule or re-route things. It is optional: nothing depends on it, it can be removed with one command, it always
asks for a password, and at first it answers only on this server."

## 1. Get the panel files

- During a first install the release you downloaded already has them: `<rel>/panel`.
- Later: download `panel-<tag>.tar.gz` and `SHA256SUMS` of the **installed** version (`aipb version`) into a fresh
  temporary folder `<work>`, from `https://github.com/kuralayusha/ai-playbooks/releases/download/<tag>/`.

```
cd <work> && sha256sum -c --ignore-missing SHA256SUMS      # must print: panel-<tag>.tar.gz: OK (macOS: shasum -a 256)
tar -xzf panel-<tag>.tar.gz --no-same-owner                 # gives <work>/panel-<tag>/panel
```

Not OK: stop, as in `core/INSTALL.md` step 3. Delete `<work>` when you are done.

## 2. Install it

```
aipb panel install --from <folder with the panel files>
aipb panel offer yes
```

It runs as the user, never as root, listens on 127.0.0.1 only, and is kept running by a systemd user unit or cron.
If port 8787 is taken it picks the next free one; use the port it printed everywhere below. Say any "Note:" line from
`aipb panel status` in plain words (for example "linger is off").

## 3. First sign-in and password (always on this server first)

The password must exist before any other way of reaching the panel can be switched on.

1. Ask how they connect to this server, and give them the SSH tunnel command (`core/guides/panel-ssh-tunnel.md`):
   `ssh -L 8787:127.0.0.1:8787 <user>@<server>`, run on **their** computer, left open.
2. `aipb panel login-link --local` prints a link that works once, for 10 minutes. Give it to the user only; never
   put it in a log, a note or a notification.
3. They open it, set a password (10+ characters; direct mode needs more), and tell you they are in.

Browser on the server itself (a desktop machine): skip the tunnel and open the link there.

## 4. Look at the server, then ask how they want to reach it

```
aipb panel preflight --json
```

It reports the server's address, firewall (ufw/firewalld), nginx, Caddy, Tailscale, cloudflared, whether ports 80
and 443 are used and whether openssl exists. It cannot see a domain: ask.

```
How do you want to open the panel?

Option 1: only through an SSH tunnel (recommended)
  What happens: nothing new is opened or installed.
  Example: on your laptop you run one command, then open the page. Not handy from a phone.
Option 2: a private network or tunnel (Tailscale, Cloudflare Tunnel)
  What happens: an extra program connects your devices; no port is opened on the server.
  Example: you open the panel on your phone on the train.
Option 3: your own domain with HTTPS (Caddy or nginx)
  What happens: panel.your-domain.com shows a sign-in page to anyone who visits.
  Example: you already run a website here.
Option 4: open it directly to the internet (last resort, not advised)
  What happens: the panel listens on the public address with a certificate your browser will warn about.
  Example: no domain, no tunnel, and you accept the risk.
Why 1: nothing can be attacked that is not there.   You can change this later by telling me.
```

Suggest 2 when Tailscale already runs, 3 when they have a domain and a web server here.

## 5. Set up the chosen way

Rules for every option except 1:
- Installing software, editing web server files and firewall rules need the user's approval first, one by one.
  Never remove or rewrite what they already had.
- Right after each thing you set up outside AI Playbooks, write it down, without tokens:
  `aipb panel expose record --what "<what>" --remove "<how to undo>" [--file <new file>]`.
- Then show the preview, `aipb panel expose set <mode> --name <name>` (it changes nothing), explain it, and ask.
- On a yes, the **user** runs the same line with `--yes` in their own terminal and types the panel password
  (hidden). If they would rather paste it to you, warn once that it stays in this conversation.
- The command tests the address from this server. If that fails, the panel goes back to local by itself: read the
  reason, fix it (`references/panel.md`), try again, or undo what you recorded.

| Option | Guide | Mode and name |
|---|---|---|
| 1 | `core/guides/panel-ssh-tunnel.md` | nothing to set (`local` is the default) |
| 2 Tailscale | `core/guides/panel-tailscale.md` | `expose set tunnel --name <machine>.<tailnet>.ts.net` |
| 2 Cloudflare | `core/guides/panel-cloudflare-tunnel.md` | `expose set tunnel --name panel.<domain>` |
| 3 | `core/guides/panel-https-proxy.md` | `expose set proxy --name panel.<domain>` |
| 4 | below | `expose set direct --name <public IP or name>` |

`--skip-url-test` (options 2 and 3 only) is for a sign-in page in front of the panel (Cloudflare Access), which the
test cannot pass. Use it only for that, and have the user check from their device.

### Option 4: direct (only if the user insists after hearing the warning)

- Needs a strong password (14+ characters of three kinds, or 20+); have them change it first if needed.
- `aipb panel expose set direct --name <IP>` makes a self-signed certificate (openssl), or takes `--cert` and `--key`.
- Strongly advise limiting the port to their own IP in the firewall or the provider's panel. Do it only if they ask,
  and record it.
- Give them the fingerprint the command prints; their browser's warning is expected only if it matches.

## 6. Check and finish

1. `aipb panel expose show` and `aipb doctor`.
2. Have the user open the address from the device they will really use, and sign in. For options 2 to 4 also ask them
   to try `curl <url>api/session` from outside (`-k` in option 4): the test on the server cannot see their firewall.
3. Tell them, in two sentences: how to get back in (`aipb panel login-link`), and that "my panel does not open" is
   enough for you to look.
4. Remind them to change the password now and then; `doctor` and self-check mention it after 90 days when the panel
   is reachable from outside, and watch the certificate in option 4.

If anything had to be fixed on the way, record it: `aipb kb add panel-<short-name> ...`.

## Change, update, remove

- Close it again: `aipb panel expose set local`, then undo the recorded outside things (ask first) and
  `aipb panel expose forget <n>` for each.
- New release (after `aipb update-core`): `aipb panel update --from <new panel folder>`; password and mode stay.
- Remove: `aipb panel uninstall`. It lists anything outside AI Playbooks that it did **not** remove: show the user,
  ask, undo what they agree to, never uninstall software they had before.
