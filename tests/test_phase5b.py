"""Release, bootstrap, installer decisions, and terminal fallback tests."""
from __future__ import annotations

import functools
import http.server
import io
import json
import os
import subprocess
import tarfile
import threading
from pathlib import Path
from uuid import UUID

import pytest
from rich.console import Console

from agent.core.config import initialize_config
from installer.core import compatibility, make_plan, install
from installer.release import safe_extract, sha256, sign, validate_manifest, verify_artifact, verify_signature
from installer.ui import header

ROOT=Path(__file__).resolve().parents[1]


def test_compatibility_and_identity_before_enrollment(tmp_path: Path):
    bundle=tmp_path/'bundle'; bundle.mkdir(); (bundle/'release-info.json').write_text('{"version":"0.5.1"}')
    assert compatibility(system='Darwin',machine='x86_64',python_version=(3,12),service_manager=True)[0].status=='PASS'
    assert compatibility(system='Linux',machine='aarch64',python_version=(3,12),service_manager=True)[1].status=='FAIL'
    credential=tmp_path/'credential'
    plan=make_plan(bundle,lab='LAB-01',url='https://node.example.invalid',credential=credential,directory=tmp_path/'data')
    UUID(plan.device_id)
    assert not credential.exists()  # UUID exists before credential provisioning
    with pytest.raises(ValueError): make_plan(bundle,lab='../bad',url='https://node.example.invalid',credential=credential,directory=tmp_path/'data')
    credential.write_text('private-token')
    progress=[]
    install(plan,dry_run=True,progress=progress.append)
    assert progress and not (tmp_path/'data').exists()
    config=initialize_config(tmp_path/'data',laboratory_id='LAB-01',heartbeat_node_url='https://node.example.invalid',credential_file=str(credential),hostname='real-host')
    upgraded=make_plan(bundle,lab='LAB-01',url='https://node.example.invalid',credential=credential,directory=tmp_path/'data')
    assert upgraded.device_id==config.device_id and upgraded.upgrade
    with pytest.raises(ValueError): make_plan(bundle,lab='LAB-02',url='https://node.example.invalid',credential=credential,directory=tmp_path/'data')


def test_linux_installer_plan_preserves_and_forwards_explicit_ca_bundle(tmp_path: Path):
    bundle=tmp_path/'bundle'; bundle.mkdir(); (bundle/'release-info.json').write_text('{"version":"0.6.2"}')
    credential=tmp_path/'credential'; credential.write_text('test-only-token')
    ca=tmp_path/'college-root.pem'; ca.write_text('test-only-public-ca')
    data=tmp_path/'data'
    plan=make_plan(bundle,lab='rit-virtusa',url='https://172.0.2.1:8203',credential=credential,directory=data,ca_bundle=ca,system='Linux')
    assert plan.ca_bundle == ca
    script=(ROOT/'installers/linux/install.sh').read_text()
    assert 'LAB_MONITOR_CA_BUNDLE' in script
    assert 'INIT_ARGS+=(--ca-bundle /var/lib/lab-monitor/node-ca.pem)' in script
    config=initialize_config(data,laboratory_id='rit-virtusa',heartbeat_node_url=plan.heartbeat_node_url,
                             credential_file=str(credential),tls_ca_file=str(ca))
    upgraded=make_plan(bundle,lab='rit-virtusa',url=plan.heartbeat_node_url,credential=credential,directory=data,system='Linux')
    assert upgraded.device_id == config.device_id and upgraded.ca_bundle == ca


def test_logo_and_plain_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    bundle=tmp_path/'bundle'; branding=bundle/'branding'; branding.mkdir(parents=True)
    (branding/'rit-narrow-dark-truecolor.ans').write_text('\x1b[34m▀\x1b[0m\n')
    plain=io.StringIO(); header(Console(file=plain,width=40,color_system=None),bundle,plain=True)
    assert 'RIT | LAB MONITOR' in plain.getvalue()
    colored=io.StringIO(); header(Console(file=colored,width=80,force_terminal=True,color_system='truecolor'),bundle)
    assert '▀' in colored.getvalue()


