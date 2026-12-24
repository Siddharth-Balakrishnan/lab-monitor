"""FastAPI ingestion and administrative read endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
from contextlib import asynccontextmanager
import asyncio
import logging
import threading
import time
from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
import httpx

from heartbeat_node.store import NodeStore, valid_id
from heartbeat_node.central import HTTPCentralForwarder, NodeCentralWorker
from shared.events import SYSTEMS, parse_utc

MAX_BODY = 1_048_576


def create_app(directory: Path, *, store: NodeStore | None = None,
               certificate_restart: Callable[[], None] | None = None) -> FastAPI:
    repository = store or NodeStore(directory)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        config = repository.config
        if not config.get("central_url"):
            yield
            return
        forwarder = HTTPCentralForwarder(config["central_url"], Path(config["central_credential_file"]), config["node_id"])
        worker = NodeCentralWorker(repository, forwarder)
        stop = threading.Event()
        from heartbeat_node.enrollment import NodeCertificateRenewer
        renewer = NodeCertificateRenewer(repository.directory)

        def loop() -> None:
            while not stop.is_set():
                worker.tick()
                stop.wait(1)

        thread = threading.Thread(target=loop, name="central-forwarding", daemon=True)
        thread.start()

        def renewal_loop() -> None:
            while not stop.is_set():
                if renewer.tick():
                    if certificate_restart is not None:
                        certificate_restart()
                    else:
                        logging.getLogger("lab_monitor.node.renewal").error(
                            "certificate renewed but no supervised process restart callback is configured")
                stop.wait(60)

        renewal_thread = threading.Thread(target=renewal_loop, name="node-certificate-renewal", daemon=True)
        renewal_thread.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 6)
            await asyncio.to_thread(renewal_thread.join, 6)
            forwarder.close()

    app = FastAPI(title="Lab Monitor Heartbeat Node", version="1", lifespan=lifespan)
    app.state.store = repository
    enrollment_attempts: dict[str, deque[float]] = defaultdict(deque)

    def limit_device_enrollment(request: Request) -> None:
        address = request.client.host if request.client else "unknown"
        now = time.monotonic()
        bucket = enrollment_attempts[address]
        while bucket and now - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= 12:
            raise HTTPException(429, "device enrollment rate exceeded")
        bucket.append(now)

    def token(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or len(header) > 256:
            raise HTTPException(401, "bearer credential required")
        return header[7:]

    def device_auth(request: Request, device_id: str) -> str:
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        if not repository.authenticate(normalized, token(request)):
            raise HTTPException(401, "invalid device credential")
        return normalized

    def admin_auth(request: Request) -> None:
        if not repository.authenticate_admin(token(request)):
            raise HTTPException(401, "invalid administrator credential")

    async def json_body(request: Request) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "JSON required")
        try:
            if request.headers.get("content-length") and int(request.headers["content-length"]) > MAX_BODY:
                raise HTTPException(413, "request too large")
        except ValueError:
            raise HTTPException(400, "invalid content length") from None
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(413, "request too large")
        try:
            import json
            value = json.loads(body)
        except ValueError:
            raise HTTPException(400, "invalid JSON") from None
        if not isinstance(value, dict):
            raise HTTPException(400, "JSON object required")
        return value

    def envelope(body: dict[str, Any]) -> str:
        if body.get("schema_version") != 1 or body.get("laboratory_id") != repository.lab_id or not isinstance(body.get("device_id"), str):
            raise HTTPException(400, "invalid envelope")
        return body["device_id"]

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "laboratory_id": repository.lab_id}

    @app.post("/api/v1/agent/heartbeat", include_in_schema=False)
    @app.post("/api/v1/heartbeats")
    async def heartbeat(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        device_id = device_auth(request, envelope(body))
        if not isinstance(body.get("power_session_id"), str) or not body["power_session_id"] or len(body["power_session_id"]) > 255 or not isinstance(body.get("system_hostname"), str) or not body["system_hostname"] or len(body["system_hostname"]) > 255 or body.get("operating_system") not in SYSTEMS:
            raise HTTPException(400, "invalid heartbeat")
        if body.get("display_name") is not None and (not isinstance(body["display_name"], str) or len(body["display_name"]) > 255):
            raise HTTPException(400, "invalid display name")
        try:
            parse_utc(body.get("sent_at"))
        except ValueError:
            raise HTTPException(400, "invalid sent_at") from None
        try:
            received_at = repository.heartbeat(device_id, body)
        except OSError:
            raise HTTPException(503, "durable storage unavailable") from None
        return {"schema_version": 1, "received_at": received_at}

    @app.post("/api/v1/agent/events", include_in_schema=False)
    @app.post("/api/v1/events/batch")
    async def batch(request: Request) -> dict[str, Any]:
        body = await json_body(request)
        device_id = device_auth(request, envelope(body))
        events = body.get("events")
        if not isinstance(events, list) or not 1 <= len(events) <= 100:
            raise HTTPException(400, "event count must be 1..100")
        try:
            return repository.ingest_events(device_id, events)
        except OSError:
            raise HTTPException(503, "durable storage unavailable") from None

    @app.post("/api/v1/devices/enroll")
    async def enroll_device(request: Request) -> Response:
        limit_device_enrollment(request)
        body = await json_body(request)
        expected = {"schema_version", "laboratory_id", "device_id", "request_id", "enrollment_code",
                    "system_hostname", "display_name", "operating_system"}
        if set(body) != expected or body.get("schema_version") != 1 or body.get("laboratory_id") != repository.lab_id:
            raise HTTPException(400, "invalid device enrollment request")
        try:
            device_id = valid_id(body["device_id"])
            from uuid import UUID
            request_id = str(UUID(body["request_id"]))
            if not isinstance(body["enrollment_code"], str) or len(body["enrollment_code"]) > 256:
                raise ValueError("invalid enrollment code")
            central_url = repository.config.get("central_url")
            credential_file = repository.config.get("central_credential_file")
            node_id = repository.config.get("node_id")
            if not central_url or not credential_file or not node_id:
                raise HTTPException(503, "node central enrollment is not configured")
            from heartbeat_node.central import HTTPCentralForwarder
            forwarder = HTTPCentralForwarder(central_url, Path(credential_file), node_id,
                                             timeout=5.0)
            try:
                registration = forwarder.prepare_device_enrollment({
                    "schema_version": 1, "laboratory_id": repository.lab_id, "node_id": node_id,
                    "enrollment_code": body["enrollment_code"], "device_id": device_id,
                    "request_id": request_id, "system_hostname": body["system_hostname"],
                    "display_name": body["display_name"], "operating_system": body["operating_system"],
                    "existing_device": device_id in repository.devices})
                if (registration.get("laboratory_id") != repository.lab_id
                        or registration.get("device_id") != device_id
                        or registration.get("request_id") != request_id):
                    raise ValueError("central enrollment response identity mismatch")
                metadata = {"schema_version": 1, "laboratory_id": repository.lab_id,
                            "device_id": device_id, "system_hostname": body["system_hostname"],
                            "display_name": body["display_name"], "operating_system": body["operating_system"],
                            "onboarded_at": registration.get("onboarded_at"),
                            "enrollment_state": "active", "central_enrollment_state": "pending"}
                state = repository.register_enrolled_device(
                    device_id, registration["device_credential"], metadata,
                    replace_existing=bool(registration.get("existing_device")))
                if not repository.credential_matches(device_id, registration["device_credential"]):
                    raise HTTPException(503, "node could not authenticate the enrolled device")
                repository.mark_enrollment_pending(device_id, request_id)
                ca_path = Path(repository.config.get("tls_ca_file") or (repository.directory / "pki" / "central-ca.pem"))
                from agent.storage.files import atomic_write
                from shared.revocation import persist_crl
                atomic_write(ca_path, registration["tls_ca_pem"].encode("ascii"), mode=0o600)
                persist_crl(ca_path, repository.directory / "pki" / "crl.pem",
                            registration["crl_pem"].encode("ascii"))
                central_state = "pending"
                try:
                    forwarder.commit_device_enrollment(repository.lab_id, device_id, request_id)
                    repository.complete_enrollment_commit(request_id)
                    central_state = "committed"
                except Exception:
                    # Local auth is durable and central already has a durable
                    # prepared reservation. The node worker retries commit.
                    pass
                response = Response(content=__import__("json").dumps({
                    "schema_version": 1, "laboratory_id": repository.lab_id,
                    "device_id": device_id, "device_credential": registration["device_credential"],
                    "heartbeat_node_url": registration["heartbeat_node_url"],
                    "tls_ca_pem": registration["tls_ca_pem"], "crl_pem": registration["crl_pem"],
                    "central_enrollment_state": central_state,
                    "credential_state": state}), media_type="application/json",
                    headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})
                return response
            finally:
                forwarder.close()
        except HTTPException:
            raise
        except httpx.HTTPStatusError as exc:
            status = 503 if exc.response.status_code >= 500 else 400
            raise HTTPException(status, "central rejected or could not complete enrollment") from None
        except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError) as exc:
            raise HTTPException(503 if isinstance(exc, (OSError, httpx.HTTPError)) else 400,
                                f"device enrollment failed: {type(exc).__name__}") from None

    @app.get("/api/v1/pki/crl.pem")
    def node_crl() -> Response:
        path = repository.directory / "pki" / "crl.pem"
        if not path.is_file():
            raise HTTPException(503, "cached signed revocation list unavailable")
        return Response(path.read_bytes(), media_type="application/x-pem-file",
                        headers={"Cache-Control": "no-store, max-age=0"})

    @app.get("/api/v1/diagnostics/device/{device_id}")
    def diagnostic_device(request: Request, device_id: str) -> dict[str, Any]:
        normalized = device_auth(request, device_id)
        from heartbeat_node.forwarding import ForwardingState
        forwarding = ForwardingState(repository.directory / "forwarding-state" / "state.json").read()
        pending = len([event for event in repository.all_events() if event["event_id"] not in set(forwarding["acknowledged_event_ids"])])
        metadata = repository.devices[normalized]
        return {"schema_version": 1, "laboratory_id": repository.lab_id,
                "device_id": normalized, "last_heartbeat_received_at": metadata.get("last_heartbeat_received_at"),
                "central_configured": bool(repository.config.get("central_url")),
                "last_successful_forward_at": forwarding.get("last_successful_forward_at"),
                "last_successful_status_at": forwarding.get("last_successful_status_at"),
                "pending_central_events": pending}

    @app.get("/api/v1/devices")
    def devices(request: Request) -> list[dict[str, Any]]:
        admin_auth(request)
        return repository.all_devices()

    @app.get("/api/v1/devices/{device_id}")
    def device(request: Request, device_id: str) -> dict[str, Any]:
        admin_auth(request)
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        if normalized not in repository.devices:
            raise HTTPException(404, "device not found")
        return repository.device(normalized)

    @app.get("/api/v1/devices/{device_id}/events")
    def device_events(request: Request, device_id: str) -> list[dict[str, Any]]:
        admin_auth(request)
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        if normalized not in repository.devices:
            raise HTTPException(404, "device not found")
        return repository.device_events(normalized)

    from heartbeat_node.dashboard import create_dashboard_app
    app.state.dashboard_app = create_dashboard_app(repository)
    if repository.config.get("tls_cert_file") and repository.config.get("tls_key_file"):
        app.mount("/dashboard", app.state.dashboard_app)

    return app
