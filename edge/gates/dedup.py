"""dedup — drops draft requests when a non-rejected draft already exists for
this queue item, OR when a draft with the same body excerpt was just produced.
"""
from __future__ import annotations
from datetime import datetime, timedelta

import config as cfg_mod
from edge.gates import Verdict
from edge.state.db import connect

GATE_NAME = "dedup"


def check(ctx: dict) -> Verdict:
    window = int(cfg_mod.get()["gates"]["dedup"]["queue_dedup_window_days"])
    queue_item_id = ctx.get("queue_item_id")
    body_excerpt = (ctx.get("body_excerpt") or "")[:120]
    conn = connect()
    try:
        if queue_item_id:
            n = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE queue_item_id=? "
                "AND status NOT IN ('rejected','superseded')",
                (queue_item_id,)).fetchone()[0]
            if n > 0:
                return Verdict(
                    gate=GATE_NAME, allow=False, severity="block",
                    reason=f"dedup: an active draft already exists for "
                           f"queue item {queue_item_id}")
        if body_excerpt:
            cutoff = (datetime.now() - timedelta(days=window)).strftime(
                "%Y-%m-%d %H:%M:%S")
            n2 = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE created_at >= ? "
                "AND body_excerpt = ?", (cutoff, body_excerpt)).fetchone()[0]
            if n2 > 0:
                return Verdict(
                    gate=GATE_NAME, allow=False, severity="block",
                    reason="dedup: identical body excerpt already drafted "
                           f"in the last {window}d")
    finally:
        conn.close()
    return Verdict(gate=GATE_NAME, allow=True, severity="ok")
