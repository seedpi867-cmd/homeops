"""tools/advance_state.py — apply Sarah's resolutions to state.

Two input paths:
1. decisions/queue.csv — Sarah filled in `decision` column outside the
   dashboard. We read the rows where `decision` is non-empty.
2. dashboard POSTs — the dashboard server can call apply_one(decision_id, val)
   directly.

For each resolved decision we:
- write the resolution into the decisions table
- close the matching queue_items row
- side-effect the relevant pipeline (cadence, subscription, event, draft)
- write a row into decisions/resolved.csv (append) so there's an audit trail

Pipelines:

    subscription_review  approve  → leave subscription active, mark reviewed
                          reject  → mark subscription cancelled
                          defer   → leave open (no-op)
                          override→ leave open

    cadence_overdue      approve  → cadence.status = 'scheduled'
                          reject  → cadence.notes_md += "(skipped)"
                          defer   → no-op

    event_confirm        approve  → calendar_events.status = 'confirmed'
                          reject  → calendar_events.status = 'cancelled'
                          defer   → leave proposed

    event_conflict       approve  → no-op (Sarah used override to pick)
                          reject  → no-op

    bill_unusual         approve  → close (Sarah verified it)
                          reject  → close (Sarah disputed it)

    relationship_stale   approve  → bump last_contact_at to today (sent)
                          reject  → leave (Sarah declined to reply)

    inbox_action         approve  → mark inbox_item status='done'
                          reject  → mark inbox_item status='ignored'

    escalation           approve  → close
                          reject  → close
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402

VALID = {"approve", "reject", "defer", "override"}


def _decisions_dir() -> Path:
    return ROOT / cfg_mod.get()["paths"]["decisions"]


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh)]


def _append_resolved(rows: list[dict]) -> None:
    if not rows:
        return
    out = _decisions_dir() / "resolved.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["decision_id", "queue_id", "kind", "decision",
                        "resolved_at"])
        for r in rows:
            w.writerow([r["decision_id"], r.get("queue_id", ""),
                        r.get("kind", ""), r["decision"],
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S")])


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def apply_one(decision_id: str, decision_value: str,
              cycle: int | None = None) -> dict:
    """Apply one resolution. Returns {ok, msg, kind}."""
    val = (decision_value or "").strip().lower()
    if val not in VALID:
        return {"ok": False, "msg": f"invalid decision '{decision_value}'"}

    conn = connect()
    try:
        d = conn.execute(
            "SELECT id, kind, target_id, status FROM decisions WHERE id=?",
            (decision_id,)).fetchone()
        if not d:
            return {"ok": False, "msg": f"unknown decision {decision_id}"}
        if d["status"] != "pending":
            return {"ok": True, "msg": f"already {d['status']}",
                    "kind": d["kind"]}
        kind = d["kind"]
        qid = d["target_id"]

        # 1) Side-effect by kind
        if kind == "subscription_review" and qid:
            sub_id = conn.execute(
                "SELECT ref_id FROM queue_items WHERE id=?",
                (qid,)).fetchone()
            if sub_id and sub_id["ref_id"]:
                if val == "reject":
                    conn.execute(
                        "UPDATE subscriptions SET status='cancelled', "
                        "last_reviewed_at=? WHERE id=?",
                        (_today(), sub_id["ref_id"]))
                elif val == "approve":
                    conn.execute(
                        "UPDATE subscriptions SET status='active', "
                        "last_reviewed_at=? WHERE id=?",
                        (_today(), sub_id["ref_id"]))

        elif kind == "cadence_overdue" and qid:
            cad_id = conn.execute(
                "SELECT ref_id FROM queue_items WHERE id=?",
                (qid,)).fetchone()
            if cad_id and cad_id["ref_id"]:
                if val == "approve":
                    conn.execute(
                        "UPDATE cadences SET status='scheduled' WHERE id=?",
                        (cad_id["ref_id"],))

        elif kind == "event_confirm" and qid:
            ev = conn.execute(
                "SELECT ref_id FROM queue_items WHERE id=?",
                (qid,)).fetchone()
            if ev and ev["ref_id"]:
                if val == "approve":
                    conn.execute(
                        "UPDATE calendar_events SET status='confirmed' "
                        "WHERE id=?", (ev["ref_id"],))
                elif val == "reject":
                    conn.execute(
                        "UPDATE calendar_events SET status='cancelled' "
                        "WHERE id=?", (ev["ref_id"],))

        elif kind == "relationship_stale" and qid:
            rel = conn.execute(
                "SELECT ref_id FROM queue_items WHERE id=?",
                (qid,)).fetchone()
            if rel and rel["ref_id"] and val == "approve":
                conn.execute(
                    "UPDATE relationships SET last_contact_at=?, "
                    "staleness_days=0 WHERE id=?",
                    (_today(), rel["ref_id"]))

        elif kind == "inbox_action" and qid:
            ib = conn.execute(
                "SELECT ref_id FROM queue_items WHERE id=?",
                (qid,)).fetchone()
            if ib and ib["ref_id"]:
                new_status = "done" if val == "approve" else "ignored"
                conn.execute(
                    "UPDATE inbox_items SET status=? WHERE id=?",
                    (new_status, ib["ref_id"]))

        # 2) Mark decision resolved
        conn.execute(
            "UPDATE decisions SET status=?, resolved_at=?, resolution=? "
            "WHERE id=?",
            ("approved" if val == "approve" else
             ("rejected" if val == "reject" else
              ("hold" if val == "defer" else "edited")),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             val, decision_id))

        # 3) Resolve the queue item if not deferred
        if qid and val != "defer":
            conn.execute(
                "UPDATE queue_items SET status='resolved', decision=?, "
                "decided_at=? WHERE id=?",
                (val, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), qid))

        log_action(cycle, "execute", f"resolved_{kind}",
                   "decision", decision_id, True, f"value={val}")
        return {"ok": True, "msg": f"applied {val}", "kind": kind}
    finally:
        conn.close()


def run(cycle: int | None = None) -> dict:
    """Read queue.csv, apply each non-empty `decision` row."""
    path = _decisions_dir() / "queue.csv"
    rows = _read_csv(path)
    applied: list[dict] = []
    skipped = 0
    errors: list[str] = []
    for r in rows:
        d = (r.get("decision") or "").strip().lower()
        if not d:
            skipped += 1
            continue
        decision_id = r.get("decision_id") or ""
        if not decision_id:
            errors.append("row missing decision_id")
            continue
        res = apply_one(decision_id, d, cycle=cycle)
        if not res["ok"]:
            errors.append(f"{decision_id}: {res['msg']}")
            continue
        applied.append({
            "decision_id": decision_id,
            "queue_id": r.get("queue_id", ""),
            "kind": r.get("kind", res.get("kind", "")),
            "decision": d,
        })
    if applied:
        _append_resolved(applied)
    log_action(cycle, "execute", "advance_state_complete", None, None, True,
               f"applied={len(applied)} skipped={skipped} "
               f"errors={len(errors)}")
    return {"applied": len(applied), "skipped": skipped,
            "errors": errors[:10]}


if __name__ == "__main__":
    print(run())
