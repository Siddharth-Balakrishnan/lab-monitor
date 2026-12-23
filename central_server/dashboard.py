"""Server-rendered dashboard and cookie-protected browser endpoints."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
from datetime import date, datetime, time, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from central_server.browser_auth import BrowserAuth, BrowserSession
from central_server.store import CentralStore
from central_server.durations import format_duration, power_durations
from central_server.admin_credentials import validate_password
from shared.events import parse_utc, utc_string

ROOT = Path(__file__).parent / "dashboard_assets"
DASHBOARD_TIMESTAMP_FORMAT = "%d/%m/%Y %H:%M:%S"
DEFAULT_DASHBOARD_TIMEZONE = "Asia/Kolkata"


def dashboard_asset_version() -> str:
    digest = hashlib.sha256()
    for name in ("dashboard.css", "dashboard.js"):
        digest.update((ROOT / "static" / name).read_bytes())
    return digest.hexdigest()[:12]


def format_local_timestamp(value: str | None, timezone_name: str = DEFAULT_DASHBOARD_TIMEZONE) -> str:
    """Render an ISO UTC timestamp as DD/MM/YYYY HH:mm:ss in the dashboard zone."""
    if not value:
        return "—"
    try:
        return parse_utc(value).astimezone(ZoneInfo(timezone_name)).strftime(DASHBOARD_TIMESTAMP_FORMAT)
    except (ValueError, TypeError):
        return "—"


def parse_filter_date(value: str) -> date:
    """Accept the dashboard's DD/MM/YYYY form and legacy ISO query dates."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%d/%m/%Y").date()
        except ValueError:
            raise ValueError("invalid date") from None


def format_filter_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        return parse_filter_date(value).strftime("%d/%m/%Y")
    except ValueError:
        return ""


