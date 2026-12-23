from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agent.storage.files import atomic_json
from central_server.cli import initialize_with_password
from central_server.api import create_app as create_central_app
from central_server.device_enrollment import DeviceEnrollment
from central_server.node_enrollment import NodeEnrollment
from central_server.store import CentralStore
from agent.enrollment import enroll_device
from agent.core.config import Config
from agent.sync.http import HTTPTransport
from heartbeat_node.store import NodeStore
from heartbeat_node.enrollment import NodeCertificateRenewer
from shared.revocation import client_ssl_context, persist_crl, validate_crl


def setup(tmp_path: Path):
    initialize_with_password(tmp_path, "device enrollment test admin password 42!")
    store = CentralStore(tmp_path)
    node_id = str(uuid4())
    node_token = store.create_laboratory("lab-rit", "RIT Test", node_id, 3)
    enrollment = NodeEnrollment(store)
    enrollment.initialize_ca("Isolated Device Test CA")
    lab = {**store.labs["lab-rit"], "heartbeat_hostname": "node.lab.test",
           "heartbeat_node_url": "https://node.lab.test:8201"}
    atomic_json(store._lab_dir("lab-rit") / "laboratory.json", lab)
    store.labs["lab-rit"] = lab
    devices = DeviceEnrollment(store, enrollment)
    return store, enrollment, devices, node_id, node_token


def prepare(service: DeviceEnrollment, node_id: str, code: str, *, device_id=None, request_id=None, **kw):
    return service.prepare(lab_id="lab-rit", node_id=node_id, code=code,
                           device_id=device_id or str(uuid4()), request_id=request_id or str(uuid4()),
                           hostname="test-pc", display_name=None, operating_system="linux", **kw)


def test_bounded_lab_code_is_hashed_and_exhaustion_persists_across_restart(tmp_path):
    store, enrollment, service, node_id, _ = setup(tmp_path)
    raw, public = service.issue("lab-rit", expires_hours=24, max_uses=1)
    assert raw not in service.path.read_text()
    assert public["remaining_uses"] == 1
    result = prepare(service, node_id, raw)
    service.commit(lab_id="lab-rit", node_id=node_id, device_id=result["device_id"], request_id=result["request_id"])
    recovered = DeviceEnrollment(CentralStore(tmp_path), NodeEnrollment(CentralStore(tmp_path)))
    # Re-open against one shared store instance as production does.
    store2 = CentralStore(tmp_path)
    recovered = DeviceEnrollment(store2, NodeEnrollment(store2))
    item = recovered.list_for_lab("lab-rit")[0]
    assert item["status"] == "exhausted" and item["successful_uses"] == 1
    with pytest.raises(ValueError, match="no remaining uses|expired or revoked"):
        prepare(recovered, node_id, raw)


def test_enrollment_prepare_retry_is_idempotent_after_central_restart_but_payload_mutation_is_rejected(tmp_path):
    _, _, service, node_id, _ = setup(tmp_path)
    code, _ = service.issue("lab-rit", max_uses=1)
    device_id, request_id = str(uuid4()), str(uuid4())
    first = prepare(service, node_id, code, device_id=device_id, request_id=request_id)
    recovered_store = CentralStore(tmp_path)
    service = DeviceEnrollment(recovered_store, NodeEnrollment(recovered_store))
    retry = prepare(service, node_id, code, device_id=device_id, request_id=request_id)
    assert first["device_credential"] == retry["device_credential"]
    with pytest.raises(ValueError, match="does not match"):
        service.prepare(lab_id="lab-rit", node_id=node_id, code=code, device_id=device_id,
                        request_id=request_id, hostname="renamed-pc", display_name=None,
                        operating_system="linux")


