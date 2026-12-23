"""Interactive/offline Linux installer launcher."""
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import tempfile
from pathlib import Path

from agent.core.config import load_config
from agent.diagnostics import diagnose
from installer import ui
from installer.core import compatibility, connection_checks, install, make_plan, uninstall, paths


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
    if unattended:
        if os.environ.get('LAB_MONITOR_ACCEPT') != '1':
            out.print('Unattended installation requires LAB_MONITOR_ACCEPT=1')
            return 2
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
        actions=['Upgrade existing installation' if existing else 'New installation','Run diagnostics','View configuration']
        if existing: actions.append('Uninstall')
        actions.append('Exit')
        action=ui.choose('Select an action (arrow keys, Enter)',actions)
        if action in (None,'Exit'): return 0
        if action=='Run diagnostics': ui.checks(out,diagnose(DATA)); continue
        if action=='View configuration':
            if existing:
                cfg=load_config(DATA); out.print(json.dumps({k:('[REDACTED]' if 'credential' in k else v) for k,v in cfg.to_dict().items()},indent=2))
            else: out.print('No installation found')
            continue
        if action=='Uninstall':
            if ui.confirm('Remove service and binaries? Historical data remains.',False): uninstall(bundle,dry_run=dry_run)
            continue
        while True:
            current=load_config(DATA) if existing else None
            name=ui.ask_text('Computer display name (Back: enter :back)',(current.display_name or current.system_hostname) if current else socket.gethostname())
            if name is None or name==':back': break
            lab=ui.ask_text('Laboratory ID (Back: enter :back)',current.laboratory_id if current else '')
            if lab is None or lab==':back': continue
            url=ui.ask_text('Heartbeat node HTTPS URL (Back: enter :back)',current.heartbeat_node_url if current else 'https://')
            if url is None or url==':back': continue
            ca_raw=ui.ask_text('Trusted CA PEM path (optional; Back: enter :back)',current.tls_ca_file if current and current.tls_ca_file else '')
            if ca_raw is None or ca_raw==':back': continue
            try:
                placeholder=Path(current.credential_file) if current else DATA / 'credential'
                plan=make_plan(bundle,lab=lab,url=url,credential=placeholder,name=name,device_id=identity,directory=DATA,ca_bundle=Path(ca_raw) if ca_raw else None)
                identity=plan.device_id
            except (ValueError,OSError) as exc:
                out.print(f'[red]Invalid configuration: {type(exc).__name__}[/red]'); continue
            out.print(f'Device UUID: [bold]{identity}[/bold]\nSystem hostname: {plan.system_hostname}\nLaboratory: {lab}')
            out.print('Provision this UUID on the laboratory node, then select its credential file. No shared token is used.')
            cred=ui.ask_text('Credential file path (Back: enter :back)',str(current.credential_file) if current else '')
            if cred is None or cred==':back': continue
            try: plan=make_plan(bundle,lab=lab,url=url,credential=Path(cred),name=name,device_id=identity,directory=DATA,ca_bundle=Path(ca_raw) if ca_raw else None)
            except (ValueError,OSError): out.print('[red]Invalid configuration[/red]'); continue
            if not plan.credential_file.is_file(): out.print('[red]Credential file missing[/red]'); continue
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
                return 0
            # Edit configuration returns to the wizard without changing device identity.


def demo(bundle: Path, screen: str) -> int:
    from agent.diagnostics import Check
    out=ui.console(); ui.header(out,bundle)
    out.print('[yellow]SIMULATED DEMONSTRATION — no installation performed[/yellow]')
    if screen=='menu': out.print('❯ New installation\n  Run diagnostics\n  View configuration\n  Exit')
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
    parser.add_argument('--demo-screen',choices=['welcome','menu','config','enrollment','diagnostics','progress','summary'])
    args=parser.parse_args()
    if args.demo_screen: return demo(args.bundle,args.demo_screen)
    try: return workflow(args.bundle,unattended=args.unattended,dry_run=args.dry_run)
    except KeyboardInterrupt: return 130


if __name__=='__main__': raise SystemExit(main())
