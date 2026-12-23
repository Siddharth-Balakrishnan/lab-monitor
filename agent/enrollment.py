"""Two-hop device enrollment client; agents contact only their lab node."""

from __future__ import annotations

import platform
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from agent.core.config import Config, initialize_config, load_config
from agent.storage.files import atomic_json, atomic_write, ensure_directory, read_json
from shared.revocation import persist_crl
from shared.events import LAB_ID


def _validate_node_url(value: str) -> str:
    parsed = urlparse(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ValueError("device enrollment requires a valid HTTPS heartbeat-node origin")
    return value.rstrip("/")


def _operating_system() -> str:
    return {"Linux": "linux", "Windows": "windows", "Darwin": "macos"}.get(platform.system(), "")


def discover_heartbeat(central_url: str, laboratory_id: str, *, client: httpx.Client | None = None) -> tuple[str, bytes]:
    """Discover the approved node via system-trusted central HTTPS, never node TOFU."""
    from central_server.network_settings import validate_origin
    origin = validate_origin(central_url, allow_empty=False)
    if not origin.startswith("https://") or not isinstance(laboratory_id, str) or not LAB_ID.fullmatch(laboratory_id):
        raise ValueError("valid laboratory ID and HTTPS central origin are required")
    owns_client = client is None
    transport = client or httpx.Client(verify=True, timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        response = transport.get(f"{origin}/api/v1/labs/{laboratory_id}/discovery")
        response.raise_for_status()
        if response.history:
            raise ValueError("central discovery redirects are not accepted")
        document = response.json()
    finally:
        if owns_client:
            transport.close()
    if (document.get("schema_version") != 1 or document.get("laboratory_id") != laboratory_id
            or not isinstance(document.get("heartbeat_node_url"), str)):
        raise ValueError("central returned mismatched heartbeat discovery")
    node_url = _validate_node_url(document["heartbeat_node_url"])
    pem = document.get("tls_ca_pem")
    if not isinstance(pem, str) or not 128 <= len(pem) <= 32_768:
        raise ValueError("central returned invalid heartbeat trust material")
    try:
        root = x509.load_pem_x509_certificate(pem.encode("ascii"))
        now = datetime.now(timezone.utc)
        if (root.subject != root.issuer or not root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                or root.not_valid_before_utc > now + timedelta(minutes=2) or root.not_valid_after_utc <= now):
            raise ValueError
        root.public_key().verify(root.signature, root.tbs_certificate_bytes, ec.ECDSA(root.signature_hash_algorithm))
    except (ValueError, UnicodeError, x509.ExtensionNotFound):
        raise ValueError("central heartbeat CA is invalid, expired, or not self-signed") from None
    return node_url, pem.encode("ascii")


def prepare_device_identity(directory: Path, *, laboratory_id: str, node_url: str) -> tuple[str, str]:
    """Durably prepare a stable UUID and request ID before prompting for a code."""
    node_url = _validate_node_url(node_url)
    if not isinstance(laboratory_id, str) or not LAB_ID.fullmatch(laboratory_id):
        raise ValueError("invalid laboratory ID")
    directory = Path(directory)
    ensure_directory(directory)
    config_path = directory / "config.json"
    prior = load_config(directory) if config_path.exists() else None
    if prior and prior.laboratory_id != laboratory_id:
        raise ValueError("existing device belongs to another laboratory; identity changes require administrator approval")
    device_id = prior.device_id if prior else None
    path = directory / "enrollment-request.json"
    saved = read_json(path, {})
    if isinstance(saved, dict):
        try:
            saved_id, request_id = str(UUID(saved.get("device_id", ""))), str(UUID(saved.get("request_id", "")))
        except (ValueError, TypeError, AttributeError):
            saved_id = request_id = ""
        if (saved.get("laboratory_id") == laboratory_id and saved.get("heartbeat_node_url") == node_url
                and saved_id and request_id and (device_id is None or device_id == saved_id)):
            return saved_id, request_id
    device_id = device_id or str(uuid4())
    request_id = str(uuid4())
    atomic_json(path, {"schema_version": 1, "device_id": device_id, "request_id": request_id,
                       "laboratory_id": laboratory_id, "heartbeat_node_url": node_url})
    return device_id, request_id


def enroll_device(directory: Path, *, laboratory_id: str, node_url: str, code: str,
                  display_name: str | None = None, ca_bundle: Path | None = None,
                  hostname: str | None = None, client: httpx.Client | None = None) -> Config:
    """Enroll a stable local UUID, retaining request identity across retries."""
    node_url = _validate_node_url(node_url)
    os_name = _operating_system()
    if not os_name:
        raise ValueError("unsupported operating system")
    if not isinstance(code, str) or not 32 <= len(code) <= 256:
        raise ValueError("invalid device enrollment code")
    directory = Path(directory)
    ensure_directory(directory)
    hostname = hostname or socket.gethostname()
    if not hostname or len(hostname) > 255:
        raise ValueError("invalid system hostname")
    name = display_name.strip() if display_name else None
    config_path = directory / "config.json"
    prior_config = load_config(directory) if config_path.exists() else None
    device_id, request_id = prepare_device_identity(directory, laboratory_id=laboratory_id, node_url=node_url)
    owns_client = client is None
    transport = client or httpx.Client(verify=str(ca_bundle) if ca_bundle else True,
                                       timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        health = transport.get(node_url + "/health")
        if health.status_code != 200 or health.history:
            raise ValueError("heartbeat TLS health check failed")
        response = transport.post(node_url + "/api/v1/devices/enroll", json={
            "schema_version": 1, "laboratory_id": laboratory_id, "device_id": device_id,
            "request_id": request_id, "enrollment_code": code,
            "system_hostname": hostname, "display_name": name,
            "operating_system": os_name})
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            transport.close()
    if (payload.get("schema_version") != 1 or payload.get("laboratory_id") != laboratory_id
            or payload.get("device_id") != device_id or payload.get("heartbeat_node_url") != node_url):
        raise ValueError("heartbeat node returned mismatched enrollment identity or URL")
    ca_pem = payload.get("tls_ca_pem")
    crl_pem = payload.get("crl_pem")
    credential = payload.get("device_credential")
    if not all(isinstance(item, str) and item for item in (ca_pem, crl_pem, credential)):
        raise ValueError("heartbeat node returned incomplete trust or credential material")
    ca_path, crl_path = directory / "node-ca.pem", directory / "node-crl.pem"
    token_path = directory / "device-token"
    ensure_directory(directory)
    atomic_write(ca_path, ca_pem.encode("ascii"), mode=0o600)
    persist_crl(ca_path, crl_path, crl_pem.encode("ascii"))
    atomic_write(token_path, (credential + "\n").encode("ascii"), mode=0o600)
    config = initialize_config(directory, laboratory_id=laboratory_id,
                               heartbeat_node_url=node_url, credential_file=str(token_path),
                               display_name=name, hostname=hostname, device_id=device_id,
                               tls_ca_file=str(ca_path), tls_crl_file=str(crl_path))
    atomic_json(directory / "enrollment-state.json", {
        "schema_version": 1,
        "device_id": device_id,
        "laboratory_id": laboratory_id,
        "node_authentication_verified": True,
        "central_registration": payload.get("central_enrollment_state", "pending"),
    })
    (directory / "enrollment-request.json").unlink(missing_ok=True)
    return config
