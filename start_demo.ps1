# Nexara — Local Demo Launcher
# Starts an authenticated local proxy to the Cloud Run service and opens the browser.
# Usage: Right-click > Run with PowerShell  (or: .\start_demo.ps1 in terminal)

$GCLOUD   = if (Get-Command gcloud -ErrorAction SilentlyContinue) { "gcloud" } `
            else { "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd" }
$SERVICE  = "agent-backend"
$REGION   = "us-central1"
$PROJECT  = "ishwar-project-490212"
$PORT     = 8080
$URL      = "http://localhost:$PORT"

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "   Nexara  —  Local Demo Proxy" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Starting authenticated proxy to Cloud Run..." -ForegroundColor Yellow
Write-Host ""

# Start the proxy in background
$job = Start-Job -ScriptBlock {
    param($gc, $svc, $reg, $proj, $port)
    & $gc run services proxy $svc `
        --region  $reg `
        --project $proj `
        --port    $port
} -ArgumentList $GCLOUD, $SERVICE, $REGION, $PROJECT, $PORT

# Wait a moment for proxy to initialise
Start-Sleep -Seconds 4

# Open browser
Start-Process $URL

Write-Host "App running at:  $URL" -ForegroundColor Green
Write-Host ""
Write-Host "Press ENTER to stop the proxy and exit."
Read-Host | Out-Null

Stop-Job  $job -ErrorAction SilentlyContinue
Remove-Job $job -ErrorAction SilentlyContinue
Write-Host "Proxy stopped." -ForegroundColor Yellow
