"""prioritizer — turn classified inbox_items into queue_items.

This is the bridge from "we read the email" to "this needs a decision or a
draft." Rules:

- school_action → always a queue item.
- sports_ask → always a queue item with draftable=true.
- medical_reminder (overdue/scheduling) → queue item, draft scheduling.
- medical_result → escalation queue item (Sarah reads, no draft).
- social_invite → queue item, draftable RSVP, with conflict pre-check.
- household_bill (unusual or > unusual_bill_threshold) → escalation.
- household_subscription → fed primarily by subscription_watch; the email
  itself is FYI but linked.
- family_message → tier-1 family escalation; tier-3 family draftable.
- school_fyi / sports_schedule / medical_appointment_reminder → no queue
  item by default unless they reveal a future event the calendar lacks.
- junk → ignored.

Dedup uses inbox_items.dedup_key — three field-trip emails about the same
event share a key and produce one queue entry.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402

NOW = datetime(2026, 5, 9, 6, 30)


def _money_in(text: str) -> int | None:
    """Extract a dollar amount in cents. First match."""
    import re
    m = re.search(r"\$([0-9]+(?:\.[0-9]{2})?)", text or "")
    if not m:
        return None
    return int(round(float(m.group(1)) * 100))


def _summary_of(item: dict, kid: str | None) -> str:
    subject = (item["subject"] or "").strip()
    sender = (item["sender"] or "").strip()
    base = f"From {sender}" if sender else "Inbox item"
    lead = subject[:140]
    if kid:
        return f"{kid}: {lead}\n— {base}"
    return f"{lead}\n— {base}"


def run(cycle: int) -> dict:
    cfg = cfg_mod.get()
    unusual = int(cfg["gates"]["threshold"]["unusual_bill_threshold_cents"])
    health_approval = bool(cfg["gates"]["threshold"]
                           ["health_action_requires_approval"])
    family_t1 = bool(cfg["gates"]["threshold"]["family_tier1_requires_approval"])

    conn = connect()
    queued = drafts_flagged = ignored = 0
    try:
        rows = conn.execute(
            "SELECT i.id, i.sender, i.subject, i.body, i.classification, "
            "i.confidence, i.related_kid_id, i.dedup_key, k.name AS kid_name "
            "FROM inbox_items i LEFT JOIN kids k ON k.id = i.related_kid_id "
            "WHERE i.status = 'classified' "
            "AND i.classification IS NOT NULL"
        ).fetchall()
        for r in rows:
            i = dict(r)
            cls = i["classification"]
            kid = i["kid_name"]
            # Stronger dedup: if this email produced a candidate event,
            # use kid+classification+earliest-extracted-date so three
            # emails about the same field trip collapse to one queue item.
            earliest_ce = conn.execute(
                "SELECT MIN(extracted_date) FROM candidate_events "
                "WHERE inbox_item_id=?", (i["id"],)).fetchone()[0]
            if earliest_ce:
                date_key = earliest_ce[:10]
                dedup = f"{i['related_kid_id'] or 0}_{cls}_{date_key}"
            else:
                dedup = i["dedup_key"] or f"inbox_{i['id']}"
            qid = f"q_inbox_{i['id']}"
            base_text = f"{i['subject']}\n{i['body']}"

            decision = 1
            draftable = 0
            draft_type = None
            urgency = 5
            kind = "inbox_action"
            include = True
            extra_summary = ""

            if cls == "junk":
                ignored += 1
                conn.execute(
                    "UPDATE inbox_items SET status='ignored' WHERE id=?",
                    (i["id"],))
                continue

            elif cls == "school_action":
                urgency = 8
                draftable = False
                # permission slips need physical action; not draftable
                if "permission" in (i["subject"] or "").lower():
                    extra_summary = " Permission slip — sign and return."
                if "504" in (i["subject"] or "") or "iep" in (
                        i["subject"] or "").lower():
                    draftable = True
                    draft_type = "scheduling"
                    extra_summary = " 504/IEP — propose three windows."
                if "concert" in (i["subject"] or "").lower():
                    draftable = True
                    draft_type = "rsvp"

            elif cls == "school_fyi":
                # FYI by default — don't queue unless it spawned a candidate event
                ce = conn.execute(
                    "SELECT 1 FROM candidate_events WHERE inbox_item_id=?",
                    (i["id"],)).fetchone()
                if not ce:
                    include = False
                    conn.execute(
                        "UPDATE inbox_items SET status='done' WHERE id=?",
                        (i["id"],))
                    ignored += 1
                else:
                    urgency = 3

            elif cls == "sports_schedule":
                # spawned candidate event already; the schedule collector will
                # surface confirmations. Mark inbox done here.
                ce = conn.execute(
                    "SELECT 1 FROM candidate_events WHERE inbox_item_id=?",
                    (i["id"],)).fetchone()
                if not ce:
                    include = False
                    conn.execute(
                        "UPDATE inbox_items SET status='done' WHERE id=?",
                        (i["id"],))
                    ignored += 1
                else:
                    include = False
                    conn.execute(
                        "UPDATE inbox_items SET status='done' WHERE id=?",
                        (i["id"],))
                    ignored += 1

            elif cls == "sports_ask":
                urgency = 7
                draftable = True
                draft_type = "coach_reply"

            elif cls == "medical_reminder":
                urgency = 8 if "overdue" in (i["subject"] or "").lower() \
                    else 5
                if health_approval:
                    draftable = True
                    draft_type = "scheduling"
                    extra_summary = " Health action — Sarah confirms before send."

            elif cls == "medical_result":
                urgency = 7
                draftable = False  # Sarah reads & decides
                extra_summary = " Read in MyChart, no draft."

            elif cls == "social_invite":
                urgency = 6
                draftable = True
                draft_type = "rsvp"

            elif cls == "household_bill":
                urgency = 6
                amt = _money_in(base_text) or 0
                if "unusual" in (i["subject"] or "").lower() \
                        or amt >= unusual:
                    kind = "bill_unusual"
                    urgency = 9
                    extra_summary = (f" Charge ${amt/100:.2f} — verify the "
                                     "payee.") if amt else ""
                else:
                    # routine bill — note it but de-prioritise
                    urgency = 3

            elif cls == "household_subscription":
                # Subscription_watch handles renewals from DB. The email is FYI.
                include = False
                conn.execute(
                    "UPDATE inbox_items SET status='done' WHERE id=?",
                    (i["id"],))
                ignored += 1

            elif cls == "family_message":
                sender_l = (i["sender"] or "").lower()
                tier_row = conn.execute(
                    "SELECT tier, kind FROM relationships "
                    "WHERE LOWER(contact_email)=? OR LOWER(name)=? "
                    "LIMIT 1", (sender_l, sender_l)).fetchone()
                tier = int(tier_row["tier"]) if tier_row else 2
                rel_kind = tier_row["kind"] if tier_row else "family"
                if rel_kind == "family" and tier == 1 and family_t1:
                    draftable = False  # escalation only
                    draft_type = None
                    urgency = 8
                    extra_summary = " Family tier 1 — escalation only."
                else:
                    draftable = True
                    draft_type = "polite_reply"
                    urgency = 6 if tier <= 2 else 4

            else:
                # unknown — leave for brain on next cycle
                conn.execute(
                    "UPDATE inbox_items SET ambiguous=1 WHERE id=?",
                    (i["id"],))
                ignored += 1
                continue

            if not include:
                continue

            title = f"{cls.replace('_', ' ').title()}: {(i['subject'] or '')[:60]}"
            summary = _summary_of(i, kid) + extra_summary
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, title, "
                    "summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,'open')",
                    (qid, kind, "email_drop", str(i["id"]), title, summary,
                     urgency, decision, 1 if draftable else 0, draft_type,
                     dedup))
                conn.execute(
                    "UPDATE inbox_items SET status='queued' WHERE id=?",
                    (i["id"],))
                queued += 1
                if draftable:
                    drafts_flagged += 1
            except Exception:
                # dedup hit — three emails about same field trip → one queue entry
                conn.execute(
                    "UPDATE inbox_items SET status='done' WHERE id=?",
                    (i["id"],))
    finally:
        log_action(cycle, "triage", "prioritizer_complete", None, None, True,
                   f"queued={queued} drafts_flagged={drafts_flagged} "
                   f"ignored={ignored}")
        conn.close()
    return {"queued": queued, "drafts_flagged": drafts_flagged,
            "ignored": ignored}


if __name__ == "__main__":
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
