@echo off
rem Start AUDIO FUSION in the background and open it in the browser.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start.ps1" %*
if errorlevel 1 pause
