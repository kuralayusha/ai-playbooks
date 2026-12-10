# Reach the panel on your own domain (Caddy or nginx with HTTPS)

Why: your web server takes `https://panel.your-domain.com` and passes it to the panel, which stays closed otherwise.
Last verified: Caddy lines from Caddy's quick start, read 2026-12-10; neither setup was run. Your domain provider's
screens are **not verified** (every provider names them differently).

## Before you start
- A domain, and ports 80 and 443 reachable from the internet.
- Use the web server that already runs here (`aipb panel preflight`). Install one only if there is none.

## Steps for you
1. At your domain provider, add a DNS record of type A (and AAAA for IPv6): name `panel`, value = your server's
   public IP. It can take a while to be visible.

## Steps for the assistant (each needs your OK; needs root)
Caddy (it gets the certificate by itself). Add to the Caddyfile, then `caddy validate` and reload:

```
panel.your-domain.com {
    reverse_proxy 127.0.0.1:8787
}
```

nginx. A new file in `conf.d/` (or `sites-available/` plus a link), `nginx -t`, reload, then HTTPS with certbot
(`certbot --nginx -d panel.your-domain.com`):

```
server {
    listen 80;
    server_name panel.your-domain.com;
    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;          # required: the panel checks the name
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;                  # live updates
        proxy_read_timeout 700s;
    }
}
```

Never proxy the panel without HTTPS, and never under a sub-path (`/panel/`): it needs its own name.

2. Record it, naming the file: `aipb panel expose record --what "web server site for the panel"
   --remove "delete the site file and reload the web server" --file <the new file>` (for a block added to an existing
   Caddyfile leave out `--file` and say which block to delete).
3. You run `aipb panel expose set proxy --name panel.your-domain.com --yes` and type the panel password.

## You'll know it worked when
`https://panel.your-domain.com/` shows the sign-in page with a normal lock symbol.

## Common problems
- "host_not_allowed" → `proxy_set_header Host $host;` is missing, or `--name` differs from the address.
- Certificate request fails → the DNS record is not visible yet, or port 80 is closed (firewall, provider panel).
- 502 → the panel is not running, or the port differs (`aipb panel status`).
- Sign-in works but you are signed out at once → the page is opened with `http://`; use `https://`.

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
