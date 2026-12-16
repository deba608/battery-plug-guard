# Registers BatteryPlugGuard to start at logon using pythonw (no console window).
$ErrorActionPreference = 'Stop'

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir 'battery_plug_guard.py'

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

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName 'BatteryPlugGuard' `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description 'Keep battery 30-80% via Tapo P110 smart plug' `
    -Force | Out-Null

Write-Host "Registered task 'BatteryPlugGuard' -> $python `"$script`""
Write-Host "Test now:  Start-ScheduledTask -TaskName BatteryPlugGuard"
