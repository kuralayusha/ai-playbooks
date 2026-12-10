# Reach the panel with Cloudflare Tunnel

Why: a small program on the server connects out to Cloudflare, so you get `panel.your-domain.com` without opening
any port.
Last verified: menu names taken from Cloudflare's documentation, read 2026-12-10; **not checked on screen**, and
Cloudflare renames menus often.

## Before you start
- A Cloudflare account with your domain added to it.
- Your server can connect out on port 7844.

## Steps (you, in the Cloudflare dashboard; names to be verified)
1. Open https://dash.cloudflare.com and go to "Networking" then "Tunnels".
2. "Create a tunnel", give it a name, "Create Tunnel".
3. Pick your server's operating system. The page shows an install command. **It contains a secret token**: run it
   yourself in a terminal on the server, do not paste it into the chat. The assistant can install the `cloudflared`
   package first, after asking you.
4. On the tunnel's "Routes" tab: "Add route", "Published application". Subdomain `panel`, pick your domain,
   "Service URL" `http://localhost:8787`, "Add route".
5. Recommended: protect the name with a Cloudflare Access application (its own sign-in in front of the panel).

## Then
6. The assistant records it: `aipb panel expose record --what "Cloudflare Tunnel with a route to the panel"
   --remove "cloudflared service uninstall (as root), then delete the tunnel and its route in the dashboard"`.
7. You run `aipb panel expose set tunnel --name panel.your-domain.com --yes` and type the panel password. With
   Access in front, add `--skip-url-test` (the check cannot sign in there).

## You'll know it worked when
`https://panel.your-domain.com/` shows the panel's sign-in page (after Access, if you added it).

## Common problems
- Error page from Cloudflare (502 or similar) → the panel is not running or the port in "Service URL" is wrong.
- The panel answers "host_not_allowed" → the name in `--name` differs from the one in the address, or the route was
  set to send another Host header; leave that setting empty.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
