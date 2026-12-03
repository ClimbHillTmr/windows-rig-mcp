@echo off
rem Double-click entry point. Bypasses the execution policy for this one run
rem only; it does not change the machine-wide setting.
cd /d "%~dp0"
title rig-gateway one-step install
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-OneClick.ps1"
echo.
echo EXIT=%ERRORLEVEL%
pause
