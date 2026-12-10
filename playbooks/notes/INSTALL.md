# Install: Notes

For the AI agent. Read once, follow in order, talk to the user in their language and in plain words.
`<release>` is the folder the user downloaded (it contains `core/` and `playbooks/`). Ask questions in the format
of the manager skill ("Talking to the user").

## 0. Make sure the core is installed

Read and follow `core/INSTALL.md` from the same tag as this file. If the core is installed, run
`aipb preflight --json` and work through any finding. Notes need core 0.4.0 or newer (`aipb version`). No channel
is needed. Check whether the diary playbook is installed (`aipb list`): notes work without it, but then nothing
lands in a day log. If it is not installed, offer it in one sentence ("Want your notes to show up in a day log as
well? That is the diary playbook.") and install it first (`playbooks/diary/INSTALL.md`) if they say yes.

## 1. Explain what will happen

> In plain words: you say "note this down", and I save it in a folder of your choice on this server: business ideas,
> things to do, anything. As many folders as you like. If you also have the diary, each note leaves one line there
> with the time you took it. Examples: "note: an idea for a backup playbook"; "add milk to my shopping list";
> "show me my business ideas"; "move that one to my to-do folder and tick it off". Anything can be changed later by
> asking me.
>
> In detail: a small program stores your notes in files; I only decide which folder fits and what the words are.
> Nothing runs by itself, no AI at run time, nothing leaves the server. You can export a folder to a file any time.

Be honest: **notes are stored unencrypted** on this server (no passwords in them); a note is not a reminder (for
"tell me at 5 pm" use the reminders playbook); sending notes straight into other apps is not built yet (a file export is).

## 2. Ask the questions

There is nothing to configure. Ask only: "Do you already know folders you want, e.g. business ideas, to-do?" and
make them (`aipb notes collections add business-ideas`). A note without a folder goes to `inbox`; if they want all
notes in one folder, set it **after** step 3 with `aipb notes collections default <folder>` (do not just remember it).

## 3. Install and test

```
aipb install <release>/playbooks/notes
aipb notes add "Notes work" --collection inbox
aipb notes list
aipb diary show        # only if the diary is installed: the note is there too
aipb status notes
```

Notes send nothing, so there is no delivery route. Optionally offer the section `notes:recent` for a morning
message (`<root>/core/skill/references/delivery.md`).

## 4. Show the user how to use it

Tell them to just say "note this ..." in a session. Rules you follow: `<root>/playbooks/notes/code/SKILL.md`.
Mention folders, finding, moving, ticking off, and exporting.

## 5. Change or remove

- Change: folders, moving notes, the morning-message part: just ask me.
- Remove: `aipb uninstall notes --data delete|archive`. The notes live outside the playbook folder, so removing
  asks: ask the user (manager skill), do not choose. `archive` leaves a `.tar.gz` in their home folder.
  The day-log lines stay in the diary (they point at notes that are gone).

Record any problem you had to solve in the knowledge base (manager skill).