def test_authenticated_central_prepare_is_non_cacheable_and_lab_scoped(tmp_path):
    store, _, service, node_id, node_token = setup(tmp_path)
    code, _ = service.issue("lab-rit")
    body = {"schema_version": 1, "laboratory_id": "lab-rit", "node_id": node_id,
            "enrollment_code": code, "device_id": str(uuid4()), "request_id": str(uuid4()),
            "system_hostname": "pc", "display_name": None, "operating_system": "linux",
            "existing_device": False}
    from fastapi.testclient import TestClient
    with TestClient(create_central_app(tmp_path, store=store, allow_local_http_enrollment=True)) as client:
        denied = client.post("/api/v1/nodes/devices/enrollment/prepare", json=body)
        assert denied.status_code == 401
        response = client.post("/api/v1/nodes/devices/enrollment/prepare", json=body,
                               headers={"Authorization": f"Bearer {node_token}"})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store, max-age=0"
        assert response.json()["device_id"] == body["device_id"]
        body["laboratory_id"] = "other-lab"
        cross_lab = client.post("/api/v1/nodes/devices/enrollment/prepare", json=body,
                                headers={"Authorization": f"Bearer {node_token}"})
        assert cross_lab.status_code == 401


def test_single_remaining_code_use_serializes_concurrent_different_devices(tmp_path):
    _, _, service, node_id, _ = setup(tmp_path)
    code, _ = service.issue("lab-rit", max_uses=1)
    def attempt(_):
        try:
            return prepare(service, node_id, code)
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sum(result is not None for result in results) == 1


def test_retirement_revokes_central_token_but_preserves_device_history(tmp_path):
    store, _, service, node_id, _ = setup(tmp_path)
    code, _ = service.issue("lab-rit", max_uses=1)
    result = prepare(service, node_id, code)
    service.commit(lab_id="lab-rit", node_id=node_id, device_id=result["device_id"], request_id=result["request_id"])
    device_id = result["device_id"]
    device_dir = store._device_dir("lab-rit", device_id)
    device_dir.mkdir(parents=True, exist_ok=True)
    marker = device_dir / "events" / "keep.jsonl"
    marker.parent.mkdir(exist_ok=True)
    marker.write_text('{"historic":true}\n')
    outcome = service.retire("lab-rit", device_id)
    assert outcome["state"] == "retired"
    assert marker.read_text() == '{"historic":true}\n'
    assert store.devices["lab-rit"][device_id]["onboarded_at"]
    assert service.credentials["devices"][device_id]["active_token_hash"] is None
    with pytest.raises(ValueError, match="retired computer re-enrollment"):
        service.issue("lab-rit", max_uses=1, allow_existing=True, target_device_id=device_id)


def test_node_stages_credential_rotation_and_keeps_old_until_new_token_authenticates(tmp_path):
    from heartbeat_node.cli import provision
    token_path = tmp_path / "node-token"
    provision(tmp_path, "lab-rit", token_path)
    repository = NodeStore(tmp_path)
    device_id = str(uuid4())
    metadata = {"schema_version": 1, "laboratory_id": "lab-rit", "device_id": device_id,
                "system_hostname": "pc", "display_name": None, "operating_system": "linux"}
    old, new = "old-token-identity-1234567890", "new-token-identity-1234567890"
    repository.register_enrolled_device(device_id, old, metadata)
    repository.register_enrolled_device(device_id, new, metadata, replace_existing=True)
    assert repository.authenticate(device_id, old)
    assert repository.authenticate(device_id, new)
    assert repository.authenticate(device_id, old) is False
    assert repository.authenticate(device_id, new)
    assert repository.pending_credential_acks()[device_id] == hashlib.sha256(new.encode()).hexdigest()


