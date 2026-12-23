"""Validated local configuration and persistent device identity."""

from __future__ import annotations

import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

from agent.storage.files import atomic_json, read_json

LAB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Config:
    device_id: str
    laboratory_id: str
    heartbeat_node_url: str
    credential_file: str
    system_hostname: str
    display_name: str | None = None
    heartbeat_interval_seconds: int = 30
    sync_interval_seconds: int = 60
    retry_initial_seconds: int = 2
    retry_maximum_seconds: int = 60
    shutdown_budget_seconds: int = 3
    tls_ca_file: str | None = None
    tls_crl_file: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "Config":
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("unsupported configuration schema")
        try:
            UUID(str(data["device_id"]))
            lab = data["laboratory_id"]
            if not isinstance(lab, str) or not LAB_RE.fullmatch(lab):
                raise ValueError("invalid laboratory ID")
            url = data["heartbeat_node_url"]
            if not isinstance(url, str):
                raise ValueError("invalid URL")
            parsed = urlparse(url)
            if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}):
                raise ValueError("HTTPS required outside loopback")
            if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError("invalid heartbeat node URL")
            credential = data["credential_file"]
            if not isinstance(credential, str) or not credential:
                raise ValueError("credential file required")
            hostname = data["system_hostname"]
            if not isinstance(hostname, str) or not hostname or len(hostname) > 255:
                raise ValueError("invalid hostname")
            display = data.get("display_name")
            if display is not None and (not isinstance(display, str) or not display.strip() or len(display) > 255):
                raise ValueError("invalid display name")
            tls_ca_file = data.get("tls_ca_file")
            if tls_ca_file is not None and (not isinstance(tls_ca_file, str) or not tls_ca_file.strip()):
                raise ValueError("invalid TLS CA bundle path")
            tls_crl_file = data.get("tls_crl_file")
            if tls_crl_file is not None and (not isinstance(tls_crl_file, str) or not tls_crl_file.strip() or not tls_ca_file):
                raise ValueError("TLS CRL requires a trusted CA bundle")
            intervals = {name: data.get(name, default) for name, default in (("heartbeat_interval_seconds", 30), ("sync_interval_seconds", 60), ("retry_initial_seconds", 2), ("retry_maximum_seconds", 60), ("shutdown_budget_seconds", 3))}
            if any(type(value) is not int or value < 1 or value > 3600 for value in intervals.values()):
                raise ValueError("invalid interval")
            if intervals["retry_initial_seconds"] > intervals["retry_maximum_seconds"]:
                raise ValueError("retry initial exceeds maximum")
            return cls(device_id=str(data["device_id"]), laboratory_id=lab, heartbeat_node_url=url.rstrip("/"), credential_file=credential, system_hostname=hostname, display_name=display, tls_ca_file=tls_ca_file, tls_crl_file=tls_crl_file, **intervals)
        except KeyError as exc:
            raise ValueError(f"missing configuration field: {exc.args[0]}") from exc

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": 1, **vars(self)}


def load_config(directory: Path, *, hostname: str | None = None, update_hostname: bool = False) -> Config:
    path = directory / "config.json"
    data = read_json(path)
    if data is None:
        raise FileNotFoundError(f"configuration missing: {path}")
    config = Config.from_dict(data)
    current_hostname = hostname or socket.gethostname()
    if update_hostname and current_hostname != config.system_hostname:
        data["system_hostname"] = current_hostname
        atomic_json(path, data)
        config = Config.from_dict(data)
    return config


def initialize_config(directory: Path, *, laboratory_id: str, heartbeat_node_url: str, credential_file: str, display_name: str | None = None, hostname: str | None = None, device_id: str | None = None, tls_ca_file: str | None = None, tls_crl_file: str | None = None) -> Config:
    path = directory / "config.json"
    if path.exists():
        existing = load_config(directory, hostname=hostname, update_hostname=True)
        if existing.laboratory_id != laboratory_id:
            raise ValueError("existing device belongs to a different laboratory")
        updated = existing.to_dict()
        updated.update(heartbeat_node_url=heartbeat_node_url, credential_file=credential_file)
        if display_name is not None:
            updated["display_name"] = display_name
        if tls_ca_file is not None:
            updated["tls_ca_file"] = tls_ca_file
        if tls_crl_file is not None:
            updated["tls_crl_file"] = tls_crl_file
        config = Config.from_dict(updated)
    else:
        config = Config.from_dict({"schema_version": 1, "device_id": device_id or str(uuid4()), "laboratory_id": laboratory_id, "heartbeat_node_url": heartbeat_node_url, "credential_file": credential_file, "system_hostname": hostname or socket.gethostname(), "display_name": display_name, "tls_ca_file": tls_ca_file, "tls_crl_file": tls_crl_file})
    atomic_json(path, config.to_dict())
    return config
