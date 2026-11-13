$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = $null
foreach ($candidate in @("py", "python", "python3")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) { throw "Python 3 is required. Install it from https://www.python.org/downloads/" }

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtualenv…"
    & $python -m venv .venv
}

$venvPython = Join-Path ".venv" "Scripts\python.exe"
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r requirements.txt

if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Wrote .env from .env.example — add OPENROUTER_API_KEY before generating."
}

$hostName = if ($env:ATELIER_HOST) { $env:ATELIER_HOST } else { "127.0.0.1" }
$port = if ($env:ATELIER_PORT) { $env:ATELIER_PORT } else { "8765" }
$extra = @()
if ($args -contains "--no-browser") { $extra += "--no-browser" }

Write-Host "Starting Atelier at http://${hostName}:${port}/"
& $venvPython -m app serve --host $hostName --port $port @extra
