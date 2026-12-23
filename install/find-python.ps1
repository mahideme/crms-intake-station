# Finds Python 3.12 or 3.13. Used by install.ps1 and try.ps1.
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
