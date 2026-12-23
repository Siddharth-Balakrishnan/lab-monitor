"""Platform-neutral node key/CSR generation and authenticated enrollment client."""

from __future__ import annotations

import getpass
import re
import socket
from pathlib import Path
from uuid import uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agent.storage.files import atomic_json, atomic_write, ensure_directory, read_json
from central_server.network_settings import validate_origin


def _csr(data_dir: Path, hostname: str) -> tuple[str, str]:
    if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", hostname) or ".." in hostname or "*" in hostname:
        raise ValueError("invalid heartbeat hostname")
    pki = data_dir / "pki"
    ensure_directory(pki)
    pki.chmod(0o700)
    key_path, csr_path, request_path = pki / "node-key.pem", pki / "node.csr.pem", pki / "request.json"
    if key_path.exists() and csr_path.exists() and request_path.exists():
        if key_path.is_symlink() or key_path.stat().st_mode & 0o077:
            raise ValueError("existing node private key permissions are too broad")
        request = read_json(request_path)
        if isinstance(request, dict) and request.get("hostname") == hostname.lower():
            return csr_path.read_text(encoding="ascii"), request["request_id"]
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname.lower())]))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname.lower())]), critical=False)
        .sign(key, hashes.SHA256()))
    atomic_write(key_path, key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
    atomic_write(csr_path, csr.public_bytes(serialization.Encoding.PEM), mode=0o600)
    request_id = str(uuid4())
    atomic_json(request_path, {"request_id": request_id, "hostname": hostname.lower()})
    return csr.public_bytes(serialization.Encoding.PEM).decode("ascii"), request_id


def enroll_node(data_dir: Path, *, central_url: str, laboratory_id: str,
                hostname: str, code: str, client: httpx.Client | None = None,
                allow_local_http: bool = False) -> dict[str, str]:
    """Enroll without printing or persisting the enrollment code or token in logs."""
    data_dir = Path(data_dir)
    ensure_directory(data_dir)
    central_url = validate_origin(central_url, allow_empty=False)
    if central_url.startswith("http://") and not allow_local_http:
        raise ValueError("loopback HTTP enrollment requires explicit development opt-in")
    config_path = data_dir / "config.json"
    config = read_json(config_path)
    if config:
        if config.get("laboratory_id") != laboratory_id or not config.get("node_id"):
            raise ValueError("existing node identity belongs to another laboratory or is incomplete")
        node_id = config["node_id"]
    else:
        admin_token_path = data_dir / "pki" / "local-admin-credential"
        ensure_directory(admin_token_path.parent)
        from heartbeat_node.cli import provision
        provision(data_dir, laboratory_id, admin_token_path)
        config = read_json(config_path)
        node_id = config["node_id"]
    config["heartbeat_hostname"] = hostname.lower()
    atomic_json(config_path, config)
    csr, request_id = _csr(data_dir, hostname)
    owns_client = client is None
    transport = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        response = transport.post(central_url.rstrip("/") + "/api/v1/node-enrollment/redeem", json={
            "schema_version": 1, "laboratory_id": laboratory_id, "enrollment_code": code,
            "node_id": node_id, "request_id": request_id, "csr_pem": csr,
        })
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            transport.close()
    if payload.get("laboratory_id") != laboratory_id or payload.get("node_id") != node_id:
        raise ValueError("central enrollment response identity mismatch")
    pki = data_dir / "pki"
    central_credential = pki / "central-credential"
    atomic_write(central_credential, (payload["node_credential"] + "\n").encode(), mode=0o600)
    version_dir = pki / "versions" / payload["certificate_serial"]
    ensure_directory(version_dir)
    atomic_write(version_dir / "node-chain.pem", payload["certificate_pem"].encode(), mode=0o644)
    atomic_write(version_dir / "node-key.pem", (pki / "node-key.pem").read_bytes(), mode=0o600)
    atomic_write(pki / "ca-cert.pem", payload["ca_certificate_pem"].encode(), mode=0o644)
    config.update(central_url=central_url.rstrip("/"), central_credential_file=str(central_credential),
                  tls_cert_file=str(version_dir / "node-chain.pem"), tls_key_file=str(version_dir / "node-key.pem"),
                  tls_ca_file=str(pki / "ca-cert.pem"), node_certificate_expires_at=payload["certificate_expires_at"])
    atomic_json(config_path, config)
    (pki / "node.csr.pem").unlink(missing_ok=True)
    return {"laboratory_id": laboratory_id, "node_id": node_id,
            "heartbeat_hostname": hostname.lower(), "certificate_expires_at": payload["certificate_expires_at"]}


def renew_node_certificate(data_dir: Path, central_url: str | None = None,
                           client: httpx.Client | None = None) -> dict[str, str]:
    data_dir = Path(data_dir)
    config = read_json(data_dir / "config.json")
    if not isinstance(config, dict) or not config.get("central_url") or not config.get("node_id"):
        raise ValueError("node enrollment configuration is missing")
    url = validate_origin(central_url or config["central_url"], allow_empty=False)
    credential_path = Path(config["central_credential_file"])
    try:
        if credential_path.is_symlink() or not credential_path.resolve().is_relative_to((data_dir / "pki").resolve()):
            raise ValueError("central credential must be a protected file in node storage")
        if credential_path.stat().st_mode & 0o077:
            raise ValueError("central credential permissions are too broad")
    except OSError:
        raise ValueError("central node credential is unavailable") from None
    token = credential_path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("central node credential is empty")
    hostname = config.get("heartbeat_hostname")
    pki = data_dir / "pki"
    rotation_dir = pki / "renewal"
    ensure_directory(rotation_dir)
    key_path, csr_path = rotation_dir / "node-key.pem", rotation_dir / "node.csr.pem"
    if key_path.exists() and csr_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        csr_pem = csr_path.read_bytes()
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname.lower())]))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname.lower())]), critical=False)
            .sign(key, hashes.SHA256()))
        csr_pem = csr.public_bytes(serialization.Encoding.PEM)
        atomic_write(key_path, key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
        atomic_write(csr_path, csr_pem, mode=0o600)
    owns_client = client is None
    transport = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        response = transport.post(url + "/api/v1/nodes/certificate/renew", json={
            "schema_version": 1, "laboratory_id": config["laboratory_id"],
            "node_id": config["node_id"], "csr_pem": csr_pem.decode("ascii"),
        }, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            transport.close()
    version_dir = pki / "versions" / payload["certificate_serial"]
    ensure_directory(version_dir)
    atomic_write(version_dir / "node-key.pem", key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
    atomic_write(version_dir / "node-chain.pem", payload["certificate_pem"].encode(), mode=0o644)
    atomic_write(pki / "ca-cert.pem", payload["ca_certificate_pem"].encode(), mode=0o644)
    config.update(tls_cert_file=str(version_dir / "node-chain.pem"),
                  tls_key_file=str(version_dir / "node-key.pem"),
                  node_certificate_expires_at=payload["certificate_expires_at"])
    atomic_json(data_dir / "config.json", config)
    key_path.unlink(missing_ok=True)
    csr_path.unlink(missing_ok=True)
    return {"certificate_expires_at": payload["certificate_expires_at"], "certificate_serial": payload["certificate_serial"]}


def prompt_enrollment_code() -> str:
    return getpass.getpass("Single-use heartbeat enrollment code: ")


def system_hostname() -> str:
    return socket.getfqdn() or socket.gethostname()
