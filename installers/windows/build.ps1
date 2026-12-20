$ErrorActionPreference = 'Stop'
if ([Environment]::Is64BitOperatingSystem -ne $true -or [Environment]::Is64BitProcess -ne $true) { throw '64-bit Windows required' }
py -3.12 -m venv .build-venv
$python = Join-Path $PWD '.build-venv\Scripts\python.exe'
& $python -m pip install --upgrade pip
& $python -m pip install '.[windows]' 'pyinstaller>=6,<7'
& $python -m PyInstaller --noconfirm installers\windows\lab-monitor-cli.spec
& $python -m PyInstaller --noconfirm installers\windows\lab-monitor-service.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
Write-Host 'Build both onedir folders into the installer with Inno Setup 6.'
