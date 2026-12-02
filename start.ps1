param(
    [int]$Port = 8000,
    [switch]$Ephemeral,
    [switch]$BackendOnly
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvScripts = Join-Path $repoRoot '.venv\Scripts'
$pythonExe = Join-Path $venvScripts 'python.exe'
$dashboardDir = Join-Path $repoRoot 'apps\dashboard'

if (-not (Test-Path $pythonExe)) {
    throw "Missing virtualenv python at $pythonExe"
}

$backendArgs = @('-m', 'asf.api.demo', '--port', "$Port")
if ($Ephemeral) {
    $backendArgs += '--ephemeral'
}

if ($BackendOnly) {
    $env:PATH = "$venvScripts;$env:PATH"
    Write-Host "Starting ASF backend on http://127.0.0.1:$Port ..."
    & $pythonExe @backendArgs
    exit $LASTEXITCODE
}

Write-Host "Starting ASF backend on http://127.0.0.1:$Port (new window)..."
$argLine = ($backendArgs -join ' ')
Start-Process -FilePath 'pwsh' -WorkingDirectory $repoRoot -ArgumentList @(
    '-NoExit',
    '-Command',
    "`$env:PATH = '$venvScripts;' + `$env:PATH; & '$pythonExe' $argLine"
)

if (-not (Test-Path (Join-Path $dashboardDir 'node_modules'))) {
    Write-Host "Installing dashboard dependencies..."
    Push-Location $dashboardDir
    try {
        npm install
    }
    finally {
        Pop-Location
    }
}

Write-Host "Starting Dashboard on http://127.0.0.1:5173 ..."
Set-Location $dashboardDir
npm run dev -- --host 127.0.0.1
