"""Versioned, password-protected .cvault archive format."""

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timezone


MAX_ARCHIVE_SIZE = 32 * 1024 * 1024
MAX_PASSWORD_BYTES = 4096
_MAGIC = b"CVLT"
_VERSION = 1
_PREFIX = _MAGIC + bytes([_VERSION])
_SALT_SIZE = 16
_NONCE_SIZE = 12
_HEADER_SIZE = len(_PREFIX) + _SALT_SIZE + _NONCE_SIZE
_TAG_SIZE = 16
_ITERATIONS = 600_000


class InvalidBackup(ValueError):
    """The archive, password or format could not be validated."""


class UnsupportedBackup(InvalidBackup):
    """The archive was produced in a different format version."""


class BackupTooLarge(InvalidBackup):
    """The archive exceeds the supported file size."""


def password_bytes(password: str) -> bytes:
    if not isinstance(password, str) or not password:
        raise InvalidBackup()
    try:
        encoded = password.encode("utf-8")
    except UnicodeError:
        raise InvalidBackup() from None
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise InvalidBackup()
    return encoded


def json_bytes(obj: dict) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InvalidBackup()
        obj[key] = value
    return obj


def read_json_object(raw: bytes) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise InvalidBackup() from None
    if not isinstance(obj, dict):
        raise InvalidBackup()
    return obj


def _archive_key(password: bytes, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", password, b"ci-vault-backup-v1:" + salt, _ITERATIONS, dklen=32
    )


def encode_backup(data: dict, password: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    secret = password_bytes(password)
    salt = secrets.token_bytes(_SALT_SIZE)
    nonce = secrets.token_bytes(_NONCE_SIZE)
    header = _PREFIX + salt + nonce
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "schema_version": _VERSION,
        "sha256": hashlib.sha256(json_bytes(data)).hexdigest(),
        "data": data,
    }
    plaintext = json_bytes(manifest)
    if len(header) + len(plaintext) + _TAG_SIZE > MAX_ARCHIVE_SIZE:
        raise BackupTooLarge()
    return header + AESGCM(_archive_key(secret, salt)).encrypt(nonce, plaintext, header)


def decode_backup(archive: bytes, password: str) -> tuple[str, dict]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(archive) > MAX_ARCHIVE_SIZE:
        raise BackupTooLarge()
    if len(archive) < _HEADER_SIZE + _TAG_SIZE or not archive.startswith(_MAGIC):
        raise InvalidBackup()
    if not archive.startswith(_PREFIX):
        raise UnsupportedBackup()
    secret = password_bytes(password)
    header = archive[:_HEADER_SIZE]
    salt = header[len(_PREFIX):len(_PREFIX) + _SALT_SIZE]
    nonce = header[-_NONCE_SIZE:]
    try:
        plaintext = AESGCM(_archive_key(secret, salt)).decrypt(nonce, archive[_HEADER_SIZE:], header)
    except InvalidTag:
        raise InvalidBackup() from None
    manifest = read_json_object(plaintext)
    version = manifest.get("schema_version")
    if type(version) is not int or version != _VERSION:
        raise UnsupportedBackup()
    created_at = manifest.get("created_at")
    data = manifest.get("data")
    checksum = manifest.get("sha256")
    if not isinstance(created_at, str) or not isinstance(data, dict) or not isinstance(checksum, str):
        raise InvalidBackup()
    try:
        parsed_date = datetime.fromisoformat(created_at)
        if parsed_date.tzinfo != timezone.utc:
            raise InvalidBackup()
        canonical = json_bytes(data)
        actual = hashlib.sha256(canonical).hexdigest()
        if not hmac.compare_digest(actual, checksum):
            raise InvalidBackup()
    except (ValueError, TypeError, RecursionError):
        raise InvalidBackup() from None
    return created_at, data
