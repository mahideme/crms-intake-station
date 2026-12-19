@echo off
rem Starts the CRMS API. Used by the "CRMS API" Task Scheduler task (see README, Deploy on the host PC).
rem Set CRMS_API_HOST=0.0.0.0 for the task only if other PCs must reach the API.
cd /d "%~dp0.."
if "%CRMS_API_HOST%"=="" set CRMS_API_HOST=127.0.0.1
if not exist logs mkdir logs
".venv\Scripts\python.exe" -m uvicorn main:app --host %CRMS_API_HOST% --port 8000 >> logs\api.log 2>&1
