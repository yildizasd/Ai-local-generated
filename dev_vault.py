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
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from config import DATA_FOLDER

VAULT_PATH = os.path.join(DATA_FOLDER, "dev_vault.enc.json")
VAULT_INBOX_PATH = os.path.join(DATA_FOLDER, "dev_vault_inbox.enc.json")
VAULT_INBOX_KEY_PATH = os.path.join(DATA_FOLDER, ".dev_vault_inbox.key")
APP_USERS_PATH = os.path.join(DATA_FOLDER, "users.json")
APP_SESSIONS_PATH = os.path.join(DATA_FOLDER, "sessions.json")
BANK_USERS_PATH = os.path.join(DATA_FOLDER, "bank_users.json")
BANK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "bank_sessions.json")
WORK_USERS_PATH = os.path.join(DATA_FOLDER, "work_users.json")
WORK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "work_sessions.json")

_VAULT_KDF_ITERATIONS = 300_000
_APP_PBKDF2_ITERATIONS = 200_000   # harus sama persis dengan auth.py
_BANK_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan bank_service.py
_WORK_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan work_service.py
AUTO_LOCK_SECONDS = 600            # 10 menit auto-lock

_MASTER_DOMAIN = b"ci-vault-master-v1"
_RECOVERY_DOMAIN = b"ci-vault-recovery-v1"
_PAYLOAD_AAD = b"ci-vault-payload-v1"
_INBOX_AAD = b"ci-vault-inbox-v1"
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # tanpa 0/O/1/I

_vault_lock = threading.RLock()
_vault_sessions: Dict[str, dict] = {}


# ═══════════════════════════════════════════════════════════════
# UTILITAS FILE ATOMIK & KRIPTOGRAFI ZERO-KNOWLEDGE
# ═══════════════════════════════════════════════════════════════

