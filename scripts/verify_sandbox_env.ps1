param(
    [switch]$NoVenv
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvScripts = Join-Path $RepoRoot ".venv\Scripts"

if (-not $NoVenv -and (Test-Path $VenvScripts)) {
    $env:PATH = "$VenvScripts;$env:PATH"
}

$PythonExe = if (-not $NoVenv -and (Test-Path (Join-Path $VenvScripts "python.exe"))) {
    Join-Path $VenvScripts "python.exe"
} else {
    "python"
}

& $PythonExe (Join-Path $PSScriptRoot "verify_sandbox_env.py")
exit $LASTEXITCODE
