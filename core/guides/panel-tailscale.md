# Reach the panel with Tailscale

Why: Tailscale puts your server and your phone in one private network; the panel stays closed to everyone else.
Last verified: commands from Tailscale's `serve` documentation, read 2026-12-10; not run. Screen names in Tailscale's
website are **not verified**.

## Before you start
- A Tailscale account (https://tailscale.com), and the Tailscale app on your phone or computer, signed in.
- The server needs Tailscale too: the assistant installs it from the official packages
  (https://tailscale.com/download/linux), after asking you. Never from a script piped into a shell.

## Steps
1. The assistant runs `tailscale up` (needs root) and gives you a link; open it and approve the server.
2. HTTPS certificates must be enabled for your network, in the DNS settings of Tailscale's admin console
   (https://login.tailscale.com/admin/dns; exact button names to be verified).
3. The assistant runs `tailscale serve --bg --https=443 localhost:8787` and reads the server's full name
   (`tailscale status`, something like `myserver.tail1234.ts.net`).
4. It records this (`aipb panel expose record --what "tailscale serve for the panel"
   --remove "tailscale serve --https=443 off"`).
5. You run, in your own terminal, `aipb panel expose set tunnel --name <that name> --yes` and type the panel password.
6. On your phone, with Tailscale on, open `https://<that name>/`.

## You'll know it worked when
The panel's sign-in page opens on your phone, and not when Tailscale is switched off.

## Common problems
- `tailscale serve` says access is denied → it needs root, or once: `tailscale set --operator=<user>` (as root).
- Certificate error → step 2 is missing, or the first certificate is still being made; wait a minute.
- The check says "does not reach the panel" → `tailscale serve status` should show port 8787; the name given with
  `--name` must be exactly the one in the address.
- Never use `tailscale funnel` for the panel: it makes it public.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
