"""homeops/memory — working / short-term / long-term memory.

Three layers:

- working.json   — the *current cycle*. Wiped at the start of each cycle.
                   What the orchestrator collected and queued this run.
- short_term.json — rolling window of the last N cycles (counts, key events).
                    For trend visibility on the dashboard and "did the brain
                    just see this two cycles ago" dedup checks.
- long_term/    — durable knowledge:
                   - voice.md      — Sarah's curated voice samples (drafts she
                                     edited and approved). Read by the brain.
                   - people.json   — people the agent has interacted with,
                                     their last-contact, prefs.
                   - playbook.md   — lessons from resolved decisions.

Written at REFLECT, read at COLLECT/BRAIN.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402

_DIR = ROOT / "memory"
_LT = _DIR / "long_term"


def _ensure() -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    _LT.mkdir(parents=True, exist_ok=True)


# --- working memory --------------------------------------------------------

def working_path() -> Path:
    return _DIR / "working.json"


def write_working(cycle_id: int, summary: dict) -> None:
    _ensure()
    working_path().write_text(
        json.dumps(
            {"cycle_id": cycle_id,
             "at": datetime.now().isoformat(timespec="seconds"),
             **summary},
            indent=2, default=str),
        encoding="utf-8")


def read_working() -> dict:
    p = working_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


# --- short-term (rolling) --------------------------------------------------

SHORT_TERM_MAX = 50


def short_term_path() -> Path:
    return _DIR / "short_term.json"


def append_short_term(entry: dict) -> None:
    _ensure()
    p = short_term_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = []
    else:
        data = []
    data.append(entry)
    if len(data) > SHORT_TERM_MAX:
        data = data[-SHORT_TERM_MAX:]
    p.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


def read_short_term() -> list[dict]:
    p = short_term_path()
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


# --- long-term: voice ------------------------------------------------------

def voice_path() -> Path:
    return _LT / "voice.md"


def read_voice() -> str:
    p = voice_path()
    if not p.exists():
        return _seed_voice()
    return p.read_text(encoding="utf-8")


def append_voice_sample(target: str, draft_type: str, body: str,
                        edit: str | None = None) -> None:
    _ensure()
    p = voice_path()
    head = "" if p.exists() else _seed_voice()
    block = (f"\n\n## {datetime.now().strftime('%Y-%m-%d')} · {draft_type} "
             f"to {target}\n\n{body.strip()}\n")
    if edit:
        block += f"\n_Sarah edited to:_\n\n{edit.strip()}\n"
    if not p.exists():
        p.write_text(head + block, encoding="utf-8")
    else:
        with p.open("a", encoding="utf-8") as f:
            f.write(block)


def _seed_voice() -> str:
    cfg = cfg_mod.get()
    voice = cfg.get("voice", {})
    rules = "\n".join(f"- {r}" for r in voice.get("style_rules", []))
    do_not = "\n".join(f"- {r}" for r in voice.get("do_not_say", []))
    return (
        "# Sarah's voice\n\n"
        f"Tone: {voice.get('tone', '')}\n\n"
        f"## Style rules\n\n{rules}\n\n"
        f"## Do not say\n\n{do_not}\n\n"
        "## Approved samples\n\n"
        "_(empty — add Sarah's edited drafts here as they are approved)_\n"
    )


# --- long-term: people -----------------------------------------------------

def people_path() -> Path:
    return _LT / "people.json"


def read_people() -> dict:
    p = people_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def upsert_person(key: str, **fields) -> None:
    """key: email or canonical name. fields are merged."""
    _ensure()
    data = read_people()
    cur = data.get(key, {})
    cur.update({k: v for k, v in fields.items() if v is not None})
    cur["last_seen_at"] = datetime.now().isoformat(timespec="seconds")
    data[key] = cur
    people_path().write_text(json.dumps(data, indent=2, default=str),
                             encoding="utf-8")


# --- long-term: playbook ---------------------------------------------------

def playbook_path() -> Path:
    return _LT / "playbook.md"


def read_playbook() -> str:
    p = playbook_path()
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8")


def append_lesson(headline: str, detail: str = "") -> None:
    _ensure()
    p = playbook_path()
    if not p.exists():
        p.write_text(
            "# Playbook\n\nLessons learned from resolved decisions and "
            "Sarah's overrides. Read by the brain at the start of each "
            "cycle.\n",
            encoding="utf-8")
    block = f"\n\n## {datetime.now().strftime('%Y-%m-%d')} — {headline}\n"
    if detail:
        block += f"\n{detail.strip()}\n"
    with p.open("a", encoding="utf-8") as f:
        f.write(block)


# --- learn from resolved decisions ----------------------------------------

def learn_from_resolved(conn) -> int:
    """Read resolved decisions since last sweep, learn from overrides.

    Idempotent: tracks learned ids in long_term/_learned.json.
    Returns number of new lessons captured.
    """
    _ensure()
    seen_path = _LT / "_learned.json"
    seen: set[str] = set()
    if seen_path.exists():
        try:
            seen = set(json.loads(seen_path.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            seen = set()

    rows = conn.execute(
        "SELECT id, kind, summary, default_option, resolution, status, "
        "resolved_at FROM decisions "
        "WHERE status IN ('approved','rejected','edited') "
        "  AND resolved_at IS NOT NULL").fetchall()

    n_new = 0
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        # Lesson: did Sarah override the default?
        default = (r["default_option"] or "").strip().lower()
        resolution = (r["resolution"] or "").strip().lower()
        if default and resolution and default != resolution:
            append_lesson(
                f"override on {r['kind']}: defaulted '{default}', "
                f"Sarah chose '{resolution}'",
                detail=(f"Item: {r['summary'] or ''}\n"
                        f"This kind of decision should default to "
                        f"'{resolution}' next time we see it."))
            n_new += 1

    seen_path.write_text(json.dumps(sorted(seen)), encoding="utf-8")
    return n_new


# --- harvest people from drafts -------------------------------------------

def harvest_people_from_drafts(conn) -> int:
    """Pull target emails out of recent ready/approved drafts and remember
    them. Idempotent via simple last_seen_at."""
    rows = conn.execute(
        "SELECT d.queue_item_id, d.type, q.title, "
        "  (SELECT sender FROM inbox_items i "
        "    WHERE i.id = q.ref_id) AS sender "
        "FROM drafts d JOIN queue_items q ON q.id = d.queue_item_id "
        "WHERE d.status IN ('ready','approved') AND q.source='email_drop'"
    ).fetchall()
    n = 0
    for r in rows:
        s = (r["sender"] or "").strip().lower()
        if not s:
            continue
        upsert_person(s, last_draft_type=r["type"], last_topic=r["title"])
        n += 1
    return n


# --- digest helpers --------------------------------------------------------

def cycle_digest_for_short_term(cycle_row: dict) -> dict:
    """Compact dict for short-term log."""
    return {
        "id": cycle_row.get("id"),
        "started_at": cycle_row.get("started_at"),
        "ended_at": cycle_row.get("ended_at"),
        "items_in": cycle_row.get("items_in") or 0,
        "items_classified": cycle_row.get("items_classified") or 0,
        "queue_opened": cycle_row.get("queue_opened") or 0,
        "queue_resolved": cycle_row.get("queue_resolved") or 0,
        "drafts_created": cycle_row.get("drafts_created") or 0,
        "drafts_blocked": cycle_row.get("drafts_blocked") or 0,
        "decisions_opened": cycle_row.get("decisions_opened") or 0,
        "notes": (cycle_row.get("notes") or "")[:120],
    }


# --- bootstrap snapshot for the brain --------------------------------------

def brain_context_snapshot() -> dict:
    """A compact dict the brain prompt can include verbatim."""
    voice_excerpt = read_voice()[:1500]
    playbook = read_playbook()[-2000:] if read_playbook() else ""
    return {"voice": voice_excerpt, "playbook": playbook}
