"""Single-administrator Argon2id password validation and hashing."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 1024
_HASHER = PasswordHasher()


def validate_password(password: str) -> str:
    if not isinstance(password, str) or not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise ValueError(f"password must contain {PASSWORD_MIN_LENGTH}..{PASSWORD_MAX_LENGTH} characters")
    if not password.strip():
        raise ValueError("password cannot contain only whitespace")
    if len(password.encode("utf-8")) > PASSWORD_MAX_LENGTH * 4:
        raise ValueError("password is too large")
    return password


def hash_password(password: str) -> str:
    return _HASHER.hash(validate_password(password))


def verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or not password or len(password) > PASSWORD_MAX_LENGTH:
        return False
    if not isinstance(encoded, str) or not encoded.startswith("$argon2id$"):
        return False
    try:
        return _HASHER.verify(encoded, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def needs_rehash(encoded: str) -> bool:
    try:
        return _HASHER.check_needs_rehash(encoded)
    except (InvalidHashError, VerificationError):
        return False
