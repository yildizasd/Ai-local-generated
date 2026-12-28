"""
auth.py: autentikasi akun lokal, hash password, manajemen sesi, folder output per user,
dan masa aktif langganan (auto-downgrade ke free saat kedaluwarsa).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import gradio as gr

from config import DATA_FOLDER, USERS_FOLDER, USERS_PATH
from file_lock import DynamicCrossProcessRLock, write_json_atomic
from numeric_input import parse_whole_number
from settings_store import ALLOWED_DURATIONS, PAID_TIERS, TIER_RANK, get_settings, get_tier_config

SESSIONS_PATH = os.path.join(DATA_FOLDER, "sessions.json")
BROWSER_SECRET_PATH = os.path.join(DATA_FOLDER, ".browser_state_secret")
SESSION_TTL_DAYS = 30

_users_lock = DynamicCrossProcessRLock(lambda: USERS_PATH + ".lock")
# Share the App file lock with Vault session writers so a cached snapshot
# cannot restore tokens removed in the paired Vault process.
_sessions_lock = _users_lock
_sessions: Dict[str, dict] = {}
_vaults: Dict[str, dict] = {}
_sessions_loaded = False
_sessions_file_sig: Optional[Tuple[int, int]] = None

VALID_USER_TIERS = ("free", "pro", "ultra")
_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,23}$")
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_PBKDF2_ITERATIONS = 200_000


def _normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def _validate_username(username: str) -> Tuple[bool, str]:
    uname = _normalize_username(username)
    if not _USERNAME_RE.match(uname):
        return False, "Username 3–24 karakter: huruf kecil, angka, '_' atau '-', diawali huruf/angka."
    if uname in _RESERVED_NAMES:
        return False, "Username tersebut tidak dapat digunakan."
    return True, uname


def _validate_password(password: str, confirm_password: str) -> Tuple[bool, str]:
    if not password or len(password) < 6:
        return False, "Password minimal 6 karakter."
    if password != confirm_password:
        return False, "Konfirmasi password tidak cocok."
    return True, ""


def _hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return salt.hex(), digest.hex()


def _verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    try:
        _, computed_hex = _hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(computed_hex, expected_hash_hex)
    except Exception:
        return False


def _load_users_unlocked() -> dict:
    if not os.path.exists(USERS_PATH):
        return {"users": {}}
    try:
        with open(USERS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
            return {"users": {}}
        return data
    except Exception:
        return {"users": {}}


def _save_users_unlocked(data: dict) -> None:
    write_json_atomic(USERS_PATH, data)


def _has_admin_unlocked(data: dict) -> bool:
    return any(u.get("role") == "admin" for u in data.get("users", {}).values())


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts))
    except Exception:
        return None


def _expire_record_unlocked(record: dict, now: datetime) -> Optional[str]:
    """
    Periksa apakah langganan record sudah lewat tier_expires_at.
    Jika expired, ubah ke free dan kembalikan old_tier.
    """
    if record.get("role") == "admin":
        return None
    tier = str(record.get("tier", "free")).lower()
    if tier == "free":
        return None

    exp_dt = _parse_iso(record.get("tier_expires_at"))
    if exp_dt is not None and now >= exp_dt:
        old_tier = tier
        record["tier"] = "free"
        record["tier_expires_at"] = None
        record["last_expired_from"] = old_tier
        record["last_expired_at"] = now.isoformat(timespec="seconds")
        return old_tier
    return None


def _sync_expired_credits(expired_events: List[Tuple[str, str]]) -> None:
    """Dipanggil di luar _users_lock untuk menghindari nested lock."""
    if not expired_events:
        return
    from credit_system import adjust_daily_for_tier_change

    for uname, old_tier in expired_events:
        adjust_daily_for_tier_change(uname, old_tier, "free")


def get_user_output_dir(username: str) -> str:
    """Kembalikan path aman folder output milik user (mencegah path traversal)."""
    uname = _normalize_username(username)
    if not _USERNAME_RE.match(uname) or uname in _RESERVED_NAMES:
        raise ValueError("Username tidak valid untuk folder output.")

    base = Path(USERS_FOLDER).resolve()
    target = (base / uname).resolve()
    if target.parent != base:
        raise ValueError("Path folder user tidak valid.")
    return str(target)


def ensure_user_output_dir(username: str) -> str:
    path = get_user_output_dir(username)
    os.makedirs(path, exist_ok=True)
    return path


def get_browser_state_secret() -> str:
    """Kembalikan secret persisten lokal untuk enkripsi gr.BrowserState."""
    os.makedirs(DATA_FOLDER, exist_ok=True)
    if os.path.exists(BROWSER_SECRET_PATH):
        try:
            with open(BROWSER_SECRET_PATH, "r", encoding="utf-8") as f:
                secret = f.read().strip()
            if len(secret) >= 16:
                return secret
        except Exception:
            pass

    secret = secrets.token_urlsafe(32)
    tmp_path = BROWSER_SECRET_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(secret)
    os.replace(tmp_path, BROWSER_SECRET_PATH)
    return secret


def _get_sessions_file_sig_unlocked() -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(SESSIONS_PATH)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _save_sessions_unlocked() -> None:
    global _sessions_loaded, _sessions_file_sig
    write_json_atomic(SESSIONS_PATH, {"sessions": _sessions, "vaults": _vaults})
    _sessions_file_sig = _get_sessions_file_sig_unlocked()
    _sessions_loaded = True


def _prune_vaults_unlocked() -> bool:
    changed = False
    for vid in list(_vaults.keys()):
        vault = _vaults.get(vid)
        if not isinstance(vault, dict):
            _vaults.pop(vid, None)
            changed = True
            continue
        accounts = vault.get("accounts")
        if not isinstance(accounts, dict):
            _vaults.pop(vid, None)
            changed = True
            continue
        for uname in list(accounts.keys()):
            tok = accounts.get(uname)
            if not isinstance(tok, str) or tok not in _sessions:
                accounts.pop(uname, None)
                changed = True
        for key in ("last_active_app", "last_active_bank"):
            last_u = vault.get(key, "")
            if last_u and last_u not in accounts:
                vault[key] = ""
                changed = True
        if not accounts:
            _vaults.pop(vid, None)
            changed = True
    return changed


def _prune_expired_sessions_unlocked(now: Optional[datetime] = None) -> bool:
    cur = now or datetime.now()
    expired_keys = []
    for token, sess in list(_sessions.items()):
        if not isinstance(sess, dict) or not sess.get("username"):
            expired_keys.append(token)
            continue
        exp_dt = _parse_iso(sess.get("expires_at"))
        if exp_dt is not None and cur >= exp_dt:
            expired_keys.append(token)
    for token in expired_keys:
        _sessions.pop(token, None)
    vaults_changed = _prune_vaults_unlocked()
    return bool(expired_keys) or vaults_changed


def _ensure_sessions_loaded_unlocked() -> None:
    global _sessions_loaded, _sessions_file_sig
    cur_sig = _get_sessions_file_sig_unlocked()
    if _sessions_loaded and cur_sig == _sessions_file_sig:
        return
    if cur_sig is None:
        if _sessions_file_sig is not None:
            _sessions.clear()
            _vaults.clear()
        _sessions_file_sig = None
        _sessions_loaded = True
        return
    try:
        with open(SESSIONS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        loaded_sessions = raw.get("sessions", raw) if isinstance(raw, dict) else {}
        _sessions.clear()
        if isinstance(loaded_sessions, dict):
            for token, sess in loaded_sessions.items():
                if isinstance(token, str) and isinstance(sess, dict) and sess.get("username"):
                    _sessions[token] = sess
        loaded_vaults = raw.get("vaults", {}) if isinstance(raw, dict) else {}
        _vaults.clear()
        if isinstance(loaded_vaults, dict):
            for vid, v in loaded_vaults.items():
                if isinstance(vid, str) and vid.startswith("VLT-") and isinstance(v, dict):
                    _vaults[vid] = {
                        "accounts": dict(v.get("accounts", {})) if isinstance(v.get("accounts"), dict) else {},
                        "last_active_app": str(v.get("last_active_app", "") or ""),
                        "last_active_bank": str(v.get("last_active_bank", "") or ""),
                        "updated_at": str(v.get("updated_at", "") or ""),
                    }
        _sessions_file_sig = cur_sig
        _sessions_loaded = True
        if _prune_expired_sessions_unlocked():
            _save_sessions_unlocked()
    except Exception:
        _sessions.clear()
        _vaults.clear()
        _sessions_file_sig = cur_sig
        _sessions_loaded = True


def _create_session(username: str, role: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now()
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        _prune_expired_sessions_unlocked(now)
        _sessions[token] = {
            "username": username,
            "created_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(days=SESSION_TTL_DAYS)).isoformat(timespec="seconds"),
            "unlimited_mode": (role == "admin"),
        }
        _save_sessions_unlocked()
    return token


def _sync_to_dev_vault(username: str, password: str) -> None:
    try:
        from dev_vault import stage_credential
        stage_credential("app", username, password)
    except Exception:
        pass


def has_admin() -> bool:
    with _users_lock:
        data = _load_users_unlocked()
        return _has_admin_unlocked(data)


def setup_first_admin(username: str, password: str, confirm_password: str) -> Tuple[bool, str, Optional[str]]:
    """Buat akun Admin pertama hanya ketika belum ada admin di users.json."""
    ok_u, uname_or_err = _validate_username(username)
    if not ok_u:
        return False, uname_or_err, None

    ok_p, p_err = _validate_password(password, confirm_password)
    if not ok_p:
        return False, p_err, None

    uname = uname_or_err
    with _users_lock:
        data = _load_users_unlocked()
        if _has_admin_unlocked(data):
            return False, "Akun admin sudah dibuat. Silakan login.", None

        salt_hex, hash_hex = _hash_password(password)
        data["users"][uname] = {
            "username": uname,
            "role": "admin",
            "tier": "admin",
            "tier_expires_at": None,
            "pro_trial_used": False,
            "pro_trial_used_at": None,
            "password_salt": salt_hex,
            "password_hash": hash_hex,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_users_unlocked(data)
        token = _create_session(uname, "admin")

    ensure_user_output_dir(uname)
    _sync_to_dev_vault(uname, password)
    return True, "Akun Admin berhasil dibuat!", token


def register_user(username: str, password: str, confirm_password: str) -> Tuple[bool, str]:
    """Daftar akun user baru (role & tier dipaksa dari backend)."""
    settings = get_settings()
    if not settings.get("allow_registration", True):
        return False, "Pendaftaran akun baru sedang ditutup oleh Admin."

    ok_u, uname_or_err = _validate_username(username)
    if not ok_u:
        return False, uname_or_err

    ok_p, p_err = _validate_password(password, confirm_password)
    if not ok_p:
        return False, p_err

    uname = uname_or_err
    default_tier = str(settings.get("default_user_tier", "free")).lower()
    if default_tier not in VALID_USER_TIERS:
        default_tier = "free"

    with _users_lock:
        data = _load_users_unlocked()
        if not _has_admin_unlocked(data):
            return False, "Buat akun Admin pertama terlebih dahulu."
        if uname in data["users"]:
            return False, "Username sudah terdaftar."

        salt_hex, hash_hex = _hash_password(password)
        data["users"][uname] = {
            "username": uname,
            "role": "user",
            "tier": default_tier,
            "pro_trial_used": False,
            "pro_trial_used_at": None,
            "tier_expires_at": None,
            "password_salt": salt_hex,
            "password_hash": hash_hex,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_users_unlocked(data)

    ensure_user_output_dir(uname)
    _sync_to_dev_vault(uname, password)
    return True, f"Akun '{uname}' (tier {default_tier.upper()}) berhasil dibuat. Silakan masuk di tab Masuk."


def register_user_and_login(
    username: str,
    password: str,
    confirm_password: str,
    actor_session_token: Optional[str] = None,
) -> Tuple[bool, str, Optional[str]]:
    """Daftar akun user baru sekaligus buat token sesi aktif (dengan pengecualian Admin saat pendaftaran ditutup)."""
    actor = get_session_user(actor_session_token) if actor_session_token else None
    is_admin_override = bool(actor and actor.get("role") == "admin")

    settings = get_settings()
    if not settings.get("allow_registration", True) and not is_admin_override:
        return False, "Pendaftaran akun baru sedang ditutup oleh Admin.", None

    ok_u, uname_or_err = _validate_username(username)
    if not ok_u:
        return False, uname_or_err, None

    ok_p, p_err = _validate_password(password, confirm_password)
    if not ok_p:
        return False, p_err, None

    uname = uname_or_err
    default_tier = str(settings.get("default_user_tier", "free")).lower()
    if default_tier not in VALID_USER_TIERS:
        default_tier = "free"

    with _users_lock:
        data = _load_users_unlocked()
        if not _has_admin_unlocked(data):
            return False, "Buat akun Admin pertama terlebih dahulu.", None
        if uname in data["users"]:
            return False, "Username sudah terdaftar.", None

        salt_hex, hash_hex = _hash_password(password)
        data["users"][uname] = {
            "username": uname,
            "role": "user",
            "tier": default_tier,
            "pro_trial_used": False,
            "pro_trial_used_at": None,
            "tier_expires_at": None,
            "password_salt": salt_hex,
            "password_hash": hash_hex,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_users_unlocked(data)
        token = _create_session(uname, "user")

    ensure_user_output_dir(uname)
    _sync_to_dev_vault(uname, password)
    return True, f"Akun '{uname}' (tier {default_tier.upper()}) berhasil dibuat.", token


def login_user(username: str, password: str) -> Tuple[bool, str, Optional[str]]:
    uname = _normalize_username(username)
    if not uname or not password:
        return False, "Username dan password wajib diisi.", None

    expired_events: List[Tuple[str, str]] = []
    with _users_lock:
        data = _load_users_unlocked()
        record = data["users"].get(uname)
        if not record or record.get("app_suspended"):
            return False, "Username atau password salah.", None
        if not _verify_password(password, record.get("password_salt", ""), record.get("password_hash", "")):
            return False, "Username atau password salah.", None
        old_tier = _expire_record_unlocked(record, datetime.now())
        if old_tier:
            _save_users_unlocked(data)
            expired_events.append((uname, old_tier))
        role = record.get("role", "user")
        token = _create_session(uname, role)

    _sync_expired_credits(expired_events)
    ensure_user_output_dir(uname)
    _sync_to_dev_vault(uname, password)
    return True, "Login berhasil.", token


def logout_user(session_token: Optional[str]) -> None:
    if not session_token:
        return
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        removed = _sessions.pop(session_token, None)
        vaults_changed = _prune_vaults_unlocked()
        if removed is not None or vaults_changed:
            _save_sessions_unlocked()


# ═══════════════════════════════════════════════════════════════
# MULTI-ACCOUNT BROWSER VAULT
# ═══════════════════════════════════════════════════════════════

def _portal_last_key(portal: str) -> str:
    return "last_active_bank" if str(portal or "").strip().lower() == "bank" else "last_active_app"


def _normalize_vault_id(vault_id: Optional[str]) -> str:
    vid = (vault_id or "").strip() if isinstance(vault_id, str) else ""
    return vid if vid.startswith("VLT-") and len(vid) >= 12 else ""


def attach_session_to_vault(
    vault_id: Optional[str],
    token: str,
    portal: str = "app",
    set_active: bool = True,
) -> str:
    """Daftarkan token sesi aktif ke dalam vault browser bersama (/app & /bank)."""
    if not token:
        raise ValueError("Token sesi tidak boleh kosong.")
    last_key = _portal_last_key(portal)
    now_iso = datetime.now().isoformat(timespec="seconds")

    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        _prune_expired_sessions_unlocked()
        sess = _sessions.get(token)
        if not sess:
            raise ValueError("Token sesi tidak ditemukan atau sudah kedaluwarsa.")
        username = _normalize_username(sess["username"])

        vid = _normalize_vault_id(vault_id)
        if not vid:
            vid = f"VLT-{secrets.token_urlsafe(16)}"

        vault = _vaults.get(vid)
        if not isinstance(vault, dict):
            vault = {
                "accounts": {},
                "last_active_app": "",
                "last_active_bank": "",
                "updated_at": now_iso,
            }
            _vaults[vid] = vault

        accounts = vault.setdefault("accounts", {})
        old_tok = accounts.get(username)
        if old_tok and old_tok != token:
            _sessions.pop(old_tok, None)

        accounts[username] = token
        if set_active or not vault.get(last_key):
            vault[last_key] = username
        vault["updated_at"] = now_iso
        _prune_vaults_unlocked()
        _save_sessions_unlocked()
        return vid


def list_vault_accounts(vault_id: Optional[str]) -> List[dict]:
    """Kembalikan daftar akun aktif di dalam vault (beserta pembersihan otomatis sesi mati)."""
    vid = _normalize_vault_id(vault_id)
    if not vid:
        return []

    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        pruned = _prune_expired_sessions_unlocked()
        vault = _vaults.get(vid)
        snapshot = dict(vault.get("accounts", {})) if isinstance(vault, dict) else {}
        if pruned:
            _save_sessions_unlocked()

    if not snapshot:
        return []

    results: List[dict] = []
    dead_users: List[str] = []
    for uname, tok in snapshot.items():
        record = get_user_record(uname, for_session=True)
        if not record:
            dead_users.append(uname)
            continue
        if record["app_suspended"]:
            continue
        role = record["role"]
        tier = "admin" if role == "admin" else record["tier"]
        badge = "ADMIN" if role == "admin" else tier.upper()
        results.append({
            "username": record["username"],
            "role": role,
            "tier": tier,
            "token": tok,
            "label": f"{record['username']} • {badge}",
        })

    if dead_users:
        with _sessions_lock:
            _ensure_sessions_loaded_unlocked()
            vault = _vaults.get(vid)
            if isinstance(vault, dict):
                accounts = vault.get("accounts", {})
                for uname in dead_users:
                    dead_tok = accounts.pop(uname, None)
                    if dead_tok:
                        _sessions.pop(dead_tok, None)
            _prune_vaults_unlocked()
            _save_sessions_unlocked()

    results.sort(key=lambda item: (0 if item["role"] == "admin" else 1, item["username"]))
    return results


def resolve_vault_boot(
    vault_id: Optional[str],
    portal: str = "app",
    preferred_username: str = "",
) -> Tuple[str, Optional[str], Optional[str]]:
    """
    Pilih akun aktif saat tab dimuat / di-reload dengan urutan prioritas:
    1. preferred_username (dari sessionStorage tab ini)
    2. last_active_<portal>
    3. Khusus /bank: akun non-admin pertama yang tersedia
    4. Fallback: akun pertama di vault
    """
    vid = _normalize_vault_id(vault_id)
    if not vid:
        return "", None, None

    accounts = list_vault_accounts(vid)
    if not accounts:
        with _sessions_lock:
            _ensure_sessions_loaded_unlocked()
            # A vault with suspended accounts still holds valid login tokens.
            return (vid if vid in _vaults else ""), None, None

    last_key = _portal_last_key(portal)
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        vault = _vaults.get(vid)
        last_user = str(vault.get(last_key, "") or "") if isinstance(vault, dict) else ""

    by_user = {a["username"]: a for a in accounts}
    pref = _normalize_username(preferred_username)

    chosen = None
    if pref and pref in by_user:
        chosen = by_user[pref]
    elif last_user and last_user in by_user:
        chosen = by_user[last_user]
    elif str(portal or "").strip().lower() == "bank":
        non_admins = [a for a in accounts if a["role"] != "admin"]
        chosen = non_admins[0] if non_admins else accounts[0]
    else:
        chosen = accounts[0]

    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        vault = _vaults.get(vid)
        if isinstance(vault, dict):
            vault[last_key] = chosen["username"]
            vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked()

    return vid, chosen["token"], chosen["username"]


def switch_vault_account(
    vault_id: Optional[str],
    target_username: str,
    portal: str = "app",
) -> Tuple[Optional[str], Optional[str]]:
    """Pindah ke akun lain yang sudah login dalam vault tanpa logout."""
    vid = _normalize_vault_id(vault_id)
    target = _normalize_username(target_username)
    if not vid or not target:
        return None, None

    accounts = list_vault_accounts(vid)
    chosen = next((a for a in accounts if a["username"] == target), None)
    if not chosen:
        return None, None

    last_key = _portal_last_key(portal)
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        vault = _vaults.get(vid)
        if isinstance(vault, dict):
            vault[last_key] = chosen["username"]
            vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked()

    return chosen["token"], chosen["username"]


def logout_vault_account(
    vault_id: Optional[str],
    session_token: Optional[str],
    portal: str = "app",
) -> Tuple[Optional[str], Optional[str]]:
    """Cabut sesi akun aktif saja dan kembalikan akun tersimpan berikutnya bila ada."""
    if session_token:
        with _sessions_lock:
            _ensure_sessions_loaded_unlocked()
            _sessions.pop(session_token, None)
            _prune_vaults_unlocked()
            _save_sessions_unlocked()

    vid = _normalize_vault_id(vault_id)
    if not vid:
        return None, None

    remaining = list_vault_accounts(vid)
    if not remaining:
        return None, None

    if str(portal or "").strip().lower() == "bank":
        non_admins = [a for a in remaining if a["role"] != "admin"]
        next_acc = non_admins[0] if non_admins else remaining[0]
    else:
        next_acc = remaining[0]

    last_key = _portal_last_key(portal)
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        vault = _vaults.get(vid)
        if isinstance(vault, dict):
            vault[last_key] = next_acc["username"]
            vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked()

    return next_acc["token"], next_acc["username"]


def logout_all_vault_accounts(vault_id: Optional[str], current_token: Optional[str] = None) -> None:
    """Cabut seluruh sesi akun yang tergabung di dalam vault browser ini."""
    vid = _normalize_vault_id(vault_id)
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        changed = False
        if current_token and _sessions.pop(current_token, None) is not None:
            changed = True
        if vid and vid in _vaults:
            vault = _vaults.pop(vid, None)
            changed = True
            if isinstance(vault, dict) and isinstance(vault.get("accounts"), dict):
                for tok in vault["accounts"].values():
                    if isinstance(tok, str):
                        _sessions.pop(tok, None)
        if _prune_vaults_unlocked():
            changed = True
        if changed:
            _save_sessions_unlocked()


def _get_user_record_unlocked(uname, expired_events, *, for_session=False):
    data = _load_users_unlocked()
    record = data["users"].get(uname)
    if not record:
        return None
    suspended = bool(record.get("app_suspended"))
    old_tier = None if for_session and suspended else _expire_record_unlocked(record, datetime.now())
    if old_tier:
        _save_users_unlocked(data)
        expired_events.append((uname, old_tier))

    role = record.get("role", "user")
    result = {
        "username": record["username"],
        "role": role,
        "tier": "admin" if role == "admin" else record.get("tier", "free"),
        "tier_expires_at": None if role == "admin" else record.get("tier_expires_at"),
        "created_at": record.get("created_at", ""),
        "pro_trial_used": record.get("pro_trial_used", False),
        "pro_trial_used_at": record.get("pro_trial_used_at"),
        "has_paid_subscription": record.get("has_paid_subscription", False),
        "last_expired_from": record.get("last_expired_from"),
    }
    if for_session:
        result["app_suspended"] = suspended
    return result


def get_user_record(username: str, *, for_session: bool = False) -> Optional[dict]:
    """Ambil record user terbaru sambil memeriksa masa aktif langganan."""
    uname = _normalize_username(username)
    expired_events: List[Tuple[str, str]] = []
    with _users_lock:
        result = _get_user_record_unlocked(uname, expired_events, for_session=for_session)
    _sync_expired_credits(expired_events)
    return result


def get_session_user(session_token: Optional[str]) -> Optional[dict]:
    """Kembalikan dict user untuk token sesi valid, atau None tanpa melempar error."""
    if not session_token:
        return None

    expired_events: List[Tuple[str, str]] = []
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        if _prune_expired_sessions_unlocked():
            _save_sessions_unlocked()
        sess = _sessions.get(session_token)
        if not sess:
            return None
        uname = sess["username"]
        unlimited_mode = bool(sess.get("unlimited_mode", False))
        record = _get_user_record_unlocked(_normalize_username(uname), expired_events, for_session=True)
        if not record:
            logout_user(session_token)
            return None
    if record["app_suspended"]:
        return None

    _sync_expired_credits(expired_events)
    role = record["role"]
    tier = "admin" if role == "admin" else record["tier"]
    return {
        "username": uname,
        "role": role,
        "tier": tier,
        "tier_expires_at": record.get("tier_expires_at"),
        "unlimited_mode": (role == "admin") and unlimited_mode,
    }


def require_session(session_token: Optional[str]) -> dict:
    """Validasi token sesi dan ambil role/tier/expiry terbaru langsung dari users.json."""
    if not session_token:
        raise gr.Error("Silakan login terlebih dahulu.")

    user = get_session_user(session_token)
    if not user:
        raise gr.Error("Sesi tidak valid atau sudah berakhir. Silakan login ulang.")
    return user


def require_admin(session_token: Optional[str]) -> dict:
    """Validasi sesi dan pastikan role pengguna saat ini adalah Admin."""
    admin = require_session(session_token if isinstance(session_token, str) else None)
    if admin["role"] != "admin":
        raise gr.Error("Akses ditolak: khusus Admin.")
    return admin


def get_user_context(session_token: Optional[str]) -> Tuple[dict, dict, bool]:
    """Return (user_dict, tier_cfg, is_unlimited)."""
    user = require_session(session_token)
    tier_cfg = get_tier_config(user["tier"])
    is_unlimited = bool(user["unlimited_mode"] and tier_cfg.get("can_unlimited", False))
    return user, tier_cfg, is_unlimited


def set_unlimited_mode(session_token: Optional[str], enabled: bool) -> bool:
    user = require_session(session_token)
    if user["role"] != "admin":
        raise gr.Error("Hanya Admin yang dapat mengubah Mode Unlimited.")
    with _sessions_lock:
        _ensure_sessions_loaded_unlocked()
        if session_token in _sessions:
            _sessions[session_token]["unlimited_mode"] = bool(enabled)
            _save_sessions_unlocked()
    return bool(enabled)


def list_users_for_admin(session_token: Optional[str]) -> List[dict]:
    """Kembalikan daftar seluruh akun (tanpa hash/salt password), khusus Admin."""
    user = require_session(session_token)
    if user["role"] != "admin":
        raise gr.Error("Akses ditolak: khusus Admin.")

    now = datetime.now()
    expired_events: List[Tuple[str, str]] = []
    users: List[dict] = []

    with _users_lock:
        data = _load_users_unlocked()
        dirty = False
        for uname in sorted(data["users"].keys()):
            rec = data["users"][uname]
            old_tier = _expire_record_unlocked(rec, now)
            if old_tier:
                dirty = True
                expired_events.append((uname, old_tier))
            role = rec.get("role", "user")
            users.append({
                "username": rec.get("username", uname),
                "role": role,
                "tier": "admin" if role == "admin" else rec.get("tier", "free"),
                "tier_expires_at": None if role == "admin" else rec.get("tier_expires_at"),
                "created_at": rec.get("created_at", ""),
            })
        if dirty:
            _save_users_unlocked(data)

    _sync_expired_credits(expired_events)
    return users


def list_usernames_for_admin(session_token: Optional[str]) -> List[str]:
    return [u["username"] for u in list_users_for_admin(session_token)]


def update_user_tier(
    session_token: Optional[str],
    target_username: str,
    new_tier: str,
    duration_days: Optional[int] = None,
) -> Tuple[bool, str]:
    """
    Ubah tier subscription akun user (khusus Admin).
    - Jika duration_days=None, tier menjadi permanen (tier_expires_at=None).
    - Jika duration_days > 0 dan new_tier != 'free', masa aktif diset sekarang + duration_days.
    """
    admin = require_session(session_token)
    if admin["role"] != "admin":
        raise gr.Error("Akses ditolak: khusus Admin.")

    uname = _normalize_username(target_username)
    tier = str(new_tier or "").strip().lower()
    if not uname:
        return False, "Pilih akun user terlebih dahulu."
    if tier not in VALID_USER_TIERS:
        return False, "Tier harus salah satu dari: free, pro, atau ultra."

    exp_iso = None
    if duration_days is not None:
        try:
            if isinstance(duration_days, float):
                raise ValueError
            days = parse_whole_number(duration_days)
        except ValueError:
            return False, "Durasi hari harus berupa bilangan bulat."
        now = datetime.now()
        max_days = min(365, (datetime.max.date() - now.date()).days)
        if not 1 <= days <= max_days:
            return False, f"Durasi hari harus di antara 1 dan {max_days}."
        if tier != "free":
            exp_iso = (now + timedelta(days=days)).isoformat(timespec="seconds")

    with _users_lock:
        data = _load_users_unlocked()
        record = data["users"].get(uname)
        if not record:
            return False, f"Akun '{uname}' tidak ditemukan."
        if record.get("role") == "admin":
            return False, "Tier akun Admin tidak dapat diubah."

        old_tier = str(record.get("tier", "free")).upper()
        record["tier"] = tier
        record["tier_expires_at"] = exp_iso
        _save_users_unlocked(data)

    exp_note = f" (aktif hingga {exp_iso[:10]})" if exp_iso else ""
    return True, f"Tier akun '{uname}' berhasil diubah dari {old_tier} → {tier.upper()}{exp_note}."


def is_trial_account_eligible(record: dict) -> bool:
    return bool(record) and (
        record.get("role") != "admin"
        and record.get("pro_trial_used", False) is False
        and not record.get("pro_trial_used_at")
        and not record.get("has_paid_subscription")
        and record.get("last_expired_from") not in PAID_TIERS
        and not (record.get("tier") in PAID_TIERS and record.get("tier_expires_at"))
    )


def _subscription_days(target: str, duration_days: int, trial: bool) -> int:
    days = parse_whole_number(duration_days)
    if trial:
        if target == "pro" and 1 <= days <= (datetime.max.date() - datetime.now().date()).days:
            return days
        raise ValueError("Durasi Trial tidak valid.")
    if days not in ALLOWED_DURATIONS:
        raise ValueError("Durasi langganan harus 7 atau 30 hari.")
    return days


def can_purchase_plan(
    username: str,
    target_tier: str,
    duration_days: int = 30,
    *, trial: bool = False,
) -> Tuple[bool, str, dict]:
    """
    Periksa apakah user boleh membeli paket target_tier.
    Menolak downgrade saat paket yang lebih tinggi masih aktif.
    """
    target = str(target_tier or "").strip().lower()
    if target not in PAID_TIERS:
        return False, "Paket yang dapat dibeli hanya PRO atau ULTRA.", {}
    try:
        days = _subscription_days(target, duration_days, trial)
    except ValueError as exc:
        return False, str(exc), {}

    record = get_user_record(username)
    if not record:
        return False, "Akun tidak ditemukan.", {}
    if record["role"] == "admin":
        return False, "Akun Admin sudah memiliki akses penuh, tidak perlu membeli langganan.", {}

    current_tier = str(record["tier"]).lower()
    current_exp_dt = _parse_iso(record.get("tier_expires_at"))
    now = datetime.now()

    cur_rank = TIER_RANK.get(current_tier, 0)
    tgt_rank = TIER_RANK.get(target, 0)

    if cur_rank > tgt_rank:
        exp_info = f" hingga {record['tier_expires_at'][:10]}" if record.get("tier_expires_at") else " (permanen)"
        return (
            False,
            f"Tidak bisa turun ke {target.upper()} selama paket {current_tier.upper()} masih aktif{exp_info}.",
            {},
        )

    if current_tier == target:
        action = "extend"
        base_dt = current_exp_dt if (current_exp_dt and current_exp_dt > now) else now
        est_exp = (base_dt + timedelta(days=days)).isoformat(timespec="seconds")
    elif cur_rank == 0:
        action = "subscribe"
        est_exp = (now + timedelta(days=days)).isoformat(timespec="seconds")
    else:
        # Upgrade (Pro -> Ultra): mulai ulang masa aktif agar sisa hari murah tidak terakumulasi sebagai tier mahal
        action = "upgrade"
        est_exp = (now + timedelta(days=days)).isoformat(timespec="seconds")

    return True, action, {
        "old_tier": current_tier,
        "old_expires_at": record.get("tier_expires_at"),
        "target_tier": target,
        "duration_days": days,
        "action": action,
        "estimated_expires_at": est_exp,
    }


def activate_subscription_tier(
    username: str, target_tier: str, duration_days: int, *, trial: bool = False,
) -> dict:
    """Aktifkan/perpanjang/upgrade tier setelah OTP valid & saldo terpotong."""
    uname = _normalize_username(username)
    target = str(target_tier or "").strip().lower()
    if target not in PAID_TIERS:
        raise ValueError("Paket hanya boleh PRO atau ULTRA.")
    days = _subscription_days(target, duration_days, trial)

    now = datetime.now()
    with _users_lock:
        data = _load_users_unlocked()
        record = data["users"].get(uname)
        if not record:
            raise ValueError("Akun tidak ditemukan.")
        if record.get("role") == "admin":
            raise ValueError("Akun Admin tidak dapat membeli langganan.")

        _expire_record_unlocked(record, now)
        if trial and not is_trial_account_eligible(record):
            raise ValueError("Trial tidak tersedia untuk akun ini.")
        old_tier = str(record.get("tier", "free")).lower()
        old_exp_raw = record.get("tier_expires_at")
        old_exp_dt = _parse_iso(old_exp_raw)

        cur_rank = TIER_RANK.get(old_tier, 0)
        tgt_rank = TIER_RANK.get(target, 0)
        if cur_rank > tgt_rank:
            raise ValueError(f"Tidak bisa turun ke {target.upper()} saat {old_tier.upper()} masih aktif.")

        if old_tier == target:
            action = "extend"
            base_dt = old_exp_dt if (old_exp_dt and old_exp_dt > now) else now
        elif cur_rank == 0:
            action = "subscribe"
            base_dt = now
        else:
            action = "upgrade"
            base_dt = now

        new_exp_iso = (base_dt + timedelta(days=days)).isoformat(timespec="seconds")
        record["tier"] = target
        record["tier_expires_at"] = new_exp_iso
        history_fields = ("has_paid_subscription", "pro_trial_used", "pro_trial_used_at")
        previous_history = {key: record[key] for key in history_fields if key in record}
        record["has_paid_subscription"] = True
        if trial:
            record["pro_trial_used"] = True
            record["pro_trial_used_at"] = now.isoformat(timespec="seconds")
        _save_users_unlocked(data)

    return {
        "username": uname,
        "old_tier": old_tier,
        "new_tier": target,
        "action": action,
        "previous_expires_at": old_exp_raw,
        "previous_history": previous_history,
        "new_expires_at": new_exp_iso,
        "duration_days": days,
    }


def restore_user_tier_state(
    username: str, old_tier: str, old_expires_at: Optional[str], *, previous_history: dict,
) -> None:
    """Pulihkan state tier & expiry user (digunakan hanya untuk rollback checkout)."""
    uname = _normalize_username(username)
    with _users_lock:
        data = _load_users_unlocked()
        record = data["users"].get(uname)
        if not record or record.get("role") == "admin":
            return
        record["tier"] = str(old_tier or "free").lower()
        record["tier_expires_at"] = old_expires_at
        for key in ("has_paid_subscription", "pro_trial_used", "pro_trial_used_at"):
            if key not in previous_history:
                record.pop(key, None)
        record.update(previous_history)
        _save_users_unlocked(data)
