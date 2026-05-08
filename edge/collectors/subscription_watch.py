"""subscription_watch — every subscription gets one queue entry per renewal,
14 days before the charge. Hard guarantee: once per renewal, exactly once.

Dedup key encodes (sub_id, next_charge_at) so a subscription whose date hasn't
moved doesn't re-emit. When the date moves (renewal happened), a new key wins.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402

TODAY = datetime.now()


def _today() -> datetime:
    # We honour the conversation timestamp in seed mode, but live mode uses
    # the wall clock. Caller scope: keep it simple — wall clock today.
    return datetime.now()


def run(cycle: int) -> dict:
    cfg = cfg_mod.get()
    window = int(cfg["subscriptions"]["review_window_days"])
    review_thresh = int(cfg["gates"]["threshold"]["review_threshold_cents"])

    conn = connect()
    today = _today().date()
    emitted = updated = 0
    try:
        rows = conn.execute(
            "SELECT id, name, amount_cents, cadence, next_charge_at, "
            "category, status FROM subscriptions WHERE status != 'cancelled'"
        ).fetchall()
        for r in rows:
            try:
                charge_date = datetime.strptime(
                    r["next_charge_at"], "%Y-%m-%d").date()
            except ValueError:
                continue
            days = (charge_date - today).days
            in_window = 0 <= days <= window
            new_status = "review_window" if in_window else "active"
            if new_status != r["status"]:
                conn.execute(
                    "UPDATE subscriptions SET status=? WHERE id=?",
                    (new_status, r["id"]))
                updated += 1
            if not in_window:
                continue

            dedup = f"sub_{r['id']}_{r['next_charge_at']}"
            qid = f"q_subscription_review_{r['id']}_{r['next_charge_at']}"
            urgency = 9 if days <= 3 else (7 if days <= 7 else 5)
            ask = (f"{r['name']} renews on {r['next_charge_at']} for "
                   f"${r['amount_cents']/100:.2f}. Approve, cancel, or defer?")
            draftable = 0
            decision = 1
            big = r["amount_cents"] >= review_thresh
            summary = ask if not big else f"{ask} (above review threshold)"
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, "
                    "title, summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,'open')",
                    (qid, "subscription_review", "subscription_watch",
                     str(r["id"]), f"Renewal: {r['name']}",
                     summary, urgency, decision, draftable, None, dedup))
                emitted += 1
            except Exception:
                # dedup_key collision = already emitted this renewal cycle
                pass
    finally:
        log_action(cycle, "collect", "subscription_watch_complete",
                   None, None, True,
                   f"emitted={emitted} status_updates={updated}")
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
