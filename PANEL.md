# Panel standard (for contributors and agents)

This is the contributor guide for the optional AI Playbooks web panel. The architecture, security model and
rationale are in [DESIGN.md](DESIGN.md) section 26; this file is the practical standard: how a playbook describes
what the panel shows, which widgets exist, and how to propose a new one. The machine-readable contract is in
[`panel/schema/`](panel/schema/) and wins over prose if they ever disagree.

## The idea

A playbook never ships HTML, CSS or JavaScript to the panel. It adds a small **declarative** `panel` block (and a
structured `requires` block) to its `playbook.json`. The panel draws it with one design system. A playbook without a
block still works: the panel uses a generic template (summary, settings read-only, schedule, events, pause/resume).
So the block enriches, it is never required, and a mistake in it cannot break the panel.

Pause/resume, schedule, delivery route and the event history are **automatic** for every playbook. Do not define them.

## Files

| File | What |
|---|---|
| `panel/schema/panel-1.json` | JSON Schema (draft 2020-12) for the `panel` block, version 1 |
| `panel/schema/requires-1.json` | JSON Schema for the `requires` block |
| `panel/schema/examples/*.panel.json` | Complete example blocks for `uptime`, `server-watch`, `daily-brief` |
| `panel/schema/examples/requires.*.json` | Example `requires` blocks |

Check your block with `aipb panel check <playbook>` (a playbook id, or a folder; no argument checks them all). The same
checks run when the playbook is installed or updated. A manifest that carries `requires` or `panel` needs `core_min` 0.5.0 or
higher. Core keeps a mirror of the schemas in `core/schema/` (an installed core has no `panel/` folder); change both together,
`panel/schema/` is the canonical copy and a test compares them.

## The `panel` block

```json
"panel": {
  "version": 1,
  "summary": {"from": "summary.json"},
  "widgets": [
    {"type": "status", "title": "Overall", "source": {"summary": {}}, "field": "status"},
    {"type": "stat", "title": "Open incidents", "source": {"incidents": {"state": "open"}}, "agg": "count"},
    {"type": "events", "title": "Recent alerts", "span": 2, "source": {"events": {"limit": 10}}}
  ],
  "settings": ["TARGETS", "FAILURES_BEFORE_ALERT"],
  "actions": [{"id": "check-now", "label": "Check now", "run": "aipb run uptime", "confirm": false}]
}
```

| Field | Meaning |
|---|---|
| `version` | Always `1` for this standard |
| `summary` | `{"from": "summary.json"}`: the one-line status (core C4) |
| `reads` | Other playbook ids whose data you read through the core API. Shown to the user. Default none |
| `widgets` | 1 to 24 widgets, shown in order |
| `settings` | Question keys the user may edit in the panel. Secret keys are write-only |
| `actions` | Up to 8 named actions. v1: exactly `aipb run <your own id>` (`{playbook}` stands for it) |

Limits: the whole block is at most 16 KB serialized; titles and labels at most 120 characters. Text may be a string or
`{"en": "...", "tr": "...", "de": "...", "es": "..."}` (English required). Every widget has `type`, `title` and
optionally `description`, `span` (1 = one column, 2 = full row on wide screens; small screens are one column) and `empty`
(what to show with no data: say what to do next).

## Widget catalog (closed set)

| `type` | Shows | Needed fields | Allowed sources |
|---|---|---|---|
| `stat` | One number or value, optional status from thresholds | `source`; optional `field`, `agg` (count, last, sum, avg, min, max), `format`, `unit`, `thresholds` | summary, state, history, incidents, events, config |
| `status` | One status badge (icon + word) | `source`; optional `field`, `map` (raw value to ok/warn/problem/paused/unknown) | summary, state, history, incidents, events, config |
| `table` | Rows and columns, paginated, real `<table>` | `source`, `columns[]` (`key`, `label`, `format`, `align`); optional `sort`, `page_size` | state, history, incidents, events, timeline |
| `list` | Short list, one item per row | `source`, `primary`; optional `secondary`, `status`, `limit` | state, history, incidents, events, timeline |
| `series` | Line or area chart over time, with a data table behind it | `source` (history with `x`, `y`, optional `group`, `window`); optional `style`, `unit`, `format` | history |
| `bar` | Horizontal bars | `source`, `label`, `value`; optional `format`, `max`, `limit` | state, history, incidents, events, timeline |
| `events` | Event feed (notifications, runs, incidents) | `source` | events, timeline, incidents |
| `timeline` | Events grouped by day | `source`; optional `group_by` | events, timeline, incidents |
| `kv` | Label/value pairs | `items[]` (`label`, `source`, optional `field`, `format`) | each item: summary, state, history, incidents, events, config |
| `markdown` | Author-written explanation | `content` (max 2000 characters) | none (static text) |
| `form` | Edit settings (drawn from `questions[]`) | optional `keys` (a subset of `settings`) | none |

