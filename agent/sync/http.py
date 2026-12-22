"""Authenticated agent HTTP transport for a single laboratory node."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from urllib.parse import urlparse

from agent.core.config import Config
from shared.events import utc_now


class HTTPTransport:
    def __init__(self, config: Config, *, client: httpx.Client | None = None, timeout: float = 5.0, operating_system: str = "linux"):
        self.config = config
        is_https = urlparse(config.heartbeat_node_url).scheme == "https"
        self.client = client or httpx.Client(verify=config.tls_ca_file if is_https and config.tls_ca_file else True)
        self.owns_client = client is None
        self.timeout = timeout
        self.operating_system = operating_system

    def close(self) -> None:
        if self.owns_client:
            self.client.close()

    def _headers(self) -> dict[str, str]:
        token = Path(self.config.credential_file).read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError("empty device credential")
        return {"Authorization": f"Bearer {token}"}

    def _post(self, path: str, body: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        response = self.client.post(self.config.heartbeat_node_url + path, json=body, headers=self._headers(), timeout=timeout or self.timeout)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("invalid node response")
        return data

    def send_events(self, events: list[dict[str, Any]], *, timeout: float | None = None) -> list[str]:
        data = self._post("/api/v1/events/batch", {"schema_version": 1, "laboratory_id": self.config.laboratory_id, "device_id": self.config.device_id, "events": events}, timeout)
        ids = data.get("acknowledged_event_ids")
        if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
            raise ValueError("invalid event acknowledgment")
        return ids

    def send_heartbeat(self, power_session_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        return self._post("/api/v1/heartbeats", {"schema_version": 1, "laboratory_id": self.config.laboratory_id, "device_id": self.config.device_id, "power_session_id": power_session_id, "system_hostname": self.config.system_hostname, "display_name": self.config.display_name, "operating_system": self.operating_system, "sent_at": utc_now()}, timeout)
