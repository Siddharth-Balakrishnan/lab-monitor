"""Authenticated central ingestion and read-only query API."""

from __future__ import annotations

import csv
import io
import json
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from central_server.store import CentralStore
from central_server.node_enrollment import NodeEnrollment
from heartbeat_node.store import valid_id
from shared.events import LAB_ID, parse_utc

MAX_BODY = 1_048_576


def create_app(directory: Path, *, store: CentralStore | None = None,
               allow_local_http_enrollment: bool = False) -> FastAPI:
    repository = store or CentralStore(directory)
    enrollment = NodeEnrollment(repository)
    app = FastAPI(title="Lab Monitor Central", version="1")
    app.state.store = repository
    app.state.node_enrollment = enrollment
    app.state.allow_local_http_enrollment = allow_local_http_enrollment
    enrollment_attempts: dict[str, deque[float]] = defaultdict(deque)

    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or len(header) > 256:
            raise HTTPException(401, "bearer credential required")
        return header[7:]

    def admin(request: Request) -> None:
        if not repository.authenticate_admin(bearer(request)):
            raise HTTPException(401, "invalid administrator credential")

    def node(request: Request, body: dict[str, Any]) -> str:
        lab_id = body.get("laboratory_id")
        node_id = body.get("node_id")
        if body.get("schema_version") != 1 or not isinstance(lab_id, str) or not LAB_ID.fullmatch(lab_id) or not isinstance(node_id, str):
            raise HTTPException(400, "invalid node envelope")
        try:
            valid_id(node_id)
        except ValueError:
            raise HTTPException(400, "invalid node ID") from None
        if not repository.authenticate_node(lab_id, node_id, bearer(request)):
            raise HTTPException(401, "node not authorized for laboratory")
        return lab_id

    def node_identity(request: Request, body: dict[str, Any]) -> tuple[str, str]:
        lab_id = node(request, body)
        return lab_id, valid_id(body["node_id"])

    async def json_body(request: Request) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "JSON required")
        try:
            if request.headers.get("content-length") and int(request.headers["content-length"]) > MAX_BODY:
                raise HTTPException(413, "request too large")
        except ValueError:
            raise HTTPException(400, "invalid content length") from None
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "request too large")
        try:
            value = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "invalid JSON") from None
        if not isinstance(value, dict):
            raise HTTPException(400, "JSON object required")
        return value

    def filters(request: Request) -> dict[str, Any]:
        values = dict(request.query_params)
        allowed = {"laboratory_id", "device_id", "name", "operating_system", "event_type", "from", "to", "power_session_id", "offset", "limit"}
        if values.keys() - allowed:
            raise HTTPException(400, "unsupported filter")
        if values.get("laboratory_id") and not LAB_ID.fullmatch(values["laboratory_id"]):
            raise HTTPException(400, "invalid laboratory ID")
        if values.get("device_id"):
            try:
                values["device_id"] = valid_id(values["device_id"])
            except ValueError:
                raise HTTPException(400, "invalid device ID") from None
        for key in ("from", "to"):
            if values.get(key):
                try:
                    parse_utc(values[key])
                except ValueError:
                    raise HTTPException(400, f"invalid {key} timestamp") from None
        return {"lab_id": values.get("laboratory_id"), "device_id": values.get("device_id"), "name": values.get("name"), "operating_system": values.get("operating_system"), "event_type": values.get("event_type"), "from_at": values.get("from"), "to_at": values.get("to"), "power_session_id": values.get("power_session_id")}

    def page(request: Request, items: list[Any]) -> dict[str, Any]:
        try:
            offset = int(request.query_params.get("offset", "0"))
            limit = int(request.query_params.get("limit", "100"))
        except ValueError:
            raise HTTPException(400, "invalid pagination") from None
        if offset < 0 or not 1 <= limit <= 1000:
            raise HTTPException(400, "invalid pagination")
        return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    def enrollment_rate_limit(request: Request) -> None:
        address = request.client.host if request.client else "unknown"
        now = time.monotonic()
        bucket = enrollment_attempts[address]
        while bucket and now - bucket[0] > 60:
            bucket.popleft()
        if len(bucket) >= 12:
            raise HTTPException(429, "enrollment request rate exceeded")
        bucket.append(now)

    def require_enrollment_tls(request: Request) -> None:
        if request.url.scheme == "https":
            return
        if allow_local_http_enrollment and request.client and request.client.host in {"127.0.0.1", "::1", "testclient"}:
            return
        raise HTTPException(400, "HTTPS is required for heartbeat enrollment")

    @app.post("/api/v1/node-enrollment/redeem")
    async def redeem_node_enrollment(request: Request) -> dict[str, str]:
        require_enrollment_tls(request)
        enrollment_rate_limit(request)
        body = await json_body(request)
        if set(body) != {"schema_version", "laboratory_id", "enrollment_code", "node_id", "request_id", "csr_pem"} or body.get("schema_version") != 1:
            raise HTTPException(400, "invalid enrollment request")
        lab_id = body.get("laboratory_id")
        if not isinstance(lab_id, str) or not LAB_ID.fullmatch(lab_id):
            raise HTTPException(400, "invalid laboratory ID")
        try:
            return enrollment.redeem(lab_id, body["enrollment_code"], body["node_id"], body["csr_pem"], body["request_id"])
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/v1/nodes/certificate/renew")
    async def renew_node_certificate(request: Request) -> dict[str, str]:
        require_enrollment_tls(request)
        enrollment_rate_limit(request)
        body = await json_body(request)
        try:
            lab_id, node_id = node_identity(request, body)
            if set(body) != {"schema_version", "laboratory_id", "node_id", "csr_pem"}:
                raise HTTPException(400, "invalid renewal request")
            return enrollment.renew(lab_id, node_id, body["csr_pem"])
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/v1/pki/ca.pem")
    def public_ca() -> Response:
        if not enrollment.ca_cert_path.is_file():
            raise HTTPException(404, "public CA certificate unavailable")
        return Response(enrollment.ca_cert_path.read_bytes(), media_type="application/x-pem-file",
                        headers={"Cache-Control": "public, max-age=300"})

    @app.get("/api/v1/pki/crl.pem")
    def certificate_revocation_list() -> Response:
        path = enrollment.directory / "crl.pem"
        if not path.is_file():
            raise HTTPException(404, "certificate revocation list unavailable")
        return Response(path.read_bytes(), media_type="application/x-pem-file",
                        headers={"Cache-Control": "public, max-age=300"})

    @app.post("/api/v1/node/events", include_in_schema=False)
    @app.post("/api/v1/nodes/events/batch")
    async def events_batch(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        lab_id = node(request, body)
        events = body.get("events")
        if not isinstance(events, list) or not 1 <= len(events) <= 100:
            raise HTTPException(400, "event count must be 1..100")
        try:
            return repository.ingest_events(lab_id, events)
        except OSError:
            raise HTTPException(503, "durable storage unavailable") from None

    @app.post("/api/v1/node/status", include_in_schema=False)
    @app.post("/api/v1/nodes/heartbeat")
    async def node_heartbeat(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        lab_id = node(request, body)
        try:
            received = repository.receive_part(lab_id, body)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(400, "invalid or stale node snapshot") from None
        except OSError:
            raise HTTPException(503, "durable storage unavailable") from None
        return {"schema_version": 1, "received_at": received}

    @app.post("/api/v1/nodes/config")
    async def node_config(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        lab_id, node_id = node_identity(request, body)
        return {"schema_version": 1, "migration": repository.node_migration(lab_id, node_id)}

    @app.post("/api/v1/nodes/config/ack")
    async def node_config_ack(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        lab_id, node_id = node_identity(request, body)
        if not isinstance(body.get("migration_id"), str) or not isinstance(body.get("state"), str):
            raise HTTPException(400, "invalid migration acknowledgment")
        active_url = body.get("active_url")
        if active_url is not None and not isinstance(active_url, str):
            raise HTTPException(400, "invalid active URL")
        try:
            state = repository.acknowledge_node_migration(lab_id, node_id, body["migration_id"], body["state"], active_url)
        except ValueError:
            raise HTTPException(400, "invalid migration acknowledgment") from None
        return {"schema_version": 1, "migration_state": state["migration"]["state"] if state["migration"] else None}

    @app.get("/api/v1/laboratories")
    def laboratories(request: Request) -> list[dict[str, Any]]:
        admin(request)
        return [repository.lab(lab) for lab in sorted(repository.labs)]

    @app.get("/api/v1/laboratories/{lab_id}")
    def laboratory(request: Request, lab_id: str) -> dict[str, Any]:
        admin(request)
        if not LAB_ID.fullmatch(lab_id):
            raise HTTPException(400, "invalid laboratory ID")
        if lab_id not in repository.labs:
            raise HTTPException(404, "laboratory not found")
        return repository.lab(lab_id)

    @app.get("/api/v1/laboratories/{lab_id}/devices")
    def lab_devices(request: Request, lab_id: str) -> dict[str, Any]:
        admin(request)
        if not LAB_ID.fullmatch(lab_id):
            raise HTTPException(400, "invalid laboratory ID")
        if lab_id not in repository.labs:
            raise HTTPException(404, "laboratory not found")
        return page(request, [repository.device(lab_id, device) for device in sorted(repository.devices[lab_id])])

    @app.get("/api/v1/devices")
    def devices(request: Request) -> dict[str, Any]:
        admin(request)
        return page(request, [repository.device(lab, device) for lab in sorted(repository.labs) for device in sorted(repository.devices[lab])])

    @app.get("/api/v1/devices/{device_id}")
    def device(request: Request, device_id: str) -> dict[str, Any]:
        admin(request)
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        for lab in repository.labs:
            if normalized in repository.devices[lab]:
                return repository.device(lab, normalized)
        raise HTTPException(404, "device not found")

    @app.get("/api/v1/devices/{device_id}/events")
    def device_events(request: Request, device_id: str) -> dict[str, Any]:
        admin(request)
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        return page(request, repository.query_events(**{**filters(request), "device_id": normalized}))

    @app.get("/api/v1/events")
    def events(request: Request) -> dict[str, Any]:
        admin(request)
        return page(request, repository.query_events(**filters(request)))

    @app.get("/api/v1/summary")
    def summary(request: Request) -> dict[str, int]:
        admin(request)
        return repository.summary()

    @app.get("/api/v1/export/jsonl")
    def export_jsonl(request: Request) -> Response:
        admin(request)
        records = repository.query_events(**filters(request))
        return Response("".join(json.dumps(event, separators=(",", ":")) + "\n" for event in records), media_type="application/x-ndjson")

    @app.get("/api/v1/export/csv")
    def export_csv(request: Request) -> Response:
        admin(request)
        records = repository.query_events(**filters(request))
        buffer = io.StringIO()
        fields = ["schema_version", "event_id", "device_id", "laboratory_id", "system_hostname", "display_name", "operating_system", "power_session_id", "event_type", "event_timestamp", "timestamp_source", "metadata"]
        writer = csv.DictWriter(buffer, fieldnames=fields)
        writer.writeheader()
        for event in records:
            writer.writerow({key: json.dumps(event[key]) if key == "metadata" and key in event else event.get(key, "") for key in fields})
        return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=lab-monitor-events.csv"})

    from central_server.dashboard import install_dashboard
    install_dashboard(app, repository)
    return app
