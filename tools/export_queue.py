"""tools/export_queue.py — write decisions/queue-YYYY-MM-DD.csv.

Sarah resolves decisions on the dashboard OR by editing this CSV.
The CSV is a thin view of the open decisions joined with their queue items.

Columns:
    decision_id, queue_id, kind, ask, default, urgency, draft_path, decision

`decision` is the column Sarah fills in. Empty → no resolution. One of:
    approve | reject | defer | override

A frozen daily snapshot is also written (queue-YYYY-MM-DD.csv) — the active
file is queue.csv (latest open).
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


def _decisions_dir() -> Path:
    return ROOT / cfg_mod.get()["paths"]["decisions"]


def _row_for(d: dict, q: dict | None) -> list[str]:
    return [
        d["id"],
        d.get("target_id") or "",
        d.get("kind") or "",
        (d.get("summary") or "")[:160],
        d.get("default_option") or "",
        str(q.get("urgency") if q else ""),
        d.get("file_path") or "",
        "",  # decision (Sarah fills in)
    ]


def run(cycle: int | None = None) -> dict:
    out = _decisions_dir()
    out.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    active = out / "queue.csv"
    snapshot = out / f"queue-{today}.csv"

    conn = connect()
    rows: list[list[str]] = []
    try:
        decs = conn.execute(
            "SELECT d.id, d.kind, d.target_kind, d.target_id, d.summary, "
            "d.default_option, d.status, dr.file_path "
            "FROM decisions d "
            "LEFT JOIN drafts dr ON dr.queue_item_id = d.target_id "
            "WHERE d.status='pending' ORDER BY d.created_at"
        ).fetchall()
        for d in decs:
            d = dict(d)
            q = None
            if d["target_id"]:
                qr = conn.execute(
                    "SELECT urgency FROM queue_items WHERE id=?",
                    (d["target_id"],)).fetchone()
                if qr:
                    q = dict(qr)
            rows.append(_row_for(d, q))
    finally:
        conn.close()

    header = ["decision_id", "queue_id", "kind", "ask", "default",
              "urgency", "draft_path", "decision"]

    for path in (active, snapshot):
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            for r in rows:
                w.writerow(r)

    log_action(cycle, "execute", "export_queue", None, None, True,
               f"rows={len(rows)} -> {active.name}")
    return {"rows": len(rows), "active": str(active.relative_to(ROOT))}


if __name__ == "__main__":
    print(run())
