# AI Playbooks: Step 0 (install the core)

> **For the AI agent.** Every playbook's INSTALL.md sends you here first. Do this once, then go back to
> the playbook's INSTALL.md. The user only sees what you tell them, so follow "Talking to the user" below.

What you will end up with:
- `<work>`: a fresh temporary folder holding the downloaded release (deleted at the end).
- `<rel>`: the extracted release, `<work>/release/ai-playbooks-<tag>`. Playbooks are in `<rel>/playbooks/`.
- `<aipb>`: the installed CLI, `<root>/core/bin/aipb`, where `<root>` is `/opt/ai-playbooks` or `~/.ai-playbooks`.

Shell variables may not survive between your commands. Write the real paths into each command.

## Rules
- **Never `curl | bash`**, never run anything you downloaded before its checksum is verified.
- **Only release tags.** Use a concrete tag: the one in the URL you were given
  (`.../ai-playbooks/<tag>/playbooks/...`, e.g. `v0.1.0`), the one the user named, or for a bare repo link
  the latest release (root `INSTALL.md`). If the URL says `main` or a branch, use the latest release
  instead and say so: `main` can change at any moment and is not checked.
- All changes to the server go through `aipb`. Don't create files, links or cron lines yourself.
- Ask before anything irreversible. Never print or repeat secrets.

## Talking to the user (DESIGN.md §11)
- Speak the user's language, in plain words. Explain each technical term in one sentence
  ("cron is the part of Linux that starts programs on a schedule").
- After the welcome, say in 2–3 sentences what you are about to do: download a fixed version of AI
  Playbooks from GitHub, check that the file was not corrupted, check the server, install the assistant
  into one folder, and that everything can be removed later with one command.
- Every question has this shape:
```
<Question in one sentence>

Option A — <name> (recommended)
  What happens: ...
  Example: <a concrete situation from their life>
Option B — <name>
  What happens: ...
  Example: ...
Why I recommend A: ...   You can change this later by telling me.
```

- Report outcomes, not logs: "Your server is ready", "One thing needs your help: ...". Show command
  output only if the user asks.

## 0. First of all: a name, a language note, a welcome

Before you touch the server (only talk, no commands). The welcome text is `core/guides/welcome.md`
(`https://raw.githubusercontent.com/kuralayusha/ai-playbooks/<tag>/core/guides/welcome.md`, or `<rel>`
once downloaded); say it in the user's language. If `aipb name` already shows a name, skip 1 and 3.

1. **Name.** Ask what name they want to give YOU, the AI assistant (e.g. "Kurley"; offer **Aipb** if they
   don't care). Make it unmistakable that it is the assistant's name, not theirs: "what name do you want to
   give me, the assistant? (Not your own name, mine.)". Never ask for or store the user's own name, and
   always say "my name" / "the assistant's name", never "your name".
2. **Language.** Reply in the language the user writes in. Say which language notifications will use and
   that it can be changed (`aipb language set <code>`, run after step 6).
3. **Welcome.** What this is, created by Yusha Kuralay (GitHub link), open source and open to
   contributions, "AI assistant, can make mistakes", how to remove everything, "<Name> help", how to update.
4. After step 6: `aipb name set "<Name>"` (every Claude Code session on this machine then answers to it);
   tell the user: "from now on, just say '<Name>, ...'".
5. If the user named a playbook, explain it as "what it really is" with examples before its questions.

## 1. Is the core already installed?
```
command -v aipb; ls -d /opt/ai-playbooks ~/.ai-playbooks 2>/dev/null
```

If `aipb` exists, run `aipb preflight --json` and read `facts.installed_core` (the installed version) and
`facts.existing_root`. Compare it with the tag you were given (`v0.1.0` → `0.1.0`):
| Installed vs. tag | What to do |
|---|---|
| same | Core is ready. Still download the release (steps 2–3): the playbook's files are in it. Skip steps 5–7 and use the installed `aipb`. |
| installed is newer | Same as above. Tell the user: "Your assistant is newer than this link; that's fine." |
| installed is older | Don't change anything. Tell the user a newer core exists and what the update would bring (the release notes on GitHub). Updating is a separate step the user must agree to; there is no automatic update. If the playbook needs the newer core, `aipb install` will say so. |
| a `half-finished` finding | An earlier install stopped midway. Continue with the steps below; `aipb init` finishes it. |

## 2. Download the release into a fresh folder
```
mktemp -d -t aipb-XXXXXX                      # this is <work>
cd <work>
curl -fsSLO https://github.com/kuralayusha/ai-playbooks/releases/download/<tag>/ai-playbooks-<tag>.tar.gz
curl -fsSLO https://github.com/kuralayusha/ai-playbooks/releases/download/<tag>/SHA256SUMS
```

No `curl`? Use `wget -q <url>`. Neither? Use Python (it is needed anyway):

```
python3 -c "import sys,urllib.request as u; [u.urlretrieve(x, x.rsplit('/',1)[1]) for x in sys.argv[1:]]" <url1> <url2>
```

A 404 means the tag has no release (wrong or unreleased version): ask the user for the right link. A network error: check DNS and that `github.com` and `objects.githubusercontent.com` are reachable.

## 3. Verify the checksum, then extract
```
cd <work> && sha256sum -c --ignore-missing SHA256SUMS   # must print: ai-playbooks-<tag>.tar.gz: OK
```

On macOS use `shasum -a 256` with the same options. Without either:

```
cd <work> && python3 -c "import hashlib,os; [print(n, 'OK' if hashlib.sha256(open(n,'rb').read()).hexdigest()==h else 'MISMATCH') for h,n in (l.split() for l in open('SHA256SUMS')) if os.path.exists(n)]"
```

**If it does not say OK: stop.** Delete `<work>`, download once more; if it still fails, tell the user
the download is damaged or was changed and do not install. (The checksum catches broken or altered
downloads; it comes from the same GitHub release, so it is not a signature.)

```
mkdir <work>/release && tar -xzf <work>/ai-playbooks-<tag>.tar.gz -C <work>/release --no-same-owner
cat <work>/release/ai-playbooks-<tag>/core/VERSION   # must equal the tag without "v"
```

## 4. Check the server
```
python3 <rel>/core/bin/aipb preflight --json
```

Exit code 0 = no blockers, 2 = at least one blocker. The JSON has `facts` and `findings`. Each finding
has a `level` (`blocker` or `warning`) and a remedy ladder. Work through **every** finding:

1. `auto`: aipb already handles it. Just mention it if the user would care.
2. `agent`: try it yourself. If it changes the system (installing cron, starting a service), ask first,
   in the question format above.
3. `human`: if you couldn't fix it, hand over the smallest step, with the guide in `<rel>/core/guides/`
   when one is named (direct links, click-by-click). Start logins yourself where possible.
4. `without`: if it stays unsolved, tell the user plainly what they lose, then continue.

Run preflight again after each fix. Only blockers stop the install; warnings are a to-do list.
Check the knowledge base first if the core was installed before: `<root>/knowledge/INDEX.md`.

## 5. Choose where it lives (scope)
Read `facts.is_root`. Don't ask, explain:
- **root** → `--scope system`: "I'll install into `/opt/ai-playbooks`, the usual place for server-wide
  software. Schedules run as root."
- **not root** → `--scope user`: "I'll install into `~/.ai-playbooks` in your home folder. Everything
  runs as your user `<facts.user>` and no admin rights are needed."

If the user wants the other one, explain how: system scope needs a root shell (`sudo -i`), then start again.

## 6. Install the core
```
python3 <rel>/core/bin/aipb init --scope <system|user>
```

If preflight's `facts.claude` was empty and you know where Claude Code is (`command -v claude`; you are
probably running it), add `--claude <path>`. Running `init` twice is safe.

