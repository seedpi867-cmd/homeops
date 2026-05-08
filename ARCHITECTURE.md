# homeops — Architecture

**For:** Sarah Lin, 41. ER nurse three 12s/week. Husband Matt, paramedic on rotating shifts. Two kids — Owen (12, middle school: band + soccer + math tutor) and Maya (9, elementary: swim + piano, 504 plan for ADHD). Sarah's mother Linh (68, widowed last year) lives 15 min away.

Sarah is the household CEO. Inbox: 4,200 unread, growing ~80/day. She is not drowning in *one* workflow — she is drowning in *all of them at once*, and the part that breaks her is constant context-switching across school + sports + medical + social + financial + family.

**Thesis:** every existing family tool (Cozi, AnyList, TimeTree, Google Family) requires Sarah to *enter the data*. They are calendars, not agents. Sarah needs a layer that **reads her inbox, her calendar, her subscriptions, her health cadences, her relationships — and produces a single morning queue of decisions she actually has to make**, with drafts as a side-channel for the awkward replies she keeps avoiding.

This is the catalog's first **multi-trigger queue-driven** agent: four feeders, one decision queue, one daily digest. If the pattern holds, it generalises to anyone running a portfolio of recurring obligations rather than a single workflow.

---

## What runs autonomously

Every cycle (default: every 30 minutes 06:00–22:00, hourly otherwise):

1. **Collectors watch real sources.**
   - `email_drop` — watches `inputs/email_drop/*.eml`. Sarah's Gmail filters drop forwarded + selected family-ops mail to a Drive folder synced to disk; the watcher ingests new `.eml` files, parses sender / subject / date / body, persists. (Real IMAP is opt-in via config; same code path.)
   - `schedule` — generates time-based work items: "field trip date in 4 days, no RSVP recorded", "Owen's pediatrician annual due in 9 days", "Maya's 504 review window opens in 6 weeks".
   - `subscription_watch` — emits a queue entry 14 days before each subscription auto-renews, every renewal, exactly once.
   - `cadence_watch` — for every (kid, provider) row in `health-cadences`, computes overdue and emits "Owen has not seen pediatrician in 14 months — 2 months overdue".
   - `relationship_watch` — for every relationship in `relationships`, emits "you have not replied to <name> in 47 days" past the per-tier threshold.

2. **Triage classifies every input without prompting.**
   - 9 categories: `school_action`, `school_fyi`, `sports_schedule`, `sports_ask`, `medical_reminder`, `medical_result`, `social_invite`, `household_bill`, `household_subscription`, `family_message`, `junk`.
   - Rules-based first (sender domain + subject regex + body keywords). Ambiguous items escalate to the brain in the same cycle as classifier-uncertain items, applying the cycle-35 lesson (escalate-ambiguous lane).
   - Date extraction runs alongside classification — every mention of a date → candidate event with `(source_inbox_id, raw_text, extracted_date, confidence)`.
   - Pipeline scoring runs against the calendar, subscription, cadence, and relationship tables: every candidate event scored for conflict; every renewal scored for review-window-open; every cadence scored for overdue; every relationship scored for staleness.

3. **Brain (Claude CLI) produces the daily digest + decisions + drafts.**
   - Once per day (or on-demand) the brain receives the full queue and Sarah's policy and writes:
     - One `===DIGEST===…===END===` block — 5–7 line morning brief.
     - One `===DECISION{id}===…===END===` block per queue item needing yes/no — with a clear ask, options, and a recommended default.
     - One `===DRAFT{id}===…===END===` block per draftable reply — RSVPs, polite declines, scheduling responses, family messages, coach asks.
     - One `===NOTE{id}===…===END===` per item carrying internal context (why-this-was-flagged).
   - Marker-block protocol matches showrunner. Per-item prompt fan-out kicks in once total prompt > 40KB.
   - Brain *does not classify routine inbox items* — that already happened at triage. The brain only sees the items triage promoted (escalations, draftable replies, ambiguous).

