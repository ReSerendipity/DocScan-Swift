@echo off
REM ============================================================================
REM  docscan.cmd - CLI launcher for the DocScan-Swift desktop installer
REM ============================================================================
REM  Installed to <InstallDir>\docscan.cmd by setup.nsi and registered on the
REM  current user's PATH, so `docscan ...` works from any directory or AI agent.
REM  It uses the bundled runtime interpreter, NOT the system Python.
REM
REM  Layout after install:
REM    <InstallDir>\docscan.cmd                  (this shim, on PATH)
REM    <InstallDir>\app\runtime\python.exe       (bundled Python runtime)
REM    <InstallDir>\app\docscan_swift\cli.py     (CLI entry)
REM    %LOCALAPPDATA%\DocScan-Swift\models\      (user-provided weights)
REM    %LOCALAPPDATA%\DocScan-Swift\data\        (task data / results)
REM
REM  Keep this file ASCII-only: .cmd is parsed under the active code page.
REM ============================================================================
setlocal EnableExtensions

set "APPROOT=%~dp0app"
set "PYEXE=%APPROOT%\runtime\python.exe"
set "CLIPY=%APPROOT%\docscan_swift\cli.py"

if not exist "%PYEXE%" (
    echo [docscan] ERROR: bundled interpreter not found: %PYEXE% >&2
    exit /b 3
)
if not exist "%CLIPY%" (
    echo [docscan] ERROR: CLI entry not found: %CLIPY% >&2
    exit /b 3
)

REM --- Align with scripts/desktop_launch.py: offline-safe, unbuffered, no pyc ---
set "PYTHONNOUSERSITE=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONDONTWRITEBYTECODE=1"

if not defined DOCSCAN_MODELS_DIR set "DOCSCAN_MODELS_DIR=%LOCALAPPDATA%\DocScan-Swift\models"
if not defined DOCSCAN_DATA_DIR set "DOCSCAN_DATA_DIR=%LOCALAPPDATA%\DocScan-Swift\data"

"%PYEXE%" "%CLIPY%" %*
exit /b %ERRORLEVEL%
