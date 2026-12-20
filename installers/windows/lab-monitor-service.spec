# Run from repository root on Windows x86-64 with pyinstaller installed.
a = Analysis(['agent/platforms/windows/service.py'], pathex=['.'], hiddenimports=['win32serviceutil', 'win32service', 'win32event', 'servicemanager', 'pythoncom', 'pywintypes'], datas=[], binaries=[], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='lab-monitor-service', console=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LabMonitorService')
