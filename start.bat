@echo off
setlocal EnableExtensions

REM Resolve project root from this script's location
set "PROJECT_ROOT=%~dp0"
if "%PROJECT_ROOT:~-1%"=="\" set "PROJECT_ROOT=%PROJECT_ROOT:~0,-1%"
cd /d "%PROJECT_ROOT%" || exit /b 1

echo === PipeCraft Startup (Windows) ===

REM 1. Locate Python 3.13+
set "PYTHON_CMD="

where py >nul 2>&1
if %ERRORLEVEL% equ 0 (
    py -3.13 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)" >nul 2>&1
    if %ERRORLEVEL% equ 0 set "PYTHON_CMD=py -3.13"
)

if not defined PYTHON_CMD (
    where py >nul 2>&1
    if %ERRORLEVEL% equ 0 (
        py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)" >nul 2>&1
        if %ERRORLEVEL% equ 0 set "PYTHON_CMD=py -3"
    )
)

if not defined PYTHON_CMD (
    where python >nul 2>&1
    if %ERRORLEVEL% equ 0 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)" >nul 2>&1
        if %ERRORLEVEL% equ 0 set "PYTHON_CMD=python"
    )
)

if not defined PYTHON_CMD (
    echo ERROR: Python 3.13+ is required but was not found on PATH. 1>&2
    echo Troubleshooting: Install Python 3.13+ from python.org and enable "Add Python to PATH". 1>&2
    exit /b 1
)

for /f "delims=" %%V in ('%PYTHON_CMD% --version') do echo Using Python: %%V

REM 2. Create virtual environment if missing
set "VENV_DIR=%PROJECT_ROOT%\.venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PYTHON%" (
    echo Creating virtual environment at .venv ...
    %PYTHON_CMD% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment at "%VENV_DIR%". 1>&2
        exit /b 1
    )
)

REM 3. Activate virtual environment
call "%VENV_DIR%\Scripts\activate.bat"
if errorlevel 1 (
    echo ERROR: Failed to activate virtual environment. 1>&2
    exit /b 1
)

REM 4. Install dependencies only when requirements.txt has changed
set "REQ_FILE=%PROJECT_ROOT%\requirements.txt"
set "REQ_MARKER=%VENV_DIR%\.requirements.sha256"

if not exist "%REQ_FILE%" (
    echo ERROR: requirements.txt not found at "%REQ_FILE%". 1>&2
    exit /b 1
)

set "CURRENT_HASH="
for /f "delims=" %%H in ('"%VENV_PYTHON%" -c "import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())" "%REQ_FILE%"') do set "CURRENT_HASH=%%H"

set "STORED_HASH="
if exist "%REQ_MARKER%" (
    set /p STORED_HASH=<"%REQ_MARKER%"
)

if not "%CURRENT_HASH%"=="%STORED_HASH%" (
    echo Installing dependencies from requirements.txt ...
    "%VENV_PYTHON%" -m pip install -r "%REQ_FILE%"
    if errorlevel 1 (
        echo ERROR: Failed to install dependencies from requirements.txt. 1>&2
        exit /b 1
    )
    "%VENV_PYTHON%" -c "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')" "%REQ_MARKER%" "%CURRENT_HASH%"
) else (
    echo Dependencies already up to date (.venv\.requirements.sha256).
)

REM 5. First-run .env check (never overwrite an existing .env)
set "ENV_FILE=%PROJECT_ROOT%\.env"
set "ENV_EXAMPLE=%PROJECT_ROOT%\.env.example"

if not exist "%ENV_FILE%" (
    if exist "%ENV_EXAMPLE%" (
        copy "%ENV_EXAMPLE%" "%ENV_FILE%" >nul
        echo.
        echo Created .env from .env.example.
        echo ACTION REQUIRED before running the pipeline:
        echo   1. Edit .env and set DB_HOST, DB_PORT, DB_NAME, DB_USER, and DB_PASSWORD.
        echo   2. Ensure PostgreSQL 16 is running and databases exist:
        echo        psql -d postgres -c "CREATE DATABASE pipecraft;"
        echo        psql -d pipecraft -f sql/ddl/01_create_schemas_and_tables.sql
        echo        psql -d pipecraft -f sql/ddl/02_phase4_safe_migrations.sql
        echo   3. Re-run start.bat
        exit /b 1
    ) else (
        echo ERROR: Neither .env nor .env.example was found in "%PROJECT_ROOT%". 1>&2
        exit /b 1
    )
)

REM 6. Verify required configuration keys and read-only PostgreSQL connectivity
"%VENV_PYTHON%" -c "from config.settings import get_settings; from src.db.connection import verify_connection; cfg = get_settings(); missing = [k for k, v in [('DB_HOST', cfg.db_host), ('DB_NAME', cfg.db_name), ('DB_USER', cfg.db_user)] if not v]; raise SystemExit(f'Missing required .env settings: {missing}') if missing else None; info = verify_connection(use_test_db=False, settings=cfg); print(f'PostgreSQL connected: database={info[\"database\"]}, user={info[\"user\"]}')"
if errorlevel 1 (
    echo. 1>&2
    echo ERROR: Could not connect to PostgreSQL using settings in .env. 1>&2
    echo Troubleshooting: 1>&2
    echo   - Verify PostgreSQL service is running. 1>&2
    echo   - Check DB_HOST, DB_PORT, DB_NAME, DB_USER, and DB_PASSWORD in .env. 1>&2
    echo   - Ensure database 'pipecraft' exists and DDL scripts have been applied. 1>&2
    exit /b 1
)

REM 7. Execute PipeCraft CLI and propagate exit status
echo Running PipeCraft ETL pipeline ...
"%VENV_PYTHON%" -m src.main run %*
set "PIPE_EXIT=%ERRORLEVEL%"

if "%PIPE_EXIT%"=="0" (
    echo PipeCraft completed successfully.
) else (
    echo ERROR: PipeCraft pipeline exited with status %PIPE_EXIT%. Check logs\pipecraft.log for details. 1>&2
)

exit /b %PIPE_EXIT%
