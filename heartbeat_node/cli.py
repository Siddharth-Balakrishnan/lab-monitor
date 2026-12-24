"""Administrative provisioning and native node runner."""

from __future__ import annotations

import argparse
import os
import signal
import secrets
import logging
import getpass
import socket
from uuid import uuid4
from urllib.parse import urlparse
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Sequence

import uvicorn

from agent.storage.files import atomic_json, ensure_directory, read_json
from agent.storage.lock import AgentLock
from heartbeat_node.api import create_app
from heartbeat_node.store import token_hash, valid_id
from heartbeat_node.forwarding import ForwardingState
from shared.events import LAB_ID, utc_now
from agent.core.logging import JsonFormatter


def provision(directory: Path, laboratory_id: str, admin_token_file: Path, threshold: int = 90) -> None:
    if not LAB_ID.fullmatch(laboratory_id) or not 1 <= threshold <= 3600:
        raise ValueError("invalid laboratory ID or threshold")
    ensure_directory(directory)
    config_path = directory / "config.json"
    existing = read_json(config_path)
    if existing and existing.get("laboratory_id") != laboratory_id:
        raise ValueError("node already belongs to another laboratory")
    config = existing or {"schema_version": 1, "laboratory_id": laboratory_id}
    config["unreachable_threshold_seconds"] = threshold
    if not config.get("node_id"):
        config["node_id"] = str(uuid4())
    atomic_json(config_path, config)
    credentials_path = directory / "credentials.json"
    if not credentials_path.exists():
        token = secrets.token_urlsafe(32)
        admin_token_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(admin_token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (token + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        atomic_json(credentials_path, {"schema_version": 1, "admin_hash": token_hash(token), "devices": {}})
    ensure_directory(directory / "devices")
    ensure_directory(directory / "forwarding-state")
    ensure_directory(directory / "logs")
    forwarding = ForwardingState(directory / "forwarding-state" / "state.json")
    if not forwarding.path.exists():
        atomic_json(forwarding.path, forwarding.read())


def add_device(directory: Path, device_id: str, token_file: Path) -> None:
    device_id = valid_id(device_id)
    credential_path = directory / "credentials.json"
    credentials = read_json(credential_path)
    if not isinstance(credentials, dict):
        raise ValueError("node not initialized")
    if device_id in credentials["devices"]:
        raise ValueError("device already provisioned")
    token = secrets.token_urlsafe(32)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (token + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    device_dir = directory / "devices" / device_id
    ensure_directory(device_dir)
    atomic_json(device_dir / "device.json", {"schema_version": 1, "device_id": device_id, "laboratory_id": read_json(directory / "config.json")["laboratory_id"], "system_hostname": None, "display_name": None, "operating_system": None, "last_heartbeat_received_at": None, "onboarded_at": utc_now()})
    credentials["devices"][device_id] = token_hash(token)
    atomic_json(credential_path, credentials)


def retire_device(directory: Path, device_id: str) -> None:
    """Revoke node authentication while preserving device files and events."""
    device_id = valid_id(device_id)
    credential_path = directory / "credentials.json"
    credentials = read_json(credential_path)
    if not isinstance(credentials, dict) or device_id not in credentials.get("devices", {}):
        raise ValueError("device is not enrolled")
    del credentials["devices"][device_id]
    atomic_json(credential_path, credentials)
    device_path = directory / "devices" / device_id / "device.json"
    metadata = read_json(device_path, {})
    if isinstance(metadata, dict) and metadata.get("device_id") == device_id:
        metadata["retired_at"] = utc_now()
        atomic_json(device_path, metadata)


def configure_central(directory: Path, url: str, credential_file: Path, *, allow_local_http: bool = False) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (parsed.hostname in {"localhost", "127.0.0.1", "::1"} or allow_local_http and parsed.hostname == "central")):
        raise ValueError("HTTPS required outside loopback")
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or not credential_file.is_file():
        raise ValueError("invalid central URL or credential file")
    path = directory / "config.json"
    config = read_json(path)
    if not isinstance(config, dict):
        raise ValueError("node not initialized")
    config["central_url"] = url.rstrip("/")
    config["central_credential_file"] = str(credential_file)
    config["allow_insecure_local_http"] = allow_local_http
    config.setdefault("node_id", str(uuid4()))
    config.setdefault("central_heartbeat_interval_seconds", 30)
    config.setdefault("forward_interval_seconds", 60)
    atomic_json(path, config)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab-monitor-node")
    from agent import __version__
    parser.add_argument("--version", action="version", version=f"lab-monitor-node {__version__}")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LAB_MONITOR_NODE_DATA_DIR", "./node-data")))
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--lab", required=True)
    init.add_argument("--admin-token-file", type=Path, required=True)
    init.add_argument("--unreachable-threshold", type=int, default=90)
    add = commands.add_parser("add-device")
    add.add_argument("--device-id", required=True)
    add.add_argument("--token-file", type=Path, required=True)
    retire = commands.add_parser("retire-device")
    retire.add_argument("--device-id", required=True)
    central = commands.add_parser("configure-central")
    central.add_argument("--url", required=True)
    central.add_argument("--credential-file", type=Path, required=True)
    central.add_argument("--allow-local-http", action="store_true", help="local Compose testing only")
    enroll = commands.add_parser("enroll", help="enroll this heartbeat node using a one-time administrator code")
    enroll.add_argument("--lab", required=True)
    enroll.add_argument("--central-url", required=True)
    enroll.add_argument("--hostname", default=socket.getfqdn())
    enroll.add_argument("--allow-local-http", action="store_true", help="loopback development testing only")
    renew = commands.add_parser("renew-certificate", help="renew the node TLS certificate using its current node credential")
    renew.add_argument("--central-url")
    commands.add_parser("show")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--dashboard-port", type=int, default=8202)
    commands.add_parser("set-dashboard-password", help="set the separate local dashboard password through a hidden prompt")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            ensure_directory(args.data_dir)
            with AgentLock(args.data_dir / "node.lock"):
                provision(args.data_dir, args.lab, args.admin_token_file, args.unreachable_threshold)
        elif args.command == "add-device":
            with AgentLock(args.data_dir / "node.lock"):
                add_device(args.data_dir, args.device_id, args.token_file)
        elif args.command == "retire-device":
            with AgentLock(args.data_dir / "node.lock"):
                retire_device(args.data_dir, args.device_id)
        elif args.command == "configure-central":
            with AgentLock(args.data_dir / "node.lock"):
                configure_central(args.data_dir, args.url, args.credential_file, allow_local_http=args.allow_local_http)
        elif args.command == "enroll":
            if not LAB_ID.fullmatch(args.lab):
                raise ValueError("invalid laboratory ID")
            from heartbeat_node.enrollment import enroll_node
            code = getpass.getpass("Single-use heartbeat enrollment code: ")
            ensure_directory(args.data_dir)
            with AgentLock(args.data_dir / "node.lock"):
                result = enroll_node(args.data_dir, central_url=args.central_url, laboratory_id=args.lab,
                                     hostname=args.hostname, code=code, allow_local_http=args.allow_local_http)
            print(f"Enrolled node {result['node_id']} for {result['laboratory_id']}")
            print(f"TLS certificate expires: {result['certificate_expires_at']}")
            print("Node credential and private key were saved with restricted local permissions.")
        elif args.command == "renew-certificate":
            from heartbeat_node.enrollment import renew_node_certificate
            with AgentLock(args.data_dir / "node.lock"):
                result = renew_node_certificate(args.data_dir, args.central_url)
            print(f"TLS certificate renewed; expires {result['certificate_expires_at']}")
        elif args.command == "show":
            config = read_json(args.data_dir / "config.json")
            if not isinstance(config, dict):
                raise ValueError("node not initialized")
            if "central_credential_file" in config:
                config["central_credential_file"] = "[REDACTED]"
            import json
            print(json.dumps(config, indent=2))
        elif args.command == "set-dashboard-password":
            from heartbeat_node.dashboard import set_dashboard_password
            password = getpass.getpass("New local node dashboard password (12+ characters): ")
            confirmation = getpass.getpass("Confirm local node dashboard password: ")
            if password != confirmation:
                raise ValueError("passwords do not match")
            set_dashboard_password(args.data_dir, password)
            print("Local node dashboard password saved; existing browser sessions will be revoked.")
        else:
            with AgentLock(args.data_dir / "node.lock"):
                handler = RotatingFileHandler(args.data_dir / "logs" / "node.log", maxBytes=2_000_000, backupCount=3)
                handler.setFormatter(JsonFormatter())
                logger = logging.getLogger("lab_monitor.node")
                logger.setLevel(logging.INFO)
                logger.addHandler(handler)
                logger.info("heartbeat node starting")
                config = read_json(args.data_dir / "config.json") or {}
                cert_file = config.get("tls_cert_file")
                key_file = config.get("tls_key_file")
                if bool(cert_file) != bool(key_file):
                    raise ValueError("both TLS certificate and key must be configured")
                if not 1 <= args.dashboard_port <= 65535 or args.dashboard_port == args.port:
                    raise ValueError("dashboard loopback port must be distinct and valid")
                app = create_app(args.data_dir,
                                 certificate_restart=lambda: os.kill(os.getpid(), signal.SIGTERM))
                dashboard_server = uvicorn.Server(uvicorn.Config(app.state.dashboard_app,
                                           host="127.0.0.1", port=args.dashboard_port, workers=1,
                                           log_config=None))
                import threading
                import time
                dashboard_thread = threading.Thread(target=dashboard_server.run, name="node-loopback-dashboard", daemon=True)
                dashboard_thread.start()
                deadline = time.monotonic() + 5
                while dashboard_thread.is_alive() and not dashboard_server.started and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not dashboard_server.started:
                    dashboard_server.should_exit = True
                    dashboard_thread.join(timeout=3)
                    raise RuntimeError("node dashboard loopback port is unavailable")
                try:
                    uvicorn.run(app, host=args.host, port=args.port, workers=1,
                                ssl_certfile=cert_file, ssl_keyfile=key_file)
                finally:
                    dashboard_server.should_exit = True
                    dashboard_thread.join(timeout=5)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
