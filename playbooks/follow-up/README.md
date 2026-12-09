# Follow-up

Once a day, one list of the conversations that are waiting for an answer.

```
ℹ️ Follow-up: 2 conversations are waiting
- You wrote to ann@corp.example: "Invoice question" - no answer for 4 days. [3fa91c]
- You wrote to bob@shop.example: "Delivery date" - no answer for 3 days. [b81d02] (last reminder)

Answered it already, or no longer needed? Tell the assistant "done" with the id in [brackets] ...
```

- **By relationship, never by content.** It looks at who wrote last, who you have written to before and the
  mail headers. A message that says "urgent action required" from a stranger is not followed.
- **Default:** you wrote last and nobody answered for 3 days. **Optional:** people you know who wrote to you
  and got no reply (newsletters, noreply, mailing lists and promotions never count). **By hand:** a Gmail
  label `follow`, or "follow this" in a session.
- **Reminders that calm down:** after 3 days, then 6, then 12, then it stops quietly. An answered
  conversation disappears by itself; "done" closes one.
- **Preview first:** setup shows what the last 30 days would have produced ("I would have followed these 5
  conversations - right?") before anything is enabled.
- **Read-only.** Mail is never marked, moved, labelled or deleted, and nothing is ever sent. Optional (off by
  default): a short follow-up draft in your Drafts folder, an AI-worded text you review, or a fixed template.
- Logs and state hold counts only, no subjects or addresses. English, Turkish, German, Spanish.

## What you can change

Just tell your assistant: "Wait 5 days instead", "also remind me about people who wrote to me", "follow this
mail", "prepare a draft for that one", "at most 2 reminders". Custom code (a different time of day) is marked
as customized and kept across updates.

**Install:** open Claude Code on your server and say:

```
Install the follow-up playbook from https://github.com/kuralayusha/ai-playbooks
```

**Honest limits:** it needs a mailbox set up (Gmail app password, read-only IMAP). A label as a switch works on
Gmail only. It cannot know about answers you gave by phone: say "done".

Requirements: Linux server, Python 3.9+, AI Playbooks core with the mailbox foundation.