def install_dashboard(app, store: CentralStore) -> None:
    config = json.loads((store.directory / "config.json").read_text())
    zone_name = config.get("dashboard_timezone", DEFAULT_DASHBOARD_TIMEZONE)
    zone = ZoneInfo(zone_name)
    default_secure = bool(config.get("dashboard_secure_cookies", False))
    auth = BrowserAuth(store.authenticate_admin)
    enrollment = app.state.node_enrollment
    device_enrollment = app.state.device_enrollment
    asset_version = dashboard_asset_version()
    app.state.browser_auth = auth
    templates = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape(["html"]), enable_async=False)
    router = APIRouter()
    app.mount("/assets", StaticFiles(directory=ROOT / "static"), name="dashboard-assets")

    templates.filters["local"] = lambda value: format_local_timestamp(value, zone_name)
    templates.filters["date_input"] = format_filter_date
    templates.filters["duration"] = format_duration

    def session(request: Request) -> BrowserSession:
        current = auth.get(request.cookies.get("lab_monitor_session"))
        if current is None:
            raise HTTPException(401, "session expired")
        return current

    def secure_cookies() -> bool:
        domains = store.config.get("network_domains", {})
        # A configured HTTPS dashboard origin always forces Secure cookies,
        # even if a stale/local setting attempted to disable them.
        https_origin = isinstance(domains, dict) and str(domains.get("admin_url", "")).startswith("https://")
        return https_origin or bool(store.config.get("dashboard_secure_cookies", default_secure))

    async def bounded_form(request: Request) -> dict:
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > 16_384:
                    raise HTTPException(413, "form too large")
            except ValueError:
                raise HTTPException(400, "invalid content length") from None
        if len(await request.body()) > 16_384:
            raise HTTPException(413, "form too large")
        return dict(await request.form())

    async def checked_form(request: Request) -> dict:
        current = session(request)
        form = await bounded_form(request)
        submitted = str(form.get("csrf", ""))
        if not secrets.compare_digest(submitted, current.csrf):
            raise HTTPException(403, "invalid request token")
        return dict(form)

    def html(request: Request, name: str, **values) -> HTMLResponse:
        current = session(request)
        body = templates.get_template(name).render(request=request, csrf=current.csrf, zone=zone_name,
                    path=request.url.path, catalog_revision=store.catalog_revision(), asset_version=asset_version, **values)
        return HTMLResponse(body, headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"})

    def all_devices(lab: str | None = None) -> list[dict]:
        return [store.device(lab_id, device_id) for lab_id in sorted(store.labs) if lab is None or lab == lab_id for device_id in sorted(store.devices[lab_id])]

    def latest(device: dict, kind: str) -> str | None:
        records = store.query_events(lab_id=device["laboratory_id"], device_id=device["device_id"], event_type=kind)
        return records[-1]["event_timestamp"] if records else None

    def decorate(devices: list[dict]) -> list[dict]:
        result = []
        for device in devices:
            row = dict(device)
            row["name"] = row.get("admin_display_name") or row.get("display_name") or row.get("system_hostname") or row["device_id"]
            row["last_startup"] = latest(row, "startup")
            row["last_shutdown"] = latest(row, "shutdown")
            result.append(row)
        return result

    def date_filters(request: Request) -> dict:
        query = request.query_params
        values = {("lab_id" if key == "laboratory_id" else key): query.get(key) or None for key in ("laboratory_id", "device_id", "name", "operating_system", "event_type", "power_session_id")}
        for key, target in (("from_date", "from_at"), ("to_date", "to_at")):
            raw = query.get(key)
            if raw:
                try:
                    day = parse_filter_date(raw)
                except ValueError:
                    raise HTTPException(400, "invalid date") from None
                if key == "to_date":
                    day += timedelta(days=1)
                values[target] = utc_string(datetime.combine(day, time.min, zone))
        return values

    def paging(request: Request, total: int, limit: int = 25) -> dict:
        try:
            page = max(1, int(request.query_params.get("page", "1")))
        except ValueError:
            raise HTTPException(400, "invalid page") from None
        query = dict(request.query_params)
        query.pop("page", None)
        base = request.url.path + ("?" + urlencode(query) + "&" if query else "?") + "page="
        return {"page": page, "limit": limit, "offset": (page - 1) * limit, "total": total, "previous": base + str(page - 1) if page > 1 else None, "next": base + str(page + 1) if page * limit < total else None}

    @router.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if auth.get(request.cookies.get("lab_monitor_session")):
            return RedirectResponse("/", status_code=303)
        nonce = secrets.token_urlsafe(24)
        response = HTMLResponse(templates.get_template("login.html").render(nonce=nonce, error=False, asset_version=asset_version), headers={"Cache-Control": "no-store"})
        response.set_cookie("lab_monitor_login", nonce, httponly=True, samesite="strict", secure=secure_cookies(), max_age=600)
        return response

    @router.post("/login")
    async def login_submit(request: Request):
        form = await bounded_form(request)
        nonce = form.get("nonce", "")
        if not isinstance(nonce, str) or not secrets.compare_digest(nonce, request.cookies.get("lab_monitor_login", "")) or not nonce:
            raise HTTPException(403, "invalid login form")
        credential = str(form.get("credential", ""))
        address = request.client.host if request.client else "unknown"
        result = auth.login(credential, address)
        if result is None:
            response = HTMLResponse(templates.get_template("login.html").render(nonce=nonce, error=True, asset_version=asset_version), status_code=401, headers={"Cache-Control": "no-store"})
            return response
        identifier, _ = result
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("lab_monitor_session", identifier, httponly=True, samesite="strict", secure=secure_cookies(), max_age=auth.lifetime)
        response.delete_cookie("lab_monitor_login")
        return response

    @router.post("/logout")
    async def logout(request: Request):
        current = session(request)
        form = await request.form()
        submitted = str(form.get("csrf", ""))
        if not secrets.compare_digest(submitted, current.csrf):
            raise HTTPException(403, "invalid request token")
        auth.logout(request.cookies.get("lab_monitor_session"))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie("lab_monitor_session")
        return response

    @router.get("/settings")
    def settings_page(request: Request):
        session(request)
        mode = "Argon2id password" if store.credentials.get("admin_password_hash") else "Legacy token — auto-migrates after successful sign-in"
        return html(request, "settings.html", settings=store.network_settings(), admin_mode=mode,
                    error=None, notice="Password updated. Other browser sessions were revoked." if request.query_params.get("password") == "changed" else None)

    @router.post("/settings/password")
    async def change_password(request: Request):
        session(request)
        form = await checked_form(request)
        current_password = str(form.get("current_password", ""))
        new_password = str(form.get("new_password", ""))
        confirm_password = str(form.get("confirm_password", ""))
        error = None
        try:
            validate_password(new_password)
            if new_password != confirm_password:
                raise ValueError("new passwords do not match")
            if not store.authenticate_admin(current_password):
                raise ValueError("current password is incorrect")
            # Revoke pending node codes before changing credentials. If this
            # write fails, the old password and browser sessions remain valid.
            enrollment.revoke_all_pending()
            if not store.change_admin_password(current_password, new_password):
                raise ValueError("current password is incorrect")
        except ValueError as exc:
            error = str(exc)
        except OSError:
            error = "Password could not be saved. The previous administrator credential remains active."
        if error:
            mode = "Argon2id password" if store.credentials.get("admin_password_hash") else "Legacy token — auto-migrates after successful sign-in"
            return html(request, "settings.html", settings=store.network_settings(), admin_mode=mode,
                        error=error, notice=None)

        auth.revoke_all()
        identifier, _ = auth.issue()
        response = RedirectResponse("/settings?password=changed", status_code=303)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.set_cookie("lab_monitor_session", identifier, httponly=True, samesite="strict",
                            secure=secure_cookies(), max_age=auth.lifetime)
        return response

    @router.post("/settings/network")
    async def update_network_settings(request: Request):
        form = await checked_form(request)
        domains = {key: str(form.get(key, "")) for key in ("admin_url", "ingest_url", "distribution_url")}
        secure = str(form.get("secure_cookies", "")) == "true"
        try:
            store.update_network_settings(domains, secure_cookies=secure)
        except (ValueError, OSError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Settings could not be saved; the previous configuration remains active."
            mode = "Argon2id password" if store.credentials.get("admin_password_hash") else "Legacy token — auto-migrates after successful sign-in"
            return html(request, "settings.html", settings=store.network_settings(), admin_mode=mode,
                        error=message, notice=None)
        return RedirectResponse("/settings?network=saved", status_code=303)

    @router.post("/settings/network/activate")
    async def activate_network_migration(request: Request):
        form = await checked_form(request)
        if form.get("confirm") != "ACTIVATE":
            raise HTTPException(400, "type ACTIVATE to begin switching prepared nodes")
        try:
            store.activate_ingest_migration()
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse("/settings?migration=committing", status_code=303)

    @router.post("/settings/network/rollback")
    async def rollback_network_migration(request: Request):
        form = await checked_form(request)
        if form.get("confirm") != "ROLLBACK":
            raise HTTPException(400, "type ROLLBACK to return heartbeat nodes to the previous ingress")
        try:
            store.rollback_ingest_migration()
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse("/settings?migration=rolling-back", status_code=303)

    @router.get("/")
    def overview(request: Request):
        session(request)
        labs = [store.lab(lab_id) for lab_id in sorted(store.labs)]
        devices = all_devices()
        for lab in labs:
            lab["counts"] = {status: sum(device["laboratory_id"] == lab["laboratory_id"] and device["status"] == status for device in devices) for status in ("ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN")}
        recent = store.query_events()[-10:][::-1]
        return html(request, "overview.html", summary=store.summary(), labs=labs, recent=recent)

    @router.get("/laboratories")
    def laboratories(request: Request):
        session(request)
        labs = [store.lab(lab_id) for lab_id in sorted(store.labs)]
        devices = all_devices()
        for lab in labs:
            lab["counts"] = {status: sum(device["laboratory_id"] == lab["laboratory_id"] and device["status"] == status for device in devices) for status in ("ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN")}
        return html(request, "laboratories.html", labs=labs)

    @router.post("/laboratories/create")
    async def create_laboratory(request: Request):
        form = await checked_form(request)
        try:
            expected = int(str(form.get("expected_device_count", "")))
            token = store.create_laboratory(str(form.get("laboratory_id", "")).strip(),
                                            str(form.get("name", "")),
                                            str(form.get("node_id", "")).strip(), expected)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        lab_id = str(form.get("laboratory_id", "")).strip()
        if not token:
            return RedirectResponse(f"/laboratories/{lab_id}", status_code=303)
        response = html(request, "node-credential-once.html", lab=store.lab(lab_id), token=token,
                        operation="New laboratory and node registered")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @router.post("/laboratories/{lab_id}/update")
    async def update_laboratory(request: Request, lab_id: str):
        await checked_form(request)
        form = await request.form()
        try:
            store.update_laboratory(lab_id, name=str(form.get("name", "")),
                                    expected_device_count=int(str(form.get("expected_device_count", ""))))
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse(f"/laboratories/{lab_id}", status_code=303)

    @router.post("/laboratories/{lab_id}/retire")
    async def retire_laboratory(request: Request, lab_id: str):
        form = await checked_form(request)
        if form.get("confirm") != "RETIRE":
            raise HTTPException(400, "type RETIRE to confirm laboratory retirement")
        try:
            store.retire_laboratory(lab_id)
            enrollment.revoke_code(lab_id)
            enrollment.revoke_node_certificate(lab_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse(f"/laboratories/{lab_id}", status_code=303)

    @router.post("/laboratories/{lab_id}/node/rotate-token")
    async def rotate_node_token(request: Request, lab_id: str):
        form = await checked_form(request)
        if form.get("confirm") != "ROTATE":
            raise HTTPException(400, "type ROTATE to confirm node credential rotation")
        try:
            token = store.rotate_node_token(lab_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        response = html(request, "node-credential-once.html", lab=store.lab(lab_id), token=token,
                        operation="Node credential rotated")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @router.post("/laboratories/{lab_id}/node/enrollment-code")
    async def issue_node_enrollment_code(request: Request, lab_id: str):
        form = await checked_form(request)
        if lab_id not in store.labs:
            raise HTTPException(404, "laboratory not found")
        replace = str(form.get("replace", "")) == "true"
        acknowledge_unrecovered = str(form.get("acknowledge_unrecovered", "")) == "true"
        expected = "REPLACE" if replace else "ENROLL"
        if form.get("confirm") != expected:
            raise HTTPException(400, f"type {expected} to confirm heartbeat node enrollment")
        try:
            code, details = enrollment.issue_code(lab_id, str(form.get("heartbeat_hostname", "")).strip(),
                                                  replace=replace,
                                                  acknowledge_unrecovered=acknowledge_unrecovered)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        response = html(request, "node-enrollment-once.html", lab=store.lab(lab_id), code=code, details=details)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        return response

    @router.post("/laboratories/{lab_id}/node/enrollment-code/revoke")
    async def revoke_node_enrollment_code(request: Request, lab_id: str):
        form = await checked_form(request)
        if form.get("confirm") != "REVOKE":
            raise HTTPException(400, "type REVOKE to revoke pending node enrollment codes")
        if lab_id not in store.labs:
            raise HTTPException(404, "laboratory not found")
        try:
            enrollment.revoke_code(lab_id)
        except OSError:
            raise HTTPException(503, "enrollment code revocation could not be saved") from None
        return RedirectResponse(f"/laboratories/{lab_id}", status_code=303)

    @router.post("/laboratories/{lab_id}/device-enrollment-code")
    async def issue_device_enrollment_code(request: Request, lab_id: str):
        form = await checked_form(request)
        if lab_id not in store.labs:
            raise HTTPException(404, "laboratory not found")
        try:
            expires_hours = int(str(form.get("expires_hours", "24")))
            max_uses = int(str(form.get("max_uses", "1")))
        except ValueError:
            raise HTTPException(400, "expiry and maximum uses must be whole numbers") from None
        target_device_id = str(form.get("target_device_id", "")).strip() or None
        allow_existing = str(form.get("allow_existing", "")) == "true"
        if form.get("confirm") != "ENROLL":
            raise HTTPException(400, "type ENROLL to confirm")
        try:
            code, details = device_enrollment.issue(lab_id, expires_hours=expires_hours,
                                                     max_uses=max_uses,
                                                     allow_existing=allow_existing,
                                                     target_device_id=target_device_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        response = html(request, "device-enrollment-once.html", lab=store.lab(lab_id),
                        code=code, details=details)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        return response

    @router.post("/laboratories/{lab_id}/device-enrollment-code/{code_id}/revoke")
    async def revoke_device_enrollment_code(request: Request, lab_id: str, code_id: str):
        form = await checked_form(request)
        if form.get("confirm") != "REVOKE":
            raise HTTPException(400, "type REVOKE to revoke this device code")
        if not device_enrollment.revoke(lab_id, code_id):
            raise HTTPException(409, "device enrollment code is no longer active")
        return RedirectResponse(f"/laboratories/{lab_id}", status_code=303)

    @router.post("/computers/{lab_id}/{device_id}/name")
    async def set_device_display_name(request: Request, lab_id: str, device_id: str):
        form = await checked_form(request)
        try:
            store.set_device_display_name(lab_id, device_id, str(form.get("display_name", "")))
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse(f"/computers/{lab_id}/{device_id}", status_code=303)

    @router.post("/computers/{lab_id}/{device_id}/retire")
    async def retire_computer(request: Request, lab_id: str, device_id: str):
        form = await checked_form(request)
        if form.get("confirm") != "RETIRE":
            raise HTTPException(400, "type RETIRE to revoke this device and retain its history")
        try:
            device_enrollment.retire(lab_id, device_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None
        return RedirectResponse(f"/computers/{lab_id}/{device_id}", status_code=303)

    @router.get("/laboratories/{lab_id}")
    def laboratory(request: Request, lab_id: str):
        session(request)
        if lab_id not in store.labs:
            raise HTTPException(404)
        lab = store.lab(lab_id)
        devices = decorate(all_devices(lab_id))
        return html(request, "laboratory.html", lab=lab, devices=devices,
                    enrollment_state=enrollment.public_lab_state(lab_id),
                    device_codes=device_enrollment.list_for_lab(lab_id),
                    enrollment_code_pending=any(row.get("laboratory_id") == lab_id and row.get("state") == "pending"
                                                for row in enrollment.codes["codes"].values()))

    @router.get("/computers")
    def computers(request: Request):
        session(request)
        query = request.query_params
        devices = decorate(all_devices(query.get("laboratory_id")))
        if query.get("name"):
            term = query["name"].casefold()
            devices = [row for row in devices if term in (str(row.get("display_name") or "") + " " + str(row.get("system_hostname") or "")).casefold()]
        for field, key in (("operating_system", "operating_system"), ("status", "status")):
            if query.get(field):
                devices = [row for row in devices if row.get(key) == query[field]]
        sort = query.get("sort", "name")
        if sort not in {"name", "laboratory_id", "operating_system", "status", "last_startup", "last_shutdown"}:
            sort = "name"
        devices.sort(key=lambda row: (str(row.get(sort) or "").casefold(), row["device_id"]), reverse=query.get("order") == "desc")
        page = paging(request, len(devices))
        return html(request, "computers.html", devices=devices[page["offset"]:page["offset"] + page["limit"]], pagination=page, labs=[store.lab(lab) for lab in sorted(store.labs)], filters=dict(query))

    @router.get("/computers/{lab_id}/{device_id}")
    def computer(request: Request, lab_id: str, device_id: str):
        session(request)
        try:
            device_id = str(UUID(device_id))
        except ValueError:
            raise HTTPException(404) from None
        if lab_id not in store.devices or device_id not in store.devices[lab_id]:
            raise HTTPException(404)
        device = decorate([store.device(lab_id, device_id)])[0]
        records = store.query_events(lab_id=lab_id, device_id=device_id)
        duration_data = power_durations(records, onboarded_at=device["onboarded_at"], now=store.now(), current_status=device["status"], current_session_id=device.get("power_session_id"))
        return html(request, "computer.html", device=device, records=records[::-1], lab=store.lab(lab_id), durations=duration_data)

    @router.get("/events")
    def events(request: Request):
        session(request)
        filters = date_filters(request)
        records = store.query_events(**filters)
        page = paging(request, len(records), 50)
        query = dict(request.query_params)
        query.pop("page", None)
        query.pop("sort", None)
        export_query = urlencode(query)
        return html(request, "events.html", records=records[page["offset"]:page["offset"] + page["limit"]], pagination=page, labs=[store.lab(lab) for lab in sorted(store.labs)], devices=all_devices(), filters=dict(request.query_params), export_query=export_query)

    @router.get("/dashboard/export/{format}")
    def export(request: Request, format: str):
        session(request)
        if format not in {"csv", "jsonl"}:
            raise HTTPException(404)
        records = store.query_events(**date_filters(request))
        if format == "jsonl":
            return Response("".join(json.dumps(item, separators=(",", ":")) + "\n" for item in records), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
        stream = io.StringIO()
        columns = ["schema_version", "event_id", "device_id", "laboratory_id", "system_hostname", "display_name", "operating_system", "power_session_id", "event_type", "event_timestamp", "timestamp_source", "metadata"]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for item in records:
            writer.writerow({key: json.dumps(item[key]) if key == "metadata" and key in item else item.get(key, "") for key in columns})
        return Response(stream.getvalue(), media_type="text/csv", headers={"Cache-Control": "no-store", "Content-Disposition": "attachment; filename=lab-monitor-events.csv"})

    @router.get("/dashboard/refresh")
    def refresh(request: Request):
        session(request)
        return JSONResponse({"summary": store.summary(), "laboratories": [store.lab(lab) for lab in sorted(store.labs)], "devices": [{"laboratory_id": row["laboratory_id"], "device_id": row["device_id"], "status": row["status"], "last_known_status": row.get("last_known_status"), "last_heartbeat_received_at": row.get("last_heartbeat_received_at")} for row in all_devices()], "catalog_revision": store.catalog_revision(), "refreshed_at": datetime.now(timezone.utc).isoformat()}, headers={"Cache-Control": "no-store"})

    app.include_router(router)

    @app.exception_handler(401)
    async def browser_unauthorized(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=401)
        if request.url.path.startswith("/dashboard/"):
            return JSONResponse({"detail": exc.detail}, status_code=401)
        return RedirectResponse("/login", status_code=303)
