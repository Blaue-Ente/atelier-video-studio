# Creates an "Atelier" shortcut with the app icon in this folder and on the Desktop.
# Run once: right-click > Run with PowerShell, or: .\create-shortcuts.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$launcher = Join-Path $root "launch-atelier.ps1"
$icon = Join-Path $root "assets\icon\atelier.ico"

if (-not (Test-Path $launcher) -or -not (Test-Path $icon)) {
    throw "launch-atelier.ps1 or assets\icon\atelier.ico is missing."
}

$shell = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path $root "Atelier.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "Atelier.lnk")
)

foreach ($path in $targets) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe")
    $shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
    $shortcut.WorkingDirectory = $root
    $shortcut.IconLocation = "$icon,0"
    $shortcut.Description = "Atelier - local AI video and image studio"
    $shortcut.Save()
    Write-Host "Created $path"
}
