@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0bridge_ctl.ps1" -Action reset
pause
