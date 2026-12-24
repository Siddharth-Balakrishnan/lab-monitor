"""Read-only node-local dashboard projections from durable node files."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any

from cryptography import x509

from agent.storage.files import read_json
from central_server.durations import power_durations
from heartbeat_node.forwarding import ForwardingState
from heartbeat_node.store import NodeStore
from shared.events import parse_utc, utc_now
from shared.revocation import validate_crl


def _latest(events: list[dict[str, Any]], kind: str) -> str | None:
    matching = [event["event_timestamp"] for event in events if event["event_type"] == kind]
    return max(matching, key=parse_utc) if matching else None


def devices(store: NodeStore) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in store.all_devices():
        if item.get("retired_at") or item["device_id"] not in store.credentials["devices"]:
            continue
        events = store.device_events(item["device_id"])
        results.append({**item,
                        "name": item.get("display_name") or item.get("system_hostname") or item["device_id"],
                        "last_startup": _latest(events, "startup"),
                        "last_shutdown": _latest(events, "shutdown")})
    return results


def event_rows(store: NodeStore) -> list[dict[str, Any]]:
    acknowledged = set(ForwardingState(store.directory / "forwarding-state" / "state.json").read()["acknowledged_event_ids"])
    rows = [{**event, "forwarding_state": "FORWARDED" if event["event_id"] in acknowledged else "PENDING"}
            for event in store.all_events()]
    return sorted(rows, key=lambda item: (parse_utc(item["event_timestamp"]), item["event_id"]), reverse=True)


def overview(store: NodeStore) -> dict[str, Any]:
    items = devices(store)
    counts = Counter(item["status"] for item in items)
    forwarding = ForwardingState(store.directory / "forwarding-state" / "state.json").read()
    event_ids = {item["event_id"] for item in store.all_events()}
    acknowledged = event_ids & set(forwarding["acknowledged_event_ids"])
    try:
        storage_bytes = sum(path.stat().st_size for path in store.directory.rglob("*") if path.is_file() and not path.is_symlink())
    except OSError:
        storage_bytes = None
    return {
        "laboratory_id": store.lab_id,
        "laboratory_name": store.config.get("laboratory_name") or store.lab_id,
        "heartbeat_hostname": store.config.get("heartbeat_hostname") or "Not configured",
        "registered": len(items),
        "counts": {status: counts[status] for status in ("ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN")},
        "pending": len(event_ids - acknowledged),
        "forwarded": len(acknowledged),
        "last_central_status_at": forwarding.get("last_successful_status_at"),
        "last_central_events_at": forwarding.get("last_successful_forward_at"),
        "storage_bytes": storage_bytes,
        "devices": items,
    }


def detail(store: NodeStore, device_id: str, *, now: str | None = None) -> dict[str, Any]:
    device = next(item for item in devices(store) if item["device_id"] == device_id)
    history = sorted(store.device_events(device_id), key=lambda item: (parse_utc(item["event_timestamp"]), item["event_id"]), reverse=True)
    onboarded = device.get("onboarded_at")
    if not onboarded:
        # Legacy node metadata predates onboarding. This fallback is explicitly
        # identified; it must never move earlier than the first observed event.
        onboarded = min((event["event_timestamp"] for event in history), key=parse_utc) if history else utc_now()
    summary = power_durations(history, onboarded_at=onboarded, now=now or utc_now(),
                              current_status=device["status"], current_session_id=device.get("power_session_id"))
    return {"device": device, "events": history, "durations": summary}


def diagnostics(store: NodeStore, *, now: datetime | None = None,
                snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    snapshot = snapshot or overview(store)
    forwarding = ForwardingState(store.directory / "forwarding-state" / "state.json").read()
    renewal = read_json(store.directory / "pki" / "renewal-state.json", {})
    cert_path = store.config.get("tls_cert_file")
    cert_expiry = None
    cert_state = "NOT CONFIGURED"
    if cert_path:
        try:
            certificate = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
            cert_expiry = certificate.not_valid_after_utc.isoformat().replace("+00:00", "Z")
            cert_state = "VALID" if certificate.not_valid_after_utc > current else "EXPIRED"
        except (OSError, ValueError):
            cert_state = "INVALID"
    crl_path = store.directory / "pki" / "crl.pem"
    crl_state = "UNAVAILABLE"
    crl_next = None
    if crl_path.exists() and store.config.get("tls_ca_file"):
        try:
            crl = validate_crl(Path(store.config["tls_ca_file"]).read_bytes(), crl_path.read_bytes(), now=current)
            crl_next = crl.next_update_utc.isoformat().replace("+00:00", "Z") if crl.next_update_utc else None
            crl_state = "VALID"
        except (OSError, ValueError):
            crl_state = "STALE OR INVALID"
    latest = max((stamp for stamp in (forwarding.get("last_successful_status_at"),
                                      forwarding.get("last_successful_forward_at"),
                                      forwarding.get("last_successful_crl_at")) if stamp), default=None, key=parse_utc)
    storage_writable = os.access(store.directory, os.W_OK)
    try:
        volume = os.statvfs(store.directory)
        storage_free_bytes = volume.f_bavail * volume.f_frsize
    except OSError:
        storage_free_bytes = None
    # A past success is evidence of history, not proof of current reachability.
    central_state = "NOT CONFIGURED" if not store.config.get("central_url") else "UNKNOWN"
    if latest and store.config.get("central_url"):
        central_state = "RECENTLY CONNECTED" if (current - parse_utc(latest)).total_seconds() <= 120 else "STALE / UNREACHABLE"
    failure = forwarding.get("last_failure")
    if isinstance(failure, dict) and failure.get("at") and (not latest or parse_utc(failure["at"]) >= parse_utc(latest)):
        central_state = "FORWARDING BLOCKED" if failure.get("stage") in {"events", "status"} else "DEGRADED"
    return {**snapshot, "central_state": central_state, "last_central_communication_at": latest,
            "last_failure": forwarding.get("last_failure"),
            "storage_writable": storage_writable, "storage_free_bytes": storage_free_bytes,
            "certificate_state": cert_state, "certificate_expires_at": cert_expiry,
            "renewal_next_attempt_at": renewal.get("next_attempt_at"),
            "renewal_last_success_at": renewal.get("last_success_at"),
            "renewal_last_error_type": renewal.get("last_error_type"),
            "crl_state": crl_state, "crl_next_update_at": crl_next,
            "service_state": "RUNNING", "last_successful_sync_at": forwarding.get("last_successful_forward_at")}
