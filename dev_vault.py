"""
dev_vault.py: Backend brankas kredensial pribadi (Zero-Knowledge, terpisah dari /app dan /bank).

Catatan keamanan & isolasi:
- TIDAK mengimpor auth, bank_service, billing, settings_store, credit_system, generator,
  ui, bank_portal, atau main.
- Menggunakan Dual-Slot Envelope Encryption (stdlib murni):
  - Data dienkripsi oleh DEK acak 64-byte (SHA256-CTR + HMAC-SHA256 Encrypt-then-MAC).
  - Slot 1: DEK dikunci oleh Master Password (PBKDF2-SHA256, 300.000 iterasi).
  - Slot 2: DEK dikunci oleh Recovery Key (CLST-XXXX-XXXX-XXXX-XXXX, 300.000 iterasi).
- Tidak ada file kunci terpisah di disk. DEK hanya berada di RAM selama sesi aktif
  dan otomatis dihapus setelah 10 menit tidak aktif (auto-lock) atau saat dikunci manual.
"""
import base64
import copy
import gzip
import hashlib
import hmac
import logging
import json
import os
import re
import secrets
import shutil
import string
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple
from uuid import UUID

from config import DATA_FOLDER, USERS_FOLDER
from file_lock import (
    get_process_file_lock,
    DynamicCrossProcessRLock,
    atomic_replace_with_retry,
    read_json_safe_retry,
    write_bytes_atomic,
    write_json_atomic,
)

_logger = logging.getLogger(__name__)

from session_expiry import session_deadline
from shop_journal import recover_shop_journal
from vault_backup import InvalidBackup, decode_backup, encode_backup, password_bytes, read_json_object
import work_office_service

VAULT_PATH = os.path.join(DATA_FOLDER, "dev_vault.enc.json")
VAULT_INBOX_PATH = os.path.join(DATA_FOLDER, "dev_vault_inbox.enc.json")
VAULT_INBOX_PUBKEY_PATH = os.path.join(DATA_FOLDER, "dev_vault_inbox.pub.json")
VAULT_INBOX_KEY_PATH = os.path.join(DATA_FOLDER, ".dev_vault_inbox.key")  # hanya untuk migrasi baca-sekali legacy v1
APP_USERS_PATH = os.path.join(DATA_FOLDER, "users.json")
APP_SESSIONS_PATH = os.path.join(DATA_FOLDER, "sessions.json")
APP_CREDIT_LEDGER_PATH = os.path.join(DATA_FOLDER, "credit_ledger.json")
APP_BILLING_PATH = os.path.join(DATA_FOLDER, "app_billing.json")
APP_SETTINGS_PATH = os.path.join(DATA_FOLDER, "app_settings.json")
APP_USERS_OUTPUT_DIR = USERS_FOLDER
BANK_USERS_PATH = os.path.join(DATA_FOLDER, "bank_users.json")
BANK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "bank_sessions.json")
BANK_LEDGER_PATH = os.path.join(DATA_FOLDER, "bank_ledger.json")
WORK_USERS_PATH = os.path.join(DATA_FOLDER, "work_users.json")
WORK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "work_sessions.json")
WORK_PROFILES_PATH = os.path.join(DATA_FOLDER, "work_profiles.json")
VAULT_AUDIT_LOG_PATH: Optional[str] = None
VAULT_RESET_TOKEN_PATH = os.path.join(DATA_FOLDER, ".vault-reset-token")
VAULT_RESET_TOKEN_TTL_SECONDS = 600
ACCOUNT_DELETION_ERROR = "Penghapusan akun gagal. Periksa status akun sebelum mencoba kembali."
_deletion_tx_lock = threading.RLock()

AUDIT_ACTION_META: Dict[str, Tuple[str, str]] = {
    "VAULT_INIT": ("Inisialisasi Brankas", "vault_access"),
    "VAULT_UNLOCK": ("Buka Brankas", "vault_access"),
    "VAULT_LOCK": ("Kunci Brankas", "vault_access"),
    "VAULT_RECOVER": ("Pulihkan via Recovery Key", "vault_access"),
    "VAULT_RESET": ("Reset Brankas Darurat", "vault_access"),
    "REVEAL_ALL": ("Perlihatkan Semua Password", "reveal_copy"),
    "REVEAL_PASSWORD": ("Lihat Password", "reveal_copy"),
    "COPY_PASSWORD": ("Salin Password", "reveal_copy"),
    "PASSWORD_NOTE_SAVE": ("Simpan Catatan Password", "password_change"),
    "PASSWORD_NOTE_DELETE": ("Hapus Catatan Password", "password_change"),
    "PASSWORD_RESET": ("Reset Password Akun", "password_change"),
    "MASTER_PW_CHANGE": ("Ubah Master Password", "password_change"),
    "RECOVERY_KEY_ROTATE": ("Rotasi Recovery Key", "password_change"),
    "FORCE_LOGOUT": ("Logout Paksa Sesi", "force_logout"),
    "FORCE_LOGOUT_ALL": ("Putus Semua Sesi Lain", "force_logout"),
    "ACCOUNT_PERMANENT_DELETE": ("Hapus Permanen Akun", "account_deletion"),
    "VAULT_BACKUP_EXPORT": ("Ekspor Backup Vault", "vault_access"),
    "VAULT_BACKUP_PREVIEW": ("Pratinjau Restore Vault", "vault_access"),
    "VAULT_BACKUP_RATE_LIMIT": ("Validasi Backup Diblokir Sementara", "vault_access"),
    "VAULT_BACKUP_RESTORE": ("Restore Vault", "vault_access"),
    "CONTROL_APPROVE": ("Setujui akses Control Plane", "vault_access"),
    "CONTROL_ISSUE": ("Terbitkan sesi Control Plane", "vault_access"),
    "CONTROL_EXECUTE_START": ("Mulai aksi Control Plane", "vault_access"),
    "CONTROL_EXECUTE": ("Hasil aksi Control Plane", "vault_access"),
    "CONTROL_REJECT": ("Tolak permintaan Control Plane", "vault_access"),
    "CONTROL_CANCEL": ("Batalkan permintaan Control Plane", "vault_access"),
    "CONTROL_REVOKE": ("Cabut akses Control Plane", "vault_access"),
    "CONTROL_LOCK": ("Kunci akses Control Plane", "vault_access"),
    "CONTROL_BRIDGE_LOST": ("Putus jembatan Control Plane", "vault_access"),
    "CONTROL_APP_ELEVATION_REQUEST": ("Minta elevasi akses App", "vault_access"),
    "CONTROL_APP_ELEVATION_APPROVE": ("Setujui elevasi akses App", "vault_access"),
    "CONTROL_APP_ELEVATION_END": ("Akhiri elevasi akses App", "vault_access"),
    "CONTROL_BILLING_ELEVATION_REQUEST": ("Minta elevasi rekonsiliasi Trial", "vault_access"),
    "CONTROL_BILLING_ELEVATION_APPROVE": ("Setujui elevasi rekonsiliasi Trial", "vault_access"),
    "CONTROL_BILLING_ELEVATION_END": ("Akhiri elevasi rekonsiliasi Trial", "vault_access"),
    "CONTROL_APP_OVERRIDE_ELEVATION_REQUEST": ("Minta elevasi override App", "vault_access"),
    "CONTROL_APP_OVERRIDE_ELEVATION_APPROVE": ("Setujui elevasi override App", "vault_access"),
    "CONTROL_APP_OVERRIDE_ELEVATION_END": ("Akhiri elevasi override App", "vault_access"),
    "CONTROL_BANK_SESSION_ELEVATION_REQUEST": ("Minta elevasi pencabutan sesi Bank", "vault_access"),
    "CONTROL_BANK_SESSION_ELEVATION_APPROVE": ("Setujui elevasi pencabutan sesi Bank", "vault_access"),
    "CONTROL_BANK_SESSION_ELEVATION_END": ("Akhiri elevasi pencabutan sesi Bank", "vault_access"),
    "CONTROL_BANK_PAYMENT_ELEVATION_REQUEST": ("Minta elevasi rekonsiliasi transaksi Bank", "vault_access"),
    "CONTROL_BANK_PAYMENT_ELEVATION_APPROVE": ("Setujui elevasi rekonsiliasi transaksi Bank", "vault_access"),
    "CONTROL_BANK_PAYMENT_ELEVATION_END": ("Akhiri elevasi rekonsiliasi transaksi Bank", "vault_access"),
    "CONTROL_BANK_BALANCE_ELEVATION_REQUEST": ("Minta elevasi penyesuaian saldo Bank", "vault_access"),
    "CONTROL_BANK_BALANCE_ELEVATION_APPROVE": ("Setujui elevasi penyesuaian saldo Bank", "vault_access"),
    "CONTROL_BANK_BALANCE_ELEVATION_END": ("Akhiri elevasi penyesuaian saldo Bank", "vault_access"),
    "CONTROL_WORK_SESSION_ELEVATION_REQUEST": ("Minta elevasi pencabutan sesi pekerja Work", "vault_access"),
    "CONTROL_WORK_SESSION_ELEVATION_APPROVE": ("Setujui elevasi pencabutan sesi pekerja Work", "vault_access"),
    "CONTROL_WORK_SESSION_ELEVATION_END": ("Akhiri elevasi pencabutan sesi pekerja Work", "vault_access"),
    "CONTROL_WORK_SHOP_ELEVATION_REQUEST": ("Minta elevasi pemulihan jurnal Shop", "vault_access"),
    "CONTROL_WORK_SHOP_ELEVATION_APPROVE": ("Setujui elevasi pemulihan jurnal Shop", "vault_access"),
    "CONTROL_WORK_SHOP_ELEVATION_END": ("Akhiri elevasi pemulihan jurnal Shop", "vault_access"),
    "CONTROL_WORK_COIN_ELEVATION_REQUEST": ("Minta elevasi penyesuaian Celeste Coin", "vault_access"),
    "CONTROL_WORK_COIN_ELEVATION_APPROVE": ("Setujui elevasi penyesuaian Celeste Coin", "vault_access"),
    "CONTROL_WORK_COIN_ELEVATION_END": ("Akhiri elevasi penyesuaian Celeste Coin", "vault_access"),
}
_CLIENT_AUDIT_ACTIONS = frozenset({"REVEAL_ALL", "REVEAL_PASSWORD", "COPY_PASSWORD"})
_AUDIT_MODULES = frozenset({"vault", "app", "bank", "work", "all"})
_AUDIT_MAX_BYTES = 5 * 1024 * 1024


def _get_audit_log_path() -> str:
    if VAULT_AUDIT_LOG_PATH:
        return VAULT_AUDIT_LOG_PATH
    base_dir = os.path.dirname(VAULT_PATH) or DATA_FOLDER
    return os.path.join(base_dir, "dev_vault_audit.jsonl")


def _audit_archives(path: Path) -> List[Path]:
    # After publication, the gzip is authoritative even if cleanup was interrupted.
    pattern = f"{path.name}.*"
    archives = {archive.with_suffix(".pending"): archive for archive in path.parent.glob(pattern + ".gz")}
    for pending in path.parent.glob(pattern + ".pending"):
        archives.setdefault(pending, pending)
    return [archives[key] for key in sorted(archives, reverse=True)]


def _rotate_audit_log(path: Path, incoming_size: int) -> None:
    """Roll over complete segments under the audit lock, keeping a recoverable source."""
    try:
        active_size = path.stat().st_size
    except FileNotFoundError:
        active_size = 0

    if active_size and active_size + incoming_size <= _AUDIT_MAX_BYTES:
        return
    if active_size:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        pending = path.with_name(f"{path.name}.{stamp}.{secrets.token_hex(6)}.pending")
        atomic_replace_with_retry(str(path), str(pending))

    for pending in path.parent.glob(f"{path.name}.*.pending"):
        archive = pending.with_suffix(".gz")
        if not archive.exists():
            temporary = pending.with_suffix(".tmp")
            try:
                with pending.open("rb") as source, temporary.open("wb") as output:
                    with gzip.GzipFile(filename="", mode="wb", fileobj=output, compresslevel=6, mtime=0) as compressed:
                        shutil.copyfileobj(source, compressed)
                    output.flush()
                    os.fsync(output.fileno())
                atomic_replace_with_retry(str(temporary), str(archive))
            finally:
                temporary.unlink(missing_ok=True)
        pending.unlink()


def _split_account_key_for_audit(account_key: str) -> Tuple[str, str]:
    raw = str(account_key or "").strip()
    if ":" in raw:
        portal, _, uname = raw.partition(":")
        p = portal.strip().lower()
        return (p if p in _AUDIT_MODULES else "vault"), (uname.strip() or raw)[:96]
    return "vault", (raw or "-")[:96]


def _append_audit_log_unlocked(
    action: str,
    module: str,
    target: str,
    success: bool,
    affected_modules: Optional[List[str]] = None,
    details: Optional[dict] = None,
    *,
    required: bool = False,
) -> dict:
    """Append-only JSON Lines log: tidak pernah mengedit/menghapus baris maupun menyimpan password/token."""
    act = str(action or "").strip().upper()
    label, category = AUDIT_ACTION_META.get(act, (act or "Aktivitas", "vault_access"))
    mod = str(module or "vault").strip().lower()
    if mod not in _AUDIT_MODULES:
        mod = "vault"
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "action": act,
        "action_label": label,
        "category": category,
        "module": mod,
        "target": str(target or "-").strip()[:160] or "-",
        "status": "Berhasil" if success else "Gagal",
    }
    if affected_modules:
        clean_mods = [str(m).strip().lower() for m in affected_modules if str(m).strip().lower() in _AUDIT_MODULES]
        if clean_mods:
            entry["affected_modules"] = list(dict.fromkeys(clean_mods))
    if isinstance(details, dict) and details:
        entry["details"] = details
    try:
        path = Path(_get_audit_log_path())
        line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        with _audit_file_lock:
            try:
                _rotate_audit_log(path, len(line))
            except OSError:
                _logger.exception("Rotasi Audit Log Vault gagal.")
            with path.open("ab") as f:
                f.write(line)
                if required:
                    f.flush()
                    os.fsync(f.fileno())
    except Exception:
        if required:
            raise
    return entry

_VAULT_KDF_ITERATIONS = 300_000
_APP_PBKDF2_ITERATIONS = 200_000   # harus sama persis dengan auth.py
_BANK_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan bank_service.py
_WORK_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan work_service.py
AUTO_LOCK_SECONDS = 600            # 10 menit auto-lock

_MASTER_DOMAIN = b"ci-vault-master-v1"
_RECOVERY_DOMAIN = b"ci-vault-recovery-v1"
_PAYLOAD_AAD = b"ci-vault-payload-v1"
_INBOX_AAD = b"ci-vault-inbox-v1"
_INBOX_V2_AAD = b"ci-vault-inbox-v2"
_INBOX_MAX_RECORDS = 500
_INBOX_ALG = "x25519-sha256-ctr-hmac"
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # tanpa 0/O/1/I

# DAG lintas modul: .bank.lock -> .work.lock -> .credit_ledger.lock -> .dev_vault.lock -> .dev_vault_inbox.lock
_bank_file_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(BANK_LEDGER_PATH) or DATA_FOLDER, ".bank.lock")
)
_work_file_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(WORK_PROFILES_PATH) or DATA_FOLDER, ".work.lock")
)
_credit_file_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(APP_CREDIT_LEDGER_PATH) or DATA_FOLDER, ".credit_ledger.lock")
)
_vault_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(VAULT_PATH) or DATA_FOLDER, ".dev_vault.lock")
)
_inbox_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(VAULT_INBOX_PATH) or DATA_FOLDER, ".dev_vault_inbox.lock")
)
_audit_file_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(_get_audit_log_path()) or DATA_FOLDER, ".dev_vault_audit.lock")
)
_vault_sessions: Dict[str, dict] = {}


# ═══════════════════════════════════════════════════════════════
# UTILITAS FILE ATOMIK & KRIPTOGRAFI ZERO-KNOWLEDGE
# ═══════════════════════════════════════════════════════════════

def _write_json_atomic(path: str, payload: dict) -> None:
    write_json_atomic(path, payload)


def _read_json_safe(path: str, default: dict) -> dict:
    return read_json_safe_retry(path, default)


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def _aead_encrypt(key64: bytes, plaintext: bytes, aad: bytes) -> dict:
    enc_key, mac_key = key64[:32], key64[32:]
    nonce = secrets.token_bytes(16)
    ks = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, ks))
    mac = hmac.new(mac_key, aad + nonce + ct, hashlib.sha256).hexdigest()
    return {"nonce": nonce.hex(), "ct": ct.hex(), "mac": mac}


def _aead_decrypt(key64: bytes, blob: dict, aad: bytes) -> Optional[bytes]:
    if not isinstance(blob, dict):
        return None
    try:
        nonce = bytes.fromhex(blob["nonce"])
        ct = bytes.fromhex(blob["ct"])
        expected_mac = str(blob["mac"])
        enc_key, mac_key = key64[:32], key64[32:]
        actual_mac = hmac.new(mac_key, aad + nonce + ct, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(actual_mac, expected_mac):
            return None
        ks = _keystream(enc_key, nonce, len(ct))
        return bytes(a ^ b for a, b in zip(ct, ks))
    except Exception:
        return None


def _derive_kek(secret_str: str, salt: bytes, iterations: int = _VAULT_KDF_ITERATIONS) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        secret_str.encode("utf-8"),
        salt,
        int(iterations),
        dklen=64,
    )


def _generate_recovery_key() -> str:
    raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(16))
    return f"CLST-{raw[0:4]}-{raw[4:8]}-{raw[8:12]}-{raw[12:16]}"


