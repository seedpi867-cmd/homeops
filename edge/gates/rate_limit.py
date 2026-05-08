"""rate_limit — caps drafts per day and follow-ups per recipient.

Reads config.gates.rate_limit:
  rsvp_drafts_per_day:               max RSVP drafts created in 24h
  follow_up_per_recipient_per_days:  drop new draft to same recipient
                                     within window

Pre-draft check. Reads drafts table.
"""
from __future__ import annotations
from datetime import datetime, timedelta

import config as cfg_mod
from edge.gates import Verdict
from edge.state.db import connect

GATE_NAME = "rate_limit"


def check(ctx: dict) -> Verdict:
    cfg = cfg_mod.get()["gates"]["rate_limit"]
    rsvp_per_day = int(cfg["rsvp_drafts_per_day"])
    follow_window = int(cfg["follow_up_per_recipient_per_days"])

    draft_type = ctx.get("draft_type")
    target_id = ctx.get("target_id")
    target_email = (ctx.get("target_email") or "").lower()

    conn = connect()
    try:
        if draft_type == "rsvp":
            cutoff = (datetime.now() - timedelta(days=1)).strftime(
                "%Y-%m-%d %H:%M:%S")
            n = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE type='rsvp' "
                "AND created_at >= ? AND status != 'rejected'",
                (cutoff,)).fetchone()[0]
            if n >= rsvp_per_day:
                return Verdict(
                    gate=GATE_NAME, allow=False, severity="block",
                    reason=f"rate_limit: already created {n} RSVP drafts "
                           f"in the last 24h (cap {rsvp_per_day})",
                    detail={"count": n, "cap": rsvp_per_day})
        if target_email:
            cutoff = (datetime.now() - timedelta(days=follow_window)).strftime(
                "%Y-%m-%d %H:%M:%S")
            n2 = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE created_at >= ? "
                "AND status != 'rejected' AND body_excerpt LIKE ?",
                (cutoff, f"%{target_email}%")).fetchone()[0]
            if n2 >= 1:
                return Verdict(
                    gate=GATE_NAME, allow=False, severity="block",
                    reason=f"rate_limit: already drafted to {target_email} "
                           f"within {follow_window}d window",
                    detail={"count": n2, "window_days": follow_window})
    finally:
        conn.close()
    return Verdict(gate=GATE_NAME, allow=True, severity="ok")
