"""brain/executive.py — Claude CLI caller for homeops.

Pulls the open queue snapshot from the DB, builds a single marker-block prompt
under config.brain.brain_max_prompt_kb, calls `claude -p`, parses the output,
and persists digest/decisions/drafts to disk.

Marker block protocol:

    ===DIGEST===
    <body>
    ===END===

    ===DECISION q_<id>===
    ASK: ...
    CONTEXT: ...
    OPTIONS: ...
    DEFAULT: ...
    NOTE: ...
    ===END===

    ===DRAFT q_<id>===
    TARGET: ...
    TYPE: ...
    BODY:
    <body>
    ===END===

    ===NOTE q_<id>===
    <body>
    ===END===

If we exceed the prompt budget we fall back to per-queue-item fan-out: one
brain call per item, blocks merged.

If `claude` isn't on PATH, OR config.brain.dry_run is true, we still produce
a deterministic stub digest + stub drafts so the rest of the cycle exercises
end-to-end. The dry_run output is clearly marked.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402
from edge.health.circuit import fail as h_fail, ok as h_ok  # noqa: E402

PROMPTS = ROOT / "brain" / "prompts"


# --- queue snapshot ----------------------------------------------------------

def _open_queue(conn) -> list[dict]:
    """Return queue_items the brain has work to do on.

    A queue item is *fresh* for the brain when ANY of:
      - it has no `decisions` row yet, OR
      - it is draftable and no `drafts` row exists, OR
      - it is draftable and its draft is in 'drafting' (not yet ready/gated).
    Items where the decision is logged AND (drafted or non-draftable) are
    skipped — re-asking the brain for them is wasteful, gates would block,
    and Sarah already has them in her queue.
    """
    rows = conn.execute(
        "SELECT q.id, q.kind, q.source, q.ref_id, q.title, q.summary, "
        "q.urgency, q.decision_required, q.draftable, q.draft_type, "
        "q.dedup_key, q.status, q.created_at, "
        "(SELECT 1 FROM decisions d WHERE d.id='dec_'||q.id) AS has_decision, "
        "(SELECT status FROM drafts dr WHERE dr.id='draft_'||q.id) "
        "  AS draft_status "
        "FROM queue_items q "
        "WHERE q.status IN ('open','drafted') "
        "ORDER BY q.urgency DESC, q.created_at ASC"
    ).fetchall()
    out: list[dict] = []
    for r in rows:
        d = dict(r)
        has_dec = bool(d.pop("has_decision"))
        dr_status = d.pop("draft_status")
        # Need decision row?
        decision_pending = bool(d["decision_required"]) and not has_dec
        # Need draft?
        draft_pending = (
            bool(d["draftable"]) and dr_status not in ("ready", "gated",
                                                       "approved",
                                                       "rejected")
        )
        if decision_pending or draft_pending:
            out.append(d)
    return out


def _enrich(conn, q: dict) -> dict:
    """Attach source-specific facts that help the brain draft."""
    out = dict(q)
    src = q["source"]
    rid = q["ref_id"]
    if src == "email_drop" and rid:
        r = conn.execute(
            "SELECT i.sender, i.subject, i.body, i.classification, "
            "k.name AS kid FROM inbox_items i "
            "LEFT JOIN kids k ON k.id = i.related_kid_id "
            "WHERE i.id=?", (rid,)).fetchone()
        if r:
            out["facts"] = {
                "sender": r["sender"], "subject": r["subject"],
                "body": (r["body"] or "")[:1200],
                "classification": r["classification"], "kid": r["kid"]}
    elif src == "subscription_watch" and rid:
        r = conn.execute(
            "SELECT name, amount_cents, cadence, next_charge_at, "
            "category, notes_md FROM subscriptions WHERE id=?", (rid,)
        ).fetchone()
        if r:
            out["facts"] = dict(r)
    elif src == "cadence_watch" and rid:
        r = conn.execute(
            "SELECT c.last_visit_at, c.next_due_at, c.target_interval_days, "
            "c.notes_md, k.name AS kid, p.name AS provider, p.kind AS prov_kind "
            "FROM cadences c JOIN kids k ON k.id=c.kid_id "
            "JOIN providers p ON p.id=c.provider_id "
            "WHERE c.id=?", (rid,)).fetchone()
        if r:
            out["facts"] = dict(r)
    elif src == "relationship_watch" and rid:
        r = conn.execute(
            "SELECT name, kind, tier, last_contact_at, staleness_days, "
            "contact_email, notes_md FROM relationships WHERE id=?", (rid,)
        ).fetchone()
        if r:
            out["facts"] = dict(r)
    elif src == "schedule":
        # event_confirm — ref_id is calendar_events.id
        if q["kind"] == "event_confirm" and rid:
            r = conn.execute(
                "SELECT title, starts_at, kind, kid_id, status, notes_md "
                "FROM calendar_events WHERE id=?", (rid,)).fetchone()
            if r:
                out["facts"] = dict(r)
        elif q["kind"] == "event_conflict" and rid:
            ids = [int(x) for x in (rid or "").split(",") if x.strip()]
            evs = []
            for eid in ids:
                r = conn.execute(
                    "SELECT id, title, starts_at, kind, status "
                    "FROM calendar_events WHERE id=?", (eid,)).fetchone()
                if r:
                    evs.append(dict(r))
            out["facts"] = {"events": evs}
    return out


# --- prompt assembly ---------------------------------------------------------

def _system_prompt() -> str:
    return (PROMPTS / "system.md").read_text(encoding="utf-8")


def _draft_guidance(draft_type: str | None) -> str:
    if not draft_type:
        return ""
    fname = f"draft_{draft_type}.md"
    p = PROMPTS / fname
    if p.exists():
        return p.read_text(encoding="utf-8")
    return ""


def _today_str() -> str:
    return datetime.now().strftime("%A %B %-d, %Y")


def _fmt_facts(facts: Any) -> str:
    if not facts:
        return ""
    if isinstance(facts, dict):
        lines = []
        for k, v in facts.items():
            if v is None:
                continue
            sv = str(v)
            if len(sv) > 400:
                sv = sv[:400] + "…"
            lines.append(f"  {k}: {sv}")
        return "\n".join(lines)
    return str(facts)


def _format_queue_item(q: dict) -> str:
    parts = [
        f"### {q['id']}  [{q['kind']}]",
        f"- urgency: {q['urgency']}/9",
        f"- decision_required: {bool(q['decision_required'])}",
        f"- draftable: {bool(q['draftable'])}"
        + (f" (type: {q['draft_type']})" if q.get('draft_type') else ""),
        f"- title: {q['title']}",
        f"- summary: {q['summary']}",
    ]
    if q.get("facts"):
        parts.append("- facts:")
        parts.append(_fmt_facts(q["facts"]))
    return "\n".join(parts)


def _build_prompt(items: list[dict]) -> str:
    cfg = cfg_mod.get()
    voice = cfg.get("voice", {})
    today = _today_str()
    item_blocks = "\n\n".join(_format_queue_item(q) for q in items)
    draft_types_in_play = sorted(
        {q.get("draft_type") for q in items if q.get("draftable") and q.get("draft_type")}
    )
    guidance = "\n\n".join(_draft_guidance(t) for t in draft_types_in_play if t)
    digest_guidance = (PROMPTS / "digest.md").read_text(encoding="utf-8")
    decision_guidance = (PROMPTS / "decision.md").read_text(encoding="utf-8")

    voice_signature = voice.get("signature", "Sarah")
    do_not = "\n".join(f"  - {p}" for p in (voice.get("do_not_say") or []))

    user = f"""Today is {today}.

