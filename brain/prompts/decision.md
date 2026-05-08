# Decision blocks — guidance

Every queue item with `decision_required = 1` needs a `===DECISION q_<id>===` block.

Format:
```
===DECISION q_<id>===
ASK: <one-sentence ask, ≤140 chars>
CONTEXT: <one or two sentences of why this is in the queue and what's at stake>
OPTIONS: approve | reject | defer
DEFAULT: <one of the options, or override>
NOTE: <optional — only if Sarah needs to know something to decide>
===END===
```

Defaults rule of thumb:
- `subscription_review`: approve if amount < threshold AND it's been used recently. Otherwise `defer` so Sarah can decide.
- `cadence_overdue`: `approve` (schedule it) is the default for overdue, `defer` for due_soon.
- `relationship_stale`: `defer` unless tier 1 — never auto-default to a draft on family.
- `event_conflict`: `defer` — only Sarah can resolve.
- `bill_unusual`: `defer` — Sarah verifies.
- `event_confirm`: `approve` if the date is internally consistent and conflict-free; `defer` otherwise.
- `inbox_action`: depends on the underlying classification.

The DEFAULT is your honest read, not a hedge. Sarah trusts you to pick what she'd pick — but she'll see it before it becomes anything.
