"""threshold — escalation gate.

Blocks (escalates) any action that:
- carries a commitment > review_threshold_cents
- is a health action when health_action_requires_approval=true
- is a draft to a family tier-1 contact when family_tier1_requires_approval

This gate doesn't reject the work; it forces the path to escalation rather
than auto-draft. The orchestrator interprets a 'block' from threshold as
"open a decision row, do not produce a tap-send draft."
"""
from __future__ import annotations

import config as cfg_mod
from edge.gates import Verdict

GATE_NAME = "threshold"


def check(ctx: dict) -> Verdict:
    cfg = cfg_mod.get()["gates"]["threshold"]
    amount_cents = int(ctx.get("amount_cents") or 0)
    is_health = bool(ctx.get("is_health_action"))
    is_family_t1 = bool(ctx.get("is_family_tier1"))

    if amount_cents and amount_cents >= int(cfg["review_threshold_cents"]):
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason=f"threshold: ${amount_cents/100:.2f} >= "
                   f"${int(cfg['review_threshold_cents'])/100:.2f} review "
                   "threshold — escalation only",
            detail={"amount_cents": amount_cents})

    if is_health and bool(cfg["health_action_requires_approval"]):
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason="threshold: medical action requires Sarah's approval — "
                   "escalation, not auto-draft",
            detail={"reason": "health"})

    if is_family_t1 and bool(cfg["family_tier1_requires_approval"]):
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason="threshold: family tier 1 message requires Sarah's reply "
                   "— escalation, no draft",
            detail={"reason": "family_tier1"})

    return Verdict(gate=GATE_NAME, allow=True, severity="ok")
