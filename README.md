# homeops

A household operations agent for the parent who runs the family's mental load.

Sarah Lin is 41, an ER nurse who works three 12-hour shifts a week. Her husband Matt is a paramedic on rotating shifts. Owen (12) does soccer and band. Maya (9) does swim and piano and has a 504. Sarah's mother Linh is 68, widowed last year, and calls three times a week. Sarah's inbox has 4,200 unread emails and grows by ~80 a day.

She is not drowning in *one* workflow. She is drowning in **all of them at once** — school + sports + medical + social + financial + family — and the part that breaks her is the constant context-switching.

Existing tools (Cozi, AnyList, TimeTree, Google Family) require *Sarah to enter the data*. They are calendars and lists, not agents. **homeops reads the inbox, the calendar, the subscriptions, the health cadences, and the relationships, and produces one morning queue of decisions Sarah actually has to make** — with drafts as a side-channel for the awkward replies she keeps avoiding.

## What runs autonomously

Every cycle (30 min in working hours, 120 min off-hours):

- **Email is read and classified** (9 categories: `school_action`, `school_fyi`, `sports_schedule`, `sports_ask`, `medical_reminder`, `medical_result`, `social_invite`, `household_bill`, `household_subscription`, `family_message`, `junk`) by sender + subject + body rules. Ambiguous items escalate to the brain.
- **Dates are extracted** from email bodies into `candidate_events`. Duplicates within a 7-day window collapse to one queue entry.
- **Subscriptions** are surfaced 14 days before each renewal — once per renewal, exactly once. The $128 meal kit Sarah meant to cancel in February gets a decision-block before it charges again.
- **Health cadences** are tracked per (kid, provider). Pediatrician, dentist, orthodontist, allergist, optho — when a visit is overdue, the agent drafts a scheduling reply and flags it.
- **Relationships** decay on a per-tier clock — tier 1 (family) at 14 days, tier 2 (close friends + coaches) at 30, tier 3 (acquaintances) at 60. When stale, the agent drafts something soft.
- **Calendar conflicts** are detected against the family's known calendar and the priority list in config (piano > swim > school > tutor > band > soccer > social).
- **The morning digest** is written to `digests/YYYY-MM-DD.md`: 5–7 lines, what changed, what's coming, what needs a decision.
- **Drafts** are written to `drafts/<type>/<id>.md`. Six types: `rsvp`, `scheduling`, `decline`, `coach_reply`, `polite_reply`, `family_message`.
- **Gates run on every draft** — autoreply-block (always blocks send; this agent never transmits), rate limit, dedup, threshold (commitments > $50 escalate, unseen payees > $100 escalate), content validator (voice band hard/soft), hours.
- **Health is self-monitored** via circuit breakers per integration. Three failures in a row → escalation to the queue.
- **Memory accumulates** — voice samples from approved drafts, lessons from overridden defaults, people you've talked to.

## What escalates to Sarah

Every item lands in `decisions/queue.csv` with a default the agent recommends. Sarah resolves by editing the `decision` column (`approve` / `reject` / `defer`) or clicking on the dashboard.

