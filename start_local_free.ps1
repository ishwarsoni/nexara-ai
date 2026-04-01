# Nexara — Local Free Launcher
# Runs the app on your machine without any cloud deployment.
# Usage:
#   .\start_local_free.ps1 -GeminiApiKey "YOUR_KEY"
#   .\start_local_free.ps1 -InstallDeps -InstallBrowser -GeminiApiKey "YOUR_KEY"

param(
    [string]$GeminiApiKey,
    [switch]$InstallDeps,
    [switch]$InstallBrowser,
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"

function Resolve-PythonExe {
    $venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        return $venvPy
    }

    if (Get-Command python -ErrorAction SilentlyContinue) {
        return "python"
    }

    throw "Python not found. Install Python 3.10+ or create .venv first."
}

$pythonExe = Resolve-PythonExe

if ([string]::IsNullOrWhiteSpace($GeminiApiKey)) {
    if ([string]::IsNullOrWhiteSpace($env:GEMINI_API_KEY)) {
        throw "Set GEMINI_API_KEY or pass -GeminiApiKey."
    }
} else {
    $env:GEMINI_API_KEY = $GeminiApiKey
}

Write-Host "Using Python: $pythonExe" -ForegroundColor Cyan

if ($InstallDeps) {
    Write-Host "Installing requirements..." -ForegroundColor Yellow
    & $pythonExe -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
}

if ($InstallBrowser) {
    Write-Host "Installing Playwright Chromium..." -ForegroundColor Yellow
    & $pythonExe -m playwright install chromium
}

Write-Host "Starting Nexara on http://localhost:$Port/ui/" -ForegroundColor Green
& $pythonExe -m uvicorn nexara.backend.main:app --host 0.0.0.0 --port $Port
