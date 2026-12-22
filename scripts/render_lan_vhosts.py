"""Render source-restricted Nginx examples without changing host services."""
from __future__ import annotations

import argparse
import ipaddress
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = ROOT / "infrastructure" / "nginx"
NODES = {
    "linux": ("node-linux.lan.conf.example", "node-linux.lab.example.edu", "192.0.2.101"),
    "mac": ("node-mac.lan.conf.example", "node-mac.lab.example.edu", "192.0.2.102"),
    "test": ("node-test.lan.conf.example", "node-test.lab.example.edu", "192.0.2.103"),
}


def address(value: str, label: str) -> str:
    try:
        parsed = ipaddress.ip_address(value)
        if parsed.version != 4:
            raise ValueError("IPv4 required")
        return str(parsed)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{label} must be an IPv4 or IPv6 address") from exc


def hostname(value: str, label: str) -> str:
    if len(value) > 253 or not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*", value):
        raise argparse.ArgumentTypeError(f"{label} must be a valid DNS hostname")
    return value


def safe_path(value: str, label: str) -> str:
    if not value.startswith("/") or any(char in value for char in "\r\n\";"):
        raise argparse.ArgumentTypeError(f"{label} must be an absolute safe path")
    return value


def render(*, listen_address: str, names: dict[str, str], sources: dict[str, str], cert: str, key: str, output_dir: Path) -> list[Path]:
    listen_address = address(listen_address, "listen address")
    names = {lab: hostname(names[lab], f"{lab} DNS name") for lab in NODES}
    sources = {lab: address(sources[lab], f"{lab} source") for lab in NODES}
    cert = safe_path(cert, "certificate path")
    key = safe_path(key, "key path")
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for lab, (template_name, example_name, example_source) in NODES.items():
        content = (TEMPLATE_DIR / template_name).read_text(encoding="utf-8")
        content = content.replace("listen 192.0.2.10:443 ssl;", f"listen {listen_address}:443 ssl;")
        content = content.replace(example_name, names[lab])
        content = content.replace(example_source, sources[lab])
        content = content.replace("/etc/ssl/certs/lab-monitor-dev-fullchain.pem", cert)
        content = content.replace("/etc/ssl/private/lab-monitor-dev.key", key)
        if "192.0.2." in content or ".lab.example.edu" in content:
            raise ValueError("unsubstituted Nginx example placeholder")
        destination = output_dir / f"lab-monitor-node-{lab}.conf"
        destination.write_text(content, encoding="utf-8")
        destination.chmod(0o644)
        outputs.append(destination)
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen-address", required=True)
    parser.add_argument("--linux-name", required=True)
    parser.add_argument("--mac-name", required=True)
    parser.add_argument("--test-name", required=True)
    parser.add_argument("--linux-source", required=True)
    parser.add_argument("--mac-source", required=True)
    parser.add_argument("--test-source", required=True)
    parser.add_argument("--certificate", default="/etc/ssl/certs/lab-monitor-dev-fullchain.pem")
    parser.add_argument("--key", default="/etc/ssl/private/lab-monitor-dev.key")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    names = {lab: hostname(getattr(args, f"{lab}_name"), f"{lab} DNS name") for lab in NODES}
    sources = {lab: address(getattr(args, f"{lab}_source"), f"{lab} source") for lab in NODES}
    listen_address = address(args.listen_address, "listen address")
    cert = safe_path(args.certificate, "certificate path")
    key = safe_path(args.key, "key path")
    for path in render(listen_address=listen_address, names=names, sources=sources, cert=cert, key=key, output_dir=args.output_dir):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
