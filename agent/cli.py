"""Administrator-facing agent commands."""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from agent import __version__
from agent.core.config import Config, initialize_config, load_config
from agent.platforms.linux.boot import LinuxPowerSession
from agent.diagnostics import diagnose, service_status
from agent.platforms.windows.boot import WindowsPowerSession
from agent.runtime import main as run_service
from agent.storage.files import atomic_json, read_json, read_jsonl
from agent.storage.files import ensure_directory
from agent.storage.lock import AgentLock
from agent.sync.state import SyncState


def data_dir() -> Path:
    default = str(Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "LabMonitor") if os.name == "nt" else "/Library/Application Support/LabMonitor" if sys.platform == "darwin" else "/var/lib/lab-monitor"
    return Path(os.environ.get("LAB_MONITOR_DATA_DIR", default))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="lab-monitor")
    root.add_argument("--data-dir", type=Path, default=data_dir())
    root.add_argument("--version", action="version", version=f"lab-monitor {__version__}")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("run")
    commands.add_parser("status")
    commands.add_parser("doctor")
    test = commands.add_parser("test")
    test.add_argument("--verbose", action="store_true")
    test.add_argument("--json", action="store_true")
    test.add_argument("--output", type=Path)
    commands.add_parser("sync")
    enroll = commands.add_parser("enroll", help="enroll this computer with its assigned heartbeat node")
    enroll.add_argument("--lab", required=True)
    enroll.add_argument("--node-url", help="approved heartbeat URL; omit to discover through central HTTPS")
    enroll.add_argument("--central-url", help="HTTPS central origin used for lab-scoped endpoint discovery")
    enroll.add_argument("--display-name")
    enroll.add_argument("--ca-bundle", type=Path, help="development/internal CA PEM used to verify the heartbeat node")
    service = commands.add_parser("service")
    service.add_argument("action", choices=("status",))
    config = commands.add_parser("config")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    config_commands.add_parser("show")
    set_name = config_commands.add_parser("set-name")
    set_name.add_argument("name")
    init = config_commands.add_parser("init")
    init.add_argument("--lab", required=True)
    init.add_argument("--node-url", required=True)
    init.add_argument("--credential-file", required=True)
    init.add_argument("--name")
    init.add_argument("--device-id")
    init.add_argument("--ca-bundle", help="PEM CA certificate bundle for the heartbeat node")
    events = commands.add_parser("events")
    event_commands = events.add_subparsers(dest="events_command", required=True)
    event_commands.add_parser("list")
    export = event_commands.add_parser("export")
    export.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    export.add_argument("--output", type=Path)
    return root


def _redacted(config: Config) -> dict[str, object]:
    result = config.to_dict()
    result["credential_file"] = "[REDACTED]"
    return result


def _events(directory: Path) -> list[dict[str, object]]:
    return read_jsonl(directory / "events.jsonl")


