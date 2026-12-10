---
name: Widget proposal
about: Propose a new panel widget type or data source (read PANEL.md first)
labels: panel, widget-proposal
---

**What should be shown?** (one sentence, and which playbook(s) need it)

**Why can't the existing widgets do it?** (stat, status, table, list, series, bar, events, timeline, kv, markdown, form)
Did you try a local widget extension (DESIGN.md section 26.7)? Why is that not enough?

**Data shape** (source type, example rows or values, size in the worst case)

**Sketch** (text or image of the widget on a phone and on a wide screen)

**Accessible alternative** (keyboard use, screen reader text, a table or text equivalent, not colour alone)

**Hostile input check** (what if a value is `<script>`, 10,000 characters, or contains control or bidi characters?)

**Secrets** (could any value be a secret? how is it kept out?)
