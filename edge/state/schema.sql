-- homeops schema. SQLite, WAL mode (set in db.py).
-- All persistent state lives here. Files on disk (eml, drafts, digests) are
-- pointed at by file_path columns, never duplicated.

PRAGMA foreign_keys = ON;

-- ----- People & their orbits ------------------------------------------------

CREATE TABLE IF NOT EXISTS kids (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    age         INTEGER,
    school      TEXT,
    grade       INTEGER,
    notes_md    TEXT
);

CREATE TABLE IF NOT EXISTS providers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    -- pediatrician | dentist | orthodontist | allergist | optho |
    -- therapist | tutor | coach | school
    phone       TEXT,
    portal_url  TEXT,
    notes_md    TEXT,
    UNIQUE(name, kind)
);

-- ----- Calendar (truth) -----------------------------------------------------

CREATE TABLE IF NOT EXISTS calendar_events (
    id            INTEGER PRIMARY KEY,
    kid_id        INTEGER REFERENCES kids(id),
    kind          TEXT NOT NULL,
    -- school | sports | medical | social | family | household
    title         TEXT NOT NULL,
    starts_at     TEXT NOT NULL,
    ends_at       TEXT,
    location      TEXT,
    source        TEXT,
    -- manual | inbox | promoted | imported
    source_ref    TEXT,
    status        TEXT NOT NULL DEFAULT 'confirmed',
    -- proposed | confirmed | conflicted | resolved | past | cancelled
    notes_md      TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_cal_starts ON calendar_events(starts_at);
CREATE INDEX IF NOT EXISTS idx_cal_status ON calendar_events(status);

-- ----- Health cadences ------------------------------------------------------

CREATE TABLE IF NOT EXISTS cadences (
    id                       INTEGER PRIMARY KEY,
    kid_id                   INTEGER NOT NULL REFERENCES kids(id),
    provider_id              INTEGER NOT NULL REFERENCES providers(id),
    target_interval_days     INTEGER NOT NULL,
    last_visit_at            TEXT,
    next_due_at              TEXT,
    status                   TEXT NOT NULL DEFAULT 'ok',
    -- ok | due_soon | overdue | scheduled
    notes_md                 TEXT,
    UNIQUE(kid_id, provider_id)
);

-- ----- Subscriptions --------------------------------------------------------

CREATE TABLE IF NOT EXISTS subscriptions (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL UNIQUE,
    amount_cents      INTEGER NOT NULL,
    cadence           TEXT NOT NULL,
    -- monthly | quarterly | annual
    next_charge_at    TEXT NOT NULL,
    category          TEXT,
    -- streaming | software | gym | meal_kit | kids_app | magazine | utility | other
    status            TEXT NOT NULL DEFAULT 'active',
    -- active | review_window | cancelled
    notes_md          TEXT,
    last_reviewed_at  TEXT
);

-- ----- Relationships --------------------------------------------------------

CREATE TABLE IF NOT EXISTS relationships (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    kind              TEXT NOT NULL,
    -- family | friend | parent_of_friend | coach | teacher | provider_admin
    tier              INTEGER NOT NULL,
    -- 1 (must reply) | 2 (should reply) | 3 (when possible)
    last_contact_at   TEXT,
    staleness_days    INTEGER,
    contact_email     TEXT,
    notes_md          TEXT,
    UNIQUE(name, kind)
);

-- ----- Inbox (raw + classified) --------------------------------------------

CREATE TABLE IF NOT EXISTS inbox_items (
    id                  INTEGER PRIMARY KEY,
    source              TEXT NOT NULL,
    -- email_drop | imap | manual
    received_at         TEXT NOT NULL,
    sender              TEXT,
    subject             TEXT,
    body                TEXT,
    raw_path            TEXT,
    classification      TEXT,
    -- school_action | school_fyi | sports_schedule | sports_ask
    -- | medical_reminder | medical_result | social_invite
    -- | household_bill | household_subscription | family_message | junk
    confidence          REAL,
    related_kid_id      INTEGER REFERENCES kids(id),
    related_event_id    INTEGER REFERENCES calendar_events(id),
    related_provider_id INTEGER REFERENCES providers(id),
    status              TEXT NOT NULL DEFAULT 'new',
    -- new | classified | queued | drafted | done | ignored | escalated
    ambiguous           INTEGER NOT NULL DEFAULT 0,
    dedup_key           TEXT
);
CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox_items(status);
CREATE INDEX IF NOT EXISTS idx_inbox_class ON inbox_items(classification);
CREATE UNIQUE INDEX IF NOT EXISTS uq_inbox_raw ON inbox_items(raw_path)
    WHERE raw_path IS NOT NULL;

-- ----- Candidate events extracted from inbox -------------------------------

CREATE TABLE IF NOT EXISTS candidate_events (
    id              INTEGER PRIMARY KEY,
    inbox_item_id   INTEGER NOT NULL REFERENCES inbox_items(id),
    kid_id          INTEGER REFERENCES kids(id),
    kind            TEXT,
    title           TEXT,
    extracted_date  TEXT,
    raw_text        TEXT,
    confidence      REAL,
    status          TEXT NOT NULL DEFAULT 'pending'
    -- pending | promoted | rejected | duplicate
);

-- ----- The unified queue ----------------------------------------------------

CREATE TABLE IF NOT EXISTS queue_items (
    id                  TEXT PRIMARY KEY,        -- stable string id
    kind                TEXT NOT NULL,
    -- inbox_action | event_conflict | subscription_review
    -- | cadence_overdue | relationship_stale | bill_unusual | escalation
    source              TEXT NOT NULL,
    -- email_drop | schedule | subscription_watch | cadence_watch
    -- | relationship_watch | brain
    ref_id              TEXT,
    title               TEXT NOT NULL,
    summary             TEXT,
    urgency             INTEGER NOT NULL DEFAULT 5,
    decision_required   INTEGER NOT NULL DEFAULT 1,
    draftable           INTEGER NOT NULL DEFAULT 0,
    draft_type          TEXT,
    dedup_key           TEXT,
    status              TEXT NOT NULL DEFAULT 'open',
    -- open | drafted | escalated | resolved | superseded
    decision            TEXT,
    -- approve | reject | defer | override | (null while open)
    created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    decided_at          TEXT,
    UNIQUE(dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_queue_status ON queue_items(status);
CREATE INDEX IF NOT EXISTS idx_queue_urgency ON queue_items(urgency);

-- ----- Drafts ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS drafts (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    -- rsvp | scheduling | decline | polite_reply | family_message | coach_reply
    target_kind     TEXT NOT NULL,
    -- relationship | inbox_item | queue_item | provider
    target_id       TEXT,
    queue_item_id   TEXT REFERENCES queue_items(id),
    status          TEXT NOT NULL DEFAULT 'drafting',
    -- drafting | gated | ready | approved | rejected | superseded
    file_path       TEXT,
    gates_passed    TEXT,
    gates_blocked   TEXT,
    body_excerpt    TEXT,
    blocked_reason  TEXT,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);

-- ----- Digests --------------------------------------------------------------

CREATE TABLE IF NOT EXISTS digests (
    id                TEXT PRIMARY KEY,
    day               TEXT NOT NULL UNIQUE,
    file_path         TEXT NOT NULL,
    body_excerpt      TEXT,
    items_summarised  INTEGER,
    created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ----- Operational ----------------------------------------------------------

CREATE TABLE IF NOT EXISTS cycles (
    id                INTEGER PRIMARY KEY,
    started_at        TEXT NOT NULL,
    ended_at          TEXT,
    items_in          INTEGER DEFAULT 0,
    items_classified  INTEGER DEFAULT 0,
    queue_opened      INTEGER DEFAULT 0,
    queue_resolved    INTEGER DEFAULT 0,
    drafts_created    INTEGER DEFAULT 0,
    drafts_blocked    INTEGER DEFAULT 0,
    decisions_opened  INTEGER DEFAULT 0,
    notes             TEXT
);

CREATE TABLE IF NOT EXISTS actions (
    id           INTEGER PRIMARY KEY,
    cycle_id     INTEGER REFERENCES cycles(id),
    phase        TEXT NOT NULL,
    -- collect | triage | brain | execute | reflect
    action       TEXT NOT NULL,
    target_kind  TEXT,
    target_id    TEXT,
    ok           INTEGER NOT NULL DEFAULT 1,
    detail       TEXT,
    at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_actions_cycle ON actions(cycle_id);
CREATE INDEX IF NOT EXISTS idx_actions_phase ON actions(phase);

CREATE TABLE IF NOT EXISTS decisions (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    target_kind     TEXT,
    target_id       TEXT,
    summary         TEXT,
    context         TEXT,
    options_json    TEXT,
    default_option  TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    -- pending | approved | rejected | edited | hold
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at     TEXT,
    resolution      TEXT
);

CREATE TABLE IF NOT EXISTS health (
    integration   TEXT PRIMARY KEY,
    last_ok_at    TEXT,
    fail_streak   INTEGER NOT NULL DEFAULT 0,
    circuit_open  INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT
);
