# Removes RepForge (started from Settings > Apps). Asks before deleting your settings.
$ErrorActionPreference = 'Continue'
$Dest = Join-Path $env:LOCALAPPDATA 'RepForge'
Write-Host "=== Uninstall RepForge ===" -ForegroundColor Cyan
try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/ping' -UseBasicParsing -TimeoutSec 2
    if ($r.Content -match 'repforge') {
        Write-Host "RepForge is running. Click Quit in its browser tab first." -ForegroundColor Red
        Read-Host "Press Enter to close" | Out-Null; exit 1
    }
} catch { }
foreach ($lnk in @((Join-Path ([Environment]::GetFolderPath('Programs')) 'RepForge.lnk'),
                   (Join-Path ([Environment]::GetFolderPath('Desktop')) 'RepForge.lnk'))) {
    if (Test-Path $lnk) { Remove-Item $lnk -Force }
}
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\RepForge' -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
Write-Host "Removed RepForge and its shortcuts."
$cfg = Join-Path $env:USERPROFILE '.repforge'
if (Test-Path $cfg) {
    $a = Read-Host "Also delete your RepForge settings and log ($cfg)? [y/N]"
    if ($a -match '^[yY]') { Remove-Item $cfg -Recurse -Force; Write-Host "Settings deleted." } else { Write-Host "Settings kept." }
}
Write-Host "Done."
Read-Host "Press Enter to close" | Out-Null
