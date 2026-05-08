#!/usr/bin/env bash
# stop.sh — terminate homeops processes started by start.sh.
#
# Idempotent. Sends SIGTERM, waits, escalates to SIGKILL if needed.

set -e
cd "$(dirname "$0")"

LOG_DIR="logs"
ORCH_PID="$LOG_DIR/orchestrator.pid"
DASH_PID="$LOG_DIR/dashboard.pid"
ORCH_LOCK="$LOG_DIR/orchestrator.lock"

stop_one() {
  local label="$1" pidfile="$2"
  if [[ ! -f "$pidfile" ]]; then
    echo "[stop] $label not running (no pidfile)"
    return 0
  fi
  local pid
  pid=$(cat "$pidfile" 2>/dev/null || echo)
  if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
    echo "[stop] $label not running (stale pidfile)"
    rm -f "$pidfile"
    return 0
  fi
  echo "[stop] $label (pid $pid) → SIGTERM"
  kill "$pid" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8; do
    if ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$pidfile"
      echo "[stop] $label stopped"
      return 0
    fi
    sleep 1
  done
  echo "[stop] $label still alive — SIGKILL"
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$pidfile"
}

stop_one "orchestrator" "$ORCH_PID"
stop_one "dashboard"    "$DASH_PID"

# clear any leftover lock so the next start is clean
rm -f "$ORCH_LOCK"

echo "[stop] done"