def execute(args: argparse.Namespace) -> int:
    directory: Path = args.data_dir
    if args.command == "run":
        if sys.platform == "darwin":
            from agent.platforms.macos.runtime import main as run_macos
            run_macos(directory)
        else:
            run_service(directory)
        return 0
    if args.command == "enroll":
        from agent.enrollment import discover_heartbeat, enroll_device, prepare_device_identity
        node_url, ca_bundle = args.node_url, args.ca_bundle
        discovered_ca = None
        if not node_url:
            if not args.central_url:
                raise ValueError("provide --central-url for authenticated heartbeat discovery")
            node_url, discovered_ca = discover_heartbeat(args.central_url, args.lab)
            ca_bundle = directory / "enrollment-ca-pending.pem"
        device_id, _ = prepare_device_identity(directory, laboratory_id=args.lab, node_url=node_url)
        if discovered_ca:
            from agent.storage.files import atomic_write
            atomic_write(ca_bundle, discovered_ca, mode=0o600)
        print(f"Device UUID: {device_id}")
        print(f"Heartbeat node: {node_url}")
        code = getpass.getpass("Single-use laboratory device enrollment code: ")
        config = enroll_device(directory, laboratory_id=args.lab, node_url=node_url,
                               code=code, display_name=args.display_name, ca_bundle=ca_bundle)
        if args.central_url:
            (directory / "enrollment-ca-pending.pem").unlink(missing_ok=True)
        print(f"Enrolled device {config.device_id} in {config.laboratory_id}")
        print("The heartbeat node verified the new device credential. No token was displayed.")
        state = read_json(directory / "enrollment-state.json", {})
        if state.get("device_id") == config.device_id:
            print(f"Central registration: {state.get('central_registration', 'pending')}")
        print(f"Configuration and credential are stored under {directory}")
        return 0
    if args.command == "config" and args.config_command == "init":
        ensure_directory(directory)
        with AgentLock(directory / "agent.lock"):
            config = initialize_config(directory, laboratory_id=args.lab, heartbeat_node_url=args.node_url, credential_file=args.credential_file, display_name=args.name, device_id=args.device_id, tls_ca_file=args.ca_bundle)
        print(json.dumps(_redacted(config), indent=2))
        return 0
    if args.command == "config" and args.config_command == "set-name":
        with AgentLock(directory / "agent.lock"):
            config = load_config(directory)
            data = config.to_dict()
            data["display_name"] = args.name
            Config.from_dict(data)
            atomic_json(directory / "config.json", data)
        print("display name updated; restart service to apply")
        return 0
    if args.command in {"test", "doctor"}:
        checks = diagnose(directory, network=args.command == "test")
        if args.command == "test" and args.json:
            report = json.dumps({"checks": [check.to_dict() for check in checks], "ok": all(check.status != "FAIL" for check in checks)}, indent=2)
            if args.output: args.output.write_text(report, encoding="utf-8")
            else: print(report)
        else:
            for check in checks:
                if args.command == "doctor" or args.verbose or check.status != "PASS":
                    print(f"{check.status:7} {check.name}: {check.message}" + (f" — {check.action}" if check.action else ""))
        return int(any(check.status == "FAIL" for check in checks))
    if args.command == "service":
        running = service_status()
        print(json.dumps({"running": running}))
        return 0 if running else 1
    if args.command == "sync":
        marker = directory / "sync-request"
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        print("Sync requested from running agent")
        return 0
    config = load_config(directory)
    if args.command == "config":
        print(json.dumps(_redacted(config), indent=2))
    elif args.command == "status":
        events = _events(directory)
        state = SyncState(directory / "sync-state.json")
        if os.name == "nt": power_id = WindowsPowerSession(directory).boot_id()
        elif sys.platform == "darwin":
            from agent.platforms.macos.boot import MacOSPowerSession
            power_id = MacOSPowerSession().boot_id()
        else: power_id = LinuxPowerSession().boot_id()
        print(json.dumps({"device_id": config.device_id, "laboratory_id": config.laboratory_id, "power_session_id": power_id, "events": len(events), "pending_events": len(state.pending(events)), "last_successful_sync_at": state.read()["last_successful_sync_at"]}, indent=2))
    elif args.command == "events" and args.events_command == "list":
        for event in _events(directory):
            print(json.dumps(event, separators=(",", ":")))
    elif args.command == "events" and args.events_command == "export":
        events = _events(directory)
        output = args.output.open("w", encoding="utf-8", newline="") if args.output else sys.stdout
        try:
            if args.format == "jsonl":
                for event in events:
                    output.write(json.dumps(event, separators=(",", ":")) + "\n")
            else:
                columns = ["schema_version", "event_id", "device_id", "laboratory_id", "system_hostname", "display_name", "operating_system", "power_session_id", "event_type", "event_timestamp", "timestamp_source", "metadata"]
                writer = csv.DictWriter(output, fieldnames=columns)
                writer.writeheader()
                for event in events:
                    writer.writerow({key: json.dumps(event[key]) if key == "metadata" and key in event else event.get(key, "") for key in columns})
        finally:
            if args.output:
                output.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return execute(args)
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(f"lab-monitor: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
