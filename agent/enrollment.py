"""Two-hop device enrollment client; agents contact only their lab node."""

from __future__ import annotations

import platform
import socket
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx

from agent.core.config import Config, initialize_config, load_config
from agent.storage.files import atomic_json, atomic_write, ensure_directory, read_json
from shared.revocation import persist_crl


def _validate_node_url(value: str) -> str:
    parsed = urlparse(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ValueError("device enrollment requires a valid HTTPS heartbeat-node origin")
    return value.rstrip("/")


def _operating_system() -> str:
    return {"Linux": "linux", "Windows": "windows", "Darwin": "macos"}.get(platform.system(), "")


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
    if prior_config:
        if prior_config.laboratory_id != laboratory_id:
            raise ValueError("existing device belongs to another laboratory; identity changes require administrator approval")
        device_id = prior_config.device_id
    else:
        request_path = directory / "enrollment-request.json"
        saved = read_json(request_path, {})
        try:
            device_id = str(uuid4()) if not isinstance(saved, dict) else str(UUID(saved.get("device_id", "")))
            request_id = str(uuid4()) if not isinstance(saved, dict) else str(UUID(saved.get("request_id", "")))
        except (ValueError, TypeError, AttributeError):
            device_id, request_id = str(uuid4()), str(uuid4())
        if (not isinstance(saved, dict) or saved.get("laboratory_id") != laboratory_id
                or saved.get("heartbeat_node_url") != node_url
                or saved.get("device_id") != device_id or saved.get("request_id") != request_id):
            atomic_json(request_path, {"schema_version": 1, "device_id": device_id,
                                       "request_id": request_id, "laboratory_id": laboratory_id,
                                       "heartbeat_node_url": node_url})
    if prior_config:
        request_path = directory / "enrollment-request.json"
        saved = read_json(request_path, {})
        if (isinstance(saved, dict) and saved.get("laboratory_id") == laboratory_id
                and saved.get("device_id") == prior_config.device_id
                and isinstance(saved.get("request_id"), str)):
            request_id = saved["request_id"]
        else:
            request_id = str(uuid4())
            atomic_json(request_path, {"schema_version": 1, "device_id": prior_config.device_id,
                                       "request_id": request_id, "laboratory_id": laboratory_id,
                                       "heartbeat_node_url": node_url})
        device_id = prior_config.device_id
    owns_client = client is None
    transport = client or httpx.Client(verify=str(ca_bundle) if ca_bundle else True,
                                       timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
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
