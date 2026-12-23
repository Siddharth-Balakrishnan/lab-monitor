from __future__ import annotations

import json
import re
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
import uvicorn

from central_server.api import create_app
from central_server.cli import initialize_with_password
from central_server.node_enrollment import NodeEnrollment
from central_server.store import CentralStore
from heartbeat_node.enrollment import enroll_node
from heartbeat_node.cli import provision
from heartbeat_node.api import create_app as create_node_app


def setup(tmp_path: Path):
    admin_file = tmp_path / "admin-once"
    initialize_with_password(tmp_path, "test administrator password 43!")
    store = CentralStore(tmp_path)
    store.create_laboratory("rit-virtusa", "RIT Virtusa", str(uuid4()), 11)
    enrollment = NodeEnrollment(store)
    enrollment.initialize_ca("Isolated Test CA")
    app = create_app(tmp_path, store=store, allow_local_http_enrollment=True)
    return store, app.state.node_enrollment, app


def make_csr(hostname: str = "virtusa-12.local", *, key=None, extra_extension=None, common_name=None) -> tuple[str, object]:
    key = key or ec.generate_private_key(ec.SECP256R1())
    builder = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name or hostname)]))
    builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
    if extra_extension:
        builder = builder.add_extension(extra_extension, critical=False)
    csr = builder.sign(key, hashes.SHA256())
    return csr.public_bytes(serialization.Encoding.PEM).decode(), key


def code_for(enrollment: NodeEnrollment, hostname="virtusa-12.local"):
    return enrollment.issue_code("rit-virtusa", hostname, replace=True,
                                 acknowledge_unrecovered=True)


def body(code, csr, node_id=None, request_id=None):
    return {"lab_id": "rit-virtusa", "code": code,
            "node_id": node_id or str(uuid4()), "request_id": request_id or str(uuid4()), "csr_pem": csr}


def test_single_use_enrollment_is_idempotent_and_constrained(tmp_path):
    store, service, app = setup(tmp_path)
    code, details = code_for(service)
    csr, node_key = make_csr()
    payload = body(code, csr)
    response = service.redeem(payload["lab_id"], payload["code"], payload["node_id"], payload["csr_pem"], payload["request_id"])
    replay = service.redeem(payload["lab_id"], payload["code"], payload["node_id"], payload["csr_pem"], payload["request_id"])
    assert response == replay
    assert response["node_credential"]
    assert "private" not in json.dumps(response).lower()
    cert = x509.load_pem_x509_certificate((response["certificate_pem"].split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n").encode())
    root = x509.load_pem_x509_certificate(response["ca_certificate_pem"].encode())
    assert cert.issuer == root.subject
    assert cert.public_key().public_numbers() == node_key.public_key().public_numbers()
    assert cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["virtusa-12.local"]
    assert store.authenticate_node("rit-virtusa", response["node_id"], response["node_credential"])
    recovered = CentralStore(tmp_path)
    assert recovered.labs["rit-virtusa"]["node_id"] == response["node_id"]
    assert NodeEnrollment(recovered).public_lab_state("rit-virtusa")["certificate_expires_at"] == response["certificate_expires_at"]
    assert details["state"] == "pending"


def test_enrollment_rejects_replay_wrong_lab_expired_and_revoked(tmp_path):
    _, service, _ = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = make_csr()
    with pytest.raises(ValueError, match="active laboratory"):
        service.redeem("wrong-lab", code, str(uuid4()), csr, str(uuid4()))
    node_id, request_id = str(uuid4()), str(uuid4())
    service.redeem("rit-virtusa", code, node_id, csr, request_id)
    with pytest.raises(ValueError, match="already been consumed"):
        service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))
    expired, _ = code_for(service, "expired.rit.local")
    row = next(item for item in service.codes["codes"].values() if item["code_hash"] == __import__("hashlib").sha256(expired.encode()).hexdigest())
    row["expires_at"] = "2000-01-01T00:00:00Z"
    from agent.storage.files import atomic_json
    atomic_json(service.codes_path, service.codes)
    with pytest.raises(ValueError, match="expired"):
        service.redeem("rit-virtusa", expired, str(uuid4()), make_csr("expired.rit.local")[0], str(uuid4()))
    revoked, _ = code_for(service, "revoked.rit.local")
    service.revoke_code("rit-virtusa")
    with pytest.raises(ValueError, match="invalid, revoked"):
        service.redeem("rit-virtusa", revoked, str(uuid4()), make_csr("revoked.rit.local")[0], str(uuid4()))


