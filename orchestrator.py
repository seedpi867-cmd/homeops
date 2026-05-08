"""homeops orchestrator — the 5-phase cycle.

Phases:
    COLLECT   — collectors watch real sources (eml drop, schedule, subscriptions,
                cadences, relationships) and write to state.db.
    TRIAGE    — classifier + date_extractor + prioritizer turn raw signal into
                queue_items.
    BRAIN     — executive.py builds the morning digest, decision blocks, and
                drafts. Calls Claude CLI; falls back to deterministic stub on
                failure or dry_run.
    EXECUTE   — applies Sarah's pending CSV decisions to state, exports the
                fresh queue.csv for next round.
    REFLECT   — closes the cycle, updates health, emits health-circuit
                escalations into the queue if any tripped.

Usage:
    python3 orchestrator.py                # run one cycle
    python3 orchestrator.py --loop         # run on the configured interval
    python3 orchestrator.py --seed-only    # init schema + seed + install_inbox

The loop honours cycle.interval_minutes during working hours,
off_hours_interval_minutes outside. Off-hours collectors still run; the brain
only writes a fresh digest on the first cycle of each new day, and rewrites
it if the queue changes meaningfully.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, init_db, log_action  # noqa: E402
from edge.state.seed import seed as seed_state  # noqa: E402

from edge.collectors import (  # noqa: E402
    email_drop, schedule as schedule_col,
    subscription_watch, cadence_watch, relationship_watch)
from triage import classifier, date_extractor, prioritizer  # noqa: E402
from brain import executive  # noqa: E402
from tools import advance_state, export_queue  # noqa: E402
from edge.health import escalator  # noqa: E402
import memory as mem  # noqa: E402


# --- cycle row -----------------------------------------------------------

def _start_cycle() -> int:
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO cycles(started_at) VALUES(?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
        return cur.lastrowid
    finally:
        conn.close()


def _end_cycle(cycle_id: int, **counters) -> None:
    fields = ", ".join(f"{k}=?" for k in counters)
    vals = list(counters.values()) + [cycle_id]
    conn = connect()
    try:
        conn.execute(
            f"UPDATE cycles SET ended_at=?, {fields} WHERE id=?",
            [datetime.now().strftime("%Y-%m-%d %H:%M:%S")] + vals)
    finally:
        conn.close()


# --- phases --------------------------------------------------------------

def collect_phase(cycle_id: int) -> dict:
    out = {}
    out["email_drop"] = email_drop.run(cycle_id)
    out["subscription_watch"] = subscription_watch.run(cycle_id)
    out["cadence_watch"] = cadence_watch.run(cycle_id)
    out["relationship_watch"] = relationship_watch.run(cycle_id)
    # schedule runs after triage so candidate_events from this cycle's emails
    # can be promoted in the same cycle. We still register a stub here.
    return out


def triage_phase(cycle_id: int) -> dict:
    out = {}
    out["classifier"] = classifier.run(cycle_id)
    out["date_extractor"] = date_extractor.run(cycle_id)
    # schedule sees fresh candidate_events
    out["schedule"] = schedule_col.run(cycle_id)
    out["prioritizer"] = prioritizer.run(cycle_id)
    return out


def brain_phase(cycle_id: int) -> dict:
    return executive.run(cycle_id)


def execute_phase(cycle_id: int) -> dict:
    out = {}
    out["advance_state"] = advance_state.run(cycle_id)
    out["export_queue"] = export_queue.run(cycle_id)
    return out


def reflect_phase(cycle_id: int, summary: dict | None = None) -> dict:
    n_escalated = escalator.emit_for_open_circuits()

    # Memory: write working, append short-term, learn from resolved decisions,
    # harvest people from drafts.
    n_lessons = 0
    n_people = 0
    try:
        mem.write_working(cycle_id, summary or {})
        conn = connect()
        try:
            cyc = conn.execute(
                "SELECT * FROM cycles WHERE id=?", (cycle_id,)).fetchone()
            if cyc:
                mem.append_short_term(
                    mem.cycle_digest_for_short_term(dict(cyc)))
            n_lessons = mem.learn_from_resolved(conn)
            n_people = mem.harvest_people_from_drafts(conn)
        finally:
            conn.close()
    except Exception as ex:
        log_action(cycle_id, "reflect", "memory_error", None, None, False,
                   f"{type(ex).__name__}: {ex}")

    log_action(cycle_id, "reflect", "complete", None, None, True,
               f"health_escalations={n_escalated} lessons={n_lessons} "
               f"people={n_people}")
    return {"health_escalations": n_escalated,
            "lessons_learned": n_lessons,
            "people_harvested": n_people}


# --- run one ------------------------------------------------------------

_LOCK_FILE = ROOT / "logs" / "orchestrator.lock"


def _acquire_lock() -> bool:
    """Best-effort cross-process lock to prevent overlapping cycles.

    Holds an O_EXCL pidfile in logs/. If a stale file exists from a crashed
    run (pid no longer alive) we steal it.
    """
    import os
    _LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(_LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        # Stale?
        try:
            pid = int(_LOCK_FILE.read_text().strip())
            os.kill(pid, 0)
            return False
        except (ValueError, ProcessLookupError, PermissionError, OSError):
            _LOCK_FILE.unlink(missing_ok=True)
            return _acquire_lock()


def _release_lock() -> None:
    _LOCK_FILE.unlink(missing_ok=True)


def run_one() -> dict:
    init_db()
    seed_state()
    if not _acquire_lock():
        print("[orchestrator] another cycle is running — skipping",
              file=sys.stderr)
        return {"skipped": "lock_held"}
    cycle_id = _start_cycle()
    summary = {"cycle_id": cycle_id}
    try:
        c = collect_phase(cycle_id)
        t = triage_phase(cycle_id)
        b = brain_phase(cycle_id)
        e = execute_phase(cycle_id)
        r = reflect_phase(cycle_id, {
            "collect": c, "triage": t, "brain": b, "execute": e})

        items_in = (c["email_drop"]["ingested"] +
                    c["subscription_watch"]["emitted"] +
                    c["cadence_watch"]["emitted"] +
                    c["relationship_watch"]["emitted"])
        items_classified = t["classifier"]["classified"]
        queue_opened = t["prioritizer"]["queued"]
        drafts_created = b.get("drafts", 0)
        drafts_blocked = b.get("blocked", 0)
        decisions_opened = b.get("decisions", 0)
        queue_resolved = e["advance_state"]["applied"]

        _end_cycle(
            cycle_id,
            items_in=items_in, items_classified=items_classified,
            queue_opened=queue_opened, queue_resolved=queue_resolved,
            drafts_created=drafts_created, drafts_blocked=drafts_blocked,
            decisions_opened=decisions_opened,
            notes=("brain stub" if b.get("stub") else "brain ok"))
        summary.update({
            "collect": c, "triage": t, "brain": b, "execute": e,
            "reflect": r})
        return summary
    except Exception as ex:
        log_action(cycle_id, "orchestrator", "exception", None, None, False,
                   f"{type(ex).__name__}: {ex}")
        _end_cycle(cycle_id, notes=f"exception: {ex}"[:1100])
        raise
    finally:
        _release_lock()


# --- loop ----------------------------------------------------------------

def _interval_minutes() -> int:
    cfg = cfg_mod.get()
    cy = cfg.get("cycle", {})
    now = datetime.now().time()
    start = _hhmm(cy.get("working_hours_start", "06:00"))
    end = _hhmm(cy.get("working_hours_end", "22:00"))
    if start <= now <= end:
        return int(cy.get("interval_minutes", 30))
    return int(cy.get("off_hours_interval_minutes", 120))


def _hhmm(s: str):
    h, m = (int(x) for x in s.split(":"))
    from datetime import time
    return time(h, m)


def run_loop() -> None:
    while True:
        try:
            run_one()
        except KeyboardInterrupt:
            raise
        except Exception as ex:
            print(f"[orchestrator] cycle exception: {ex}", file=sys.stderr)
        mins = _interval_minutes()
        nxt = datetime.now() + timedelta(minutes=mins)
        print(f"[orchestrator] next cycle ~{mins}m at "
              f"{nxt.strftime('%H:%M')}",
              flush=True)
        time.sleep(mins * 60)


# --- CLI -----------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="homeops orchestrator")
    ap.add_argument("--loop", action="store_true",
                    help="run continuously on the configured interval")
    ap.add_argument("--seed-only", action="store_true",
                    help="init db + seed state + install mock inbox; do not "
                         "run a cycle")
    ap.add_argument("--install-inbox", action="store_true",
                    help="drop mock .eml files into inputs/email_drop")
    args = ap.parse_args()

    if args.seed_only or args.install_inbox:
        init_db()
        if args.seed_only:
            print("seeded:", seed_state())
        from seed.install_inbox import install
        n = install()
        print(f"installed {n} eml files")
        return

    if args.loop:
        run_loop()
    else:
        s = run_one()
        # compact print
        b = s.get("brain", {})
        e = s.get("execute", {})
        print(f"cycle {s['cycle_id']}: items="
              f"{s['triage']['classifier']['classified']} "
              f"queued={s['triage']['prioritizer']['queued']} "
              f"digest={'1' if b.get('digest') else '0'} "
              f"decisions={b.get('decisions', 0)} "
              f"drafts={b.get('drafts', 0)} "
              f"blocked={b.get('blocked', 0)} "
              f"applied={e['advance_state']['applied']} "
              f"stub={b.get('stub', False)}")


if __name__ == "__main__":
    main()
