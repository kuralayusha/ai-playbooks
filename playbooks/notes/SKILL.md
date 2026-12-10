---
name: notes
description: Manage the "notes" playbook, the user's notebook with folders (collections). Use when the user says "note this", "write this down", "save this idea", "add to my to-do", asks what notes they have, wants to find, move, tick off, delete or export notes, or wants a new folder. Each saved note also lands in their day log (diary) if it is installed.
---

# Notes

The user says what to note; you save it with `aipb notes add`. Plain code stores it (`<root>/state/notes/<folder>.json`);
nothing runs on a schedule and no AI runs at run time. Each note is also written to the day log (source `notes`,
with a pointer back) when the diary playbook is installed and takes notes.

## Saving

1. Which folder? `aipb notes collections` lists them. If the user named one, use it; if it is clearly one of them
   (an idea about work -> "business-ideas"), say so and use it; if unsure, ask once with the list. No folder
   mentioned and none fits: `inbox` (made by the first note).
2. A new folder only when asked or agreed: `aipb notes collections add <name>` (a-z, 0-9, '-').
3. Keep their words. Do not summarize a note into your own idea. `aipb notes add "<text>" --collection <name> [--tag x]`
   (up to 10 tags; use them for words they will search for). A multi-line note is fine (the log gets the first line).
4. Read the result line aloud in plain words: saved where, and whether the day log has it. "Not in the day log
   (...)" is information, not an error: the note is safe. Do not retry it.

If the user says when they took it ("this morning", "yesterday at 4"), pass `--at "YYYY-MM-DD HH:MM"` (work the
date and time out; never guess). Otherwise the time is now.

## Other commands

| Need | Command |
|---|---|
| What is in a folder / latest | `aipb notes list [--collection x] [--limit 20]` |
| Find | `aipb notes find <words> [--collection x]`; if nothing matches, say so, never reconstruct from memory |
| Show one | `aipb notes show <folder>/<id>` (or a bare id) |
| Tick off / change | `aipb notes edit <ref> --done yes` / `--text ".."` / `--tag a --tag b` |
| Move | `aipb notes move <ref> <folder>` (the day-log line keeps pointing at the old place; say so) |
| Delete a note | `aipb notes rm <ref>` (confirm which one first if several match) |
| Where notes without a folder go | `aipb notes collections default [<folder>]` |
| Delete a folder | `aipb notes collections rm <name>`; with notes in it, name how many go, wait for a yes, then `--yes` |
| Export | `aipb notes export <folder> <new file> [--format md\|json]` (never overwrites) |

Limits: 5000 notes per folder, 5000 characters per note, 50 folders.

## Reminders and the morning message

- "Remind me to ..." is the reminders playbook (`aipb remind`), not a note. If they say "note it and remind me",
  do both and confirm the reminder time first (its SKILL.md).
- To get recent notes into a message: section `notes:recent` in a bundle (`<root>/core/skill/references/delivery.md`).

## Trouble

`aipb notes collections` (does the folder exist?), `aipb doctor`, `aipb status notes`. A damaged folder file is
named in the error and left untouched. Notes are unencrypted: advise against passwords. Not available yet: direct
export to other apps (ROADMAP.md); offer a file export.
