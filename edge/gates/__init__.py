"""homeops gates — every outbound action passes through this stack.

Two phases:
  pre_draft   — invoked before brain produces a draft for an item
  post_draft  — invoked after brain produces a draft

Each gate exports `check(ctx) -> Verdict`. A Verdict has:
  allow:      bool — if False, the action is blocked
  severity:   'block' | 'warn' | 'ok'
  reason:     human-readable why
  detail:     optional structured detail

Gates never raise; they always return a Verdict.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Verdict:
    gate: str
    allow: bool
    severity: str            # 'block' | 'warn' | 'ok'
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class GateResult:
    passed: list[str] = field(default_factory=list)
    blocked: list[Verdict] = field(default_factory=list)
    warned: list[Verdict] = field(default_factory=list)

    @property
    def allow(self) -> bool:
        return not any(v.severity == "block" for v in self.blocked)

    def add(self, v: Verdict) -> None:
        if v.severity == "block":
            self.blocked.append(v)
        elif v.severity == "warn":
            self.warned.append(v)
        else:
            self.passed.append(v.gate)


def run_gates(ctx: dict, gates: list) -> GateResult:
    """gates is a list of modules with .check(ctx) returning Verdict."""
    out = GateResult()
    for g in gates:
        try:
            v = g.check(ctx)
        except Exception as ex:
            v = Verdict(gate=getattr(g, "GATE_NAME", g.__name__),
                        allow=False, severity="block",
                        reason=f"gate-error: {ex}")
        out.add(v)
    return out
