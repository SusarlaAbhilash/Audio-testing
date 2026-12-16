@echo off
rem Stop AUDIO FUSION (asks first if jobs are still running).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\stop.ps1" %*
timeout /t 3 >nul
