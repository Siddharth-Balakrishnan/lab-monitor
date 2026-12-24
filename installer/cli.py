"""Interactive/offline Linux installer launcher."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import socket
import tempfile
import stat
import subprocess
from pathlib import Path

from agent.core.config import load_config
from agent.diagnostics import diagnose
from installer import ui
from installer.core import compatibility, connection_checks, install, install_node, make_plan, uninstall, uninstall_node, paths


def _read_code_file(raw_path: str | None) -> tuple[Path, str]:
    if not raw_path:
        raise ValueError('a protected enrollment-code file is required for unattended enrollment')
    path=Path(raw_path)
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('enrollment-code file must be a regular private file with mode 0600 or stricter')
    value=path.read_text(encoding='ascii').strip()
    if not 32 <= len(value) <= 256:
        raise ValueError('enrollment-code file is empty or malformed')
    return path,value


def _read_dashboard_password_file(raw_path: str | None) -> str:
    if not raw_path:
        raise ValueError('heartbeat installation requires LAB_MONITOR_DASHBOARD_PASSWORD_FILE')
    path = Path(raw_path)
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('dashboard password file must be a regular private file with mode 0600 or stricter')
    from central_server.admin_credentials import validate_password
    return validate_password(path.read_text(encoding='utf-8').rstrip('\n'))


def _unattended_enrollment(bundle: Path, info: dict, mode: str, *, dry_run: bool) -> int:
    lab=os.environ.get('LAB_MONITOR_LAB_ID','')
    central=os.environ.get('LAB_MONITOR_CENTRAL_URL','')
    if not lab or not central or os.environ.get('LAB_MONITOR_ACCEPT')!='1':
        raise ValueError('unattended enrollment requires LAB_MONITOR_ACCEPT=1, LAB_MONITOR_LAB_ID and LAB_MONITOR_CENTRAL_URL')
    node_code_path=node_code=None
    if mode in {'heartbeat','both'}:
        node_code_path,node_code=_read_code_file(os.environ.get('LAB_MONITOR_HEARTBEAT_CODE_FILE'))
        dashboard_password=_read_dashboard_password_file(os.environ.get('LAB_MONITOR_DASHBOARD_PASSWORD_FILE'))
        host=os.environ.get('LAB_MONITOR_HEARTBEAT_HOSTNAME') or socket.getfqdn()
        state_root=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))/'lab-monitor'/'node-enrollment'
        state_root.mkdir(mode=0o700,parents=True,exist_ok=True); state_root.chmod(0o700)
        stage=state_root/lab; stage.mkdir(mode=0o700,exist_ok=True); stage.chmod(0o700)
        from heartbeat_node.cli import provision
        from heartbeat_node.enrollment import enroll_node
        admin=stage/'pki'/'bootstrap-admin'
        provision(stage,lab,admin)
        enroll_node(stage,central_url=central,laboratory_id=lab,hostname=host,code=node_code)
        from heartbeat_node.dashboard import set_dashboard_password
        set_dashboard_password(stage, dashboard_password)
        admin.unlink(missing_ok=True)
        install_node(bundle,stage,version=info['version'],dry_run=dry_run)
        if not dry_run:
            import shutil
            shutil.rmtree(stage,ignore_errors=True); node_code_path.unlink(missing_ok=True)
    if mode in {'agent','both'}:
        device_code_path,device_code=_read_code_file(os.environ.get('LAB_MONITOR_DEVICE_CODE_FILE'))
        from agent.enrollment import discover_heartbeat,enroll_device
        node_url,ca_pem=discover_heartbeat(central,lab)
        state_root=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))/'lab-monitor'/'device-enrollment'
        state_root.mkdir(mode=0o700,parents=True,exist_ok=True); state_root.chmod(0o700)
        stage=state_root/lab; stage.mkdir(mode=0o700,exist_ok=True); stage.chmod(0o700)
        ca_file=stage/'node-ca.pem'; ca_file.write_bytes(ca_pem); ca_file.chmod(0o600)
        name=os.environ.get('LAB_MONITOR_DISPLAY_NAME') or socket.gethostname()
        config=enroll_device(stage,laboratory_id=lab,node_url=node_url,code=device_code,display_name=name,ca_bundle=ca_file)
        plan=make_plan(bundle,lab=lab,url=node_url,credential=stage/'device-token',name=name,device_id=config.device_id,directory=paths()[0],ca_bundle=ca_file)
        checks=connection_checks(plan,scratch=stage/'diagnostics')
        if any(item.status=='FAIL' and item.name not in {'dns','tcp','tls','node_health'} for item in checks):
            raise RuntimeError('unattended device authentication or local diagnostic checks failed')
        install(plan,unattended=True,dry_run=dry_run)
        if not dry_run:
            import shutil
            shutil.rmtree(stage,ignore_errors=True); device_code_path.unlink(missing_ok=True)
    return 0


def workflow(bundle: Path, *, unattended: bool = False, dry_run: bool = False) -> int:
    DATA = paths()[0]
    out=ui.console()
    ui.header(out,bundle,plain=not out.is_terminal)
    info = json.loads((bundle / 'release-info.json').read_text())
    expected = 'macos-intel' if platform.system() == 'Darwin' else 'linux-x64'
    if info.get('platform') != expected:
        out.print('Bundle platform does not match this computer')
        return 2
    out.print('Release version: ' + info['version'])
    checks=compatibility()
    ui.checks(out,checks)
    if any(item.status=='FAIL' for item in checks): return 2
    existing=(DATA/'config.json').exists()
    agent_service_registered=False
    try:
        agent_service_registered=subprocess.run(['systemctl','is-enabled','--quiet','lab-monitor.service'],timeout=3,check=False).returncode==0
    except (OSError,subprocess.TimeoutExpired):
        pass
    existing=existing or agent_service_registered or Path('/etc/systemd/system/lab-monitor.service').exists()
    if unattended:
        if os.environ.get('LAB_MONITOR_ACCEPT') != '1':
            out.print('Unattended installation requires LAB_MONITOR_ACCEPT=1')
            return 2
        mode=os.environ.get('LAB_MONITOR_MODE')
        if mode:
            if mode not in {'agent','heartbeat','both'}: raise ValueError('LAB_MONITOR_MODE must be agent, heartbeat or both')
            return _unattended_enrollment(bundle,info,mode,dry_run=dry_run)
        lab=os.environ['LAB_MONITOR_LAB_ID']; url=os.environ['LAB_MONITOR_NODE_URL']
        credential=Path(os.environ['LAB_MONITOR_CREDENTIAL_SOURCE'])
        name=os.environ.get('LAB_MONITOR_DISPLAY_NAME') or socket.gethostname()
        ca_raw=os.environ.get('LAB_MONITOR_CA_BUNDLE') or ''
        plan=make_plan(bundle,lab=lab,url=url,credential=credential,name=name,device_id=os.environ.get('LAB_MONITOR_DEVICE_ID'),directory=DATA,ca_bundle=Path(ca_raw) if ca_raw else None)
        ui.summary(out,plan)
        with tempfile.TemporaryDirectory() as scratch:
            checks=connection_checks(plan,scratch=Path(scratch))
        ui.checks(out,checks)
        if any(c.status=='FAIL' and c.name not in {'dns','tcp','tls','node_health'} for c in checks): return 1
        ui.installation_progress(out, lambda update: install(plan,unattended=True,progress=update,dry_run=dry_run))
        if not dry_run: ui.checks(out,diagnose(DATA))
        return 0
    identity=None
    while True:
        actions=['Install computer agent' if not existing else 'Upgrade computer agent']
        node_installed=Path('/var/lib/lab-monitor-node/config.json').exists()
        try:
            node_installed=node_installed or subprocess.run(['systemctl','is-enabled','--quiet','lab-monitor-node.service'],timeout=3,check=False).returncode==0
        except (OSError,subprocess.TimeoutExpired):
            pass
        node_installed=node_installed or Path('/etc/systemd/system/lab-monitor-node.service').exists()
        if platform.system() == 'Linux':
            actions.append('Upgrade heartbeat node' if node_installed else 'Install heartbeat node')
            if not existing and not node_installed: actions.append('Install both on this computer')
            if node_installed: actions.append('Uninstall heartbeat node')
        actions += ['Run diagnostics','View configuration']
        if existing: actions.append('Uninstall')
        actions.append('Exit')
        action=ui.choose('Select an action (arrow keys, Enter)',actions)
        if action in (None,'Exit'): return 0
        if action=='Run diagnostics': ui.checks(out,diagnose(DATA)); continue
        if action=='View configuration':
            if existing:
                try:
                    cfg=load_config(DATA); out.print(json.dumps({k:('[REDACTED]' if 'credential' in k else v) for k,v in cfg.to_dict().items()},indent=2))
                except OSError:
                    out.print('Configuration is restricted to the service account. Run `sudo -u lab-monitor /opt/lab-monitor/venv/bin/lab-monitor config show`; credentials remain redacted.')
            else: out.print('No installation found')
            continue
        if action=='Uninstall':
            if ui.confirm('Remove service and binaries? Historical data remains.',False): uninstall(bundle,dry_run=dry_run)
            continue
        if action=='Uninstall heartbeat node':
            if ui.confirm('Remove only the heartbeat service and binaries? Node history, identity and configuration remain.',False):
                uninstall_node(bundle,dry_run=dry_run)
            continue
        if existing and action == 'Upgrade computer agent':
            plan=Plan(info['version'],'','','','', '', DATA/'credential',bundle,upgrade=True,system=platform.system())
            if ui.confirm('Upgrade the agent while preserving identity, history and sync state?',False):
                ui.installation_progress(out,lambda update: install(plan,progress=update,dry_run=dry_run,upgrade=True))
            continue
        if action in {'Install heartbeat node','Upgrade heartbeat node','Install both on this computer'}:
            if action.startswith('Upgrade'):
                if ui.confirm('Upgrade heartbeat software while preserving node identity and queues?',False):
                    ui.installation_progress(out,lambda update: install_node(bundle,version=info['version'],progress=update,dry_run=dry_run))
                continue
            lab=ui.ask_text('Laboratory ID','')
            if not lab: continue
            central=ui.ask_text('Central HTTPS URL','https://')
            if not central: continue
            hostname=ui.ask_text('Approved heartbeat hostname',socket.getfqdn())
            if not hostname: continue
            if not ui.confirm('Node enrollment contacts the configured central HTTPS origin. Continue?',False): continue
            state_root=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))/'lab-monitor'/'node-enrollment'
            state_root.mkdir(mode=0o700,parents=True,exist_ok=True); state_root.chmod(0o700)
            stage=state_root/lab; stage.mkdir(mode=0o700,exist_ok=True); stage.chmod(0o700)
            try:
                from heartbeat_node.cli import provision
                from heartbeat_node.enrollment import enroll_node
                admin_path=stage/'pki'/'bootstrap-admin'
                provision(stage,lab,admin_path)
                code=getpass.getpass('Single-use heartbeat enrollment code (hidden): ')
                dashboard_password=getpass.getpass('Separate local heartbeat dashboard password (hidden, 12+ characters): ')
                dashboard_confirmation=getpass.getpass('Confirm local heartbeat dashboard password: ')
                if dashboard_password != dashboard_confirmation:
                    raise ValueError('dashboard passwords do not match')
                from central_server.admin_credentials import validate_password
                validate_password(dashboard_password)
                result=enroll_node(stage,central_url=central,laboratory_id=lab,hostname=hostname,code=code)
                from heartbeat_node.dashboard import set_dashboard_password
                set_dashboard_password(stage,dashboard_password)
                admin_path.unlink(missing_ok=True)
                out.print(f"Authenticated node enrollment succeeded for {result['laboratory_id']}.")
                ui.installation_progress(out,lambda update: install_node(bundle,stage,version=info['version'],progress=update,dry_run=dry_run))
            except (ValueError,OSError,RuntimeError) as exc:
                out.print(f'[red]Heartbeat installation failed: {type(exc).__name__}[/red]')
                out.print('Enrollment staging remains in a private user-state directory for safe retry; protect it as a credential store.')
                return 1
            if not dry_run:
                import shutil
                shutil.rmtree(stage,ignore_errors=True)
            if action=='Install both on this computer':
                out.print('Heartbeat service completed. Select Install computer agent to continue; the node remains independently installed.')
            continue
        while True:
            current=load_config(DATA) if existing else None
            name=ui.ask_text('Computer display name (Back: enter :back)',(current.display_name or current.system_hostname) if current else socket.gethostname())
            if name is None or name==':back': break
            lab=ui.ask_text('Laboratory ID (Back: enter :back)',current.laboratory_id if current else '')
            if lab is None or lab==':back': continue
            central=ui.ask_text('Central HTTPS URL for trusted laboratory discovery','https://')
            if central is None or central==':back': continue
            try:
                from agent.enrollment import discover_heartbeat, prepare_device_identity, enroll_device
                url, ca_pem=discover_heartbeat(central,lab)
                out.print(f'Approved heartbeat endpoint: {url}')
                identity,_=prepare_device_identity(DATA, laboratory_id=lab, node_url=url)
                out.print(f'Device UUID: {identity}\nSystem hostname: {socket.gethostname()}\nLaboratory: {lab}')
                code=getpass.getpass('Single-use device enrollment code (hidden): ')
                state_root=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))/'lab-monitor'/'device-enrollment'
                state_root.mkdir(mode=0o700,parents=True,exist_ok=True); state_root.chmod(0o700)
                scratch=state_root/lab; scratch.mkdir(mode=0o700,exist_ok=True); scratch.chmod(0o700)
                ca_file=scratch/'node-ca.pem'; ca_file.write_bytes(ca_pem); ca_file.chmod(0o600)
                enroll_device(scratch,laboratory_id=lab,node_url=url,code=code,display_name=name,ca_bundle=ca_file,hostname=socket.gethostname())
                cred= scratch/'device-token'
                ca_raw=str(ca_file)
                placeholder=Path(current.credential_file) if current else DATA / 'credential'
                plan=make_plan(bundle,lab=lab,url=url,credential=cred,name=name,device_id=identity,directory=DATA,ca_bundle=Path(ca_raw))
            except (ValueError,OSError) as exc:
                out.print(f'[red]Invalid configuration: {type(exc).__name__}[/red]'); continue
            out.print(f'Device UUID: [bold]{identity}[/bold]\nSystem hostname: {plan.system_hostname}\nLaboratory: {lab}\nEnrollment authenticated by node before installation.')
            while True:
                with tempfile.TemporaryDirectory() as scratch: results=connection_checks(plan,scratch=Path(scratch))
                ui.checks(out,results)
                choice=ui.choose('Connection test', ['Continue','Retry','Edit configuration','Cancel'])
                if choice=='Retry': continue
                if choice in (None,'Cancel'): return 0
                if choice=='Edit configuration': break
                blocking=[c for c in results if c.status=='FAIL' and c.name not in {'dns','tcp','tls','node_health'}]
                if blocking: out.print('[red]Fix local or authentication failures before installation.[/red]'); continue
                ui.summary(out,plan)
                if not ui.confirm('Install now? System changes begin after confirmation.',False): return 0
                try:
                    ui.installation_progress(out, lambda update: install(plan,progress=update,dry_run=dry_run))
                except (ValueError,RuntimeError) as exc:
                    out.print(f'[red]Installation failed: {exc}[/red]'); return 1
                if dry_run: out.print('SIMULATED DEMONSTRATION · no system changes made')
                else:
                    ui.checks(out,diagnose(DATA)); out.print('Run: lab-monitor test --verbose')
                import shutil
                if 'scratch' in locals() and not dry_run: shutil.rmtree(scratch,ignore_errors=True)
                return 0
            # Edit configuration returns to the wizard without changing device identity.


def demo(bundle: Path, screen: str) -> int:
    from agent.diagnostics import Check
    out=ui.console(); ui.header(out,bundle)
    out.print('[yellow]SIMULATED DEMONSTRATION — no installation performed[/yellow]')
    if screen=='menu': out.print('❯ Install computer agent\n  Install heartbeat node\n  Install both on this computer\n  Upgrade existing installation\n  Run diagnostics\n  View configuration\n  Uninstall (history preserved)\n  Exit')
    elif screen=='node': out.print('Heartbeat node installation preview\nLaboratory ID: lab-demo\nApproved hostname: heartbeat.example.invalid\nCentral endpoint: https://central.example.invalid\nEnrollment code: [hidden prompt]\nNode UUID/key/CSR: generated locally\nSIMULATED DEMONSTRATION — nothing enrolled or installed.')
    elif screen=='combined': out.print('Combined installation preview\n1. Enroll/install heartbeat node\n2. Verify node service\n3. Enroll/install the computer agent\nService/data identities remain independent.\nSIMULATED DEMONSTRATION — no installation performed.')
    elif screen=='config': out.print('Computer display name: lab-pc-01\nLaboratory ID: LAB-01\nHeartbeat node URL: https://node.example.invalid')
    elif screen=='enrollment': out.print('Device UUID: 00000000-0000-4000-8000-000000000001\nProvision this UUID on the laboratory node.\nCredential file: [hidden]')
    elif screen=='diagnostics': ui.checks(out,[Check('configuration','PASS','Valid'),Check('dns','WARNING','Node unreachable in this demonstration'),Check('device_auth','SKIPPED','No credential used')])
    elif screen=='progress': out.print('Installing application files\nCreating persistent directories\nRegistering native service\nStarting service\nAll stages shown are a preview; nothing was installed.')
    elif screen=='summary': out.print('Installation summary preview\nService status: not verified\nGenuine heartbeat: not verified')
    return 0


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--unattended',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--demo-screen',choices=['welcome','menu','config','enrollment','node','combined','diagnostics','progress','summary'])
    args=parser.parse_args()
    if args.demo_screen: return demo(args.bundle,args.demo_screen)
    try: return workflow(args.bundle,unattended=args.unattended,dry_run=args.dry_run)
    except KeyboardInterrupt: return 130


if __name__=='__main__': raise SystemExit(main())