def _write_json_atomic(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path) or DATA_FOLDER, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _read_json_safe(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else default
    except Exception:
        return default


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
# ENCRYPTED STAGING INBOX (AUTO-SYNC DARI /app & /bank)
# ═══════════════════════════════════════════════════════════════

def _get_or_create_inbox_key_unlocked() -> bytes:
    if os.path.exists(VAULT_INBOX_KEY_PATH):
        try:
            with open(VAULT_INBOX_KEY_PATH, "r", encoding="utf-8") as f:
                raw_hex = f.read().strip()
            key = bytes.fromhex(raw_hex)
            if len(key) == 64:
                return key
        except Exception:
            pass
    key = secrets.token_bytes(64)
    os.makedirs(os.path.dirname(VAULT_INBOX_KEY_PATH) or DATA_FOLDER, exist_ok=True)
    tmp_path = VAULT_INBOX_KEY_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(key.hex())
    os.replace(tmp_path, VAULT_INBOX_KEY_PATH)
    return key


def stage_credential(portal: str, username: str, password: str) -> bool:
    """Simpan sementara kredensial terverifikasi secara terenkripsi (fail-safe)."""
    try:
        p = str(portal or "").strip().lower()
        uname = str(username or "").strip().lower()
        pw = str(password or "")
        if p not in ("app", "bank", "work") or not uname or not pw:
            return False

        with _vault_lock:
            inbox_key = _get_or_create_inbox_key_unlocked()
            items: Dict[str, dict] = {}
            if os.path.exists(VAULT_INBOX_PATH):
                raw_env = _read_json_safe(VAULT_INBOX_PATH, {})
                pt = _aead_decrypt(inbox_key, raw_env.get("blob", {}), aad=_INBOX_AAD)
                if pt is not None:
                    try:
                        parsed = json.loads(pt.decode("utf-8"))
                        if isinstance(parsed, dict) and isinstance(parsed.get("items"), dict):
                            items = parsed["items"]
                    except Exception:
                        items = {}

            items[f"{p}:{uname}"] = {
                "password": pw,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
            }
            blob = _aead_encrypt(
                inbox_key,
                json.dumps({"items": items}, ensure_ascii=False).encode("utf-8"),
                aad=_INBOX_AAD,
            )
            _write_json_atomic(VAULT_INBOX_PATH, {"version": 1, "blob": blob})
        return True
    except Exception:
        return False


def _absorb_staged_credentials_unlocked(dek64: bytes, envelope: dict, payload: dict) -> int:
    if not os.path.exists(VAULT_INBOX_PATH) or not os.path.exists(VAULT_INBOX_KEY_PATH):
        return 0
    try:
        with open(VAULT_INBOX_KEY_PATH, "r", encoding="utf-8") as f:
            inbox_key = bytes.fromhex(f.read().strip())
        if len(inbox_key) != 64:
            return 0
        raw_env = _read_json_safe(VAULT_INBOX_PATH, {})
        pt = _aead_decrypt(inbox_key, raw_env.get("blob", {}), aad=_INBOX_AAD)
        if pt is None:
            return 0
        parsed = json.loads(pt.decode("utf-8"))
        items = parsed.get("items", {}) if isinstance(parsed, dict) else {}
        if not isinstance(items, dict):
            return 0
    except Exception:
        return 0

    entries = payload.setdefault("entries", {})
    absorbed = 0
    now_iso = datetime.now().isoformat(timespec="seconds")
    for key, meta in items.items():
        if not isinstance(meta, dict):
            continue
        pw = str(meta.get("password") or "")
        if not pw:
            continue
        existing = entries.get(key) if isinstance(entries.get(key), dict) else {}
        entries[key] = {
            "password": pw,
            "note": str(existing.get("note") or ""),
            "updated_at": str(meta.get("captured_at") or now_iso),
        }
        absorbed += 1

    if absorbed > 0:
        _save_entries_unlocked(dek64, envelope, payload)
    try:
        os.remove(VAULT_INBOX_PATH)
    except OSError:
        pass
    return absorbed


# ═══════════════════════════════════════════════════════════════
# MANAJEMEN SESI RAM & SIKLUS HIDUP BRANKAS
# ═══════════════════════════════════════════════════════════════

def vault_exists() -> bool:
    return os.path.exists(VAULT_PATH)


def _prune_sessions_unlocked() -> None:
    now_mono = time.monotonic()
    expired = [
        tok for tok, meta in _vault_sessions.items()
        if (now_mono - float(meta.get("last_activity", 0.0))) > AUTO_LOCK_SECONDS
    ]
    for tok in expired:
        _vault_sessions.pop(tok, None)


def _create_vault_session_unlocked(dek64: bytes) -> str:
    _prune_sessions_unlocked()
    token = secrets.token_urlsafe(32)
    _vault_sessions[token] = {
        "dek": bytes(dek64),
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
    with _vault_lock:
        return _require_dek_unlocked(vault_token) is not None


def get_session_remaining_seconds(vault_token: Optional[str]) -> int:
    with _vault_lock:
        _prune_sessions_unlocked()
        meta = _vault_sessions.get(vault_token or "")
        if not isinstance(meta, dict):
            return 0
        elapsed = time.monotonic() - float(meta.get("last_activity", 0.0))
        return max(0, int(AUTO_LOCK_SECONDS - elapsed))


def lock_vault(vault_token: Optional[str]) -> None:
    with _vault_lock:
        if vault_token:
            _vault_sessions.pop(vault_token, None)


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
        return False, "Master Password minimal 8 karakter.", None, None
    if master_password != confirm_password:
        return False, "Konfirmasi Master Password tidak cocok.", None, None

    with _vault_lock:
        if vault_exists():
            return False, "Brankas sudah diinisialisasi. Silakan buka menggunakan Master Password.", None, None

        dek = secrets.token_bytes(64)
        recovery_key = _generate_recovery_key()
        now_iso = datetime.now().isoformat(timespec="seconds")
        initial_payload = {"entries": {}}
        envelope = {
            "version": 1,
            "created_at": now_iso,
            "updated_at": now_iso,
            "master_slot": _wrap_dek(dek, master_password, _MASTER_DOMAIN),
            "recovery_slot": _wrap_dek(dek, recovery_key, _RECOVERY_DOMAIN),
            "payload": _encrypt_payload(dek, initial_payload),
        }
        _write_json_atomic(VAULT_PATH, envelope)
        _absorb_staged_credentials_unlocked(dek, envelope, initial_payload)
        token = _create_vault_session_unlocked(dek)

    return (
        True,
        "Brankas pribadi berhasil dibuat! Segera simpan **Recovery Key** di tempat aman.",
        token,
        recovery_key,
    )


def unlock_vault(master_password: str) -> Tuple[bool, str, Optional[str]]:
    if not master_password:
        return False, "Masukkan Master Password terlebih dahulu.", None

    with _vault_lock:
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas belum dibuat atau rusak.", None
        dek = _unwrap_dek(envelope.get("master_slot", {}), master_password, _MASTER_DOMAIN)
        if dek is None:
            return False, "Master Password salah.", None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            return False, "Integritas file brankas gagal diverifikasi.", None
        _absorb_staged_credentials_unlocked(dek, envelope, payload)
        token = _create_vault_session_unlocked(dek)

    return True, "Brankas berhasil dibuka.", token


def recover_vault_with_key(
    recovery_key: str,
    new_master_password: str,
    confirm_password: str,
    rotate_recovery_key: bool = True,
) -> Tuple[bool, str, Optional[str], Optional[str]]:
    norm_key = _normalize_recovery_key(recovery_key)
    if not norm_key:
        return False, "Format Recovery Key tidak valid (contoh: CLST-XXXX-XXXX-XXXX-XXXX).", None, None
    if not new_master_password or len(new_master_password) < 8:
        return False, "Master Password baru minimal 8 karakter.", None, None
    if new_master_password != confirm_password:
        return False, "Konfirmasi Master Password baru tidak cocok.", None

    with _vault_lock:
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas tidak ditemukan.", None, None
        dek = _unwrap_dek(envelope.get("recovery_slot", {}), norm_key, _RECOVERY_DOMAIN)
        if dek is None:
            return False, "Recovery Key salah atau tidak cocok dengan brankas ini.", None, None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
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

    with _vault_lock:
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED"
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas tidak ditemukan."
        dek = _unwrap_dek(envelope.get("master_slot", {}), current_pw or "", _MASTER_DOMAIN)
        if dek is None:
            return False, "Master Password saat ini salah."
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            return False, "Integritas data brankas gagal diverifikasi."

        envelope["master_slot"] = _wrap_dek(dek, new_pw, _MASTER_DOMAIN)
        envelope["payload"] = _encrypt_payload(dek, payload)
        envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _write_json_atomic(VAULT_PATH, envelope)

    return True, "Master Password berhasil diperbarui dan file brankas telah dienkripsi ulang."


def regenerate_recovery_key(
    vault_token: Optional[str],
    current_master_pw: str,
) -> Tuple[bool, str, Optional[str]]:
    with _vault_lock:
        if _require_dek_unlocked(vault_token) is None:
            return False, "LOCKED", None
        envelope = _load_vault_file_unlocked()
        if envelope is None:
            return False, "File brankas tidak ditemukan.", None
        dek = _unwrap_dek(envelope.get("master_slot", {}), current_master_pw or "", _MASTER_DOMAIN)
        if dek is None:
            return False, "Master Password salah.", None
        payload = _decrypt_payload(dek, envelope.get("payload", {}))
        if payload is None:
            return False, "Integritas data brankas gagal diverifikasi.", None

        new_key = _generate_recovery_key()
        envelope["recovery_slot"] = _wrap_dek(dek, new_key, _RECOVERY_DOMAIN)
        envelope["payload"] = _encrypt_payload(dek, payload)
        envelope["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _write_json_atomic(VAULT_PATH, envelope)

    return True, "Recovery Key baru berhasil dibuat. Recovery Key lama tidak lagi berlaku.", new_key


def emergency_reset_vault(confirm_phrase: str) -> Tuple[bool, str]:
    if str(confirm_phrase or "").strip().upper() != "RESET BRANKAS":
        return False, "Ketik tepat `RESET BRANKAS` untuk mengonfirmasi penghapusan file brankas."

    with _vault_lock:
        _vault_sessions.clear()
        if os.path.exists(VAULT_PATH):
            os.remove(VAULT_PATH)
        if os.path.exists(VAULT_INBOX_PATH):
            os.remove(VAULT_INBOX_PATH)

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
    for uname, rec in work_users.items():
        if not isinstance(rec, dict):
            continue
        work_items.append({
            "key": f"work:{uname}",
            "portal": "work",
            "portal_label": "Work Hub (/work)",
            "username": str(rec.get("username", uname)),
            "role_tier": "ADMIN WORK",
            "meta": "Admin Portal Kerja",
            "created_at": str(rec.get("created_at", "")),
            "_sort_group": 0,
        })
    work_items.sort(key=lambda x: x["username"])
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
    with _vault_lock:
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
    unrecorded_count = max(0, len(live) - recorded_count)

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
            "has_password": bool(saved_pw),
            "password": saved_pw,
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


def get_vault_entry(vault_token: Optional[str], account_key: str) -> Tuple[bool, str, dict]:
    with _vault_lock:
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED", {}
        _, payload = _load_entries_unlocked(dek)
        if payload is None:
            return False, "Integritas brankas gagal diverifikasi.", {}
        ent = payload.get("entries", {}).get(account_key or "")
        if not isinstance(ent, dict):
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
) -> Tuple[bool, str]:
    key = (account_key or "").strip()
    if not key:
        return False, "Pilih akun terlebih dahulu."

    with _vault_lock:
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED"
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi."
        payload.setdefault("entries", {})[key] = {
            "password": str(password or ""),
            "note": str(note or "").strip()[:240],
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_entries_unlocked(dek, envelope, payload)

    return True, f"Catatan kredensial untuk `{key}` berhasil disimpan terenkripsi di brankas."


def delete_credential_note(vault_token: Optional[str], account_key: str) -> Tuple[bool, str]:
    key = (account_key or "").strip()
    if not key:
        return False, "Pilih akun terlebih dahulu."

    with _vault_lock:
        dek = _require_dek_unlocked(vault_token)
        if dek is None:
            return False, "LOCKED"
        envelope, payload = _load_entries_unlocked(dek)
        if envelope is None or payload is None:
            return False, "Integritas brankas gagal diverifikasi."
        removed = payload.get("entries", {}).pop(key, None)
        if removed is None:
            return False, f"Belum ada catatan brankas untuk `{key}`."
        _save_entries_unlocked(dek, envelope, payload)

    return True, f"Catatan kredensial untuk `{key}` telah dihapus dari brankas (akun asli tetap aman)."


# ═══════════════════════════════════════════════════════════════
# RESET PASSWORD AKUN /app ATAU /bank + CABUT SESI LAMA
# ═══════════════════════════════════════════════════════════════

def _revoke_sessions_in_file(path: str, username: str) -> int:
    if not os.path.exists(path):
        return 0
    raw = _read_json_safe(path, {})
    if not raw:
        return 0

    uname = username.strip().lower()
    sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
    tokens_to_drop = [
        tok for tok, meta in sessions.items()
        if isinstance(meta, dict) and str(meta.get("username", "")).strip().lower() == uname
    ]
    for tok in tokens_to_drop:
        sessions.pop(tok, None)

    vaults = raw.get("vaults") if isinstance(raw.get("vaults"), dict) else {}
    for vid, vault in list(vaults.items()):
        if not isinstance(vault, dict):
            vaults.pop(vid, None)
            continue
        accounts = vault.get("accounts")
        if isinstance(accounts, dict):
            accounts.pop(uname, None)
            for acc_u, acc_tok in list(accounts.items()):
                if acc_tok in tokens_to_drop:
                    accounts.pop(acc_u, None)

        # Format vault /app (last_active_app / last_active_bank)
        remaining = list(accounts.keys()) if isinstance(accounts, dict) else []
        for k in ("last_active_app", "last_active_bank"):
            if vault.get(k) == uname:
                vault[k] = remaining[0] if remaining else ""

        # Format vault /bank (last_active dict)
        last_active = vault.get("last_active")
        if isinstance(last_active, dict):
            for p_key, p_val in list(last_active.items()):
                if p_val == uname:
                    if remaining:
                        last_active[p_key] = remaining[0]
                    else:
                        last_active.pop(p_key, None)

        if not accounts:
            vaults.pop(vid, None)

    _write_json_atomic(path, raw)
    return len(tokens_to_drop)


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

    with _vault_lock:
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
            return False, f"Akun `{key}` tidak ditemukan pada file autentikasi."

        salt_hex, hash_hex = _hash_auth_password(new_password, iterations)
        users_map[uname]["password_salt"] = salt_hex
        users_map[uname]["password_hash"] = hash_hex
        _write_json_atomic(users_path, users_data)

        revoked = _revoke_sessions_in_file(sessions_path, uname)

        prev_entry = payload.get("entries", {}).get(key) or {}
        final_note = str(prev_entry.get("note") or "") if note is None else str(note).strip()[:240]
        payload.setdefault("entries", {})[key] = {
            "password": new_password,
            "note": final_note,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_entries_unlocked(dek, envelope, payload)

    if portal == "app":
        return (
            True,
            f"Password akun `{key}` berhasil direset & disimpan ke brankas! "
            f"Sesi terhapus di disk: **{revoked}**. "
            "*(Jika server `main.py` sedang berjalan, restart agar sesi `/app` lama di RAM langsung keluar.)*",
        )
    return (
        True,
        f"Password akun `{key}` berhasil direset & disimpan ke brankas! "
        f"Sesi lama langsung dicabut: **{revoked}**.",
    )
