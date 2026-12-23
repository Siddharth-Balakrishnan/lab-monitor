"""Read-only installation and connection diagnostics shared by all agents."""
from __future__ import annotations

import os
import sys
import socket
import ssl
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from agent import __version__
from agent.core.config import Config, load_config
from agent.storage.files import read_json, read_jsonl
from agent.sync.state import SyncState
from shared.events import parse_utc


@dataclass
class Check:
    name: str
    status: str
    message: str
    action: str = ""
    latency_ms: int | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def service_status() -> bool | None:
    command = ["sc.exe", "query", "LabMonitorAgent"] if os.name == "nt" else ["launchctl", "print", "system/edu.rit.labmonitor.agent"] if sys.platform == "darwin" else ["systemctl", "is-active", "lab-monitor.service"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=3, check=False)
        return ("RUNNING" in result.stdout) if os.name == "nt" else (result.returncode == 0 and "state = running" in result.stdout) if sys.platform == "darwin" else result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return None


def diagnose(directory: Path, *, config: Config | None = None, client: httpx.Client | None = None, network: bool = True) -> list[Check]:
    checks: list[Check] = []
    def add(name: str, status: str, message: str, action: str = "", latency: int | None = None) -> None:
        checks.append(Check(name, status, message, action, latency))
    try:
        config = config or load_config(directory)
        Config.from_dict(config.to_dict())
        add("configuration", "PASS", "Configuration is valid")
        add("device_identity", "PASS", "Stable device UUID is configured")
    except (ValueError, OSError) as exc:
        add("configuration", "FAIL", "Configuration is missing or invalid", "Review config.json and rerun config init")
        add("device_identity", "SKIPPED", "Device identity unavailable")
        config = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".diagnostic-", delete=True) as stream:
            stream.write(b"ok")
            stream.flush()
            os.fsync(stream.fileno())
        add("storage", "PASS", "Persistent directory is writable")
    except OSError:
        add("storage", "FAIL", "Persistent directory is not writable", "Check directory ownership and permissions")
    if config is None:
        add("credential", "SKIPPED", "Configuration unavailable")
    else:
        try:
            token = Path(config.credential_file).read_text(encoding="utf-8").strip()
            if not token:
                raise ValueError("empty")
            add("credential", "PASS", "Device credential is accessible")
        except (OSError, ValueError):
            add("credential", "FAIL", "Device credential is missing or unreadable", "Provision a restricted credential file")
            token = None
    if config is not None and config.tls_ca_file:
        ca_path = Path(config.tls_ca_file)
        add("tls_ca_bundle", "PASS" if ca_path.is_file() and os.access(ca_path, os.R_OK) else "FAIL", "Configured CA bundle is readable" if ca_path.is_file() and os.access(ca_path, os.R_OK) else "Configured CA bundle is unavailable", "Install the trusted CA PEM file and restrict its permissions")
    elif config is not None:
        add("tls_ca_bundle", "PASS", "Using the HTTP client's default trusted CA bundle")
    else:
        add("tls_ca_bundle", "SKIPPED", "Configuration unavailable")
    try:
        events = read_jsonl(directory / "events.jsonl")
        pending = SyncState(directory / "sync-state.json").pending(events)
        add("pending_events", "WARNING" if pending else "PASS", f"{len(pending)} historical events pending synchronization", "Check node connection and request sync" if pending else "")
    except (OSError, ValueError):
        add("pending_events", "FAIL", "Cannot inspect local event or sync state", "Repair storage from preserved records")
    marker = read_json(directory / "heartbeat-state.json", {})
    try:
        age = (datetime.now(timezone.utc) - parse_utc(marker["received_at"])).total_seconds()
        recent = config is not None and age <= max(90, config.heartbeat_interval_seconds * 3)
    except (KeyError, ValueError, TypeError):
        recent = False
    add("service_heartbeat", "PASS" if recent else "WARNING", "Recent service heartbeat acknowledgment stored" if recent else "No recent service heartbeat acknowledgment", "Start the service and check its log" if not recent else "")
    running = service_status()
    add("service", "SKIPPED" if running is None else "PASS" if running else "WARNING", "Service status unavailable" if running is None else "Background service running" if running else "Background service not running", "Install or start the native service" if running is False else "")
    add("version", "PASS", f"Agent version {__version__}")
    if config is None or not network:
        for name in ("dns", "tcp", "tls", "node_health", "device_auth", "central_forwarding"):
            add(name, "SKIPPED", "Network checks unavailable")
        return checks
    parsed = urlparse(config.heartbeat_node_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        start = time.monotonic()
        socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        add("dns", "PASS", "Node hostname resolved", latency=int((time.monotonic() - start) * 1000))
    except OSError:
        add("dns", "FAIL", "Node hostname did not resolve", "Check DNS and node address")
        for name in ("tcp", "tls", "node_health", "device_auth", "central_forwarding"):
            add(name, "SKIPPED", "DNS failed")
        return checks
    try:
        start = time.monotonic()
        with socket.create_connection((host, port), timeout=3):
            pass
        add("tcp", "PASS", "Node TCP port reachable", latency=int((time.monotonic() - start) * 1000))
    except (OSError, TimeoutError):
        add("tcp", "FAIL", "Node TCP port unreachable", "Check node service, route, and firewall")
        for name in ("tls", "node_health", "device_auth", "central_forwarding"):
            add(name, "SKIPPED", "TCP failed")
        return checks
    if parsed.scheme == "https":
        try:
            start = time.monotonic()
            with socket.create_connection((host, port), timeout=3) as raw:
                context = ssl.create_default_context(cafile=config.tls_ca_file)
                with context.wrap_socket(raw, server_hostname=host):
                    pass
            add("tls", "PASS", "TLS certificate verified", latency=int((time.monotonic() - start) * 1000))
        except (OSError, ssl.SSLError):
            add("tls", "FAIL", "TLS certificate verification failed", "Install the trusted internal CA or correct the certificate")
            for name in ("node_health", "device_auth", "central_forwarding"):
                add(name, "SKIPPED", "TLS failed")
            return checks
    else:
        add("tls", "SKIPPED", "Loopback HTTP test; no TLS")
    owns_client = client is None
    http = client or httpx.Client(timeout=3, verify=config.tls_ca_file if parsed.scheme == "https" and config.tls_ca_file else True)
    try:
        start = time.monotonic()
        response = http.get(config.heartbeat_node_url + "/health", timeout=3)
        health = response.json() if response.status_code == 200 else {}
        if response.status_code == 200 and health.get("status") == "ok":
            add("node_health", "PASS" if health.get("laboratory_id") == config.laboratory_id else "FAIL", "Node healthy" if health.get("laboratory_id") == config.laboratory_id else "Node belongs to another laboratory", "Correct the lab ID or node URL" if health.get("laboratory_id") != config.laboratory_id else "", int((time.monotonic() - start) * 1000))
        else:
            add("node_health", "FAIL", "Node health check failed", "Check node logs")
    except (httpx.HTTPError, ValueError):
        add("node_health", "FAIL", "Node health request failed", "Check node service")
    if not token:
        add("device_auth", "SKIPPED", "Credential unavailable")
        add("central_forwarding", "SKIPPED", "Authentication unavailable")
    else:
        try:
            start = time.monotonic()
            response = http.get(config.heartbeat_node_url + f"/api/v1/diagnostics/device/{config.device_id}", headers={"Authorization": "Bearer " + token}, timeout=3)
            if response.status_code == 401:
                add("device_auth", "FAIL", "Device credential rejected", "Provision this device UUID on the node")
                add("central_forwarding", "SKIPPED", "Authentication failed")
            elif response.status_code == 200:
                info = response.json()
                if info.get("device_id") != config.device_id or info.get("laboratory_id") != config.laboratory_id:
                    add("device_auth", "FAIL", "Node identity mismatch", "Check lab membership")
                    add("central_forwarding", "SKIPPED", "Node identity mismatch")
                else:
                    add("device_auth", "PASS", "Device authentication accepted", latency=int((time.monotonic() - start) * 1000))
                    try:
                        central_age = (datetime.now(timezone.utc) - parse_utc(info["last_successful_status_at"])).total_seconds()
                        central_recent = 0 <= central_age <= 120
                    except (KeyError, ValueError, TypeError):
                        central_recent = False
                    if not info.get("central_configured"):
                        add("central_forwarding", "WARNING", "Node has no central forwarding configured", "Configure central forwarding on node")
                    elif info.get("pending_central_events", 0) or not central_recent:
                        add("central_forwarding", "WARNING", "Central forwarding pending or not yet confirmed", "Check node-to-central connectivity")
                    else:
                        add("central_forwarding", "PASS", "Node reports successful central forwarding")
            else:
                add("device_auth", "FAIL", "Node diagnostic request failed", "Check node version and logs")
                add("central_forwarding", "SKIPPED", "Node diagnostic unavailable")
        except (httpx.HTTPError, ValueError):
            add("device_auth", "FAIL", "Node authentication check failed", "Check node connectivity")
            add("central_forwarding", "SKIPPED", "Node diagnostic unavailable")
    if owns_client:
        http.close()
    return checks
