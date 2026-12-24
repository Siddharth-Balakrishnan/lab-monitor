"""Durable, bounded-use laboratory device enrollment codes."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from agent.storage.files import atomic_json, read_json
from shared.events import LAB_ID, utc_now

DEFAULT_TTL_HOURS = 24
MAX_TTL_HOURS = 720
MAX_USES = 10_000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class DeviceEnrollment:
    """Owns one-time device codes and the central side of two-hop enrollment."""

    def __init__(self, store, node_enrollment):
        self.store = store
        self.node_enrollment = node_enrollment
        self.path = store.directory / "device-enrollment.json"
        self.credentials_path = store.directory / "device-credentials.json"
        self.state = read_json(self.path, {"schema_version": 1, "codes": {}})
        self.credentials = read_json(self.credentials_path, {"schema_version": 1, "devices": {}})
        if (not isinstance(self.state, dict) or self.state.get("schema_version") != 1
                or not isinstance(self.state.get("codes"), dict)
                or not isinstance(self.credentials, dict) or self.credentials.get("schema_version") != 1
                or not isinstance(self.credentials.get("devices"), dict)):
            raise ValueError("invalid device enrollment state")

    def issue(self, lab_id: str, *, expires_hours: int = DEFAULT_TTL_HOURS,
              max_uses: int = 1, allow_existing: bool = False,
              target_device_id: str | None = None) -> tuple[str, dict[str, Any]]:
        if not LAB_ID.fullmatch(lab_id):
            raise ValueError("invalid laboratory ID")
        if type(expires_hours) is not int or not 1 <= expires_hours <= MAX_TTL_HOURS:
            raise ValueError("expiry must be between 1 and 720 hours")
        if type(max_uses) is not int or not 1 <= max_uses <= MAX_USES:
            raise ValueError("maximum uses must be between 1 and 10000")
        if target_device_id is not None:
            target_device_id = str(UUID(target_device_id))
            if not allow_existing or max_uses != 1:
                raise ValueError("targeted re-enrollment requires explicit authorization and one use")
        elif allow_existing:
            raise ValueError("re-enrollment codes must be restricted to one existing computer")
        with self.store.lock:
            lab = self.store.labs.get(lab_id)
            if not lab or lab.get("retired_at"):
                raise ValueError("active laboratory not found")
            if not lab.get("node_id"):
                raise ValueError("enroll the laboratory heartbeat node first")
            self.node_enrollment._load_ca()
            if target_device_id:
                target = self.store.devices.get(lab_id, {}).get(target_device_id)
                if not target:
                    raise ValueError("target computer is not registered in this laboratory")
                if target.get("retired_at"):
                    raise ValueError("retired computer re-enrollment requires a separate recovery workflow")
            if self.store.config.get("ingest_migration", {}).get("state") in {"staged", "committing", "rolling_back"}:
                raise ValueError("finish or roll back the active domain migration first")
            raw = secrets.token_urlsafe(32)
            code_id = str(UUID(bytes=secrets.token_bytes(16), version=4))
            created = _now()
            row = {"code_hash": _hash(raw), "laboratory_id": lab_id,
                   "created_at": _stamp(created),
                   "expires_at": _stamp(created + timedelta(hours=expires_hours)),
                   "expires_hours": expires_hours, "max_uses": max_uses,
                   "allow_existing": bool(allow_existing), "state": "active",
                   "target_device_id": target_device_id,
                   "successful_uses": 0, "enrollments": {}}
            updated = {"schema_version": 1, "codes": {**self.state["codes"], code_id: row}}
            atomic_json(self.path, updated)
            self.state = updated
            return raw, self.public(row, code_id)

    @staticmethod
    def public(row: dict[str, Any], code_id: str | None = None) -> dict[str, Any]:
        reserved = sum(item.get("state") == "prepared" for item in row.get("enrollments", {}).values())
        remaining = max(0, row["max_uses"] - row["successful_uses"] - reserved)
        status = row.get("state", "revoked")
        if status == "active" and _now() >= datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")):
            status = "expired"
        elif status == "active" and remaining == 0:
            status = "exhausted"
        return {"code_id": code_id, "laboratory_id": row["laboratory_id"],
                "created_at": row["created_at"], "expires_at": row["expires_at"],
                "max_uses": row["max_uses"], "successful_uses": row["successful_uses"],
                "remaining_uses": remaining, "reserved_uses": reserved,
                "allow_existing": row.get("allow_existing", False),
                "target_device_id": row.get("target_device_id"), "status": status}

    def list_for_lab(self, lab_id: str) -> list[dict[str, Any]]:
        with self.store.lock:
            return [self.public(row, code_id) for code_id, row in self.state["codes"].items()
                    if row.get("laboratory_id") == lab_id]

    def revoke(self, lab_id: str, code_id: str) -> bool:
        with self.store.lock:
            row = self.state["codes"].get(code_id)
            if not row or row.get("laboratory_id") != lab_id or row.get("state") != "active":
                return False
            updated = json.loads(json.dumps(self.state))
            updated["codes"][code_id].update(state="revoked", revoked_at=utc_now())
            atomic_json(self.path, updated)
            self.state = updated
            return True

    def prepare(self, *, lab_id: str, node_id: str, code: str, device_id: str,
                request_id: str, hostname: str, display_name: str | None,
                operating_system: str, existing_device: bool = False) -> dict[str, Any]:
        try:
            device_id = str(UUID(device_id))
            request_id = str(UUID(request_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid device or request ID") from None
        if not isinstance(code, str) or not 32 <= len(code) <= 256:
            raise ValueError("invalid device enrollment code")
        if not isinstance(hostname, str) or not hostname.strip() or len(hostname) > 255:
            raise ValueError("invalid system hostname")
        if display_name is not None and (not isinstance(display_name, str) or not display_name.strip() or len(display_name) > 255):
            raise ValueError("invalid display name")
        if operating_system not in {"linux", "windows", "macos"}:
            raise ValueError("invalid operating system")
        with self.store.lock:
            # The API validates the bearer before calling prepare. Recheck the
            # durable node identity so an internal caller cannot cross labs.
            entry = self.store.credentials["nodes"].get(lab_id, {})
            if entry.get("node_id") != node_id or entry.get("retired_at"):
                raise ValueError("node is not authorized for this laboratory")
            code_id = next((key for key, row in self.state["codes"].items()
                            if hmac.compare_digest(row.get("code_hash", ""), _hash(code))), None)
            row = self.state["codes"].get(code_id) if code_id else None
            if not row or row.get("laboratory_id") != lab_id:
                raise ValueError("device enrollment code is invalid for this laboratory")
            if any(request_id in candidate.get("enrollments", {}) and candidate_id != code_id
                   for candidate_id, candidate in self.state["codes"].items()):
                raise ValueError("request ID is already bound to another enrollment code")
            if self.store.labs.get(lab_id, {}).get("retired_at"):
                raise ValueError("laboratory is retired")
            migration = self.store.config.get("ingest_migration")
            if isinstance(migration, dict) and migration.get("state") in {"staged", "committing", "rolling_back"}:
                raise ValueError("finish or roll back the active domain migration before device enrollment")
            if row.get("target_device_id") and row["target_device_id"] != device_id:
                raise ValueError("device enrollment code is restricted to another computer")
            enrollment = row.get("enrollments", {}).get(request_id)
            if enrollment:
                fingerprint = _hash(json.dumps({
                    "laboratory_id": lab_id, "node_id": node_id, "device_id": device_id,
                    "hostname": hostname.strip(),
                    "display_name": display_name.strip() if display_name else None,
                    "operating_system": operating_system,
                }, sort_keys=True, separators=(",", ":")))
                if enrollment.get("request_fingerprint") != fingerprint:
                    raise ValueError("enrollment retry does not match its original request")
                return self._prepared_response(code_id, row, enrollment, lab_id)
            if row.get("state") != "active" or _now() >= datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")):
                raise ValueError("device enrollment code is expired or revoked")
            if self.public(row, code_id)["remaining_uses"] <= 0:
                raise ValueError("device enrollment code has no remaining uses")
            existing = self.credentials["devices"].get(device_id)
            known_device = any(device_id in devices for devices in self.store.devices.values())
            if (existing or known_device or existing_device) and not row.get("allow_existing"):
                raise ValueError("device is already enrolled; administrator must authorize re-enrollment")
            lab = self.store.labs.get(lab_id, {})
            node_url = lab.get("heartbeat_node_url")
            if not node_url:
                hostname_value = lab.get("heartbeat_hostname")
                if not hostname_value:
                    raise ValueError("laboratory heartbeat URL is not configured")
                node_url = f"https://{hostname_value}:8201"
            seed = self.node_enrollment._load_ca()[2]
            token = hmac.new(seed, ("device-token\0" + code_id + "\0" + request_id + "\0" + device_id).encode(), hashlib.sha256).hexdigest()
            enrollment = {"request_id": request_id, "device_id": device_id,
                          "hostname": hostname.strip(), "display_name": display_name.strip() if display_name else None,
                          "operating_system": operating_system, "node_id": node_id,
                          "existing_device": bool(existing_device or known_device or existing),
                          "request_fingerprint": _hash(json.dumps({
                              "laboratory_id": lab_id, "node_id": node_id, "device_id": device_id,
                              "hostname": hostname.strip(),
                              "display_name": display_name.strip() if display_name else None,
                              "operating_system": operating_system,
                          }, sort_keys=True, separators=(",", ":"))),
                          "token_hash": _hash(token), "state": "prepared", "prepared_at": utc_now()}
            updated = json.loads(json.dumps(self.state))
            updated_row = updated["codes"][code_id]
            updated_row.setdefault("enrollments", {})[request_id] = enrollment
            atomic_json(self.path, updated)
            self.state = updated
            return {"schema_version": 1, "laboratory_id": lab_id, "device_id": device_id,
                    "request_id": request_id, "device_credential": token,
                    "heartbeat_node_url": node_url, "tls_ca_pem": self.node_enrollment.ca_cert_path.read_text(encoding="ascii"),
                    "crl_pem": (self.node_enrollment.directory / "crl.pem").read_text(encoding="ascii"),
                    "existing_device": enrollment["existing_device"],
                    "onboarded_at": (self.store.devices.get(lab_id, {}).get(device_id, {}).get("onboarded_at")
                                     or enrollment["prepared_at"]),
                    "central_enrollment_state": "prepared"}

    def _prepared_response(self, code_id: str, row: dict[str, Any], enrollment: dict[str, Any], lab_id: str) -> dict[str, Any]:
        seed = self.node_enrollment._load_ca()[2]
        token = hmac.new(seed, ("device-token\0" + code_id
                                 + "\0" + enrollment["request_id"] + "\0" + enrollment["device_id"]).encode(), hashlib.sha256).hexdigest()
        lab = self.store.labs[lab_id]
        node_url = lab.get("heartbeat_node_url") or f"https://{lab['heartbeat_hostname']}:8201"
        return {"schema_version": 1, "laboratory_id": lab_id, "device_id": enrollment["device_id"],
                "request_id": enrollment["request_id"], "device_credential": token,
                "heartbeat_node_url": node_url, "tls_ca_pem": self.node_enrollment.ca_cert_path.read_text(encoding="ascii"),
                "crl_pem": (self.node_enrollment.directory / "crl.pem").read_text(encoding="ascii"),
                "existing_device": enrollment.get("existing_device", False),
                "onboarded_at": (self.store.devices.get(lab_id, {}).get(enrollment["device_id"], {}).get("onboarded_at")
                                 or enrollment["prepared_at"]),
                "central_enrollment_state": enrollment.get("state", "prepared")}

    def commit(self, *, lab_id: str, node_id: str, device_id: str, request_id: str) -> dict[str, Any]:
        try:
            device_id, request_id = str(UUID(device_id)), str(UUID(request_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid device or request ID") from None
        with self.store.lock:
            code_id = next((key for key, row in self.state["codes"].items()
                            if request_id in row.get("enrollments", {})), None)
            if not code_id:
                raise ValueError("device enrollment request not found")
            row = self.state["codes"][code_id]
            enrollment = row["enrollments"][request_id]
            if row["laboratory_id"] != lab_id or enrollment["device_id"] != device_id or enrollment["node_id"] != node_id:
                raise ValueError("device enrollment authorization mismatch")
            if enrollment["state"] == "committed":
                return {"schema_version": 1, "state": "committed", "device_id": device_id}
            if enrollment["state"] != "prepared":
                raise ValueError("device enrollment is not prepared")
            existing = self.credentials["devices"].get(device_id)
            same = existing and (existing.get("active_token_hash") == enrollment["token_hash"]
                                 or existing.get("pending_token_hash") == enrollment["token_hash"])
            if existing and not same and not row.get("allow_existing"):
                raise ValueError("device identity already has central credentials")
            record = {"laboratory_id": lab_id, "node_id": node_id,
                      "active_token_hash": None if enrollment.get("existing_device") else enrollment["token_hash"],
                      "pending_token_hash": enrollment["token_hash"] if enrollment.get("existing_device") else None,
                      "state": "rotation_pending" if enrollment.get("existing_device") else "active",
                      "created_at": enrollment["prepared_at"],
                      "system_hostname": enrollment["hostname"], "display_name": enrollment["display_name"],
                      "operating_system": enrollment["operating_system"]}
            credentials = json.loads(json.dumps(self.credentials))
            if not same:
                credentials["devices"][device_id] = record
                atomic_json(self.credentials_path, credentials)
                self.credentials = credentials
            metadata = {"schema_version": 1, "laboratory_id": lab_id, "device_id": device_id,
                        "system_hostname": enrollment["hostname"], "display_name": enrollment["display_name"],
                        "operating_system": enrollment["operating_system"], "last_known_status": "NEVER SEEN",
                        "last_snapshot_generated_at": None, "last_heartbeat_received_at": None,
                        "onboarded_at": enrollment["prepared_at"], "onboarding_source": "device_enrollment",
                        "enrollment_state": "active", "retired_at": None}
            prior = self.store.devices.get(lab_id, {}).get(device_id)
            if prior:
                merged = {**prior, "system_hostname": enrollment["hostname"],
                          "display_name": enrollment["display_name"],
                          "operating_system": enrollment["operating_system"],
                          "enrollment_state": "rotation_pending" if enrollment.get("existing_device") else "active"}
                atomic_json(self.store._device_dir(lab_id, device_id) / "device.json", merged)
                self.store.devices[lab_id][device_id] = merged
            else:
                self.store.register_enrolled_device(metadata)
            updated = json.loads(json.dumps(self.state))
            updated_enrollment = updated["codes"][code_id]["enrollments"][request_id]
            updated_enrollment.update(state="committed", committed_at=utc_now())
            updated["codes"][code_id]["successful_uses"] += 1
            if updated["codes"][code_id]["successful_uses"] >= updated["codes"][code_id]["max_uses"]:
                updated["codes"][code_id]["state"] = "exhausted"
            atomic_json(self.path, updated)
            self.state = updated
            return {"schema_version": 1, "state": "committed", "device_id": device_id}

    def confirm_rotation(self, *, lab_id: str, node_id: str, device_id: str, token_hash: str) -> dict[str, Any]:
        try:
            device_id = str(UUID(device_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid device ID") from None
        if not isinstance(token_hash, str) or len(token_hash) != 64:
            raise ValueError("invalid credential confirmation")
        with self.store.lock:
            record = self.credentials["devices"].get(device_id)
            if (not record or record.get("laboratory_id") != lab_id or record.get("node_id") != node_id
                    or not record.get("pending_token_hash")
                    or not hmac.compare_digest(record["pending_token_hash"], token_hash)):
                raise ValueError("no matching pending credential rotation")
            updated = json.loads(json.dumps(self.credentials))
            updated["devices"][device_id].update(active_token_hash=token_hash,
                                                   pending_token_hash=None, state="active",
                                                   credential_confirmed_at=utc_now())
            atomic_json(self.credentials_path, updated)
            self.credentials = updated
            metadata = dict(self.store.devices[lab_id][device_id])
            metadata["enrollment_state"] = "active"
            atomic_json(self.store._device_dir(lab_id, device_id) / "device.json", metadata)
            self.store.devices[lab_id][device_id] = metadata
            return {"schema_version": 1, "state": "active", "device_id": device_id}

    def retire(self, lab_id: str, device_id: str) -> dict[str, Any]:
        try:
            device_id = str(UUID(device_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid device ID") from None
        with self.store.lock:
            metadata = self.store.devices.get(lab_id, {}).get(device_id)
            if not metadata:
                raise ValueError("computer not found in this laboratory")
            if metadata.get("retired_at"):
                return {"device_id": device_id, "state": "retired"}
            credentials = json.loads(json.dumps(self.credentials))
            record = credentials["devices"].get(device_id)
            if record:
                record.update(state="retired", active_token_hash=None,
                              pending_token_hash=None, retired_at=utc_now())
            atomic_json(self.credentials_path, credentials)
            self.credentials = credentials
            updated = dict(metadata)
            updated.update(retired_at=utc_now(), enrollment_state="retired",
                           node_revocation_state="pending")
            atomic_json(self.store._device_dir(lab_id, device_id) / "device.json", updated)
            self.store.devices[lab_id][device_id] = updated
            return {"device_id": device_id, "state": "retired", "node_revocation": "pending_sync"}

    def acknowledge_retirements(self, *, lab_id: str, node_id: str, device_ids: list[str]) -> None:
        entry = self.store.credentials["nodes"].get(lab_id, {})
        if entry.get("node_id") != node_id or entry.get("retired_at"):
            raise ValueError("node is not authorized for this laboratory")
        normalized = [str(UUID(device_id)) for device_id in device_ids]
        with self.store.lock:
            for device_id in normalized:
                metadata = self.store.devices.get(lab_id, {}).get(device_id)
                if not metadata or not metadata.get("retired_at"):
                    raise ValueError("node acknowledgment includes a non-retired device")
            for device_id in normalized:
                metadata = dict(self.store.devices[lab_id][device_id])
                metadata["node_revocation_state"] = "acknowledged"
                atomic_json(self.store._device_dir(lab_id, device_id) / "device.json", metadata)
                self.store.devices[lab_id][device_id] = metadata
