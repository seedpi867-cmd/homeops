"""Circuit breakers per integration.

Reads/writes the `health` table. Public API:
  ok(name)         — record a successful op, reset streak
  fail(name, err)  — record a failure, return True if circuit just tripped
  is_open(name)    — circuit currently open?
  status()         — list of (integration, last_ok_at, fail_streak,
                              circuit_open, last_error)
"""
from __future__ import annotations
from edge.state.db import connect, health_ok, health_fail


def ok(name: str) -> None:
    health_ok(name)


def fail(name: str, err: str, threshold: int = 3) -> bool:
    return health_fail(name, err, threshold)


def is_open(name: str) -> bool:
    conn = connect()
    try:
        r = conn.execute(
            "SELECT circuit_open FROM health WHERE integration=?",
            (name,)).fetchone()
        return bool(r and r["circuit_open"])
    finally:
        conn.close()


def status() -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT integration, last_ok_at, fail_streak, circuit_open, "
            "last_error FROM health ORDER BY integration").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
