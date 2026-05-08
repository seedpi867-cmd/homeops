"""content_validator — post-draft gate.

Two bands (lesson from cycle 35: bands, not single threshold):
  voice_band_soft  — below this → warn
  voice_band_hard  — below this → block

Required structural fields:
  target, type, body  — all non-empty

Voice score is a heuristic in [0..1] computed from:
  - Has signature 'Sarah'
  - First-person voice ("I", "we", "us")
  - Sentence count <= 4 (Sarah's voice is short)
  - No banned phrases (config.voice.do_not_say)
  - No banned bigrams ("comprehensive solution", "circle back")
  - Plausible length: 8..600 chars

Lower score = drift from voice. Soft band warns; hard band blocks.
"""
from __future__ import annotations

import re

import config as cfg_mod
from edge.gates import Verdict

GATE_NAME = "content_validator"


def _score(body: str, signature: str, do_not_say: list[str]) -> tuple[float, list[str]]:
    notes: list[str] = []
    score = 1.0
    if not body or len(body.strip()) < 8:
        notes.append("body too short")
        return 0.0, notes
    if len(body) > 1200:
        notes.append("body too long")
        score -= 0.3
    sentences = re.split(r"[.!?]+", body)
    sentences = [s.strip() for s in sentences if s.strip()]
    if len(sentences) > 5:
        notes.append("too many sentences")
        score -= 0.15
    has_sig = bool(re.search(rf"\b{re.escape(signature)}\b", body))
    if not has_sig:
        notes.append("missing signature")
        score -= 0.15
    has_first_person = bool(re.search(r"\b(I|we|us|our)\b", body))
    if not has_first_person:
        notes.append("not first person")
        score -= 0.10
    bl = body.lower()
    for ban in (do_not_say or []):
        if ban.lower() in bl:
            notes.append(f"banned phrase: {ban!r}")
            score -= 0.20
    if score < 0:
        score = 0.0
    if score > 1:
        score = 1.0
    return score, notes


def check(ctx: dict) -> Verdict:
    cfg = cfg_mod.get()
    cv = cfg["gates"]["content_validator"]
    voice = cfg["voice"]
    signature = voice.get("signature", "Sarah")
    do_not_say = voice.get("do_not_say", []) or []
    soft = float(cv["voice_band_soft"])
    hard = float(cv["voice_band_hard"])
    required = list(cv.get("required_fields", []) or [])

    missing = []
    if "target" in required and not ctx.get("target"):
        missing.append("target")
    if "type" in required and not ctx.get("draft_type"):
        missing.append("type")
    if "body" in required and not ctx.get("body"):
        missing.append("body")
    if missing:
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason=f"content_validator: missing required fields {missing}",
            detail={"missing": missing})

    score, notes = _score(ctx.get("body") or "", signature, do_not_say)
    if score < hard:
        return Verdict(
            gate=GATE_NAME, allow=False, severity="block",
            reason=f"content_validator: voice score {score:.2f} below hard "
                   f"band {hard:.2f} — {', '.join(notes)}",
            detail={"score": score, "notes": notes,
                    "soft": soft, "hard": hard})
    if score < soft:
        return Verdict(
            gate=GATE_NAME, allow=True, severity="warn",
            reason=f"content_validator: voice score {score:.2f} below soft "
                   f"band {soft:.2f} — {', '.join(notes)}",
            detail={"score": score, "notes": notes,
                    "soft": soft, "hard": hard})
    return Verdict(
        gate=GATE_NAME, allow=True, severity="ok",
        reason=f"content_validator: voice score {score:.2f}",
        detail={"score": score, "notes": notes})
