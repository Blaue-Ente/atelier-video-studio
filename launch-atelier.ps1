# Starts Atelier in the background and opens it in the browser.
# ComfyUI is started automatically by Atelier when you generate an image.
# Usage: .\launch-atelier.ps1          (start and open)
#        .\launch-atelier.ps1 -Stop    (stop Atelier and ComfyUI)
param([switch]$Stop)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$atelierPort = if ($env:ATELIER_PORT) { $env:ATELIER_PORT } else { "8765" }
$comfyPort = if ($env:COMFYUI_PORT) { $env:COMFYUI_PORT } else { "8188" }
$url = "http://127.0.0.1:${atelierPort}/"
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$dataDir = Join-Path $PSScriptRoot "data"

function Get-ListenerPid([string]$Port) {
    $conn = Get-NetTCPConnection -LocalPort ([int]$Port) -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) { return $conn.OwningProcess }
    return $null
}

if ($Stop) {
    foreach ($port in @($atelierPort, $comfyPort)) {
        $pid_ = Get-ListenerPid $port
        if ($pid_) {
            Stop-Process -Id $pid_ -Force
            Write-Host "Stopped the process on port $port."
        }
    }
    exit 0
}

if (-not (Test-Path $venvPython)) {
    Write-Host "Atelier is not set up yet. Run start.ps1 once first."
    Read-Host "Press Enter to close"
    exit 1
}

if (-not (Get-ListenerPid $atelierPort)) {
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
    $log = Join-Path $dataDir "atelier-server.log"
    Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "app", "serve", "--host", "127.0.0.1", "--port", $atelierPort, "--no-browser") `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden `
        -RedirectStandardOutput $log -RedirectStandardError (Join-Path $dataDir "atelier-server.err.log")
}

$ready = $false
for ($i = 0; $i -lt 40; $i++) {
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
    Start-Sleep -Milliseconds 500
}

if (-not $ready) {
    Write-Host "Atelier did not start. See data\atelier-server.err.log."
    Read-Host "Press Enter to close"
    exit 1
}

Start-Process $url
