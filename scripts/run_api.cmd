@echo off
rem Starts the CRMS API and restarts it if it stops. Used by the "CRMS API" task (README, Deploy on the host PC).
rem Usage: run_api.cmd [host]   default host 127.0.0.1; pass 0.0.0.0 only if other PCs must reach the API.
cd /d "%~dp0.."
set HOST=%1
if "%HOST%"=="" set HOST=127.0.0.1
if not exist logs mkdir logs
:loop
echo %DATE% %TIME% starting API on %HOST%:8000 >> logs\api.log
".venv\Scripts\python.exe" -m uvicorn main:app --host %HOST% --port 8000 >> logs\api.log 2>&1
echo %DATE% %TIME% API exited with code %ERRORLEVEL%, restarting in 10 s >> logs\api.log
timeout /t 10 /nobreak > nul
goto loop
