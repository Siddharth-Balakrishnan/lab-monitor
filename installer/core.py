"""Installer decisions and privileged operations, independent of terminal UI."""
from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from agent.core.config import Config, load_config
from agent.diagnostics import Check, diagnose

DATA = Path('/var/lib/lab-monitor')
APP = Path('/opt/lab-monitor')
MAC_DATA = Path('/Library/Application Support/LabMonitor')
MAC_APP = Path('/Library/LabMonitor')


def paths(system: str | None = None) -> tuple[Path, Path]:
    return (MAC_DATA, MAC_APP) if (system or platform.system()) == 'Darwin' else (DATA, APP)


@dataclass(frozen=True)
class Plan:
    version: str
    laboratory_id: str
    heartbeat_node_url: str
    display_name: str
    system_hostname: str
    device_id: str
    credential_file: Path
    bundle: Path
    ca_bundle: Path | None = None
    upgrade: bool = False
    system: str = 'Linux'


def compatibility(*, system: str | None = None, machine: str | None = None, python_version: tuple[int, int] | None = None, service_manager: bool | None = None) -> list[Check]:
    import sys
    system = system or platform.system()
    machine = machine or platform.machine()
    python_version = python_version or sys.version_info[:2]
    service_manager = shutil.which('launchctl' if system == 'Darwin' else 'systemctl') is not None if service_manager is None else service_manager
    target_data, _ = paths(system)
    return [
        Check('operating_system', 'PASS' if system in ('Linux', 'Darwin') else 'FAIL', system, 'Linux or Intel macOS required' if system not in ('Linux', 'Darwin') else ''),
        Check('architecture', 'PASS' if machine in ('x86_64', 'AMD64') else 'FAIL', machine, 'x86-64 required' if machine not in ('x86_64','AMD64') else ''),
        Check('python_runtime', 'PASS' if python_version == (3,12) else 'FAIL', f'{python_version[0]}.{python_version[1]}', 'The bundle requires Python 3.12'),
        Check('service_manager', 'PASS' if service_manager else 'FAIL', ('launchd' if system == 'Darwin' else 'systemd') + (' available' if service_manager else ' missing')),
        Check('storage_target', 'PASS' if target_data.parent.exists() else 'WARNING', str(target_data), 'Verify persistent filesystem and permissions' if not target_data.parent.exists() else ''),
    ]


def make_plan(bundle: Path, *, lab: str, url: str, credential: Path, name: str | None = None, directory: Path | None = None, device_id: str | None = None, system: str | None = None, ca_bundle: Path | None = None) -> Plan:
    system = system or platform.system()
    directory = directory or paths(system)[0]
    version = __import__('json').loads((bundle / 'release-info.json').read_text())['version']
    existing = (directory / 'config.json').exists()
    hostname = socket.gethostname()
    if existing:
        config = load_config(directory)
        if config.laboratory_id != lab:
            raise ValueError('upgrades cannot change laboratory')
        if config.heartbeat_node_url != url:
            raise ValueError('upgrades cannot change node address automatically')
        device_id = config.device_id
        display_name = config.display_name or hostname
        credential = Path(config.credential_file)
        ca_bundle = ca_bundle or (Path(config.tls_ca_file) if config.tls_ca_file else None)
    else:
        device_id = device_id or str(uuid4())
        display_name = name or hostname
    Config.from_dict({'schema_version':1,'device_id':device_id,'laboratory_id':lab,'heartbeat_node_url':url,'credential_file':str(credential),'system_hostname':hostname,'display_name':display_name,'tls_ca_file':str(ca_bundle) if ca_bundle else None})
    return Plan(version, lab, url, display_name, hostname, device_id, credential, bundle, ca_bundle, existing, system)


def connection_checks(plan: Plan, *, scratch: Path) -> list[Check]:
    config = Config.from_dict({'schema_version':1,'device_id':plan.device_id,'laboratory_id':plan.laboratory_id,'heartbeat_node_url':plan.heartbeat_node_url,'credential_file':str(plan.credential_file),'system_hostname':plan.system_hostname,'display_name':plan.display_name,'tls_ca_file':str(plan.ca_bundle) if plan.ca_bundle else None})
    return diagnose(scratch, config=config)


