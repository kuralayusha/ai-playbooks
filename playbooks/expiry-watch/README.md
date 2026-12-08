# Expiry watch

Never forget a renewal. Once a day it checks when your HTTPS certificates, domain names and any dates
you add by hand run out, and warns you in time, in plain words, with what to do.

```
HTTPS certificate shop.example.com: 14 days left

HTTPS certificate shop.example.com expires in 14 days (end date 2027-04-12 06:31 UTC). After that, browsers
show a security warning and many visitors cannot open the site.

What to do: automatic renewal seems set up on this server (found: a renewal timer (systemd)), so this may fix
itself. Check that it really ran: `sudo certbot certificates` shows the dates.
```

- **Certificates:** a TLS handshake reads the real end date. Expired, self-signed, incomplete-chain and
  wrong-name certificates are reported clearly, not as a vague error.
- **Domains:** the registration end date from the public registry (RDAP). For registries without RDAP, such
  as `.tr`, it tells you so and you add the date yourself.
- **Anything else:** `GitHub token=2027-03-01, passport=2029-08-15`.
- **Each warning once** per step (default 30, 14, 7, 3, 1 days). Urgent from 3 days. A renewal is noticed and
  the steps start over, with a "renewed" message.
- **Optional:** try `certbot renew --quiet` itself for certificates of this server (off by default; one
  command, at most once a day, always reported).
- **No AI at all.** Fixed texts, deterministic, works without Claude Code. Optional history, off by default.

## What you can change

Just tell your assistant, in your own words. Examples:

- "Warn me 60, 30 and 7 days before instead."
- "Also watch mail.example.com on port 993." / "Add my passport, it ends on 2029-08-15."
- "Renew my Let's Encrypt certificates yourself when they get close."
- "Check at 18:00 instead of the morning." (custom code)
- "Send me one weekly list instead of single warnings." (custom code)

Every message goes to every channel you selected. Custom code is a small change to the script; it is marked as
customized and kept across updates. Wording can be changed too (kept across updates).

**Install:** open Claude Code on your server and say: *"Install the expiry-watch playbook from
`<release>/playbooks/expiry-watch` (read its INSTALL.md)."*

**Honest limits:** it reads end dates, it does not renew domains or check that a site works (use `uptime`).
Domain lookups go through `rdap.org`, which learns which names you watch.

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.1.0+. Optional: `certbot` for the renew attempt.