def _normalize_recovery_key(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    if cleaned.startswith("CLST"):
        cleaned = cleaned[4:]
    if len(cleaned) != 16:
        return ""
    return f"CLST-{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}-{cleaned[12:16]}"


def _wrap_dek(dek64: bytes, secret_str: str, domain: bytes) -> dict:
    salt = secrets.token_bytes(16)
    kek = _derive_kek(secret_str, salt, _VAULT_KDF_ITERATIONS)
    wrapped = _aead_encrypt(kek, dek64, aad=domain + salt)
    return {
        "kdf": "pbkdf2-sha256",
        "iterations": _VAULT_KDF_ITERATIONS,
        "salt": salt.hex(),
        **wrapped,
    }


def _unwrap_dek(slot: dict, secret_str: str, domain: bytes) -> Optional[bytes]:
    if not isinstance(slot, dict):
        return None
    try:
        salt = bytes.fromhex(slot["salt"])
        iters = int(slot.get("iterations", _VAULT_KDF_ITERATIONS))
        kek = _derive_kek(secret_str, salt, iters)
        dek = _aead_decrypt(kek, slot, aad=domain + salt)
        if dek is None or len(dek) != 64:
            return None
        return dek
    except Exception:
        return None


def _encrypt_payload(dek64: bytes, payload: dict) -> dict:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return _aead_encrypt(dek64, raw, aad=_PAYLOAD_AAD)


def _decrypt_payload(dek64: bytes, payload_blob: dict) -> Optional[dict]:
    raw = _aead_decrypt(dek64, payload_blob, aad=_PAYLOAD_AAD)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if not isinstance(data.get("entries"), dict):
            data["entries"] = {}
        return data
    except Exception:
        return None


def _hash_auth_password(password: str, iterations: int) -> Tuple[str, str]:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return salt.hex(), digest.hex()


def generate_demo_password(length: int = 12) -> str:
    n = max(8, min(32, int(length)))
    upper = string.ascii_uppercase
    lower = string.ascii_lowercase
    digits = string.digits
    symbols = "!@#$%&*?"
    pool = upper + lower + digits + symbols
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(symbols),
    ]
    chars.extend(secrets.choice(pool) for _ in range(n - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


# ═══════════════════════════════════════════════════════════════
# ASYMMETRIC STAGING INBOX (RFC 7748 X25519 SEALED-BOX ECIES)
# ═══════════════════════════════════════════════════════════════

_X25519_P = (1 << 255) - 19
_X25519_A24 = 121665
_X25519_BASEPOINT = bytes([9] + [0] * 31)


def _x25519_cswap(swap: int, x_2: int, x_3: int) -> Tuple[int, int]:
    dummy = swap * (x_2 ^ x_3)
    return x_2 ^ dummy, x_3 ^ dummy


def _x25519(scalar_bytes: bytes, u_bytes: bytes) -> bytes:
    """RFC 7748 Section 5 X25519 scalar multiplication (stdlib murni)."""
    if len(scalar_bytes) != 32 or len(u_bytes) != 32:
        raise ValueError("X25519 scalar and u-coordinate must be 32 bytes")
    k_list = bytearray(scalar_bytes)
    k_list[0] &= 248
    k_list[31] &= 127
    k_list[31] |= 64
    k = int.from_bytes(k_list, "little")

    u_list = bytearray(u_bytes)
    u_list[31] &= 127
    u = int.from_bytes(u_list, "little") % _X25519_P

    p = _X25519_P
    x_1 = u
    x_2, z_2 = 1, 0
    x_3, z_3 = u, 1
    swap = 0

    for t in range(254, -1, -1):
        k_t = (k >> t) & 1
        swap ^= k_t
        x_2, x_3 = _x25519_cswap(swap, x_2, x_3)
        z_2, z_3 = _x25519_cswap(swap, z_2, z_3)
        swap = k_t

        a = (x_2 + z_2) % p
        aa = (a * a) % p
        b = (x_2 - z_2) % p
        bb = (b * b) % p
        e = (aa - bb) % p
        c = (x_3 + z_3) % p
        d = (x_3 - z_3) % p
        da = (d * a) % p
        cb = (c * b) % p
        x_3 = pow(da + cb, 2, p)
        z_3 = (x_1 * pow(da - cb, 2, p)) % p
        x_2 = (aa * bb) % p
        z_2 = (e * (aa + _X25519_A24 * e)) % p

    x_2, x_3 = _x25519_cswap(swap, x_2, x_3)
    z_2, z_3 = _x25519_cswap(swap, z_2, z_3)
    res = (x_2 * pow(z_2, p - 2, p)) % p
    return res.to_bytes(32, "little")


def _x25519_public_key(priv32: bytes) -> bytes:
    return _x25519(priv32, _X25519_BASEPOINT)


def _x25519_generate_keypair() -> Tuple[bytes, bytes]:
    priv = secrets.token_bytes(32)
    pub = _x25519_public_key(priv)
    return priv, pub


def _inbox_key_id(pub32: bytes) -> str:
    return hashlib.sha256(pub32).hexdigest()[:16]


def _derive_inbox_v2_key64(shared32: bytes, eph_pub32: bytes, recipient_pub32: bytes) -> Optional[bytes]:
    if not shared32 or len(shared32) != 32 or shared32 == (b"\x00" * 32):
        return None
    prk = hmac.new(b"ci-vault-inbox-v2-kdf", shared32 + eph_pub32 + recipient_pub32, hashlib.sha256).digest()
    enc_key = hmac.new(prk, b"enc\x01", hashlib.sha256).digest()
    mac_key = hmac.new(prk, b"mac\x02", hashlib.sha256).digest()
    return enc_key + mac_key


def _seal_inbox_record(recipient_pub32: bytes, record_obj: dict) -> dict:
    eph_priv, eph_pub = _x25519_generate_keypair()
    shared = _x25519(eph_priv, recipient_pub32)
    key64 = _derive_inbox_v2_key64(shared, eph_pub, recipient_pub32)
    if key64 is None:
        raise ValueError("Invalid X25519 public key")
    raw = json.dumps(record_obj, ensure_ascii=False).encode("utf-8")
    blob = _aead_encrypt(key64, raw, aad=_INBOX_V2_AAD + eph_pub + recipient_pub32)
    return {
        "key_id": _inbox_key_id(recipient_pub32),
        "epk": eph_pub.hex(),
        "blob": blob,
    }


def _open_inbox_record(priv32: bytes, pub32: bytes, sealed: dict) -> Optional[dict]:
    if not isinstance(sealed, dict):
        return None
    try:
        epk = bytes.fromhex(str(sealed.get("epk") or ""))
        if len(epk) != 32:
            return None
        shared = _x25519(priv32, epk)
        key64 = _derive_inbox_v2_key64(shared, epk, pub32)
        if key64 is None:
            return None
        pt = _aead_decrypt(key64, sealed.get("blob"), aad=_INBOX_V2_AAD + epk + pub32)
        if pt is None:
            return None
        parsed = json.loads(pt.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _extract_inbox_keypair(payload: dict) -> Optional[Tuple[bytes, bytes]]:
    if not isinstance(payload, dict):
        return None
    kp = payload.get("inbox_keypair")
    if not isinstance(kp, dict):
        return None
    try:
        priv = bytes.fromhex(str(kp.get("private_key") or ""))
        pub = bytes.fromhex(str(kp.get("public_key") or ""))
        if len(priv) != 32 or len(pub) != 32:
            return None
        if not hmac.compare_digest(_x25519_public_key(priv), pub):
            return None
        return priv, pub
    except Exception:
        return None


def _read_inbox_pubkey_file() -> Optional[bytes]:
    if not os.path.exists(VAULT_INBOX_PUBKEY_PATH):
        return None
    raw = _read_json_safe(VAULT_INBOX_PUBKEY_PATH, {})
    try:
        pub = bytes.fromhex(str(raw.get("public_key") or ""))
        return pub if len(pub) == 32 else None
    except Exception:
        return None


def _inbox_keypair_data(priv: bytes, pub: bytes, created_at: str) -> dict:
    return {
        "alg": _INBOX_ALG,
        "private_key": priv.hex(),
        "public_key": pub.hex(),
        "created_at": created_at,
    }


def _inbox_pubkey_data(pub32: bytes) -> dict:
    return {
        "version": 2,
        "alg": _INBOX_ALG,
        "key_id": _inbox_key_id(pub32),
        "public_key": pub32.hex(),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }


def _write_inbox_pubkey_file(pub32: bytes) -> None:
    _write_json_atomic(VAULT_INBOX_PUBKEY_PATH, _inbox_pubkey_data(pub32))


def _secure_delete_legacy_inbox_key() -> None:
    if not os.path.exists(VAULT_INBOX_KEY_PATH):
        return
    try:
        size = os.path.getsize(VAULT_INBOX_KEY_PATH)
        if size > 0:
            with open(VAULT_INBOX_KEY_PATH, "r+b") as f:
                f.write(b"\x00" * size)
                f.flush()
    except OSError:
        pass
    try:
        os.remove(VAULT_INBOX_KEY_PATH)
    except OSError:
        pass


def _ensure_inbox_keypair_unlocked(dek64: bytes, envelope: dict, payload: dict) -> Tuple[bytes, bytes]:
    """Pastikan pasangan kunci X25519 tersimpan terenkripsi di payload brankas & public key terbit di disk."""
    kp = _extract_inbox_keypair(payload)
    if kp is None:
        priv, pub = _x25519_generate_keypair()
        payload["inbox_keypair"] = _inbox_keypair_data(
            priv, pub, datetime.now().isoformat(timespec="seconds"),
        )
        _save_entries_unlocked(dek64, envelope, payload)
    else:
        priv, pub = kp
    disk_pub = _read_inbox_pubkey_file()
    if disk_pub is None or not hmac.compare_digest(disk_pub, pub):
        _write_inbox_pubkey_file(pub)
    return priv, pub


def _decrypt_legacy_v1_blob(blob: dict) -> Dict[str, dict]:
    if not isinstance(blob, dict) or not os.path.exists(VAULT_INBOX_KEY_PATH):
        return {}
    try:
        with open(VAULT_INBOX_KEY_PATH, "r", encoding="utf-8") as f:
            inbox_key = bytes.fromhex(f.read().strip())
        if len(inbox_key) != 64:
            return {}
        pt = _aead_decrypt(inbox_key, blob, aad=_INBOX_AAD)
        if pt is None:
            return {}
        parsed = json.loads(pt.decode("utf-8"))
        items = parsed.get("items", {}) if isinstance(parsed, dict) else {}
        return items if isinstance(items, dict) else {}
    except Exception:
        return {}


def stage_credential(portal: str, username: str, password: str) -> bool:
    """Simpan sementara kredensial terverifikasi dengan enkripsi asimetris X25519 (write-only, fail-safe)."""
    try:
        p = str(portal or "").strip().lower()
        uname = str(username or "").strip().lower()
        pw = str(password or "")
        if p not in ("app", "bank", "work") or not uname or not pw:
            return False

        with _vault_state_lock(), _inbox_lock:
            recipient_pub = _read_inbox_pubkey_file()
            if recipient_pub is None:
                # Jangan pernah membuat kunci simetris plaintext `.dev_vault_inbox.key` lagi.
                return False

            rec_obj = {
                "key": f"{p}:{uname}",
                "password": pw,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
            }
            sealed = _seal_inbox_record(recipient_pub, rec_obj)

            records: List[dict] = []
            legacy_v1_blob = None
            if os.path.exists(VAULT_INBOX_PATH):
                raw_env = _read_json_safe(VAULT_INBOX_PATH, {})
                ver = int(raw_env.get("version", 0) or 0) if isinstance(raw_env, dict) else 0
                if ver == 2 and isinstance(raw_env.get("records"), list):
                    records = [r for r in raw_env["records"] if isinstance(r, dict)]
                    if isinstance(raw_env.get("legacy_v1_blob"), dict):
                        legacy_v1_blob = raw_env["legacy_v1_blob"]
                elif ver == 1 and isinstance(raw_env.get("blob"), dict):
                    legacy_v1_blob = raw_env["blob"]

            records.append(sealed)
            records = records[-_INBOX_MAX_RECORDS:]
            out_env = {
                "version": 2,
                "alg": _INBOX_ALG,
                "records": records,
            }
            if legacy_v1_blob is not None:
                out_env["legacy_v1_blob"] = legacy_v1_blob
            _write_json_atomic(VAULT_INBOX_PATH, out_env)
        return True
    except Exception:
        return False


def _absorb_staged_credentials_unlocked(dek64: bytes, envelope: dict, payload: dict) -> int:
    with _inbox_lock:
        priv32, pub32 = _ensure_inbox_keypair_unlocked(dek64, envelope, payload)
        if not os.path.exists(VAULT_INBOX_PATH):
            _secure_delete_legacy_inbox_key()
            return 0

        raw_env = _read_json_safe(VAULT_INBOX_PATH, {})
        ver = int(raw_env.get("version", 0) or 0) if isinstance(raw_env, dict) else 0
        ordered_items: List[Tuple[str, str, str]] = []
        now_iso = datetime.now().isoformat(timespec="seconds")

        legacy_blob = raw_env.get("blob") if ver == 1 else raw_env.get("legacy_v1_blob")
        if isinstance(legacy_blob, dict):
            legacy_items = _decrypt_legacy_v1_blob(legacy_blob)
            for key, meta in legacy_items.items():
                if not isinstance(meta, dict):
                    continue
                pw = str(meta.get("password") or "")
                if pw:
                    ordered_items.append((str(key), pw, str(meta.get("captured_at") or now_iso)))

        if ver == 2 and isinstance(raw_env.get("records"), list):
            for sealed in raw_env["records"]:
                rec = _open_inbox_record(priv32, pub32, sealed)
                if not isinstance(rec, dict):
                    continue
                key = str(rec.get("key") or "").strip()
                pw = str(rec.get("password") or "")
                if key and pw:
                    ordered_items.append((key, pw, str(rec.get("captured_at") or now_iso)))

        entries = payload.setdefault("entries", {})
        absorbed = 0
        for key, pw, captured_at in ordered_items:
            existing = entries.get(key) if isinstance(entries.get(key), dict) else {}
            entries[key] = {
                "password": pw,
                "note": str(existing.get("note") or ""),
                "updated_at": captured_at,
            }
            absorbed += 1

        if absorbed > 0:
            _save_entries_unlocked(dek64, envelope, payload)
        try:
            os.remove(VAULT_INBOX_PATH)
        except OSError:
            pass
        _secure_delete_legacy_inbox_key()
        return absorbed


# ═══════════════════════════════════════════════════════════════
# MANAJEMEN SESI RAM & SIKLUS HIDUP BRANKAS
# ═══════════════════════════════════════════════════════════════

def vault_exists() -> bool:
    with _vault_state_lock():
        return os.path.exists(VAULT_PATH)


def _prune_sessions_unlocked() -> None:
    if not _vault_sessions:
        return
    generation = _restore_generation_unlocked()
    now_mono = time.monotonic()
    expired = [
        tok for tok, meta in _vault_sessions.items()
        if meta.get("generation") != generation
        or now_mono >= float(meta.get("last_activity", 0.0)) + AUTO_LOCK_SECONDS
    ]
    for tok in expired:
        _vault_sessions.pop(tok, None)


def _create_vault_session_unlocked(dek64: bytes) -> str:
    _prune_sessions_unlocked()
    token = secrets.token_urlsafe(32)
    _vault_sessions[token] = {
        "dek": bytes(dek64),
        "generation": _restore_generation_unlocked(),
        "last_activity": time.monotonic(),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    return token


def _require_dek_unlocked(vault_token: Optional[str]) -> Optional[bytes]:
    if not vault_token:
        return None
    _prune_sessions_unlocked()
    meta = _vault_sessions.get(vault_token)
    if not isinstance(meta, dict):
        return None
    meta["last_activity"] = time.monotonic()
    return meta["dek"]


def is_vault_unlocked(vault_token: Optional[str]) -> bool:
    with _vault_state_lock():
        return _require_dek_unlocked(vault_token) is not None


@contextmanager
def passive_vault_session_deadlines():
    """Hold the Vault lock while callers use live session hashes and idle deadlines."""
    with _vault_lock:
        _prune_sessions_unlocked()
        yield {
            hashlib.sha256(token.encode("utf-8")).digest(): meta["last_activity"] + AUTO_LOCK_SECONDS
            for token, meta in _vault_sessions.items()
        }


def get_session_remaining_seconds(vault_token: Optional[str]) -> int:
    with _vault_state_lock():
        _prune_sessions_unlocked()
        meta = _vault_sessions.get(vault_token or "")
        if not isinstance(meta, dict):
            return 0
        elapsed = time.monotonic() - float(meta.get("last_activity", 0.0))
        return max(0, int(AUTO_LOCK_SECONDS - elapsed))


def lock_vault(vault_token: Optional[str]) -> None:
    with _vault_state_lock():
        if vault_token and _vault_sessions.pop(vault_token, None) is not None:
            _append_audit_log_unlocked("VAULT_LOCK", "vault", "Master Vault", True)


def _load_vault_file_unlocked() -> Optional[dict]:
    if not os.path.exists(VAULT_PATH):
        return None
    try:
        with open(VAULT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "master_slot" not in data or "payload" not in data:
            return None
        return data
    except Exception:
        return None


def initialize_vault(
    master_password: str,
    confirm_password: str,
) -> Tuple[bool, str, Optional[str], Optional[str]]:
    if not master_password or len(master_password) < 8:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_INIT", "vault", "Master Vault", False)
        return False, "Master Password minimal 8 karakter.", None, None
    if master_password != confirm_password:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_INIT", "vault", "Master Vault", False)
        return False, "Konfirmasi Master Password tidak cocok.", None, None

    with _vault_state_lock():
        if vault_exists():
            _append_audit_log_unlocked("VAULT_INIT", "vault", "Master Vault", False)
            return False, "Brankas sudah diinisialisasi. Silakan buka menggunakan Master Password.", None, None

        dek = secrets.token_bytes(64)
        recovery_key = _generate_recovery_key()
        now_iso = datetime.now().isoformat(timespec="seconds")
        inbox_priv, inbox_pub = _x25519_generate_keypair()
        initial_payload = {
            "entries": {},
            "inbox_keypair": _inbox_keypair_data(inbox_priv, inbox_pub, now_iso),
        }
        envelope = {
            "version": 1,
            "created_at": now_iso,
            "updated_at": now_iso,
            "master_slot": _wrap_dek(dek, master_password, _MASTER_DOMAIN),
            "recovery_slot": _wrap_dek(dek, recovery_key, _RECOVERY_DOMAIN),
            "payload": _encrypt_payload(dek, initial_payload),
        }
        _write_json_atomic(VAULT_PATH, envelope)
        with _inbox_lock:
            _write_inbox_pubkey_file(inbox_pub)
        _absorb_staged_credentials_unlocked(dek, envelope, initial_payload)
        token = _create_vault_session_unlocked(dek)
        _append_audit_log_unlocked("VAULT_INIT", "vault", "Master Vault", True)

    return (
        True,
        "Brankas pribadi berhasil dibuat! Segera simpan **Recovery Key** di tempat aman.",
        token,
        recovery_key,
    )


def unlock_vault(master_password: str) -> Tuple[bool, str, Optional[str]]:
    if not master_password:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_UNLOCK", "vault", "Master Vault", False)
        return False, "Masukkan Master Password terlebih dahulu.", None

    with _vault_state_lock():
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            _append_audit_log_unlocked("VAULT_UNLOCK", "vault", "Master Vault", False)
            return False, "File brankas belum dibuat atau rusak.", None
        dek = _unwrap_dek(envelope.get("master_slot", {}), master_password, _MASTER_DOMAIN)
        if dek is None:
            _append_audit_log_unlocked("VAULT_UNLOCK", "vault", "Master Vault", False)
            return False, "Master Password salah.", None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            _append_audit_log_unlocked("VAULT_UNLOCK", "vault", "Master Vault", False)
            return False, "Integritas file brankas gagal diverifikasi.", None
        _absorb_staged_credentials_unlocked(dek, envelope, payload)
        token = _create_vault_session_unlocked(dek)
        _append_audit_log_unlocked("VAULT_UNLOCK", "vault", "Master Vault", True)

    return True, "Brankas berhasil dibuka.", token


def recover_vault_with_key(
    recovery_key: str,
    new_master_password: str,
    confirm_password: str,
    rotate_recovery_key: bool = True,
) -> Tuple[bool, str, Optional[str], Optional[str]]:
    norm_key = _normalize_recovery_key(recovery_key)
    if not norm_key:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
        return False, "Format Recovery Key tidak valid (contoh: CLST-XXXX-XXXX-XXXX-XXXX).", None, None
    if not new_master_password or len(new_master_password) < 8:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
        return False, "Master Password baru minimal 8 karakter.", None, None
    if new_master_password != confirm_password:
        with _vault_state_lock():
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
        return False, "Konfirmasi Master Password baru tidak cocok.", None

    with _vault_state_lock():
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
            return False, "File brankas tidak ditemukan.", None, None
        dek = _unwrap_dek(envelope.get("recovery_slot", {}), norm_key, _RECOVERY_DOMAIN)
        if dek is None:
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
            return False, "Recovery Key salah atau tidak cocok dengan brankas ini.", None, None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", False)
            return False, "Integritas data brankas gagal diverifikasi.", None, None

        envelope["master_slot"] = _wrap_dek(dek, new_master_password, _MASTER_DOMAIN)
        new_recovery_key = None
        if rotate_recovery_key:
            new_recovery_key = _generate_recovery_key()
            envelope["recovery_slot"] = _wrap_dek(dek, new_recovery_key, _RECOVERY_DOMAIN)
        envelope["payload"] = _encrypt_payload(dek, payload)
        envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _write_json_atomic(VAULT_PATH, envelope)
        _absorb_staged_credentials_unlocked(dek, envelope, payload)

        _vault_sessions.clear()
        token = _create_vault_session_unlocked(dek)
        _append_audit_log_unlocked("VAULT_RECOVER", "vault", "Master Vault", True)

    msg = "Master Password berhasil dipulihkan! Seluruh catatan kredensial tetap utuh."
    if new_recovery_key:
        msg += " Recovery Key telah dirotasi — simpan kode baru Anda."
    return True, msg, token, new_recovery_key


def change_master_password(
    vault_token: Optional[str],
    current_pw: str,
    new_pw: str,
    confirm_new_pw: str,
) -> Tuple[bool, str]:
    if not new_pw or len(new_pw) < 8:
        return False, "Master Password baru minimal 8 karakter."
    if new_pw != confirm_new_pw:
        return False, "Konfirmasi Master Password baru tidak cocok."

    with _vault_state_lock():
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED"
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas tidak ditemukan."
        dek = _unwrap_dek(envelope.get("master_slot", {}), current_pw or "", _MASTER_DOMAIN)
        if dek is None:
            _append_audit_log_unlocked("MASTER_PW_CHANGE", "vault", "Master Vault", False)
            return False, "Master Password saat ini salah."
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            _append_audit_log_unlocked("MASTER_PW_CHANGE", "vault", "Master Vault", False)
            return False, "Integritas data brankas gagal diverifikasi."

        envelope["master_slot"] = _wrap_dek(dek, new_pw, _MASTER_DOMAIN)
        envelope["payload"] = _encrypt_payload(dek, payload)
        envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _write_json_atomic(VAULT_PATH, envelope)
        _append_audit_log_unlocked("MASTER_PW_CHANGE", "vault", "Master Vault", True)

    return True, "Master Password berhasil diperbarui dan file brankas telah dienkripsi ulang."


def regenerate_recovery_key(
    vault_token: Optional[str],
    current_master_pw: str,
) -> Tuple[bool, str, Optional[str]]:
    with _vault_state_lock():
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED", None
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas tidak ditemukan.", None
        dek = _unwrap_dek(envelope.get("master_slot", {}), current_master_pw or "", _MASTER_DOMAIN)
        if dek is None:
            _append_audit_log_unlocked("RECOVERY_KEY_ROTATE", "vault", "Master Vault", False)
            return False, "Master Password salah.", None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            _append_audit_log_unlocked("RECOVERY_KEY_ROTATE", "vault", "Master Vault", False)
            return False, "Integritas data brankas gagal diverifikasi.", None

        new_key = _generate_recovery_key()
        envelope["recovery_slot"] = _wrap_dek(dek, new_key, _RECOVERY_DOMAIN)
        envelope["payload"] = _encrypt_payload(dek, payload)
        envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _write_json_atomic(VAULT_PATH, envelope)
        _append_audit_log_unlocked("RECOVERY_KEY_ROTATE", "vault", "Master Vault", True)

    return True, "Recovery Key baru berhasil dibuat. Recovery Key lama tidak lagi berlaku.", new_key


def _consume_reset_token_unlocked(token: str) -> bool:
    """Baca dan habiskan izin reset lokal, dengan _vault_lock sudah dipegang."""
    try:
        with open(VAULT_RESET_TOKEN_PATH, "rb") as authorization:
            age = time.time() - os.fstat(authorization.fileno()).st_mtime
            if not 0 <= age <= VAULT_RESET_TOKEN_TTL_SECONDS:
                return False
            expected = authorization.read(128).strip()
        if not secrets.compare_digest(token.encode("ascii"), expected):
            return False
        os.unlink(VAULT_RESET_TOKEN_PATH)
        return True
    except FileNotFoundError:
        return False


def emergency_reset_vault(confirm_phrase: str) -> Tuple[bool, str]:
    match = re.fullmatch(r"RESET BRANKAS\s+([0-9a-f]{32})", str(confirm_phrase or "").strip(), re.IGNORECASE | re.ASCII)
    with _vault_state_lock():
        try:
            if match is None or not _consume_reset_token_unlocked(match[1].lower()):
                _append_audit_log_unlocked("VAULT_RESET", "vault", "Master Vault", False)
                return False, "Konfirmasi reset memerlukan token lokal yang valid. Lihat petunjuk reset."
            with _inbox_lock:
                _commit_files_atomically({
                    VAULT_PATH: None,
                    VAULT_INBOX_PATH: None,
                    VAULT_INBOX_PUBKEY_PATH: None,
                })
                _secure_delete_legacy_inbox_key()
            _vault_sessions.clear()
        except Exception:
            _logger.exception("Reset darurat brankas gagal")
            _append_audit_log_unlocked("VAULT_RESET", "vault", "Master Vault", False)
            return False, "Reset brankas gagal. Periksa status brankas sebelum mencoba kembali."
        _append_audit_log_unlocked("VAULT_RESET", "vault", "Master Vault", True)

    return (
        True,
        "File brankas terenkripsi telah dihapus. Seluruh akun `/app` dan `/bank` tetap 100% aman. "
        "Silakan buat Master Password baru.",
    )


# ═══════════════════════════════════════════════════════════════
# DIREKTORI AKUN LIVE & CATATAN KREDENSIAL TERENKRIPSI
# ═══════════════════════════════════════════════════════════════

def _read_live_accounts() -> List[dict]:
    accounts: List[dict] = []

    app_data = _read_json_safe(APP_USERS_PATH, {"users": {}})
    app_users = app_data.get("users", {}) if isinstance(app_data.get("users"), dict) else {}
    app_items = []
    for uname, rec in app_users.items():
        if not isinstance(rec, dict):
            continue
        role = str(rec.get("role", "user")).lower()
        tier = str(rec.get("tier", "free")).upper()
        exp = rec.get("tier_expires_at")
        role_tier = "ADMIN" if role == "admin" else tier
        meta = "Permanen / Admin" if role == "admin" else (f"Aktif s/d {str(exp)[:10]}" if exp else "Permanen")
        app_items.append({
            "key": f"app:{uname}",
            "portal": "app",
            "portal_label": "AI Studio (/app)",
            "username": str(rec.get("username", uname)),
            "role_tier": role_tier,
            "meta": meta,
            "created_at": str(rec.get("created_at", "")),
            "_sort_group": 0 if role == "admin" else 1,
        })
    app_items.sort(key=lambda x: (x["_sort_group"], x["username"]))
    accounts.extend(app_items)

    bank_data = _read_json_safe(BANK_USERS_PATH, {"users": {}})
    bank_users = bank_data.get("users", {}) if isinstance(bank_data.get("users"), dict) else {}
    bank_items = []
    for uname, rec in bank_users.items():
        if not isinstance(rec, dict):
            continue
        role = str(rec.get("role", "customer")).lower()
        acc_num = str(rec.get("account_number", "-"))
        blocked = bool(rec.get("blocked", False))
        role_tier = "ADMIN BANK" if role == "bank_admin" else "NASABAH"
        meta = f"No. Rek: {acc_num}" + (" • DIBLOKIR" if blocked else "")
        bank_items.append({
            "key": f"bank:{uname}",
            "portal": "bank",
            "portal_label": "Celeste Bank (/bank)",
            "username": str(rec.get("username", uname)),
            "role_tier": role_tier,
            "meta": meta,
            "created_at": str(rec.get("created_at", "")),
            "_sort_group": 0 if role == "bank_admin" else 1,
        })
    bank_items.sort(key=lambda x: (x["_sort_group"], x["username"]))
    accounts.extend(bank_items)

    work_data = _read_json_safe(WORK_USERS_PATH, {"users": {}})
    work_users = work_data.get("users", {}) if isinstance(work_data.get("users"), dict) else {}
    work_items = []
    work_admin_names = set()
    for uname, rec in work_users.items():
        if not isinstance(rec, dict):
            continue
        norm_u = str(rec.get("username", uname)).strip().lower()
        work_admin_names.add(norm_u)
        work_items.append({
            "key": f"work:{uname}",
            "portal": "work",
            "portal_label": "Work Hub (/work)",
            "username": str(rec.get("username", uname)),
            "role_tier": "ADMIN WORK",
            "meta": "Admin Portal Kerja",
            "created_at": str(rec.get("created_at", "")),
            "auth_type": "password",
            "_sort_group": 0,
        })

    work_profiles_data = _read_json_safe(WORK_PROFILES_PATH, {"profiles": {}})
    work_profiles = work_profiles_data.get("profiles", {}) if isinstance(work_profiles_data.get("profiles"), dict) else {}
    for uname, prof in work_profiles.items():
        if not isinstance(prof, dict):
            continue
        norm_u = str(prof.get("bank_username") or uname).strip().lower()
        if not norm_u or norm_u in work_admin_names:
            continue
        acc_num = str(prof.get("account_number") or "-").strip() or "-"
        xp_val = int(prof.get("xp", 0) or 0)
        suspended = bool(prof.get("suspended", False))
        meta = f"No. Rek: {acc_num} • {xp_val:,} XP".replace(",", ".") + (" • DITANGGUHKAN" if suspended else "")
        work_items.append({
            "key": f"work:{norm_u}",
            "portal": "work",
            "portal_label": "Work Hub (/work)",
            "username": norm_u,
            "role_tier": "PEKERJA",
            "meta": meta,
            "created_at": str(prof.get("last_seen", "")),
            "auth_type": "card",
            "_sort_group": 1,
        })

    work_items.sort(key=lambda x: (x["_sort_group"], x["username"]))
    accounts.extend(work_items)

    return accounts


def _load_entries_unlocked(dek64: bytes) -> Tuple[Optional[dict], Optional[dict]]:
    envelope = _load_vault_file_unlocked()
    if envelope is None:
        return None, None
    payload = _decrypt_payload(dek64, envelope.get("payload", {}))
    if payload is None:
        return None, None
    return envelope, payload


def _save_entries_unlocked(dek64: bytes, envelope: dict, payload: dict) -> None:
    envelope["payload"] = _encrypt_payload(dek64, payload)
    envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _write_json_atomic(VAULT_PATH, envelope)


def _format_created_short(iso_str: str) -> str:
    if not iso_str:
        return "-"
    try:
        return datetime.fromisoformat(iso_str).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(iso_str)


def list_directory_accounts(
    vault_token: Optional[str],
    portal_filter: str = "all",
    keyword: str = "",
    reveal_passwords: bool = False,
) -> Tuple[bool, str, dict]:
    with _vault_state_lock():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", {}
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi.", {}
        absorbed_count = _absorb_staged_credentials_unlocked(dek, envelope, payload)
        entries = dict(payload.get("entries", {}))

    live = _read_live_accounts()
    seen_keys = {a["key"] for a in live}

    # Tambahkan entri arsip jika ada akun yang sudah dihapus dari file auth tapi masih tercatat di brankas
    for key in sorted(entries.keys()):
        if key in seen_keys:
            continue
        portal, _, uname = key.partition(":")
        live.append({
            "key": key,
            "portal": portal or "other",
            "portal_label": "Arsip Brankas",
            "username": uname or key,
            "role_tier": "ARSIP",
            "meta": "Akun tidak ada di file auth",
            "created_at": str(entries[key].get("updated_at", "")),
        })

    app_count = sum(1 for a in live if a["portal"] == "app")
    bank_count = sum(1 for a in live if a["portal"] == "bank")
    work_count = sum(1 for a in live if a["portal"] == "work")
    recorded_count = sum(1 for a in live if bool((entries.get(a["key"]) or {}).get("password")))
    unrecorded_count = sum(
        1 for a in live
        if a.get("auth_type", "password") != "card" and not bool((entries.get(a["key"]) or {}).get("password"))
    )

    pf = str(portal_filter or "all").lower()
    if pf not in ("all", "app", "bank", "work"):
        pf = "all"
    kw = (keyword or "").strip().lower()

    rows = []
    items = []
    for acc in live:
        if pf != "all" and acc["portal"] != pf:
            continue
        ent = entries.get(acc["key"]) or {}
        saved_pw = str(ent.get("password") or "")
        saved_note = str(ent.get("note") or "")
        auth_type = str(acc.get("auth_type") or "password")
        haystack = " ".join([
            acc["portal_label"],
            acc["username"],
            acc["role_tier"],
            acc["meta"],
            saved_note,
        ]).lower()
        if kw and kw not in haystack:
            continue

        if saved_pw:
            pw_disp = saved_pw if reveal_passwords else "••••••••"
        elif auth_type == "card":
            pw_disp = "Login via Kartu Bank"
        else:
            pw_disp = "— (belum dicatat)"

        created_short = _format_created_short(acc["created_at"])
        rows.append([
            acc["portal_label"],
            acc["username"],
            acc["role_tier"],
            acc["meta"],
            pw_disp,
            saved_note or "-",
            created_short,
        ])
        items.append({
            "key": acc["key"],
            "portal": acc["portal"],
            "portal_label": acc["portal_label"],
            "username": acc["username"],
            "role_tier": acc["role_tier"],
            "meta": acc["meta"],
            "auth_type": auth_type,
            "has_password": bool(saved_pw),
            "password": saved_pw if reveal_passwords else "",
            "note": saved_note,
            "created_at": created_short,
        })

    choices = [
        (f"[{acc['portal'].upper()}] {acc['username']} — {acc['role_tier']}", acc["key"])
        for acc in live
    ]

    return True, "", {
        "rows": rows,
        "items": items,
        "choices": choices,
        "app_count": app_count,
        "bank_count": bank_count,
        "work_count": work_count,
        "recorded_count": recorded_count,
        "unrecorded_count": unrecorded_count,
        "total_count": len(live),
        "absorbed_count": absorbed_count,
    }


def fetch_credential_password_for_action(
    vault_token: Optional[str],
    account_key: str,
    action: str,
) -> Tuple[bool, str, str]:
    """Ambil password secara on-demand dari payload terenkripsi dengan Audit Log wajib di sisi server."""
    act = str(action or "").strip().upper()
    if act not in ("REVEAL_PASSWORD", "COPY_PASSWORD"):
        return False, "Aksi akses password tidak diizinkan.", ""
    key = str(account_key or "").strip()
    if not key:
        return False, "Kunci akun tidak valid.", ""

    with _vault_state_lock():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", ""
        _, payload = _load_entries_unlocked(dek)
        if payload is None:
            return False, "Integritas brankas gagal diverifikasi.", ""
        ent = (payload.get("entries") or {}).get(key)
        pw = str(ent.get("password") or "") if isinstance(ent, dict) else ""
        mod_a, tgt_a = _split_account_key_for_audit(key)
        _append_audit_log_unlocked(act, mod_a, tgt_a, bool(pw))
        if not pw:
            return False, "Password akun belum tercatat di brankas.", ""
        return True, "", pw


def get_vault_entry(
    vault_token: Optional[str], account_key: str, *, require_known_account: bool = False,
) -> Tuple[bool, str, dict]:
    with _vault_state_lock():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", {}
        _, payload = _load_entries_unlocked(dek)
        if payload is None:
            return False, "Integritas brankas gagal diverifikasi.", {}
        ent = payload.get("entries", {}).get(account_key or "")
        if not isinstance(ent, dict):
            if require_known_account and not any(account["key"] == account_key for account in _read_live_accounts()):
                return False, "Pilihan akun sudah tidak tersedia. Silakan pilih kembali.", {}
            return True, "", {"password": "", "note": "", "updated_at": "", "recorded": False}
        return True, "", {
            "password": str(ent.get("password") or ""),
            "note": str(ent.get("note") or ""),
            "updated_at": str(ent.get("updated_at") or ""),
            "recorded": bool(ent.get("password") or ent.get("note")),
        }


def save_credential_note(
    vault_token: Optional[str],
    account_key: str,
    password: str,
    note: str = "",
    *,
    require_known_account: bool = False,
) -> Tuple[bool, str]:
    key = (account_key or "").strip()
    if not key:
        return False, "Pilih akun terlebih dahulu."

    with _vault_state_lock():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED"
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi."
        entries = payload.setdefault("entries", {})
        if require_known_account and key not in entries and not any(account["key"] == key for account in _read_live_accounts()):
            return False, "Pilihan akun sudah tidak tersedia. Silakan pilih kembali."
        entries[key] = {
            "password": str(password or ""),
            "note": str(note or "").strip()[:240],
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_entries_unlocked(dek, envelope, payload)
        mod_a, tgt_a = _split_account_key_for_audit(key)
        _append_audit_log_unlocked("PASSWORD_NOTE_SAVE", mod_a, tgt_a, True)

    return True, f"Catatan kredensial untuk `{key}` berhasil disimpan terenkripsi di brankas."


def delete_credential_note(vault_token: Optional[str], account_key: str) -> Tuple[bool, str]:
    key = (account_key or "").strip()
    if not key:
        return False, "Pilih akun terlebih dahulu."

    with _vault_state_lock():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED"
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi."
        removed = payload.get("entries", {}).pop(key, None)
        mod_a, tgt_a = _split_account_key_for_audit(key)
        if removed is None:
            _append_audit_log_unlocked("PASSWORD_NOTE_DELETE", mod_a, tgt_a, False)
            return False, f"Belum ada catatan brankas untuk `{key}`."
        _save_entries_unlocked(dek, envelope, payload)
        _append_audit_log_unlocked("PASSWORD_NOTE_DELETE", mod_a, tgt_a, True)

    return True, f"Catatan kredensial untuk `{key}` telah dihapus dari brankas (akun asli tetap aman)."


# ═══════════════════════════════════════════════════════════════
# RESET PASSWORD AKUN /app ATAU /bank + CABUT SESI LAMA
# ═══════════════════════════════════════════════════════════════

def _drop_account_sessions(raw: dict, username: str) -> Tuple[set, bool]:
    """Remove this account's tokens and browser references from a loaded snapshot."""
    uname = username.strip().lower()
    sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
    tokens_to_drop = {
        tok for tok, meta in sessions.items()
        if isinstance(meta, dict) and str(meta.get("username", "")).strip().lower() == uname
    }
    for tok in tokens_to_drop:
        sessions.pop(tok, None)

    changed = bool(tokens_to_drop)
    vaults = raw.get("vaults") if isinstance(raw.get("vaults"), dict) else {}
    for vid, vault in list(vaults.items()):
        if not isinstance(vault, dict):
            continue
        accounts = vault.get("accounts")
        affected = False
        if isinstance(accounts, dict):
            for acc_u, acc_tok in list(accounts.items()):
                if acc_u == uname or (isinstance(acc_tok, str) and acc_tok in tokens_to_drop):
                    accounts.pop(acc_u, None)
                    affected = True

        # Format vault /app (last_active_app / last_active_bank)
        remaining = list(accounts.keys()) if isinstance(accounts, dict) else []
        for k in ("last_active_app", "last_active_bank"):
            if vault.get(k) == uname:
                vault[k] = remaining[0] if remaining else ""
                affected = True

        # Format vault /bank (last_active dict)
        last_active = vault.get("last_active")
        if isinstance(last_active, dict):
            for p_key, p_val in list(last_active.items()):
                if p_val == uname:
                    affected = True
                    if remaining:
                        last_active[p_key] = remaining[0]
                    else:
                        last_active.pop(p_key, None)

        if affected:
            changed = True
            if not accounts:
                vaults.pop(vid, None)

    return tokens_to_drop, changed


def _revoke_sessions_in_file_with_tokens(path: str, username: str) -> Tuple[int, set]:
    raw = _read_json_safe(path, {})
    tokens_to_drop, changed = _drop_account_sessions(raw, username)
    if changed:
        _write_json_atomic(path, raw)
    return len(tokens_to_drop), tokens_to_drop


def _revoke_sessions_in_file(path: str, username: str) -> int:
    count, _ = _revoke_sessions_in_file_with_tokens(path, username)
    return count


def reset_account_password_and_save(
    vault_token: Optional[str],
    account_key: str,
    new_password: str,
    confirm_password: str,
    note: Optional[str] = None,
) -> Tuple[bool, str]:
    key = (account_key or "").strip()
    if ":" not in key:
        return False, "Pilih akun yang valid terlebih dahulu."
    if not new_password or len(new_password) < 6:
        return False, "Password akun baru minimal 6 karakter."
    if new_password != confirm_password:
        return False, "Konfirmasi password baru tidak cocok."

    portal, _, username = key.partition(":")
    portal = portal.lower()
    uname = username.strip().lower()
    revoked_app_tokens: set = set()

    with _vault_state_lock(lock_bank=(portal == "bank"), lock_work=(portal == "work"), lock_app=(portal == "app")):
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED"
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi."

        if portal == "app":
            users_path = APP_USERS_PATH
            sessions_path = APP_SESSIONS_PATH
            iterations = _APP_PBKDF2_ITERATIONS
        elif portal == "bank":
            users_path = BANK_USERS_PATH
            sessions_path = BANK_SESSIONS_PATH
            iterations = _BANK_PBKDF2_ITERATIONS
        elif portal == "work":
            users_path = WORK_USERS_PATH
            sessions_path = WORK_SESSIONS_PATH
            iterations = _WORK_PBKDF2_ITERATIONS
        else:
            return False, "Portal akun tidak didukung untuk reset password."

        users_data = _read_json_safe(users_path, {"users": {}})
        users_map = users_data.get("users")
        if not isinstance(users_map, dict) or uname not in users_map:
            if portal == "work":
                wp_data = _read_json_safe(WORK_PROFILES_PATH, {"profiles": {}})
                wp_map = wp_data.get("profiles") if isinstance(wp_data.get("profiles"), dict) else {}
                is_worker = any(
                    isinstance(prof, dict)
                    and str(prof.get("bank_username") or pk).strip().lower() == uname
                    for pk, prof in wp_map.items()
                )
                if is_worker:
                    _append_audit_log_unlocked("PASSWORD_RESET", "work", uname, False)
                    return (
                        False,
                        f"Akun pekerja `/work` (`{uname}`) login menggunakan kartu debit virtual Celeste Bank "
                        "dan tidak memiliki password terpisah. Kelola password pada akun `/bank` terkait.",
                    )
            _append_audit_log_unlocked("PASSWORD_RESET", portal, uname, False)
            return False, f"Akun `{key}` tidak ditemukan pada file autentikasi."

        salt_hex, hash_hex = _hash_auth_password(new_password, iterations)
        users_map[uname]["password_salt"] = salt_hex
        users_map[uname]["password_hash"] = hash_hex
        _write_json_atomic(users_path, users_data)

        revoked, dropped_tokens = _revoke_sessions_in_file_with_tokens(sessions_path, uname)
        if portal == "app":
            revoked_app_tokens = dropped_tokens

        prev_entry = payload.get("entries", {}).get(key) or {}
        final_note = str(prev_entry.get("note") or "") if note is None else str(note).strip()[:240]
        payload.setdefault("entries", {})[key] = {
            "password": new_password,
            "note": final_note,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_entries_unlocked(dek, envelope, payload)
        _append_audit_log_unlocked("PASSWORD_RESET", portal, uname, True)

    if revoked_app_tokens:
        _sync_app_auth_memory_revoke(revoked_app_tokens)

    return (
        True,
        f"Password akun `{key}` berhasil direset & disimpan ke brankas! "
        f"Sesi lama langsung dicabut: **{revoked}**.",
    )


# ═══════════════════════════════════════════════════════════════
# ACTIVE SESSIONS MONITOR (/app, /bank, /work, /vault)
# ═══════════════════════════════════════════════════════════════

def _session_opaque_id(portal: str, token: str) -> str:
    digest = hashlib.sha256(str(token).encode("utf-8")).hexdigest()[:16]
    return f"{portal}:{digest}"


def _parse_iso_dt_safe(raw: Optional[str]) -> Optional[datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _is_token_in_vault_map(vaults_map: dict, token: str) -> bool:
    if not isinstance(vaults_map, dict):
        return False
    for v in vaults_map.values():
        if not isinstance(v, dict):
            continue
        accs = v.get("accounts")
        if isinstance(accs, dict) and token in accs.values():
            return True
    return False


def _derive_device_label(portal: str, meta: dict, in_multi_vault: bool = False) -> str:
    for key in ("device", "user_agent"):
        raw = str(meta.get(key) or "").strip()
        if raw:
            return raw[:48]
    if portal == "app":
        return "Browser Web • /app (Multi-Akun)" if in_multi_vault else "Browser Web • /app"
    if portal == "bank":
        return "Browser Web • /bank (Multi-Akun)" if in_multi_vault else "Browser Web • /bank"
    if portal == "work":
        if meta.get("role") == "worker":
            last4 = str(meta.get("card_last4") or "----")
            return f"Kartu •••• {last4} • /work"
        return "Browser Web • Admin /work"
    return "Localhost 127.0.0.1 • RAM"


def _remove_tokens_from_session_file(path: str, tokens: set) -> int:
    if not tokens or not os.path.exists(path):
        return 0
    raw = _read_json_safe(path, {})
    if not isinstance(raw, dict):
        return 0
    sessions = raw.get("sessions")
    if not isinstance(sessions, dict):
        return 0
    removed = 0
    for tok in list(tokens):
        if sessions.pop(tok, None) is not None:
            removed += 1
    vaults = raw.get("vaults")
    vaults_changed = False
    if isinstance(vaults, dict):
        for vid, v in list(vaults.items()):
            if not isinstance(v, dict):
                vaults.pop(vid, None)
                vaults_changed = True
                continue
            accs = v.get("accounts")
            if not isinstance(accs, dict):
                vaults.pop(vid, None)
                vaults_changed = True
                continue
            for uname, atok in list(accs.items()):
                if atok in tokens or atok not in sessions:
                    accs.pop(uname, None)
                    vaults_changed = True
            for k in ("last_active_app", "last_active_bank"):
                if v.get(k) and v.get(k) not in accs:
                    v[k] = ""
                    vaults_changed = True
            la = v.get("last_active")
            if isinstance(la, dict):
                for lk, lv in list(la.items()):
                    if lv and lv not in accs:
                        la[lk] = ""
                        vaults_changed = True
            if not accs:
                vaults.pop(vid, None)
                vaults_changed = True
    if removed > 0 or vaults_changed:
        _write_json_atomic(path, raw)
    return removed


def _sync_app_auth_memory_revoke(tokens: set) -> None:
    """Jika modul `auth` aktif pada proses yang sama & path cocok, bersihkan cache RAM `_sessions`."""
    auth_mod = sys.modules.get("auth")
    if auth_mod is None:
        return
    try:
        auth_path = getattr(auth_mod, "SESSIONS_PATH", "")
        if not auth_path or os.path.abspath(auth_path) != os.path.abspath(APP_SESSIONS_PATH):
            return
        logout_fn = getattr(auth_mod, "logout_user", None)
        if not callable(logout_fn):
            return
        for tok in tokens:
            logout_fn(tok)
    except Exception:
        pass


def _collect_portal_sessions(portal: str, now_dt: datetime) -> List[dict]:
    items: List[dict] = []
    if portal == "app":
        raw = _read_json_safe(APP_SESSIONS_PATH, {})
        sessions = raw.get("sessions", {}) if isinstance(raw, dict) else {}
        vaults = raw.get("vaults", {}) if isinstance(raw, dict) else {}
        users = (_read_json_safe(APP_USERS_PATH, {}) or {}).get("users", {})
        for tok, meta in (sessions.items() if isinstance(sessions, dict) else []):
            if not isinstance(tok, str) or not isinstance(meta, dict):
                continue
            uname = str(meta.get("username") or "").strip().lower()
            if not uname:
                continue
            exp_dt = _parse_iso_dt_safe(meta.get("expires_at"))
            if exp_dt is not None and now_dt >= exp_dt:
                continue
            urec = users.get(uname) if isinstance(users, dict) else None
            if isinstance(urec, dict):
                role_lbl = "ADMIN" if urec.get("role") == "admin" else str(urec.get("tier") or "free").upper()
            else:
                role_lbl = "USER"
            created = str(meta.get("created_at") or "")
            last_act = str(meta.get("last_seen") or created)
            items.append({
                "session_id": _session_opaque_id("app", tok),
                "portal": "app",
                "portal_label": "AI Studio (/app)",
                "username": uname,
                "role_label": role_lbl,
                "device_label": _derive_device_label("app", meta, _is_token_in_vault_map(vaults, tok)),
                "created_at": created,
                "last_activity": last_act,
                "is_current": False,
            })
    elif portal == "bank":
        raw = _read_json_safe(BANK_SESSIONS_PATH, {})
        sessions = raw.get("sessions", {}) if isinstance(raw, dict) else {}
        vaults = raw.get("vaults", {}) if isinstance(raw, dict) else {}
        users = (_read_json_safe(BANK_USERS_PATH, {}) or {}).get("users", {})
        for tok, meta in (sessions.items() if isinstance(sessions, dict) else []):
            if not isinstance(tok, str) or not isinstance(meta, dict):
                continue
            deadline = session_deadline(meta)
            if deadline is None or now_dt >= deadline:
                continue
            uname = str(meta.get("username") or "").strip().lower()
            if not uname:
                continue
            urec = users.get(uname) if isinstance(users, dict) else None
            role_lbl = "ADMIN BANK" if isinstance(urec, dict) and urec.get("role") == "bank_admin" else "NASABAH"
            created = str(meta.get("created_at") or "")
            last_act = str(meta.get("last_seen") or created)
            items.append({
                "session_id": _session_opaque_id("bank", tok),
                "portal": "bank",
                "portal_label": "Celeste Bank (/bank)",
                "username": uname,
                "role_label": role_lbl,
                "device_label": _derive_device_label("bank", meta, _is_token_in_vault_map(vaults, tok)),
                "created_at": created,
                "last_activity": last_act,
                "is_current": False,
            })
    elif portal == "work":
        raw = _read_json_safe(WORK_SESSIONS_PATH, {})
        sessions = raw.get("sessions", {}) if isinstance(raw, dict) else {}
        for tok, meta in (sessions.items() if isinstance(sessions, dict) else []):
            if not isinstance(tok, str) or not isinstance(meta, dict):
                continue
            deadline = session_deadline(meta)
            if deadline is None or now_dt >= deadline:
                continue
            role = str(meta.get("role") or "")
            if role == "worker":
                uname = str(meta.get("bank_username") or "").strip().lower()
                role_lbl = "PEKERJA"
            else:
                uname = str(meta.get("username") or "").strip().lower()
                role_lbl = "ADMIN WORK"
            if not uname:
                continue
            created = str(meta.get("created_at") or "")
            last_act = str(meta.get("last_seen") or created)
            items.append({
                "session_id": _session_opaque_id("work", tok),
                "portal": "work",
                "portal_label": "Work Hub (/work)",
                "username": uname,
                "role_label": role_lbl,
                "device_label": _derive_device_label("work", meta, False),
                "created_at": created,
                "last_activity": last_act,
                "is_current": False,
            })
    return items


def list_active_sessions(vault_token: Optional[str], portal_filter: str = "all") -> Tuple[bool, str, dict]:
    """Kembalikan ringkasan & daftar sesi aktif lintas /app, /bank, /work, dan /vault (tanpa token mentah)."""
    with _vault_state_lock():
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED", {}
        now_dt = datetime.now()
        now_mono = time.monotonic()

        app_items = _collect_portal_sessions("app", now_dt)
        bank_items = _collect_portal_sessions("bank", now_dt)
        work_items = _collect_portal_sessions("work", now_dt)

        vault_items: List[dict] = []
        for tok, meta in _vault_sessions.items():
            elapsed = max(0.0, now_mono - float(meta.get("last_activity", now_mono)))
            last_dt = now_dt - timedelta(seconds=elapsed)
            vault_items.append({
                "session_id": _session_opaque_id("vault", tok),
                "portal": "vault",
                "portal_label": "Celeste Vault (/vault)",
                "username": "Master Vault",
                "role_label": "VAULT",
                "device_label": _derive_device_label("vault", meta, False),
                "created_at": str(meta.get("created_at") or ""),
                "last_activity": last_dt.isoformat(timespec="seconds"),
                "is_current": (tok == vault_token),
            })

    pf = str(portal_filter or "all").strip().lower()
    if pf == "app":
        filtered = list(app_items)
    elif pf == "bank":
        filtered = list(bank_items)
    elif pf == "work":
        filtered = list(work_items)
    else:
        filtered = app_items + bank_items + work_items + vault_items

    filtered.sort(key=lambda it: (0 if it["is_current"] else 1, -(_parse_iso_dt_safe(it["last_activity"]).timestamp() if _parse_iso_dt_safe(it["last_activity"]) else 0.0)))
    other_cnt = sum(1 for it in filtered if not it["is_current"])
    return True, "", {
        "app_count": len(app_items),
        "bank_count": len(bank_items),
        "work_count": len(work_items),
        "vault_count": len(vault_items),
        "total_count": len(app_items) + len(bank_items) + len(work_items) + len(vault_items),
        "other_in_filter_count": other_cnt,
        "items": filtered,
    }


def _portal_sessions_path(portal: str) -> str:
    if portal == "app":
        return APP_SESSIONS_PATH
    if portal == "bank":
        return BANK_SESSIONS_PATH
    if portal == "work":
        return WORK_SESSIONS_PATH
    return ""


def revoke_active_session(vault_token: Optional[str], session_id: str) -> Tuple[bool, str]:
    """Putus paksa 1 sesi spesifik berdasarkan ID opaque `portal:<hash>`."""
    sid = str(session_id or "").strip()
    if ":" not in sid:
        return False, "ID sesi tidak valid."
    portal, _h = sid.split(":", 1)
    portal = portal.strip().lower()

    matched_app_tokens: set = set()
    with _vault_state_lock(lock_bank=(portal == "bank"), lock_work=(portal == "work"), lock_app=(portal == "app")):
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED"

        if portal == "vault":
            target_tok = next(
                (t for t in _vault_sessions if _session_opaque_id("vault", t) == sid),
                None,
            )
            if not target_tok:
                _append_audit_log_unlocked("FORCE_LOGOUT", "vault", sid, False)
                return False, "Sesi Vault sudah berakhir atau tidak ditemukan."
            if target_tok == vault_token:
                _append_audit_log_unlocked("FORCE_LOGOUT", "vault", "Master Vault (Sesi Saat Ini)", False)
                return False, "Sesi Vault saat ini tidak dapat diputus lewat Logout Paksa. Gunakan tombol **Kunci Brankas**."
            _vault_sessions.pop(target_tok, None)
            _append_audit_log_unlocked("FORCE_LOGOUT", "vault", "Master Vault (Sesi Lain)", True)
            return True, "Sesi Vault lain berhasil diputus."

        path = _portal_sessions_path(portal)
        if not path:
            _append_audit_log_unlocked("FORCE_LOGOUT", "vault", sid, False)
            return False, "Modul sesi tidak dikenali."
        raw = _read_json_safe(path, {})
        sessions = raw.get("sessions", {}) if isinstance(raw, dict) else {}
        matched = {
            tok for tok in (sessions.keys() if isinstance(sessions, dict) else [])
            if isinstance(tok, str) and _session_opaque_id(portal, tok) == sid
        }
        if not matched:
            _append_audit_log_unlocked("FORCE_LOGOUT", portal, sid, False)
            return False, "Sesi sudah berakhir atau tidak ditemukan."
        sample_meta = sessions.get(next(iter(matched))) or {}
        uname = str(sample_meta.get("bank_username") if sample_meta.get("role") == "worker" else sample_meta.get("username") or "pengguna")
        _remove_tokens_from_session_file(path, matched)
        _append_audit_log_unlocked("FORCE_LOGOUT", portal, uname, True)
        if portal == "app":
            matched_app_tokens = matched

    if matched_app_tokens:
        _sync_app_auth_memory_revoke(matched_app_tokens)

    return True, f"Sesi **{uname}** pada `/{portal}` berhasil diputus paksa."


def revoke_other_sessions(vault_token: Optional[str], portal_filter: str = "all") -> Tuple[bool, str, int]:
    """Putus seluruh sesi lain sesuai filter modul (`all`/`app`/`bank`/`work`). Sesi Vault saat ini tetap terbuka."""
    pf = str(portal_filter or "all").strip().lower()
    if pf not in ("all", "app", "bank", "work"):
        pf = "all"
    targets = ("app", "bank", "work", "vault") if pf == "all" else (pf,)

    revoked_total = 0
    app_tokens_to_sync: set = set()
    with _vault_state_lock(lock_bank=(pf in ("all", "bank")), lock_work=(pf in ("all", "work")),
                           lock_app=("app" in targets)):
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED", 0

        for p in targets:
            if p == "vault":
                others = [t for t in list(_vault_sessions.keys()) if t != vault_token]
                for t in others:
                    _vault_sessions.pop(t, None)
                    revoked_total += 1
                continue
            path = _portal_sessions_path(p)
            raw = _read_json_safe(path, {})
            sessions = raw.get("sessions", {}) if isinstance(raw, dict) else {}
            toks = {tok for tok in (sessions.keys() if isinstance(sessions, dict) else []) if isinstance(tok, str)}
            if toks:
                revoked_total += _remove_tokens_from_session_file(path, toks)
                if p == "app":
                    app_tokens_to_sync = toks

    if app_tokens_to_sync:
        _sync_app_auth_memory_revoke(app_tokens_to_sync)

    with _vault_state_lock():
        if revoked_total > 0:
            _append_audit_log_unlocked("FORCE_LOGOUT_ALL", pf, f"{revoked_total} sesi lain", True)

    scope_lbl = "seluruh modul" if pf == "all" else f"`/{pf}`"
    if revoked_total == 0:
        return True, f"Tidak ada sesi lain yang aktif pada {scope_lbl}.", 0
    return True, f"**{revoked_total}** sesi lain pada {scope_lbl} berhasil diputus. Sesi Vault saat ini tetap aman.", revoked_total


# ═══════════════════════════════════════════════════════════════
# AUDIT LOG AKSES SENSITIF (APPEND-ONLY PUBLIC API)
# ═══════════════════════════════════════════════════════════════

ControlAuditEvent = Literal["approve", "issue", "reject", "cancel", "revoke", "lock", "bridge_lost",
                            "execute_start", "execute", "app_elevation_request", "app_elevation_approve",
                            "app_elevation_end", "billing_elevation_request", "billing_elevation_approve",
                            "billing_elevation_end", "app_override_elevation_request",
                            "app_override_elevation_approve", "app_override_elevation_end",
                            "bank_session_elevation_request", "bank_session_elevation_approve",
                            "bank_session_elevation_end", "bank_payment_elevation_request",
                            "bank_payment_elevation_approve", "bank_payment_elevation_end",
                            "bank_balance_elevation_request", "bank_balance_elevation_approve",
                            "bank_balance_elevation_end", "work_session_elevation_request",
                            "work_session_elevation_approve", "work_session_elevation_end",
                            "work_shop_elevation_request", "work_shop_elevation_approve", "work_shop_elevation_end",
                            "work_coin_elevation_request", "work_coin_elevation_approve", "work_coin_elevation_end"]
ControlActionCapability = Literal["bank.account.block", "bank.account.unblock",
                                  "bank.session.revoke", "bank.payment.reconcile", "bank.balance.adjust",
                                  "work.worker.suspend", "work.worker.restore",
                                  "work.session.revoke", "work.admin.session.revoke", "work.shop.recover",
                                  "work.coin.adjust", "work.economy.policy",
                                  "system.freeze.enable", "system.freeze.disable",
                                  "app.freeze.enable", "app.freeze.disable",
                                  "bank.freeze.enable", "bank.freeze.disable",
                                  "work.freeze.enable", "work.freeze.disable",
                                  "app.account.suspend", "app.account.restore", "app.session.revoke",
                                  "app.billing.reconcile", "app.credit.override", "app.subscription.override"]
_CONTROL_APP_OVERRIDE_CAPABILITIES = ("app.credit.override", "app.subscription.override")
_CONTROL_ACTION_CAPABILITIES = frozenset(("bank.account.block", "bank.account.unblock",
                                          "bank.session.revoke", "bank.payment.reconcile", "bank.balance.adjust",
                                          "work.worker.suspend", "work.worker.restore",
                                          "work.session.revoke", "work.admin.session.revoke", "work.shop.recover",
                                          "work.coin.adjust", "work.economy.policy",
                                          "system.freeze.enable", "system.freeze.disable",
                                          "app.freeze.enable", "app.freeze.disable",
                                          "bank.freeze.enable", "bank.freeze.disable",
                                          "work.freeze.enable", "work.freeze.disable",
                                          "app.account.suspend", "app.account.restore", "app.session.revoke",
                                          "app.billing.reconcile", *_CONTROL_APP_OVERRIDE_CAPABILITIES))
_CONTROL_AUDIT_OUTCOMES = {
    "approve": ("approved",), "issue": ("issued",), "reject": ("rejected",), "cancel": ("cancelled",),
    "revoke": ("revoked",), "lock": ("locked",), "bridge_lost": ("disconnected",),
    "execute_start": ("started",), "execute": ("succeeded", "rejected", "failed"),
    "app_elevation_request": ("requested",), "app_elevation_approve": ("approved",),
    "app_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "billing_elevation_request": ("requested",), "billing_elevation_approve": ("approved",),
    "billing_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "app_override_elevation_request": ("requested",), "app_override_elevation_approve": ("approved",),
    "app_override_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "bank_session_elevation_request": ("requested",), "bank_session_elevation_approve": ("approved",),
    "bank_session_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "bank_payment_elevation_request": ("requested",), "bank_payment_elevation_approve": ("approved",),
    "bank_payment_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "bank_balance_elevation_request": ("requested",), "bank_balance_elevation_approve": ("approved",),
    "bank_balance_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "work_session_elevation_request": ("requested",), "work_session_elevation_approve": ("approved",),
    "work_session_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "work_shop_elevation_request": ("requested",), "work_shop_elevation_approve": ("approved",),
    "work_shop_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
    "work_coin_elevation_request": ("requested",), "work_coin_elevation_approve": ("approved",),
    "work_coin_elevation_end": ("rejected", "revoked", "expired", "locked", "disconnected"),
}


def record_control_plane_audit(
    event_type: ControlAuditEvent,
    outcome: Literal["approved", "issued", "rejected", "cancelled", "revoked", "locked", "disconnected",
                     "started", "succeeded", "failed", "requested", "expired"],
    capability: Literal["control.status.read", "app.access.elevation"] | ControlActionCapability,
    correlation_id: UUID,
) -> None:
    """Append only fixed events, outcomes, capabilities and a server-generated UUID."""
    if (type(event_type) is not str or type(outcome) is not str or type(capability) is not str
            or outcome not in _CONTROL_AUDIT_OUTCOMES.get(event_type, ())
            or type(correlation_id) is not UUID or correlation_id.version != 4):
        raise ValueError("Invalid Control Plane audit event")
    execution = event_type in ("execute_start", "execute")
    if execution:
        capabilities = _CONTROL_ACTION_CAPABILITIES
    elif event_type.startswith("app_elevation_"):
        capabilities = ("app.access.elevation",)
    elif event_type.startswith("billing_elevation_"):
        capabilities = ("app.billing.reconcile",)
    elif event_type.startswith("app_override_elevation_"):
        capabilities = _CONTROL_APP_OVERRIDE_CAPABILITIES
    elif event_type.startswith("bank_session_elevation_"):
        capabilities = ("bank.session.revoke",)
    elif event_type.startswith("bank_payment_elevation_"):
        capabilities = ("bank.payment.reconcile",)
    elif event_type.startswith("bank_balance_elevation_"):
        capabilities = ("bank.balance.adjust",)
    elif event_type.startswith("work_session_elevation_"):
        capabilities = ("work.session.revoke",)
    elif event_type.startswith("work_shop_elevation_"):
        capabilities = ("work.shop.recover",)
    elif event_type.startswith("work_coin_elevation_"):
        capabilities = ("work.coin.adjust",)
    else:
        capabilities = ("control.status.read",)
    if capability not in capabilities:
        raise ValueError("Invalid Control Plane audit capability")
    _append_audit_log_unlocked(
        f"CONTROL_{event_type.upper()}", "vault", "Control Plane", event_type != "execute" or outcome == "succeeded",
        details={"outcome": outcome, "capability": capability, "correlation_id": correlation_id.hex},
        required=execution or event_type in ("approve", "issue", "app_elevation_request", "app_elevation_approve",
                                             "billing_elevation_request", "billing_elevation_approve",
                                             "app_override_elevation_request", "app_override_elevation_approve",
                                             "bank_session_elevation_request", "bank_session_elevation_approve",
                                             "bank_payment_elevation_request", "bank_payment_elevation_approve",
                                             "bank_balance_elevation_request", "bank_balance_elevation_approve",
                                             "work_session_elevation_request", "work_session_elevation_approve",
                                             "work_shop_elevation_request", "work_shop_elevation_approve",
                                             "work_coin_elevation_request", "work_coin_elevation_approve"),
    )


def record_vault_audit_event(
    vault_token: Optional[str],
    action: str,
    module: str,
    target: str,
    success: bool = True,
) -> Tuple[bool, str]:
    """Catat event akses sensitif sisi klien (allowlisted: reveal/copy password) secara append-only."""
    act = str(action or "").strip().upper()
    if act not in _CLIENT_AUDIT_ACTIONS:
        return False, "Aksi audit tidak diizinkan."
    with _vault_state_lock():
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED"
        _append_audit_log_unlocked(act, module, target, bool(success))
    return True, ""


def list_vault_audit_logs(
    vault_token: Optional[str],
    module_filter: str = "all",
    category_filter: str = "all",
    limit: int = 300,
    *,
    page: int = 1,
) -> Tuple[bool, str, dict]:
    """Baca riwayat Audit Log append-only (read-only, terbaru di atas) dengan filter modul & jenis aktivitas."""
    with _vault_state_lock():
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED", {}
        path = _get_audit_log_path()
        entries: List[dict] = []
        with _audit_file_lock:
            has_archives = bool(_audit_archives(Path(path)))
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                            if isinstance(obj, dict) and obj.get("action"):
                                if obj["action"] == "ACCOUNT_PERMANENT_DELETE":
                                    target, marker, _ = str(obj.get("target", "")).partition(" (rollback: ")
                                    if marker:
                                        obj["target"] = target
                                    details = obj.get("details")
                                    if isinstance(details, dict):
                                        details.pop("error", None)
                                entries.append(obj)
                        except Exception:
                            continue
            except Exception:
                entries = []

    entries.reverse()
    total_count = len(entries)
    mf = str(module_filter or "all").strip().lower()
    cf = str(category_filter or "all").strip().lower()

    filtered = []
    for e in entries:
        if mf != "all":
            entry_mod = str(e.get("module", "")).lower()
            affected = [str(x).lower() for x in (e.get("affected_modules") or [])] if isinstance(e.get("affected_modules"), list) else []
            if entry_mod != mf and mf not in affected:
                continue
        if cf != "all" and str(e.get("category", "")).lower() != cf:
            continue
        filtered.append(e)

    page_size = max(1, int(limit))
    page_count = max(1, (len(filtered) + page_size - 1) // page_size)
    current_page = min(max(1, int(page)), page_count)
    start = (current_page - 1) * page_size
    return True, "", {
        "total_count": total_count,
        "has_archives": has_archives,
        "filtered_count": len(filtered),
        "page": current_page,
        "page_count": page_count,
        "items": filtered[start:start + page_size],
    }


# ═══════════════════════════════════════════════════════════════
# HAPUS PERMANEN AKUN — ATOMIC ALL-OR-NOTHING (/bank, /work, /app, /vault)
# ═══════════════════════════════════════════════════════════════

_DEL_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
_DEFAULT_FX_RATES_IDR: Dict[str, int] = {
    "USD": 16_000,
    "SGD": 11_900,
    "EUR": 17_300,
    "JPY": 106,
}
_FX_DECIMALS: Dict[str, int] = {"USD": 2, "SGD": 2, "EUR": 2, "JPY": 0}
# (base_nav_rp, daily_drift, daily_vol) — selaras dengan bank_priority_features.INVESTMENT_INSTRUMENTS
_INVESTMENT_META: Dict[str, Tuple[float, float, float]] = {
    "RDPU": (1_500.0, 0.00025, 0.0007),
    "SBN": (10_000.0, 0.00035, 0.0028),
    "EQ_BLUE": (5_000.0, 0.0006, 0.0185),
    "GOLD": (15_000.0, 0.00045, 0.0095),
}


def _format_rp_simple(amount: int) -> str:
    val = int(round(amount))
    prefix = "-Rp " if val < 0 else "Rp "
    return f"{prefix}{abs(val):,}".replace(",", ".")


def _digits_only_simple(raw: str) -> str:
    return re.sub(r"\D+", "", str(raw or ""))


def _calc_deterministic_nav(code: str, target_day: date) -> float:
    base, drift, vol = _INVESTMENT_META[code]
    anchor = date(2026, 1, 1)
    days_elapsed = max(-180, min(730, (target_day - anchor).days))
    h_day = int(hashlib.sha256(f"{code}:{target_day.isoformat()}".encode("utf-8")).hexdigest()[:8], 16)
    noise = ((h_day / 0xFFFFFFFF) * 2.0 - 1.0) * vol
    wave_h = int(hashlib.sha256(f"{code}:w:{target_day.year}-{target_day.timetuple().tm_yday // 7}".encode("utf-8")).hexdigest()[:8], 16)
    wave = ((wave_h / 0xFFFFFFFF) * 2.0 - 1.0) * (vol * 1.4)
    factor = max(0.55, 1.0 + days_elapsed * drift + wave + noise)
    return round(base * factor, 2)


def _compute_bank_assets_valuation(
    account: Optional[dict],
    tier_config: Optional[dict] = None,
    as_of: Optional[date] = None,
) -> dict:
    if not isinstance(account, dict):
        return {
            "idr_balance_rp": 0,
            "fx_value_idr": 0,
            "fx_breakdown": {},
            "investment_value_idr": 0,
            "investment_breakdown": {},
            "term_deposit_open_count": 0,
            "term_deposit_principal_rp": 0,
            "term_deposit_expected_interest_rp": 0,
            "term_deposit_breakdown": [],
            "total_transfer_rp": 0,
        }

    # savings_goals adalah earmark virtual DI DALAM balance_rp sehingga tidak dihitung ganda.
    idr_bal = max(0, int(account.get("balance_rp", 0) or 0))

    raw_fx_rates = (tier_config.get("fx_rates_idr") if isinstance(tier_config, dict) else None) or {}
    fx_wallets = account.get("fx_wallets") if isinstance(account.get("fx_wallets"), dict) else {}
    fx_breakdown: Dict[str, dict] = {}
    fx_total_idr = 0
    for code, default_rate in _DEFAULT_FX_RATES_IDR.items():
        dec = _FX_DECIMALS.get(code, 2)
        try:
            dyn_rate = raw_fx_rates.get(code)
            rate_idr = int(dyn_rate) if dyn_rate is not None and int(dyn_rate) >= 1 else default_rate
        except (TypeError, ValueError):
            rate_idr = default_rate
        bal = round(max(0.0, float(fx_wallets.get(code, 0.0) or 0.0)), dec)
        if bal > 0:
            val_idr = int(round(bal * float(rate_idr)))
            fx_total_idr += val_idr
            fx_breakdown[code] = {"balance": bal, "rate_idr": rate_idr, "value_idr": val_idr}

    inv = account.get("investment_portfolio") if isinstance(account.get("investment_portfolio"), dict) else {}
    offset = int(inv.get("market_day_offset", 0) or 0)
    eff_day = (as_of or date.today()) + timedelta(days=offset)
    holdings = inv.get("holdings") if isinstance(inv.get("holdings"), dict) else {}
    inv_breakdown: Dict[str, dict] = {}
    inv_total_idr = 0
    for code in _INVESTMENT_META:
        h = holdings.get(code) if isinstance(holdings.get(code), dict) else {}
        units = float(h.get("units", 0.0) or 0.0)
        if units > 1e-6:
            nav_rp = _calc_deterministic_nav(code, eff_day)
            market_val = int(round(units * nav_rp))
            inv_total_idr += market_val
            inv_breakdown[code] = {"units": round(units, 6), "nav_rp": nav_rp, "value_idr": market_val}

    # Deposito berjangka yang masih terbuka (`active` / `matured`) ditampilkan sebagai konteks
    # baca-saja; pokoknya sudah berada di treasury["balance_rp"] saat TERM_DEPOSIT_OPEN.
    raw_tds = account.get("term_deposits") if isinstance(account.get("term_deposits"), dict) else {}
    td_open_count = 0
    td_principal_rp = 0
    td_expected_interest_rp = 0
    td_breakdown: List[dict] = []
    for dep_id, contract in raw_tds.items():
        if not isinstance(contract, dict):
            continue
        status = str(contract.get("status", "")).strip().lower()
        if status not in ("active", "matured"):
            continue
        principal_rp = max(0, int(contract.get("principal_rp", 0) or 0))
        expected_interest_rp = max(0, int(contract.get("expected_interest_rp", 0) or 0))
        td_open_count += 1
        td_principal_rp += principal_rp
        td_expected_interest_rp += expected_interest_rp
        td_breakdown.append({
            "deposit_id": str(contract.get("deposit_id") or dep_id),
            "status": status,
            "principal_rp": principal_rp,
            "expected_interest_rp": expected_interest_rp,
            "tenor_days": int(contract.get("tenor_days", 0) or 0),
            "annual_rate_pct": float(contract.get("annual_rate_pct", 0.0) or 0.0),
            "maturity_at": str(contract.get("maturity_at") or ""),
        })

    return {
        "idr_balance_rp": idr_bal,
        "fx_value_idr": fx_total_idr,
        "fx_breakdown": fx_breakdown,
        "investment_value_idr": inv_total_idr,
        "investment_breakdown": inv_breakdown,
        "term_deposit_open_count": td_open_count,
        "term_deposit_principal_rp": td_principal_rp,
        "term_deposit_expected_interest_rp": td_expected_interest_rp,
        "term_deposit_breakdown": td_breakdown,
        # Pokok FX_CONVERT_OUT, INVEST_BUY, dan TERM_DEPOSIT_OPEN sudah masuk ke treasury
        # saat transaksi dilakukan, sehingga hanya saldo IDR yang dialihkan saat penutupan akun.
        "total_transfer_rp": idr_bal,
    }


def _safe_user_output_dir(username: str) -> Optional[str]:
    uname = str(username or "").strip().lower()
    if not _DEL_USERNAME_RE.match(uname) or uname in (".", ".."):
        return None
    try:
        base = Path(APP_USERS_OUTPUT_DIR).resolve()
        target = (base / uname).resolve()
        if target.parent != base:
            return None
        return str(target)
    except Exception:
        return None


def _account_deletion_office_path() -> str:
    return work_office_service._resolve_office_path(Path(WORK_PROFILES_PATH).parent)


@contextmanager
def _acquire_cross_module_locks():
    """Ambil lock lintas modul dan proses sesuai urutan DAG."""
    acquired = []
    candidates = [
        _deletion_tx_lock,
        get_process_file_lock(APP_BILLING_PATH + ".checkout.lock"),
        getattr(sys.modules.get("bank_service"), "_bank_lock", None),
        _bank_file_lock,
        _work_file_lock,
        get_process_file_lock(_account_deletion_office_path() + ".lock"),
        get_process_file_lock(APP_USERS_PATH + ".lock"),
        getattr(sys.modules.get("auth"), "_sessions_lock", None),
        getattr(sys.modules.get("credit_system"), "_ledger_lock", None),
        _credit_file_lock,
        get_process_file_lock(APP_BILLING_PATH + ".lock"),
        _vault_lock,
        _inbox_lock,
    ]
    try:
        for lk in candidates:
            if lk is not None and hasattr(lk, "acquire") and hasattr(lk, "release"):
                lk.acquire()
                acquired.append(lk)
        _recover_account_deletion_unlocked()
        recover_shop_journal(BANK_LEDGER_PATH, WORK_PROFILES_PATH)
        _recover_vault_restore_unlocked()
        yield
    finally:
        for lk in reversed(acquired):
            try:
                lk.release()
            except Exception:
                pass


def _serialize_json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _commit_files_atomically(file_writes: Dict[str, Optional[bytes]]) -> None:
    """Prepare dan rollback sekumpulan file Vault saat terjadi exception."""
    tx_id = secrets.token_hex(4)
    originals: Dict[str, Optional[bytes]] = {}
    tmp_paths: Dict[str, str] = {}

    for path in file_writes:
        if os.path.exists(path):
            with open(path, "rb") as f:
                originals[path] = f.read()
        else:
            originals[path] = None

    try:
        # Prepare seluruh file temp terlebih dahulu sebelum memodifikasi target mana pun.
        for path, content in file_writes.items():
            if content is None:
                continue
            parent = os.path.dirname(path) or DATA_FOLDER
            os.makedirs(parent, exist_ok=True)
            tpath = f"{path}.tx_{os.getpid()}_{tx_id}.tmp"
            with open(tpath, "wb") as f:
                f.write(content)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            tmp_paths[path] = tpath

        # Commit fase tulis/hapus satu per satu.
        for path, content in file_writes.items():
            if content is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                atomic_replace_with_retry(tmp_paths[path], path)
                tmp_paths.pop(path, None)
    except Exception:
        # Rollback seluruh file ke byte snapshot semula.
        for path, orig in originals.items():
            try:
                if orig is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    parent = os.path.dirname(path) or DATA_FOLDER
                    os.makedirs(parent, exist_ok=True)
                    rb_tmp = f"{path}.rb_{os.getpid()}_{tx_id}.tmp"
                    with open(rb_tmp, "wb") as f:
                        f.write(orig)
                        f.flush()
                        try:
                            os.fsync(f.fileno())
                        except OSError:
                            pass
                    atomic_replace_with_retry(rb_tmp, path)
            except Exception:
                _logger.exception("Gagal memulihkan file %s", path)
        raise
    finally:
        for tpath in list(tmp_paths.values()):
            try:
                if os.path.exists(tpath):
                    os.remove(tpath)
            except OSError:
                pass


def _account_deletion_journal_path() -> Path:
    return Path(VAULT_PATH).with_name(".dev_vault_account_deletion.json")


def _deletion_temp_path(target: Path, transaction_id: str) -> Path:
    return target.with_name(f"{target.name}.delete.{transaction_id}.tmp")


def _deletion_output_paths(username: str, transaction_id: str) -> Tuple[Path, Path]:
    safe_dir = _safe_user_output_dir(username)
    if safe_dir is None or Path(safe_dir).name != username:
        raise RuntimeError("Invalid account deletion output directory")
    user_dir = Path(safe_dir)
    return user_dir, user_dir.with_name(f".__del_staging_{username}_{transaction_id}")


def _recover_account_deletion_unlocked() -> None:
    """Continue rollback or committed cleanup under the cross-module locks."""
    path = _account_deletion_journal_path()
    journal_temp = path.with_suffix(".tmp")
    try:
        journal = json.loads(path.read_bytes())
    except FileNotFoundError:
        journal_temp.unlink(missing_ok=True)
        return

    if not isinstance(journal, dict) or journal.get("version") != 1:
        raise RuntimeError("Invalid account deletion journal")
    transaction_id = journal.get("transaction_id")
    if not isinstance(transaction_id, str) or not re.fullmatch(r"[0-9a-f]{32}", transaction_id):
        raise RuntimeError("Invalid account deletion transaction ID")
    phase = journal.get("phase")
    if phase not in ("prepared", "committed"):
        raise RuntimeError("Invalid account deletion phase")

    allowed_paths = (
        BANK_USERS_PATH, BANK_LEDGER_PATH, BANK_SESSIONS_PATH,
        WORK_PROFILES_PATH, WORK_SESSIONS_PATH, _account_deletion_office_path(),
        APP_USERS_PATH, APP_CREDIT_LEDGER_PATH, APP_BILLING_PATH, APP_SESSIONS_PATH,
        VAULT_PATH, VAULT_INBOX_PATH,
    )
    targets = {Path(target).name: Path(target) for target in allowed_paths}
    names = journal["files"]
    if not isinstance(names, list) or any(not isinstance(name, str) or name not in targets for name in names):
        raise RuntimeError("Invalid account deletion targets")

    user_dir = staged_dir = None
    if journal["output_user"] is not None:
        user_dir, staged_dir = _deletion_output_paths(journal["output_user"], transaction_id)
    if phase == "prepared":
        snapshots = journal["originals"]
        originals = {
            targets[name]: None if snapshots[name] is None else base64.b64decode(snapshots[name], validate=True)
            for name in names
        }
        for target, original in originals.items():
            if original is None:
                target.unlink(missing_ok=True)
            elif _read_optional_bytes(str(target)) != original:
                write_bytes_atomic(str(target), original, tmp_path=str(_deletion_temp_path(target, transaction_id)))
        if staged_dir is not None and os.path.lexists(staged_dir):
            if os.path.lexists(user_dir):
                raise RuntimeError("Account deletion output directory already exists during rollback")
            atomic_replace_with_retry(str(staged_dir), str(user_dir))
    elif staged_dir is not None and os.path.lexists(staged_dir):
        shutil.rmtree(staged_dir)

    for name in names:
        _deletion_temp_path(targets[name], transaction_id).unlink(missing_ok=True)
    journal_temp.unlink(missing_ok=True)
    path.unlink()


def _account_deletion_pending() -> bool:
    path = _account_deletion_journal_path()
    return path.exists() or path.with_suffix(".tmp").exists()


def recover_pending_account_deletion() -> None:
    """Recover interrupted account deletion under the cross-module locks."""
    if _account_deletion_pending():
        with _acquire_cross_module_locks():
            pass


def _commit_account_deletion_unlocked(
    file_writes: Dict[str, Optional[bytes]], *, output_user: Optional[str], fault_hook=None,
) -> None:
    path = _account_deletion_journal_path()
    journal_temp = str(path.with_suffix(".tmp"))
    transaction_id = secrets.token_hex(16)
    user_dir = staged_dir = None
    if output_user is not None:
        user_dir, staged_dir = _deletion_output_paths(output_user, transaction_id)
    originals = {}
    for target in file_writes:
        original = _read_optional_bytes(target)
        originals[Path(target).name] = None if original is None else base64.b64encode(original).decode("ascii")

    journal = {
        "version": 1, "transaction_id": transaction_id, "files": list(originals), "output_user": output_user,
    }
    write_bytes_atomic(str(path), _serialize_json_bytes({
        **journal, "phase": "prepared", "originals": originals,
    }), tmp_path=journal_temp)
    try:
        if user_dir is not None:
            atomic_replace_with_retry(str(user_dir), str(staged_dir))
        for target, content in file_writes.items():
            if callable(fault_hook):
                fault_hook(target)
            if content is None:
                Path(target).unlink(missing_ok=True)
            else:
                write_bytes_atomic(target, content, tmp_path=str(_deletion_temp_path(Path(target), transaction_id)))
        write_bytes_atomic(str(path), _serialize_json_bytes({**journal, "phase": "committed"}), tmp_path=journal_temp)
    except Exception:
        _recover_account_deletion_unlocked()
        raise

    try:
        _recover_account_deletion_unlocked()
    except OSError:
        _logger.exception("Pembersihan berkas penghapusan akun tertunda")


def _drop_user_tokens_from_sessions_dict(raw: dict, username: str) -> Tuple[set, bool]:
    uname = username.strip().lower()
    sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
    dropped = {
        tok for tok, meta in list(sessions.items())
        if isinstance(tok, str) and isinstance(meta, dict) and (
            str(meta.get("username", "")).strip().lower() == uname
            or str(meta.get("bank_username", "")).strip().lower() == uname
        )
    }
    changed = False
    for tok in dropped:
        if sessions.pop(tok, None) is not None:
            changed = True

    vaults = raw.get("vaults")
    if isinstance(vaults, dict):
        for vid, vault in list(vaults.items()):
            if not isinstance(vault, dict):
                vaults.pop(vid, None)
                changed = True
                continue
            accounts = vault.get("accounts")
            if not isinstance(accounts, dict):
                vaults.pop(vid, None)
                changed = True
                continue
            if accounts.pop(uname, None) is not None:
                changed = True
            for acc_u, acc_tok in list(accounts.items()):
                if acc_tok in dropped or acc_tok not in sessions:
                    accounts.pop(acc_u, None)
                    changed = True
            remaining = list(accounts.keys())
            for k in ("last_active_app", "last_active_bank"):
                if vault.get(k) == uname or (vault.get(k) and vault.get(k) not in accounts):
                    vault[k] = remaining[0] if remaining else ""
                    changed = True
            la = vault.get("last_active")
            if isinstance(la, dict):
                for pk, pv in list(la.items()):
                    if pv == uname or (pv and pv not in accounts):
                        if remaining:
                            la[pk] = remaining[0]
                        else:
                            la.pop(pk, None)
                        changed = True
            if not accounts:
                vaults.pop(vid, None)
                changed = True
    return dropped, changed


def _sync_auth_memory_unlocked(dropped_tokens: set) -> None:
    """Bersihkan cache RAM `auth._sessions` & `auth._vaults` saat `auth._sessions_lock` sudah dipegang."""
    if not dropped_tokens:
        return
    auth_mod = sys.modules.get("auth")
    if auth_mod is None:
        return
    try:
        auth_path = getattr(auth_mod, "SESSIONS_PATH", "")
        if not auth_path or os.path.abspath(auth_path) != os.path.abspath(APP_SESSIONS_PATH):
            return
        ram_sessions = getattr(auth_mod, "_sessions", None)
        if isinstance(ram_sessions, dict):
            for tok in dropped_tokens:
                ram_sessions.pop(tok, None)
        prune_fn = getattr(auth_mod, "_prune_vaults_unlocked", None)
        if callable(prune_fn):
            prune_fn()
    except Exception:
        pass


def _read_inbox_items_unlocked(vault_payload: Optional[dict] = None) -> dict:
    """Baca seluruh entri staging inbox (format v2 asimetris + fallback legacy v1 untuk preview/cleanup)."""
    result = {
        "items": {},
        "v2_records": [],
        "legacy_items": {},
        "had_legacy": False,
        "keypair": _extract_inbox_keypair(vault_payload) if isinstance(vault_payload, dict) else None,
    }
    if not os.path.exists(VAULT_INBOX_PATH):
        return result
    try:
        raw_env = _read_json_safe(VAULT_INBOX_PATH, {})
        ver = int(raw_env.get("version", 0) or 0) if isinstance(raw_env, dict) else 0
        legacy_blob = raw_env.get("blob") if ver == 1 else raw_env.get("legacy_v1_blob")
        if isinstance(legacy_blob, dict):
            result["had_legacy"] = True
            leg_items = _decrypt_legacy_v1_blob(legacy_blob)
            result["legacy_items"] = leg_items
            for k, meta in leg_items.items():
                if isinstance(meta, dict):
                    result["items"][str(k)] = meta

        kp = result["keypair"]
        if ver == 2 and kp is not None and isinstance(raw_env.get("records"), list):
            priv32, pub32 = kp
            for sealed in raw_env["records"]:
                if not isinstance(sealed, dict):
                    continue
                rec = _open_inbox_record(priv32, pub32, sealed)
                if isinstance(rec, dict) and rec.get("key"):
                    k = str(rec["key"])
                    result["v2_records"].append((k, sealed))
                    result["items"][k] = {
                        "password": str(rec.get("password") or ""),
                        "captured_at": str(rec.get("captured_at") or ""),
                    }
                else:
                    # Pertahankan record tak terbaca tanpa merusak file lain.
                    result["v2_records"].append(("", sealed))
    except Exception:
        pass
    return result


def _inspect_deletion_impact_unlocked(dek64: bytes, username: str) -> Tuple[Optional[dict], Optional[dict]]:
    uname = str(username or "").strip().lower()
    if not _DEL_USERNAME_RE.match(uname) or uname in (".", ".."):
        return None, None

    bank_users = _read_json_safe(BANK_USERS_PATH, {"version": 1, "users": {}})
    bank_ledger = _read_json_safe(BANK_LEDGER_PATH, {"version": 1, "accounts": {}, "treasury": {"balance_rp": 0, "mutations": [], "totals_by_type": {}}, "transfer_log": [], "payment_intents": {}})
    work_users = _read_json_safe(WORK_USERS_PATH, {"version": 1, "users": {}})
    work_profiles = _read_json_safe(WORK_PROFILES_PATH, {"version": 1, "profiles": {}, "stats": {}, "audit_log": []})
    app_users = _read_json_safe(APP_USERS_PATH, {"users": {}})
    app_credits = _read_json_safe(APP_CREDIT_LEDGER_PATH, {"version": 3, "users": {}})
    app_billing = _read_json_safe(APP_BILLING_PATH, {"version": 1, "pending_checkouts": {}, "invoices": []})
    app_settings = _read_json_safe(APP_SETTINGS_PATH, {})
    app_sessions = _read_json_safe(APP_SESSIONS_PATH, {"sessions": {}, "vaults": {}})
    bank_sessions = _read_json_safe(BANK_SESSIONS_PATH, {"sessions": {}, "vaults": {}})
    work_sessions = _read_json_safe(WORK_SESSIONS_PATH, {"sessions": {}})
    vault_envelope, vault_payload = _load_entries_unlocked(dek64)
    if vault_envelope is None or vault_payload is None:
        return None, None
    inbox_info = _read_inbox_items_unlocked(vault_payload)
    inbox_items = inbox_info["items"]

    bank_users_map = bank_users.get("users") if isinstance(bank_users.get("users"), dict) else {}
    bank_accounts_map = bank_ledger.get("accounts") if isinstance(bank_ledger.get("accounts"), dict) else {}
    work_users_map = work_users.get("users") if isinstance(work_users.get("users"), dict) else {}
    work_profiles_map = work_profiles.get("profiles") if isinstance(work_profiles.get("profiles"), dict) else {}
    app_users_map = app_users.get("users") if isinstance(app_users.get("users"), dict) else {}
    app_credits_map = app_credits.get("users") if isinstance(app_credits.get("users"), dict) else {}
    pending_map = app_billing.get("pending_checkouts") if isinstance(app_billing.get("pending_checkouts"), dict) else {}
    invoices_list = app_billing.get("invoices") if isinstance(app_billing.get("invoices"), list) else []

    bank_user = bank_users_map.get(uname) if isinstance(bank_users_map.get(uname), dict) else None
    bank_acc = bank_accounts_map.get(uname) if isinstance(bank_accounts_map.get(uname), dict) else None
    work_user = work_users_map.get(uname) if isinstance(work_users_map.get(uname), dict) else None
    work_prof = work_profiles_map.get(uname) if isinstance(work_profiles_map.get(uname), dict) else None
    app_user = app_users_map.get(uname) if isinstance(app_users_map.get(uname), dict) else None
    app_cred = app_credits_map.get(uname) if isinstance(app_credits_map.get(uname), dict) else None

    # Destinasi admin (fallback ke label standar jika akun admin belum pernah dibuat).
    bank_admin_username = next(
        (str(u) for u, r in bank_users_map.items() if isinstance(r, dict) and r.get("role") == "bank_admin"),
        "bank_admin",
    )
    work_admin_username = next(
        (str(u) for u, r in work_users_map.items() if isinstance(r, dict) and r.get("role") == "work_admin"),
        "work_admin",
    )

    # Guard: rekening merchant /app aktif tidak boleh dihapus.
    merchant_id = str(app_settings.get("merchant_bank_account") or "").strip()
    merchant_digits = _digits_only_simple(merchant_id)
    target_acc_num = str((bank_user or {}).get("account_number") or "")
    target_acc_digits = _digits_only_simple(target_acc_num)
    is_active_app_merchant = False
    if merchant_id:
        if merchant_id.lower() == uname:
            is_active_app_merchant = True
        elif bank_user and merchant_digits and target_acc_digits and merchant_digits == target_acc_digits:
            is_active_app_merchant = True

    # Valuasi aset /bank (IDR + FX + Investasi Priority).
    tier_cfg = bank_ledger.get("tier_config") if isinstance(bank_ledger.get("tier_config"), dict) else None
    assets = _compute_bank_assets_valuation(bank_acc, tier_config=tier_cfg)
    card = bank_acc.get("card") if isinstance(bank_acc, dict) and isinstance(bank_acc.get("card"), dict) else None
    intents_map = bank_ledger.get("payment_intents") if isinstance(bank_ledger.get("payment_intents"), dict) else {}
    pending_intent_ids = [
        iid for iid, intent in intents_map.items()
        if isinstance(intent, dict)
        and intent.get("status") == "pending"
        and (
            str(intent.get("payer_username", "")).strip().lower() == uname
            or str(intent.get("merchant_username", "")).strip().lower() == uname
        )
    ]
    tier_state = (bank_acc or {}).get("tier_state") if isinstance((bank_acc or {}).get("tier_state"), dict) else {}
    bank_tier_id = str(tier_state.get("current_tier") or "regular").lower()

    # Statistik /work.
    tasks_completed = (
        int((work_prof or {}).get("quick_completed", 0) or 0)
        + int((work_prof or {}).get("curate_completed", 0) or 0)
        + int((work_prof or {}).get("quiz_completed", 0) or 0)
        + int((work_prof or {}).get("batch_completed", 0) or 0)
    )
    work_audit_list = work_profiles.get("audit_log") if isinstance(work_profiles.get("audit_log"), list) else []
    work_audit_count = sum(
        1 for e in work_audit_list
        if isinstance(e, dict) and str(e.get("worker", "")).strip().lower() == uname
    )

    # Statistik /app.
    user_output_dir = _safe_user_output_dir(uname)
    has_output_dir = bool(user_output_dir and os.path.isdir(user_output_dir))
    output_files_count = 0
    if has_output_dir and user_output_dir:
        try:
            for _root, _dirs, files in os.walk(user_output_dir):
                output_files_count += len(files)
        except Exception:
            output_files_count = 0
    pending_checkout_ids = [
        cid for cid, p in pending_map.items()
        if isinstance(p, dict) and str(p.get("username", "")).strip().lower() == uname
    ]
    historical_invoices_count = sum(
        1 for inv in invoices_list
        if isinstance(inv, dict) and str(inv.get("username", "")).strip().lower() == uname
    )
    daily_bal = max(0, int((app_cred or {}).get("daily_balance", 0) or 0))
    bonus_bal = max(0, int((app_cred or {}).get("bonus_balance", 0) or 0))

    # Hitung sesi aktif lintas modul.
    def _count_sessions_for_user(sess_raw: dict) -> int:
        smap = sess_raw.get("sessions") if isinstance(sess_raw.get("sessions"), dict) else {}
        return sum(
            1 for tok, meta in smap.items()
            if isinstance(tok, str) and isinstance(meta, dict) and (
                str(meta.get("username", "")).strip().lower() == uname
                or str(meta.get("bank_username", "")).strip().lower() == uname
            )
        )

    sess_app = _count_sessions_for_user(app_sessions)
    sess_bank = _count_sessions_for_user(bank_sessions)
    sess_work = _count_sessions_for_user(work_sessions)

    # Kredensial /vault & inbox.
    target_keys = [f"app:{uname}", f"bank:{uname}", f"work:{uname}"]
    vault_entries = vault_payload.get("entries") if isinstance(vault_payload.get("entries"), dict) else {}
    vault_entry_keys = [k for k in target_keys if k in vault_entries]
    staged_keys = [k for k in target_keys if k in inbox_items]

    bank_exists = bool(bank_user is not None or bank_acc is not None)
    work_exists = bool(work_prof is not None)
    app_exists = bool(app_user is not None or app_cred is not None or pending_checkout_ids or has_output_dir)

    affected_modules: List[str] = []
    if bank_exists or sess_bank > 0:
        affected_modules.append("bank")
    if work_exists or work_user is not None or sess_work > 0:
        affected_modules.append("work")
    if app_exists or sess_app > 0:
        affected_modules.append("app")
    if vault_entry_keys or staged_keys:
        affected_modules.append("vault")

    blocking_reasons: List[str] = []
    if app_user and str(app_user.get("role", "")).lower() == "admin":
        blocking_reasons.append("Akun ber-role Admin pada /app tidak dapat dihapus permanen.")
    if bank_user and str(bank_user.get("role", "")).lower() == "bank_admin":
        blocking_reasons.append("Akun ber-role Admin Bank pada /bank tidak dapat dihapus permanen.")
    if work_user is not None:
        blocking_reasons.append("Akun ber-role Admin Work Hub pada /work tidak dapat dihapus permanen.")
    if is_active_app_merchant:
        blocking_reasons.append(
            f"Rekening /bank `{uname}` sedang aktif sebagai rekening merchant /app. "
            "Ganti rekening merchant di Admin /app terlebih dahulu."
        )
    if not (bank_exists or work_exists or app_exists or work_user is not None or vault_entry_keys or staged_keys or sess_app or sess_bank or sess_work):
        blocking_reasons.append(f"Akun `{uname}` tidak ditemukan pada modul mana pun.")

    summary_parts = []
    if bank_exists:
        card_note = f", kartu ••••{card.get('last4', '----')}" if card else ""
        td_note = (
            f", deposito terbuka: {assets['term_deposit_open_count']} kontrak "
            f"(pokok {_format_rp_simple(assets['term_deposit_principal_rp'])}, "
            f"proyeksi bunga {_format_rp_simple(assets['term_deposit_expected_interest_rp'])})"
            if assets["term_deposit_open_count"] > 0
            else ""
        )
        summary_parts.append(
            f"/bank: {_format_rp_simple(assets['total_transfer_rp'])} -> {bank_admin_username}{card_note}{td_note}"
        )
    if work_exists:
        summary_parts.append(
            f"/work: {tasks_completed} tugas, {int((work_prof or {}).get('xp', 0) or 0)} XP -> {work_admin_username}"
        )
    if app_exists:
        summary_parts.append(
            f"/app: tier {str((app_user or {}).get('tier', 'free')).upper()}, "
            f"{output_files_count} file dihapus, {historical_invoices_count} invoice dipertahankan"
        )
    if sess_app + sess_bank + sess_work > 0:
        summary_parts.append(f"sesi diputus: {sess_app + sess_bank + sess_work}")

    preview = {
        "username": uname,
        "can_delete": len(blocking_reasons) == 0,
        "blocking_reasons": blocking_reasons,
        "affected_modules": affected_modules,
        "bank": {
            "exists": bank_exists,
            "role": str((bank_user or {}).get("role") or ""),
            "account_number": target_acc_num,
            "blocked": bool((bank_user or {}).get("blocked", False)),
            "tier_id": bank_tier_id,
            "has_card": bool(card is not None),
            "card_last4": str(card.get("last4", "")) if card else "",
            "card_type": str(card.get("card_type", "STANDARD")).upper() if card else "",
            "assets": assets,
            "open_term_deposits_count": assets["term_deposit_open_count"],
            "open_term_deposits_principal_rp": assets["term_deposit_principal_rp"],
            "open_term_deposits_expected_interest_rp": assets["term_deposit_expected_interest_rp"],
            "pending_intents_count": len(pending_intent_ids),
            "transfer_target_admin": bank_admin_username,
            "is_active_app_merchant": is_active_app_merchant,
        },
        "work": {
            "exists": work_exists,
            "is_work_admin": bool(work_user is not None),
            "xp": int((work_prof or {}).get("xp", 0) or 0),
            "total_earned_rp": int((work_prof or {}).get("total_earned_rp", 0) or 0),
            "tasks_completed": tasks_completed,
            "slot_spins": int((work_prof or {}).get("slot_spins", 0) or 0),
            "slot_jackpots": int((work_prof or {}).get("slot_jackpots", 0) or 0),
            "badges_count": len((work_prof or {}).get("badges") or []),
            "recent_activity_count": len((work_prof or {}).get("recent_activity") or []),
            "audit_entries_count": work_audit_count,
            "transfer_target_admin": work_admin_username,
        },
        "app": {
            "exists": app_exists,
            "role": str((app_user or {}).get("role") or ""),
            "tier": str((app_user or {}).get("tier") or ""),
            "tier_expires_at": (app_user or {}).get("tier_expires_at"),
            "daily_balance": daily_bal,
            "bonus_balance": bonus_bal,
            "total_credits": daily_bal + bonus_bal,
            "pending_checkouts_count": len(pending_checkout_ids),
            "historical_invoices_preserved_count": historical_invoices_count,
            "has_output_dir": has_output_dir,
            "output_files_count": output_files_count,
        },
        "sessions": {
            "app": sess_app,
            "bank": sess_bank,
            "work": sess_work,
            "total": sess_app + sess_bank + sess_work,
        },
        "vault": {
            "entry_keys": vault_entry_keys,
            "staged_keys": staged_keys,
            "total_keys": len(vault_entry_keys) + len(staged_keys),
        },
        "summary_text": " | ".join(summary_parts) if summary_parts else f"Tidak ada dampak data untuk `{uname}`.",
    }

    ctx = {
        "bank_users": bank_users,
        "bank_ledger": bank_ledger,
        "work_profiles": work_profiles,
        "app_users": app_users,
        "app_credits": app_credits,
        "app_billing": app_billing,
        "app_sessions": app_sessions,
        "bank_sessions": bank_sessions,
        "work_sessions": work_sessions,
        "vault_envelope": vault_envelope,
        "vault_payload": vault_payload,
        "inbox_info": inbox_info,
        "inbox_items": inbox_items,
        "pending_intent_ids": pending_intent_ids,
        "pending_checkout_ids": pending_checkout_ids,
        "user_output_dir": user_output_dir,
    }
    return preview, ctx


def preview_permanent_account_deletion(
    vault_token: Optional[str],
    username: str,
) -> Tuple[bool, str, dict]:
    """Cek keterkaitan akun target lintas /bank, /work, /app, sesi aktif, dan /vault tanpa memodifikasi data."""
    uname = str(username or "").strip().lower()
    with _acquire_cross_module_locks():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", {}
        if not _DEL_USERNAME_RE.match(uname) or uname in (".", ".."):
            return False, "Username target tidak valid.", {}
        preview, _ctx = _inspect_deletion_impact_unlocked(dek, uname)
        if preview is None:
            return False, "Integritas brankas gagal diverifikasi.", {}
        return True, "", preview


def execute_permanent_account_deletion(
    vault_token: Optional[str],
    username: str,
    confirm_username: str,
    reason: str = "",
    _fault_hook=None,
) -> Tuple[bool, str, Optional[dict]]:
    """
    Hapus permanen akun secara atomik (all-or-nothing) lintas:
    - /bank  : hapus kartu, batalkan intent pending, likuidasi saldo IDR + FX + Investasi ke Kas Admin /bank, hapus akun.
    - /work  : arsipkan kepemilikan hasil kerja & audit ke Admin /work, hapus profil, karyawan, dan shift.
    - /app   : hapus akun, kredit, pending checkout, & folder gambar user (invoice historis dipertahankan).
    - Sesi   : putus paksa semua sesi aktif di /app (disk + RAM), /bank, dan /work.
    - /vault : hapus kredensial & entri inbox milik user tanpa mengubah enkripsi brankas.
    - Audit  : catat kejadian Berhasil/Gagal ke Audit Log Akses Sensitif.
    """
    uname = str(username or "").strip().lower()
    confirm_norm = str(confirm_username or "").strip().lower()
    clean_reason = str(reason or "").strip()[:160] or "Penghapusan akun permanen dari Celeste Vault"

    with _acquire_cross_module_locks():
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", None

        if not _DEL_USERNAME_RE.match(uname) or uname in (".", ".."):
            _append_audit_log_unlocked(
                "ACCOUNT_PERMANENT_DELETE",
                "vault",
                f"{uname or '-'} (username tidak valid)",
                False,
            )
            return False, "Username target tidak valid.", None

        if confirm_norm != uname:
            _append_audit_log_unlocked(
                "ACCOUNT_PERMANENT_DELETE",
                "vault",
                f"{uname} (konfirmasi tidak cocok)",
                False,
            )
            return False, "Konfirmasi username tidak cocok dengan akun target.", None

        preview, ctx = _inspect_deletion_impact_unlocked(dek, uname)
        if preview is None or ctx is None:
            _append_audit_log_unlocked(
                "ACCOUNT_PERMANENT_DELETE",
                "vault",
                f"{uname} (integritas brankas gagal)",
                False,
            )
            return False, "Integritas brankas gagal diverifikasi.", None

        affected_modules: List[str] = list(preview.get("affected_modules") or [])
        audit_mod = affected_modules[0] if affected_modules else "vault"

        if not preview.get("can_delete"):
            reasons = list(preview.get("blocking_reasons") or ["Penghapusan akun ditolak."])
            _append_audit_log_unlocked(
                "ACCOUNT_PERMANENT_DELETE",
                audit_mod,
                f"{uname} ({'; '.join(reasons)[:100]})",
                False,
                affected_modules=affected_modules,
                details={"blocking_reasons": reasons, "reason": clean_reason},
            )
            return False, " ".join(reasons), {
                "code": "BLOCKED",
                "blocking_reasons": reasons,
                "preview": preview,
            }

        now_dt = datetime.now()
        now_iso = now_dt.isoformat(timespec="seconds")
        ts_tag = now_dt.strftime("%Y%m%d%H%M%S")
        tx_hex = secrets.token_hex(3).upper()
        file_writes: Dict[str, Optional[bytes]] = {}
        dir_to_remove: Optional[str] = None

        # ── 1. /bank ──
        bank_info = preview["bank"]
        bank_transfer_id = ""
        bank_transfer_rp = max(0, int(bank_info["assets"].get("idr_balance_rp", 0) or 0))
        bank_card_removed = bool(bank_info["has_card"])
        bank_admin_username = str(bank_info["transfer_target_admin"])
        cancelled_intents = 0
        closed_td_ids: List[str] = []
        closed_td_principal_rp = 0
        closed_td_interest_rp = 0

        if bank_info["exists"]:
            bank_users = ctx["bank_users"]
            bank_ledger = ctx["bank_ledger"]
            intents_map = bank_ledger.get("payment_intents") if isinstance(bank_ledger.get("payment_intents"), dict) else {}
            accounts_map = bank_ledger.setdefault("accounts", {})

            for iid in ctx["pending_intent_ids"]:
                intent = intents_map.get(iid)
                if not isinstance(intent, dict):
                    continue
                intent["status"] = "cancelled"
                payer_u = str(intent.get("payer_username", "")).strip().lower()
                otp_id = intent.get("otp_id")
                payer_acc = accounts_map.get(payer_u)
                if isinstance(payer_acc, dict) and otp_id:
                    for msg in payer_acc.get("otp_inbox", []):
                        if isinstance(msg, dict) and msg.get("id") == otp_id:
                            msg["status"] = "expired"
                            break
                cancelled_intents += 1

            target_acc = accounts_map.get(uname)
            if isinstance(target_acc, dict):
                if target_acc.get("card") is not None:
                    target_acc["card"] = None
                raw_tds = target_acc.get("term_deposits")
                if isinstance(raw_tds, dict):
                    for dep_id, contract in raw_tds.items():
                        if not isinstance(contract, dict):
                            continue
                        td_status = str(contract.get("status", "")).strip().lower()
                        if td_status not in ("active", "matured"):
                            continue
                        principal_rp = max(0, int(contract.get("principal_rp", 0) or 0))
                        expected_interest_rp = max(0, int(contract.get("expected_interest_rp", 0) or 0))
                        contract["status"] = "broken_early"
                        contract["settled_at"] = now_iso
                        contract["payout_principal_rp"] = 0
                        contract["payout_interest_rp"] = 0
                        contract["penalty_rp"] = 0
                        contract["closure_reason"] = "ACCOUNT_PERMANENT_DELETE"
                        contract["closed_by"] = bank_admin_username
                        closed_td_ids.append(str(contract.get("deposit_id") or dep_id))
                        closed_td_principal_rp += principal_rp
                        closed_td_interest_rp += expected_interest_rp
                    if closed_td_ids:
                        admin_audit = bank_ledger.setdefault("admin_audit_log", [])
                        admin_audit.insert(0, {
                            "id": f"AUD-{ts_tag}-{secrets.token_hex(2).upper()}",
                            "time": now_iso,
                            "action": "TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE",
                            "actor": bank_admin_username,
                            "target": uname,
                            "reason": clean_reason,
                            "closed_count": len(closed_td_ids),
                            "deposit_ids": list(closed_td_ids),
                            "released_principal_rp": closed_td_principal_rp,
                            "released_interest_liability_rp": closed_td_interest_rp,
                            "summary": (
                                f"Penutupan {len(closed_td_ids)} kontrak deposito akibat penghapusan akun permanen "
                                f"`{uname}` (pokok sudah di treasury {_format_rp_simple(closed_td_principal_rp)}, "
                                f"kewajiban bunga dilepas {_format_rp_simple(closed_td_interest_rp)})."
                            ),
                        })
                        del admin_audit[500:]

            if bank_transfer_rp > 0:
                bank_transfer_id = f"BTR-DEL-{ts_tag}-{tx_hex}"
                breakdown = f"IDR {_format_rp_simple(bank_transfer_rp)}"

                treasury = bank_ledger.setdefault("treasury", {"balance_rp": 0, "mutations": [], "totals_by_type": {}})
                treasury["balance_rp"] = int(treasury.get("balance_rp", 0) or 0) + bank_transfer_rp
                tr_muts = treasury.setdefault("mutations", [])
                tr_muts.insert(0, {
                    "id": f"TR-{ts_tag}-{tx_hex[:4]}",
                    "time": now_iso,
                    "type": "TRANSFER_PENUTUPAN_AKUN",
                    "description": f"Pengalihan penutupan akun permanen {uname} ({breakdown}) -> {bank_admin_username} • {bank_transfer_id}",
                    "amount_rp": bank_transfer_rp,
                    "balance_after_rp": int(treasury["balance_rp"]),
                })
                del tr_muts[1000:]
                totals_by_type = treasury.setdefault("totals_by_type", {})
                totals_by_type["TRANSFER_PENUTUPAN_AKUN"] = int(totals_by_type.get("TRANSFER_PENUTUPAN_AKUN", 0) or 0) + bank_transfer_rp

                tlog = bank_ledger.setdefault("transfer_log", [])
                tlog.insert(0, {
                    "transfer_id": bank_transfer_id,
                    "time": now_iso,
                    "sender_username": uname,
                    "recipient_username": bank_admin_username,
                    "sender_tier": bank_info["tier_id"],
                    "amount_rp": bank_transfer_rp,
                    "tax_pct": 0.0,
                    "tax_rp": 0,
                    "base_fee_rp": 0,
                    "fee_rp": 0,
                    "fee_waived": False,
                    "transfer_kind": "ACCOUNT_CLOSURE",
                    "note": f"Hapus akun permanen ({breakdown})",
                })
                del tlog[2000:]

            if isinstance(bank_users.get("users"), dict):
                bank_users["users"].pop(uname, None)
            accounts_map.pop(uname, None)

            file_writes[BANK_USERS_PATH] = _serialize_json_bytes(bank_users)
            file_writes[BANK_LEDGER_PATH] = _serialize_json_bytes(bank_ledger)

        # ── 2. /work ──
        work_info = preview["work"]
        work_transfer_id = ""
        work_admin_username = str(work_info["transfer_target_admin"])
        if work_info["exists"]:
            work_profiles = ctx["work_profiles"]
            prof = work_profiles.setdefault("profiles", {}).pop(uname, None)
            if isinstance(prof, dict):
                work_transfer_id = f"WTR-DEL-{ts_tag}-{tx_hex}"
                records = work_profiles.setdefault("admin_transferred_records", [])
                records.insert(0, {
                    "transfer_id": work_transfer_id,
                    "transferred_at": now_iso,
                    "from_worker": uname,
                    "to_admin": work_admin_username,
                    "reason": clean_reason,
                    "summary": {
                        "xp": int(work_info["xp"]),
                        "total_earned_rp": int(work_info["total_earned_rp"]),
                        "tasks_completed": int(work_info["tasks_completed"]),
                        "slot_spins": int(work_info["slot_spins"]),
                        "slot_jackpots": int(work_info["slot_jackpots"]),
                        "badges_count": int(work_info["badges_count"]),
                        "recent_activity_count": int(work_info["recent_activity_count"]),
                    },
                    "profile_snapshot": copy.deepcopy(prof),
                })
                del records[500:]

                w_audit = work_profiles.setdefault("audit_log", [])
                for e in w_audit:
                    if isinstance(e, dict) and str(e.get("worker", "")).strip().lower() == uname:
                        e["original_worker"] = uname
                        e["owner"] = work_admin_username
                w_audit.insert(0, {
                    "time": now_iso,
                    "category": "OWNERSHIP_TRANSFER",
                    "title": f"Pengalihan kepemilikan data kerja `{uname}` ke `{work_admin_username}` ({work_info['tasks_completed']} tugas, {work_info['xp']} XP)",
                    "net_rp": 0,
                    "xp": 0,
                    "ticket_delta": 0,
                    "worker": work_admin_username,
                    "original_worker": uname,
                    "transfer_id": work_transfer_id,
                })
                del w_audit[300:]
                file_writes[WORK_PROFILES_PATH] = _serialize_json_bytes(work_profiles)

        # ── 3. /app ──
        app_info = preview["app"]
        app_user_deleted = False
        app_credits_deleted = False
        app_pending_removed = 0
        if isinstance(ctx["app_users"].get("users"), dict) and uname in ctx["app_users"]["users"]:
            ctx["app_users"]["users"].pop(uname, None)
            file_writes[APP_USERS_PATH] = _serialize_json_bytes(ctx["app_users"])
            app_user_deleted = True

        if isinstance(ctx["app_credits"].get("users"), dict) and uname in ctx["app_credits"]["users"]:
            ctx["app_credits"]["users"].pop(uname, None)
            file_writes[APP_CREDIT_LEDGER_PATH] = _serialize_json_bytes(ctx["app_credits"])
            app_credits_deleted = True

        if ctx["pending_checkout_ids"]:
            pending_map = ctx["app_billing"].setdefault("pending_checkouts", {})
            for cid in ctx["pending_checkout_ids"]:
                if pending_map.pop(cid, None) is not None:
                    app_pending_removed += 1
            if app_pending_removed > 0:
                # invoices historis sengaja TIDAK disentuh.
                file_writes[APP_BILLING_PATH] = _serialize_json_bytes(ctx["app_billing"])

        if app_info["has_output_dir"] and ctx["user_output_dir"]:
            dir_to_remove = ctx["user_output_dir"]

        # ── 4. Sesi lintas modul ──
        dropped_app_tokens, app_sess_changed = _drop_user_tokens_from_sessions_dict(ctx["app_sessions"], uname)
        if app_sess_changed:
            file_writes[APP_SESSIONS_PATH] = _serialize_json_bytes(ctx["app_sessions"])

        dropped_bank_tokens, bank_sess_changed = _drop_user_tokens_from_sessions_dict(ctx["bank_sessions"], uname)
        if bank_sess_changed:
            file_writes[BANK_SESSIONS_PATH] = _serialize_json_bytes(ctx["bank_sessions"])

        dropped_work_tokens, work_sess_changed = _drop_user_tokens_from_sessions_dict(ctx["work_sessions"], uname)
        if work_sess_changed:
            file_writes[WORK_SESSIONS_PATH] = _serialize_json_bytes(ctx["work_sessions"])

        # ── 5. Kredensial /vault & inbox ──
        vault_keys_removed: List[str] = []
        vault_entries = ctx["vault_payload"].setdefault("entries", {})
        for key in (f"app:{uname}", f"bank:{uname}", f"work:{uname}"):
            if vault_entries.pop(key, None) is not None:
                vault_keys_removed.append(key)
        if vault_keys_removed:
            ctx["vault_envelope"]["payload"] = _encrypt_payload(dek, ctx["vault_payload"])
            ctx["vault_envelope"]["updated_at"] = now_iso
            file_writes[VAULT_PATH] = _serialize_json_bytes(ctx["vault_envelope"])

        staged_keys_removed: List[str] = []
        inbox_info = ctx.get("inbox_info") or {}
        inbox_cleanup_legacy_key = False
        target_key_set = {f"app:{uname}", f"bank:{uname}", f"work:{uname}"}
        inbox_items_map = ctx.get("inbox_items") or {}
        if inbox_items_map:
            staged_keys_removed = [k for k in (f"app:{uname}", f"bank:{uname}", f"work:{uname}") if k in inbox_items_map]
            if staged_keys_removed:
                remaining_records = [
                    sealed for k, sealed in (inbox_info.get("v2_records") or [])
                    if k not in target_key_set
                ]
                kp = inbox_info.get("keypair")
                if kp is not None and (inbox_info.get("legacy_items") or {}):
                    _priv32, pub32 = kp
                    for k, meta in (inbox_info.get("legacy_items") or {}).items():
                        if str(k) in target_key_set or not isinstance(meta, dict):
                            continue
                        pw = str(meta.get("password") or "")
                        if pw:
                            remaining_records.append(_seal_inbox_record(pub32, {
                                "key": str(k),
                                "password": pw,
                                "captured_at": str(meta.get("captured_at") or now_iso),
                            }))
                    inbox_cleanup_legacy_key = bool(inbox_info.get("had_legacy"))
                elif inbox_info.get("had_legacy") and not (inbox_info.get("legacy_items") or {}):
                    inbox_cleanup_legacy_key = True

                remaining_records = remaining_records[-_INBOX_MAX_RECORDS:]
                if remaining_records:
                    file_writes[VAULT_INBOX_PATH] = _serialize_json_bytes({
                        "version": 2,
                        "alg": _INBOX_ALG,
                        "records": remaining_records,
                    })
                else:
                    file_writes[VAULT_INBOX_PATH] = None
                    inbox_cleanup_legacy_key = bool(inbox_info.get("had_legacy"))

        # ── 6. Commit atomik (all-or-nothing) ──
        try:
            office_path = _account_deletion_office_path()
            try:
                office_state = work_office_service._load_unlocked(office_path)
            except FileNotFoundError:
                pass
            else:
                office_result = work_office_service._remove_employee_data_unlocked(
                    office_state, uname, "vault", now_dt=work_office_service._now_wib(None),
                )
                if office_result["removed"] or office_result["removed_shifts"]:
                    file_writes[office_path] = _serialize_json_bytes(office_state)

            _commit_account_deletion_unlocked(
                file_writes,
                output_user=uname if dir_to_remove else None,
                fault_hook=_fault_hook,
            )
        except Exception:
            _logger.exception("Gagal melakukan commit penghapusan akun")
            _append_audit_log_unlocked(
                "ACCOUNT_PERMANENT_DELETE",
                audit_mod,
                uname,
                False,
                affected_modules=affected_modules,
                details={"code": "ROLLBACK", "reason": clean_reason},
            )
            return False, ACCOUNT_DELETION_ERROR, {"code": "ROLLBACK"}

        if inbox_cleanup_legacy_key:
            _secure_delete_legacy_inbox_key()

        # Sinkronisasi cache RAM /app setelah disk commit berhasil (tanpa re-acquire lock).
        _sync_auth_memory_unlocked(dropped_app_tokens)

        sessions_revoked = {
            "app": len(dropped_app_tokens),
            "bank": len(dropped_bank_tokens),
            "work": len(dropped_work_tokens),
            "total": len(dropped_app_tokens) + len(dropped_bank_tokens) + len(dropped_work_tokens),
        }

        summary_bits = [uname]
        if affected_modules:
            summary_bits.append("[" + ",".join(f"/{m}" for m in affected_modules) + "]")
        if bank_info["exists"]:
            summary_bits.append(f"{_format_rp_simple(bank_transfer_rp)} -> {bank_admin_username}")
        if work_info["exists"]:
            summary_bits.append(f"/work -> {work_admin_username}")
        target_summary = " • ".join(summary_bits)

        details = {
            "username": uname,
            "affected_modules": affected_modules,
            "reason": clean_reason,
            "bank_transfer_id": bank_transfer_id or None,
            "bank_transfer_rp": bank_transfer_rp,
            "bank_transfer_target": bank_admin_username if bank_info["exists"] else None,
            "bank_card_removed": bank_card_removed,
            "bank_pending_intents_cancelled": cancelled_intents,
            "bank_term_deposits_closed_count": len(closed_td_ids),
            "bank_term_deposits_closed_ids": closed_td_ids,
            "bank_term_deposits_released_principal_rp": closed_td_principal_rp,
            "bank_term_deposits_released_interest_liability_rp": closed_td_interest_rp,
            "work_transfer_id": work_transfer_id or None,
            "work_transferred_to": work_admin_username if work_info["exists"] else None,
            "work_tasks_transferred": int(work_info["tasks_completed"]) if work_info["exists"] else 0,
            "work_xp_transferred": int(work_info["xp"]) if work_info["exists"] else 0,
            "app_user_deleted": app_user_deleted,
            "app_credits_deleted": app_credits_deleted,
            "app_pending_checkouts_removed": app_pending_removed,
            "app_invoices_preserved": int(app_info["historical_invoices_preserved_count"]),
            "app_output_dir_deleted": bool(dir_to_remove),
            "app_output_files_deleted": int(app_info["output_files_count"]) if dir_to_remove else 0,
            "sessions_revoked": sessions_revoked,
            "vault_keys_removed": vault_keys_removed,
            "vault_staged_keys_removed": staged_keys_removed,
        }
        _append_audit_log_unlocked(
            "ACCOUNT_PERMANENT_DELETE",
            audit_mod,
            target_summary,
            True,
            affected_modules=affected_modules,
            details=details,
        )

        msg = (
            f"Akun `{uname}` berhasil dihapus permanen secara atomik "
            f"(modul: {', '.join(f'/{m}' for m in affected_modules) or '-'}). "
            f"Sesi diputus: **{sessions_revoked['total']}**."
        )
        if bank_info["exists"] and bank_transfer_rp > 0:
            msg += f" Dana {_format_rp_simple(bank_transfer_rp)} dialihkan ke Kas Admin `{bank_admin_username}` ({bank_transfer_id})."
        if closed_td_ids:
            msg += f" {len(closed_td_ids)} kontrak deposito berjangka ditutup otomatis."
        if work_info["exists"]:
            msg += f" Data /work dialihkan ke `{work_admin_username}` ({work_transfer_id})."
        return True, msg, details

class VaultBackupLocked(Exception):
    """A current Vault session or Master Password is required."""


def audit_vault_backup(action: str, success: bool, code: str, *, required: bool = False) -> None:
    _append_audit_log_unlocked(
        action, "vault", "Backup Vault", success, details={"code": code}, required=required
    )


def _restore_journal_path() -> Path:
    return Path(VAULT_PATH).with_name(".dev_vault_restore.json")


def _restore_generation_path() -> Path:
    return Path(VAULT_PATH).with_name(".dev_vault_restore_generation")


def _restore_generation_unlocked() -> Optional[str]:
    try:
        return _restore_generation_path().read_text(encoding="ascii")
    except FileNotFoundError:
        return None


def _restore_paths() -> dict:
    return {
        "vault": VAULT_PATH,
        "inbox": VAULT_INBOX_PATH,
        "inbox_public_key": VAULT_INBOX_PUBKEY_PATH,
        "generation": str(_restore_generation_path()),
    }


def _read_optional_bytes(path: str) -> Optional[bytes]:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


def _audit_restore_result(transaction_id: str, success: bool, code: str) -> None:
    with _audit_file_lock:
        active = Path(_get_audit_log_path())
        paths = ([active] if active.exists() else []) + _audit_archives(active)
        for path in paths:
            open_log = gzip.open if path.suffix == ".gz" else open
            with open_log(path, "rt", encoding="utf-8", errors="replace") as audit_file:
                for line in audit_file:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(entry, dict) or entry.get("action") != "VAULT_BACKUP_RESTORE":
                        continue
                    details = entry.get("details")
                    if isinstance(details, dict) and details.get("transaction_id") == transaction_id:
                        return
        _append_audit_log_unlocked(
            "VAULT_BACKUP_RESTORE", "vault", "Backup Vault", success,
            details={"code": code, "transaction_id": transaction_id}, required=True,
        )


def _recover_vault_restore_unlocked(*, interrupted: bool = True) -> None:
    """Recover under both Vault locks before allowing readers or writers to proceed."""
    path = _restore_journal_path()
    try:
        journal = json.loads(path.read_bytes())
    except FileNotFoundError:
        return
    if not isinstance(journal, dict) or journal.get("version") != 1:
        raise RuntimeError("Invalid Vault restore journal")
    transaction_id = journal["transaction_id"]
    if not isinstance(transaction_id, str) or re.fullmatch(r"[0-9a-f]{32}", transaction_id) is None:
        raise RuntimeError("Invalid Vault restore transaction ID")
    phase = journal["phase"]
    if phase == "prepared":
        originals = journal["originals"]
        rollback = {}
        for name, target in _restore_paths().items():
            saved = originals[name]
            original = None if saved is None else base64.b64decode(saved, validate=True)
            if _read_optional_bytes(target) != original:
                rollback[target] = original
        if rollback:
            _commit_files_atomically(rollback)
        if interrupted:
            _audit_restore_result(transaction_id, False, "INTERRUPTED")
    elif phase == "committed":
        _audit_restore_result(transaction_id, True, "OK")
    else:
        raise RuntimeError("Invalid Vault restore phase")
    path.unlink()


@contextmanager
def _vault_state_lock(*, lock_bank: bool = False, lock_work: bool = False, lock_app: bool = False):
    while True:
        with ExitStack() as stack:
            if lock_bank:
                stack.enter_context(_bank_file_lock)
            if lock_work:
                stack.enter_context(_work_file_lock)
            if lock_app:
                stack.enter_context(get_process_file_lock(APP_USERS_PATH + ".lock"))
            stack.enter_context(_vault_lock)
            if not _account_deletion_pending():
                if _restore_journal_path().exists():
                    with _inbox_lock:
                        _recover_vault_restore_unlocked()
                yield
                return
        # Pemulihan mengambil kembali lock lintas modul dalam urutan DAG.
        recover_pending_account_deletion()


def _backup_hex(value, *, size: Optional[int] = None) -> bytes:
    if not isinstance(value, str) or len(value) % 2:
        raise InvalidBackup()
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        raise InvalidBackup() from None
    if len(raw) * 2 != len(value) or (size is not None and len(raw) != size):
        raise InvalidBackup()
    return raw


def _validate_backup_slot(slot: dict) -> None:
    if not isinstance(slot, dict) or slot.get("kdf") != "pbkdf2-sha256":
        raise InvalidBackup()
    iterations = slot.get("iterations", _VAULT_KDF_ITERATIONS)
    if type(iterations) is not int or iterations != _VAULT_KDF_ITERATIONS:
        raise InvalidBackup()
    for field, size in (("salt", 16), ("nonce", 16), ("ct", 64), ("mac", 32)):
        _backup_hex(slot.get(field), size=size)


def _backup_payload(dek: bytes, envelope: dict) -> dict:
    if not isinstance(envelope, dict) or type(envelope.get("version")) is not int or envelope["version"] != 1:
        raise InvalidBackup()
    _validate_backup_slot(envelope.get("master_slot"))
    _validate_backup_slot(envelope.get("recovery_slot"))
    blob = envelope.get("payload")
    if not isinstance(blob, dict):
        raise InvalidBackup()
    _backup_hex(blob.get("nonce"), size=16)
    _backup_hex(blob.get("mac"), size=32)
    raw = _aead_decrypt(dek, blob, aad=_PAYLOAD_AAD)
    if raw is None:
        raise InvalidBackup()
    payload = read_json_object(raw)
    entries = payload.get("entries")
    if not isinstance(entries, dict) or any(
        not key or not isinstance(entry, dict) or not isinstance(entry.get("password"), str)
        for key, entry in entries.items()
    ):
        raise InvalidBackup()
    return payload


def _backup_archive_data_unlocked(dek: bytes, envelope: dict) -> dict:
    payload = _backup_payload(dek, envelope)
    raw_inbox = _read_optional_bytes(VAULT_INBOX_PATH)
    inbox = None if raw_inbox is None else read_json_object(raw_inbox)
    legacy = None
    records = []
    if inbox is not None:
        version = inbox.get("version")
        if type(version) is int and version == 1 and isinstance(inbox.get("blob"), dict):
            legacy = inbox["blob"]
        elif type(version) is int and version == 2 and isinstance(inbox.get("records"), list):
            records = inbox["records"]
            legacy = inbox.get("legacy_v1_blob")
            if "legacy_v1_blob" in inbox and not isinstance(legacy, dict):
                raise InvalidBackup()
        else:
            raise InvalidBackup()

    if legacy is not None:
        legacy_key = _read_optional_bytes(VAULT_INBOX_KEY_PATH)
        if legacy_key is None:
            raise InvalidBackup()
        try:
            key_text = legacy_key.decode("ascii").strip()
        except UnicodeError:
            raise InvalidBackup() from None
        raw = _aead_decrypt(_backup_hex(key_text, size=64), legacy, aad=_INBOX_AAD)
        if raw is None:
            raise InvalidBackup()
        legacy_items = read_json_object(raw).get("items")
        if not isinstance(legacy_items, dict):
            raise InvalidBackup()
        for key, item in legacy_items.items():
            if not key or not isinstance(item, dict) or not isinstance(item.get("password"), str):
                raise InvalidBackup()
            if item["password"]:
                entry = payload["entries"].get(key, {})
                payload["entries"][key] = {
                    "password": item["password"],
                    "note": str(entry.get("note") or ""),
                    "updated_at": item.get("captured_at") or datetime.now().isoformat(timespec="seconds"),
                }

    envelope = dict(envelope)
    if _extract_inbox_keypair(payload) is None:
        if records or "inbox_keypair" in payload:
            raise InvalidBackup()
        priv, pub = _x25519_generate_keypair()
        payload["inbox_keypair"] = _inbox_keypair_data(priv, pub, datetime.now().isoformat(timespec="seconds"))
        envelope["payload"] = _encrypt_payload(dek, payload)
    elif legacy is not None:
        envelope["payload"] = _encrypt_payload(dek, payload)

    inbox = {"version": 2, "alg": _INBOX_ALG, "records": records} if records else None
    return {"vault": envelope, "inbox": inbox, "dek": dek.hex()}


def _validate_backup_contents(data: dict) -> tuple[bytes, int]:
    if data.keys() != {"vault", "inbox", "dek"}:
        raise InvalidBackup()
    dek = _backup_hex(data["dek"], size=64)
    payload = _backup_payload(dek, data["vault"])
    pair = _extract_inbox_keypair(payload)
    if pair is None:
        raise InvalidBackup()
    priv, pub = pair
    keys = set(payload["entries"])
    inbox = data["inbox"]
    if inbox is not None:
        if (
            not isinstance(inbox, dict)
            or inbox.keys() != {"version", "alg", "records"}
            or type(inbox["version"]) is not int
            or inbox["version"] != 2
            or inbox["alg"] != _INBOX_ALG
            or not isinstance(inbox["records"], list)
            or len(inbox["records"]) > _INBOX_MAX_RECORDS
        ):
            raise InvalidBackup()
        for record in inbox["records"]:
            opened = _open_inbox_record(priv, pub, record)
            if (
                opened is None
                or not isinstance(opened.get("key"), str)
                or not opened["key"].strip()
                or not isinstance(opened.get("password"), str)
                or not opened["password"]
            ):
                raise InvalidBackup()
            keys.add(opened["key"].strip())
    return pub, len(keys)


def export_vault_backup(password: str, token: str = "", master_password: str = "") -> bytes:
    password_bytes(password)
    with _vault_state_lock(), _inbox_lock:
        envelope = _load_vault_file_unlocked()
        dek = _require_dek_unlocked(token)
        if dek is None and envelope is not None and master_password:
            dek = _unwrap_dek(envelope.get("master_slot"), master_password, _MASTER_DOMAIN)
        if dek is None:
            raise VaultBackupLocked()
        data = _backup_archive_data_unlocked(dek, envelope)
    _validate_backup_contents(data)
    return encode_backup(data, password)


def preview_vault_backup(archive: bytes, password: str) -> dict:
    created_at, data = decode_backup(archive, password)
    _, count = _validate_backup_contents(data)
    return {"valid": True, "created_at": created_at, "entry_count": count}


def restore_vault_backup(archive: bytes, password: str, token: str = "") -> dict:
    created_at, data = decode_backup(archive, password)
    pub, count = _validate_backup_contents(data)
    with _vault_state_lock(), _inbox_lock:
        if os.path.lexists(VAULT_PATH) and _require_dek_unlocked(token) is None:
            raise VaultBackupLocked()
        transaction_id = secrets.token_hex(16)
        targets = _restore_paths()
        journal_path = str(_restore_journal_path())
        journal = {"version": 1, "transaction_id": transaction_id}
        originals = {}
        for name, target in targets.items():
            original = _read_optional_bytes(target)
            originals[name] = None if original is None else base64.b64encode(original).decode("ascii")

        file_writes = {
            targets["vault"]: _serialize_json_bytes(data["vault"]),
            targets["inbox"]: None if data["inbox"] is None else _serialize_json_bytes(data["inbox"]),
            targets["inbox_public_key"]: _serialize_json_bytes(_inbox_pubkey_data(pub)),
            targets["generation"]: transaction_id.encode("ascii"),
        }
        _write_json_atomic(journal_path, {**journal, "phase": "prepared", "originals": originals})
        try:
            _commit_files_atomically(file_writes)
            _write_json_atomic(journal_path, {**journal, "phase": "committed"})
        except Exception:
            _recover_vault_restore_unlocked(interrupted=False)
            raise

        _vault_sessions.clear()
        try:
            _recover_vault_restore_unlocked()
        except Exception:
            _logger.exception("Gagal menyelesaikan audit restore Vault yang sudah di-commit")
    return {"valid": True, "created_at": created_at, "entry_count": count}
