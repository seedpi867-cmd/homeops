"""homeops state.db helpers — sqlite, WAL mode, idempotent init."""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import config as cfg_mod  # noqa: E402

SCHEMA = Path(__file__).resolve().parent / "schema.sql"


def db_path() -> Path:
    return ROOT / cfg_mod.get()["paths"]["db"]


def connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.isolation_level = None  # autocommit; we manage txns when needed
    return conn


def init_db() -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    conn = connect()
    try:
        conn.executescript(sql)
    finally:
        conn.close()


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_action(cycle_id: int | None, phase: str, action: str,
               target_kind: str | None, target_id: str | None,
               ok: bool, detail: str | None = None) -> None:
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO actions(cycle_id, phase, action, target_kind, "
            "target_id, ok, detail, at) VALUES(?,?,?,?,?,?,?,?)",
            (cycle_id, phase, action, target_kind,
             str(target_id) if target_id is not None else None,
             1 if ok else 0, (detail or "")[:1200], now()))
    finally:
        conn.close()


def health_ok(integration: str) -> None:
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO health(integration, last_ok_at, fail_streak, "
            "circuit_open, last_error) VALUES(?,?,0,0,NULL) "
            "ON CONFLICT(integration) DO UPDATE SET "
            "last_ok_at=excluded.last_ok_at, fail_streak=0, circuit_open=0, "
            "last_error=NULL",
            (integration, now()))
    finally:
        conn.close()


def health_fail(integration: str, err: str, threshold: int = 3) -> bool:
    conn = connect()
    try:
        cur = conn.execute("SELECT fail_streak FROM health WHERE integration=?",
                           (integration,)).fetchone()
        streak = (cur["fail_streak"] if cur else 0) + 1
        circuit = 1 if streak >= threshold else 0
        conn.execute(
            "INSERT INTO health(integration, last_ok_at, fail_streak, "
            "circuit_open, last_error) VALUES(?, NULL, ?, ?, ?) "
            "ON CONFLICT(integration) DO UPDATE SET fail_streak=?, "
            "circuit_open=?, last_error=?",
            (integration, streak, circuit, err[:400], streak, circuit, err[:400]))
        return circuit == 1
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    print(f"db ready at {db_path()}")
