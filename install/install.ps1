# Installs or updates CRMS on this computer. Started by "Install CRMS.cmd" (as administrator).
#  - Python 3.12 (installed with winget if missing), then the app's own Python environment (.venv)
#  - a "CRMS" icon on the desktop and in the Start menu
#  - on the main CRMS computer only: the "CRMS API" task, which starts the server at every boot
# Safe to run again (for example after an update): every step checks what is already there.
# -Role main|other and -Quiet skip the questions (used by the automatic test on GitHub).
param(
    [ValidateSet("", "main", "other")][string]$Role = "",
    [ValidateSet("", "yes", "no")][string]$Network = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$App = Split-Path -Parent $PSScriptRoot
Set-Location $App
Add-Type -AssemblyName System.Windows.Forms

function Say($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Ask($question) {
    if ($Quiet) { return $false }
    $answer = [System.Windows.Forms.MessageBox]::Show($question, "Install CRMS", "YesNo", "Question")
    return $answer -eq "Yes"
}
function Stop-WithMessage($text) {
    Write-Host $text -ForegroundColor Red
    if (-not $Quiet) {
        [System.Windows.Forms.MessageBox]::Show($text, "Install CRMS", "OK", "Error") | Out-Null
    }
    exit 1
}

function Find-Python {
    foreach ($v in "3.12", "3.13") {
        try { $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() } } catch {}
    }
    try {
        $ok = & python -c "import sys; print(sys.executable if sys.version_info[:2] in ((3, 12), (3, 13)) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ok) { return $ok.Trim() }
    } catch {}
    return $null
}

Say "Checking Python"
$Python = Find-Python
if (-not $Python) {
    Say "Installing Python 3.12 (needs the internet, takes a few minutes)"
    winget install --id Python.Python.3.12 -e --scope machine --silent --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $Python = Find-Python
    if (-not $Python) { Stop-WithMessage "Python 3.12 could not be installed. Install it from python.org, then run Install CRMS again." }
}
Write-Host "Using $Python"

Say "Preparing the CRMS program files (takes a few minutes the first time)"
$Venv = Join-Path $App ".venv\Scripts"
if (-not (Test-Path "$Venv\python.exe")) {
    & $Python -m venv (Join-Path $App ".venv")
    if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Couldn't create the Python environment in $App\.venv." }
}
& "$Venv\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
# constraints.txt pins tested versions, so a new release of a library can't break an office PC.
$Pins = Join-Path $App "constraints.txt"
$PinArgs = if (Test-Path $Pins) { @("-c", $Pins) } else { @() }
& "$Venv\python.exe" -m pip install --disable-pip-version-check -q -r (Join-Path $App "requirements.txt") @PinArgs
if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Installing the CRMS program files failed. Check the internet connection and run Install CRMS again." }

Say "Adding the CRMS icon"
$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath("CommonDesktopDirectory"), (Join-Path ([Environment]::GetFolderPath("CommonPrograms")) ""))
foreach ($folder in $places) {
    $link = $shell.CreateShortcut((Join-Path $folder "CRMS.lnk"))
    $link.TargetPath = "$Venv\pythonw.exe"
    $link.Arguments = "crms_desktop_app.py"
    $link.WorkingDirectory = $App
    $link.IconLocation = "$env:SystemRoot\System32\imageres.dll,111"
    $link.Description = "CRMS Child Records"
    $link.Save()
}

if ($Role -eq "") { $Role = if (Ask "Is this the MAIN CRMS computer?`n`nYes: the records and photos are kept on this computer (PostgreSQL is installed here).`nNo: this computer only connects to the main one.") { "main" } else { "other" } }

