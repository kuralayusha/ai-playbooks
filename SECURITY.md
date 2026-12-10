# Security Policy

AI Playbooks runs on people's servers, driven by their AI agent. A flaw here can mean commands on
someone else's machine, so please report privately.

## Reporting

Use GitHub's **private vulnerability reporting**: the repository's *Security* tab → *Report a vulnerability*.
Please don't open a public issue or PR for security problems.

Include: affected version/tag, the playbook or core file, steps to reproduce, and impact.
You'll get an acknowledgement within 7 days.

## In scope

- Anything that lets untrusted input (email content, web responses, a malicious playbook field) cause
  command execution, file writes outside the install root, or secret disclosure.
- Prompt-injection paths that bypass the autonomy levels described in DESIGN.md §3.
- Uninstall deleting anything it did not create.
- Secrets appearing in logs, history, AI prompts, reports or the `aipb export` support bundle (it is
  anonymized twice and never includes `secrets/`; a leak there is a security bug, please report it privately).

## Panel (optional web interface, v0.5)

The panel is the one component that listens for inbound requests, so it has its own scope. Please report privately (same
channel as above) anything that lets a network attacker, a stolen or leaked login link, a malicious mail subject, web page
or log line, or a user-made widget extension do any of the following:
- reach a page or action without logging in, or bypass the password, CSRF, `Origin` or `Host` checks (including DNS rebinding);
- run anything outside the registered action list, run a shell command, or gain root;
- inject script into the panel (XSS), escape the extension sandbox, or weaken the Content-Security-Policy;
- read a secret, or make one appear in a response, log, audit record, event file or `aipb export`;
- leave a listener, tunnel or proxy configuration behind after `aipb panel uninstall`, or expose the panel more widely than the
  selected access mode.
The threat model and the tests behind each point are in DESIGN.md section 26.10. Until you update, running the panel on its default
loopback binding behind an SSH tunnel is the safest setup; if you suspect a problem, `aipb panel stop` takes it offline without
affecting any playbook. Panel fixes are announced in the release notes with the affected version.

## Supported versions

Only the latest release receives fixes during v0.
