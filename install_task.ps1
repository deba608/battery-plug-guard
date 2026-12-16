# Starts the Battery Plug Guard app in the tray at every login and adds a Desktop shortcut.
$ErrorActionPreference = 'Stop'

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir 'battery_plug_app.py'

if (-not (Test-Path $script)) { throw "Missing $script" }

function Resolve-Python([string]$exe) {
    $cmd = Get-Command $exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$venvPythonw = Join-Path $dir '.venv\Scripts\pythonw.exe'
$venvPython = Join-Path $dir '.venv\Scripts\python.exe'

$python = $null
if (Test-Path $venvPythonw) { $python = $venvPythonw }
elseif (Test-Path $venvPython) { $python = $venvPython }
else { $python = Resolve-Python 'pythonw.exe' }
if (-not $python) { $python = Resolve-Python 'python.exe' }
if (-not $python) { throw 'python/pythonw not found (venv or PATH)' }

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`" --background" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

# Stop a running copy first, so the new version takes over.
Stop-ScheduledTask -TaskName 'BatteryPlugGuard' -ErrorAction SilentlyContinue

Register-ScheduledTask `
    -TaskName 'BatteryPlugGuard' `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description 'Limits battery charging with a Tapo smart plug' `
    -Force | Out-Null

$link = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Battery Plug Guard.lnk'
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$shortcut.TargetPath = $python
$shortcut.Arguments = "`"$script`""
$shortcut.WorkingDirectory = $dir
$shortcut.IconLocation = Join-Path $dir 'assets\logo.ico'
$shortcut.Save()

Write-Host 'Battery Plug Guard will start at every login.'
Write-Host "Desktop shortcut: $link"
Write-Host 'Start it now: Start-ScheduledTask -TaskName BatteryPlugGuard'
