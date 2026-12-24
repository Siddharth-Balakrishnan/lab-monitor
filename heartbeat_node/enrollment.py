"""Platform-neutral node key/CSR generation and authenticated enrollment client."""

from __future__ import annotations

import getpass
import logging
import re
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from agent.storage.files import atomic_json, atomic_write, ensure_directory, read_json
from central_server.network_settings import validate_origin
from shared.revocation import persist_crl


def _csr(data_dir: Path, hostname: str) -> tuple[str, str]:
    if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", hostname) or ".." in hostname or "*" in hostname:
        raise ValueError("invalid heartbeat hostname")
    pki = data_dir / "pki"
    ensure_directory(pki)
    pki.chmod(0o700)
    key_path, csr_path, request_path = pki / "node-key.pem", pki / "node.csr.pem", pki / "request.json"
    if key_path.exists() and csr_path.exists() and request_path.exists():
        if key_path.is_symlink() or key_path.stat().st_mode & 0o077:
            raise ValueError("existing node private key permissions are too broad")
        request = read_json(request_path)
        if isinstance(request, dict) and request.get("hostname") == hostname.lower():
            return csr_path.read_text(encoding="ascii"), request["request_id"]
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname.lower())]))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname.lower())]), critical=False)
        .sign(key, hashes.SHA256()))
    atomic_write(key_path, key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
    atomic_write(csr_path, csr.public_bytes(serialization.Encoding.PEM), mode=0o600)
    request_id = str(uuid4())
    atomic_json(request_path, {"request_id": request_id, "hostname": hostname.lower()})
    return csr.public_bytes(serialization.Encoding.PEM).decode("ascii"), request_id


def enroll_node(data_dir: Path, *, central_url: str, laboratory_id: str,
                hostname: str, code: str, client: httpx.Client | None = None,
                allow_local_http: bool = False) -> dict[str, str]:
    """Enroll without printing or persisting the enrollment code or token in logs."""
    data_dir = Path(data_dir)
    ensure_directory(data_dir)
    central_url = validate_origin(central_url, allow_empty=False)
    if central_url.startswith("http://") and not allow_local_http:
        raise ValueError("loopback HTTP enrollment requires explicit development opt-in")
    config_path = data_dir / "config.json"
    config = read_json(config_path)
    if config:
        if config.get("laboratory_id") != laboratory_id or not config.get("node_id"):
            raise ValueError("existing node identity belongs to another laboratory or is incomplete")
        node_id = config["node_id"]
    else:
        admin_token_path = data_dir / "pki" / "local-admin-credential"
        ensure_directory(admin_token_path.parent)
        from heartbeat_node.cli import provision
        provision(data_dir, laboratory_id, admin_token_path)
        config = read_json(config_path)
        node_id = config["node_id"]
    config["heartbeat_hostname"] = hostname.lower()
    atomic_json(config_path, config)
    csr, request_id = _csr(data_dir, hostname)
    owns_client = client is None
    transport = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        response = transport.post(central_url.rstrip("/") + "/api/v1/node-enrollment/redeem", json={
            "schema_version": 1, "laboratory_id": laboratory_id, "enrollment_code": code,
            "node_id": node_id, "request_id": request_id, "csr_pem": csr,
        })
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            transport.close()
    if payload.get("laboratory_id") != laboratory_id or payload.get("node_id") != node_id:
        raise ValueError("central enrollment response identity mismatch")
    pki = data_dir / "pki"
    node_key = serialization.load_pem_private_key((pki / "node-key.pem").read_bytes(), password=None)
    _validate_issued_certificate(payload["certificate_pem"], payload["ca_certificate_pem"], hostname.lower(), key=node_key)
    central_credential = pki / "central-credential"
    atomic_write(central_credential, (payload["node_credential"] + "\n").encode(), mode=0o600)
    version_dir = pki / "versions" / payload["certificate_serial"]
    ensure_directory(version_dir)
    atomic_write(version_dir / "node-chain.pem", payload["certificate_pem"].encode(), mode=0o644)
    atomic_write(version_dir / "node-key.pem", (pki / "node-key.pem").read_bytes(), mode=0o600)
    atomic_write(pki / "ca-cert.pem", payload["ca_certificate_pem"].encode(), mode=0o644)
    if payload.get("crl_pem"):
        persist_crl(pki / "ca-cert.pem", pki / "crl.pem", payload["crl_pem"].encode())
    config.update(central_url=central_url.rstrip("/"), central_credential_file=str(central_credential),
                  tls_cert_file=str(version_dir / "node-chain.pem"), tls_key_file=str(version_dir / "node-key.pem"),
                  tls_ca_file=str(pki / "ca-cert.pem"), node_certificate_expires_at=payload["certificate_expires_at"])
    if isinstance(payload.get("laboratory_name"), str) and payload["laboratory_name"].strip():
        config["laboratory_name"] = payload["laboratory_name"].strip()
    atomic_json(config_path, config)
    (pki / "node.csr.pem").unlink(missing_ok=True)
    return {"laboratory_id": laboratory_id, "node_id": node_id,
            "heartbeat_hostname": hostname.lower(), "certificate_expires_at": payload["certificate_expires_at"]}


def renew_node_certificate(data_dir: Path, central_url: str | None = None,
                           client: httpx.Client | None = None) -> dict[str, str]:
    data_dir = Path(data_dir)
    config = read_json(data_dir / "config.json")
    if not isinstance(config, dict) or not config.get("central_url") or not config.get("node_id"):
        raise ValueError("node enrollment configuration is missing")
    url = validate_origin(central_url or config["central_url"], allow_empty=False)
    credential_path = Path(config["central_credential_file"])
    try:
        if credential_path.is_symlink() or not credential_path.resolve().is_relative_to((data_dir / "pki").resolve()):
            raise ValueError("central credential must be a protected file in node storage")
        if credential_path.stat().st_mode & 0o077:
            raise ValueError("central credential permissions are too broad")
    except OSError:
        raise ValueError("central node credential is unavailable") from None
    token = credential_path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("central node credential is empty")
    hostname = config.get("heartbeat_hostname")
    pki = data_dir / "pki"
    rotation_dir = pki / "renewal"
    ensure_directory(rotation_dir)
    key_path, csr_path = rotation_dir / "node-key.pem", rotation_dir / "node.csr.pem"
    if key_path.exists() and csr_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        csr_pem = csr_path.read_bytes()
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname.lower())]))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname.lower())]), critical=False)
            .sign(key, hashes.SHA256()))
        csr_pem = csr.public_bytes(serialization.Encoding.PEM)
        atomic_write(key_path, key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
        atomic_write(csr_path, csr_pem, mode=0o600)
    owns_client = client is None
    transport = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False)
    try:
        response = transport.post(url + "/api/v1/nodes/certificate/renew", json={
            "schema_version": 1, "laboratory_id": config["laboratory_id"],
            "node_id": config["node_id"], "csr_pem": csr_pem.decode("ascii"),
        }, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            transport.close()
    _validate_issued_certificate(payload["certificate_pem"], payload["ca_certificate_pem"], hostname.lower(), key=key)
    version_dir = pki / "versions" / payload["certificate_serial"]
    ensure_directory(version_dir)
    atomic_write(version_dir / "node-key.pem", key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
    atomic_write(version_dir / "node-chain.pem", payload["certificate_pem"].encode(), mode=0o644)
    atomic_write(pki / "ca-cert.pem", payload["ca_certificate_pem"].encode(), mode=0o644)
    if payload.get("crl_pem"):
        persist_crl(pki / "ca-cert.pem", pki / "crl.pem", payload["crl_pem"].encode())
    config.update(tls_cert_file=str(version_dir / "node-chain.pem"),
                  tls_key_file=str(version_dir / "node-key.pem"),
                  node_certificate_expires_at=payload["certificate_expires_at"])
    atomic_json(data_dir / "config.json", config)
    key_path.unlink(missing_ok=True)
    csr_path.unlink(missing_ok=True)
    return {"certificate_expires_at": payload["certificate_expires_at"], "certificate_serial": payload["certificate_serial"]}


def _validate_issued_certificate(certificate_pem: str, ca_pem: str, hostname: str,
                                 *, key=None) -> None:
    try:
        certificate = x509.load_pem_x509_certificate(certificate_pem.encode("ascii"))
        ca = x509.load_pem_x509_certificate(ca_pem.encode("ascii"))
        now = datetime.now(timezone.utc)
        if (ca.subject != ca.issuer or ca.not_valid_before_utc > now + timedelta(minutes=5)
                or ca.not_valid_after_utc <= now
                or not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                or certificate.issuer != ca.subject or certificate.not_valid_before_utc > now + timedelta(minutes=5)
                or certificate.not_valid_after_utc <= now):
            raise ValueError("issued certificate is not currently valid under the configured CA")
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
        if names != [hostname]:
            raise ValueError("issued certificate hostname does not match the approved node hostname")
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
        if constraints.ca:
            raise ValueError("server certificate unexpectedly has CA capability")
        allowed={x509.ExtensionOID.BASIC_CONSTRAINTS,x509.ExtensionOID.SUBJECT_ALTERNATIVE_NAME,x509.ExtensionOID.EXTENDED_KEY_USAGE}
        if {extension.oid for extension in certificate.extensions} != allowed:
            raise ValueError("server certificate contains unexpected extensions")
        usages=certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if list(usages) != [ExtendedKeyUsageOID.SERVER_AUTH]:
            raise ValueError("server certificate has an unexpected key purpose")
        if key is not None and certificate.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
            raise ValueError("issued certificate does not match the locally generated key")
        ca.public_key().verify(certificate.signature, certificate.tbs_certificate_bytes,
                               ec.ECDSA(certificate.signature_hash_algorithm))
        ca.public_key().verify(ca.signature, ca.tbs_certificate_bytes, ec.ECDSA(ca.signature_hash_algorithm))
    except (ValueError, TypeError, x509.ExtensionNotFound, InvalidSignature) as exc:
        raise ValueError("central returned an invalid node certificate") from exc


class NodeCertificateRenewer:
    """Persistent due-time and retry state for unattended node certificate renewal."""

    def __init__(self, data_dir: Path, *, renew: Callable[[Path], dict[str, str]] = renew_node_certificate,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 logger: logging.Logger | None = None):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "pki" / "renewal-state.json"
        self.renew = renew
        self.now = now
        self.logger = logger or logging.getLogger("lab_monitor.node.renewal")

    def tick(self) -> bool:
        config = read_json(self.data_dir / "config.json", {})
        cert_path = config.get("tls_cert_file") if isinstance(config, dict) else None
        if not cert_path:
            return False
        try:
            pem = Path(cert_path).read_bytes()
            certificate = x509.load_pem_x509_certificate(pem)
            now = self.now()
            state = read_json(self.path, {"schema_version": 1, "attempts": 0})
            next_at = state.get("next_attempt_at")
            if next_at and now < datetime.fromisoformat(next_at.replace("Z", "+00:00")):
                return False
            if certificate.not_valid_after_utc - now > timedelta(days=2):
                state.update(attempts=0, next_attempt_at=(now + timedelta(hours=12)).isoformat().replace("+00:00", "Z"))
                atomic_json(self.path, state)
                return False
            result = self.renew(self.data_dir)
            state.update(attempts=0, last_success_at=now.isoformat().replace("+00:00", "Z"),
                         last_certificate_serial=result.get("certificate_serial"),
                         next_attempt_at=(now + timedelta(hours=12)).isoformat().replace("+00:00", "Z"))
            atomic_json(self.path, state)
            return True
        except Exception as exc:
            try:
                state = read_json(self.path, {"schema_version": 1, "attempts": 0})
                attempts = min(12, max(0, int(state.get("attempts", 0))) + 1)
                delay = min(6 * 3600, 60 * 2 ** (attempts - 1))
                state.update(attempts=attempts,
                             next_attempt_at=(self.now() + timedelta(seconds=delay)).isoformat().replace("+00:00", "Z"),
                             last_error_type=type(exc).__name__)
                atomic_json(self.path, state)
            except Exception as state_error:
                # Storage failure must not terminate the supervised node's
                # renewal loop. The next loop tick retries; no secret/error
                # text from the transport is persisted.
                self.logger.error("node certificate renewal state could not be persisted (%s)",
                                  type(state_error).__name__)
            self.logger.warning("node certificate renewal failed (%s); retry scheduled when state storage permits", type(exc).__name__)
            return False


def prompt_enrollment_code() -> str:
    return getpass.getpass("Single-use heartbeat enrollment code: ")


def system_hostname() -> str:
    return socket.getfqdn() or socket.gethostname()
