param(
    [switch]$SkipCompile
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonPath = Join-Path $ProjectRoot "venv\Scripts\python.exe"

if (-not (Test-Path $PythonPath)) {
    throw "The venv is missing. Run .\scripts\setup_venv.ps1 first."
}

$TestFiles = Get-ChildItem (Join-Path $ProjectRoot "tests") -Filter "test_*.py" | Sort-Object Name
if (-not $TestFiles) {
    throw "No tests were found in tests\."
}

Push-Location $ProjectRoot
try {
    if (-not $SkipCompile) {
        & $PythonPath -m compileall -q browzy tests evals
        if ($LASTEXITCODE -ne 0) {
            throw "Byte-compile check failed."
        }
    }

    $Failed = @()
    foreach ($TestFile in $TestFiles) {
        $Relative = "tests\" + $TestFile.Name
        & $PythonPath $TestFile.FullName
        if ($LASTEXITCODE -ne 0) {
            $Failed += $Relative
        }
    }

    if ($Failed.Count -gt 0) {
        throw ("Test failures: " + ($Failed -join ", "))
    }
    Write-Host "All offline checks passed."
}
finally {
    Pop-Location
}
