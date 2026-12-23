"""Capture real xterm demonstration screens under an existing Xvfb display."""
import os
import re
import subprocess
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PYTHON=os.environ.get('INSTALLER_SCREENSHOT_PYTHON','/tmp/lab-monitor-offline-venv/bin/python')
BUNDLE=os.environ.get('INSTALLER_SCREENSHOT_BUNDLE','/tmp/lab-monitor-offline-extract/lab-monitor-0.5.1')
CASES=[('welcome',100,'dark'),('menu',80,'dark'),('config',100,'light'),('enrollment',100,'dark'),('node',100,'light'),('combined',120,'dark'),('diagnostics',80,'light'),('progress',120,'dark'),('summary',120,'light'),('welcome',120,'light'),('welcome',80,'dark')]
for screen,width,theme in CASES:
    title=f'LabMonitor-{screen}-{width}-{theme}'
    env=dict(os.environ,DISPLAY=':99',LAB_MONITOR_FORCE_COLOR='1',LAB_MONITOR_THEME=theme)
    env.pop('NO_COLOR',None)
    bg='#0d141e' if theme=='dark' else '#ffffff'
    fg='#e8eff5' if theme=='dark' else '#172331'
    command=['xterm','-hold','-title',title,'-geometry',f'{width}x32','-bg',bg,'-fg',fg,'-fa','DejaVu Sans Mono','-fs','11','-e',PYTHON,'-m','installer.cli','--bundle',BUNDLE,'--demo-screen',screen]
    process=subprocess.Popen(command,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        window=None
        for _ in range(30):
            time.sleep(.1)
            tree=subprocess.check_output(['xwininfo','-root','-tree'],env=env,text=True)
            match=re.search(r'(0x[0-9a-f]+) "'+re.escape(title)+'"',tree)
            if match:
                window=match.group(1); break
        if not window: raise RuntimeError(f'xterm window missing for {title}')
        time.sleep(1.5)
        destination=ROOT/'docs'/f'installer-{screen}-{theme}-{width}.png'
        subprocess.run(['import','-window',window,str(destination)],env=env,check=True)
        print(destination)
    finally:
        process.terminate()
        try: process.wait(timeout=2)
        except subprocess.TimeoutExpired: process.kill()
