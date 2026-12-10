# Create a GitHub token with the fewest permissions (for ci-triage)

Why: ci-triage reads your failed GitHub Actions runs, and, only if you turn on fix mode, opens a pull request from a
new branch. A fine-grained token lets you give it exactly that and nothing more, for only the repositories you pick.
Last verified: 2026-12-10 against GitHub's documentation (not clicked through on a live account)

## Before you start
- You are signed in to https://github.com with an account that can see the repositories you want watched.
- Decide first: **watch only** (recommended to start) or **watch + fix mode**. The permissions differ, see step 6.
- Use a **fine-grained** token, not a "classic" one. A classic token cannot be limited to one repository.
- For a repository owned by an organization: the organization may need to allow fine-grained tokens, and an owner may
  have to approve your token. You will see "pending" after step 8; ask an owner to approve it.

## Steps
1. Open https://github.com/settings/personal-access-tokens/new (Profile picture, "Settings", "Developer settings",
   "Personal access tokens", "Fine-grained tokens", "Generate new token").
2. **Token name:** type `ci-triage on my server`.
3. **Expiration:** pick 90 days (or less). A short life is safer; when it expires you get a message from ci-triage
   ("GitHub token problem") and make a new one the same way.
4. **Resource owner:** your own account, or the organization that owns the repositories.
5. **Repository access:** choose **"Only select repositories"**, open the list and tick only the repositories you
   gave to ci-triage. Do not choose "All repositories".
6. **Permissions:** click **"Add permissions"** (or open "Repository permissions") and set exactly this:
   - **Actions** : **Read-only**. This is all that "watch only" needs.
   - Only if you turn on fix mode, also: **Contents** : **Read and write** and **Pull requests** : **Read and write**.
   - Leave everything else on "No access". Do **not** add **Workflows**, **Administration**, **Secrets** or
     **Environments**. (Without the Workflows permission GitHub itself refuses any push that changes `.github/workflows`,
     a second lock behind ci-triage's own rule.) "Metadata: Read-only" is added automatically; that is fine.
7. Click **"Generate token"** at the bottom (confirm if GitHub asks).
8. **Copy the token now** (it starts with `github_pat_`). GitHub shows it only once.
9. Give it to the assistant without typing it in the chat. Open a second terminal on the server and run:
   `aipb secret set ci-triage GITHUB_TOKEN`
   then paste the token (the input is hidden) and press Enter.
10. Tell the assistant you are done. It runs `run.py --check`, which tries every repository and says OK or what is missing.

## Strongly recommended if you turn on fix mode
Protect your default branch (repository "Settings", "Rules", "Rulesets", or "Branches", "Add branch ruleset"): require a
pull request before merging. ci-triage only ever creates a new branch named `ci-triage/fix-<run id>` and a draft pull
request, never touches your branches and never merges, but a branch rule means that even a stolen token could not push
to the default branch. Contents write permission is what makes a stolen token dangerous, so keep the expiry short and the
repository list small.

## You'll know it worked when
`run.py --check` prints `OK <owner>/<repo> (default branch main; Actions readable)` for every repository.

## Common problems
- "PROBLEM owner/repo: notfound 404" → the token does not include that repository (GitHub answers 404 instead of 403 for
  repositories a fine-grained token cannot see), or an organization owner has not approved the token yet → edit the
  token's repository list at https://github.com/settings/personal-access-tokens, or ask the owner.
- "PROBLEM owner/repo: forbidden 403" → the permission **Actions: Read-only** is missing → edit the token, add it.
- "GitHub token problem (ci-triage)" message → the token expired or was revoked (HTTP 401) → make a new one with these
  steps and run `aipb secret set ci-triage GITHUB_TOKEN` again.
- Fix mode says "the token probably lacks Contents and Pull requests write permission" → add those two permissions to
  the token (step 6), no need to make a new one.
- Revoke it any time: https://github.com/settings/personal-access-tokens, open the token, "Delete".

## If your screen looks different
Paste a screenshot into the chat; the assistant will guide you from what it sees.