def test_trusted_discovery_returns_only_active_lab_endpoint_and_public_ca(tmp_path):
    store, service, app=setup(tmp_path)
    code,_=code_for(service)
    csr,_=make_csr()
    enrolled=service.redeem('rit-virtusa',code,str(uuid4()),csr,str(uuid4()))
    response=TestClient(app).get('/api/v1/labs/rit-virtusa/discovery')
    assert response.status_code==200
    assert response.headers['cache-control'].startswith('no-store')
    payload=response.json()
    assert payload['heartbeat_node_url']=='https://virtusa-12.local:8201'
    assert set(payload)=={'schema_version','laboratory_id','heartbeat_node_url','tls_ca_pem','certificate_expires_at'}
    assert enrolled['node_credential'] not in response.text
    assert 'devices' not in response.text


@pytest.mark.parametrize("factory,match", [
    (lambda: ("not a CSR", None), "malformed CSR"),
    (lambda: make_csr("other.local"), "common name"),
    (lambda: make_csr(extra_extension=x509.BasicConstraints(ca=True, path_length=0)), "only one DNS"),
    (lambda: make_csr(key=rsa.generate_private_key(public_exponent=65537, key_size=1024)), "2048..4096"),
])
def test_csr_validation_rejects_invalid_identity_extensions_and_weak_keys(tmp_path, factory, match):
    _, service, _ = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = factory()
    with pytest.raises(ValueError, match=match):
        service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))


def test_duplicate_and_concurrent_code_use_has_one_persistent_identity(tmp_path):
    store, service, _ = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = make_csr()
    node_id, request_id = str(uuid4()), str(uuid4())
    def redeem(_):
        return service.redeem("rit-virtusa", code, node_id, csr, request_id)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(redeem, range(8)))
    assert len({item["node_credential"] for item in results}) == 1
    assert store.credentials["nodes"]["rit-virtusa"]["node_id"] == node_id


def test_prepared_enrollment_recovers_after_central_restart(tmp_path, monkeypatch):
    _, service, _ = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = make_csr()
    payload = body(code, csr)
    original = service._commit_prepared
    def interrupted(*_args):
        raise OSError("simulated durable write interruption")
    monkeypatch.setattr(service, "_commit_prepared", interrupted)
    with pytest.raises(OSError):
        service.redeem(payload["lab_id"], payload["code"], payload["node_id"], payload["csr_pem"], payload["request_id"])
    recovered_store = CentralStore(tmp_path)
    recovered_service = NodeEnrollment(recovered_store)
    result = recovered_service.redeem(payload["lab_id"], payload["code"], payload["node_id"], payload["csr_pem"], payload["request_id"])
    assert recovered_store.authenticate_node("rit-virtusa", result["node_id"], result["node_credential"])
    assert recovered_service.codes["codes"][next(iter(recovered_service.codes["codes"]))]["state"] == "used"