def test_node_restart_preserves_pending_central_enrollment_commit(tmp_path):
    from heartbeat_node.cli import provision
    provision(tmp_path, "lab-rit", tmp_path / "node-token")
    node = NodeStore(tmp_path)
    device_id, request_id = str(uuid4()), str(uuid4())
    metadata = {"schema_version": 1, "laboratory_id": "lab-rit", "device_id": device_id,
                "system_hostname": "pc", "display_name": None, "operating_system": "linux"}
    node.register_enrolled_device(device_id, "device-token-for-restart-123456", metadata)
    node.mark_enrollment_pending(device_id, request_id)
    restarted = NodeStore(tmp_path)
    assert restarted.pending_enrollments() == [{"request_id": request_id, "device_id": device_id}]
    restarted.complete_enrollment_commit(request_id)
    assert NodeStore(tmp_path).pending_enrollments() == []


def test_crl_signature_freshness_and_ssl_context_fail_closed(tmp_path):
    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    ca = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
          .not_valid_after(now + timedelta(days=30)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .sign(key, hashes.SHA256()))
    crl = (x509.CertificateRevocationListBuilder().issuer_name(subject).last_update(now - timedelta(minutes=1))
           .next_update(now + timedelta(hours=1)).sign(key, hashes.SHA256()))
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    crl_pem = crl.public_bytes(serialization.Encoding.PEM)
    assert validate_crl(ca_pem, crl_pem, now=now).issuer == ca.subject
    ca_path, crl_path = tmp_path / "ca.pem", tmp_path / "crl.pem"
    ca_path.write_bytes(ca_pem)
    persist_crl(ca_path, crl_path, crl_pem, now=now)
    context = client_ssl_context(ca_path, crl_path, now=now)
    assert context.verify_flags & __import__("ssl").VERIFY_CRL_CHECK_LEAF
    stale = (x509.CertificateRevocationListBuilder().issuer_name(subject).last_update(now - timedelta(days=2))
             .next_update(now - timedelta(days=1)).sign(key, hashes.SHA256()))
    with pytest.raises(ValueError, match="stale"):
        validate_crl(ca_pem, stale.public_bytes(serialization.Encoding.PEM), now=now)
    tampered = bytearray(crl_pem); tampered[-30] = ord("A")
    with pytest.raises(ValueError):
        validate_crl(ca_pem, bytes(tampered), now=now)


def test_agent_enrollment_retries_lost_response_with_stable_identity_and_request(tmp_path):
    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Enrollment Test CA")])
    ca = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
          .not_valid_after(now + timedelta(days=10)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .sign(key, hashes.SHA256()))
    crl = (x509.CertificateRevocationListBuilder().issuer_name(subject).last_update(now - timedelta(minutes=1))
           .next_update(now + timedelta(hours=2)).sign(key, hashes.SHA256()))
    pem_ca = ca.public_bytes(serialization.Encoding.PEM).decode()
    pem_crl = crl.public_bytes(serialization.Encoding.PEM).decode()
    seen = []
    calls = 0
    def handler(request):
        nonlocal calls
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        body = json.loads(request.content)
        seen.append((body["device_id"], body["request_id"]))
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("simulated lost response", request=request)
        return httpx.Response(200, json={"schema_version": 1, "laboratory_id": "lab-rit",
            "device_id": body["device_id"], "heartbeat_node_url": "https://node.lab.test:8201",
            "device_credential": "unique-enrolled-credential-567890", "tls_ca_pem": pem_ca,
            "crl_pem": pem_crl, "central_enrollment_state": "committed"})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.ConnectError):
        enroll_device(tmp_path, laboratory_id="lab-rit", node_url="https://node.lab.test:8201",
                      code="e" * 48, client=client, hostname="test-pc")
    config = enroll_device(tmp_path, laboratory_id="lab-rit", node_url="https://node.lab.test:8201",
                           code="e" * 48, client=client, hostname="test-pc")
    assert seen[0] == seen[1]
    assert config.device_id == seen[0][0]
    state = json.loads((tmp_path / "enrollment-state.json").read_text())
    assert state["node_authentication_verified"] is True
    assert state["central_registration"] == "committed"
    assert not (tmp_path / "events.jsonl").exists()
    client.close()


