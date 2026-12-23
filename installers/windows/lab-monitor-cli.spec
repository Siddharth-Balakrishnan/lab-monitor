# Run from repository root on Windows x86-64 with pyinstaller installed.
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parents[1]
a = Analysis([str(root / 'agent' / 'cli.py')], pathex=[str(root)], hiddenimports=collect_submodules('win32com'), datas=[], binaries=[], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='lab-monitor', console=True)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LabMonitorCLI')