def test_signature_checksum_and_safe_extract(tmp_path: Path):
    private=tmp_path/'private.pem'; public=tmp_path/'public.pem'
    subprocess.run(['openssl','genpkey','-algorithm','Ed25519','-out',str(private)],check=True,capture_output=True)
    subprocess.run(['openssl','pkey','-in',str(private),'-pubout','-out',str(public)],check=True,capture_output=True)
    artifact=tmp_path/'lab-monitor-0.5.1-linux-x64.tar.gz'
    with tarfile.open(artifact,'w:gz') as archive:
        payload=b'hello'; info=tarfile.TarInfo('lab-monitor-0.5.1/install.sh'); info.size=len(payload); archive.addfile(info,io.BytesIO(payload))
    manifest={'schema_version':1,'version':'0.5.1','artifacts':[{'name':artifact.name,'os':'linux','architecture':'x86_64','size':artifact.stat().st_size,'sha256':sha256(artifact),'url':'http://127.0.0.1/test'}]}
    path=tmp_path/'manifest.json'; path.write_text(json.dumps(manifest))
    signature=tmp_path/'signature'; sign(path,private,signature)
    verify_signature(path,signature,public)
    verify_artifact(validate_manifest(path),artifact)
    safe_extract(artifact,tmp_path/'extract')
    path.write_text(path.read_text()+' ')
    with pytest.raises(ValueError): verify_signature(path,signature,public)
    path.write_text(json.dumps(manifest))
    artifact.write_bytes(artifact.read_bytes()+b'x')
    with pytest.raises(ValueError): verify_artifact(manifest,artifact)
    invalid=tmp_path/'invalid.json'; invalid.write_text('{}')
    with pytest.raises(ValueError): validate_manifest(invalid)
    bad=tmp_path/'bad.tar.gz'
    with tarfile.open(bad,'w:gz') as archive:
        info=tarfile.TarInfo('../escape'); info.size=1; archive.addfile(info,io.BytesIO(b'x'))
    with pytest.raises(ValueError): safe_extract(bad,tmp_path/'extract')


def test_git_excludes_machine_data(tmp_path: Path):
    paths=['central-data/config.json','node-data/devices/abc/events/2026-12.jsonl','agent-data/credential','infrastructure/pilot-secrets/central/admin-token','build/fake.exe','dist/fake.whl']
    result=subprocess.run(['git','check-ignore','--stdin'],input='\n'.join(paths)+'\n',cwd=ROOT,text=True,capture_output=True,check=True)
    assert set(result.stdout.splitlines())==set(paths)


