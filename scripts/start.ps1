# AUDIO FUSION - start in the background and open the browser (Windows).
# Double-click "Start AUDIO FUSION.bat" in the project folder, or run:
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 [-Port 8765] [-NoBrowser]
#
# First run: installs everything (scripts\start-local.ps1 -SetupOnly).
# Later runs: re-installs Python packages if a requirements file changed, rebuilds the web app if its
# source changed (for example after "git pull"), then starts the server hidden. Logs: jobs\server.log

param([int]$Port = 8765, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$url = "http://127.0.0.1:$Port"
New-Item -ItemType Directory -Force -Path "jobs" | Out-Null
$pidFile = "jobs\server.pid"
$log = "jobs\server.log"
$errLog = "jobs\server-error.log"

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
    $mkv = "C:\Program Files\MKVToolNix"
    if (Test-Path $mkv) { $env:Path += ";$mkv" }
}

function Test-Up {
    try { return (Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "$url/api/v1/health").StatusCode -eq 200 }
    catch { return $false }
}

function Newest($paths) {
    # Folders are searched recursively; files and wildcards only where they are (never inside .venv).
    $items = foreach ($p in $paths) {
        if (Test-Path $p -PathType Container) { Get-ChildItem -Path $p -Recurse -File -ErrorAction SilentlyContinue }
        else { Get-ChildItem -Path $p -File -ErrorAction SilentlyContinue }
    }
    if (-not $items) { return [datetime]::MinValue }
    return ($items | Measure-Object -Property LastWriteTime -Maximum).Maximum
}

if (Test-Up) {
    Write-Host "AUDIO FUSION is already running at $url" -ForegroundColor Green
    if (-not $NoBrowser) { Start-Process $url }
    exit 0
}

Refresh-Path

# First run: full setup.
if (-not (Test-Path ".venv\Scripts\fusion.exe")) {
    Write-Host "First start: setting everything up (this takes a few minutes)..." -ForegroundColor Cyan
    & "$PSScriptRoot\start-local.ps1" -SetupOnly
    Refresh-Path
}

# Python packages: reinstall when a requirements file is newer than the last install.
$stamp = ".venv\.audio-fusion-installed"
$req = Newest @("requirements*.txt", "pyproject.toml")
if (-not (Test-Path $stamp) -or (Get-Item $stamp).LastWriteTime -lt $req) {
    Write-Host "Updating Python packages..." -ForegroundColor Cyan
    & .\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
    if ($LASTEXITCODE) { throw "pip install failed" }
    Set-Content $stamp (Get-Date -Format o)
}

# Web app: rebuild when its source is newer than the build.
$built = if (Test-Path "web\dist\index.html") { (Get-Item "web\dist\index.html").LastWriteTime } else { [datetime]::MinValue }
$src = Newest @("web\src", "web\index.html", "web\package.json", "web\vite.config.ts", "web\tailwind.config.js")
if ($src -gt $built) {
    Write-Host "Building the web app..." -ForegroundColor Cyan
    Push-Location web
    try {
        if (-not (Test-Path "node_modules") -or (Get-Item "package-lock.json").LastWriteTime -gt (Get-Item "node_modules").LastWriteTime) {
            npm ci --no-audit --no-fund
            if ($LASTEXITCODE) { throw "npm ci failed" }
        }
        npm run build
        if ($LASTEXITCODE) { throw "web build failed" }
    } finally { Pop-Location }
}

Write-Host "Starting AUDIO FUSION..." -ForegroundColor Cyan
$p = Start-Process -FilePath ".venv\Scripts\fusion.exe" -ArgumentList "serve", "--port", "$Port" `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $log -RedirectStandardError $errLog
Set-Content $pidFile $p.Id

for ($i = 0; $i -lt 60; $i++) {
    if (Test-Up) {
        Write-Host "AUDIO FUSION is running at $url" -ForegroundColor Green
        Write-Host "To stop it, double-click 'Stop AUDIO FUSION.bat'."
        if (-not $NoBrowser) { Start-Process $url }
        exit 0
    }
    if ($p.HasExited) { break }
    Start-Sleep -Milliseconds 500
}
Write-Host "AUDIO FUSION did not start. Last lines of $errLog :" -ForegroundColor Red
if (Test-Path $errLog) { Get-Content $errLog -Tail 20 }
exit 1
