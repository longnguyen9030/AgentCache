@echo off
rem Double-click to start AgentMonitor. Close this window (or Ctrl+C) to stop.
chcp 65001 >nul
title AgentMonitor
cd /d "%~dp0"

where python >nul 2>nul
if not errorlevel 1 (
    python -m agentmonitor serve --open
    goto end
)
where py >nul 2>nul
if not errorlevel 1 (
    py -m agentmonitor serve --open
    goto end
)
echo Khong tim thay Python. Cai Python 3.11+ tu https://www.python.org/downloads/ roi chay lai.

:end
pause