4. **Gates enforce policy on every outbound action.**
   - `autoreply_block` — drafts only, the agent never transmits. Hard rule.
   - `rate_limit` — max 3 drafted RSVPs / day per parent inbox; max 1 follow-up per recipient per 7 days.
   - `dedup` — same event mentioned three times produces one queue entry, not three.
   - `threshold` — any commitment > `family.budget.review_threshold` is escalation, not auto-handled. Any health action requires Sarah's approval. Any relationship reply to family-tier-A goes to Sarah, never auto-drafted with a "send" tap (drafts are advisory).
   - `content_validator` — drafts must have target person, draft type, ask matched, voice band passed; soft warn vs hard block (cycle 35 lesson — bands, not single threshold).
   - `hours` — items marked `morning_brief_only` only surface in the digest, not as live notifications.

5. **EXECUTE writes the work to disk and advances state.**
   - Decisions land in `decisions/queue.csv` (current queue) and per-day `decisions/queue-YYYY-MM-DD.csv` (frozen daily snapshot).
   - Drafts land in `drafts/<type>/<id>.md`.
   - Digest lands in `digests/YYYY-MM-DD.md`.
   - Pipeline transitions: candidate event → calendar event (after Sarah confirms); subscription → reviewed; cadence → scheduled; relationship → contacted.
   - All actions logged to `state.db.actions`.

6. **REFLECT updates memory and health.**
   - Cycle metrics (collected, classified, queued, decided, drafted, escalated).
   - Long-term memory updated: classifications Sarah overrode (trains the rules), drafts Sarah edited (trains voice).
   - Health: circuit breakers per integration; if claude CLI fails 3× in a row, escalation entry to queue.

**The agent never sends.** Drafts sit on disk; Sarah taps send from her phone. Send-rights are out of scope until Sarah trusts the drafts (refine phase).

---

## What escalates to Sarah

Every item not auto-handled lands in `decisions/queue.csv`, surfaced on the dashboard, summarised in the morning digest:

- **New activity sign-ups** — cost, time, conflict implications.
- **Calendar conflicts** the agent has no policy to resolve (piano vs. new soccer practice — both Tuesday 4pm).
- **Unusual bills** — new payee, charge above threshold, charge the agent has not seen before.
- **Medical scheduling** — pediatrician overdue, allergist follow-up needed, dentist 6-month due.
- **Subscription review-window** — every subscription, once per renewal, 14d before charge.
- **Relationship staleness** — "you have not replied to X in N days" past per-tier threshold.
- **High-stakes school items** — IEP/504 invites, suspected bullying, teacher concerns.
- **Family-relationship signals** — Linh's third "I forgot to take my pill" mention this week.
- **Health degradation** — claude failing, parser failing, classifier confidence collapse.

Sarah resolves each by editing `decisions/queue.csv` (status: `approve`, `reject`, `defer`, `override`) or clicking on the dashboard. Resolutions roll into `decisions/resolved.csv` and feed long-term memory.

---

## What is out of scope (v1)

- Sending email or text. Drafts only.
- IMAP fetching by default. `.eml` drop watcher is the supported path; IMAP code path is stubbed for opt-in.
- Push notifications. The morning digest + the dashboard are the surfaces.
- Reading Linh's inbox or Matt's inbox. Sarah's pipe only — Linh forwards what matters; Matt's ops are out of scope.
- Calendar booking. Drafts proposed times against Sarah's known availability snapshot; Sarah confirms.
- Bill paying. Drafts an "approve renewal / cancel" decision; Sarah acts.

---

## Five phases

```
COLLECT → TRIAGE → BRAIN → EXECUTE → REFLECT
```

```
edge/collectors/*       triage/classifier.py        brain/executive.py        tools/*                  memory/*
   ↓                        ↓                            ↓                       ↓                       ↑
state.db.inbox          state.db.* (scored)         digest + decisions       decisions/queue.csv      cycle log
candidate_events        work_items (above_thr)      + drafts (marker-block)  drafts/<type>/<id>.md    dashboard
subscriptions                                                                digests/YYYY-MM-DD.md    regenerated
cadences
relationships
```

---

## File map

