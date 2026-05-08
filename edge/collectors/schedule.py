"""schedule — time-based queue feeders not handled by other watchers.

Three jobs:
1. Promote candidate_events whose extracted_date is within proposed_window_days
   (and not yet conflicting/promoted/rejected) into queue items.
2. Detect calendar conflicts: any two confirmed-or-proposed events that
   overlap in time → conflict queue item, suppressed if already flagged.
3. Mark past calendar events as 'past' so they stop showing on the dashboard.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402


def _today() -> datetime:
    return datetime.now()


def _parse_dt(s: str) -> datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _conflict_priority(cfg: dict) -> dict[str, int]:
    pri = cfg.get("calendar", {}).get("conflict_priority", []) or []
    return {name: i for i, name in enumerate(pri)}


def _activity_keyword(title: str) -> str | None:
    t = (title or "").lower()
    for kw in ("piano", "swim", "soccer", "band", "tutor",
              "school", "social"):
        if kw in t:
            return kw
    return None


# Event kinds that physically occupy a parent's time. household (bills,
# subscription renewals, shipping notifications) and a 'date-only' event
# (HH:MM:SS == 00:00:00) are date markers, not time blockers — they do not
# conflict with anything by virtue of sharing a calendar date.
_TIME_BLOCK_KINDS = {"sports", "medical", "social", "family"}
# 'school' is conditional: a band concert at 7pm blocks; a newsletter
# publishing date does not. We require an explicit time for school events.


def _is_time_block(kind: str, start: datetime | None) -> bool:
    if not start:
        return False
    if (kind or "") == "household":
        return False
    has_time = not (start.hour == 0 and start.minute == 0
                    and start.second == 0)
    if (kind or "") == "school":
        return has_time
    return (kind or "") in _TIME_BLOCK_KINDS and has_time


def run(cycle: int) -> dict:
    cfg = cfg_mod.get()
    proposed_window = int(cfg["calendar"]["proposed_window_days"])
    today = _today()
    pri = _conflict_priority(cfg)

    conn = connect()
    promoted = conflicts = past_marked = 0
    try:
        # 1) Mark past events
        cur = conn.execute(
            "UPDATE calendar_events SET status='past' "
            "WHERE status IN ('confirmed','proposed','conflicted') "
            "AND starts_at < ?",
            (today.strftime("%Y-%m-%d %H:%M:%S"),))
        past_marked = cur.rowcount or 0

        # 2) Promote in-window candidate events to confirmed (proposed) calendar
        # entries. We don't auto-confirm — we land them as `proposed` and let
        # the brain or Sarah confirm. We attach a queue entry per promotion.
        candidates = conn.execute(
            "SELECT ce.id, ce.inbox_item_id, ce.kid_id, ce.kind, ce.title, "
            "ce.extracted_date, ce.raw_text, ce.confidence "
            "FROM candidate_events ce "
            "WHERE ce.status = 'pending'"
        ).fetchall()
        for c in candidates:
            d = _parse_dt(c["extracted_date"] or "")
            if d is None:
                continue
            days_out = (d.date() - today.date()).days
            if days_out < 0 or days_out > proposed_window:
                continue
            # Dedup: if a calendar_event for this (kid_id, calendar date) already
            # exists in proposed/confirmed/conflicted, this candidate is a
            # duplicate of an existing event (e.g. three emails about the same
            # field trip). Mark it duplicate instead of promoting again.
            existing = conn.execute(
                "SELECT id FROM calendar_events "
                "WHERE ((kid_id IS NULL AND ? IS NULL) OR kid_id = ?) "
                "AND date(starts_at) = date(?) "
                "AND status IN ('proposed','confirmed','conflicted')",
                (c["kid_id"], c["kid_id"],
                 d.strftime("%Y-%m-%d %H:%M:%S"))).fetchone()
            if existing:
                conn.execute(
                    "UPDATE candidate_events SET status='duplicate' "
                    "WHERE id=?", (c["id"],))
                continue
            # Insert as proposed
            cur = conn.execute(
                "INSERT INTO calendar_events(kid_id, kind, title, starts_at, "
                "ends_at, location, source, source_ref, status, notes_md) "
                "VALUES(?,?,?,?,?,?,?,?,'proposed',?)",
                (c["kid_id"], c["kind"] or "school",
                 c["title"] or (c["raw_text"] or "")[:80],
                 d.strftime("%Y-%m-%d %H:%M:%S"), None, None,
                 "promoted", str(c["inbox_item_id"]),
                 (c["raw_text"] or "")[:300]))
            event_id = cur.lastrowid
            conn.execute(
                "UPDATE candidate_events SET status='promoted' WHERE id=?",
                (c["id"],))
            promoted += 1

            # candidate-event queue entry for confirmation
            qid = f"q_event_{event_id}"
            dedup = f"event_promote_{event_id}"
            urgency = 7 if days_out <= 3 else 5
            title = f"Confirm: {c['title'] or (c['raw_text'] or '')[:40]}"
            summary = (
                f"Proposed event extracted from email — "
                f"{d.strftime('%a %b %d %H:%M')}. Confirm or reject."
            )
            try:
                conn.execute(
                    "INSERT INTO queue_items(id, kind, source, ref_id, "
                    "title, summary, urgency, decision_required, draftable, "
                    "draft_type, dedup_key, status) "
                    "VALUES(?,?,?,?,?,?,?,1,0,NULL,?,'open')",
                    (qid, "event_confirm", "schedule",
                     str(event_id), title, summary, urgency, dedup))
            except Exception:
                pass

        # 3) Detect conflicts among proposed-or-confirmed events.
        # Idempotent recompute: drop stale auto-generated open conflicts
        # (their dedup_key is reused on re-detection) and revert
        # auto-conflicted calendar events back to 'proposed' so this
        # cycle's filter decides afresh. Sarah-resolved conflicts
        # (status='resolved') are untouched.
        conn.execute(
            "DELETE FROM queue_items "
            "WHERE kind='event_conflict' AND status='open'")
        conn.execute(
            "UPDATE calendar_events SET status='proposed' "
            "WHERE status='conflicted'")

        events = conn.execute(
            "SELECT id, kid_id, kind, title, starts_at, ends_at, status "
            "FROM calendar_events "
            "WHERE status IN ('proposed','confirmed') "
            "AND starts_at >= ? "
            "ORDER BY starts_at",
            (today.strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
        evs = [dict(e) for e in events]
        # Parse once
        for e in evs:
            e["_start"] = _parse_dt(e["starts_at"])
            e["_end"] = _parse_dt(e["ends_at"]) if e["ends_at"] else (
                e["_start"] + timedelta(hours=1) if e["_start"] else None)
            e["_blocks"] = _is_time_block(e["kind"], e["_start"])
        for i in range(len(evs)):
            a = evs[i]
            if not a["_start"] or not a["_blocks"]:
                continue
            for j in range(i + 1, len(evs)):
                b = evs[j]
                if not b["_start"] or not b["_blocks"]:
                    continue
                # only conflict if same kid OR family-level
                if a["kid_id"] and b["kid_id"] and a["kid_id"] != b["kid_id"]:
                    continue
                # Time overlap?
                if a["_start"] >= b["_end"] or b["_start"] >= a["_end"]:
                    continue

                # Resolve priority
                ak = _activity_keyword(a["title"]) or ""
                bk = _activity_keyword(b["title"]) or ""
                a_pri = pri.get(ak, 99)
                b_pri = pri.get(bk, 99)
                winner = a if a_pri < b_pri else b
                loser = b if winner is a else a

                qid = f"q_conflict_{min(a['id'], b['id'])}_{max(a['id'], b['id'])}"
                dedup = qid
                # mark both as conflicted unless rule resolved (winner clearly priority)
                if a_pri == 99 and b_pri == 99:
                    # No policy → escalate
                    conn.execute(
                        "UPDATE calendar_events SET status='conflicted' "
                        "WHERE id IN (?, ?)", (a["id"], b["id"]))
                    title = f"Conflict: {a['title']} vs {b['title']}"
                    summary = (
                        f"{a['title']} ({a['_start'].strftime('%a %H:%M')}) "
                        f"and {b['title']} "
                        f"({b['_start'].strftime('%a %H:%M')}) overlap. "
                        "No priority rule matches — your call."
                    )
                else:
                    # Policy-resolved: mark loser conflicted, winner stays.
                    conn.execute(
                        "UPDATE calendar_events SET status='conflicted' "
                        "WHERE id=?", (loser["id"],))
                    title = (
                        f"Conflict resolved by rule: "
                        f"{winner['title']} > {loser['title']}"
                    )
                    summary = (
                        f"By your priority rule, "
                        f"{_activity_keyword(winner['title']) or winner['title']}"
                        f" wins over "
                        f"{_activity_keyword(loser['title']) or loser['title']}."
                        " Override?"
                    )
                try:
                    conn.execute(
                        "INSERT INTO queue_items(id, kind, source, ref_id, "
                        "title, summary, urgency, decision_required, "
                        "draftable, draft_type, dedup_key, status) "
                        "VALUES(?,?,?,?,?,?,?,1,0,NULL,?,'open')",
                        (qid, "event_conflict", "schedule",
                         f"{a['id']},{b['id']}", title, summary, 8, dedup))
                    conflicts += 1
                except Exception:
                    pass
    finally:
        log_action(cycle, "collect", "schedule_complete", None, None, True,
                   f"promoted={promoted} conflicts={conflicts} "
                   f"past={past_marked}")
        conn.close()
    return {"promoted": promoted, "conflicts": conflicts,
            "past_marked": past_marked}


if __name__ == "__main__":
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
