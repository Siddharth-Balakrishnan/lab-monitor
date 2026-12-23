"""Signed X.509 CRL validation and TLS context construction."""

from __future__ import annotations

import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from agent.storage.files import atomic_write


def validate_crl(ca_pem: bytes, crl_pem: bytes, *, now: datetime | None = None,
                 clock_skew: timedelta = timedelta(minutes=5)) -> x509.CertificateRevocationList:
    try:
        ca = x509.load_pem_x509_certificate(ca_pem)
        crl = x509.load_pem_x509_crl(crl_pem)
    except ValueError:
        raise ValueError("malformed CA certificate or certificate revocation list") from None
    if crl.issuer != ca.subject:
        raise ValueError("revocation list issuer does not match the trusted CA")
    try:
        if not crl.is_signature_valid(ca.public_key()):
            raise ValueError("revocation list signature is invalid")
    except (TypeError, ValueError):
        raise ValueError("revocation list signature is invalid") from None
    current = now or datetime.now(timezone.utc)
    last = crl.last_update_utc
    next_update = crl.next_update_utc
    if last is None or next_update is None or next_update <= last:
        raise ValueError("revocation list validity interval is invalid")
    if last > current + clock_skew:
        raise ValueError("revocation list is from the future; check system time")
    if current > next_update + clock_skew:
        raise ValueError("revocation list is stale; TLS connections fail closed")
    return crl


def persist_crl(ca_path: Path, crl_path: Path, crl_pem: bytes, *, now: datetime | None = None) -> None:
    validate_crl(ca_path.read_bytes(), crl_pem, now=now)
    atomic_write(crl_path, crl_pem, mode=0o600)


def client_ssl_context(ca_path: Path, crl_path: Path, *, now: datetime | None = None) -> ssl.SSLContext:
    ca_pem = ca_path.read_bytes()
    crl_pem = crl_path.read_bytes()
    validate_crl(ca_pem, crl_pem, now=now)
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    context.load_verify_locations(cadata=(ca_pem + b"\n" + crl_pem).decode("ascii"))
    context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
    context.check_hostname = True
    return context


def certificate_public_key_pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