def test_missing_configured_ca_blocks_network_without_blocking_local_service_construction(tmp_path):
    calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, json={"schema_version": 1})))
    config = Config(device_id=str(uuid4()), laboratory_id="lab-rit",
                    heartbeat_node_url="https://node.lab.test:8201",
                    credential_file=str(tmp_path / "credential"), system_hostname="pc",
                    tls_ca_file=str(tmp_path / "missing-ca.pem"))
    transport = HTTPTransport(config, client=client)
    with pytest.raises(ValueError, match="CA bundle is unavailable"):
        transport.send_heartbeat("linux:test-session")
    assert not calls
    client.close()


def test_central_discovery_requires_https_bound_lab_and_valid_ca():
    from agent.enrollment import discover_heartbeat
    now=datetime.now(timezone.utc)
    key=ec.generate_private_key(ec.SECP256R1())
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'isolated development root')])
    root=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
          .not_valid_after(now+timedelta(days=2)).add_extension(x509.BasicConstraints(ca=True,path_length=0),True)
          .sign(key,hashes.SHA256()))
    pem=root.public_bytes(serialization.Encoding.PEM).decode()
    client=httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={
        'schema_version':1,'laboratory_id':'lab-rit','heartbeat_node_url':'https://node.lab.test:8201',
        'tls_ca_pem':pem,'certificate_expires_at':(now+timedelta(days=3)).isoformat()})))
    assert discover_heartbeat('https://central.lab.test','lab-rit',client=client)==('https://node.lab.test:8201',pem.encode())
    with pytest.raises(ValueError): discover_heartbeat('http://central.lab.test','lab-rit',client=client)
    with pytest.raises(ValueError): discover_heartbeat('https://central.lab.test','other-lab',client=httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'schema_version':1,'laboratory_id':'lab-rit','heartbeat_node_url':'https://node.lab.test:8201','tls_ca_pem':pem}))))
    client.close()


def test_stale_cached_crl_recovers_only_from_ca_authenticated_fresh_list(tmp_path, monkeypatch):
    from agent.sync.http import HTTPTransport
    now=datetime.now(timezone.utc)
    key=ec.generate_private_key(ec.SECP256R1())
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'CRL recovery root')])
    ca=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1))
        .not_valid_after(now+timedelta(days=30)).add_extension(x509.BasicConstraints(ca=True,path_length=0),True)
        .sign(key,hashes.SHA256()))
    ca_path=tmp_path/'ca.pem'; ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    stale=(x509.CertificateRevocationListBuilder().issuer_name(subject).last_update(now-timedelta(days=2))
           .next_update(now-timedelta(days=1)).sign(key,hashes.SHA256()))
    crl_path=tmp_path/'crl.pem'; crl_path.write_bytes(stale.public_bytes(serialization.Encoding.PEM))
    fresh=(x509.CertificateRevocationListBuilder().issuer_name(subject).last_update(now-timedelta(minutes=1))
           .next_update(now+timedelta(hours=2)).sign(key,hashes.SHA256()))
    credential=tmp_path/'credential'; credential.write_text('token')
    config=Config(device_id=str(uuid4()),laboratory_id='lab-rit',heartbeat_node_url='https://node.lab.test:8201',
                  credential_file=str(credential),system_hostname='pc',tls_ca_file=str(ca_path),tls_crl_file=str(crl_path))
    transport=HTTPTransport(config)
    class Response:
        content=fresh.public_bytes(serialization.Encoding.PEM)
        def raise_for_status(self): pass
    monkeypatch.setattr('agent.sync.http.httpx.get',lambda *args,**kwargs:Response())
    transport.next_crl_refresh=0
    transport._refresh_revocation_list()
    assert b'BEGIN X509 CRL' in crl_path.read_bytes()
    assert transport.next_crl_refresh > 0
    transport.close()