- New activity sign-ups (cost, conflicts, time)
- Calendar conflicts with no policy to resolve
- Bills above threshold or from new payees
- Medical scheduling — every overdue cadence
- Subscription review windows
- Stale relationships past per-tier threshold
- High-stakes school items (504/IEP, teacher concerns)
- Family signals (Linh's third missed-pill mention this week)
- Health degradation (claude failing, classifier collapsing)

The agent never sends. Drafts sit on disk; Sarah taps send from her phone.

## 10-minute setup

Requires: `python3` ≥ 3.10, `claude` CLI on PATH and signed in (OAuth, no API key), `sqlite3` Python module (stdlib).

Optional: `ollama` for local triage (graceful degrade — without it, classification falls back to rules).

```bash
git clone <repo> homeops
cd homeops

# 1. Edit config — set your kids, your cadences, your voice, your tiers
$EDITOR config.yaml

# 2. Initialise: schema + seed (mock household + 30 mock .eml emails)
python3 orchestrator.py --seed-only

# 3. Boot
./start.sh
# orchestrator → logs/orchestrator.log
# dashboard    → http://127.0.0.1:8742
```

Real usage: replace the mock seed with your actual household (`edge/state/seed.py`), point your inbox filter at `inputs/email_drop/` (Gmail filter → forward to drop folder synced via Drive/rclone), edit `config.yaml`, run `--seed-only`, then `./start.sh`.

## A morning with homeops

```
06:30  Sarah opens phone in kitchen. Dashboard:
         · 5 decisions waiting (camp deposit · swim signup · party RSVP ·
           Owen's checkup · streaming renewal)
         · 3 drafts ready (one tap to send)
         · 1 conflict flagged (piano vs new soccer practice — piano wins
           by your priority rule unless you override)
         · This week populated from overnight inbox
         · 1 escalation (Owen pediatrician 60d overdue + allergist
           overdue — want me to draft scheduling messages?)
06:33  Sarah taps approve on 4, defer on 1, sends 3 drafts.
06:34  Closes phone. Goes to work.
```

The delta isn't 20 minutes. It's that **Sarah is no longer the bottleneck**.

## Architecture in one paragraph

Five phases per cycle: COLLECT → TRIAGE → BRAIN → EXECUTE → REFLECT. COLLECT runs five collectors (`email_drop`, `subscription_watch`, `cadence_watch`, `relationship_watch`, `schedule`). TRIAGE classifies (`triage/rules.yaml` first; ambiguous → brain), extracts dates, scores everything for the queue. BRAIN calls `claude` once per day with a single marker-block prompt and parses `===DIGEST===` / `===DECISION{id}===` / `===DRAFT{id}===` / `===NOTE{id}===` blocks back out. EXECUTE applies Sarah's decisions from `decisions/queue.csv`, advances pipeline state, exports a fresh queue. REFLECT updates memory, runs health, writes the cycle row.

State is one `sqlite3` WAL-mode DB at `edge/state/state.db`. Schema in `edge/state/schema.sql`. Inputs are `.eml` files in `inputs/email_drop/`. Outputs are `digests/`, `decisions/`, `drafts/`. Dashboard is stdlib `http.server` reading the same DB.

See `ARCHITECTURE.md` for the full design and `AGENT.md` for the agent's voice and refusals.

## Files

```
config.yaml              policy — what Sarah edits
orchestrator.py          5-phase cycle
start.sh / stop.sh       lifecycle (orchestrator + dashboard)

edge/state/              sqlite + schema + seed
edge/collectors/         email_drop, schedule, subscription_watch,
                         cadence_watch, relationship_watch
edge/gates/              autoreply_block, rate_limit, dedup, threshold,
                         content_validator, hours
edge/health/             circuit breakers + escalator

triage/                  classifier (rules.yaml), date_extractor, prioritizer
brain/                   executive (claude CLI + marker-block parser),
                         prompts (system + per-draft-type)
memory/                  working / short_term / long_term (voice, people,
                         playbook, _learned)
tools/                   advance_state, export_queue
dashboard/               server (stdlib http) + render

inputs/email_drop/       .eml drop directory (your inbox filter writes here)
digests/                 morning briefs (one per day)
decisions/               queue.csv (open) + queue-YYYY-MM-DD.csv (frozen)
                         + resolved.csv
drafts/                  rsvp/, scheduling/, decline/, coach_reply/,
                         polite_reply/, family_message/
seed/                    30 mock .eml files spanning all 9 categories
```

## Configuring policy

Anywhere you find yourself overriding the agent on the same kind of thing twice, edit `config.yaml`:

- `gates.threshold.review_threshold_cents` — dollar line for "needs your call"
- `gates.threshold.unusual_bill_threshold_cents` — dollar line for unseen-payee escalation
- `gates.threshold.health_action_requires_approval` — never auto-handle medical
- `gates.threshold.family_tier1_requires_approval` — never auto-draft to family tier 1
- `relationships.staleness_days_by_tier` — how long is too long without a reply
- `cadences.remind_lead_days` — how early to surface upcoming health visits
- `subscriptions.review_window_days` — how long before a renewal to surface it
- `calendar.conflict_priority` — which activity wins in a conflict
- `voice.style_rules`, `voice.do_not_say` — how the agent sounds in drafts

The agent reads `config.yaml` at the start of every cycle. Save and the next cycle picks it up.

## Test plan

```bash
# 1. Seed → 30 emails + baseline household + subscriptions + cadences + relationships
python3 orchestrator.py --seed-only

# 2. One cycle → classify, queue, digest, drafts
python3 orchestrator.py
ls decisions/ digests/ drafts/*/

# 3. Multi-trigger → subscription/cadence/relationship produce queue entries with no inbox arrival
# (clear inputs/email_drop/, run again — queue still grows from the watchers)

# 4. Sarah-shaped end-to-end →
#    edit decisions/queue.csv: set decision column to approve/reject/defer
#    run orchestrator.py — items move to resolved.csv, pipeline advances
```

## Status

This agent is in active development. Built as part of the marrow catalog of autonomous agents.
