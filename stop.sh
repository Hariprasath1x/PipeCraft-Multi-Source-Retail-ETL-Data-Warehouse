#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$SCRIPT_DIR/.run"

stop_service() {
    local name="$1"
    local default_pattern="$2"
    local pid_file="$RUN_DIR/${name}.pid"
    local cmd_file="$RUN_DIR/${name}.cmd"

    if [[ ! -f "$pid_file" ]]; then
        rm -f "$cmd_file"
        echo "$name: not running (no PID file)."
        return 0
    fi

    local pid
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    local pattern="$default_pattern"
    if [[ -f "$cmd_file" ]]; then
        pattern="$(cat "$cmd_file" 2>/dev/null || echo "$default_pattern")"
    fi

    if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
        rm -f "$pid_file" "$cmd_file"
        echo "$name: stale PID file removed."
        return 0
    fi

    local actual_cmd
    actual_cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    if [[ "$actual_cmd" != *"$pattern"* ]]; then
        echo "WARNING: PID $pid does not match expected '$pattern'; leaving untouched and removing stale PID file." >&2
        rm -f "$pid_file" "$cmd_file"
        return 0
    fi

    pkill -P "$pid" 2>/dev/null || true
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
        if ! kill -0 "$pid" 2>/dev/null; then
            rm -f "$pid_file" "$cmd_file"
            echo "$name: stopped (PID $pid)."
            return 0
        fi
        sleep 0.25
    done

    actual_cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    if [[ "$actual_cmd" == *"$pattern"* ]]; then
        kill -KILL "$pid" 2>/dev/null || true
        echo "$name: force-stopped (PID $pid)."
    fi
    rm -f "$pid_file" "$cmd_file"
}

stop_service "ui" "npm"
stop_service "api" "uvicorn backend.app.main:app"