def _renewal_fixture(directory: Path, expires_in: timedelta) -> tuple[datetime, Path]:
    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Renewal Test CA")])
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
          .not_valid_after(now + timedelta(days=10)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .sign(ca_key, hashes.SHA256()))
    hostname = "renewal-node.lab.test"
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + expires_in)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(ca_key, hashes.SHA256()))
    cert_path = directory / "pki" / "active.pem"
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    atomic_json(directory / "config.json", {"schema_version": 1, "tls_cert_file": str(cert_path),
                                               "heartbeat_hostname": hostname})
    return now, cert_path


def test_certificate_renewal_runs_before_expiry_and_persists_retry_backoff(tmp_path):
    now, _ = _renewal_fixture(tmp_path, timedelta(days=1))
    calls = []
    renewer = NodeCertificateRenewer(tmp_path, renew=lambda _: calls.append(True) or {"certificate_serial": "serial-new"}, now=lambda: now)
    assert renewer.tick() is True
    assert calls == [True]
    state = json.loads((tmp_path / "pki" / "renewal-state.json").read_text())
    assert state["last_certificate_serial"] == "serial-new"
    assert not renewer.tick()

    failure_dir = tmp_path / "offline-retry"
    now2, _ = _renewal_fixture(failure_dir, timedelta(hours=1))
    failed = NodeCertificateRenewer(failure_dir, renew=lambda _: (_ for _ in ()).throw(OSError("offline")), now=lambda: now2)
    assert not failed.tick()
    retry = json.loads((failure_dir / "pki" / "renewal-state.json").read_text())
    assert retry["attempts"] == 1
    assert retry["next_attempt_at"] > now2.isoformat().replace("+00:00", "Z")


def test_enrollment_rejects_wrong_lab_and_code_can_be_revoked(tmp_path):
    _, _, service, node_id, _ = setup(tmp_path)
    code, public = service.issue("lab-rit")
    assert service.revoke("lab-rit", public["code_id"])
    with pytest.raises(ValueError, match="authorized for this laboratory"):
        service.prepare(lab_id="other-lab", node_id=node_id, code=code, device_id=str(uuid4()),
                        request_id=str(uuid4()), hostname="pc", display_name=None, operating_system="linux")


def test_expired_and_revoked_device_codes_cannot_be_redeemed(tmp_path):
    _, _, service, node_id, _ = setup(tmp_path)
    expired, expired_public = service.issue("lab-rit")
    state = json.loads(service.path.read_text())
    state["codes"][expired_public["code_id"]]["expires_at"] = "2000-01-01T00:00:00Z"
    atomic_json(service.path, state)
    service = DeviceEnrollment(service.store, service.node_enrollment)
    with pytest.raises(ValueError, match="expired or revoked"):
        prepare(service, node_id, expired)

    revoked, revoked_public = service.issue("lab-rit")
    assert service.revoke("lab-rit", revoked_public["code_id"])
    with pytest.raises(ValueError, match="expired or revoked"):
        prepare(service, node_id, revoked)


def test_device_issue_rejects_invalid_bounds_and_pending_domain_migration(tmp_path):
    store, _, service, _, _ = setup(tmp_path)
    for hours, uses in [(0, 1), (721, 1), (24, 0), (24, 10001)]:
        with pytest.raises(ValueError):
            service.issue("lab-rit", expires_hours=hours, max_uses=uses)
    store.config["ingest_migration"] = {"state": "staged"}
    with pytest.raises(ValueError, match="domain migration"):
        service.issue("lab-rit")
    store.config.pop("ingest_migration")
    code, _ = service.issue("lab-rit")
    store.config["ingest_migration"] = {"state": "committing"}
    with pytest.raises(ValueError, match="domain migration"):
        prepare(service, store.labs["lab-rit"]["node_id"], code)
    with pytest.raises(ValueError, match="restricted to one existing computer"):
        service.issue("lab-rit", allow_existing=True)