if ($Role -eq "main") {
    if (-not (Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue)) {
        Write-Host "PostgreSQL doesn't seem to be installed. Install it (https://www.postgresql.org/download/windows/) before you open CRMS." -ForegroundColor Yellow
        if (-not $Quiet) { [System.Windows.Forms.MessageBox]::Show("PostgreSQL doesn't seem to be installed on this computer.`n`nInstall it from postgresql.org/download/windows (remember the password you choose), then open CRMS.", "Install CRMS", "OK", "Warning") | Out-Null }
    }
    $HasCert = (Test-Path "$App\certs\crms.crt") -and (Test-Path "$App\certs\crms.key")
    # Re-run after an update: keep the earlier answer (-Network no turns sharing off again).
    if ($Network -eq "" -and $HasCert) { $Network = "yes" }
    if ($Network -eq "") { $Network = if (Ask "Will other office computers use CRMS?`n`nYes: CRMS is shared on the office network (secure connection, private networks only).`nNo: CRMS is used on this computer only.") { "yes" } else { "no" } }
    $HostArg = ""
    if ($Network -eq "yes") {
        Say "Sharing CRMS on the office network"
        if (-not $HasCert -and (Test-Path "$App\certs\crms.crt.off") -and (Test-Path "$App\certs\crms.key.off")) {
            # Sharing again: reuse the old certificate, so the other PCs' copies still work.
            Move-Item -Force "$App\certs\crms.crt.off" "$App\certs\crms.crt"
            Move-Item -Force "$App\certs\crms.key.off" "$App\certs\crms.key"
        }
        if (-not ((Test-Path "$App\certs\crms.crt") -and (Test-Path "$App\certs\crms.key"))) {
            $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
                ForEach-Object { $_.IPAddress })
            & "$Venv\python.exe" (Join-Path $App "scripts\make_cert.py") $env:COMPUTERNAME localhost 127.0.0.1 @ips
            if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Couldn't make the network certificate (scripts\make_cert.py)." }
        }
        if (-not (Get-NetFirewallRule -DisplayName "CRMS API" -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -DisplayName "CRMS API" -Direction Inbound -Protocol TCP -LocalPort 8000 `
                -Profile Private -Action Allow | Out-Null
        }
        $HostArg = " 0.0.0.0"
    } elseif ($HasCert) {
        Say "Stopping sharing CRMS on the office network"
        Move-Item -Force "$App\certs\crms.crt" "$App\certs\crms.crt.off"
        Move-Item -Force "$App\certs\crms.key" "$App\certs\crms.key.off"
        Remove-NetFirewallRule -DisplayName "CRMS API" -ErrorAction SilentlyContinue
    }
    # The app on this PC must use what the server now answers (http here only, https on the network).
    Push-Location $App
    & "$Venv\python.exe" -c "from crms_desktop.first_run import sync_local_env; sync_local_env()"
    $SyncOk = $LASTEXITCODE -eq 0
    Pop-Location
    if (-not $SyncOk) { Stop-WithMessage "Couldn't update the server address in $App\.env." }
    Say "Setting up the CRMS server to start with Windows"
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$App\scripts\run_api.cmd`"$HostArg" -WorkingDirectory $App
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName "CRMS API" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    & (Join-Path $App "scripts\stop_api.cmd") | Out-Null  # after an update, restart on the new code
    $EnvFile = Join-Path $App ".env"
    if ((Test-Path $EnvFile) -and -not $Quiet) {
        # An update may change the tables. This asks for the postgres password only when it must.
        Say "Checking the database"
        Push-Location $App
        & "$Venv\python.exe" (Join-Path $App "scripts\maintenance.py") update-database
        $DbOk = $LASTEXITCODE -eq 0
        Pop-Location
        if (-not $DbOk) { Stop-WithMessage "The database couldn't be updated. CRMS was not restarted. Run Install CRMS again." }
        if (-not (Select-String -Path $EnvFile -Pattern "^CRMS_BACKUP_DEST=" -Quiet)) {
            [System.Windows.Forms.MessageBox]::Show("Choose where CRMS keeps its nightly backup.`n`nUse an external drive or a second disk, not the disk the records are on.", "Install CRMS", "OK", "Information") | Out-Null
            $pick = New-Object System.Windows.Forms.FolderBrowserDialog
            $pick.Description = "Backup folder for CRMS (external drive or second disk)"
            if ($pick.ShowDialog() -eq "OK") {
                Push-Location $App
                & "$Venv\python.exe" (Join-Path $App "scripts\maintenance.py") setup-backup --dest (Join-Path $pick.SelectedPath "CRMS_Backups")
                Pop-Location
            } else {
                Write-Host "No backup folder chosen. Run Install CRMS again to set it." -ForegroundColor Yellow
            }
        }
    }
    Say "Setting up the nightly backup"
    $bAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$App\scripts\run_backup.cmd`"" -WorkingDirectory $App
    $bTrigger = New-ScheduledTaskTrigger -Daily -At 23:00
    $bSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun
    Register-ScheduledTask -TaskName "CRMS Backup" -Action $bAction -Trigger $bTrigger -Principal $principal -Settings $bSettings -Force | Out-Null
    Start-ScheduledTask -TaskName "CRMS API"
    Write-Host "The CRMS server starts now and at every boot (log: $App\logs\api.log)."
    if ($Network -eq "yes") {
        $share = "On each other office computer, run Install CRMS, answer No to 'main computer', and in the setup give:`n`n" +
                 "Address: https://$($env:COMPUTERNAME):8000`nCertificate: a copy of $App\certs\crms.crt (on a USB stick)`n`n" +
                 "Never copy crms.key: it stays on this computer."
        Write-Host $share
        if (-not $Quiet) { [System.Windows.Forms.MessageBox]::Show($share, "Install CRMS", "OK", "Information") | Out-Null }
    }
}

Say "Done"
Write-Host "Open CRMS from the CRMS icon on the desktop. The first time, it asks a few setup questions."
if (-not $Quiet) {
    [System.Windows.Forms.MessageBox]::Show("CRMS is installed.`n`nOpen it from the CRMS icon on the desktop. The first time, it asks a few setup questions.", "Install CRMS", "OK", "Information") | Out-Null
    Start-Process -FilePath "$Venv\pythonw.exe" -ArgumentList "crms_desktop_app.py" -WorkingDirectory $App
}
