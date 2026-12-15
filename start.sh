#!/usr/bin/env bash
set -euo pipefail

# Resolve project root from this script's location so it works from any directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

UI_MODE=false
TEST_DB_MODE=false

usage() {
    cat <<'EOF'
Usage: ./start.sh [OPTIONS]

Modes:
  (no arguments)       Run the PipeCraft ETL CLI pipeline (default)
  --ui                 Start FastAPI backend and Vite frontend in background
  --ui --test-db       Start Web UI using isolated pipecraft_ui01 & data/ui01_uploads
  -h, --help           Show this help message and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --ui)
            UI_MODE=true
            shift
            ;;
        --test-db)
            TEST_DB_MODE=true
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "$TEST_DB_MODE" == true && "$UI_MODE" == false ]]; then
    echo "ERROR: --test-db requires --ui." >&2
    usage >&2
    exit 2
fi

echo "=== PipeCraft Startup (macOS/Linux) ==="

# 1. Locate a Python 3.13+ interpreter
PYTHON_BIN=""
for candidate in python3.13 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)" >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [[ -z "$PYTHON_BIN" ]]; then
    echo "ERROR: Python 3.13+ is required but was not found on PATH." >&2
    echo "Troubleshooting: Install Python 3.13+ (e.g., via Homebrew or pyenv) and retry." >&2
    exit 1
fi

echo "Using Python: $("$PYTHON_BIN" --version)"

# 2. Create virtual environment if missing
VENV_DIR="$SCRIPT_DIR/.venv"
if [[ ! -d "$VENV_DIR" ]]; then
    echo "Creating virtual environment at .venv ..."
    "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

# 3. Activate virtual environment
# shellcheck source=/dev/null
source "$VENV_DIR/bin/activate"

# 4. Install dependencies only when requirements.txt has changed
REQ_FILE="$SCRIPT_DIR/requirements.txt"
REQ_MARKER="$VENV_DIR/.requirements.sha256"

if [[ ! -f "$REQ_FILE" ]]; then
    echo "ERROR: requirements.txt not found at $REQ_FILE" >&2
    exit 1
fi

CURRENT_HASH="$("$VENV_DIR/bin/python" -c "import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())" "$REQ_FILE")"
STORED_HASH=""
if [[ -f "$REQ_MARKER" ]]; then
    STORED_HASH="$(cat "$REQ_MARKER")"
fi

if [[ "$CURRENT_HASH" != "$STORED_HASH" ]]; then
    echo "Installing dependencies from requirements.txt ..."
    "$VENV_DIR/bin/python" -m pip install -r "$REQ_FILE"
    printf '%s' "$CURRENT_HASH" > "$REQ_MARKER"
else
    echo "Dependencies already up to date (.venv/.requirements.sha256)."
fi

# 5. First-run .env check (never overwrite an existing .env)
ENV_FILE="$SCRIPT_DIR/.env"
ENV_EXAMPLE="$SCRIPT_DIR/.env.example"

if [[ ! -f "$ENV_FILE" ]]; then
    if [[ -f "$ENV_EXAMPLE" ]]; then
        cp "$ENV_EXAMPLE" "$ENV_FILE"
        echo ""
        echo "Created .env from .env.example."
        echo "ACTION REQUIRED before running the pipeline:"
        echo "  1. Edit .env and set DB_HOST, DB_PORT, DB_NAME, DB_USER, and DB_PASSWORD."
        echo "  2. Ensure PostgreSQL 16 is running and databases exist:"
        echo "       psql -d postgres -c \"CREATE DATABASE pipecraft;\""
        echo "       psql -d pipecraft -f sql/ddl/01_create_schemas_and_tables.sql"
        echo "       psql -d pipecraft -f sql/ddl/02_phase4_safe_migrations.sql"
        echo "  3. Re-run ./start.sh"
        exit 1
    else
        echo "ERROR: Neither .env nor .env.example was found in $SCRIPT_DIR." >&2
        exit 1
    fi
fi

# 6. Verify required configuration keys and read-only PostgreSQL connectivity
DB_CHECK_ENV=()
if [[ "$TEST_DB_MODE" == true ]]; then
    DB_CHECK_ENV=(env "DB_NAME=pipecraft_ui01" "LOCAL_STORAGE_DIR=data/ui01_uploads")
fi

if ! ${DB_CHECK_ENV[@]+"${DB_CHECK_ENV[@]}"} "$VENV_DIR/bin/python" -c "
from config.settings import get_settings
from src.db.connection import verify_connection

cfg = get_settings()
missing = [k for k, v in [('DB_HOST', cfg.db_host), ('DB_NAME', cfg.db_name), ('DB_USER', cfg.db_user)] if not v]
if missing:
    raise SystemExit(f'Missing required .env settings: {missing}')

