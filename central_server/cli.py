"""Central provisioning, inspection, and one-process Uvicorn runner."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import secrets
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Sequence

import uvicorn

from agent.core.logging import JsonFormatter
from agent.storage.files import atomic_json, ensure_directory, read_json
from agent.storage.lock import AgentLock
from central_server import __version__
from central_server.api import create_app
from central_server.admin_credentials import hash_password, validate_password
from central_server.store import CentralStore, digest
from heartbeat_node.store import valid_id
from shared.events import LAB_ID, utc_now


def _new_token(path: Path) -> str:
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        data = (token + "\n").encode()
        if os.write(fd, data) != len(data):
            raise OSError("short token write")
        os.fsync(fd)
    finally:
        os.close(fd)
    return token


def initialize(directory: Path, admin_token_file: Path, threshold: int = 90) -> None:
    if not 1 <= threshold <= 3600:
        raise ValueError("invalid node threshold")
    ensure_directory(directory)
    if not (directory / "config.json").exists():
        atomic_json(directory / "config.json", {"schema_version": 1, "node_unreachable_threshold_seconds": threshold})
    credentials_path = directory / "credentials.json"
    if not credentials_path.exists():
        token = _new_token(admin_token_file)
        atomic_json(credentials_path, {"schema_version": 1, "admin_hash": digest(token), "nodes": {}})
    ensure_directory(directory / "laboratories")
    ensure_directory(directory / "logs")


def initialize_with_password(directory: Path, password: str, threshold: int = 90) -> None:
    validate_password(password)
    if not 1 <= threshold <= 3600:
        raise ValueError("invalid node threshold")
    ensure_directory(directory)
    if not (directory / "config.json").exists():
        atomic_json(directory / "config.json", {"schema_version": 1, "node_unreachable_threshold_seconds": threshold})
    credentials_path = directory / "credentials.json"
    if not credentials_path.exists():
        atomic_json(credentials_path, {"schema_version": 1, "admin_password_hash": hash_password(password), "nodes": {}})
    ensure_directory(directory / "laboratories")
    ensure_directory(directory / "logs")


def recover_admin_password(directory: Path, password: str) -> None:
    validate_password(password)
    credentials_path = directory / "credentials.json"
    credentials = read_json(credentials_path)
    if not isinstance(credentials, dict) or credentials.get("schema_version") != 1 or not isinstance(credentials.get("nodes"), dict):
        raise ValueError("central credentials are unavailable or invalid")
    updated = {key: value for key, value in credentials.items() if key != "admin_hash"}
    updated["admin_password_hash"] = hash_password(password)
    pending_path = directory / "node-enrollment.json"
    pending = read_json(pending_path)
    if isinstance(pending, dict) and isinstance(pending.get("codes"), dict):
        changed = False
        for row in pending["codes"].values():
            current = credentials["nodes"].get(row.get("laboratory_id"), {}) if isinstance(row, dict) else {}
            prepared_without_commit = isinstance(row, dict) and row.get("state") == "prepared" and current.get("token_hash") != row.get("token_hash")
            if isinstance(row, dict) and (row.get("state") == "pending" or prepared_without_commit):
                row.update(state="revoked", revoked_at=utc_now(),
                           revoke_reason="administrator credential recovered")
                changed = True
        if changed:
            atomic_json(pending_path, pending)
    atomic_json(credentials_path, updated)


def add_lab(directory: Path, lab_id: str, name: str, node_id: str, token_file: Path) -> None:
    if not LAB_ID.fullmatch(lab_id) or not name or len(name) > 255:
        raise ValueError("invalid laboratory")
    node_id = valid_id(node_id)
    credentials_path = directory / "credentials.json"
    credentials = read_json(credentials_path)
    if not isinstance(credentials, dict):
        raise ValueError("central not initialized")
    if lab_id in credentials["nodes"] or any(entry["node_id"] == node_id for entry in credentials["nodes"].values()):
        raise ValueError("laboratory or node already provisioned")
    token = _new_token(token_file)
    lab_dir = directory / "laboratories" / lab_id
    atomic_json(lab_dir / "laboratory.json", {"schema_version": 1, "laboratory_id": lab_id, "name": name, "node_id": node_id, "last_node_heartbeat_at": None, "last_snapshot_generated_at": None})
    ensure_directory(lab_dir / "devices")
    credentials["nodes"][lab_id] = {"node_id": node_id, "token_hash": digest(token)}
    atomic_json(credentials_path, credentials)


def rotate_admin_token(directory: Path, token_file: Path) -> None:
    """Compatibility CLI: issue a random Argon2id-hashed admin password."""
    credentials_path = directory / "credentials.json"
    credentials = read_json(credentials_path)
    if not isinstance(credentials, dict) or not (isinstance(credentials.get("admin_hash"), str) or isinstance(credentials.get("admin_password_hash"), str)):
        raise ValueError("central not initialized")
    token = _new_token(token_file)
    credentials.pop("admin_hash", None)
    credentials["admin_password_hash"] = hash_password(token)
    atomic_json(credentials_path, credentials)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab-monitor-central")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LAB_MONITOR_CENTRAL_DATA_DIR", "./central-data")))
    parser.add_argument("--version", action="version", version=f"lab-monitor-central {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--admin-token-file", type=Path, help="legacy compatibility; new installs should use hidden password prompts")
    init.add_argument("--node-unreachable-threshold", type=int, default=90)
    add = commands.add_parser("add-lab")
    add.add_argument("--lab", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--node-id", required=True)
    add.add_argument("--token-file", type=Path, required=True)
    rotate = commands.add_parser("rotate-admin-token")
    rotate.add_argument("--token-file", type=Path, required=True)
    commands.add_parser("recover-admin", help="replace the single administrator password using hidden terminal prompts")
    init_ca = commands.add_parser("init-node-ca", help="create central heartbeat-node CA material; run once on the protected central host")
    init_ca.add_argument("--common-name", default="Lab Monitor Node CA")
    commands.add_parser("list-labs")
    commands.add_parser("list-devices")
    commands.add_parser("status")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8100)
    serve.add_argument("--allow-local-http-enrollment", action="store_true", help="isolated loopback development tests only")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            ensure_directory(args.data_dir)
            with AgentLock(args.data_dir / "central.lock"):
                if args.admin_token_file:
                    initialize(args.data_dir, args.admin_token_file, args.node_unreachable_threshold)
                else:
                    password = getpass.getpass("Administrator password (12+ characters): ")
                    confirmation = getpass.getpass("Confirm administrator password: ")
                    if password != confirmation:
                        raise ValueError("passwords do not match")
                    initialize_with_password(args.data_dir, password, args.node_unreachable_threshold)
        elif args.command == "add-lab":
            with AgentLock(args.data_dir / "central.lock"):
                add_lab(args.data_dir, args.lab, args.name, args.node_id, args.token_file)
        elif args.command == "rotate-admin-token":
            with AgentLock(args.data_dir / "central.lock"):
                rotate_admin_token(args.data_dir, args.token_file)
        elif args.command == "recover-admin":
            with AgentLock(args.data_dir / "central.lock"):
                password = getpass.getpass("New administrator password (12+ characters): ")
                confirmation = getpass.getpass("Confirm new administrator password: ")
                if password != confirmation:
                    raise ValueError("passwords do not match")
                recover_admin_password(args.data_dir, password)
        elif args.command == "init-node-ca":
            from central_server.node_enrollment import NodeEnrollment
            with AgentLock(args.data_dir / "central.lock"):
                store = CentralStore(args.data_dir)
                NodeEnrollment(store).initialize_ca(args.common_name)
                print(f"Node CA public certificate: {args.data_dir / 'pki' / 'ca-cert.pem'}")
                print("Private CA material remains in the protected central data directory.")
        elif args.command == "serve":
            with AgentLock(args.data_dir / "central.lock"):
                handler = RotatingFileHandler(args.data_dir / "logs" / "central.log", maxBytes=2_000_000, backupCount=3)
                handler.setFormatter(JsonFormatter())
                logger = logging.getLogger("lab_monitor.central")
                logger.setLevel(logging.INFO)
                logger.addHandler(handler)
                logger.info("central server starting")
                uvicorn.run(create_app(args.data_dir, allow_local_http_enrollment=args.allow_local_http_enrollment), host=args.host, port=args.port, workers=1)
        else:
            store = CentralStore(args.data_dir)
            output = [store.lab(lab) for lab in sorted(store.labs)] if args.command == "list-labs" else [store.device(lab, device) for lab in sorted(store.labs) for device in sorted(store.devices[lab])] if args.command == "list-devices" else store.summary()
            print(json.dumps(output, indent=2))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
