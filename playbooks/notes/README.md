# Notes

Say "note this down" in a session; it goes into a folder of your own, and into your day log.

```
You:      Note that down: an idea for a backup playbook, one that checks the restore, not just the file.
Claude:   Which folder? You have: business-ideas, to-do, inbox.
You:      Business ideas.
Claude:   Saved in business-ideas (n-4f2a9c1e). It is also in your day log at 14:52.
You:      Move it to to-do and show me everything about "backup".
```

- **As many folders (collections) as you like:** business ideas, to-do, books to read. The first note without a
  folder goes to `inbox`. A new folder is made when you ask.
- **In the day log, too.** If the diary playbook is installed, each note adds one line there (the time you took it,
  the first line of the note, and a pointer back). The note is saved first: if the diary is missing, does not take
  notes, or is broken, you still have your note and the assistant tells you what happened to the log line.
- **Tick things off, move, find, export.** `aipb notes add|list|find|show|edit|move|rm|collections|export`. Export
  writes a folder to a new file (Markdown or JSON) you can take to any other app.
- **No AI at run time**, no network, nothing leaves the server. Notes are stored unencrypted: no passwords.
- **Can go in a morning message:** the section `notes:recent` (notes of the last 24 hours) works in a bundle
  (core/skill/references/delivery.md).
- Removing the playbook asks what to do with your notes (delete or keep a copy).

## What you can change

One sentence to the assistant each: make or remove a folder, move a note, tick it off, rename its tags, export a
folder, put recent notes into your morning message.

**Not here yet:** sending notes straight into other apps (Notion, Todoist, ...). Today you export a file; direct
connections ("sinks") are planned (see ROADMAP.md).

**Install:** open Claude Code on your server and say:

```
Install the notes playbook from https://github.com/kuralayusha/ai-playbooks
```

Requirements: Linux server, Python 3.9+, AI Playbooks core 0.4.0+. The day-log line needs the diary playbook.