`format` values: `text`, `number`, `percent`, `duration`, `bytes`, `time`, `relative_time`, `badge`, `status`. All render
as text. There is no `link` or `html` format in v1.

Thresholds turn a number into a status: `{"direction": "above", "warn": 80, "problem": 95}`. The result is shown with an
icon and a word, never by colour alone.

## Data sources

Exactly one source key per `source` object.

| Source | Form | Reads |
|---|---|---|
| `summary` | `{"summary": {}}` (optional `playbook` with `reads`) | `summary.json`: `status`, `line`, `updated`, `stale` |
| `state` | `{"state": "state.json", "path": "$.targets[*]"}` | `state.json` or `incidents.json` in your playbook folder |
| `history` | `{"history": "data/*.jsonl", "x": "at", "y": "ms", "group": "target", "window": "24h"}` | your `data/` JSONL files (only if the user enabled history) |
| `incidents` | `{"incidents": {"state": "open", "limit": 20}}` | core incident records (own playbook by default) |
| `events` | `{"events": {"kind": ["notification"], "level": ["critical"], "limit": 10}}` | core event store (own playbook by default) |
| `timeline` | `{"timeline": {"category": "meals", "limit": 20}}` | core timeline (C5) |
| `config` | `{"config": ["DISK_WARN"]}` | non-secret settings of your playbook |

Rules the checker enforces:
- Files are inside your own playbook folder; no `..`, no absolute paths, no secrets folder.
- `path` is restricted JSONPath: `$`, `.key`, `[n]`, `[*]`. An object under `[*]` becomes rows whose key is available as `_key`
  (so `$.targets[*]` over `{"https://a": {...}}` gives rows with `_key` = the address).
- A `config` key must be a question in your manifest and must not be `secret: true`. Names that look secret (`TOKEN`,
  `PASSWORD`, `SECRET`, `KEY`, `AUTH`, `COOKIE`, ... as a whole word of the name; `KEYWORD` and the row key `_key` are fine) are
  refused in sources and field names, and in `settings` unless the question is `secret: true` (then it is write-only).
- `_key` (the row key) works only with a `state` source whose `path` contains `[*]` (`$.backups[*].test` keeps the backup's
  key). A `timeline` source needs `"diary"` in `reads` (unless the playbook is `diary`): it is the user's day log. A `series` needs `x` and `y`. A `form`
  needs `settings` (and its `keys` must be in them). Text that looks like a secret or token is refused anywhere in the block.
- Data from another playbook needs `reads` and still comes only through the core API.
- Everything that came from mail, web pages or logs is shown as text. Do not put such data in `markdown` content.

How values are shown: an object of plain values under `[*]` becomes rows `{_key, value}`; `format: "duration"` reads `unit`
(`ms`, `s`, `m`, `h`, `d`); in a `list`, a `secondary` field whose name ends in `_at` is shown as a time. Passwords and query
strings in addresses are masked, fields whose names look secret are dropped, and each file and answer has a size cap.

## Local widget extensions (your own view, not for pull requests)

Put a folder in `<root>/panel-ext/<name>/`. No update touches it, and uninstalling the panel leaves it there.

```json
{"version": 1, "playbook": "uptime", "title": "My view", "height": 240,
 "sources": {"targets": {"state": "state.json", "path": "$.targets[*]"}},
 "script": "widget.js", "style": "widget.css"}
```

`widget.js` is a plain script (not a module). It draws into `#root` and gets data from `aipb.onData(function (data) { ... })`,
where `data.targets` is what the server resolved for that declared source; `aipb.request("targets")` fetches it again. It runs
in a sandboxed iframe with no network, no storage, no cookies and no access to the panel page; the card says "custom". Sources
follow the block rules above, for your own playbook only. Limits: 8 per playbook, 8 sources, 64 KB script, 16 KB style,
256 KB of data. Problems are shown on the card (`aipb panel check` does not look at extensions). A content policy cannot block
WebRTC; the panel removes it from the frame, but treat an extension as code you chose to trust with the data it declares.

## Actions

An action is a name the panel may run, registered when the playbook is installed. The browser sends only the id, never
command text. v1 allows exactly `aipb run <own id>`. Use `confirm: true` for anything that sends messages or changes
something outside the playbook's own state. There is no way to run other commands from a block.

