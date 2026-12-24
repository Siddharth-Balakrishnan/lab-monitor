"""Offline-capable, read-only heartbeat dashboard with separate local login."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
from datetime import datetime, time, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from agent.storage.files import atomic_json, read_json
from central_server.admin_credentials import hash_password, verify_password
from central_server.browser_auth import BrowserAuth
from central_server.dashboard import format_duration, format_filter_date, format_local_timestamp, parse_filter_date
from heartbeat_node.dashboard_data import detail, devices, diagnostics, event_rows, overview
from heartbeat_node.store import NodeStore, valid_id
from shared.events import parse_utc, utc_now


ASSETS = Path(__file__).resolve().parent / "dashboard_assets"
CENTRAL_STATIC = Path(__file__).resolve().parents[1] / "central_server" / "dashboard_assets" / "static"
AUTH_FILE = "dashboard-auth.json"
COOKIE = "lab_monitor_node_session"
LOGIN_COOKIE = "lab_monitor_node_login"
ZONE = "Asia/Kolkata"


def set_dashboard_password(directory: Path, password: str) -> None:
    """Store only an Argon2id hash; CLI and installer collect password privately."""
    atomic_json(directory / AUTH_FILE, {"schema_version": 1, "password_hash": hash_password(password)})


def create_dashboard_app(store: NodeStore) -> FastAPI:
    app = FastAPI(title="Lab Monitor Local Heartbeat Dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    env = Environment(loader=FileSystemLoader(ASSETS / "templates"), autoescape=select_autoescape(["html"]))
    env.filters["local"] = lambda value: format_local_timestamp(value, ZONE)
    env.filters["duration"] = format_duration
    env.filters["date_input"] = format_filter_date
    asset_hash = hashlib.sha256((CENTRAL_STATIC / "dashboard.css").read_bytes() + (ASSETS / "static" / "node.js").read_bytes()).hexdigest()[:12]
    app.mount("/assets", StaticFiles(directory=CENTRAL_STATIC), name="node-dashboard-central-assets")
    app.mount("/node-assets", StaticFiles(directory=ASSETS / "static"), name="node-dashboard-assets")

    def password_hash() -> str | None:
        value = read_json(store.directory / AUTH_FILE, {})
        return value.get("password_hash") if isinstance(value, dict) else None

    def verify(password: str) -> bool:
        encoded = password_hash()
        return bool(encoded and verify_password(password, encoded))

    auth = BrowserAuth(verify)
    app.state.browser_auth = auth
    last_hash = password_hash()

    def root(request: Request) -> str:
        return request.scope.get("root_path", "").rstrip("/")

    def current_session(request: Request):
        nonlocal last_hash
        encoded = password_hash()
        if encoded != last_hash:
            auth.revoke_all()
            last_hash = encoded
        session = auth.get(request.cookies.get(COOKIE))
        if session is None:
            raise HTTPException(401, "node dashboard session required")
        return session

    def render(request: Request, template: str, **values) -> HTMLResponse:
        session = current_session(request)
        html = env.get_template(template).render(base=root(request), path=request.url.path,
                                                csrf=session.csrf, zone=ZONE, asset_hash=asset_hash,
                                                **values)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    async def form_data(request: Request) -> dict:
        if request.headers.get("content-length"):
            try:
                if int(request.headers["content-length"]) > 16_384:
                    raise HTTPException(413, "form too large")
            except ValueError:
                raise HTTPException(400, "invalid content length") from None
        if len(await request.body()) > 16_384:
            raise HTTPException(413, "form too large")
        return dict(await request.form())

    def filtered(request: Request) -> list[dict]:
        query = request.query_params
        if set(query) - {"device_id", "operating_system", "event_type", "from", "to", "page"}:
            raise HTTPException(400, "unsupported event filter")
        device_id = query.get("device_id", "")
        if device_id:
            try:
                device_id = valid_id(device_id)
            except ValueError:
                raise HTTPException(400, "invalid device ID") from None
        kind = query.get("event_type", "")
        if kind and kind not in {"startup", "shutdown", "unexpected_shutdown"}:
            raise HTTPException(400, "invalid event type")
        system = query.get("operating_system", "")
        if system and system not in {"linux", "windows", "macos"}:
            raise HTTPException(400, "invalid operating system")
        try:
            start = (datetime.combine(parse_filter_date(query["from"]), time.min, ZoneInfo(ZONE)).astimezone(timezone.utc)
                     if query.get("from") else None)
            end = (datetime.combine(parse_filter_date(query["to"]), time.min, ZoneInfo(ZONE)).astimezone(timezone.utc)
                   if query.get("to") else None)
        except ValueError:
            raise HTTPException(400, "invalid date filter") from None
        return [event for event in event_rows(store)
                if (not device_id or event["device_id"] == device_id)
                and (not system or event["operating_system"] == system)
                and (not kind or event["event_type"] == kind)
                and (not start or parse_utc(event["event_timestamp"]) >= start)
                and (not end or parse_utc(event["event_timestamp"]) < end)]

    @app.get("/login")
    def login_page(request: Request):
        nonce = secrets.token_urlsafe(24)
        response = HTMLResponse(env.get_template("login.html").render(base=root(request), nonce=nonce,
                            configured=bool(password_hash()), error=False, asset_hash=asset_hash),
                            headers={"Cache-Control": "no-store"})
        response.set_cookie(LOGIN_COOKIE, nonce, httponly=True, samesite="strict", secure=request.url.scheme == "https",
                            max_age=600, path=root(request) or "/")
        return response

    @app.post("/login")
    async def login(request: Request):
        form = await form_data(request)
        nonce = str(form.get("nonce", ""))
        if not nonce or not secrets.compare_digest(nonce, request.cookies.get(LOGIN_COOKIE, "")):
            raise HTTPException(403, "invalid login form")
        result = auth.login(str(form.get("password", "")), request.client.host if request.client else "unknown")
        if result is None:
            return HTMLResponse(env.get_template("login.html").render(base=root(request), nonce=nonce,
                                configured=bool(password_hash()), error=True, asset_hash=asset_hash),
                                status_code=401, headers={"Cache-Control": "no-store"})
        identifier, _ = result
        response = RedirectResponse((root(request) or "") + "/", status_code=303)
        response.set_cookie(COOKIE, identifier, httponly=True, samesite="strict", secure=request.url.scheme == "https",
                            max_age=auth.lifetime, path=root(request) or "/")
        response.delete_cookie(LOGIN_COOKIE, path=root(request) or "/")
        return response

    @app.post("/logout")
    async def logout(request: Request):
        session = current_session(request)
        form = await form_data(request)
        if not secrets.compare_digest(str(form.get("csrf", "")), session.csrf):
            raise HTTPException(403, "invalid request token")
        auth.logout(request.cookies.get(COOKIE))
        response = RedirectResponse((root(request) or "") + "/login", status_code=303)
        response.delete_cookie(COOKIE, path=root(request) or "/")
        return response

    @app.get("/")
    def home(request: Request):
        snapshot = overview(store)
        return render(request, "overview.html", info=snapshot, health=diagnostics(store, snapshot=snapshot))

    @app.get("/computers")
    def computers(request: Request):
        current_session(request)
        name = request.query_params.get("name", "").casefold()
        status = request.query_params.get("status", "").upper()
        items = [item for item in devices(store) if (not name or name in (item.get("name", "").casefold() + " " + (item.get("system_hostname") or "").casefold()))
                 and (not status or item["status"] == status)]
        try:
            page = max(1, int(request.query_params.get("page", "1")))
        except ValueError:
            raise HTTPException(400, "invalid page") from None
        return render(request, "computers.html", items=items[(page-1)*50:page*50], page=page,
                      total=len(items), name=name, status=status)

    @app.get("/computers/{device_id}")
    def computer(request: Request, device_id: str):
        current_session(request)
        try:
            normalized = valid_id(device_id)
        except ValueError:
            raise HTTPException(400, "invalid device ID") from None
        if normalized not in store.devices:
            raise HTTPException(404, "device not found")
        payload = detail(store, normalized)
        payload["events"] = payload["events"][:100]
        return render(request, "computer.html", **payload)

    @app.get("/events")
    def events(request: Request):
        current_session(request)
        rows = filtered(request)
        try:
            page = max(1, int(request.query_params.get("page", "1")))
        except ValueError:
            raise HTTPException(400, "invalid page") from None
        query = {key: value for key, value in request.query_params.items() if key != "page"}
        return render(request, "events.html", rows=rows[(page-1)*100:page*100], page=page,
                      total=len(rows), query=query, page_base=(root(request) or "") + "/events?" + urlencode(query),
                      items=devices(store))

    @app.get("/export/{format}")
    def export(request: Request, format: str):
        current_session(request)
        if format not in {"csv", "jsonl"}:
            raise HTTPException(404, "unknown export format")
        rows = filtered(request)
        if format == "jsonl":
            payload = "".join(json.dumps({key: value for key, value in row.items() if key != "forwarding_state"},
                                         sort_keys=True) + "\n" for row in rows)
            media_type = "application/x-ndjson"
        else:
            stream = io.StringIO()
            writer = csv.writer(stream)
            fields = ("laboratory_id", "device_id", "system_hostname", "display_name", "operating_system",
                      "event_type", "event_timestamp", "power_session_id", "event_id", "forwarding_state")
            writer.writerow(fields)
            for row in rows:
                writer.writerow([row.get(field, "") for field in fields])
            payload = stream.getvalue()
            media_type = "text/csv"
        return Response(payload, media_type=media_type,
                        headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="node-events.{format}"'})

    @app.get("/diagnostics")
    def diagnostic_page(request: Request):
        return render(request, "diagnostics.html", info=diagnostics(store))

    @app.get("/refresh")
    def refresh(request: Request):
        current_session(request)
        snapshot = overview(store)
        return {"schema_version": 1, "refreshed_at": utc_now(), "overview": snapshot,
                "diagnostics": diagnostics(store, snapshot=snapshot)}

    return app
