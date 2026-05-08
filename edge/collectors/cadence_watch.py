"""cadence_watch — health-cadence overdue / due-soon watcher.

For every (kid, provider) cadence row, computes:
- next_due_at = last_visit_at + target_interval_days
- status: ok | due_soon | overdue | scheduled
- emits a queue entry when overdue (or due_soon within remind_lead_days)

Every cadence emits at most one open queue entry. The dedup key is
(cadence_id, next_due_at) — when a visit happens and last_visit_at moves,
next_due_at moves with it and a new entry can issue.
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
    lead = cfg["cadences"]["remind_lead_days"]
    grace = int(cfg["cadences"]["overdue_grace_days"])
    today = _today().date()

    conn = connect()
    emitted = updated = 0
    try:
        rows = conn.execute(
            "SELECT c.id, c.kid_id, c.provider_id, c.target_interval_days, "
            "c.last_visit_at, c.status, k.name AS kid_name, "
            "p.name AS prov_name, p.kind AS prov_kind "
            "FROM cadences c "
            "JOIN kids k ON k.id = c.kid_id "
            "JOIN providers p ON p.id = c.provider_id"
        ).fetchall()
        for r in rows:
            last = _parse_d(r["last_visit_at"])
            if last is None:
                continue
            target = int(r["target_interval_days"])
            next_due = (last + timedelta(days=target)).date()
            days_to_due = (next_due - today).days
            kind_lead = int(lead.get(r["prov_kind"], 30))

            if r["status"] == "scheduled":
                # Don't re-emit while a visit is on the books
                continue

            if days_to_due <= -grace:
                new_status = "overdue"
            elif days_to_due <= 0:
                new_status = "overdue"
            elif days_to_due <= kind_lead:
                new_status = "due_soon"
            else:
                new_status = "ok"

            conn.execute(
                "UPDATE cadences SET next_due_at=?, status=? WHERE id=?",
                (next_due.strftime("%Y-%m-%d"), new_status, r["id"]))
            updated += 1

            if new_status not in ("overdue", "due_soon"):
                continue

            dedup = f"cad_{r['id']}_{next_due.strftime('%Y%m%d')}"
            qid = f"q_cadence_{r['id']}_{next_due.strftime('%Y%m%d')}"
            urgency = 9 if new_status == "overdue" else 6
            ago_or_in = (
                f"{abs(days_to_due)}d ago" if days_to_due < 0
                else f"in {days_to_due}d"
            )
            title = f"{r['kid_name']}: {r['prov_kind']} {new_status}"
            summary = (
                f"{r['kid_name']}'s {r['prov_kind']} ({r['prov_name']}) "
                f"last visit {r['last_visit_at']}, next due "
                f"{next_due.strftime('%Y-%m-%d')} ({ago_or_in}). "
                f"Schedule? Sarah confirms."
            )
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, "
                    "title, summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,1,1,?,?,'open')",
                    (qid, "cadence_overdue", "cadence_watch",
                     str(r["id"]), title, summary, urgency,
                     "scheduling", dedup))
                emitted += 1
            except Exception:
                # already emitted for this due date
                pass
    finally:
        log_action(cycle, "collect", "cadence_watch_complete", None, None,
                   True, f"emitted={emitted} updates={updated}")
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
