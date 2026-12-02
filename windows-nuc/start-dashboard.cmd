@echo off
rem Starts the bike dashboard (both cameras + GPS) in this window.
rem Close this window, or press Ctrl+C, to stop it.
rem Extra options are passed on, e.g.:  start-dashboard.cmd --sim
title Bike cameras - close this window to stop
cd /d "%~dp0"

powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue) { exit 1 }"
if errorlevel 1 (
  echo The bike cameras are already running.
  echo Watch them on the Mac, or close the other dashboard window first.
  echo.
  pause
  exit /b
)

echo Starting the bike cameras. Keep this window open - close it to stop.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0show-addresses.ps1"
echo.
py -3 server.py %*
echo.
echo The dashboard has stopped. Details: logs\server.log
pause