def install(plan: Plan, *, unattended: bool = False, progress: Callable[[str], None] = lambda _: None, dry_run: bool = False, upgrade: bool = False) -> None:
    if not upgrade and not plan.credential_file.is_file():
        raise ValueError('credential file missing')
    if dry_run:
        progress('Dry run: no system changes made')
        return
    command = [str(plan.bundle / 'system-install.sh'), '--upgrade' if upgrade else '--unattended']
    env = dict(os.environ, LAB_MONITOR_LAB_ID=plan.laboratory_id, LAB_MONITOR_NODE_URL=plan.heartbeat_node_url,
               LAB_MONITOR_DISPLAY_NAME=plan.display_name, LAB_MONITOR_CREDENTIAL_SOURCE=str(plan.credential_file),
               LAB_MONITOR_DEVICE_ID=plan.device_id,
               LAB_MONITOR_VERSION=plan.version,
               LAB_MONITOR_WHEELHOUSE=str(plan.bundle / 'wheelhouse'), LAB_MONITOR_PACKAGE_WHEEL=f'lab-monitor[{"linux" if plan.system == "Linux" else "installer"}]=={plan.version}')
    if plan.ca_bundle:
        env['LAB_MONITOR_CA_BUNDLE'] = str(plan.ca_bundle)
    if os.geteuid() != 0:
        command = ['sudo', '--preserve-env=LAB_MONITOR_LAB_ID,LAB_MONITOR_NODE_URL,LAB_MONITOR_DISPLAY_NAME,LAB_MONITOR_DEVICE_ID,LAB_MONITOR_VERSION,LAB_MONITOR_CREDENTIAL_SOURCE,LAB_MONITOR_CA_BUNDLE,LAB_MONITOR_WHEELHOUSE,LAB_MONITOR_PACKAGE_WHEEL', *command]
    progress('Installing application and native service')
    with subprocess.Popen(command, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        assert process.stdout is not None
        for line in process.stdout:
            if line.startswith('STEP:'):
                progress(line.removeprefix('STEP:').strip())
        code = process.wait()
    if code:
        raise RuntimeError('system installer failed; existing data was preserved. Review service logs')
    progress('System installer completed')


def uninstall(bundle: Path, *, dry_run: bool = False) -> None:
    if dry_run: return
    command = [str(bundle / 'system-uninstall.sh')]
    if os.geteuid() != 0: command.insert(0, 'sudo')
    subprocess.run(command, check=True)


def install_node(bundle: Path, stage: Path | None = None, *, version: str,
                 progress: Callable[[str], None] = lambda _: None,
                 dry_run: bool = False) -> None:
    """Install or upgrade the separately owned native Linux heartbeat service."""
    if platform.system() != 'Linux':
        raise ValueError('native heartbeat installation is currently prepared only for Linux')
    if dry_run:
        progress('Dry run: no system changes made')
        return
    script = bundle / 'install-node.sh'
    if not script.is_file():
        raise ValueError('verified bundle does not contain the Linux heartbeat installer')
    env = dict(os.environ, LAB_MONITOR_WHEELHOUSE=str(bundle / 'wheelhouse'),
               LAB_MONITOR_VERSION=version)
    if stage is not None:
        env['LAB_MONITOR_NODE_STAGE_DIR'] = str(stage)
    command = [str(script)]
    if os.geteuid() != 0:
        command = ['sudo', '--preserve-env=LAB_MONITOR_WHEELHOUSE,LAB_MONITOR_VERSION,LAB_MONITOR_NODE_STAGE_DIR', *command]
    progress('Installing independent heartbeat node service')
    result = subprocess.run(command, env=env, check=False)
    if result.returncode:
        raise RuntimeError('heartbeat node installation failed; persistent node data was retained')


def uninstall_node(bundle: Path, *, dry_run: bool = False) -> None:
    if platform.system() != 'Linux':
        raise ValueError('native heartbeat removal is currently prepared only for Linux')
    if dry_run:
        return
    script = bundle / 'uninstall-node.sh'
    command = [str(script)]
    if os.geteuid() != 0:
        command.insert(0, 'sudo')
    subprocess.run(command, check=True)
