"""FastAPI ingestion and administrative read endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from contextlib import asynccontextmanager
import asyncio
import threading

from fastapi import FastAPI, HTTPException, Request

from heartbeat_node.store import NodeStore, valid_id
from heartbeat_node.central import HTTPCentralForwarder, NodeCentralWorker
from shared.events import SYSTEMS, parse_utc

MAX_BODY = 1_048_576


def create_app(directory: Path, *, store: NodeStore | None = None) -> FastAPI:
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

        def loop() -> None:
            while not stop.is_set():
                worker.tick()
                stop.wait(1)

        thread = threading.Thread(target=loop, name="central-forwarding", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 6)
            forwarder.close()

    app = FastAPI(title="Lab Monitor Heartbeat Node", version="1", lifespan=lifespan)
    app.state.store = repository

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

    return app