```
homeops/
├── ARCHITECTURE.md           (this file)
├── AGENT.md                  (Sarah-facing identity, voice, scope)
├── README.md                 (10-min setup)
├── config.yaml               (family.yml — the policy file Sarah edits)
├── config.py                 (loader)
├── orchestrator.py           (5-phase cycle, the loop)
├── start.sh / stop.sh        (one-command lifecycle)
│
├── edge/
│   ├── state/
│   │   ├── schema.sql        (kids, providers, calendar, subscriptions,
│   │   │                      cadences, relationships, inbox, candidate_events,
│   │   │                      queue, drafts, digests, actions, decisions,
│   │   │                      cycles, health)
│   │   ├── db.py             (WAL-mode helpers, init-if-missing, log_action)
│   │   └── seed.py           (Sarah's family — kids, providers, baseline calendar,
│   │                          subscriptions, cadences, relationships)
│   ├── collectors/
│   │   ├── email_drop.py     (.eml file watcher; IMAP path stubbed)
│   │   ├── schedule.py       (time-based queue entries)
│   │   ├── subscription_watch.py
│   │   ├── cadence_watch.py
│   │   └── relationship_watch.py
│   ├── gates/
│   │   ├── autoreply_block.py
│   │   ├── rate_limit.py
│   │   ├── dedup.py
│   │   ├── threshold.py
│   │   ├── content_validator.py
│   │   └── hours.py
│   └── health/
│       ├── circuit.py
│       └── escalator.py
│
├── triage/
│   ├── classifier.py         (rules-first, ambiguous → brain)
│   ├── date_extractor.py     (rule-based date pulls; ISO + relative)
│   ├── prioritizer.py        (queue scoring across all feeders)
│   └── rules.yaml            (sender + subject + body classification rules)
│
├── brain/
│   ├── executive.py          (Claude CLI caller, marker-block parser)
│   ├── prompts/
│   │   ├── system.md         (Sarah's voice, family context, hard rules)
│   │   ├── digest.md         (morning brief shape)
│   │   ├── decision.md       (decision-block shape)
│   │   ├── draft_rsvp.md
│   │   ├── draft_scheduling.md
│   │   ├── draft_decline.md
│   │   ├── draft_coach_reply.md
│   │   └── draft_family_message.md
│   └── decisions/
│       ├── pending.yaml
│       └── resolved.yaml
│
├── memory/
│   ├── working.json
│   ├── short_term.json
│   └── long_term/
│       ├── voice.md          (Sarah's curated voice samples)
│       ├── people.json       (coaches, parents, teachers — last contact)
│       └── playbook.md       (lessons from resolved decisions)
│
├── dashboard/
│   ├── server.py             (stdlib http.server)
│   ├── render.py             (state.db → HTML)
│   └── templates/index.html
│
├── tools/
│   ├── advance_state.py      (queue, calendar, cadence transitions)
│   ├── write_draft.py
│   └── write_digest.py
│
├── inputs/
│   └── email_drop/           (Sarah's Gmail filter writes here)
│
├── drafts/
│   ├── rsvp/  scheduling/  decline/  polite_reply/
│   ├── family_message/  coach_reply/
│
├── digests/                  (per-day morning briefs)
├── decisions/                (queue.csv + per-day frozen snapshots + resolved.csv)
├── logs/                     (per-cycle logs)
└── seed/                     (30 mock .eml emails covering 9 categories)
```

---

## Schema (sqlite, WAL)