def test_signed_curl_to_sh_bootstrap_fixture(tmp_path: Path):
    private=tmp_path/'dev.key'; public=tmp_path/'dev.pub'
    subprocess.run(['openssl','genpkey','-algorithm','Ed25519','-out',str(private)],check=True,capture_output=True)
    subprocess.run(['openssl','pkey','-in',str(private),'-pubout','-out',str(public)],check=True,capture_output=True)
    release=tmp_path/'releases'/'0.5.1'; release.mkdir(parents=True)
    artifact=release/'lab-monitor-0.5.1-linux-x64.tar.gz'
    with tarfile.open(artifact,'w:gz') as archive:
        payload=b'#!/bin/sh\necho VERIFIED_FIXTURE_LAUNCHED\n'; info=tarfile.TarInfo('lab-monitor-0.5.1/install.sh'); info.size=len(payload); info.mode=0o755; archive.addfile(info,io.BytesIO(payload))
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self,*args): pass
    handler=functools.partial(Quiet,directory=str(tmp_path))
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    manifest={'schema_version':1,'version':'0.5.1','artifacts':[{'name':artifact.name,'os':'linux','architecture':'x86_64','size':artifact.stat().st_size,'sha256':sha256(artifact),'url':base+'/releases/0.5.1/'+artifact.name}]}
    (release/'manifest.json').write_text(json.dumps(manifest)); sign(release/'manifest.json',private,release/'release-signature')
    stable={'schema_version':1,'version':'0.5.1','manifest_url':base+'/releases/0.5.1/manifest.json','manifest_signature_url':base+'/releases/0.5.1/release-signature'}
    (tmp_path/'releases'/'stable.json').write_text(json.dumps(stable)); sign(tmp_path/'releases'/'stable.json',private,tmp_path/'releases'/'stable.json.sig')
    (tmp_path/'install.sh').write_bytes((ROOT/'distribution/install.sh').read_bytes())
    env=dict(os.environ,LAB_MONITOR_BASE_URL=base,LAB_MONITOR_TRUSTED_KEY_FILE=str(public),LAB_MONITOR_UNATTENDED='1')
    try:
        command=f'curl -fsSL {base}/install.sh | sh'
        ok=subprocess.run(['sh','-c',command],env=env,text=True,capture_output=True,timeout=30)
        assert ok.returncode==0,ok.stderr
        assert 'VERIFIED_FIXTURE_LAUNCHED' in ok.stdout
        assert 'Python 3.12 is required before installation' not in ok.stderr
        (release/'release-signature').write_bytes(b'invalid')
        bad=subprocess.run(['sh','-c',command],env=env,text=True,capture_output=True,timeout=30)
        assert bad.returncode!=0 and 'signature' in bad.stderr.lower()
    finally:
        server.shutdown(); server.server_close()


def test_dashboard_known_time_segments_are_nonshrinking_and_theme_colored():
    css=(ROOT/'central_server/dashboard_assets/static/dashboard.css').read_text()
    assert '.known-time-bar>.known-time-on,.known-time-bar>.known-time-off{display:block;flex:0 0 auto;min-width:0;height:100%}' in css
    assert '.known-time-bar>.known-time-on{background-color:var(--power-on)}' in css
    assert '.known-time-bar>.known-time-off{background-color:var(--power-off)}' in css


def test_unattended_enrollment_requires_private_code_file_and_never_echoes(tmp_path):
    from installer.cli import _read_code_file
    code=tmp_path/'code'; code.write_text('c'*48); code.chmod(0o600)
    path,value=_read_code_file(str(code))
    assert path==code and value=='c'*48
    code.chmod(0o644)
    with pytest.raises(ValueError,match='private file') as error:
        _read_code_file(str(code))
    assert 'c'*48 not in str(error.value)


def test_upgrade_mode_does_not_require_readable_service_owned_credential(tmp_path):
    from installer.core import Plan, install
    bundle=tmp_path/'bundle'; bundle.mkdir()
    plan=Plan('0.6.7','','','','','',tmp_path/'unreadable-credential',bundle,upgrade=True)
    install(plan,upgrade=True,dry_run=True)
    assert not (tmp_path/'unreadable-credential').exists()


def test_unattended_offline_dry_run_and_redaction(tmp_path: Path, monkeypatch, capsys):
    from installer.cli import workflow
    bundle=tmp_path/'bundle'; bundle.mkdir(); (bundle/'release-info.json').write_text('{"version":"0.5.1","platform":"linux-x64"}')
    credential=tmp_path/'credential'; credential.write_text('super-secret-device-value')
    monkeypatch.setenv('LAB_MONITOR_ACCEPT','1')
    monkeypatch.setenv('LAB_MONITOR_LAB_ID','LAB-01')
    monkeypatch.setenv('LAB_MONITOR_NODE_URL','http://127.0.0.1:9')
    monkeypatch.setenv('LAB_MONITOR_CREDENTIAL_SOURCE',str(credential))
    monkeypatch.setattr('installer.cli.paths',lambda:(tmp_path/'data',tmp_path/'app'))
    enrolled_id='00000000-0000-4000-8000-000000000111'
    monkeypatch.setenv('LAB_MONITOR_DEVICE_ID',enrolled_id)
    assert workflow(bundle,unattended=True,dry_run=True)==0
    output=capsys.readouterr().out
    assert 'Dry run' in output and enrolled_id in output and 'super-secret-device-value' not in output