def test_api_authentication_rate_limit_and_public_ca_are_scoped(tmp_path):
    store, service, app = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = make_csr()
    with TestClient(app) as client:
        assert client.get("/api/v1/pki/ca.pem").status_code == 200
        crl_response = client.get("/api/v1/pki/crl.pem")
        assert crl_response.status_code == 200
        from shared.revocation import validate_crl
        validate_crl(service.ca_cert_path.read_bytes(), crl_response.content)
        result = client.post("/api/v1/node-enrollment/redeem", json={"schema_version": 1, "laboratory_id": "rit-virtusa", "enrollment_code": code, "node_id": str(uuid4()), "request_id": str(uuid4()), "csr_pem": csr})
        assert result.status_code == 200, result.text
        assert "node_credential" in result.json()
        for _ in range(12):
            client.post("/api/v1/node-enrollment/redeem", json={"schema_version": 1, "laboratory_id": "rit-virtusa", "enrollment_code": "x" * 44, "node_id": str(uuid4()), "request_id": str(uuid4()), "csr_pem": csr})
        limited = client.post("/api/v1/node-enrollment/redeem", json={"schema_version": 1, "laboratory_id": "rit-virtusa", "enrollment_code": "x" * 44, "node_id": str(uuid4()), "request_id": str(uuid4()), "csr_pem": csr})
        assert limited.status_code == 429
        assert not any(key in result.text.lower() for key in ("ca-key", "private_key"))


def test_dashboard_admin_enrollment_code_is_one_time_revocable_and_csrf_protected(tmp_path):
    _, service, app = setup(tmp_path)
    with TestClient(app) as client:
        login_page = client.get("/login").text
        nonce = re.search(r'name="nonce" value="([^"]+)"', login_page).group(1)
        assert client.post("/login", data={"nonce": nonce, "credential": "test administrator password 43!"}, follow_redirects=False).status_code == 303
        page = client.get("/laboratories/rit-virtusa")
        assert page.status_code == 200
        assert "Heartbeat node enrollment" in page.text and "Certificate expiration" in page.text and "Certificate state" in page.text
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        url = "/laboratories/rit-virtusa/node/enrollment-code"
        bad = client.post(url, data={"csrf": "bad", "heartbeat_hostname": "virtusa-12.local", "replace": "true", "confirm": "REPLACE"})
        assert bad.status_code == 403
        issued = client.post(url, data={"csrf": csrf, "heartbeat_hostname": "virtusa-12.local", "replace": "true", "acknowledge_unrecovered": "true", "confirm": "REPLACE"})
        assert issued.status_code == 200
        assert issued.headers["cache-control"] == "no-store, max-age=0"
        code = re.search(r'<textarea[^>]*>([^<]+)</textarea>', issued.text).group(1)
        assert code not in client.get("/laboratories/rit-virtusa").text
        page = client.get("/laboratories/rit-virtusa")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        revoked = client.post("/laboratories/rit-virtusa/node/enrollment-code/revoke", data={"csrf": csrf, "confirm": "REVOKE"}, follow_redirects=False)
        assert revoked.status_code == 303
        csr, _ = make_csr()
        with pytest.raises(ValueError, match="invalid, revoked"):
            service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))


def test_enrollment_requires_https_unless_explicit_loopback_development(tmp_path):
    store, _, _ = setup(tmp_path)
    app = create_app(tmp_path, store=store, allow_local_http_enrollment=False)
    with TestClient(app) as client:
        response = client.post("/api/v1/node-enrollment/redeem", json={"schema_version": 1,
            "laboratory_id": "rit-virtusa", "enrollment_code": "z" * 44,
            "node_id": str(uuid4()), "request_id": str(uuid4()), "csr_pem": ""})
        assert response.status_code == 400
        assert "HTTPS is required" in response.text


def test_admin_password_change_revokes_pending_enrollment_codes(tmp_path):
    _, service, app = setup(tmp_path)
    code, _ = code_for(service)
    with TestClient(app) as client:
        login_page = client.get("/login").text
        nonce = re.search(r'name="nonce" value="([^"]+)"', login_page).group(1)
        client.post("/login", data={"nonce": nonce, "credential": "test administrator password 43!"}, follow_redirects=False)
        settings = client.get("/settings").text
        csrf = re.search(r'name="csrf" value="([^"]+)"', settings).group(1)
        response = client.post("/settings/password", data={"csrf": csrf,
            "current_password": "test administrator password 43!",
            "new_password": "another secure administrator password 79!",
            "confirm_password": "another secure administrator password 79!"}, follow_redirects=False)
        assert response.status_code == 303
    row = next(item for item in service.codes["codes"].values() if item["code_hash"] == __import__("hashlib").sha256(code.encode()).hexdigest())
    assert row["state"] == "revoked"


