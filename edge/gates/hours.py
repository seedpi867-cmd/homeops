"""hours — surfaces certain queue kinds only in the morning brief.

Reads config.gates.hours.morning_brief_only — a list of queue_item.kind values
that should not surface as live items mid-day; they only appear in the
digest at digest_time. This is a soft gate; it returns 'warn' so the
prioritizer can choose to defer surfacing rather than block.
"""
from __future__ import annotations

from datetime import datetime

import config as cfg_mod
from edge.gates import Verdict

GATE_NAME = "hours"


def check(ctx: dict) -> Verdict:
    cfg = cfg_mod.get()
    hr = cfg["gates"]["hours"]
    morning_only = list(hr.get("morning_brief_only") or [])
    kind = ctx.get("kind")
    if kind in morning_only:
        digest_time = cfg.get("cycle", {}).get("digest_time", "06:00")
        return Verdict(
            gate=GATE_NAME, allow=True, severity="warn",
            reason=f"hours: '{kind}' surfaces in morning brief only "
                   f"(next digest {digest_time})",
            detail={"kind": kind, "digest_time": digest_time,
                    "now": datetime.now().strftime("%H:%M")})
    return Verdict(gate=GATE_NAME, allow=True, severity="ok")
