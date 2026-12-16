# AUDIO FUSION - first-time setup and start on Windows (PowerShell).
# Run from the repository folder:   powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
# Needs: Python 3.11 or 3.12 (python.org), Node.js 20+ (nodejs.org), FFmpeg and MKVToolNix.

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Need($name, $hint) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue) -and -not (Test-Path "bin\$name.exe")) {
        Write-Host "Missing: $name. $hint" -ForegroundColor Yellow
        return $false
    }
    return $true
}

$ok = $true
$ok = (Need "python" "Install Python 3.12 from python.org (tick 'Add to PATH').") -and $ok
$ok = (Need "ffmpeg" "Run: winget install Gyan.FFmpeg   (or put ffmpeg.exe and ffprobe.exe in the bin folder)") -and $ok
$ok = (Need "mkvmerge" "Run: winget install MoritzBunkus.MKVToolNix   (or put mkvmerge.exe, mkvextract.exe, mkvpropedit.exe in bin)") -and $ok
if (-not $ok) { exit 1 }

# MKVToolNix installs outside PATH by default: add its folder for this session.
$mkv = "C:\Program Files\MKVToolNix"
if ((Test-Path $mkv) -and -not (Get-Command mkvmerge -ErrorAction SilentlyContinue)) { $env:PATH += ";$mkv" }

if (-not (Test-Path ".venv")) { python -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip | Out-Null
& .\.venv\Scripts\python.exe -m pip install -e .

if (-not (Test-Path "web\dist\index.html")) {
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        Push-Location web; npm install; npm run build; Pop-Location
    } else {
        Write-Host "Node.js not found: the web UI is not built. Install Node.js 20+ and run this script again." -ForegroundColor Yellow
    }
}

Start-Process "http://127.0.0.1:8765"
& .\.venv\Scripts\fusion.exe serve --port 8765