# Queue snapshot ({len(items)} open items)

{item_blocks}

# Voice
- Signature: {voice_signature}
- Tone: {voice.get('tone', '')}
- Style:
{chr(10).join('  - ' + r for r in (voice.get('style_rules') or []))}
- Do not say:
{do_not}

# Digest guidance

{digest_guidance}

# Decision guidance

{decision_guidance}

# Draft guidance

{guidance}

# Output

Produce, in order:

1. Exactly one ===DIGEST=== block.
2. One ===DECISION q_<id>=== block per queue item with decision_required=True.
3. One ===DRAFT q_<id>=== block per queue item where draftable=True. The id MUST match the queue item id.
4. ===NOTE q_<id>=== blocks only when context is needed beyond the decision/draft.

End every block with ===END=== on its own line.
"""
    return user


def _prompt_size_bytes(prompt: str, system: str) -> int:
    return len(prompt.encode("utf-8")) + len(system.encode("utf-8"))


# --- claude CLI invocation ---------------------------------------------------

def _call_claude(system: str, user: str, model: str,
                 timeout_s: int = 240) -> tuple[bool, str, str]:
    """Returns (ok, stdout, error). If claude binary is missing, returns
    ok=False with a clear error so the caller can stub."""
    if shutil.which("claude") is None:
        return (False, "", "claude CLI not found on PATH")
    cmd = ["claude", "-p", user,
           "--system-prompt", system,
           "--model", model,
           "--output-format", "text"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s,
            check=False)
    except subprocess.TimeoutExpired:
        return (False, "", f"claude CLI timed out after {timeout_s}s")
    if proc.returncode != 0:
        return (False, proc.stdout or "",
                f"claude CLI exit {proc.returncode}: "
                f"{(proc.stderr or '')[:600]}")
    return (True, proc.stdout, "")


# --- marker-block parser -----------------------------------------------------

RX_BLOCK = re.compile(
    r"===\s*([A-Z]+)(?:\s+([^=\n]+?))?\s*===\s*\n(.*?)\n===\s*END\s*===",
    re.DOTALL)


def _parse_blocks(text: str) -> list[dict]:
    out: list[dict] = []
    for m in RX_BLOCK.finditer(text or ""):
        kind = m.group(1).strip().lower()
        ident = (m.group(2) or "").strip() or None
        body = m.group(3).strip()
        out.append({"kind": kind, "id": ident, "body": body})
    return out


def _parse_decision(body: str) -> dict:
    out = {"ask": "", "context": "", "options": "", "default": "", "note": ""}
    cur_key = None
    for line in body.splitlines():
        head = re.match(r"^(ASK|CONTEXT|OPTIONS|DEFAULT|NOTE)\s*:\s*(.*)$", line)
        if head:
            cur_key = head.group(1).lower()
            out[cur_key] = head.group(2).strip()
        elif cur_key:
            out[cur_key] = (out[cur_key] + "\n" + line).strip()
    return out


def _parse_draft(body: str) -> dict:
    out = {"target": "", "type": "", "body": ""}
    lines = body.splitlines()
    body_collecting = False
    body_lines: list[str] = []
    for line in lines:
        if body_collecting:
            body_lines.append(line)
            continue
        m = re.match(r"^(TARGET|TYPE)\s*:\s*(.*)$", line)
        if m:
            out[m.group(1).lower()] = m.group(2).strip()
            continue
        if re.match(r"^BODY\s*:\s*$", line):
            body_collecting = True
            continue
        m2 = re.match(r"^BODY\s*:\s*(.*)$", line)
        if m2:
            body_lines.append(m2.group(1))
            body_collecting = True
            continue
    out["body"] = "\n".join(body_lines).strip()
    return out


# --- stub fallback (when claude unavailable / dry_run) -----------------------

def _stub_digest(items: list[dict]) -> str:
    today = _today_str()
    n_dec = sum(1 for q in items if q["decision_required"])
    n_draft = sum(1 for q in items if q["draftable"])
    overdue = [q for q in items if q["kind"] == "cadence_overdue"]
    subs = [q for q in items if q["kind"] == "subscription_review"]
    rels = [q for q in items if q["kind"] == "relationship_stale"]
    confl = [q for q in items if q["kind"] == "event_conflict"]
    bills = [q for q in items if q["kind"] == "bill_unusual"]
    inbox = [q for q in items if q["kind"] == "inbox_action"]

    lines = [today + "."]
    if confl:
        lines.append(f"{len(confl)} calendar conflict(s) waiting your call: "
                     f"{confl[0]['title']}.")
    if inbox:
        lines.append(f"{len(inbox)} inbox action(s) — top: {inbox[0]['title']}.")
    if overdue:
        lines.append(f"Health: {len(overdue)} overdue/due-soon — top is "
                     f"{overdue[0]['title']}.")
    if subs:
        lines.append(f"{len(subs)} subscription(s) in renewal review window.")
    if bills:
        lines.append(f"{len(bills)} unusual bill flagged: {bills[0]['title']}.")
    if rels:
        lines.append(f"You owe a reply to {len(rels)} stale relationship(s).")
    lines.append(f"{n_dec} decisions queued; {n_draft} drafts ready for review.")
    return "\n".join(lines[:7])


def _stub_decision(q: dict) -> dict:
    asks = {
        "subscription_review": "Approve renewal, cancel, or defer?",
        "cadence_overdue": "Schedule this appointment now?",
        "relationship_stale": "Send a reply to this stale contact?",
        "event_conflict": "Resolve the conflict — keep which event?",
        "bill_unusual": "Verify or dispute this charge?",
        "event_confirm": "Confirm this proposed event?",
        "inbox_action": "Take this action?",
        "escalation": "Acknowledge this system signal?",
    }
    defaults = {
        "subscription_review": "defer",
        "cadence_overdue": "approve",
        "relationship_stale": "defer",
        "event_conflict": "defer",
        "bill_unusual": "defer",
        "event_confirm": "approve",
        "inbox_action": "defer",
        "escalation": "approve",
    }
    return {
        "ask": asks.get(q["kind"], "Decide on this item."),
        "context": (q.get("summary") or "")[:300],
        "options": "approve | reject | defer",
        "default": defaults.get(q["kind"], "defer"),
        "note": "(stub: claude CLI not invoked)",
    }


def _stub_draft(q: dict) -> dict | None:
    if not q.get("draftable") or not q.get("draft_type"):
        return None
    facts = q.get("facts", {})
    sender = facts.get("sender") if isinstance(facts, dict) else None
    target = sender or q["title"][:40]
    bodies = {
        "rsvp": ("Yes, we can come — what should we bring?\n\nSarah"),
        "decline": ("Thanks — we can't make this one. Hope it goes well.\n\n"
                    "Sarah"),
        "scheduling": ("Three windows that work: weekday afternoons after "
                       "3:30, Saturday mornings, or weekday evenings after "
                       "6.\n\nSarah"),
        "coach_reply": ("Got it — thanks for the heads up.\n\nSarah"),
        "polite_reply": ("Thanks for thinking of me. The next two weeks are "
                         "tight — let me write back properly after May 22.\n\n"
                         "Sarah"),
        "family_message": ("Yes, talk this weekend.\n\nSarah"),
    }
    return {"target": target, "type": q["draft_type"],
            "body": bodies.get(q["draft_type"], "Sarah")}


# --- persistence -------------------------------------------------------------

def _digests_dir() -> Path:
    return ROOT / cfg_mod.get()["paths"]["digests"]


def _drafts_dir() -> Path:
    return ROOT / cfg_mod.get()["paths"]["drafts"]


def _decisions_dir() -> Path:
    return ROOT / cfg_mod.get()["paths"]["decisions"]


def _save_digest(body: str, day: str, stub: bool) -> Path:
    out = _digests_dir()
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{day}.md"
    label = "(stub)" if stub else ""
    p.write_text(f"# Morning brief — {day} {label}\n\n{body.strip()}\n",
                 encoding="utf-8")
    return p


def _save_draft(qid: str, dtype: str, target: str, body: str,
                stub: bool, gates_passed: list[str], gates_warned: list[str],
                gates_blocked: list[str], blocked_reason: str | None) -> Path:
    out = _drafts_dir() / dtype
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{qid}.md"
    label = "(stub)" if stub else ""
    head = (f"# Draft — {dtype} for {qid} {label}\n"
            f"Target: {target}\n"
            f"Type: {dtype}\n"
            f"Gates passed: {', '.join(gates_passed) or '(none)'}\n"
            f"Gates warned: {', '.join(gates_warned) or '(none)'}\n"
            f"Gates blocked: {', '.join(gates_blocked) or '(none)'}\n"
            + (f"Blocked reason: {blocked_reason}\n" if blocked_reason else "")
            + "\n---\n\n")
    p.write_text(head + body.strip() + "\n", encoding="utf-8")
    return p


# --- one cycle ---------------------------------------------------------------

def run(cycle: int) -> dict:
    cfg = cfg_mod.get()
    max_kb = int(cfg.get("cycle", {}).get("brain_max_prompt_kb", 40))
    max_bytes = max_kb * 1024
    dry_run = bool(cfg.get("brain", {}).get("dry_run", False))
    model = cfg.get("brain", {}).get("model", "claude-opus-4-7")

    conn = connect()
    items_raw = _open_queue(conn)
    today = datetime.now().strftime("%Y-%m-%d")
    has_digest_today = conn.execute(
        "SELECT 1 FROM digests WHERE day=?", (today,)).fetchone() is not None
    if not items_raw and has_digest_today:
        log_action(cycle, "brain", "skip", None, None, True,
                   "no fresh queue items and today's digest already written")
        conn.close()
        return {"items": 0, "digest": False, "decisions": 0, "drafts": 0,
                "stub": False, "skipped": True}
    items = [_enrich(conn, q) for q in items_raw]
    # If we have nothing fresh but still need today's digest, pull the full
    # open-queue snapshot (read-only) so the digest covers what's actually on
    # Sarah's plate today.
    digest_only = False
    if not items and not has_digest_today:
        all_open = conn.execute(
            "SELECT id, kind, source, ref_id, title, summary, urgency, "
            "decision_required, draftable, draft_type, dedup_key, status, "
            "created_at FROM queue_items WHERE status IN ('open','drafted') "
            "ORDER BY urgency DESC, created_at ASC LIMIT 80").fetchall()
        items = [_enrich(conn, dict(r)) for r in all_open]
        digest_only = True
    conn.close()

    system = _system_prompt()
    user = _build_prompt(items)
    size = _prompt_size_bytes(user, system)
    too_big = size > max_bytes

    used_stub = dry_run
    raw_text = ""
    if not dry_run:
        if too_big:
            # per-item fan-out, then merge
            log_action(cycle, "brain", "prompt_too_big", None, None, True,
                       f"size={size} > {max_bytes}, fan-out per-item")
            chunks = []
            for q in items:
                u = _build_prompt([q])
                ok, out, err = _call_claude(system, u, model)
                if not ok:
                    h_fail("brain", err)
                    used_stub = True
                    log_action(cycle, "brain", "claude_call_failed",
                               "queue_item", q["id"], False, err)
                    break
                else:
                    h_ok("brain")
                    chunks.append(out)
            raw_text = "\n\n".join(chunks)
        else:
            ok, out, err = _call_claude(system, user, model)
            if not ok:
                h_fail("brain", err)
                used_stub = True
                log_action(cycle, "brain", "claude_call_failed",
                           None, None, False, err)
            else:
                h_ok("brain")
                raw_text = out

    blocks: list[dict] = _parse_blocks(raw_text) if not used_stub else []

    by_id: dict[str, dict] = {}
    digest_body: str | None = None
    for b in blocks:
        if b["kind"] == "digest":
            digest_body = b["body"]
        elif b["kind"] in ("decision", "draft", "note") and b["id"]:
            by_id.setdefault(b["id"], {})[b["kind"]] = b["body"]

    if used_stub or digest_body is None:
        digest_body = _stub_digest(items)

    # write digest
    today = datetime.now().strftime("%Y-%m-%d")
    dpath = _save_digest(digest_body, today, used_stub)
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO digests(id, day, file_path, body_excerpt, "
            "items_summarised) VALUES(?,?,?,?,?) "
            "ON CONFLICT(day) DO UPDATE SET file_path=excluded.file_path, "
            "body_excerpt=excluded.body_excerpt, "
            "items_summarised=excluded.items_summarised, "
            "created_at=CURRENT_TIMESTAMP",
            (f"d_{today}", today, str(dpath.relative_to(ROOT)),
             digest_body[:300], len(items)))
    finally:
        conn.close()

    # decisions + drafts per item
    n_dec = n_draft = 0
    n_blocked = 0
    if digest_only:
        log_action(cycle, "brain", "complete", None, None, True,
                   f"digest_only items={len(items)} stub={used_stub}")
        return {"items": len(items), "digest": True, "decisions": 0,
                "drafts": 0, "blocked": 0, "stub": used_stub,
                "digest_only": True}

    from edge.gates import run_gates
    from edge.gates import (autoreply_block as g_auto,
                            rate_limit as g_rate, dedup as g_dedup,
                            threshold as g_thresh, hours as g_hours,
                            content_validator as g_cv)
    pre_gates = [g_rate, g_dedup, g_thresh, g_hours]
    post_gates = [g_cv]

    for q in items:
        qid = q["id"]
        block = by_id.get(qid, {})

        # 1) Decision row (always, when decision_required)
        if q["decision_required"]:
            d = (_parse_decision(block["decision"])
                 if "decision" in block else _stub_decision(q))
            n_dec += 1
            conn = connect()
            try:
                conn.execute(
                    "INSERT INTO decisions(id, kind, target_kind, target_id, "
                    "summary, context, options_json, default_option, status) "
                    "VALUES(?,?,?,?,?,?,?,?,'pending') "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "summary=excluded.summary, context=excluded.context, "
                    "options_json=excluded.options_json, "
                    "default_option=excluded.default_option",
                    (f"dec_{qid}", q["kind"], q["source"], qid,
                     d.get("ask", ""), d.get("context", ""),
                     json.dumps([s.strip() for s in
                                 (d.get("options") or "approve|reject|defer"
                                 ).replace("|", ",").split(",") if s.strip()]),
                     d.get("default", "defer")))
            finally:
                conn.close()

        # 2) Draft (when draftable)
        if q["draftable"] and q.get("draft_type"):
            # Pre-draft gates
            facts = q.get("facts") or {}
            target_email = (facts.get("sender") if isinstance(facts, dict)
                            else "") or ""
            amount = 0
            if isinstance(facts, dict):
                amt = facts.get("amount_cents")
                if isinstance(amt, int):
                    amount = amt
            is_health = q["kind"] == "cadence_overdue"
            pre_ctx = {
                "queue_item_id": qid,
                "draft_type": q["draft_type"],
                "target_email": target_email,
                "amount_cents": amount,
                "is_health_action": is_health,
                "is_family_tier1": False,  # prioritizer marks tier1 as
                                           # draftable=False already
                "kind": q["kind"],
                "body_excerpt": "",
            }
            pre = run_gates(pre_ctx, pre_gates)
            if not pre.allow:
                # Threshold/dedup/etc blocked — record drafts row as blocked,
                # do not write a body file.
                n_blocked += 1
                conn = connect()
                try:
                    conn.execute(
                        "INSERT INTO drafts(id, type, target_kind, target_id, "
                        "queue_item_id, status, gates_passed, gates_blocked, "
                        "blocked_reason) "
                        "VALUES(?,?,?,?,?,'gated',?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET status='gated', "
                        "gates_passed=excluded.gates_passed, "
                        "gates_blocked=excluded.gates_blocked, "
                        "blocked_reason=excluded.blocked_reason",
                        (f"draft_{qid}", q["draft_type"], "queue_item",
                         qid, qid, ",".join(pre.passed),
                         ",".join(v.gate for v in pre.blocked),
                         "; ".join(v.reason for v in pre.blocked)))
                finally:
                    conn.close()
                continue

            # body from blocks or stub
            if "draft" in block:
                d = _parse_draft(block["draft"])
            else:
                d = _stub_draft(q) or {}
            if not d.get("body"):
                continue

            # Post-draft gates
            post_ctx = {
                "target": d.get("target") or target_email or "(unknown)",
                "draft_type": q["draft_type"],
                "body": d["body"],
            }
            post = run_gates(post_ctx, post_gates)
            if not post.allow:
                n_blocked += 1
                conn = connect()
                try:
                    conn.execute(
                        "INSERT INTO drafts(id, type, target_kind, target_id, "
                        "queue_item_id, status, gates_passed, gates_blocked, "
                        "body_excerpt, blocked_reason) "
                        "VALUES(?,?,?,?,?,'gated',?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET status='gated', "
                        "gates_passed=excluded.gates_passed, "
                        "gates_blocked=excluded.gates_blocked, "
                        "body_excerpt=excluded.body_excerpt, "
                        "blocked_reason=excluded.blocked_reason",
                        (f"draft_{qid}", q["draft_type"], "queue_item",
                         qid, qid,
                         ",".join(pre.passed + post.passed),
                         ",".join(v.gate for v in (pre.blocked + post.blocked)),
                         d["body"][:160],
                         "; ".join(v.reason for v in post.blocked)))
                finally:
                    conn.close()
                continue

            # Persist
            warned = [v.gate for v in (pre.warned + post.warned)]
            blocked = [v.gate for v in (pre.blocked + post.blocked)]
            file_path = _save_draft(
                qid, q["draft_type"], d.get("target") or "(unknown)",
                d["body"], used_stub,
                pre.passed + post.passed, warned, blocked, None)
            n_draft += 1

            conn = connect()
            try:
                conn.execute(
                    "INSERT INTO drafts(id, type, target_kind, target_id, "
                    "queue_item_id, status, file_path, gates_passed, "
                    "gates_blocked, body_excerpt) "
                    "VALUES(?,?,?,?,?,'ready',?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET status='ready', "
                    "file_path=excluded.file_path, "
                    "gates_passed=excluded.gates_passed, "
                    "gates_blocked=excluded.gates_blocked, "
                    "body_excerpt=excluded.body_excerpt",
                    (f"draft_{qid}", q["draft_type"], "queue_item",
                     qid, qid,
                     str(file_path.relative_to(ROOT)),
                     ",".join(pre.passed + post.passed),
                     ",".join(warned + blocked),
                     d["body"][:160]))
                conn.execute(
                    "UPDATE queue_items SET status='drafted' WHERE id=?",
                    (qid,))
            finally:
                conn.close()

    log_action(cycle, "brain", "complete", None, None, True,
               f"items={len(items)} stub={used_stub} digest=1 "
               f"decisions={n_dec} drafts={n_draft} blocked={n_blocked}")
    return {"items": len(items), "digest": True, "decisions": n_dec,
            "drafts": n_draft, "blocked": n_blocked, "stub": used_stub}


if __name__ == "__main__":
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
