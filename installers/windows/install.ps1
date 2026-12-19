# RepForge installer for Windows. Start it by double-clicking "Install RepForge.bat".
#
# Installs into %LOCALAPPDATA%\RepForge (no administrator rights needed), with its
# own Python environment, Start menu and desktop shortcuts, and an entry in
# Settings > Apps so it can be uninstalled. Your settings in %USERPROFILE%\.repforge are kept.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Invoke-Native([string]$exe, [string[]]$argv) {
    # Runs a program and returns its exit code. Windows PowerShell 5.1 can turn a
    # program's warnings (stderr) into fatal errors under 'Stop', so relax it here.
    $ErrorActionPreference = 'Continue'
    & $exe @argv | Out-Host
    return $LASTEXITCODE
}

function Fail($msg) { Write-Host ""; Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

$Src = $null
foreach ($d in @($Here, "$Here\..", "$Here\..\..")) {
    if (Test-Path "$d\repforge\__init__.py") { $Src = (Resolve-Path $d).Path; break }
}
if (-not $Src) { Fail "Can't find the RepForge program files next to this installer." }
$Version = (Select-String -Path "$Src\repforge\__init__.py" -Pattern '__version__ = "(.*)"').Matches[0].Groups[1].Value
$Dest = Join-Path $env:LOCALAPPDATA 'RepForge'

Write-Host "=== Installing RepForge $Version ===" -ForegroundColor Cyan
Write-Host ""

# --- 1. Python 3.9 or newer -------------------------------------------------
function Get-PythonExe([string]$exe, [string[]]$pre) {
    # Returns the full path of a working Python 3.9+, or $null.
    # (Skips the fake "python" that only opens the Microsoft Store.)
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $exe @pre -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out.Trim())) { return $out.Trim() }
    } catch { }
    return $null
}

function Find-Python {
    # Prefer versions with ready-made packages for everything RepForge uses.
    foreach ($v in @('3.13', '3.12', '3.11', '3.10', '3.9')) {
        $p = Get-PythonExe 'py' @("-$v"); if ($p) { return $p }
    }
    foreach ($v in @('313', '312', '311', '310')) {
        $p = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        if (Test-Path $p) { $q = Get-PythonExe $p @(); if ($q) { return $q } }
    }
    $p = Get-PythonExe 'py' @('-3'); if ($p) { return $p }
    $p = Get-PythonExe 'python' @(); if ($p) { return $p }
    return $null
}

$Py = Find-Python
if (-not $Py) {
    Write-Host "RepForge needs Python 3, which isn't installed on this computer."
    $a = Read-Host "Download and install Python 3.12 now (just for your user account)? [Y/n]"
    if ($a -match '^[nN]') { Fail "Install Python from https://www.python.org/downloads/ and run this installer again." }
    $installed = $false
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "Installing Python with winget..."
        Invoke-Native 'winget' @('install', '-e', '--id', 'Python.Python.3.12', '--scope', 'user', '--silent',
                                 '--accept-package-agreements', '--accept-source-agreements') | Out-Null
        $Py = Find-Python
        $installed = [bool]$Py
    }
    if (-not $installed) {
        $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
        $url = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-$arch.exe"
        $tmp = Join-Path $env:TEMP "python-3.12.10-$arch.exe"
        Write-Host "Downloading $url ..."
        try { Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing } catch { Fail "Download failed: $_" }
        Write-Host "Installing Python (about a minute)..."
        $proc = Start-Process -FilePath $tmp -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_test=0' -Wait -PassThru
        Remove-Item $tmp -ErrorAction SilentlyContinue
        if ($proc.ExitCode -ne 0) { Fail "The Python installer failed (code $($proc.ExitCode))." }
        $Py = Find-Python
    }
    if (-not $Py) { Fail "Python was installed but can't be found. Restart the computer and run this installer again." }
}
Write-Host "Using Python: $Py"

# --- 2. Don't replace the app while it is running ----------------------------
try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/ping' -UseBasicParsing -TimeoutSec 2
    if ($r.Content -match 'repforge') { Fail "RepForge is running. Click Quit in its browser tab, then run this installer again." }
} catch { }

# --- 3. Program files and Python environment ---------------------------------
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
foreach ($d in @("$Dest\app", "$Dest\venv")) { if (Test-Path $d) { Remove-Item $d -Recurse -Force } }
New-Item -ItemType Directory -Force -Path "$Dest\app" | Out-Null
Write-Host "Copying program files..."
Copy-Item "$Src\repforge" "$Dest\app\repforge" -Recurse
Copy-Item "$Src\requirements.txt" "$Dest\app\"
Get-ChildItem "$Dest\app" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Copy-Item "$Src\installers\assets\icon.ico" "$Dest\icon.ico" -Force
Copy-Item "$Src\installers\windows\uninstall.ps1" "$Dest\uninstall.ps1" -Force

Write-Host "Setting up Python packages (this can take a minute)..."
if ((Invoke-Native $Py @('-m', 'venv', "$Dest\venv")) -ne 0) { Fail "Couldn't create the Python environment." }
$pip = @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '-r', "$Dest\app\requirements.txt")
if ((Invoke-Native "$Dest\venv\Scripts\python.exe" $pip) -ne 0) { Fail "Couldn't download the Python packages. Check your internet connection and try again." }

# --- 4. Shortcuts --------------------------------------------------------------
# pythonw.exe runs without a console window; RepForge opens in the browser and
# writes its log to %USERPROFILE%\.repforge\repforge.log.
$shell = New-Object -ComObject WScript.Shell
function New-Shortcut($path) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = "$Dest\venv\Scripts\pythonw.exe"
    $s.Arguments = '-m repforge'
    $s.WorkingDirectory = "$Dest\app"
    $s.IconLocation = "$Dest\icon.ico"
    $s.Description = 'RepForge 3D printer host'
    $s.Save()
}
$startMenu = [Environment]::GetFolderPath('Programs')
$desktop = [Environment]::GetFolderPath('Desktop')
New-Shortcut (Join-Path $startMenu 'RepForge.lnk')
New-Shortcut (Join-Path $desktop 'RepForge.lnk')

# --- 5. Settings > Apps entry (for uninstalling) -------------------------------
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\RepForge'
New-Item -Path $key -Force | Out-Null
$sizeKb = [int]((Get-ChildItem $Dest -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
$props = @{
    DisplayName     = 'RepForge'
    DisplayVersion  = $Version
    Publisher       = 'RepForge'
    DisplayIcon     = "$Dest\icon.ico"
    InstallLocation = $Dest
    UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$Dest\uninstall.ps1`""
}
foreach ($k in $props.Keys) { Set-ItemProperty -Path $key -Name $k -Value $props[$k] }
Set-ItemProperty -Path $key -Name NoModify -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name NoRepair -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name EstimatedSize -Value $sizeKb -Type DWord

Write-Host ""
Write-Host "=== Done! RepForge is installed ===" -ForegroundColor Green
Write-Host "Open it from the Start menu or the desktop shortcut."
Write-Host "It opens in your web browser; use the Quit button there to close it."
Write-Host "To uninstall: Settings > Apps > RepForge."
Write-Host ""
$a = Read-Host "Start RepForge now? [Y/n]"
if ($a -notmatch '^[nN]') {
    Start-Process -FilePath "$Dest\venv\Scripts\pythonw.exe" -ArgumentList '-m', 'repforge' -WorkingDirectory "$Dest\app"
}
