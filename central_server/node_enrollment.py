"""File-backed, single-use heartbeat-node enrollment and constrained PKI."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from agent.storage.files import atomic_json, atomic_write, ensure_directory, read_json

HOST_RE = re.compile(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)(?:\.(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?))*\.?$")
MAX_CSR_BYTES = 16_384
CODE_TTL_SECONDS = 600
CERT_TTL_DAYS = 7


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def validate_hostname(hostname: str) -> str:
    if not isinstance(hostname, str) or not HOST_RE.fullmatch(hostname) or "*" in hostname:
        raise ValueError("heartbeat hostname must be a valid DNS hostname")
    normalized = hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(normalized)
    except ValueError:
        pass
    else:
        raise ValueError("heartbeat hostname must be DNS, not an IP address")
    try:
        normalized.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError("heartbeat hostname must use ASCII/IDNA form") from None
    return normalized


class NodeEnrollment:
    """Owns node enrollment codes, node CA material, and issued certificates.

    State files are JSON and atomically replaced. The central CLI already holds
    the one-writer directory lock; the in-process store lock serializes requests.
    """

    def __init__(self, store):
        self.store = store
        self.directory = store.directory / "pki"
        self.codes_path = store.directory / "node-enrollment.json"
        self.certs_path = store.directory / "node-certificates.json"
        self.codes = read_json(self.codes_path, {"schema_version": 1, "codes": {}})
        self.certificates = read_json(self.certs_path, {"schema_version": 1, "labs": {}, "revoked_serials": []})
        if not isinstance(self.codes, dict) or self.codes.get("schema_version") != 1 or not isinstance(self.codes.get("codes"), dict):
            raise ValueError("invalid node enrollment state")
        if not isinstance(self.certificates, dict) or self.certificates.get("schema_version") != 1:
            raise ValueError("invalid node certificate state")
        self.certificates.setdefault("labs", {})
        self.certificates.setdefault("revoked_serials", [])

    @property
    def ca_cert_path(self) -> Path:
        return self.directory / "ca-cert.pem"

    @property
    def ca_key_path(self) -> Path:
        return self.directory / "ca-key.pem"

    @property
    def seed_path(self) -> Path:
        return self.directory / "enrollment-seed"

    def initialize_ca(self, common_name: str = "Lab Monitor Development CA") -> None:
        """Create CA material only when explicitly invoked by an operator."""
        if not common_name or len(common_name) > 128:
            raise ValueError("invalid CA common name")
        ensure_directory(self.directory)
        self.directory.chmod(0o700)
        if self.ca_key_path.exists() or self.ca_cert_path.exists() or self.seed_path.exists():
            raise FileExistsError("CA material already exists; refusing to replace it")
        key = ec.generate_private_key(ec.SECP384R1())
        now = _now()
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                       .public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(minutes=1))
                       .not_valid_after(now + timedelta(days=3650))
                       .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                       .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                           key_encipherment=False, data_encipherment=False, key_agreement=False,
                           key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
                       .sign(key, hashes.SHA384()))
        atomic_write(self.ca_key_path, key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), mode=0o600)
        atomic_write(self.ca_cert_path, certificate.public_bytes(serialization.Encoding.PEM), mode=0o644)
        atomic_write(self.seed_path, secrets.token_bytes(32), mode=0o600)
        self._write_crl(key, certificate)

    def discovery_document(self, laboratory_id: str) -> dict[str, Any]:
        """Return minimal approved endpoint metadata for HTTPS-authenticated discovery."""
        with self.store.lock:
            lab = self.store.labs.get(laboratory_id)
            current = self.certificates.get("labs", {}).get(laboratory_id, {})
            if (not isinstance(lab, dict) or lab.get("retired_at")
                    or lab.get("node_enrollment_state") != "enrolled"
                    or not lab.get("node_id") or not lab.get("heartbeat_hostname")
                    or current.get("node_id") != lab.get("node_id")):
                raise ValueError("no active enrolled heartbeat node for this laboratory")
            try:
                root = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
                expiry = datetime.fromisoformat(current["not_after"].replace("Z", "+00:00"))
                serial = str(current["serial"])
                hostname = validate_hostname(lab["heartbeat_hostname"])
                if expiry <= _now() or serial in set(self.certificates.get("revoked_serials", [])):
                    raise ValueError
                if root.subject != root.issuer or not root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
                    raise ValueError
            except (OSError, KeyError, TypeError, ValueError, x509.ExtensionNotFound):
                raise ValueError("heartbeat trust information is expired or unavailable") from None
            return {"schema_version": 1, "laboratory_id": laboratory_id,
                    "heartbeat_node_url": f"https://{hostname}:8201",
                    "tls_ca_pem": self.ca_cert_path.read_text(encoding="ascii"),
                    "certificate_expires_at": _stamp(expiry)}

    def issue_code(self, lab_id: str, hostname: str, *, replace: bool = False,
                   acknowledge_unrecovered: bool = False) -> tuple[str, dict[str, Any]]:
        hostname = validate_hostname(hostname)
        with self.store.lock:
            self._load_ca()
            lab = self.store.labs.get(lab_id)
            if not lab or lab.get("retired_at"):
                raise ValueError("active laboratory not found")
            migration = self.store.config.get("ingest_migration")
            if isinstance(migration, dict) and migration.get("state") in {"staged", "committing", "rolling_back"}:
                raise ValueError("complete or roll back the active domain migration before issuing node enrollment")
            current = self.store.credentials["nodes"].get(lab_id, {})
            if current.get("node_id") and current.get("token_hash") and not current.get("retired_at") and not replace:
                raise ValueError("an active node exists; explicitly authorize replacement")
            recovery = "not_replacing"
            if replace and current.get("node_id") and current.get("token_hash") and not current.get("retired_at"):
                pending = self.store.labs[lab_id].get("pending_historical_events")
                if self.store.node_online(lab_id):
                    if pending is None:
                        raise ValueError("wait for a node snapshot before replacing this heartbeat node")
                    if pending > 0:
                        raise ValueError(f"old node still has {pending} historical records pending; allow it to forward them first")
                    recovery = "drained"
                else:
                    if not acknowledge_unrecovered:
                        raise ValueError("old node is unreachable; explicitly acknowledge that unforwarded history cannot be recovered")
                    recovery = "old_node_unavailable_history_may_be_unrecovered"
            pending = [row for row in self.codes["codes"].values()
                       if row.get("laboratory_id") == lab_id and row.get("state") == "pending"]
            for row in pending:
                row["state"] = "revoked"
                row["revoked_at"] = _stamp()
            code = secrets.token_urlsafe(32)
            code_id = str(uuid4())
            created = _now()
            row = {"code_hash": _code_hash(code), "laboratory_id": lab_id,
                   "hostname": hostname, "replace": bool(replace), "state": "pending",
                   "created_at": _stamp(created), "expires_at": _stamp(created + timedelta(seconds=CODE_TTL_SECONDS)),
                   "attempts": 0, "code_id": code_id,
                   "replacement_recovery": recovery}
            codes = {"schema_version": 1, "codes": {**self.codes["codes"], code_id: row}}
            atomic_json(self.codes_path, codes)
            self.codes = codes
            updated_lab = {**lab, "heartbeat_hostname": hostname, "node_enrollment_state": "code_issued"}
            atomic_json(self.store._lab_dir(lab_id) / "laboratory.json", updated_lab)
            self.store.labs[lab_id] = updated_lab
            return code, {key: value for key, value in row.items() if key != "code_hash"}

    def revoke_code(self, lab_id: str) -> bool:
        with self.store.lock:
            changed = False
            codes = json.loads(json.dumps(self.codes))
            for row in codes["codes"].values():
                if row.get("laboratory_id") == lab_id and row.get("state") == "pending":
                    row.update(state="revoked", revoked_at=_stamp())
                    changed = True
            if changed:
                atomic_json(self.codes_path, codes)
                self.codes = codes
                lab = self.store.labs.get(lab_id)
                if lab:
                    updated = {**lab, "node_enrollment_state": "revoked"}
                    atomic_json(self.store._lab_dir(lab_id) / "laboratory.json", updated)
                    self.store.labs[lab_id] = updated
            return changed

    def revoke_all_pending(self) -> None:
        with self.store.lock:
            codes = json.loads(json.dumps(self.codes))
            changed = False
            for row in codes["codes"].values():
                current = self.store.credentials["nodes"].get(row.get("laboratory_id"), {})
                prepared_without_commit = row.get("state") == "prepared" and current.get("token_hash") != row.get("token_hash")
                if row.get("state") == "pending" or prepared_without_commit:
                    row.update(state="revoked", revoked_at=_stamp(), revoke_reason="administrator credential changed")
                    changed = True
            if changed:
                atomic_json(self.codes_path, codes)
                self.codes = codes

    def revoke_node_certificate(self, lab_id: str) -> None:
        with self.store.lock:
            if not self.directory.exists() or not self.ca_key_path.exists():
                return
            current = self.certificates["labs"].get(lab_id)
            if not current:
                return
            certs = json.loads(json.dumps(self.certificates))
            serials = set(certs["revoked_serials"])
            serials.add(current["serial"])
            certs["revoked_serials"] = sorted(serials)
            certs["labs"][lab_id]["revoked_at"] = _stamp()
            atomic_json(self.certs_path, certs)
            self.certificates = certs
            ca_key, ca_cert, _ = self._load_ca()
            self._write_crl(ca_key, ca_cert)

    def public_lab_state(self, lab_id: str) -> dict[str, Any]:
        lab = self.store.labs[lab_id]
        issued = self.certificates["labs"].get(lab_id, {})
        pending = [row for row in self.codes["codes"].values()
                   if row.get("laboratory_id") == lab_id and row.get("state") == "pending"]
        if lab.get("retired_at"):
            state = "retired"
        elif not lab.get("node_id"):
            state = "not_registered"
        elif issued and issued.get("revoked_at"):
            state = "revoked"
        elif pending:
            state = "pending_enrollment"
        elif issued:
            state = "enrolled"
        else:
            state = "legacy_manually_registered"
        if pending:
            state = "enrollment_code_expired" if _now() >= datetime.fromisoformat(pending[-1]["expires_at"].replace("Z", "+00:00")) else "pending_enrollment"
        cert_state = "not_issued"
        if issued:
            expires = datetime.fromisoformat(issued["not_after"].replace("Z", "+00:00"))
            cert_state = ("revoked" if issued.get("revoked_at") else "expired" if _now() >= expires
                          else "expiring" if expires - _now() <= timedelta(days=2) else "valid")
        labels = {"not_registered": "Not registered", "legacy_manually_registered": "Legacy manually registered node",
                  "pending_enrollment": "Pending enrollment", "enrollment_code_expired": "Enrollment code expired",
                  "revoked": "Revoked", "retired": "Retired"}
        enrollment_label = labels.get(state, f"Enrolled · certificate {cert_state}" if issued else state.replace("_", " ").title())
        return {"heartbeat_hostname": lab.get("heartbeat_hostname"),
                "enrollment_state": state, "enrollment_label": enrollment_label,
                "certificate_state": cert_state,
                "ca_ready": self.ca_key_path.is_file() and self.ca_cert_path.is_file() and self.seed_path.is_file(),
                "certificate_expires_at": issued.get("not_after"),
                "certificate_serial": issued.get("serial"),
                "certificate_revoked": bool(issued.get("revoked_at"))}

    def _load_ca(self):
        if not self.ca_key_path.is_file() or not self.ca_cert_path.is_file() or not self.seed_path.is_file():
            raise RuntimeError("node enrollment CA is not initialized")
        if self.ca_key_path.stat().st_mode & 0o077 or self.seed_path.stat().st_mode & 0o077:
            raise RuntimeError("CA private files must be restricted to the central service account")
        key = serialization.load_pem_private_key(self.ca_key_path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
        return key, cert, self.seed_path.read_bytes()

    @staticmethod
    def _validate_csr(csr_pem: str, hostname: str):
        if not isinstance(csr_pem, str) or len(csr_pem.encode()) > MAX_CSR_BYTES:
            raise ValueError("CSR is missing or too large")
        try:
            csr = x509.load_pem_x509_csr(csr_pem.encode("ascii"))
        except (ValueError, UnicodeError):
            raise ValueError("malformed CSR") from None
        if not csr.is_signature_valid:
            raise ValueError("CSR signature is invalid")
        public = csr.public_key()
        if isinstance(public, rsa.RSAPublicKey):
            if not 2048 <= public.key_size <= 4096:
                raise ValueError("RSA key must be 2048..4096 bits")
        elif isinstance(public, ec.EllipticCurvePublicKey):
            if not isinstance(public.curve, (ec.SECP256R1, ec.SECP384R1)):
                raise ValueError("unsupported EC key curve")
        else:
            raise ValueError("unsupported node key type")
        common_names = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        if len(common_names) != 1 or common_names[0].value.lower() != hostname:
            raise ValueError("CSR common name does not match the laboratory hostname")
        if len(csr.extensions) != 1 or not isinstance(csr.extensions[0].value, x509.SubjectAlternativeName):
            raise ValueError("CSR must contain only one DNS subject alternative name")
        names = csr.extensions[0].value.get_values_for_type(x509.DNSName)
        if names != [hostname] or len(csr.extensions[0].value) != 1:
            raise ValueError("CSR SAN must exactly match the approved laboratory hostname")
        return csr

    def _sign(self, csr, hostname: str, ca_key, ca_cert) -> tuple[str, str, str]:
        now = _now()
        serial = x509.random_serial_number()
        certificate = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(ca_cert.subject)
            .public_key(csr.public_key()).serial_number(serial)
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=CERT_TTL_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA384()))
        pem = certificate.public_bytes(serialization.Encoding.PEM).decode() + ca_cert.public_bytes(serialization.Encoding.PEM).decode()
        return pem, str(serial), _stamp(now + timedelta(days=CERT_TTL_DAYS))

    def redeem(self, lab_id: str, code: str, node_id: str, csr_pem: str, request_id: str) -> dict[str, str]:
        if not isinstance(code, str) or not 32 <= len(code) <= 256:
            raise ValueError("invalid enrollment code")
        try:
            node_id = str(__import__("uuid").UUID(node_id))
            request_id = str(__import__("uuid").UUID(request_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid node or request ID") from None
        with self.store.lock:
            lab = self.store.labs.get(lab_id)
            if not lab or lab.get("retired_at"):
                raise ValueError("active laboratory not found")
            migration = self.store.config.get("ingest_migration")
            if isinstance(migration, dict) and migration.get("state") in {"staged", "committing", "rolling_back"}:
                raise ValueError("complete or roll back the active domain migration before node enrollment")
            row_id = next((key for key, row in self.codes["codes"].items()
                           if hmac.compare_digest(row.get("code_hash", ""), _code_hash(code))), None)
            row = self.codes["codes"].get(row_id) if row_id else None
            if not row or row.get("laboratory_id") != lab_id or row.get("state") not in {"pending", "prepared", "used"}:
                raise ValueError("enrollment code is invalid, revoked, or already used")
            if _now() >= datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")) and row.get("state") == "pending":
                raise ValueError("enrollment code expired")
            csr = self._validate_csr(csr_pem, row["hostname"])
            csr_fingerprint = hashlib.sha256(csr.public_bytes(serialization.Encoding.DER)).hexdigest()
            if row.get("state") in {"used", "prepared"}:
                if row.get("node_id") != node_id or row.get("request_id") != request_id or row.get("csr_fingerprint") != csr_fingerprint:
                    raise ValueError("enrollment code has already been consumed")
                if row.get("state") == "prepared":
                    self._commit_prepared(row_id, row)
                return self._response(row, lab_id)
            current = self.store.credentials["nodes"].get(lab_id, {})
            if not row.get("replace") and current.get("node_id") and current.get("token_hash") and not current.get("retired_at"):
                raise ValueError("laboratory already has an active heartbeat node")
            if any(entry.get("node_id") == node_id and other != lab_id for other, entry in self.store.credentials["nodes"].items()):
                raise ValueError("node identity already belongs to another laboratory")
            ca_key, ca_cert, seed = self._load_ca()
            token = hmac.new(seed, ("node-credential\0" + row_id + "\0" + node_id + "\0" + request_id + "\0" + csr_fingerprint).encode(), hashlib.sha256).hexdigest()
            certificate, serial, expires = self._sign(csr, row["hostname"], ca_key, ca_cert)
            if current.get("node_id") and current.get("token_hash"):
                old = self.certificates["labs"].get(lab_id, {}).get("serial")
                revoked = list(self.certificates["revoked_serials"])
                if old and old not in revoked:
                    revoked.append(old)
            else:
                revoked = list(self.certificates["revoked_serials"])
            row.update(state="prepared", node_id=node_id, request_id=request_id,
                       csr_fingerprint=csr_fingerprint, token_hash=hashlib.sha256(token.encode()).hexdigest(),
                       certificate_pem=certificate, certificate_serial=serial, certificate_expires_at=expires,
                       revoked_serials=revoked, prepared_at=_stamp())
            codes = {"schema_version": 1, "codes": {**self.codes["codes"], row_id: row}}
            atomic_json(self.codes_path, codes)
            self.codes = codes
            self._commit_prepared(row_id, row)
            return {"laboratory_id": lab_id, "laboratory_name": self.store.labs[lab_id]["name"], "node_id": node_id, "node_credential": token,
                    "certificate_pem": certificate, "ca_certificate_pem": self.ca_cert_path.read_text(),
                    "crl_pem": (self.directory / "crl.pem").read_text(),
                    "certificate_expires_at": expires, "certificate_serial": serial}

    def _commit_prepared(self, row_id: str, row: dict[str, Any]) -> None:
        lab_id = row["laboratory_id"]
        certs = json.loads(json.dumps(self.certificates))
        certs["revoked_serials"] = list(set(certs["revoked_serials"]) | set(row.get("revoked_serials", [])))
        certs["labs"][lab_id] = {"node_id": row["node_id"], "serial": row["certificate_serial"],
                                 "not_after": row["certificate_expires_at"], "certificate_pem": row["certificate_pem"],
                                 "csr_fingerprint": row["csr_fingerprint"]}
        atomic_json(self.certs_path, certs)
        credentials = json.loads(json.dumps(self.store.credentials))
        credentials["nodes"][lab_id] = {"node_id": row["node_id"], "token_hash": row["token_hash"],
                                        "retired_at": None, "enrollment_id": row["code_id"]}
        atomic_json(self.store.directory / "credentials.json", credentials)
        lab = {**self.store.labs[lab_id], "node_id": row["node_id"],
               "heartbeat_hostname": row["hostname"], "node_enrollment_state": "enrolled",
               "node_enrolled_at": row.get("prepared_at")}
        atomic_json(self.store._lab_dir(lab_id) / "laboratory.json", lab)
        row.update(state="used", used_at=row.get("prepared_at"))
        codes = {"schema_version": 1, "codes": {**self.codes["codes"], row_id: row}}
        atomic_json(self.codes_path, codes)
        self.store.credentials, self.store.labs[lab_id] = credentials, lab
        self.certificates, self.codes = certs, codes
        ca_key, ca_cert, _ = self._load_ca()
        self._write_crl(ca_key, ca_cert)

    def _response(self, row: dict[str, Any], lab_id: str) -> dict[str, str]:
        _, _, seed = self._load_ca()
        fingerprint = row["csr_fingerprint"]
        token = hmac.new(seed, ("node-credential\0" + row["code_id"] + "\0" + row["node_id"] + "\0" + row["request_id"] + "\0" + fingerprint).encode(), hashlib.sha256).hexdigest()
        return {"laboratory_id": lab_id, "laboratory_name": self.store.labs[lab_id]["name"], "node_id": row["node_id"], "node_credential": token,
                "certificate_pem": row["certificate_pem"], "ca_certificate_pem": self.ca_cert_path.read_text(),
                "crl_pem": (self.directory / "crl.pem").read_text(),
                "certificate_expires_at": row["certificate_expires_at"], "certificate_serial": row["certificate_serial"]}

    def renew(self, lab_id: str, node_id: str, csr_pem: str) -> dict[str, str]:
        with self.store.lock:
            entry = self.store.credentials["nodes"].get(lab_id)
            if not entry or entry.get("node_id") != node_id or entry.get("retired_at"):
                raise ValueError("node is not authorized")
            hostname = validate_hostname(self.store.labs[lab_id].get("heartbeat_hostname", ""))
            csr = self._validate_csr(csr_pem, hostname)
            csr_fingerprint = hashlib.sha256(csr.public_bytes(serialization.Encoding.DER)).hexdigest()
            prior = self.certificates["labs"].get(lab_id, {})
            if prior.get("node_id") == node_id and prior.get("csr_fingerprint") == csr_fingerprint:
                return {"certificate_pem": prior["certificate_pem"],
                        "ca_certificate_pem": self.ca_cert_path.read_text(),
                        "crl_pem": (self.directory / "crl.pem").read_text(),
                        "certificate_expires_at": prior["not_after"], "certificate_serial": prior["serial"]}
            ca_key, ca_cert, _ = self._load_ca()
            certificate, serial, expires = self._sign(csr, hostname, ca_key, ca_cert)
            certs = json.loads(json.dumps(self.certificates))
            old = certs["labs"].get(lab_id, {}).get("serial")
            if old:
                certs["revoked_serials"] = list(set(certs["revoked_serials"]) | {old})
            certs["labs"][lab_id] = {"node_id": node_id, "serial": serial, "not_after": expires,
                                     "certificate_pem": certificate, "csr_fingerprint": csr_fingerprint}
            atomic_json(self.certs_path, certs)
            self.certificates = certs
            self._write_crl(ca_key, ca_cert)
            return {"certificate_pem": certificate, "ca_certificate_pem": self.ca_cert_path.read_text(),
                    "crl_pem": (self.directory / "crl.pem").read_text(),
                    "certificate_expires_at": expires, "certificate_serial": serial}

    def _write_crl(self, ca_key, ca_cert) -> None:
        now = _now()
        builder = x509.CertificateRevocationListBuilder().issuer_name(ca_cert.subject).last_update(now).next_update(now + timedelta(hours=24))
        for value in sorted(set(self.certificates["revoked_serials"])):
            builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(int(value)).revocation_date(now).build())
        crl = builder.sign(ca_key, hashes.SHA384())
        atomic_write(self.directory / "crl.pem", crl.public_bytes(serialization.Encoding.PEM), mode=0o644)
