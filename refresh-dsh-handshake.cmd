@echo off
setlocal
set "REPO_DIR=%~dp0"
set "PY_EXE=%REPO_DIR%.venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"
"%PY_EXE%" "%REPO_DIR%scripts\refresh_handshake.py"
endlocal
