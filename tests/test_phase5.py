"""Portable Windows-session and cross-platform diagnostic checks."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.cli import main as cli_main
from agent.core.config import initialize_config, load_config
from agent.core.session import AgentSession
from agent.diagnostics import diagnose
from agent.platforms.windows.boot import WindowsPowerSession
from agent.storage.files import read_json
from heartbeat_node.api import create_app
from heartbeat_node.cli import add_device, provision
from heartbeat_node.store import NodeStore


def config(tmp_path: Path):
    credential = tmp_path / 'credential'
    credential.write_text('private-device-token')
    return initialize_config(tmp_path, laboratory_id='LAB-01', heartbeat_node_url='http://localhost:8000', credential_file=str(credential), hostname='win-lab-pc')


def power(tmp_path: Path, epoch=1766102400.0, observed='2026-12-19T09:00:00Z'):
    return WindowsPowerSession(tmp_path, boot_epoch=epoch, observed_at=observed)


def test_windows_start_restart_shutdown_and_fast_startup(tmp_path: Path):
    cfg = config(tmp_path)
    first = power(tmp_path)
    session = AgentSession(tmp_path, cfg, first, clock=lambda: '2026-12-19T09:00:00Z')
    assert [e['event_type'] for e in session.start()] == ['startup']
    assert session.events()[0]['operating_system'] == 'windows'
    assert AgentSession(tmp_path,cfg,power(tmp_path)).start() == []  # service stop/restart or sleep
    assert session.confirmed_shutdown()['event_type'] == 'shutdown'
    resumed = power(tmp_path, observed='2026-12-19T12:00:00Z')
    assert resumed.boot_id() != first.boot_id()
    assert resumed.timestamp_source == 'agent_clock'
    assert [e['event_type'] for e in AgentSession(tmp_path,cfg,resumed).start()] == ['startup']
    assert AgentSession(tmp_path,cfg,power(tmp_path)).start() == []
    assert cfg.device_id == load_config(tmp_path).device_id


def test_windows_unexpected_power_loss_and_preserved_history(tmp_path: Path):
    cfg = config(tmp_path)
    old = AgentSession(tmp_path,cfg,power(tmp_path),clock=lambda:'2026-12-19T09:00:00Z')
    old.start(); old.checkpoint()
    new = AgentSession(tmp_path,cfg,power(tmp_path,epoch=1766188800.0,observed='2026-12-20T09:00:00Z'),clock=lambda:'2026-12-20T09:00:00Z')
    assert [e['event_type'] for e in new.start()] == ['unexpected_shutdown','startup']
    assert new.events()[1]['metadata']['exact_shutdown_at'] is None
    assert len(new.events()) == 3
    assert initialize_config(tmp_path,laboratory_id='LAB-01',heartbeat_node_url='http://localhost:9000',credential_file=cfg.credential_file).device_id == cfg.device_id
    assert len(new.events()) == 3


def test_diagnostics_redaction_offline_and_json(tmp_path: Path,capsys):
    cfg = config(tmp_path)
    checks = diagnose(tmp_path,network=False)
    assert {c.name:c.status for c in checks}['configuration'] == 'PASS'
    assert 'private-device-token' not in json.dumps([c.to_dict() for c in checks])
    assert cli_main(['--data-dir',str(tmp_path),'test','--json']) == 1
    output = capsys.readouterr().out
    assert 'private-device-token' not in output
    assert json.loads(output)['checks']
    assert cli_main(['--data-dir',str(tmp_path),'sync']) == 0
    assert (tmp_path/'sync-request').exists()


def test_node_diagnostic_is_authenticated_and_read_only(tmp_path: Path):
    node_dir = tmp_path/'node'; admin = tmp_path/'admin'
    provision(node_dir,'LAB-01',admin)
    device = str(uuid4()); credential=tmp_path/'device-token'
    add_device(node_dir,device,credential)
    store=NodeStore(node_dir)
    client=TestClient(create_app(node_dir,store=store))
    before=store.all_events()
    url=f'/api/v1/diagnostics/device/{device}'
    assert client.get(url,headers={'Authorization':'Bearer invalid'}).status_code == 401
    response=client.get(url,headers={'Authorization':'Bearer '+credential.read_text().strip()})
    assert response.status_code == 200
    assert response.json()['central_configured'] is False
    assert store.all_events() == before
    assert store.devices[device]['last_heartbeat_received_at'] is None


def test_invalid_config_and_missing_credential(tmp_path: Path):
    assert {c.name:c.status for c in diagnose(tmp_path,network=False)}['configuration']=='FAIL'
    cfg=config(tmp_path)
    Path(cfg.credential_file).unlink()
    assert {c.name:c.status for c in diagnose(tmp_path,network=False)}['credential']=='FAIL'


def test_diagnostic_dns_and_tcp_failures(tmp_path: Path, monkeypatch):
    config(tmp_path)
    import socket
    def bad_dns(*args, **kwargs): raise socket.gaierror('private detail')
    monkeypatch.setattr(socket,'getaddrinfo',bad_dns)
    dns={c.name:c for c in diagnose(tmp_path)}
    assert dns['dns'].status=='FAIL' and dns['tcp'].status=='SKIPPED'
    assert 'private detail' not in json.dumps([c.to_dict() for c in dns.values()])
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k: [(1,2,3,'',('localhost',8000))])
    def timeout(*args, **kwargs): raise TimeoutError('timeout')
    monkeypatch.setattr(socket,'create_connection',timeout)
    tcp={c.name:c for c in diagnose(tmp_path)}
    assert tcp['tcp'].status=='FAIL' and tcp['node_health'].status=='SKIPPED'


def test_diagnostic_auth_and_central_warning(tmp_path: Path, monkeypatch):
    cfg=config(tmp_path)
    import socket
    class Connection:
        def __enter__(self): return self
        def __exit__(self,*args): pass
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(1,2,3,'',('localhost',8000))])
    monkeypatch.setattr(socket,'create_connection',lambda *a,**k:Connection())
    def respond(request):
        if request.url.path == '/health': return httpx.Response(200,json={'status':'ok','laboratory_id':'LAB-01'})
        return httpx.Response(401,json={'detail':'unauthorized'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result={c.name:c for c in diagnose(tmp_path,client=client)}
    assert result['node_health'].status=='PASS' and result['device_auth'].status=='FAIL'
    def accepted(request):
        if request.url.path == '/health': return httpx.Response(200,json={'status':'ok','laboratory_id':'LAB-01'})
        return httpx.Response(200,json={'device_id':cfg.device_id,'laboratory_id':'LAB-01','central_configured':True,'pending_central_events':2,'last_successful_forward_at':None})
    with httpx.Client(transport=httpx.MockTransport(accepted)) as client:
        result={c.name:c for c in diagnose(tmp_path,client=client)}
    assert result['device_auth'].status=='PASS' and result['central_forwarding'].status=='WARNING'


def test_diagnostic_rejects_wrong_lab(tmp_path: Path,monkeypatch):
    config(tmp_path)
    import socket
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(1,2,3,'',('localhost',8000))])
    class Connection:
        def __enter__(self): return self
        def __exit__(self,*args): pass
    monkeypatch.setattr(socket,'create_connection',lambda *a,**k:Connection())
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'status':'ok','laboratory_id':'WRONG'}))) as client:
        result={c.name:c for c in diagnose(tmp_path,client=client)}
    assert result['node_health'].status=='FAIL'


def test_windows_transport_offline_recovery_and_sync_request(tmp_path: Path):
    from agent.sync.http import HTTPTransport
    from agent.sync.worker import NetworkWorker
    from agent.sync.state import SyncState
    cfg=config(tmp_path)
    session=AgentSession(tmp_path,cfg,power(tmp_path))
    session.start()
    class Offline:
        def send_heartbeat(self,*args): raise OSError('offline')
        def send_events(self,*args): raise OSError('offline')
    offline=NetworkWorker(tmp_path,cfg,session,Offline())
    offline.tick()
    assert len(SyncState(tmp_path/'sync-state.json').pending(session.events())) == 1
    node_dir=tmp_path/'node'; provision(node_dir,'LAB-01',tmp_path/'node-admin')
    # Bind the already configured device credential to the node without changing identity.
    from agent.storage.files import atomic_json, read_json
    from heartbeat_node.store import token_hash
    from heartbeat_node.cli import add_device
    token_file=tmp_path/'provisioned'; add_device(node_dir,cfg.device_id,token_file)
    Path(cfg.credential_file).write_text(token_file.read_text())
    node=NodeStore(node_dir)
    with TestClient(create_app(node_dir,store=node)) as client:
        transport=HTTPTransport(cfg,client=client,operating_system='windows')
        worker=NetworkWorker(tmp_path,cfg,session,transport)
        (tmp_path/'sync-request').touch()
        worker.tick()
    assert not SyncState(tmp_path/'sync-state.json').pending(session.events())
    assert len(session.events()) == 1 and len(node.all_events()) == 1
    assert node.devices[cfg.device_id]['operating_system'] == 'windows'
    assert read_json(tmp_path/'heartbeat-state.json')['power_session_id'] == session.power.boot_id()
    assert not (tmp_path/'sync-request').exists()


def test_diagnostic_tls_failure_and_storage_failure(tmp_path: Path, monkeypatch):
    cfg=config(tmp_path)
    data=cfg.to_dict(); data['heartbeat_node_url']='https://localhost:8443'
    from agent.core.config import Config
    secure=Config.from_dict(data)
    import socket, ssl
    class Connection:
        def __enter__(self): return self
        def __exit__(self,*args): pass
    class Context:
        def wrap_socket(self,*args,**kwargs): raise ssl.SSLError('certificate invalid')
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(1,2,3,'',('localhost',8443))])
    monkeypatch.setattr(socket,'create_connection',lambda *a,**k:Connection())
    monkeypatch.setattr(ssl,'create_default_context',lambda **kwargs:Context())
    result={c.name:c for c in diagnose(tmp_path,config=secure)}
    assert result['tls'].status=='FAIL' and result['device_auth'].status=='SKIPPED'
    import agent.diagnostics as module
    def blocked(*args,**kwargs): raise PermissionError('private path')
    monkeypatch.setattr(module.tempfile,'NamedTemporaryFile',blocked)
    result={c.name:c for c in diagnose(tmp_path,config=cfg,network=False)}
    assert result['storage'].status=='FAIL'
    assert 'private path' not in json.dumps([c.to_dict() for c in result.values()])


def test_explicit_ca_bundle_is_forwarded_to_httpx_and_preserved_on_upgrade(tmp_path: Path, monkeypatch):
    from agent.sync.http import HTTPTransport
    from agent.core.config import initialize_config
    ca = tmp_path / 'college-dev-ca.pem'
    ca.write_text('public certificate fixture', encoding='utf-8')
    cfg = initialize_config(tmp_path, laboratory_id='LAB-TEST', heartbeat_node_url='https://node-test.example.edu', credential_file=str(tmp_path / 'credential'), tls_ca_file=str(ca))
    captured = {}
    class Client:
        def __init__(self, **kwargs): captured.update(kwargs)
        def close(self): pass
    monkeypatch.setattr('agent.sync.http.httpx.Client', Client)
    transport = HTTPTransport(cfg)
    assert captured['verify'] == str(ca)
    transport.close()
    upgraded = initialize_config(tmp_path, laboratory_id='LAB-TEST', heartbeat_node_url='https://node-test.example.edu', credential_file=str(tmp_path / 'credential'))
    assert upgraded.device_id == cfg.device_id
    assert upgraded.tls_ca_file == str(ca)


def test_config_rejects_invalid_ca_bundle_path(tmp_path: Path):
    from agent.core.config import Config
    cfg = config(tmp_path)
    data = cfg.to_dict()
    data['tls_ca_file'] = ''
    with pytest.raises(ValueError, match='TLS CA bundle'):
        Config.from_dict(data)


def test_diagnostic_reports_missing_configured_ca_bundle(tmp_path: Path):
    from agent.core.config import Config
    cfg = config(tmp_path)
    data = cfg.to_dict()
    data['tls_ca_file'] = str(tmp_path / 'missing-root.pem')
    result = {check.name: check for check in diagnose(tmp_path, config=Config.from_dict(data), network=False)}
    assert result['tls_ca_bundle'].status == 'FAIL'


def test_windows_packaging_keeps_data_and_uses_versioned_native_artifact():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    iss = (root / 'installers/windows/LabMonitor.iss').read_text(encoding='utf-8')
    workflow = (root / '.github/workflows/windows-package.yml').read_text(encoding='utf-8')
    assert 'AppVersion' in iss and '{commonappdata}\\LabMonitor' in iss
    assert 'node-ca.pem' in iss and '--ca-bundle' in iss
    assert 'actions/upload-artifact@v4' in workflow
    assert 'Get-FileHash' in workflow and 'LabMonitorSetup-$version-x64.exe' in workflow
    assert 'LabMonitorSetup-0.5.0' not in workflow
    generator = (root / 'installers/windows/New-DeviceId.ps1').read_text(encoding='utf-8')
    assert '[Guid]::NewGuid()' in generator
    assert 'CoCreateGuid' not in iss


def test_diagnostic_service_warning(tmp_path: Path,monkeypatch):
    config(tmp_path)
    import agent.diagnostics as module
    monkeypatch.setattr(module,'service_status',lambda:False)
    result={c.name:c for c in diagnose(tmp_path,network=False)}
    assert result['service'].status=='WARNING'