info = verify_connection(use_test_db=False, settings=cfg)
print(f\"PostgreSQL connected: database={info['database']}, user={info['user']}\")
"; then
    echo "" >&2
    echo "ERROR: Could not connect to PostgreSQL." >&2
    echo "Troubleshooting:" >&2
    echo "  - Verify PostgreSQL is running (e.g., pg_isready)." >&2
    echo "  - Check DB_HOST, DB_PORT, DB_NAME, DB_USER, and DB_PASSWORD in .env." >&2
    exit 1
fi

# 7. ETL CLI mode (default, unchanged)
if [[ "$UI_MODE" == false ]]; then
    echo "Running PipeCraft ETL pipeline ..."
    set +e
    "$VENV_DIR/bin/python" -m src.main run
    EXIT_CODE=$?
    set -e

    if [[ $EXIT_CODE -eq 0 ]]; then
        echo "PipeCraft completed successfully."
    else
        echo "ERROR: PipeCraft pipeline exited with status $EXIT_CODE. Check logs/pipecraft.log for details." >&2
    fi
    exit $EXIT_CODE
fi

# 8. Web UI mode (--ui / --ui --test-db)
RUN_DIR="$SCRIPT_DIR/.run"
LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$RUN_DIR" "$LOG_DIR"

check_existing_managed() {
    local name="$1"
    local pattern="$2"
    local pid_file="$RUN_DIR/${name}.pid"
    if [[ -f "$pid_file" ]]; then
        local existing_pid
        existing_pid="$(cat "$pid_file" 2>/dev/null || true)"
        if [[ -n "$existing_pid" ]] && kill -0 "$existing_pid" 2>/dev/null; then
            local cmd
            cmd="$(ps -p "$existing_pid" -o command= 2>/dev/null || true)"
            if [[ "$cmd" == *"$pattern"* ]]; then
                echo "ERROR: Managed $name is already running (PID $existing_pid). Run ./stop.sh first." >&2
                exit 1
            fi
        fi
        rm -f "$pid_file" "$RUN_DIR/${name}.cmd"
    fi
}

check_existing_managed "api" "uvicorn backend.app.main:app"
check_existing_managed "ui" "npm"

if lsof -i :8000 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "ERROR: Port 8000 is already in use by another process." >&2
    exit 1
fi
if lsof -i :5173 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "ERROR: Port 5173 is already in use by another process." >&2
    exit 1
fi

API_PID=""
UI_PID=""

cleanup_on_failure() {
    if [[ -n "$UI_PID" ]] && kill -0 "$UI_PID" 2>/dev/null; then
        kill "$UI_PID" 2>/dev/null || true
    fi
    if [[ -n "$API_PID" ]] && kill -0 "$API_PID" 2>/dev/null; then
        kill "$API_PID" 2>/dev/null || true
    fi
    rm -f "$RUN_DIR/api.pid" "$RUN_DIR/api.cmd" "$RUN_DIR/ui.pid" "$RUN_DIR/ui.cmd"
}

if [[ "$TEST_DB_MODE" == true ]]; then
    echo "Isolated UI-01 mode active: DB_NAME=pipecraft_ui01, LOCAL_STORAGE_DIR=data/ui01_uploads"
    DB_NAME=pipecraft_ui01 LOCAL_STORAGE_DIR=data/ui01_uploads \
        nohup "$VENV_DIR/bin/python" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 \
        >"$LOG_DIR/api.log" 2>&1 &
else
    nohup "$VENV_DIR/bin/python" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 \
        >"$LOG_DIR/api.log" 2>&1 &
fi
API_PID=$!
printf '%s\n' "$API_PID" > "$RUN_DIR/api.pid"
printf '%s\n' "uvicorn backend.app.main:app" > "$RUN_DIR/api.cmd"

for _ in $(seq 1 30); do
    if ! kill -0 "$API_PID" 2>/dev/null; then
        echo "ERROR: FastAPI exited unexpectedly. Check logs/api.log." >&2
        cleanup_on_failure
        exit 1
    fi
    if "$VENV_DIR/bin/python" -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready', timeout=1); raise SystemExit(0 if r.status == 200 else 1)" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done

if ! "$VENV_DIR/bin/python" -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready', timeout=1); raise SystemExit(0 if r.status == 200 else 1)" >/dev/null 2>&1; then
    echo "ERROR: FastAPI failed readiness check on port 8000. Check logs/api.log." >&2
    cleanup_on_failure
    exit 1
fi

(
    cd "$SCRIPT_DIR/frontend"
    nohup npm run dev -- --host 127.0.0.1 --port 5173 --strictPort >"$LOG_DIR/ui.log" 2>&1 &
    echo $! > "$RUN_DIR/ui.pid"
)
UI_PID="$(cat "$RUN_DIR/ui.pid")"
printf '%s\n' "npm" > "$RUN_DIR/ui.cmd"

for _ in $(seq 1 30); do
    if ! kill -0 "$UI_PID" 2>/dev/null; then
        echo "ERROR: Vite exited unexpectedly. Check logs/ui.log." >&2
        cleanup_on_failure
        exit 1
    fi
    if "$VENV_DIR/bin/python" -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:5173/', timeout=1); raise SystemExit(0 if r.status == 200 else 1)" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done

if ! "$VENV_DIR/bin/python" -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:5173/', timeout=1); raise SystemExit(0 if r.status == 200 else 1)" >/dev/null 2>&1; then
    echo "ERROR: Vite failed readiness check on port 5173. Check logs/ui.log." >&2
    cleanup_on_failure
    exit 1
fi

echo "PipeCraft Web UI started:"
echo "  Backend API : http://127.0.0.1:8000 (PID $API_PID)"
echo "  Frontend UI : http://127.0.0.1:5173 (PID $UI_PID)"
echo "Run ./stop.sh to stop managed services."
