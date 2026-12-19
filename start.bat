@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (python dashboard.py %*) else (py -3 dashboard.py %*)
if errorlevel 1 pause
