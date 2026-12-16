# AUDIO FUSION - stop the server started by start.ps1 (Windows).
# Double-click "Stop AUDIO FUSION.bat", or run:
#   powershell -ExecutionPolicy Bypass -File scripts\stop.ps1 [-Port 8765] [-Force]
#
# If jobs are still running it asks first (-Force skips the question). Stopped jobs show as
# "interrupted" next time and can be started again.

param([int]$Port = 8765, [switch]$Force)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$url = "http://127.0.0.1:$Port"
$pidFile = "jobs\server.pid"

if (-not $Force) {
    try {
        $jobs = Invoke-RestMethod -TimeoutSec 3 "$url/api/v1/jobs"
        $busy = @($jobs | Where-Object { $_.status -in @("running", "queued") })
        if ($busy.Count -gt 0) {
            Write-Host "$($busy.Count) job(s) still running or queued:" -ForegroundColor Yellow
            $busy | ForEach-Object { Write-Host "  - $($_.title)" }
            $answer = Read-Host "Stop anyway? They can be restarted later (y/N)"
            if ($answer -notmatch "^[yY]") { Write-Host "Not stopped."; exit 0 }
        }
    } catch { }  # server not answering: just stop the process
}

$ids = @()
if (Test-Path $pidFile) { $ids += [int](Get-Content $pidFile) }
try {
    $ids += Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop | Select-Object -ExpandProperty OwningProcess
} catch { }
$ids = $ids | Where-Object { $_ -and (Get-Process -Id $_ -ErrorAction SilentlyContinue) } | Select-Object -Unique

if (-not $ids) {
    Write-Host "AUDIO FUSION is not running."
    Remove-Item $pidFile -ErrorAction SilentlyContinue
    exit 0
}
foreach ($id in $ids) {
    # /T also stops FFmpeg and other programs the server started.
    taskkill /PID $id /T /F | Out-Null
}
Remove-Item $pidFile -ErrorAction SilentlyContinue
Write-Host "AUDIO FUSION stopped." -ForegroundColor Green
