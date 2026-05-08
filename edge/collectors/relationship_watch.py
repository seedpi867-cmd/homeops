"""relationship_watch — tracks relationship staleness past per-tier thresholds.

For every relationship, compares (today - last_contact_at) to the tier's
staleness threshold from config. Stale relationships emit a queue entry once
per staleness window, with the dedup key carrying the bucket so the same
relationship doesn't re-emit until either Sarah responds (advancing
last_contact_at) or the next bucket boundary.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402


def _today() -> datetime:
    return datetime.now()


def _parse_d(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d")
    except ValueError:
        return None


def run(cycle: int) -> dict:
    cfg = cfg_mod.get()
    tier_days = cfg["relationships"]["staleness_days_by_tier"]
    family_t1_approval = bool(cfg["gates"]["threshold"]
                              ["family_tier1_requires_approval"])
    today = _today().date()

    conn = connect()
    emitted = updated = 0
    try:
        rows = conn.execute(
            "SELECT id, name, kind, tier, last_contact_at, contact_email, "
            "notes_md FROM relationships"
        ).fetchall()
        for r in rows:
            last = _parse_d(r["last_contact_at"])
            if last is None:
                continue
            staleness = (today - last.date()).days
            tier = int(r["tier"])
            threshold = int(tier_days.get(tier, tier_days.get(str(tier), 30)))
            conn.execute(
                "UPDATE relationships SET staleness_days=? WHERE id=?",
                (staleness, r["id"]))
            updated += 1
            if staleness < threshold:
                continue
            # bucket the dedup key by 7-day windows so we get at most one
            # queue entry per week per stale relationship
            bucket = staleness // 7
            dedup = f"rel_{r['id']}_bucket{bucket}"
            qid = f"q_rel_{r['id']}_b{bucket}"

            # Family tier 1 → not auto-draftable, escalate only.
            is_family_t1 = (r["kind"] == "family" and tier == 1
                            and family_t1_approval)
            draftable = 0 if is_family_t1 else 1
            draft_type = None if is_family_t1 else "polite_reply"
            urgency = 8 if tier == 1 else (5 if tier == 2 else 3)

            kind_h = r["kind"].replace("_", " ")
            title = f"{r['name']}: {staleness}d since last contact"
            summary = (
                f"You haven't replied to {r['name']} ({kind_h}, tier {tier}) "
                f"in {staleness} days — past your {threshold}d threshold."
            )
            if is_family_t1:
                summary += " Family tier 1 — escalation only, no auto-draft."
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, "
                    "title, summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,1,?,?,?,'open')",
                    (qid, "relationship_stale", "relationship_watch",
                     str(r["id"]), title, summary, urgency,
                     draftable, draft_type, dedup))
                emitted += 1
            except Exception:
                pass
    finally:
        log_action(cycle, "collect", "relationship_watch_complete",
                   None, None, True,
                   f"emitted={emitted} updates={updated}")
        conn.close()
    return {"emitted": emitted, "status_updates": updated}


if __name__ == "__main__":
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