def test_certificate_renewal_rotates_leaf_and_publishes_revocation(tmp_path):
    store, service, _ = setup(tmp_path)
    code, _ = code_for(service)
    csr, _ = make_csr()
    response = service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))
    old_serial = response["certificate_serial"]
    new_csr, _ = make_csr()
    renewed = service.renew("rit-virtusa", response["node_id"], new_csr)
    assert service.renew("rit-virtusa", response["node_id"], new_csr) == renewed
    assert renewed["certificate_serial"] != old_serial
    assert old_serial in service.certificates["revoked_serials"]
    crl = x509.load_pem_x509_crl((tmp_path / "pki" / "crl.pem").read_bytes())
    assert int(old_serial) in {item.serial_number for item in crl}


def test_enrollment_replacement_is_explicit_and_revokes_old_node_credential(tmp_path):
    store, service, _ = setup(tmp_path)
    old = store.credentials["nodes"]["rit-virtusa"]
    with pytest.raises(ValueError, match="explicitly authorize replacement"):
        service.issue_code("rit-virtusa", "virtusa-12.local", replace=False)
    csr, _ = make_csr()
    code, _ = service.issue_code("rit-virtusa", "virtusa-12.local", replace=True, acknowledge_unrecovered=True)
    response = service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))
    assert old["node_id"] != response["node_id"]
    assert old["token_hash"] != store.credentials["nodes"]["rit-virtusa"]["token_hash"]


def test_new_laboratory_can_enroll_node_without_preissued_identity_or_token(tmp_path):
    store, service, _ = setup(tmp_path)
    assert store.create_laboratory("mac-lab", "Mac Laboratory", None, 28) is None
    assert store.credentials["nodes"]["mac-lab"]["node_id"] is None
    assert store.credentials["nodes"]["mac-lab"]["token_hash"] is None
    code, _ = service.issue_code("mac-lab", "mac-heartbeat.local")
    csr, _ = make_csr("mac-heartbeat.local")
    node_id = str(uuid4())
    result = service.redeem("mac-lab", code, node_id, csr, str(uuid4()))
    assert result["node_id"] == node_id
    assert store.authenticate_node("mac-lab", node_id, result["node_credential"])


def test_retired_lab_and_active_domain_migration_cannot_issue_enrollment(tmp_path):
    store, service, _ = setup(tmp_path)
    store.update_network_settings({"admin_url": "", "ingest_url": "https://new-ingest.example.test", "distribution_url": ""}, secure_cookies=False)
    with pytest.raises(ValueError, match="domain migration"):
        service.issue_code("rit-virtusa", "virtusa-12.local", replace=True)
    store.config["ingest_migration"] = {"state": "complete"}
    code, _ = service.issue_code("rit-virtusa", "virtusa-12.local", replace=True, acknowledge_unrecovered=True)
    store.retire_laboratory("rit-virtusa")
    csr, _ = make_csr()
    with pytest.raises(ValueError, match="active laboratory"):
        service.redeem("rit-virtusa", code, str(uuid4()), csr, str(uuid4()))


