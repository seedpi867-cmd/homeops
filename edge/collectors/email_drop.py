"""email_drop collector — watches inputs/email_drop/*.eml.

Idempotent. Already-ingested files are skipped via the unique index on
inbox_items.raw_path. Sender / subject / body parsed from the .eml.

This is the hot path of the agent. Sarah's Gmail filters drop forwarded
family-ops mail into a Drive folder synced to local disk. The watcher just
notices files arrived. No IMAP secret management. No flaky webhook.

(Real IMAP code path is reachable via config.inputs.imap.enabled = true,
but is not the default; the .eml drop is the primary supported path.)
"""
from __future__ import annotations

import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from edge.state.db import connect, log_action, health_ok, health_fail  # noqa: E402


def _drop_dir() -> Path:
    return ROOT / cfg_mod.get()["inputs"]["email_drop_dir"]


def _parse(path: Path) -> dict:
    with path.open("rb") as fh:
        msg = BytesParser(policy=policy.default).parse(fh)
    sender = (msg.get("From") or "").strip()
    subject = (msg.get("Subject") or "").strip()
    date = (msg.get("Date") or "").strip()
    try:
        body_part = msg.get_body(preferencelist=("plain", "html"))
        body = body_part.get_content() if body_part else ""
    except Exception:
        body = msg.get_payload(decode=True)
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        body = body or ""
    return {
        "sender": sender,
        "subject": subject,
        "received_at": date,
        "body": body.strip(),
        "raw_path": str(path.resolve()),
    }


def run(cycle: int) -> dict:
    drop = _drop_dir()
    if not drop.exists():
        log_action(cycle, "collect", "email_drop_missing_dir", None, None,
                   False, str(drop))
        return {"ingested": 0, "skipped": 0, "errors": 0}

    files = sorted(drop.glob("*.eml"))
    conn = connect()
    ingested = skipped = errors = 0
    try:
        for f in files:
            existing = conn.execute(
                "SELECT id FROM inbox_items WHERE raw_path=?",
                (str(f.resolve()),)).fetchone()
            if existing:
                skipped += 1
                continue
            try:
                d = _parse(f)
                conn.execute(
                    "INSERT INTO inbox_items(source, received_at, sender, "
                    "subject, body, raw_path, status) "
                    "VALUES('email_drop', ?, ?, ?, ?, ?, 'new')",
                    (d["received_at"], d["sender"], d["subject"], d["body"],
                     d["raw_path"]))
                ingested += 1
            except Exception as ex:
                errors += 1
                log_action(cycle, "collect", "email_drop_parse_error",
                           "file", str(f), False, str(ex)[:300])
    finally:
        conn.close()

    if errors > 0:
        health_fail("email_drop", f"{errors} parse errors this cycle")
    else:
        health_ok("email_drop")

    log_action(cycle, "collect", "email_drop_complete", None, None, True,
               f"ingested={ingested} skipped={skipped} errors={errors}")
    return {"ingested": ingested, "skipped": skipped, "errors": errors}


if __name__ == "__main__":
    # Standalone test: stand up a one-off cycle row so FK constraints hold.
    from edge.state.db import init_db, connect as _c
    init_db()
    conn = _c()
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)",
                       ("standalone-test",))
    cid = cur.lastrowid
    conn.close()
    print(run(cid))
