# The web panel (optional)

Read this when the user asks about the panel, wants to open it from somewhere else, says it does not open, or when a
change of a playbook must show up in it. Installing it: `<root>/core/INSTALL-PANEL.md`.

## Offer it once

`aipb panel offer` prints `ask`, `installed` or `answered: ...`. Only on `ask`, use the block in `core/INSTALL.md`
step 10, then record the answer: `aipb panel offer yes|no|later`. After `no` or `later` never bring it up again on
your own; when the user asks for a panel, install it.

## History (what is kept for the panel)

`aipb events keep` prints `ask` or `answered`. Choices: `all` (30 days in detail, then summaries; recommended),
`titles` (no message text or run output), `off`. Set with `aipb events keep <choice>`.
A playbook that reads mail (`requires.untrusted_input` has `mail`) keeps titles only. Ask once at its install: "keep
the full text of these messages too? (recommended: no)". Yes: `aipb events keep mail <playbook> on`. Attachments are
never stored.

## Day to day

| Need | Command |
|---|---|
| Is it running, where | `aipb panel status` |
| Get back in, forgot the password | `aipb panel login-link` (add `--local` for the SSH tunnel address) |
| How it is reached, what was set up outside | `aipb panel expose show` |
| Change how it is reached | `INSTALL-PANEL.md` steps 4 and 5 |
| Close it to this server only | `aipb panel expose set local` |
| Stop / start / remove | `aipb panel stop` / `start` / `uninstall` |

## Runbook: "my panel does not open"

Go in this order and stop at the first thing that is wrong. `aipb doctor` checks most of it.

1. **Installed?** `aipb panel status`. Not installed: offer `INSTALL-PANEL.md`.
2. **Process.** "NOT running": `aipb panel start`. If it does not come up, read `<root>/panel-data/panel.log`
   (last lines). Port taken by another program: `aipb panel uninstall`, `aipb panel install --port <free>`.
   Stopped on purpose: ask before starting. systemd mode and gone after a reboot or logout: linger is off.
3. **Address.** `aipb panel expose show`: is the user opening exactly that address? "host_not_allowed" means the
   name in the browser is not one the panel was given.
4. **On the server itself.** `curl -s http://127.0.0.1:<port>/api/session` (direct mode: `curl -k https://...`).
   An answer means the panel is fine and the problem is on the way to it.
5. **Tunnel or proxy.** SSH tunnel: is that window still open? Tailscale: `tailscale serve status`, is the device
   connected? Cloudflare: is the `cloudflared` service running? Proxy: web server running, config test passes,
   passes the Host header.
6. **Firewall** (proxy and direct): `ufw status` / `firewall-cmd --list-all`, and the provider's own firewall.
7. **Certificate**: expired or wrong name? Proxy: renew with the web server's tool. Direct:
   `aipb panel expose set direct --name <...>` again.
8. **Sign-in.** Too many wrong tries: wait up to 15 minutes. Signed out at once: opened over plain `http` on an
   outside name.

If direct access could not start, the panel answers on this server only and `doctor` says so.
After a fix, record it, reusing a slug that fits: `panel-port-in-use`, `panel-host-not-allowed`,
`panel-proxy-conflict`, `panel-tunnel-down`, `panel-firewall`, `panel-certificate`.

## Making changes show up in the panel

The rules are in the manager skill ("Customizing and the panel"). The block format, widgets and extension folder are
in `PANEL.md` of the repository (`https://github.com/kuralayusha/ai-playbooks/blob/<tag>/PANEL.md`).
Check with `aipb panel check <playbook or folder>`.
