"""Health escalator — when a circuit trips, drop a queue entry so Sarah sees it.

Idempotent: dedup_key = `health_<integration>_<YYYYMMDD>` so the same
integration trip surfaces at most once per day.
"""
from __future__ import annotations
from datetime import datetime

from edge.health.circuit import status
from edge.state.db import connect


def emit_for_open_circuits() -> int:
    today = datetime.now().strftime("%Y%m%d")
    conn = connect()
    n = 0
    try:
        for h in status():
            if not h["circuit_open"]:
                continue
            integ = h["integration"]
            dedup = f"health_{integ}_{today}"
            qid = dedup
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, "
                    "title, summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,1,0,NULL,?,'open')",
                    (qid, "escalation", "health", integ,
                     f"Health: {integ} circuit open",
                     f"{integ} has failed {h['fail_streak']} times. "
                     f"Last error: {h['last_error']}",
                     9, dedup))
                n += 1
            except Exception:
                pass
    finally:
        conn.close()
    return n
