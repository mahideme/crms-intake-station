@echo off
rem Stops the CRMS API: ends the task (and its restart loop), then any process still holding port 8000.
schtasks /End /TN "CRMS API"
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }"
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { Write-Host 'Port 8000 is still in use'; exit 1 } else { Write-Host 'CRMS API stopped' }"
