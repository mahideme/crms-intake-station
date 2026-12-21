@echo off
rem Starts the CRMS API and restarts it if it stops. Used by the "CRMS API" task (README, Deploy on the host PC).
rem Usage: run_api.cmd [host]   default host 127.0.0.1 (this PC only, plain HTTP).
rem Any other host (e.g. 0.0.0.0 so other PCs can reach it) is served over HTTPS only and
rem needs certs\crms.crt and certs\crms.key from scripts\make_cert.py.
cd /d "%~dp0.."
set HOST=%1
if "%HOST%"=="" set HOST=127.0.0.1
if not exist logs mkdir logs
set TLS=
if not "%HOST%"=="127.0.0.1" (
  if not exist certs\crms.crt goto nocert
  if not exist certs\crms.key goto nocert
  set TLS=--ssl-certfile certs\crms.crt --ssl-keyfile certs\crms.key
)
:loop
echo %DATE% %TIME% starting API on %HOST%:8000 %TLS% >> logs\api.log
".venv\Scripts\python.exe" -m uvicorn main:app --host %HOST% --port 8000 --no-access-log %TLS% >> logs\api.log 2>&1
echo %DATE% %TIME% API exited with code %ERRORLEVEL%, restarting in 10 s >> logs\api.log
ping -n 11 127.0.0.1 > nul
goto loop
:nocert
echo %DATE% %TIME% refusing to serve %HOST% without TLS: run scripts\make_cert.py first >> logs\api.log
exit /b 1
