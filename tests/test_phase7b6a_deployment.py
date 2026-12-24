"""Deployment template checks; no real service or credential is touched."""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NGINX = (ROOT / "infrastructure/production/nginx-lab-monitor.conf.example").read_text()
COMPOSE = (ROOT / "infrastructure/production/compose.yaml").read_text()


def _origin_blocks() -> tuple[str, str, str]:
    blocks = NGINX.split("\nserver {")[1:]
    assert len(blocks) == 3
    return tuple(blocks)  # type: ignore[return-value]


def _allows(block: str, path: str) -> bool:
    exact = re.findall(r"location = (\S+) \{", block)
    patterns = re.findall(r"location ~ (\^\S+) \{", block)
    return path in exact or any(re.fullmatch(pattern, path) for pattern in patterns)


def test_only_loopback_origins_and_private_backend() -> None:
    admin, ingest, distribution = _origin_blocks()
    for port, block in ((8110, admin), (8111, ingest), (8112, distribution)):
        assert f"listen 127.0.0.1:{port};" in block
    assert "network_mode: host" in COMPOSE
    assert '"--host", "127.0.0.1", "--port", "8120"' in COMPOSE
    assert "- /srv/data/lab-monitor/central:/data" in COMPOSE
    assert "autoindex off" in distribution


def test_ingest_allows_actual_enrollment_and_forwarding_routes_only() -> None:
    _, ingest, _ = _origin_blocks()
    needed = (
        "/health", "/api/v1/labs/rit-virtusa/discovery", "/api/v1/pki/ca.pem",
        "/api/v1/pki/crl.pem", "/api/v1/node-enrollment/redeem",
        "/api/v1/nodes/certificate/renew", "/api/v1/nodes/devices/enrollment/prepare",
        "/api/v1/nodes/devices/enrollment/commit", "/api/v1/nodes/devices/credential/confirm",
        "/api/v1/nodes/devices/revocations/ack", "/api/v1/nodes/events/batch",
        "/api/v1/nodes/heartbeat", "/api/v1/nodes/config", "/api/v1/nodes/config/ack",
    )
    assert all(_allows(ingest, route) for route in needed)
    assert not any(_allows(ingest, route) for route in (
        "/settings", "/login", "/api/v1/summary", "/api/v1/laboratories",
        "/api/v1/export/jsonl", "/api/v1/labs/../../discovery",
    ))


def test_admin_and_distribution_are_separated() -> None:
    admin, _, distribution = _origin_blocks()
    assert all(_allows(admin, path) for path in (
        "/", "/login", "/logout", "/settings", "/laboratories/rit-virtusa",
        "/computers/rit-virtusa/device", "/events", "/dashboard/refresh",
        "/dashboard/export/csv", "/assets/dashboard.css", "/api/v1/summary",
        "/api/v1/export/jsonl",
    ))
    assert not _allows(admin, "/api/v1/node-enrollment/redeem")
    assert all(_allows(distribution, path) for path in (
        "/install.sh", "/releases/stable.json", "/releases/stable.json.sig",
        "/releases/0.6.8/manifest.json", "/releases/0.6.8/release-signature",
        "/releases/0.6.8/lab-monitor-0.6.8-linux-x64.tar.gz",
    ))
    assert not any(_allows(distribution, path) for path in (
        "/.git/config", "/credentials.json", "/settings", "/releases/private.key",
        "/api/v1/pki/ca.pem", "/releases/0.6.8/secret.pem",
    ))
