"""Idempotent seed of Sarah's household state.

Runs at every cycle start. If kids/providers/etc tables are populated, no-op.
This is the agent's view of truth at first run — Sarah's family, providers,
existing calendar, subscriptions, cadences, relationships.

The dates here are deliberately set so the agent has *real* signal to react to
when it runs: cadences overdue, subscriptions in their review window, a stale
relationship, a few baseline calendar events to detect conflicts against.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from edge.state.db import connect  # noqa: E402

# Reference "now" for seed math: the cycle prompt's date.
SEED_TODAY = datetime(2026, 5, 9)


def d(days_ago: int) -> str:
    return (SEED_TODAY - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def fwd(days_from_now: int) -> str:
    return (SEED_TODAY + timedelta(days=days_from_now)).strftime("%Y-%m-%d")


def fwd_t(days_from_now: int, hhmm: str) -> str:
    return (SEED_TODAY + timedelta(days=days_from_now)).strftime(
        "%Y-%m-%d") + " " + hhmm + ":00"


def seed() -> dict:
    conn = connect()
    out = {"kids": 0, "providers": 0, "events": 0, "cadences": 0,
           "subscriptions": 0, "relationships": 0}
    try:
        # ---------- kids ----------
        existing = conn.execute("SELECT COUNT(*) FROM kids").fetchone()[0]
        if existing == 0:
            out["kids"] = _seed_kids(conn)
        # ---------- providers ----------
        if conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0] == 0:
            out["providers"] = _seed_providers(conn)
        # ---------- calendar ----------
        if conn.execute("SELECT COUNT(*) FROM calendar_events").fetchone()[0] == 0:
            out["events"] = _seed_calendar(conn)
        # ---------- cadences ----------
        if conn.execute("SELECT COUNT(*) FROM cadences").fetchone()[0] == 0:
            out["cadences"] = _seed_cadences(conn)
        # ---------- subscriptions ----------
        if conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 0:
            out["subscriptions"] = _seed_subscriptions(conn)
        # ---------- relationships ----------
        if conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0] == 0:
            out["relationships"] = _seed_relationships(conn)
    finally:
        conn.close()
    return out


def _seed_kids(conn) -> int:
    rows = [
        ("Owen", 12, "Oakridge Middle", 7,
         "Band, soccer, math tutor. Allergist watch (peanut)."),
        ("Maya", 9, "Bridgeport Elementary", 4,
         "Swim team, piano. 504 plan for ADHD; annual review March."),
    ]
    conn.executemany(
        "INSERT INTO kids(name, age, school, grade, notes_md) VALUES(?,?,?,?,?)",
        rows)
    return len(rows)


def _seed_providers(conn) -> int:
    rows = [
        ("Dr. Patel — Bridgeport Pediatrics", "pediatrician", "503-555-0181",
         "https://mychart.bridgeportpeds.example", "Both kids."),
        ("Riverbend Family Dental", "dentist", "503-555-0244",
         "https://patient.riverbenddental.example", "Both kids — 6mo cadence."),
        ("Lakewood Orthodontics", "orthodontist", "503-555-0312",
         "https://patient.lakewood-ortho.example",
         "Owen — active braces. Maya — first consult done."),
        ("Cascade Allergy & Asthma", "allergist", "503-555-0467",
         "https://mychart.cascadeallergy.example",
         "Owen — peanut allergy. Annual SLIT review."),
        ("Rose City Pediatric Eye", "optho", "503-555-0509",
         "https://portal.rosecityeye.example",
         "Maya — convergence insufficiency follow-up."),
        ("Mr. Daniels", "coach", None, None,
         "Owen's soccer coach — group emails."),
        ("Coach Rivera", "coach", None, None,
         "Maya's swim coach — TeamSnap-style."),
        ("Mrs. Bauer", "tutor", "503-555-0723", None,
         "Owen's math tutor — Tuesdays."),
        ("Ms. Chen", "tutor", None, None,
         "Maya's piano teacher — Thursdays."),
        ("Oakridge Middle Office", "school", "503-555-0102",
         "https://oakridgeparent.example", "Permission slips, fees."),
        ("Bridgeport Elementary Office", "school", "503-555-0203",
         "https://bridgeportparent.example", "504 coordination."),
    ]
    conn.executemany(
        "INSERT INTO providers(name, kind, phone, portal_url, notes_md) "
        "VALUES(?,?,?,?,?)", rows)
    return len(rows)


def _seed_calendar(conn) -> int:
    owen = conn.execute("SELECT id FROM kids WHERE name='Owen'").fetchone()[0]
    maya = conn.execute("SELECT id FROM kids WHERE name='Maya'").fetchone()[0]
    rows = [
        # weekly recurring-ish — represent as next occurrence only
        (owen, "sports", "Soccer practice — Owen",
         fwd_t(2, "16:00"), fwd_t(2, "17:30"), "Westmoreland Park", "manual",
         None, "confirmed", None),
        (owen, "sports", "Soccer practice — Owen",
         fwd_t(5, "16:00"), fwd_t(5, "17:30"), "Westmoreland Park", "manual",
         None, "confirmed", None),
        (maya, "sports", "Swim practice — Maya",
         fwd_t(3, "17:00"), fwd_t(3, "18:00"), "Buckman Pool", "manual",
         None, "confirmed", None),
        (maya, "sports", "Piano lesson — Maya",
         fwd_t(2, "16:00"), fwd_t(2, "16:45"), "Ms. Chen's studio", "manual",
         None, "confirmed", None),
        (owen, "school", "Math tutor — Owen",
         fwd_t(1, "16:30"), fwd_t(1, "17:30"), "Mrs. Bauer's", "manual",
         None, "confirmed", None),
        # baseline schoolwide
        (None, "family", "Sunday lunch with Linh",
         fwd_t(6, "12:00"), fwd_t(6, "14:00"), "Linh's place", "manual",
         None, "confirmed", "Sarah's mom expects this."),
    ]
    conn.executemany(
        "INSERT INTO calendar_events(kid_id, kind, title, starts_at, ends_at, "
        "location, source, source_ref, status, notes_md) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def _seed_cadences(conn) -> int:
    owen = conn.execute("SELECT id FROM kids WHERE name='Owen'").fetchone()[0]
    maya = conn.execute("SELECT id FROM kids WHERE name='Maya'").fetchone()[0]
    P = lambda kind: conn.execute(  # noqa: E731
        "SELECT id FROM providers WHERE kind=? LIMIT 1", (kind,)
    ).fetchone()[0]
    ped = P("pediatrician")
    den = P("dentist")
    ort = P("orthodontist")
    alg = P("allergist")
    opt = P("optho")

    # last_visit_at chosen so cadences sit in interesting states:
    # Owen pediatrician: 14 months ago — overdue
    # Owen dentist: 5 months ago — due_soon
    # Owen orthodontist: 7 weeks ago — ok
    # Owen allergist: 13 months ago — overdue
    # Maya pediatrician: 11 months ago — due_soon
    # Maya dentist: 5 months ago — due_soon
    # Maya optho: 7 months ago — overdue (6mo target)
    rows = [
        (owen, ped, 365, d(425), None, "overdue",
         "Annual due. Sarah's been meaning to call."),
        (owen, den, 180, d(150), None, "due_soon", None),
        (owen, ort, 56, d(49), None, "ok", "Active braces."),
        (owen, alg, 365, d(395), None, "overdue", "SLIT renewal due."),
        (maya, ped, 365, d(335), None, "due_soon", None),
        (maya, den, 180, d(150), None, "due_soon", None),
        (maya, opt, 180, d(210), None, "overdue", None),
    ]
    conn.executemany(
        "INSERT INTO cadences(kid_id, provider_id, target_interval_days, "
        "last_visit_at, next_due_at, status, notes_md) VALUES(?,?,?,?,?,?,?)",
        rows)
    return len(rows)


def _seed_subscriptions(conn) -> int:
    # next_charge_at staged so several land in review_window (14 days)
    rows = [
        # In review window:
        ("Netflix", 2299, "monthly", fwd(11), "streaming", "active",
         "Active. Family plan."),
        ("HelloFresh", 12800, "monthly", fwd(8), "meal_kit", "active",
         "Sarah meant to cancel in February."),
        ("Disney+ bundle", 1499, "monthly", fwd(13), "streaming", "active",
         None),
        # Outside window but coming:
        ("Adobe Photography Plan", 1999, "monthly", fwd(22), "software",
         "active", "Matt uses for photo edits."),
        ("Nintendo Switch Online Family", 7999, "annual", fwd(40),
         "kids_app", "active", None),
        ("Costco membership", 6500, "annual", fwd(31), "other", "active",
         None),
        # Far out:
        ("Spotify Family", 1699, "monthly", fwd(28), "streaming", "active",
         None),
        ("Peloton App", 1299, "monthly", fwd(19), "gym", "active", None),
        # Just renewed (out of window):
        ("Audible", 1495, "monthly", fwd(54), "streaming", "active",
         "Sarah uses on commute."),
        ("Owen's Khan Academy Kids+", 799, "monthly", fwd(60),
         "kids_app", "active", None),
    ]
    conn.executemany(
        "INSERT INTO subscriptions(name, amount_cents, cadence, "
        "next_charge_at, category, status, notes_md) VALUES(?,?,?,?,?,?,?)",
        rows)
    return len(rows)


def _seed_relationships(conn) -> int:
    rows = [
        ("Linh", "family", 1, d(2), 2, None,
         "Sarah's mom. Calls 3x/week. Tier 1 — must reply."),
        ("Matt", "family", 1, d(0), 0, None, "Partner."),
        ("Joanna", "family", 2, d(9), 9, None, "Sarah's sister."),
        ("Coach Daniels", "coach", 2, d(11), 11,
         "daniels.soccer@example",
         "Owen's soccer coach. Sent equipment ask 11 days ago — no reply."),
        ("Coach Rivera", "coach", 2, d(4), 4, "rivera@buckmanswim.example",
         "Maya's swim coach."),
        ("Mara's mom (Jen)", "parent_of_friend", 2, d(31), 31,
         "jen.k@example", "Mara is Maya's friend. Birthday this Saturday."),
        ("Tyler's dad (Chris)", "parent_of_friend", 3, d(48), 48,
         "chris.t@example", "Tyler is Owen's soccer teammate."),
        ("Priya", "friend", 3, d(56), 56, "priya.r@example",
         "College friend. Sarah keeps meaning to write back."),
        ("Mrs. Bauer", "tutor", 2, d(7), 7, "bauer.tutor@example",
         "Owen's math tutor."),
        ("Ms. Chen", "tutor", 2, d(8), 8, "chen.piano@example",
         "Maya's piano teacher."),
    ]
    conn.executemany(
        "INSERT INTO relationships(name, kind, tier, last_contact_at, "
        "staleness_days, contact_email, notes_md) VALUES(?,?,?,?,?,?,?)", rows)
    return len(rows)


if __name__ == "__main__":
    from edge.state.db import init_db
    init_db()
    print(seed())
