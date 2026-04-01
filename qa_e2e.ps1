$ErrorActionPreference = 'Stop'
param(
    [string]$BaseUrl = 'http://localhost:8000'
)
$base = $BaseUrl.TrimEnd('/')

function Invoke-JsonRequest {
    param(
        [string]$Method,
        [string]$Url,
        [object]$Body = $null,
        [int]$TimeoutSec = 300
    )
    try {
        if ($null -ne $Body) {
            $json = $Body | ConvertTo-Json -Depth 10
            $resp = Invoke-RestMethod -Method $Method -Uri $Url -ContentType 'application/json' -Body $json -TimeoutSec $TimeoutSec
        } else {
            $resp = Invoke-RestMethod -Method $Method -Uri $Url -TimeoutSec $TimeoutSec
        }
        return [pscustomobject]@{ ok = $true; status = 200; body = $resp }
    }
    catch {
        $status = 0
        $msg = $_.Exception.Message
        if ($_.Exception.Response) {
            $status = [int]$_.Exception.Response.StatusCode
            try {
                $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
                $msg = $reader.ReadToEnd()
            } catch {}
        }
        return [pscustomobject]@{ ok = $false; status = $status; body = $msg }
    }
}

function Run-All-With-Retry {
    param(
        [string]$Url,
        [string]$Goal,
        [int]$MaxAttempts = 10
    )

    $last = $null
    for ($a = 1; $a -le $MaxAttempts; $a++) {
        $start = Invoke-JsonRequest -Method 'POST' -Url "$base/start_task" -Body @{ url = $Url; goal = $Goal } -TimeoutSec 120
        if (-not $start.ok) {
            $last = [pscustomobject]@{ attempt = $a; phase = 'start_task'; status = $start.status; detail = $start.body }
            continue
        }

        $taskId = $start.body.task_id
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $run = Invoke-JsonRequest -Method 'POST' -Url "$base/run_all?task_id=$taskId" -TimeoutSec 360
        $sw.Stop()

        if ($run.ok) {
            return [pscustomobject]@{
                ok = $true
                attempt = $a
                task_id = $taskId
                response_ms = [int]$sw.Elapsed.TotalMilliseconds
                run_all = $run.body
            }
        }

        $detailText = [string]$run.body
        if ($run.status -eq 404 -and $detailText -like '*Task not found*') {
            $last = [pscustomobject]@{ attempt = $a; phase = 'run_all'; status = $run.status; detail = $detailText }
            Start-Sleep -Milliseconds 300
            continue
        }

        return [pscustomobject]@{
            ok = $false
            attempt = $a
            task_id = $taskId
            response_ms = [int]$sw.Elapsed.TotalMilliseconds
            status = $run.status
            detail = $detailText
        }
    }

    return [pscustomobject]@{ ok = $false; error = 'Task not found across retries'; last = $last }
}

$healthSw = [System.Diagnostics.Stopwatch]::StartNew()
$health = Invoke-JsonRequest -Method 'GET' -Url "$base/health" -TimeoutSec 60
$healthSw.Stop()

$happy = Run-All-With-Retry -Url 'https://quotes.toscrape.com' -Goal 'Extract the first three quotes and their authors' -MaxAttempts 12
$happyResults = $null
if ($happy.ok) {
    $happyResults = Invoke-JsonRequest -Method 'GET' -Url "$base/results?task_id=$($happy.task_id)&fmt=json" -TimeoutSec 120
}

$impossible = Run-All-With-Retry -Url 'https://example.com' -Goal 'Find the login form and submit credentials' -MaxAttempts 12

$expectedAuthors = @('Albert Einstein', 'J.K. Rowling', 'Albert Einstein')
$actualAuthors = @()
if ($happyResults -and $happyResults.ok -and $happyResults.body.records) {
    $actualAuthors = @($happyResults.body.records | Select-Object -First 3 | ForEach-Object { $_.author })
}
$matches = 0
for ($i = 0; $i -lt [Math]::Min(3, $actualAuthors.Count); $i++) {
    if ($actualAuthors[$i] -eq $expectedAuthors[$i]) { $matches++ }
}

$report = [pscustomobject]@{
    health = [pscustomobject]@{ ok = $health.ok; status = $health.status; body = $health.body; response_ms = [int]$healthSw.Elapsed.TotalMilliseconds }
    happy = $happy
    happy_results = $happyResults
    impossible = $impossible
    performance = [pscustomobject]@{
        happy_steps_taken = if ($happy.ok) { $happy.run_all.step } else { $null }
        happy_response_ms = if ($happy.ok) { $happy.response_ms } else { $null }
        impossible_response_ms = if ($impossible.ok) { $impossible.response_ms } else { $null }
    }
    extraction_accuracy = [pscustomobject]@{
        expected_authors = $expectedAuthors
        actual_authors = $actualAuthors
        author_position_match = "$matches/3"
    }
}

$report | ConvertTo-Json -Depth 12 | Out-File -FilePath '.\qa_report.json' -Encoding utf8
Write-Output 'QA_REPORT_WRITTEN=qa_report.json'
Get-Content '.\qa_report.json'