```sql
-- People & their orbits
kids(id, name, age, school, grade, notes_md)
providers(id, name, kind, phone, portal_url, notes_md)
-- kind: pediatrician | dentist | orthodontist | allergist | optho | therapist | tutor | coach

-- Calendar (the family's view of truth)
calendar_events(id, kid_id, kind, title, starts_at, ends_at, location,
                source, source_ref, status, created_at)
-- kind: school | sports | medical | social | family | household
-- status: proposed | confirmed | conflicted | resolved | past | cancelled

-- Health cadences (per kid per provider)
cadences(id, kid_id, provider_id, target_interval_days, last_visit_at,
         next_due_at, status, notes_md)
-- status: ok | due_soon | overdue | scheduled

-- Subscriptions
subscriptions(id, name, amount_cents, cadence, next_charge_at,
              category, status, notes_md, last_reviewed_at)
-- cadence: monthly | annual | quarterly
-- status: active | review_window | cancelled

-- Relationships
relationships(id, name, kind, tier, last_contact_at, staleness_days,
              notes_md)
-- kind: family | friend | parent_of_friend | coach | teacher
-- tier: 1 (must reply) | 2 (should reply) | 3 (when possible)

-- Inbox (raw)
inbox_items(id, source, received_at, sender, subject, body, raw_path,
            classification, confidence, related_kid_id, related_event_id,
            related_provider_id, status, ambiguous)
-- source: email_drop | imap | manual
-- classification: school_action | school_fyi | sports_schedule | sports_ask
--                | medical_reminder | medical_result | social_invite
--                | household_bill | household_subscription | family_message | junk
-- status: new | classified | queued | drafted | done | ignored | escalated

-- Candidate events extracted from inbox (pre-confirmation)
candidate_events(id, inbox_item_id, kid_id, kind, title,
                 extracted_date, raw_text, confidence, status)
-- status: pending | promoted | rejected | duplicate

-- The unified queue (everything that needs a decision or a draft)
queue_items(id, kind, source, ref_id, title, summary, urgency,
            decision_required, draftable, draft_type, dedup_key,
            status, created_at, decided_at, decision)
-- kind: inbox_action | event_conflict | subscription_review
--       | cadence_overdue | relationship_stale | bill_unusual | escalation
-- status: open | drafted | escalated | resolved | superseded
-- decision: approve | reject | defer | override | (null while open)

-- Drafts
drafts(id, type, target_kind, target_id, queue_item_id, status,
       file_path, gates_passed, gates_blocked, body_excerpt,
       created_at, approved_at, blocked_reason)
-- status: drafting | gated | ready | approved | rejected | superseded

-- Digests (one per day)
digests(id, day, file_path, body_excerpt, items_summarised, created_at)

-- Operational
cycles(id, started_at, ended_at, items_in, items_classified,
       queue_opened, queue_resolved, drafts_created, drafts_blocked,
       decisions_opened, notes)
actions(id, cycle_id, phase, action, target_kind, target_id, ok,
        detail, at)
decisions(id, kind, target_kind, target_id, summary, context,
          options_json, default_option, status, created_at, resolved_at,
          resolution)
-- status: pending | approved | rejected | edited | hold
health(integration, last_ok_at, fail_streak, circuit_open, last_error)
```

---

## Triage rules (rules.yaml shape)

Every rule is `(matcher, classification, kid_attribution_optional, draftable_optional)`. Matcher is `sender_domain | sender_address | subject_regex | body_keyword`. First match wins; ambiguous (no rule fires OR multiple disagreeing rules fire) escalates to brain.

```yaml
rules:
  - name: school_owen_newsletter
    sender_domain: oakridge-middle.edu
    subject_regex: "weekly newsletter|principal's update"
    classification: school_fyi
    kid: owen
  - name: school_permission_slip
    sender_domain: "*.edu"
    subject_regex: "permission slip|sign and return|consent form"
    classification: school_action
    draftable: true
  - name: medical_mychart
    sender_domain: mychart.org
    classification: medical_reminder
  - name: medical_lab_result
    sender_domain: mychart.org
    subject_regex: "result|new test"
    classification: medical_result
  - name: sports_coach_email
    sender_address_in: coaches
    classification: sports_ask
    draftable: true
  - name: subscription_renewal
    subject_regex: "your subscription|renewing|will renew|charged"
    classification: household_subscription
  - name: bill_statement
    subject_regex: "statement is ready|payment due|invoice"
    classification: household_bill
  - name: birthday_invite
    subject_regex: "birthday|party|come celebrate"
    classification: social_invite
    draftable: true
```

---

## Gate stack

```python
# pre-draft (before brain produces anything for an item)
[autoreply_block, rate_limit, dedup, threshold, hours]

# post-draft (after brain produces a draft)
[content_validator]
```

`autoreply_block` is constant — it only ever returns `allow=False, reason="agent never transmits"` for any *send* action. It is wired so a future "send" path cannot bypass it; drafts are always marked `ready_for_human_send`.

