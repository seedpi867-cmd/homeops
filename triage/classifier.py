"""Rule-based classifier for inbox_items.

Reads rules.yaml. For each new inbox_item:
- evaluates rules top-to-bottom
- first match assigns classification, draftability, confidence
- no match → status remains 'new', ambiguous=1, escalated to brain triage
- a kid is attributed when subject/body mentions one (case-insensitive)
- a provider is attributed when subject/body mentions a known provider name
- a dedup_key is computed: kid + classification + key-words-of-subject

We do not call any LLM here. Sarah's inbox runs through this in milliseconds.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action  # noqa: E402

RULES_PATH = ROOT / "triage" / "rules.yaml"

_compiled: list[dict] | None = None


def _load_rules() -> list[dict]:
    global _compiled
    if _compiled is not None:
        return _compiled
    raw = cfg_mod._load_yaml(RULES_PATH)  # reuse mini-yaml or pyyaml
    rules = raw.get("rules", []) or []
    out = []
    for r in rules:
        compiled_any: list[tuple[str, object]] = []
        for m in r.get("any_of", []) or []:
            for k, v in m.items():
                if k.endswith("_regex"):
                    compiled_any.append((k, re.compile(v)))
                else:
                    compiled_any.append((k, v))
        out.append({
            "name": r.get("name"),
            "any_of": compiled_any,
            "classification": r.get("classification"),
            "draftable": bool(r.get("draftable", False)),
            "draft_type": r.get("draft_type"),
            "confidence": float(r.get("confidence", 0.7)),
        })
    _compiled = out
    return out


def _coach_emails(conn) -> set[str]:
    rows = conn.execute(
        "SELECT contact_email FROM relationships "
        "WHERE kind='coach' AND contact_email IS NOT NULL").fetchall()
    return {(r["contact_email"] or "").lower() for r in rows}


def _family_emails(conn) -> set[str]:
    rows = conn.execute(
        "SELECT contact_email FROM relationships "
        "WHERE kind='family' AND contact_email IS NOT NULL").fetchall()
    s = {(r["contact_email"] or "").lower() for r in rows}
    # plus the local-part roots we know identify family even when the
    # relationships row lacks an email — Sarah's mom, sister, and partner
    # all use lin / .lin@ / matt@ patterns.
    s.update({"linh.lin@", "joanna.lin@", "matt@", "linh@", "joanna@"})
    return s


def _match(rule: dict, sender: str, subject: str, body: str,
           coach_set: set[str], family_set: set[str]) -> bool:
    sl = (sender or "").lower()
    for k, v in rule["any_of"]:
        if k == "sender_domain":
            if v in sl or sl.endswith("@" + str(v)) or f".{v}." in sl \
                    or f"@{v}." in sl:
                return True
        elif k == "sender_address":
            if v in sl:
                return True
        elif k == "sender_in":
            if v == "coaches" and any(c and c in sl for c in coach_set):
                return True
            if v == "family_emails" and any(c and c in sl for c in family_set):
                return True
        elif k == "subject_regex":
            if v.search(subject or ""):
                return True
        elif k == "body_regex":
            if v.search(body or ""):
                return True
    return False


def _attribute_kid(conn, sender: str, subject: str, body: str) -> int | None:
    text = f"{subject}\n{body}".lower()
    rows = conn.execute("SELECT id, name, school FROM kids").fetchall()
    # Direct mention by name wins
    for r in rows:
        nm = r["name"].lower()
        if re.search(rf"\b{re.escape(nm)}\b", text):
            return r["id"]
    # Sender domain → kid by school mapping
    sender_l = (sender or "").lower()
    school_to_kid: dict[str, int] = {}
    for r in rows:
        sch = (r["school"] or "").lower()
        if "oakridge" in sch:
            school_to_kid["oakridge"] = r["id"]
        if "bridgeport" in sch:
            school_to_kid["bridgeport"] = r["id"]
    for slug, kid_id in school_to_kid.items():
        if slug in sender_l:
            return kid_id
    return None


def _attribute_provider(conn, subject: str, body: str) -> int | None:
    text = f"{subject}\n{body}".lower()
    rows = conn.execute("SELECT id, name, kind FROM providers").fetchall()
    for r in rows:
        if r["kind"] in ("school", "coach", "tutor"):
            continue
        nm = (r["name"].split("—")[0]).strip().lower()
        if nm and nm in text:
            return r["id"]
        if r["kind"] in text:
            return r["id"]
    return None


_DEDUP_STOP = {
    "the", "a", "an", "and", "or", "for", "with", "to", "by", "of",
    "is", "in", "on", "at", "from", "your", "our", "this", "that",
    "be", "are", "was", "will", "you", "we",
}


def _dedup_key(kid_id: int | None, classification: str | None,
               subject: str) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", (subject or "").lower())
    words = [w for w in s.split() if w and w not in _DEDUP_STOP]
    keys = sorted(set(words))[:6]
    return f"{kid_id or 0}_{classification or 'x'}_{'_'.join(keys)}"


def run(cycle: int) -> dict:
    rules = _load_rules()
    conn = connect()
    coach_set = _coach_emails(conn)
    family_set = _family_emails(conn)
    classified = ambiguous = 0
    try:
        rows = conn.execute(
            "SELECT id, sender, subject, body FROM inbox_items "
            "WHERE status = 'new'").fetchall()
        for r in rows:
            sender = r["sender"] or ""
            subject = r["subject"] or ""
            body = r["body"] or ""
            kid_id = _attribute_kid(conn, sender, subject, body)
            provider_id = _attribute_provider(conn, subject, body)
            matched = None
            for rule in rules:
                if _match(rule, sender, subject, body, coach_set, family_set):
                    matched = rule
                    break
            if matched is None:
                conn.execute(
                    "UPDATE inbox_items SET ambiguous=1, status='new', "
                    "related_kid_id=?, related_provider_id=? WHERE id=?",
                    (kid_id, provider_id, r["id"]))
                ambiguous += 1
                continue
            classification = matched["classification"]
            confidence = matched["confidence"]
            dedup = _dedup_key(kid_id, classification, subject)
            conn.execute(
                "UPDATE inbox_items SET classification=?, confidence=?, "
                "related_kid_id=?, related_provider_id=?, status='classified', "
                "ambiguous=0, dedup_key=? WHERE id=?",
                (classification, confidence, kid_id, provider_id,
                 dedup, r["id"]))
            classified += 1
    finally:
        log_action(cycle, "triage", "classifier_complete", None, None, True,
                   f"classified={classified} ambiguous={ambiguous}")
        conn.close()
    return {"classified": classified, "ambiguous": ambiguous}


if __name__ == "__main__":
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
