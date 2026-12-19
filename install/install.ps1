# Installs or updates CRMS on this computer. Started by "Install CRMS.cmd" (as administrator).
#  - Python 3.12 (installed with winget if missing), then the app's own Python environment (.venv)
#  - a "CRMS" icon on the desktop and in the Start menu
#  - on the main CRMS computer only: the "CRMS API" task, which starts the server at every boot
# Safe to run again (for example after an update): every step checks what is already there.
# -Role main|other and -Quiet skip the questions (used by the automatic test on GitHub).
param(
    [ValidateSet("", "main", "other")][string]$Role = "",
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
& "$Venv\python.exe" -m pip install --disable-pip-version-check -q -r (Join-Path $App "requirements.txt")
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
    Say "Setting up the CRMS server to start with Windows"
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$App\scripts\run_api.cmd`"" -WorkingDirectory $App
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName "CRMS API" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    & (Join-Path $App "scripts\stop_api.cmd") | Out-Null  # after an update, restart on the new code
    Start-ScheduledTask -TaskName "CRMS API"
    Write-Host "The CRMS server starts now and at every boot (log: $App\logs\api.log)."
}

Say "Done"
Write-Host "Open CRMS from the CRMS icon on the desktop. The first time, it asks a few setup questions."
if (-not $Quiet) {
    [System.Windows.Forms.MessageBox]::Show("CRMS is installed.`n`nOpen it from the CRMS icon on the desktop. The first time, it asks a few setup questions.", "Install CRMS", "OK", "Information") | Out-Null
    Start-Process -FilePath "$Venv\pythonw.exe" -ArgumentList "crms_desktop_app.py" -WorkingDirectory $App
}
