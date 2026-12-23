# Gets this folder ready and opens CRMS with sample data. Started by "Try CRMS.cmd"; needs no administrator rights.
# -Check starts everything, signs in once and stops again (used by the automatic test on GitHub).
param([switch]$Check)

$ErrorActionPreference = "Stop"
$App = Split-Path -Parent $PSScriptRoot
Set-Location $App
. (Join-Path $PSScriptRoot "find-python.ps1")

function Stop-WithMessage($text) { Write-Host ""; Write-Host $text -ForegroundColor Red; exit 1 }

$Python = Find-Python
if (-not $Python) {
    Write-Host "Installing Python 3.12 (once)..."
    try {
        winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements
    } catch {}
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $Python = Find-Python
    if (-not $Python) { Stop-WithMessage "Python 3.12 couldn't be installed. Install it from python.org/downloads, then double-click Try CRMS again." }
}

$VenvPython = Join-Path $App ".venv\Scripts\python.exe"
$Lists = "requirements.txt", "constraints.txt", "install\try-requirements.txt"
$Stamp = Join-Path $App ".venv\try-ready.txt"
$Wanted = ($Lists | ForEach-Object { (Get-FileHash (Join-Path $App $_)).Hash }) -join " "
if (-not (Test-Path $VenvPython) -or -not (Test-Path $Stamp) -or (Get-Content $Stamp -TotalCount 1) -ne $Wanted) {
    Write-Host "Getting CRMS ready. This happens once and takes a few minutes..."
    if (-not (Test-Path $VenvPython)) {
        & $Python -m venv (Join-Path $App ".venv")
        if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Couldn't create $App\.venv." }
    }
    & $VenvPython -m pip install --disable-pip-version-check -q -r requirements.txt -c constraints.txt
    if ($LASTEXITCODE -eq 0) { & $VenvPython -m pip install --disable-pip-version-check -q -r install\try-requirements.txt }
    if ($LASTEXITCODE -ne 0) { Stop-WithMessage "The download didn't finish. Check the internet connection and double-click Try CRMS again." }
    Set-Content $Stamp $Wanted
}

$More = @(if ($Check) { "--check" })  # the outer @() keeps it a list; a plain string is passed letter by letter
& $VenvPython scripts\try_crms.py @More
exit $LASTEXITCODE
