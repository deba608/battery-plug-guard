# Builds dist\BatteryPlugGuard.exe in a clean environment and checks it.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$build = Join-Path $PSScriptRoot 'build'
$python = Join-Path $build 'venv\Scripts\python.exe'
if (-not (Test-Path $python)) { python -m venv (Join-Path $build 'venv') }
# PyInstaller is pinned so a release .exe can be rebuilt the same way later.
& $python -m pip install --quiet --disable-pip-version-check -r requirements.txt `
    pyinstaller==6.22.3 pyinstaller-hooks-contrib==2026.11
if ($LASTEXITCODE -ne 0) { throw 'Could not install the libraries' }

& $python tools\collect_licenses.py (Join-Path $build 'THIRD-PARTY-LICENSES.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not collect the licenses' }

# scapy is GPL-2.0-only, which cannot be combined with plugp100 (GPL-3.0-only) in one file.
# plugp100 lists it as a requirement but does not import it.
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --name BatteryPlugGuard `
    --icon "$PSScriptRoot\assets\logo.ico" `
    --add-data "$PSScriptRoot\assets\logo.ico;assets" `
    --add-data "$PSScriptRoot\assets\tplink-ca.pem;assets" `
    --add-data "$build\THIRD-PARTY-LICENSES.txt;." `
    --collect-submodules kasa --collect-submodules plugp100 `
    --exclude-module scapy --exclude-module kasa.cli --exclude-module asyncclick `
    --exclude-module setuptools --exclude-module plugp100.example `
    --copy-metadata python-kasa --copy-metadata plugp100 `
    --specpath $build --workpath (Join-Path $build 'work') --distpath (Join-Path $PSScriptRoot 'dist') `
    battery_plug_app.py
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
$contents = & $python -m PyInstaller.utils.cliutils.archive_viewer -r -b dist\BatteryPlugGuard.exe
if (-not ($contents -match 'plugp100')) { throw 'Could not read the contents of the .exe' }
if ($contents -match 'scapy') { throw 'scapy must not be in the .exe (license conflict)' }
Copy-Item (Join-Path $build 'THIRD-PARTY-LICENSES.txt') dist

$report = Join-Path $build 'self-test.txt'
$test = Start-Process dist\BatteryPlugGuard.exe -ArgumentList '--self-test', "`"$report`"" -Wait -PassThru
Get-Content $report
if ($test.ExitCode -ne 0) { throw 'The .exe failed its self-test' }

$hash = (Get-FileHash (Join-Path $PSScriptRoot 'dist\BatteryPlugGuard.exe') -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -Path (Join-Path $PSScriptRoot 'dist\BatteryPlugGuard.exe.sha256') `
    -Value "$hash  BatteryPlugGuard.exe" -Encoding ascii
Write-Host "SHA-256: $hash"
Write-Host 'Built dist\BatteryPlugGuard.exe'