The panel's own controls (pause and resume, schedule, notification route, settings, secrets, channel test and removal) are
not playbook actions: they are fixed, named server-side actions that every playbook gets automatically (DESIGN.md section 26.8).
Settings the user may change are exactly the non-secret `questions[]` of the manifest; a `secret: true` question is write-only
(the form shows "set" or "not set", never the value, and asks for the password before writing it).

## `requires`

Structured requirements, read by the catalog and the install form (DESIGN.md section 26.7):

```json
"requires": {
  "channels": {"min": 1, "types": ["telegram"], "buttons": false},
  "secrets": [{"key": "CALENDAR_URLS", "label": "Secret calendar address", "guide": "calendar-ics"}],
  "human_steps": [{"guide": "calendar-ics", "summary": "Copy the secret address from your calendar."}],
  "agent_needed": true,
  "agent_reason": "The calendar part needs a secret address.",
  "untrusted_input": ["mail"]
}
```

- `agent_needed: false` (no secrets, no human steps) means the panel can offer the **form install**; otherwise it offers a
  copy-ready **install prompt** for the user's own agent session.
- A secret without `store` must be a `secret: true` question in the same manifest; with `store` it lives in a shared secret
  file (for example `mailbox-default`).
- `untrusted_input` containing `mail` makes the event store keep titles only unless the user opts in; attachments are never kept.
- `min_core`, if given, equals `core_min`.

## Design tokens (normative)

All colours are CSS variables defined once; widgets never set their own colours. One hue family (black, white, greys).

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#ffffff` | `#0f0f0f` | page |
| `--surface` | `#f4f4f4` | `#1b1b1b` | cards |
| `--fg` | `#111111` | `#f2f2f2` | text |
| `--fg-muted` | `#595959` | `#a8a8a8` | secondary text |
| `--border` | `#767676` | `#8c8c8c` | borders, controls (UI contrast >= 3:1) |
| `--focus` | `#000000` | `#ffffff` | 2 px focus ring |
| `--invert-bg` / `--invert-fg` | `#111111` / `#ffffff` | `#f2f2f2` / `#0f0f0f` | "Problem" blocks |

Contrast (computed): light text 18.9:1, muted 7.0:1, border 4.5:1; dark text 17.1:1, muted 8.1:1, border 5.7:1. CI recomputes
these from the token file and fails below 4.5:1 for text and 3:1 for UI parts.

State is never colour alone. Use the five states: **Running** (filled circle + check), **Paused** (two bars, dotted border),
**Attention** (triangle + exclamation, thick border), **Problem** (inverted block + exclamation), **Data is old** (empty circle +
question mark, faded). Chart series differ by dash pattern, marker shape and direct label. Icons come only from the panel's SVG sprite.

## Accessibility checklist for a new widget

WCAG 2.2 AA: keyboard operable with a visible 2 px focus ring; real HTML semantics (tables are `<table>` with `<caption>`);
no information by colour alone; targets >= 44 x 44 px; works at 320 px and 200% text; a text or table equivalent for any graphic;
live updates announced only through the shared `aria-live="polite"` region; works with `prefers-reduced-motion`; texts through `core/messages/` (en, tr, de, es).

## Proposing a new widget or source

Playbooks cannot add widget types. If the catalog does not fit:
1. Try the closed catalog first (`table`, `kv`, `list`, `series` cover most cases).
2. If you need a different view only for yourself, use a **local widget extension** (sandboxed iframe, declared sources, no network); see DESIGN.md section 26.7.
3. If many playbooks would benefit, open an issue with the **Widget proposal** template (`.github/ISSUE_TEMPLATE/widget-proposal.md`):
   the data shape, a sketch, why existing widgets fail, the accessible alternative, and the threat check (how hostile text and large data behave).
   Maintainers decide; an accepted widget adds a schema version bump, a renderer, tests, and an entry here.

A PR that touches `panel/` needs: schema and `PANEL.md` updated together, an example, unit tests, a hostile-input test
for any new rendered value, Playwright and axe results in both themes, and the size budget kept.

## Examples

See `panel/schema/examples/`. In short:
- **uptime**: status + open incidents + a table of targets from `state.json` + a response-time series from `history` + recent alerts + settings form + a "Check now" action.
- **server-watch**: status, load and memory series, disk bars from state, thresholds as key/value from config, incident timeline.
- **daily-brief**: status, a key/value summary of settings, recent briefs from events, a short markdown note about the secret calendar address, `confirm: true` on "Run now".