def test_lost_enrollment_ack_retries_same_local_csr_and_preserves_node_data(tmp_path):
    _, enrollment, app = setup(tmp_path / "central")
    code, _ = code_for(enrollment)
    central_client = TestClient(app)
    node_dir = tmp_path / "node"
    local_admin = node_dir / "pki" / "local-admin-credential"
    provision(node_dir, "rit-virtusa", local_admin)
    node_id = json.loads((node_dir / "config.json").read_text())["node_id"]
    event_path = node_dir / "devices" / str(uuid4()) / "events" / "2026-12.jsonl"
    event_path.parent.mkdir(parents=True)
    event_path.write_bytes(b"retained queued record\n")
    original_bytes = event_path.read_bytes()
    calls = 0
    def lost_once(request):
        nonlocal calls
        response = central_client.request(request.method, str(request.url), headers=request.headers, content=request.content)
        calls += 1
        if calls == 1:
            raise httpx.ReadError("acknowledgment interrupted after central durable commit")
        return httpx.Response(response.status_code, headers=response.headers, content=response.content, request=request)
    client = httpx.Client(transport=httpx.MockTransport(lost_once))
    with pytest.raises(httpx.ReadError):
        enroll_node(node_dir, central_url="http://127.0.0.1:8100", laboratory_id="rit-virtusa",
                    hostname="virtusa-12.local", code=code, client=client, allow_local_http=True)
    result = enroll_node(node_dir, central_url="http://127.0.0.1:8100", laboratory_id="rit-virtusa",
                         hostname="virtusa-12.local", code=code, client=client, allow_local_http=True)
    assert result["node_id"] == node_id
    assert event_path.read_bytes() == original_bytes
    assert calls == 2


def test_enrolled_node_serves_verified_tls_for_approved_dns_name(tmp_path):
    _, enrollment, central_app = setup(tmp_path / "central")
    code, _ = code_for(enrollment)
    central_client = TestClient(central_app)
    def handler(request):
        response = central_client.request(request.method, str(request.url), headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content, request=request)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    node_dir = tmp_path / "node"
    enroll_node(node_dir, central_url="http://127.0.0.1:8100", laboratory_id="rit-virtusa",
                hostname="virtusa-12.local", code=code, client=client, allow_local_http=True)
    config_path = node_dir / "config.json"
    node_config = json.loads(config_path.read_text())
    node_config.pop("central_url")
    node_config.pop("central_credential_file")
    config_path.write_text(json.dumps(node_config))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_node_app(node_dir), host="127.0.0.1", port=port,
        ssl_certfile=node_config["tls_cert_file"], ssl_keyfile=node_config["tls_key_file"], log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        context = ssl.create_default_context(cafile=str(node_dir / "pki" / "ca-cert.pem"))
        with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
            with context.wrap_socket(raw, server_hostname="virtusa-12.local") as tls:
                tls.sendall(b"GET /health HTTP/1.1\r\nHost: virtusa-12.local\r\nConnection: close\r\n\r\n")
                response = tls.makefile("rb").read()
        assert b"200 OK" in response and b'"status":"ok"' in response
        with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                context.wrap_socket(raw, server_hostname="other.local")
    finally:
        server.should_exit = True
        thread.join(timeout=3)


def test_platform_neutral_node_client_preserves_identity_and_keeps_secrets_local(tmp_path):
    central_store, enrollment, central_app = setup(tmp_path / "central")
    code, _ = code_for(enrollment)
    transport_app = TestClient(central_app)
    def handler(request):
        response = transport_app.request(request.method, str(request.url), headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content, request=request)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    node_dir = tmp_path / "node"
    first = enroll_node(node_dir, central_url="http://127.0.0.1:8100", laboratory_id="rit-virtusa",
                        hostname="virtusa-12.local", code=code, client=client, allow_local_http=True)
    identity = read_id = json.loads((node_dir / "config.json").read_text())["node_id"]
    assert first["node_id"] == identity
    assert (node_dir / "pki" / "node-key.pem").stat().st_mode & 0o077 == 0
    assert (node_dir / "pki" / "central-credential").stat().st_mode & 0o077 == 0
    config = json.loads((node_dir / "config.json").read_text())
    assert config["node_id"] == read_id and config["tls_cert_file"]
    assert central_store.labs["rit-virtusa"]["node_id"] == read_id
