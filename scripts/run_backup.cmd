@echo off
rem Nightly backup, run by the "CRMS Backup" task (install\install.ps1). Result: logs\backup.log,
rem and the Dashboard shows the last good backup.
cd /d "%~dp0.."
if not exist logs mkdir logs
echo %DATE% %TIME% backup starting >> logs\backup.log
".venv\Scripts\python.exe" scripts\maintenance.py backup >> logs\backup.log 2>&1
