# Open the panel through an SSH tunnel

Why: your computer borrows a private path to the server, so the panel never has to be open to the internet.
Last verified: not yet (drafted 2026-12-10)

## Before you start
- You can already sign in to the server with `ssh` (the same name, user and key you normally use).
- The panel's port is 8787 unless the assistant told you another.

## Steps
1. On **your own computer** open a terminal (macOS and Linux: "Terminal"; Windows 10/11: PowerShell).
2. Type, with your user and server: `ssh -L 8787:127.0.0.1:8787 user@server`
3. Sign in as usual. Leave this window open; closing it closes the path.
4. In your browser open `http://127.0.0.1:8787/` (or the one-time link the assistant gave you).

## You'll know it worked when
The sign-in page of the panel appears.

## Common problems
- "bind: Address already in use" → something on your computer already uses 8787 → close that program (often an
  older tunnel window). Another number on your side does not work: the panel refuses an address with a different port.
- "Connection refused" in the browser → the panel is not running → tell the assistant "my panel does not open".
- The browser says it cannot sign you in on `http://` → try another browser (some refuse secure cookies on
  plain local addresses).

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
