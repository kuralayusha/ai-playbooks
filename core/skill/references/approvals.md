# Approvals from the phone (for playbook authors)

Use this when a playbook should ask before doing something (e.g. a cleanup) and the user can answer with a tap
in Telegram. Design and security rules: DESIGN.md §18. Only Telegram has buttons; without it, fall back to a
normal notification that tells the user what to run.

## 1. Declare it

In `playbook.json`: `"approvals": true`. Core then runs `aipb poll` every minute (and removes that schedule when
the last such playbook is uninstalled). Without the flag nothing polls and answers never arrive.

## 2. Ask

```python
from aipb import approvals
rid = approvals.request("disk-janitor", "journal-vacuum", "Vacuum the journal?", "Frees about 1.2 GB. Keeps 7 days.",
                        ttl_minutes=30)          # optional; default 30, max 1440
```

- `action_id`: your own short id (`a-z 0-9 . _ -`, up to 64 chars) from the allowlist in your playbook.json.
  It is stored on the server; the button only carries a random token. Never put commands or paths in it.
- Returns the request id, or `""` when Telegram is not set up or unreachable. It never raises. On `""`,
  send a normal `notify.send(...)` instead. Keep `rid` in your `state.json` so you don't ask twice.
- Title and detail are shown to the user; mask nothing secret into them.

## 3. Collect the answers (on your next scheduled run)

```python
for d in approvals.take_decided("disk-janitor"):   # each decided request is returned exactly once
    # d = {"id", "action_id", "decision": "approved"|"dismissed"|"expired", "decided_at"}
    if d["decision"] == "approved" and d["action_id"] == "journal-vacuum":
        run_journal_vacuum()                       # YOUR code for that id; re-check the preconditions first
    elif d["decision"] == "expired":
        ...                                        # optionally tell the user it timed out
```

Rules for your code:
- Dispatch with an explicit `if`/dict of known ids. Ignore ids you don't know; never `eval`/`shell` an id.
- Re-check that the action is still sensible now (disk still full?) before running it, and report the result.
- `approvals.poll()` is called by core; playbooks do not call it. Answers can take up to a minute to be noticed
  and up to your next run to be acted on, so choose a schedule that fits.
- Playbooks that read untrusted input (email, web pages) stay at autonomy level 0; do not use approvals to
  turn their content into actions.

## 4. Test

Use `tests/helpers/mock_telegram.py` (see `tests/test_approvals.py`): `tg.press(f"{rid}.a")` simulates Approve,
`.d` Later. Set `AIPB_TELEGRAM_API` to the mock's URL.
