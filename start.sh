#!/usr/bin/env bash
set -euo pipefail

# Resolve project root from this script's location so it works from any directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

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
if ! "$VENV_DIR/bin/python" -c "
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
    echo "ERROR: Could not connect to PostgreSQL using settings in .env." >&2
    echo "Troubleshooting:" >&2
    echo "  - Verify PostgreSQL is running (e.g., pg_isready)." >&2
    echo "  - Check DB_HOST, DB_PORT, DB_NAME, DB_USER, and DB_PASSWORD in .env." >&2
    echo "  - Ensure database 'pipecraft' exists and DDL scripts have been applied." >&2
    exit 1
fi

# 7. Execute PipeCraft CLI and propagate exit status
echo "Running PipeCraft ETL pipeline ..."
set +e
"$VENV_DIR/bin/python" -m src.main run "$@"
EXIT_CODE=$?
set -e

if [[ $EXIT_CODE -eq 0 ]]; then
    echo "PipeCraft completed successfully."
else
    echo "ERROR: PipeCraft pipeline exited with status $EXIT_CODE. Check logs/pipecraft.log for details." >&2
fi

exit "$EXIT_CODE"
