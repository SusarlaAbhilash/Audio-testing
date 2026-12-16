# AUDIO FUSION - setup and start on Windows (PowerShell).
#
# Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1            # set up (first time) and start
#   powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1 -SetupOnly # only install everything
#
# Installs anything missing with winget: Python 3.12, FFmpeg, MKVToolNix, Node.js LTS.
# Then installs the Python requirements (requirements.txt) and builds the web UI.

param([switch]$SetupOnly)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
    $mkv = "C:\Program Files\MKVToolNix"
    if (Test-Path $mkv) { $env:Path += ";$mkv" }
}

function Have($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue) -or (Test-Path "bin\$name.exe")
}

function Ensure($command, $wingetId, $label) {
    if (Have $command) { return }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "$label is missing and winget is not available. Install $label manually, then run this script again."
    }
    Write-Host "Installing $label..." -ForegroundColor Cyan
    winget install --id $wingetId -e --accept-source-agreements --accept-package-agreements --silent
    Refresh-Path
    if (-not (Have $command)) {
        throw "$label was installed but '$command' is still not found. Close PowerShell, open a new one, and run this script again."
    }
}

Refresh-Path
Ensure "python"   "Python.Python.3.12"         "Python 3.12"
Ensure "ffmpeg"   "Gyan.FFmpeg"                "FFmpeg"
Ensure "mkvmerge" "MoritzBunkus.MKVToolNix"    "MKVToolNix"
Ensure "npm"      "OpenJS.NodeJS.LTS"          "Node.js"

if (-not (Test-Path ".venv")) {
    Write-Host "Creating the Python environment..." -ForegroundColor Cyan
    python -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --upgrade pip | Out-Null
Write-Host "Installing Python requirements..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt

if (-not (Test-Path "web\dist\index.html")) {
    Write-Host "Building the web app..." -ForegroundColor Cyan
    Push-Location web
    npm install --no-audit --no-fund
    npm run build
    Pop-Location
}

& .\.venv\Scripts\fusion.exe probe | Out-Null
Write-Host "Setup complete." -ForegroundColor Green
if ($SetupOnly) { exit 0 }

Start-Process "http://127.0.0.1:8765"
& .\.venv\Scripts\fusion.exe serve --port 8765