`threshold` checks against `family.yml`:

```yaml
budget:
  review_threshold_cents: 5000        # any commitment > $50 → escalation
  unusual_bill_threshold_cents: 10000 # any unseen payee > $100 → escalation
health:
  any_action_requires_approval: true  # all medical scheduling escalates
relationships:
  family_tier1_requires_approval: true  # never auto-draft to family tier 1
calendar:
  conflict_priority:                  # piano vs new soccer → piano wins
    - piano
    - swim
    - school
    - tutor
    - soccer
    - social
```

---

## Brain prompt structure

One marker-block prompt per cycle while size < 40KB; per-item fan-out beyond.

System message: Sarah's voice + family ops context + hard rules (no autoreply, drafts only, escalate-on-uncertainty, every decision needs a default option).

User message: assembled queue snapshot — open items, their type, the source signals (inbox excerpt / cadence facts / subscription record / relationship facts), Sarah's policy.

Expected output (marker-block, parsed deterministically):
```
===DIGEST===
{5–7 line morning brief}
===END===

===DECISION q_2026_05_09_owen_camp===
ASK: Owen's camp deposit due Mar 15 — $295.
CONTEXT: Same camp 2024 + 2025; Owen requested return; budget OK; date does not conflict.
OPTIONS: approve | defer | reject
DEFAULT: approve
NOTE: This is above the budget threshold and requires your call. Owen asked twice.
===END===

===DRAFT d_2026_05_09_mara_party===
TARGET: Mara's mom (parent_of_friend, tier 2)
TYPE: rsvp
BODY: Yes, Owen would love to come to Mara's party Saturday — what should we bring? Thanks, Sarah
===END===

===NOTE n_2026_05_09_swim_meet===
The swim meet on Saturday 7am moved from the originally communicated 9am. Adding to candidate_events for confirmation.
===END===
```

`executive.py` parses these with stable regex anchored on the `===KIND_id===` headers. Unparseable blocks land in `actions(detail=...)` with `ok=False` and surface as a health escalation.

---

## Dashboard

`dashboard/server.py` (stdlib) serves `dashboard/templates/index.html` populated from `render.py` reading `state.db`. Sections, top-to-bottom:

1. **This week** — Mon–Sun. Per-day events grouped by kid. Conflicts highlighted.
2. **Decision queue** — open items, urgency, ask, default. Each row links to the source.
3. **Cadences overdue** — kid, provider, last visit, next due, status.
4. **Subscriptions in review window** — name, amount, charges in N days, recommended action.
5. **Relationship staleness** — name, tier, last contact, draft button.
6. **Today's digest** — link to `digests/YYYY-MM-DD.md`.
7. **Health** — per-integration status, last cycle stats, circuit breaker state.

This is the catalog's first agent with an always-visible status surface — the closing of the cycle-37 dashboard gap.

---

## Test plan (verified before ship)

1. **Seed.** `seed/` directory provides 30 mock `.eml` files spanning all 9 categories, plus baseline calendar + subscriptions + cadences + relationships. `python3 orchestrator.py --seed-only` populates DB.
2. **Single cycle.** `python3 orchestrator.py` — every email classified, queue populated, digest written, drafts written. Inspect `decisions/queue-YYYY-MM-DD.csv`, `digests/YYYY-MM-DD.md`, `drafts/*/`.
3. **Multi-trigger.** Subscription due in 12 days produces a queue entry with no inbox arrival. Cadence overdue produces a queue entry with no inbox arrival. Same.
4. **Dedup.** Three emails about the same field trip → one queue entry, one candidate event.
5. **Conflict.** Add proposed event that conflicts with calendar → flagged `conflicted`, not auto-promoted.
6. **Threshold.** Bill > threshold → `escalation`, not auto-handled.
7. **Sarah-shaped end-to-end.** Open digest → mark 5 decisions in queue.csv → next cycle reflects them; resolved items move to `resolved.csv`; affected pipelines advance.
8. **Dashboard.** Live counts match DB; cadence overdue list matches; week view renders without manual data entry.