`init` copies the core into `<root>/core`, links the manager skill into `~/.claude/skills/ai-playbooks`,
links `aipb` into `/usr/local/bin` (system) or `~/.local/bin` (user), and adds one daily clean-up line to
cron. Tell the user this in one or two sentences. From now on use `<aipb>` = `<root>/core/bin/aipb`
(plain `aipb` works only if that folder is on PATH).

## 7. Can the AI run on its own?
```
<aipb> ai-test --json
```

This checks that Claude Code can answer without anyone at the keyboard, as it must at 3 a.m. from cron.

- `ok: true`: "The assistant can think on its own when something happens, e.g. explain why your site
  went down instead of only saying that it did."
- `ok: false`: **not a blocker.** Follow `agent` (usually: the user logs in once with `claude`, or creates
  a long-lived token with `claude setup-token`), then run `ai-test` again. If it stays broken, say what
  `without` says: alerts still arrive, just as plain text without the AI's explanation. They can fix it later.
- If `ok: true`, now read `references/ai-use.md` (in the skill folder) and tell the user about the daily AI
  limit and the translation choice before going on.

## 8. History: ask once
`<aipb> events keep` prints `ask` or `answered`. On `ask`, in the question format above: "Should I keep a history of
what I did and sent, on this server only?" A (recommended): everything, 30 days in detail, then summaries; secrets are
masked, mail text and attachments stay out ("next month you can still ask how often your site was down"). B: titles
only, no message text. C: nothing, so there is no history to look back at. Why A: what was never kept cannot be got
back. Then `<aipb> events keep all|titles|off`. For a playbook that reads mail, see `references/panel.md` (History).

## 9. Continue with the playbook
Go back to the playbook's INSTALL.md. Its files are in `<rel>/playbooks/<name>/`; it will tell you to run
`<aipb> install <rel>/playbooks/<name> --answers <file>`.

## 10. At the very end: offer the panel once, then clean up
When the playbook's INSTALL.md is finished (or the user stops): `<aipb> panel offer`. Only if it prints `ask`:

```
Do you want to see all of this on one screen?
Option A: yes. A web panel for your browser or phone, behind a password; I explain how to open it.
  Example: on the sofa you check that all is fine and pause one alert for the weekend.
Option B: no. Nothing is added, and I will not bring it up again.
Option C: later. Say "add the panel" whenever you like.
```

`<aipb> panel offer yes|no|later`. On yes, follow `<root>/core/INSTALL-PANEL.md` now (the files are in `<rel>/panel`).
Then delete the download: `rm -rf <work>`. Nothing installed depends on it.

## If something goes wrong
- Read the error and its `hint:` line; fix and retry. `aipb` commands are safe to repeat.
- After fixing a new problem, record it in `<root>/knowledge/` (see the manager skill).
- To undo everything: `<aipb> uninstall --all --data archive` (keeps a copy of any data), then
  `<aipb> doctor --verify-clean`. Ask the user before choosing `--data delete`.
