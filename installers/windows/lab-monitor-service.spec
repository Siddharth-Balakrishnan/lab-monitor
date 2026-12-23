# Run from repository root on Windows x86-64 with pyinstaller installed.
from pathlib import Path

root = Path(SPECPATH).parents[1]
a = Analysis([str(root / 'agent' / 'platforms' / 'windows' / 'service.py')], pathex=[str(root)], hiddenimports=['win32serviceutil', 'win32service', 'win32event', 'servicemanager', 'pythoncom', 'pywintypes'], datas=[], binaries=[], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='lab-monitor-service', console=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LabMonitorService')
