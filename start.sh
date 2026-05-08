#!/usr/bin/env bash
# start.sh — boot homeops: orchestrator loop + dashboard.
#
# Idempotent. If something is already running it tells you and bails.
# Logs to logs/orchestrator.log and logs/dashboard.log.

set -e
cd "$(dirname "$0")"

LOG_DIR="logs"
mkdir -p "$LOG_DIR"

ORCH_PID="$LOG_DIR/orchestrator.pid"
DASH_PID="$LOG_DIR/dashboard.pid"

is_running() {
  local pidfile="$1"
  if [[ -f "$pidfile" ]]; then
    local pid
    pid=$(cat "$pidfile" 2>/dev/null || echo)
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    rm -f "$pidfile"
  fi
  return 1
}

if is_running "$ORCH_PID"; then
  echo "[start] orchestrator already running (pid $(cat $ORCH_PID))"
else
  echo "[start] orchestrator → $LOG_DIR/orchestrator.log"
  nohup python3 orchestrator.py --loop \
    >> "$LOG_DIR/orchestrator.log" 2>&1 &
  echo $! > "$ORCH_PID"
fi

if is_running "$DASH_PID"; then
  echo "[start] dashboard already running (pid $(cat $DASH_PID))"
else
  echo "[start] dashboard    → $LOG_DIR/dashboard.log"
  nohup python3 dashboard/server.py \
    >> "$LOG_DIR/dashboard.log" 2>&1 &
  echo $! > "$DASH_PID"
fi

# Give them a beat to fail fast if something is busted.
sleep 1

if is_running "$ORCH_PID" && is_running "$DASH_PID"; then
  port=$(python3 -c 'import config; print(config.get()["dashboard"]["port"])')
  bind=$(python3 -c 'import config; print(config.get()["dashboard"]["bind"])')
  echo "[start] both up. dashboard: http://${bind}:${port}"
  echo "[start] tail -f $LOG_DIR/orchestrator.log to watch cycles"
else
  echo "[start] one or both processes failed to start. check the logs."
  exit 1
fi
