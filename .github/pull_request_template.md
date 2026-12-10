## What this changes

<!-- One playbook or one core change per PR. Link the issue: Closes #... -->

## How I tested it

<!-- Distro(s), root or user scope, output of `python3 -m unittest discover -s tests` -->

## Checklist

- [ ] There is an agreed issue for this (required for new playbooks and core changes)
- [ ] All side effects go through `aipb`; nothing is written outside the playbook's folder
- [ ] Clean-uninstall test passes (empty snapshot diff)
- [ ] Only bash + Python standard library; no system packages installed
- [ ] History defaults to `none`; secrets never reach logs or AI prompts
- [ ] Questions use plain words with an example for each option
- [ ] Human steps have a guide with direct links and a "last verified" date
- [ ] SKILL.md ≤ 150 lines, INSTALL.md ≤ 200 lines
- [ ] If the playbook has a `panel` block: `aipb panel check` passes, no secret keys in sources or `config` (see PANEL.md)
- [ ] If AI helped write this: I ran the tests and I understand every line
- [ ] Commits are signed off (`git commit -s`)
