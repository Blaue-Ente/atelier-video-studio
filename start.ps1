$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Get-PythonVersion([string]$Exe) {
    try {
        $ver = & $Exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0) { return "$ver".Trim() }
    } catch { }
    return ""
}

function Test-SupportedPython([string]$Ver) {
    return @("3.10", "3.11", "3.12") -contains $Ver
}

function Find-Python312 {
    $candidates = @()
    foreach ($ver in @("3.12", "3.11", "3.10")) {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) {
            try {
                $exe = & py "-$ver" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $exe) { $candidates += $exe.Trim() }
            } catch { }
        }
        $named = Get-Command "python$ver" -ErrorAction SilentlyContinue
        if ($named) { $candidates += $named.Source }
    }
    foreach ($name in @("py", "python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $candidates += $cmd.Source }
    }
    foreach ($exe in $candidates) {
        $ver = Get-PythonVersion $exe
        if (Test-SupportedPython $ver) { return $exe }
        if ($ver) {
            Write-Host "Skipping $exe ($ver). Atelier needs Python 3.10–3.12 (Kokoro does not install on 3.13+)."
        }
    }
    return $null
}

function Test-EspeakNg {
    if (Get-Command espeak-ng -ErrorAction SilentlyContinue) { return $true }
    $pf86 = ${env:ProgramFiles(x86)}
    $paths = @(
        (Join-Path $env:ProgramFiles "eSpeak NG\espeak-ng.exe")
    )
    if ($pf86) {
        $paths += (Join-Path $pf86 "eSpeak NG\espeak-ng.exe")
    }
    foreach ($path in $paths) {
        if ($path -and (Test-Path $path)) { return $true }
    }
    return $false
}

Write-Host "Checking Python 3.12 (Kokoro TTS does not install on 3.13+)…"
$python = Find-Python312
if (-not $python) {
    throw "Python 3.12 is required (3.10 or 3.11 also work). Do not use 3.13+. Install from https://www.python.org/downloads/"
}
Write-Host "Using $python ($(Get-PythonVersion $python))"

if (-not (Test-EspeakNg)) {
    Write-Host "WARNING: espeak-ng was not found. Kokoro needs eSpeak NG:"
    Write-Host "  https://github.com/espeak-ng/espeak-ng/releases"
    Write-Host "  or: choco install espeak"
}

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtualenv…"
    & $python -m venv .venv
}

$venvPython = Join-Path ".venv" "Scripts\python.exe"
$venvVer = Get-PythonVersion $venvPython
if (-not (Test-SupportedPython $venvVer)) {
    throw "Existing .venv is Python $venvVer. Delete it and re-run with Python 3.12 (not 3.13+)."
}
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r requirements.txt

if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Wrote .env from .env.example — add OPENROUTER_API_KEY before generating."
}

# First start on this machine: check the hardware and offer the best local tools (once).
& $venvPython -m app onboard --first-run

$hostName = if ($env:ATELIER_HOST) { $env:ATELIER_HOST } else { "127.0.0.1" }
$port = if ($env:ATELIER_PORT) { $env:ATELIER_PORT } else { "8765" }
$extra = @()
if ($args -contains "--no-browser") { $extra += "--no-browser" }

Write-Host "Starting Atelier at http://${hostName}:${port}/"
& $venvPython -m app serve --host $hostName --port $port @extra
