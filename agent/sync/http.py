"""Authenticated agent HTTP transport for a single laboratory node."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import time
import ssl

import httpx
from urllib.parse import urlparse

from agent.core.config import Config
from shared.events import utc_now
from shared.revocation import client_ssl_context, persist_crl


class HTTPTransport:
    def __init__(self, config: Config, *, client: httpx.Client | None = None, timeout: float = 5.0, operating_system: str = "linux"):
        self.config = config
        is_https = urlparse(config.heartbeat_node_url).scheme == "https"
        verify: bool | str | ssl.SSLContext = True
        cached_crl_valid = False
        if is_https and config.tls_ca_file:
            verify = config.tls_ca_file
            if config.tls_crl_file:
                try:
                    verify = client_ssl_context(Path(config.tls_ca_file), Path(config.tls_crl_file))
                    cached_crl_valid = True
                except (OSError, ValueError):
                    # Keep the service available for local event recording. The
                    # pre-request refresh below fails closed for network I/O.
                    verify = ssl.create_default_context(cafile=config.tls_ca_file) if Path(config.tls_ca_file).is_file() else True
        self.client = client or httpx.Client(verify=verify)
        self.owns_client = client is None
        self.ca_path = Path(config.tls_ca_file) if config.tls_ca_file else None
        self.crl_path = Path(config.tls_crl_file) if config.tls_crl_file else None
        self.next_crl_refresh = time.monotonic() + (3600 if cached_crl_valid else 0)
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
        if self.config.tls_ca_file and not Path(self.config.tls_ca_file).is_file():
            raise ValueError("configured heartbeat-node CA bundle is unavailable; TLS request blocked")
        self._refresh_revocation_list()
        response = self.client.post(self.config.heartbeat_node_url + path, json=body, headers=self._headers(), timeout=timeout or self.timeout)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("invalid node response")
        return data

    def _refresh_revocation_list(self) -> None:
        if not self.crl_path or not self.ca_path or not self.owns_client:
            return
        if time.monotonic() < self.next_crl_refresh:
            # Context creation also rejects stale/invalid cached lists.
            client_ssl_context(self.ca_path, self.crl_path)
            return
        try:
            response = httpx.get(self.config.heartbeat_node_url + "/api/v1/pki/crl.pem",
                                 verify=str(self.ca_path), timeout=httpx.Timeout(3.0, connect=2.0),
                                 follow_redirects=False)
            response.raise_for_status()
            if len(response.content) > 1_048_576:
                raise ValueError("revocation list is too large")
            persist_crl(self.ca_path, self.crl_path, response.content)
            self.client.close()
            self.client = httpx.Client(verify=client_ssl_context(self.ca_path, self.crl_path))
            self.next_crl_refresh = time.monotonic() + 3600
        except Exception:
            # A still-valid cached list may be used during a bounded outage.
            # Once its signed nextUpdate expires, context construction fails closed.
            client_ssl_context(self.ca_path, self.crl_path)
            self.next_crl_refresh = time.monotonic() + min(300, max(30, self.next_crl_refresh - time.monotonic()))

    def send_events(self, events: list[dict[str, Any]], *, timeout: float | None = None) -> list[str]:
        data = self._post("/api/v1/events/batch", {"schema_version": 1, "laboratory_id": self.config.laboratory_id, "device_id": self.config.device_id, "events": events}, timeout)
        ids = data.get("acknowledged_event_ids")
        if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
            raise ValueError("invalid event acknowledgment")
        return ids

    def send_heartbeat(self, power_session_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        return self._post("/api/v1/heartbeats", {"schema_version": 1, "laboratory_id": self.config.laboratory_id, "device_id": self.config.device_id, "power_session_id": power_session_id, "system_hostname": self.config.system_hostname, "display_name": self.config.display_name, "operating_system": self.operating_system, "sent_at": utc_now()}, timeout)