def test_interactive_plan_forwards_pre_enrolled_uuid(tmp_path: Path, monkeypatch):
    import installer.core as core
    bundle=tmp_path/'bundle'; bundle.mkdir()
    (bundle/'release-info.json').write_text('{"version":"0.6.1"}')
    credential=tmp_path/'credential'; credential.write_text('token')
    device_id='00000000-0000-4000-8000-000000000111'
    plan=make_plan(bundle,lab='LAB-LINUX',url='http://127.0.0.1:8201',credential=credential,
                   name='pilot-host',device_id=device_id,directory=tmp_path/'data')
    captured={}
    class Process:
        stdout=iter(())
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def wait(self): return 0
    def fake_popen(command, *, env, **kwargs):
        captured['command']=command; captured['env']=env
        return Process()
    monkeypatch.setattr(core.subprocess,'Popen',fake_popen)
    monkeypatch.setattr(core.os,'geteuid',lambda:0)
    core.install(plan)
    assert captured['env']['LAB_MONITOR_DEVICE_ID']==device_id
    assert captured['env']['LAB_MONITOR_CREDENTIAL_SOURCE']==str(credential)


def test_service_account_cannot_traverse_home_runtime(tmp_path: Path):
    from installer.runtime import executable_accessible_as
    home=tmp_path/'home'; private=home/'.local'/'share'/'uv'/'python'
    private.mkdir(parents=True)
    executable=private/'python3.12'; executable.write_text('#!/bin/sh\n')
    executable.chmod(0o755)
    home.chmod(0o750); (home/'.local').chmod(0o700); (home/'.local'/'share').chmod(0o700)
    assert not executable_accessible_as(executable,uid=31001,gids={31001},boundary=home)


def test_root_managed_runtime_is_accessible_to_service_account(tmp_path: Path):
    from installer.runtime import executable_accessible_as
    runtime=tmp_path/'opt'/'lab-monitor'/'runtime'/'bin'/'python3.12'
    runtime.parent.mkdir(parents=True)
    runtime.write_text('#!/bin/sh\n')
    runtime.chmod(0o755)
    for directory in (tmp_path,tmp_path/'opt',tmp_path/'opt'/'lab-monitor',runtime.parent): directory.chmod(0o755)
    assert executable_accessible_as(runtime,uid=31001,gids={31001},boundary=tmp_path)


def test_linux_installer_forwards_uuid_and_checks_runtime_before_service():
    script=ROOT/'installers/linux/install.sh'
    syntax=subprocess.run(['bash','-n',str(script)],capture_output=True,text=True)
    assert syntax.returncode==0,syntax.stderr
    text=script.read_text()
    assert 'LAB_MONITOR_DEVICE_ID' in text and 'INIT_ARGS+=(--device-id "$DEVICE_ID")' in text
    assert 'RUNTIME_CHECK="$SCRIPT_DIR/runtime/bin/python3.12"' in text
    assert 'RUNTIME=/opt/lab-monitor/runtime/bin/python3.12' in text
    assert 'runuser -u lab-monitor -- "$RUNTIME"' in text
    assert 'versions/.build-' in text and 'mv -Tf "$NEXT_LINK" /opt/lab-monitor/venv' in text
    assert 'restoring previous application version' in text
    assert 'Validating existing machine configuration without changing identity' in text
    assert 'if [[ $UPGRADE == false && -n $CA_BUNDLE ]]' in text
    assert 'Validating application as service account' in text


def test_public_download_config_is_static_only():
    config=(ROOT/'infrastructure/nginx/lab.cai-server.site.conf.example').read_text()
    assert 'autoindex off' in config and 'location / { return 404; }' in config
    assert 'location = /download/windows { return 404; }' in config
    assert 'proxy_pass' not in config
