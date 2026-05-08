"""Pull candidate dates out of inbox bodies + subjects.

Rule-based. Recognises:
- absolute: "May 23", "May 23 2026", "5/23", "5/23/26", "2026-05-23"
- weekday + relative qualifier: "Saturday", "this Saturday", "next Tuesday"
- explicit time: "3:30pm", "7:00am", "7am"

For every email matching at least one date+time (or date alone), writes a
candidate_events row with extracted_date in ISO 'YYYY-MM-DD HH:MM:SS' form,
plus the raw_text excerpt that produced the date and a confidence score.

We do NOT call any LLM. The brain may upgrade ambiguous extractions on
escalation, but the rule path covers the bulk.
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from edge.state.db import connect, log_action  # noqa: E402

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thurs": 3,
    "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}

# References "now" — we honour the conversation timestamp when available
NOW = datetime(2026, 5, 9, 6, 30)


def now() -> datetime:
    return NOW


# ----- pattern set -----
RX_MONTH_DAY = re.compile(
    r"\b(" + "|".join(MONTHS.keys()) + r")\.?\s+(\d{1,2})(?:[a-z]{0,2})?"
    r"(?:[, ]+(\d{4}))?",
    re.IGNORECASE)

RX_NUMERIC = re.compile(
    r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")

RX_ISO = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")

RX_WEEKDAY = re.compile(
    r"\b(this\s+|next\s+)?(" + "|".join(WEEKDAYS.keys()) + r")\b",
    re.IGNORECASE)

RX_TIME = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|AM|PM)\b")


def _resolve_weekday(name: str, qual: str | None,
                     ref: datetime) -> datetime | None:
    target = WEEKDAYS.get(name.lower())
    if target is None:
        return None
    cur = ref.weekday()
    days_ahead = (target - cur) % 7
    if qual and qual.strip().lower() == "next":
        days_ahead += 7 if days_ahead == 0 else 0
        days_ahead = days_ahead or 7
    if days_ahead == 0:
        # "Saturday" said today → assume same day if it's the future, else +7
        days_ahead = 0
    return ref + timedelta(days=days_ahead)


def _scan_dates(text: str, ref: datetime) -> list[tuple[datetime, str, float]]:
    """Return list of (datetime, snippet, confidence)."""
    out: list[tuple[datetime, str, float]] = []
    seen: set[tuple[int, int, int]] = set()  # year-month-day dedup
    if not text:
        return out

    # ISO
    for m in RX_ISO.finditer(text):
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            key = (d.year, d.month, d.day)
            if key in seen:
                continue
            seen.add(key)
            out.append((d, text[max(0, m.start()-30):m.end()+30].strip(), 0.95))
        except ValueError:
            pass

    # Month day [year]
    for m in RX_MONTH_DAY.finditer(text):
        mon = MONTHS.get(m.group(1).lower())
        if not mon:
            continue
        try:
            day = int(m.group(2))
            year = int(m.group(3)) if m.group(3) else ref.year
            d = datetime(year, mon, day)
            # If month/day already in past relative to ref by > 60d,
            # assume next year mention.
            if d < ref - timedelta(days=60) and not m.group(3):
                d = d.replace(year=year + 1)
            key = (d.year, d.month, d.day)
            if key in seen:
                continue
            seen.add(key)
            out.append((d, text[max(0, m.start()-30):m.end()+30].strip(), 0.9))
        except ValueError:
            pass

    # Numeric m/d[/yy]
    for m in RX_NUMERIC.finditer(text):
        try:
            mon = int(m.group(1))
            day = int(m.group(2))
            if not (1 <= mon <= 12 and 1 <= day <= 31):
                continue
            yr = m.group(3)
            if yr:
                year = int(yr)
                if year < 100:
                    year += 2000
            else:
                year = ref.year
            d = datetime(year, mon, day)
            key = (d.year, d.month, d.day)
            if key in seen:
                continue
            seen.add(key)
            out.append((d, text[max(0, m.start()-30):m.end()+30].strip(), 0.65))
        except ValueError:
            pass

    # Weekday relative — only if no absolute date was found nearby
    if not out:
        for m in RX_WEEKDAY.finditer(text):
            d = _resolve_weekday(m.group(2), m.group(1), ref)
            if d is None:
                continue
            key = (d.year, d.month, d.day)
            if key in seen:
                continue
            seen.add(key)
            out.append((d, text[max(0, m.start()-30):m.end()+30].strip(), 0.6))

    # Attach time if present in same window
    final: list[tuple[datetime, str, float]] = []
    for d, snip, conf in out:
        # search for a time near the date snippet
        tm = RX_TIME.search(snip)
        if tm:
            hh = int(tm.group(1))
            mm = int(tm.group(2)) if tm.group(2) else 0
            ampm = tm.group(3).lower()
            if ampm == "pm" and hh < 12:
                hh += 12
            if ampm == "am" and hh == 12:
                hh = 0
            try:
                d = d.replace(hour=hh, minute=mm)
                conf = min(0.99, conf + 0.05)
            except ValueError:
                pass
        final.append((d, snip, conf))
    return final


def _kid_for_email(conn, body: str, subject: str,
                   inbox_id: int) -> int | None:
    row = conn.execute(
        "SELECT related_kid_id FROM inbox_items WHERE id=?", (inbox_id,)
    ).fetchone()
    if row and row["related_kid_id"]:
        return row["related_kid_id"]
    return None


def _kind_for_classification(c: str | None) -> str:
    if not c:
        return "school"
    if c.startswith("school"):
        return "school"
    if c.startswith("sports"):
        return "sports"
    if c.startswith("medical"):
        return "medical"
    if c.startswith("social"):
        return "social"
    if c.startswith("family"):
        return "family"
    return "household"


def run(cycle: int) -> dict:
    conn = connect()
    extracted = 0
    try:
        rows = conn.execute(
            "SELECT id, subject, body, classification, related_kid_id "
            "FROM inbox_items "
            "WHERE status = 'classified' AND classification != 'junk' "
            "AND id NOT IN (SELECT inbox_item_id FROM candidate_events)"
        ).fetchall()
        for r in rows:
            text = (r["subject"] or "") + "\n" + (r["body"] or "")
            results = _scan_dates(text, now())
            for d, snip, conf in results:
                # skip dates absurdly far in past
                if d < now() - timedelta(days=2):
                    continue
                conn.execute(
                    "INSERT INTO candidate_events(inbox_item_id, kid_id, kind, "
                    "title, extracted_date, raw_text, confidence, status) "
                    "VALUES(?,?,?,?,?,?,?, 'pending')",
                    (r["id"], r["related_kid_id"],
                     _kind_for_classification(r["classification"]),
                     (r["subject"] or "")[:120],
                     d.strftime("%Y-%m-%d %H:%M:%S"),
                     snip[:300], conf))
                extracted += 1
    finally:
        log_action(cycle, "triage", "date_extractor_complete", None, None,
                   True, f"extracted={extracted}")
        conn.close()
    return {"extracted": extracted}


if __name__ == "__main__":
    sample = ("The bus departs Oakridge at 8:15am on Friday May 15. "
              "RSVP by Wednesday. Reply by 5/14/26 for snack.")
    for d, s, c in _scan_dates(sample, now()):
        print(d, c, "::", s)
