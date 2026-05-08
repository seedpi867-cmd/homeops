"""Hard rule: the agent NEVER transmits. Drafts only."""
from __future__ import annotations

from edge.gates import Verdict

GATE_NAME = "autoreply_block"


def check(ctx: dict) -> Verdict:
    if ctx.get("phase") == "transmit":
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason="autoreply_block: the agent never transmits. "
                   "Drafts are written to disk for Sarah to review and send.",
            detail={"action": ctx.get("action")})
    return Verdict(gate=GATE_NAME, allow=True, severity="ok")
