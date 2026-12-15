# Starts the Web Agent backend on http://127.0.0.1:8000.
# Works from the repository root or from the backend directory:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend\start.ps1
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
# Optional switches:
#   -TestPlanner  sets AI_PROVIDER=test for the deterministic offline test planner (NOT autonomous AI)
#   -SkipChecks   skips the dependency/Chromium pre-check
param(
    [switch]$TestPlanner,
    [switch]$SkipChecks
)
$ErrorActionPreference = 'Stop'
$BackendDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $BackendDir

$VenvPython = Join-Path $BackendDir '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Write-Host 'Creating backend virtual environment (.venv)...'
    $created = $false
    foreach ($candidate in @('py', 'python')) {
        if (-not $created) {
            try {
                if ($candidate -eq 'py') { & py -3.11 -m venv .venv } else { & python -m venv .venv }
                if ($LASTEXITCODE -eq 0 -and (Test-Path $VenvPython)) { $created = $true }
            } catch { }
        }
    }
    if (-not $created) { throw 'Could not create .venv. Install Python 3.11 or newer and try again.' }
}

if (-not $SkipChecks) {
    & $VenvPython -c "import fastapi, uvicorn, playwright, pydantic, dotenv, multipart" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Installing Python dependencies...'
        & $VenvPython -m pip install --disable-pip-version-check -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    }
    & $VenvPython -c "from playwright.sync_api import sync_playwright; p = sync_playwright().start(); b = p.chromium.launch(headless=True); b.close(); p.stop()" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Installing Playwright Chromium...'
        & $VenvPython -m playwright install chromium
        if ($LASTEXITCODE -ne 0) { throw 'Playwright Chromium installation failed.' }
    }
}

if (-not (Test-Path (Join-Path $BackendDir '.env'))) {
    Write-Host 'No backend\.env found. Copy backend\.env.example to backend\.env to configure an AI provider.'
}
if ($TestPlanner) {
    $env:AI_PROVIDER = 'test'
    Write-Host 'WARNING: AI_PROVIDER=test uses the deterministic DemoTestPlanner. It is not autonomous AI.' -ForegroundColor Yellow
}
if ($env:APP_HOST -and $env:APP_HOST -ne '127.0.0.1') {
    Write-Warning 'APP_HOST is set; the backend only accepts loopback addresses.'
}
if (-not $env:APP_PORT) { $env:APP_PORT = '8000' }
if ($env:APP_PORT -ne '8000') { Write-Host "Using APP_PORT=$($env:APP_PORT)." }

Write-Host 'Starting Web Agent backend on http://127.0.0.1:8000 (loopback only)...'
Write-Host 'Health check: curl.exe http://127.0.0.1:8000/api/health'
Write-Host 'Controlled demo: http://127.0.0.1:8000/demo'
& $VenvPython -m uvicorn app.main:app --host 127.0.0.1 --port 8000
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
