"""Validation for administrator-configured service origin URLs."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
FIELDS = ("admin_url", "ingest_url", "distribution_url")


def validate_origin(value: str, *, allow_empty: bool = True) -> str:
    """Return a normalized origin, accepting HTTP only for loopback testing."""
    if not isinstance(value, str):
        raise ValueError("URL must be text")
    value = value.strip()
    if not value:
        if allow_empty:
            return ""
        raise ValueError("URL is required")
    if len(value) > 512 or any(ord(char) < 32 or char.isspace() for char in value):
        raise ValueError("URL contains invalid characters or is too long")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("malformed URL") from None
    if not host or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("enter a service origin only, without credentials, path, query, or fragment")
    is_loopback = host.casefold() == "localhost"
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_loopback and (ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved):
            raise ValueError("reserved IP address")
        is_loopback = ip.is_loopback
        normalized_host = f"[{ip.compressed}]" if ip.version == 6 else ip.compressed
    except ValueError:
        # Preserve policy errors from parsed IP literals instead of trying to
        # reinterpret them as DNS names.
        if ":" in host or host.replace(".", "").isdigit():
            raise ValueError("link-local, unspecified, multicast, and reserved IP addresses are not valid service origins") from None
        try:
            ascii_host = host.encode("idna").decode("ascii").rstrip(".")
        except UnicodeError:
            raise ValueError("invalid internationalized hostname") from None
        if len(ascii_host) > 253 or not all(LABEL.fullmatch(label) for label in ascii_host.split(".")):
            raise ValueError("invalid hostname") from None
        normalized_host = ascii_host.lower()
    if parsed.scheme.lower() != "https" and not (parsed.scheme.lower() == "http" and is_loopback):
        raise ValueError("HTTPS is required except for loopback development URLs")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("invalid URL port")
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("only HTTP and HTTPS service origins are supported")
    if (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        port = None
    return f"{scheme}://{normalized_host}" + (f":{port}" if port is not None else "")


def validate_domains(values: dict[str, str]) -> dict[str, str]:
    if set(values) != set(FIELDS):
        raise ValueError("all three service URL fields are required")
    normalized = {key: validate_origin(values[key]) for key in FIELDS}
    nonempty = [value.casefold() for value in normalized.values() if value]
    if len(nonempty) != len(set(nonempty)):
        raise ValueError("service URLs must be unique")
    return normalized
