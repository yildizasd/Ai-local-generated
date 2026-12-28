"""
bank_service.py: Sistem perbankan & payment gateway pihak ketiga independen (Celeste Bank).

Catatan isolasi:
- Modul ini TIDAK mengimpor auth, credit_system, settings_store, generator, billing, atau ui.
- Seluruh akun nasabah, sesi, vault browser, buku besar (ledger), kartu virtual, OTP,
  transfer antar nasabah, kas bank (treasury), dan otoritas blokir dikelola terpisah di DATA_FOLDER:
  - bank_users.json
  - bank_sessions.json
  - .bank_browser_secret
  - bank_ledger.json
  - .billing_card_key
"""
import calendar
from contextlib import nullcontext
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import gradio as gr

from bank_benefits_engine import (
    apply_purchase_cashback,
    build_benefits_public_summary,
    calculate_purchase_cashback,
    ensure_benefits_schema,
    has_feature_access,
    quote_transfer_charges,
    record_transfer_quota_usage,
    reverse_purchase_cashback,
)
from bank_tier_engine import (
    ARREARS_CONFIRM_PHRASE,
    DEFAULT_MAX_ARREARS_MONTHS,
    DEFAULT_MONTHLY_ADMIN_FEE_RP,
    DEFAULT_TIER_CONFIG,
    MAX_ARREARS_MONTHS,
    MAX_MONTHLY_ADMIN_FEE_RP,
    MIN_ARREARS_MONTHS,
    TIER_DEFINITIONS,
    apply_manual_tier_override,
    build_tier_public_summary,
    ensure_tier_schema,
    evaluate_customer_tier,
    get_arrears_risk_level,
    release_manual_tier_override,
    sanitize_tier_config,
    validate_monthly_admin_fee_fields,
    validate_tier_config,
)
from bank_term_deposit_engine import (
    DEFAULT_TERM_DEPOSIT_CONFIG,
    OPEN_STATUSES,
    STATUS_ACTIVE,
    STATUS_BROKEN_EARLY,
    STATUS_MATURED,
    STATUS_SETTLED,
    TERMINAL_STATUSES,
    build_term_deposit_contract,
    calculate_early_break_penalty_rp,
    calculate_expected_interest_rp,
    check_treasury_interest_guardrail,
    compute_effective_status,
    compute_global_term_deposit_exposure,
    ensure_term_deposit_schema,
    normalize_datetime,
    parse_contract_datetime,
    sanitize_term_deposit_config,
    validate_term_deposit_config,
    validate_transition,
)
from config import DATA_FOLDER
from file_lock import DynamicCrossProcessRLock, write_json_atomic, write_text_atomic
from numeric_input import parse_whole_number
from session_expiry import SESSION_TTL, prune_expired_sessions
from shop_journal import recover_shop_journal

# Path penyimpanan independen Celeste Bank
BANK_USERS_PATH = os.path.join(DATA_FOLDER, "bank_users.json")
BANK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "bank_sessions.json")
BANK_SECRET_PATH = os.path.join(DATA_FOLDER, ".bank_browser_secret")
BANK_LEDGER_PATH = os.path.join(DATA_FOLDER, "bank_ledger.json")
BILLING_KEY_PATH = os.path.join(DATA_FOLDER, ".billing_card_key")

_bank_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(BANK_LEDGER_PATH) or DATA_FOLDER, ".bank.lock")
)
BANK_GATEWAY_UNAVAILABLE_MSG = (
    "Layanan transaksi Celeste Bank sedang tidak tersedia sementara. Silakan coba lagi nanti."
)
LEGACY_WORK_ENDPOINT_DISABLED_MSG = (
    "Layanan transaksi kerja/slot legacy telah dinonaktifkan. Gunakan Celeste Work Hub (/work) dan Shop."
)
_gateway_freeze_client = None
_gateway_freeze_client_lock = threading.Lock()


def set_control_plane_client(client) -> None:
    """Pasang atau lepas klien IPC Control Plane untuk gate gateway mode full."""
    global _gateway_freeze_client
    with _gateway_freeze_client_lock:
        _gateway_freeze_client = client


def get_control_plane_client():
    """Ambil referensi klien IPC Control Plane yang sedang terpasang."""
    with _gateway_freeze_client_lock:
        return _gateway_freeze_client


def is_bank_gateway_available() -> bool:
    """Pemeriksaan ringan fail-closed status Freeze /bank untuk gateway Python.

    - Standalone (client is None): True.
    - Paired: True hanya bila client.bank_requests_allowed(surface="gateway") is True.
    - Mode full, Global Freeze, IPC putus, atau error: False (fail-closed).
    - Tidak mengambil _bank_lock dan tidak memanggil loader/recovery jurnal Bank.
    """
    with _gateway_freeze_client_lock:
        client = _gateway_freeze_client
    if client is None:
        return True
    try:
        checker = getattr(client, "bank_requests_allowed", None)
        if not callable(checker):
            return False
        return checker(surface="gateway") is True
    except Exception:
        return False
_PBKDF2_ITERATIONS = 150_000
_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
_BANK_VAULT_PREFIX = "BVLT-"

MAX_DEPOSIT_PER_TX = 100_000_000
MAX_TRANSFER_PER_TX = (1 << 53) - 1  # Batas bilangan bulat aman di browser.
MAX_MUTATIONS = 500
MAX_TREASURY_MUTATIONS = 1000
MAX_SYSTEM_ACCOUNT_MUTATIONS = 1000
SYSTEM_ACCOUNT_COMPANY_CASH = "company_cash"
SYSTEM_ACCOUNT_ISSUANCE = "issuance_account"
_SYSTEM_ACCOUNT_KEYS = (SYSTEM_ACCOUNT_COMPANY_CASH, SYSTEM_ACCOUNT_ISSUANCE)
CENTRAL_BANK_LOAN_IN_TX_TYPE = "CENTRAL_BANK_LOAN_IN"
CENTRAL_BANK_INTEREST_TX_TYPE = "CENTRAL_BANK_INTEREST"
CENTRAL_BANK_REPAYMENT_TX_TYPE = "CENTRAL_BANK_REPAYMENT"
_CB_WIB_TZ = timezone(timedelta(hours=7))
_CB_MAX_KEY_LENGTH = 128
_CB_MAX_REASON_LENGTH = 300
_CB_MAX_ACTOR_LENGTH = 64
MAX_OTP_MESSAGES = 20
MAX_PAYMENTS = 2000
MAX_TRANSFER_IDEMPOTENCY = 2000
MAX_ADMIN_AUDIT_LOG = 2000
MAX_TRANSFER_LOG = 2000
OTP_TTL_SECONDS = 300
OTP_MAX_ATTEMPTS = 3

DEFAULT_BANK_SETTINGS = {
    "subscription_tax_pct": 11.0,
    "transfer_fee_rp": 2500,
    "transfer_tax_pct": 0.0,
    "allow_bank_registration": True,
}

# Daftar pekerjaan klik singkat (simulasi pemasukan nasabah)
WORK_JOBS: List[dict] = [
    {
        "id": "review_prompt",
        "title": "Review Prompt AI",
        "desc": "Cek kualitas prompt dan tag gambar batch harian.",
        "reward": 5_000,
        "badge": "Cepat",
    },
    {
        "id": "kurasi_gambar",
        "title": "Kurasi Galeri",
        "desc": "Pilih hasil render terbaik untuk katalog demo.",
        "reward": 8_000,
        "badge": "Santai",
    },
    {
        "id": "desain_mini",
        "title": "Freelance Desain Mini",
        "desc": "Kirim konsep poster cepat untuk klien simulasi.",
        "reward": 15_000,
        "badge": "Populer",
    },
    {
        "id": "shift_malam",
        "title": "Shift Operator Render",
        "desc": "Pantau antrean CPU & selesaikan batch malam.",
        "reward": 25_000,
        "badge": "Bonus Besar",
    },
]


# ═══════════════════════════════════════════════════════════════
# UTILITAS FORMAT, VALIDASI, HASHING & ENKRIPSI LOKAL
# ═══════════════════════════════════════════════════════════════

def format_rupiah(amount: int) -> str:
    val = int(round(amount))
    prefix = "-Rp " if val < 0 else "Rp "
    return f"{prefix}{abs(val):,}".replace(",", ".")


def _normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def _digits_only(raw: str) -> str:
    return re.sub(r"\D+", "", str(raw or ""))


def _write_json_atomic(path: str, payload: dict) -> None:
    write_json_atomic(path, payload)


def _hash_secret(raw: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return salt.hex(), digest.hex()


def _verify_secret(raw: str, salt_hex: str, expected_hex: str) -> bool:
    try:
        _, computed_hex = _hash_secret(raw, salt_hex=salt_hex)
        return hmac.compare_digest(computed_hex, expected_hex)
    except Exception:
        return False


def _get_card_cipher_key() -> bytes:
    """Ambil kunci 32-byte lokal untuk enkripsi terautentikasi kartu simulasi."""
    with _bank_lock:
        os.makedirs(DATA_FOLDER, exist_ok=True)
        if os.path.exists(BILLING_KEY_PATH):
            try:
                with open(BILLING_KEY_PATH, "r", encoding="utf-8") as f:
                    raw_hex = f.read().strip()
                key = bytes.fromhex(raw_hex)
                if len(key) == 32:
                    return key
            except Exception:
                pass
        key = secrets.token_bytes(32)
        write_text_atomic(BILLING_KEY_PATH, key.hex())
        return key


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def _encrypt_demo_field(plaintext: str) -> str:
    key = _get_card_cipher_key()
    nonce = secrets.token_bytes(16)
    pt = plaintext.encode("utf-8")
    ks = _keystream(key, nonce, len(pt))
    ct = bytes(a ^ b for a, b in zip(pt, ks))
    mac = hmac.new(key, b"ci-card-v1" + nonce + ct, hashlib.sha256).hexdigest()
    return f"v1:{nonce.hex()}:{ct.hex()}:{mac}"


def _decrypt_demo_field(token: Optional[str]) -> Optional[str]:
    if not token or not isinstance(token, str):
        return None
    parts = token.split(":")
    if len(parts) != 4 or parts[0] != "v1":
        return None
    try:
        nonce = bytes.fromhex(parts[1])
        ct = bytes.fromhex(parts[2])
        expected_mac = parts[3]
        key = _get_card_cipher_key()
        actual_mac = hmac.new(key, b"ci-card-v1" + nonce + ct, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(actual_mac, expected_mac):
            return None
        ks = _keystream(key, nonce, len(ct))
        pt = bytes(a ^ b for a, b in zip(ct, ks))
        return pt.decode("utf-8")
    except Exception:
        return None


def _format_card_number(digits16: str) -> str:
    return " ".join(digits16[i:i + 4] for i in range(0, 16, 4))


def _validate_expiry_str(exp_str: str, check_not_expired: bool = True) -> Tuple[bool, str]:
    exp_clean = (exp_str or "").strip()
    m = re.match(r"^(0[1-9]|1[0-2])/(\d{2})$", exp_clean)
    if not m:
        return False, "Format masa berlaku harus MM/YY (contoh: 12/29)."
    if check_not_expired:
        month = int(m.group(1))
        year = 2000 + int(m.group(2))
        last_day = calendar.monthrange(year, month)[1]
        if date.today() > date(year, month, last_day):
            return False, "Masa berlaku kartu sudah kedaluwarsa."
    return True, exp_clean


def get_bank_browser_state_secret() -> str:
    """Ambil/buat secret persisten independen untuk gr.BrowserState portal /bank."""
    with _bank_lock:
        os.makedirs(DATA_FOLDER, exist_ok=True)
        if os.path.exists(BANK_SECRET_PATH):
            try:
                with open(BANK_SECRET_PATH, "r", encoding="utf-8") as f:
                    secret = f.read().strip()
                if len(secret) >= 32:
                    return secret
            except Exception:
                pass
        secret = secrets.token_urlsafe(32)
        write_text_atomic(BANK_SECRET_PATH, secret)
        return secret


# ═══════════════════════════════════════════════════════════════
# PENYIMPANAN BANK USERS, SESSIONS & LEDGER (ATOMIC)
# ═══════════════════════════════════════════════════════════════

def _empty_users_store() -> dict:
    return {"version": 1, "users": {}}


def _load_users_unlocked(*, strict: bool = False, users_path: Optional[str] = None) -> dict:
    path = users_path if users_path is not None else BANK_USERS_PATH
    if not os.path.exists(path):
        data = _empty_users_store()
        if not strict:
            _write_json_atomic(path, data)
        return data
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        if strict:
            raise
        data = _empty_users_store()
        _write_json_atomic(path, data)
        return data
    if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
        if strict:
            raise ValueError("Data akun Celeste Bank tidak valid.")
        data = _empty_users_store()
        _write_json_atomic(path, data)
        return data
    return data


def _save_users_unlocked(data: dict) -> None:
    _write_json_atomic(BANK_USERS_PATH, data)


def _empty_sessions_store() -> dict:
    return {"sessions": {}, "vaults": {}}


def _load_sessions_unlocked() -> dict:
    if not os.path.exists(BANK_SESSIONS_PATH):
        data = _empty_sessions_store()
        _write_json_atomic(BANK_SESSIONS_PATH, data)
        return data
    try:
        with open(BANK_SESSIONS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = _empty_sessions_store()
        _write_json_atomic(BANK_SESSIONS_PATH, data)
        return data
    if not isinstance(data, dict):
        data = _empty_sessions_store()
    if not isinstance(data.get("sessions"), dict):
        data["sessions"] = {}
    if not isinstance(data.get("vaults"), dict):
        data["vaults"] = {}

    expired, changed = prune_expired_sessions(data["sessions"], datetime.now())
    if expired:
        for vault_id, vault in list(data["vaults"].items()):
            accounts = vault.get("accounts") if isinstance(vault, dict) else None
            if not isinstance(accounts, dict):
                continue
            for username, token in list(accounts.items()):
                if isinstance(token, str) and token in expired:
                    del accounts[username]
            if not accounts:
                del data["vaults"][vault_id]
            else:
                last_active = vault.get("last_active")
                if isinstance(last_active, dict):
                    active_user = last_active.get("bank")
                    if not isinstance(active_user, str) or active_user not in accounts:
                        last_active.pop("bank", None)
    if changed:
        _save_sessions_unlocked(data)
    return data


def _save_sessions_unlocked(data: dict) -> None:
    _write_json_atomic(BANK_SESSIONS_PATH, data)


def _sanitize_bank_settings(raw: Optional[dict]) -> dict:
    cfg = dict(DEFAULT_BANK_SETTINGS)
    if not isinstance(raw, dict):
        return cfg

    for key in ("subscription_tax_pct", "transfer_tax_pct"):
        if key in raw:
            try:
                val = float(raw[key])
                if 0.0 <= val <= 50.0:
                    cfg[key] = round(val, 2)
            except (TypeError, ValueError):
                pass

    if "transfer_fee_rp" in raw:
        try:
            fee = int(raw["transfer_fee_rp"])
            if fee >= 0:
                cfg["transfer_fee_rp"] = fee
        except (TypeError, ValueError):
            pass

    if "allow_bank_registration" in raw:
        cfg["allow_bank_registration"] = bool(raw["allow_bank_registration"])

    return cfg


def _default_system_accounts() -> dict:
    return {
        SYSTEM_ACCOUNT_COMPANY_CASH: {"balance_rp": 0, "mutations": []},
        SYSTEM_ACCOUNT_ISSUANCE: {"balance_rp": 0, "mutations": []},
    }


def _ensure_system_accounts_unlocked(ledger: dict, *, strict: bool = False) -> dict:
    """Validasi/inisialisasi namespace `system_accounts` terpisah dari `accounts` nasabah."""
    if "system_accounts" not in ledger:
        sa = _default_system_accounts()
        ledger["system_accounts"] = sa
        return sa
    sa = ledger.get("system_accounts")
    if not isinstance(sa, dict):
        if strict:
            raise ValueError("Invalid Bank system_accounts container")
        sa = _default_system_accounts()
        ledger["system_accounts"] = sa
        return sa
    for key in _SYSTEM_ACCOUNT_KEYS:
        if key not in sa:
            sa[key] = {"balance_rp": 0, "mutations": []}
            continue
        acct = sa.get(key)
        if not isinstance(acct, dict):
            if strict:
                raise ValueError(f"Invalid system account entry: {key}")
            sa[key] = {"balance_rp": 0, "mutations": []}
            continue
        bal = acct.get("balance_rp")
        muts = acct.get("mutations")
        valid_bal = (
            type(bal) is int
            and (bal >= 0 if key == SYSTEM_ACCOUNT_COMPANY_CASH else bal <= 0)
        )
        valid_muts = isinstance(muts, list)
        if not valid_bal or not valid_muts:
            if strict:
                raise ValueError(f"Invalid system account state: {key}")
            acct["balance_rp"] = bal if valid_bal else 0
            acct["mutations"] = muts if valid_muts else []
    return sa


def _append_system_account_mutation(
    ledger: dict,
    account_key: str,
    tx_type: str,
    description: str,
    amount_rp: int,
    *,
    timestamp_iso: Optional[str] = None,
    extra: Optional[dict] = None,
) -> dict:
    """Mutasi akun sistem dengan penjagaan tanda saldo fail-closed."""
    if account_key not in _SYSTEM_ACCOUNT_KEYS:
        raise ValueError(f"Unknown system account: {account_key}")
    if isinstance(amount_rp, bool) or type(amount_rp) is not int:
        raise ValueError("System account amount_rp must be a strict int")
    sa = _ensure_system_accounts_unlocked(ledger, strict=True)
    acct = sa[account_key]
    new_bal = int(acct["balance_rp"]) + amount_rp
    if account_key == SYSTEM_ACCOUNT_COMPANY_CASH and new_bal < 0:
        raise ValueError("company_cash balance cannot become negative")
    if account_key == SYSTEM_ACCOUNT_ISSUANCE and new_bal > 0:
        raise ValueError("issuance_account balance cannot become positive")
    acct["balance_rp"] = new_bal
    entry = {
        "id": f"SYS-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}",
        "time": timestamp_iso or datetime.now().isoformat(timespec="seconds"),
        "type": tx_type,
        "description": description,
        "amount_rp": amount_rp,
        "balance_after_rp": new_bal,
    }
    if extra:
        for k, v in extra.items():
            if k not in entry:
                entry[k] = v
    acct["mutations"].insert(0, entry)
    acct["mutations"] = acct["mutations"][:MAX_SYSTEM_ACCOUNT_MUTATIONS]
    return entry


def get_system_accounts_snapshot(*, strict: bool = True, ledger_path: Optional[str] = None) -> dict:
    """Ambil salinan baca-saja `ledger['system_accounts']` di bawah `.bank.lock`."""
    from file_lock import get_process_file_lock

    target_path = os.path.abspath(ledger_path) if ledger_path is not None else BANK_LEDGER_PATH
    if ledger_path is None:
        lock_cm = _bank_lock
    else:
        lock_dir = os.path.dirname(target_path) or "."
        lock_cm = get_process_file_lock(os.path.join(lock_dir, ".bank.lock"))
    with lock_cm:
        if not os.path.exists(target_path):
            return _default_system_accounts()
        ledger = _load_ledger_unlocked(strict=strict, ledger_path=target_path)
        sa = _ensure_system_accounts_unlocked(ledger, strict=strict)
        return copy.deepcopy(sa)


def get_company_cash_balance_rp(*, ledger_path: Optional[str] = None) -> int:
    """Ambil saldo `company_cash` (Rp >= 0) dari `ledger['system_accounts']`."""
    snap = get_system_accounts_snapshot(strict=True, ledger_path=ledger_path)
    return int(snap[SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])


def _empty_ledger_store() -> dict:
    return {
        "version": 1,
        "settings": dict(DEFAULT_BANK_SETTINGS),
        "tier_config": sanitize_tier_config(None),
        "term_deposit_config": sanitize_term_deposit_config(None),
        "treasury": {
            "balance_rp": 0,
            "mutations": [],
            "totals_by_type": {},
            "cb_processed_tx_keys": {},
        },
        "system_accounts": _default_system_accounts(),
        "payroll_idempotency": {},
        "promo_cashback_total_rp": 0,
        "transfer_idempotency": {},
        "admin_audit_log": [],
        "transfer_log": [],
        "accounts": {},
        "payment_intents": {},
        "payments": [],
    }


def _ensure_monthly_fee_schema(acc: dict) -> bool:
    """Pastikan struktur idempotensi & tunggakan biaya admin bulanan terpisah dari `mutations`."""
    changed = False
    hist = acc.get("monthly_fee_history")
    if not isinstance(hist, dict):
        hist = {}
        acc["monthly_fee_history"] = hist
        changed = True
    raw_total = acc.get("total_arrears_rp")
    if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
        try:
            total = int(raw_total) if not isinstance(raw_total, bool) else 0
        except (TypeError, ValueError):
            total = 0
        acc["total_arrears_rp"] = max(0, total)
        changed = True
    raw_active = acc.get("active_arrears_months")
    if isinstance(raw_active, bool) or not isinstance(raw_active, int) or raw_active < 0:
        acc["active_arrears_months"] = sum(
            1 for v in hist.values() if isinstance(v, dict) and v.get("status") == "arrears"
        )
        changed = True
    return changed


def _new_account(username: str) -> dict:
    acc = {
        "username": username,
        "balance_rp": 0,
        "card": None,
        "mutations": [],
        "otp_inbox": [],
        "savings_goals": [],
        "term_deposits": {},
        "monthly_fee_history": {},
        "total_arrears_rp": 0,
        "active_arrears_months": 0,
    }
    ensure_tier_schema(acc)
    ensure_benefits_schema(acc)
    return acc


def _load_ledger_unlocked(*, strict: bool = False, ledger_path: Optional[str] = None) -> dict:
    path = ledger_path if ledger_path is not None else BANK_LEDGER_PATH
    recover_shop_journal(path, os.path.join(os.path.dirname(path), "work_profiles.json"))
    if not os.path.exists(path):
        if strict:
            raise FileNotFoundError(path)
        data = _empty_ledger_store()
        _write_json_atomic(path, data)
        return data
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        if strict:
            raise
        data = _empty_ledger_store()
        _write_json_atomic(path, data)
        return data

    if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
        if strict:
            raise ValueError("Invalid Bank ledger")
        data = _empty_ledger_store()
        _write_json_atomic(path, data)
        return data

    data.setdefault("version", 1)
    data["settings"] = _sanitize_bank_settings(data.get("settings"))
    data["tier_config"] = sanitize_tier_config(data.get("tier_config"))
    data["term_deposit_config"] = sanitize_term_deposit_config(data.get("term_deposit_config"))
    if not isinstance(data.get("treasury"), dict):
        data["treasury"] = {"balance_rp": 0, "mutations": []}
    if not isinstance(data["treasury"].get("mutations"), list):
        data["treasury"]["mutations"] = []
    if not isinstance(data["treasury"].get("totals_by_type"), dict):
        # Baseline akumulator pendapatan per tipe (tidak ikut terpangkas batas MAX_TREASURY_MUTATIONS).
        baseline: Dict[str, int] = {}
        for m in data["treasury"]["mutations"]:
            if isinstance(m, dict):
                t = str(m.get("type", ""))
                baseline[t] = baseline.get(t, 0) + int(m.get("amount_rp", 0))
        data["treasury"]["totals_by_type"] = baseline
    if "cb_processed_tx_keys" not in data["treasury"]:
        data["treasury"]["cb_processed_tx_keys"] = {}
    elif not isinstance(data["treasury"].get("cb_processed_tx_keys"), dict):
        if strict:
            raise ValueError("Invalid Bank treasury.cb_processed_tx_keys container")
        data["treasury"]["cb_processed_tx_keys"] = {}
    _ensure_system_accounts_unlocked(data, strict=strict)
    if "payroll_idempotency" not in data:
        data["payroll_idempotency"] = {}
    elif not isinstance(data.get("payroll_idempotency"), dict):
        if strict:
            raise ValueError("Invalid Bank payroll_idempotency container")
        data["payroll_idempotency"] = {}
    if not isinstance(data.get("admin_audit_log"), list):
        data["admin_audit_log"] = []
    if not isinstance(data.get("transfer_log"), list):
        data["transfer_log"] = []
    if "promo_cashback_total_rp" not in data:
        data["promo_cashback_total_rp"] = 0
    if not isinstance(data.get("transfer_idempotency"), dict):
        data["transfer_idempotency"] = {}
    if not isinstance(data.get("payment_intents"), dict):
        data["payment_intents"] = {}
    if not isinstance(data.get("payments"), list):
        data["payments"] = []
    return data


def _save_ledger_unlocked(data: dict, *, ledger_path: Optional[str] = None) -> None:
    _write_json_atomic(ledger_path if ledger_path is not None else BANK_LEDGER_PATH, data)


def _ensure_account_unlocked(ledger: dict, username: str) -> Tuple[dict, bool]:
    uname = _normalize_username(username)
    if uname not in ledger["accounts"]:
        ledger["accounts"][uname] = _new_account(uname)
        return ledger["accounts"][uname], True
    acc = ledger["accounts"][uname]
    changed = False
    if not isinstance(acc.get("mutations"), list):
        acc["mutations"] = []
        changed = True
    if not isinstance(acc.get("otp_inbox"), list):
        acc["otp_inbox"] = []
        changed = True
    if not isinstance(acc.get("savings_goals"), list):
        acc["savings_goals"] = []
        changed = True
    if "balance_rp" not in acc:
        acc["balance_rp"] = 0
        changed = True
    if ensure_tier_schema(acc):
        changed = True
    if ensure_benefits_schema(acc):
        changed = True
    if _ensure_monthly_fee_schema(acc):
        changed = True
    if ensure_term_deposit_schema(acc):
        changed = True
    return acc, changed


def _compute_effective_tier_balance_rp(account: dict, tier_config: Optional[dict] = None) -> int:
    """Hitung Total Aset (AUM = Saldo IDR + FX eq. IDR + Investasi) tanpa double-count Savings Goals."""
    fx_map = account.get("fx_wallets")
    has_fx = isinstance(fx_map, dict) and any(float(v or 0) > 0 for v in fx_map.values())
    inv = account.get("investment_portfolio")
    holdings = inv.get("holdings") if isinstance(inv, dict) else None
    has_inv = isinstance(holdings, dict) and any(
        isinstance(h, dict) and float(h.get("units", 0) or 0) > 1e-6 for h in holdings.values()
    )
    if not has_fx and not has_inv:
        return int(account.get("balance_rp", 0))
    from bank_priority_features import compute_account_total_wealth_rp
    return compute_account_total_wealth_rp(account, tier_config=tier_config)


def _eval_customer_tier(
    account: dict,
    as_of: Optional[date] = None,
    record_snapshot: bool = True,
    tier_config: Optional[dict] = None,
) -> dict:
    return evaluate_customer_tier(
        account,
        as_of=as_of,
        record_snapshot=record_snapshot,
        effective_balance_rp=_compute_effective_tier_balance_rp(account, tier_config=tier_config),
        tier_config=tier_config,
    )


def _sync_customer_tier_unlocked(
    ledger: dict,
    users_data: Optional[dict],
    username: str,
    as_of: Optional[date] = None,
    record_snapshot: bool = True,
) -> Optional[dict]:
    """Evaluasi tier & snapshot harian nasabah berbasis Total AUM (akun bank_admin dikecualikan)."""
    uname = _normalize_username(username)
    if users_data is None:
        users_data = _load_users_unlocked()
    rec = users_data.get("users", {}).get(uname)
    if isinstance(rec, dict) and rec.get("role") == "bank_admin":
        return None
    acc, _ = _ensure_account_unlocked(ledger, uname)
    return _eval_customer_tier(
        acc, as_of=as_of, record_snapshot=record_snapshot, tier_config=ledger.get("tier_config")
    )


def _build_combined_tier_profile(
    account: dict,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    summary = build_tier_public_summary(account, as_of=as_of, tier_config=tier_config)
    benefits = build_benefits_public_summary(account, summary["tier_id"], as_of=as_of, tier_config=tier_config)
    return {**summary, **benefits}


def _append_mutation(account: dict, tx_type: str, description: str, amount_rp: int) -> dict:
    entry = {
        "id": f"BTX-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}",
        "time": datetime.now().isoformat(timespec="seconds"),
        "type": tx_type,
        "description": description,
        "amount_rp": int(amount_rp),
        "balance_after_rp": int(account["balance_rp"]),
    }
    account["mutations"].insert(0, entry)
    account["mutations"] = account["mutations"][:MAX_MUTATIONS]
    return entry


def _append_treasury_mutation(
    ledger: dict,
    tx_type: str,
    description: str,
    amount_rp: int,
    *,
    timestamp_iso: Optional[str] = None,
    extra: Optional[dict] = None,
) -> dict:
    treasury = ledger["treasury"]
    treasury["balance_rp"] = int(treasury.get("balance_rp", 0)) + int(amount_rp)
    entry = {
        "id": f"TR-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}",
        "time": timestamp_iso or datetime.now().isoformat(timespec="seconds"),
        "type": tx_type,
        "description": description,
        "amount_rp": int(amount_rp),
        "balance_after_rp": int(treasury["balance_rp"]),
    }
    if extra:
        for k, v in extra.items():
            if k not in entry:
                entry[k] = v
    treasury["mutations"].insert(0, entry)
    treasury["mutations"] = treasury["mutations"][:MAX_TREASURY_MUTATIONS]
    totals = treasury.setdefault("totals_by_type", {})
    totals[tx_type] = int(totals.get(tx_type, 0)) + int(amount_rp)
    return entry


_TREASURY_NON_REVENUE_TYPES = frozenset({
    "SHOP_TOPUP",
    "SHOP_CASHOUT",
    "FX_CONVERT_OUT",
    "FX_CONVERT_IN",
    "INVEST_BUY",
    "INVEST_SELL",
    "CASHBACK_REVERSAL",
    "TRANSFER_PENUTUPAN_AKUN",
    "TERM_DEPOSIT_OPEN",
    "TERM_DEPOSIT_MATURE_PRINCIPAL",
    "TERM_DEPOSIT_INTEREST",
    "TERM_DEPOSIT_BREAK_EARLY",
    CENTRAL_BANK_LOAN_IN_TX_TYPE,
    CENTRAL_BANK_INTEREST_TX_TYPE,
    CENTRAL_BANK_REPAYMENT_TX_TYPE,
})


def _compute_treasury_earned_today_rp(mutations: List[dict], today_prefix: str) -> int:
    return sum(
        int(m.get("amount_rp", 0))
        for m in mutations
        if int(m.get("amount_rp", 0)) > 0
        and str(m.get("type", "")) not in _TREASURY_NON_REVENUE_TYPES
        and str(m.get("time", "")).startswith(today_prefix)
    )


def _resolve_cb_bank_lock_cm(*, ledger_path: Optional[str] = None, lock_held: bool = False):
    if lock_held:
        return nullcontext()
    if ledger_path is None:
        return _bank_lock
    from file_lock import get_process_file_lock

    lock_dir = os.path.dirname(os.path.abspath(ledger_path)) or "."
    return get_process_file_lock(os.path.join(lock_dir, ".bank.lock"))


def _require_cb_strict_int(value, field_name: str, *, min_val: int = 0) -> int:
    if isinstance(value, bool) or type(value) is not int:
        raise ValueError(f"{field_name} harus berupa integer murni (tanpa bool atau float).")
    if value < min_val:
        raise ValueError(f"{field_name} minimal {min_val}.")
    return value


def _require_cb_non_empty_text(
    value, field_name: str, *, max_len: int = _CB_MAX_KEY_LENGTH
) -> str:
    if type(value) is not str:
        raise ValueError(f"{field_name} harus berupa string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} tidak boleh kosong.")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} maksimal {max_len} karakter.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} tidak boleh mengandung karakter kontrol.")
    return cleaned


def _normalize_cb_executed_at_wib(value) -> str:
    if value is None:
        return datetime.now(_CB_WIB_TZ).isoformat(timespec="seconds")
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=_CB_WIB_TZ) if value.tzinfo is None else value.astimezone(_CB_WIB_TZ)
        return dt.isoformat(timespec="seconds")
    if type(value) is str:
        raw = value.strip()
        if not raw:
            raise ValueError("executed_at_wib tidak boleh kosong.")
        normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError("executed_at_wib tidak memiliki format waktu ISO valid.") from exc
        dt = parsed.replace(tzinfo=_CB_WIB_TZ) if parsed.tzinfo is None else parsed.astimezone(_CB_WIB_TZ)
        return dt.isoformat(timespec="seconds")
    raise ValueError("executed_at_wib harus berupa string ISO, datetime, atau None.")


def has_cb_treasury_tx_key(
    idempotency_key: str,
    *,
    ledger_path: Optional[str] = None,
    lock_held: bool = False,
) -> Optional[dict]:
    """Kembalikan receipt permanen transaksi Bank Sentral di `treasury.cb_processed_tx_keys` atau None."""
    idem_key = _require_cb_non_empty_text(idempotency_key, "idempotency_key")
    target_path = os.path.abspath(ledger_path) if ledger_path is not None else BANK_LEDGER_PATH
    if not os.path.exists(target_path):
        return None
    with _resolve_cb_bank_lock_cm(ledger_path=ledger_path, lock_held=lock_held):
        ledger = _load_ledger_unlocked(strict=True, ledger_path=target_path)
        cb_keys = ledger.get("treasury", {}).get("cb_processed_tx_keys")
        if isinstance(cb_keys, dict) and isinstance(cb_keys.get(idem_key), dict):
            return copy.deepcopy(cb_keys[idem_key])
        return None


def apply_cb_treasury_loan(
    tx_id: str,
    idempotency_key: str,
    amount_rp: int,
    reason: str,
    actor: str,
    executed_at_wib: Optional[str] = None,
    *,
    ledger_path: Optional[str] = None,
    lock_held: bool = False,
) -> dict:
    """Kredit `ledger['treasury']` dari pinjaman Bank Sentral secara idempoten (tanpa sentuh company_cash/nasabah)."""
    clean_tx_id = _require_cb_non_empty_text(tx_id, "tx_id")
    idem_key = _require_cb_non_empty_text(idempotency_key, "idempotency_key")
    amt = _require_cb_strict_int(amount_rp, "amount_rp", min_val=1)
    clean_reason = _require_cb_non_empty_text(reason, "reason", max_len=_CB_MAX_REASON_LENGTH)
    clean_actor = _require_cb_non_empty_text(actor, "actor", max_len=_CB_MAX_ACTOR_LENGTH)
    ts_wib = _normalize_cb_executed_at_wib(executed_at_wib)
    target_path = os.path.abspath(ledger_path) if ledger_path is not None else BANK_LEDGER_PATH

    with _resolve_cb_bank_lock_cm(ledger_path=ledger_path, lock_held=lock_held):
        if os.path.exists(target_path):
            ledger = _load_ledger_unlocked(strict=True, ledger_path=target_path)
        else:
            ledger = _empty_ledger_store()
        treasury = ledger["treasury"]
        cb_keys = treasury.setdefault("cb_processed_tx_keys", {})
        if idem_key in cb_keys:
            existing = cb_keys[idem_key]
            if (
                not isinstance(existing, dict)
                or existing.get("op") != "cb_treasury_loan"
                or existing.get("amount_rp") != amt
            ):
                raise ValueError("idempotency_key Bank Sentral sudah digunakan dengan payload berbeda.")
            return {**copy.deepcopy(existing), "idempotent_replay": True}

        balance_before = int(treasury.get("balance_rp", 0))
        mut = _append_treasury_mutation(
            ledger,
            CENTRAL_BANK_LOAN_IN_TX_TYPE,
            f"Pinjaman Bank Sentral ({clean_tx_id}): {clean_reason}",
            amt,
            timestamp_iso=ts_wib,
            extra={
                "tx_id": clean_tx_id,
                "idempotency_key": idem_key,
                "actor": clean_actor,
                "reason": clean_reason,
                "executed_at_wib": ts_wib,
            },
        )
        balance_after = int(treasury["balance_rp"])
        receipt = {
            "op": "cb_treasury_loan",
            "tx_id": clean_tx_id,
            "idempotency_key": idem_key,
            "tx_type": CENTRAL_BANK_LOAN_IN_TX_TYPE,
            "amount_rp": amt,
            "reason": clean_reason,
            "actor": clean_actor,
            "executed_at_wib": ts_wib,
            "balance_before_rp": balance_before,
            "balance_after_rp": balance_after,
            "mutation_ids": [mut["id"]],
        }
        cb_keys[idem_key] = copy.deepcopy(receipt)
        _save_ledger_unlocked(ledger, ledger_path=target_path)
        return {**copy.deepcopy(receipt), "idempotent_replay": False}


def apply_cb_treasury_debit(
    tx_id: str,
    idempotency_key: str,
    interest_paid_rp: int,
    principal_repaid_rp: int,
    reason: str,
    actor: str,
    executed_at_wib: Optional[str] = None,
    *,
    ledger_path: Optional[str] = None,
    lock_held: bool = False,
) -> dict:
    """Debit `ledger['treasury']` untuk bunga dan/atau pelunasan pokok Bank Sentral (fail-closed & idempoten)."""
    clean_tx_id = _require_cb_non_empty_text(tx_id, "tx_id")
    idem_key = _require_cb_non_empty_text(idempotency_key, "idempotency_key")
    interest = _require_cb_strict_int(interest_paid_rp, "interest_paid_rp", min_val=0)
    principal = _require_cb_strict_int(principal_repaid_rp, "principal_repaid_rp", min_val=0)
    total_debit = interest + principal
    if total_debit <= 0:
        raise ValueError("Total interest_paid_rp + principal_repaid_rp harus > 0.")
    clean_reason = _require_cb_non_empty_text(reason, "reason", max_len=_CB_MAX_REASON_LENGTH)
    clean_actor = _require_cb_non_empty_text(actor, "actor", max_len=_CB_MAX_ACTOR_LENGTH)
    ts_wib = _normalize_cb_executed_at_wib(executed_at_wib)
    target_path = os.path.abspath(ledger_path) if ledger_path is not None else BANK_LEDGER_PATH

    with _resolve_cb_bank_lock_cm(ledger_path=ledger_path, lock_held=lock_held):
        if os.path.exists(target_path):
            ledger = _load_ledger_unlocked(strict=True, ledger_path=target_path)
        else:
            ledger = _empty_ledger_store()
        treasury = ledger["treasury"]
        cb_keys = treasury.setdefault("cb_processed_tx_keys", {})
        if idem_key in cb_keys:
            existing = cb_keys[idem_key]
            if (
                not isinstance(existing, dict)
                or existing.get("op") != "cb_treasury_debit"
                or existing.get("interest_paid_rp") != interest
                or existing.get("principal_repaid_rp") != principal
            ):
                raise ValueError("idempotency_key Bank Sentral sudah digunakan dengan payload berbeda.")
            return {**copy.deepcopy(existing), "idempotent_replay": True}

        balance_before = int(treasury.get("balance_rp", 0))
        if balance_before < total_debit:
            raise ValueError(
                f"Saldo treasury tidak mencukupi ({format_rupiah(balance_before)} / "
                f"butuh {format_rupiah(total_debit)})."
            )

        created_mutations: List[dict] = []
        meta = {
            "tx_id": clean_tx_id,
            "idempotency_key": idem_key,
            "actor": clean_actor,
            "reason": clean_reason,
            "executed_at_wib": ts_wib,
        }
        if interest > 0:
            created_mutations.append(
                _append_treasury_mutation(
                    ledger,
                    CENTRAL_BANK_INTEREST_TX_TYPE,
                    f"Pembayaran Bunga Bank Sentral ({clean_tx_id}): {clean_reason}",
                    -interest,
                    timestamp_iso=ts_wib,
                    extra=meta,
                )
            )
        if principal > 0:
            created_mutations.append(
                _append_treasury_mutation(
                    ledger,
                    CENTRAL_BANK_REPAYMENT_TX_TYPE,
                    f"Pelunasan Pokok Pinjaman Bank Sentral ({clean_tx_id}): {clean_reason}",
                    -principal,
                    timestamp_iso=ts_wib,
                    extra=meta,
                )
            )
        balance_after = int(treasury["balance_rp"])
        receipt = {
            "op": "cb_treasury_debit",
            "tx_id": clean_tx_id,
            "idempotency_key": idem_key,
            "interest_paid_rp": interest,
            "principal_repaid_rp": principal,
            "total_debit_rp": total_debit,
            "tx_types": [m["type"] for m in created_mutations],
            "reason": clean_reason,
            "actor": clean_actor,
            "executed_at_wib": ts_wib,
            "balance_before_rp": balance_before,
            "balance_after_rp": balance_after,
            "mutation_ids": [m["id"] for m in created_mutations],
        }
        cb_keys[idem_key] = copy.deepcopy(receipt)
        _save_ledger_unlocked(ledger, ledger_path=target_path)
        return {**copy.deepcopy(receipt), "idempotent_replay": False}


def _generate_account_number_unlocked(users_data: dict) -> str:
    existing = {
        _digits_only(u.get("account_number", ""))
        for u in users_data["users"].values()
        if isinstance(u, dict)
    }
    for _ in range(100):
        mid = f"{secrets.randbelow(10_000):04d}"
        end = f"{secrets.randbelow(10_000):04d}"
        candidate = f"8801-{mid}-{end}"
        if _digits_only(candidate) not in existing:
            return candidate
    raise RuntimeError("Gagal membuat nomor rekening unik.")


def _find_user_by_identifier_unlocked(users_data: dict, identifier: str) -> Optional[dict]:
    raw = (identifier or "").strip()
    if not raw:
        return None
    norm_u = _normalize_username(raw)
    if norm_u in users_data["users"]:
        return users_data["users"][norm_u]
    digits = _digits_only(raw)
    if len(digits) == 12 and digits.startswith("8801"):
        for rec in users_data["users"].values():
            if isinstance(rec, dict) and _digits_only(rec.get("account_number", "")) == digits:
                return rec
    return None


def _public_user(rec: Optional[dict]) -> Optional[dict]:
    if not isinstance(rec, dict):
        return None
    return {
        "username": rec.get("username", ""),
        "account_number": rec.get("account_number", ""),
        "display_name": rec.get("display_name") or rec.get("username", ""),
        "role": rec.get("role", "customer"),
        "blocked": bool(rec.get("blocked", False)),
        "block_reason": rec.get("block_reason", ""),
        "blocked_at": rec.get("blocked_at"),
        "blocked_by": rec.get("blocked_by"),
        "created_at": rec.get("created_at", ""),
    }


def _blocked_message(rec: dict) -> str:
    reason = (rec.get("block_reason") or "").strip()
    if reason:
        return f"Akun bank ini sedang diblokir oleh Otoritas Celeste Bank. Alasan: {reason}"
    return "Akun bank ini sedang diblokir oleh Otoritas Celeste Bank. Hubungi Admin Bank."


# ═══════════════════════════════════════════════════════════════
# OTP & PAYMENT INTENT HELPERS
# ═══════════════════════════════════════════════════════════════

def _mark_otp_status_unlocked(account: dict, otp_id: Optional[str], new_status: str) -> None:
    if not otp_id:
        return
    for msg in account.get("otp_inbox", []):
        if msg.get("id") == otp_id:
            msg["status"] = new_status
            break


def _refresh_otp_statuses(inbox: List[dict]) -> List[dict]:
    now = datetime.now()
    refreshed = []
    for msg in inbox:
        item = dict(msg)
        if item.get("status") == "active":
            try:
                if now > datetime.fromisoformat(item["expires_at"]):
                    item["status"] = "expired"
            except Exception:
                item["status"] = "expired"
        refreshed.append(item)
    return refreshed


def _cleanup_intents_unlocked(ledger: dict) -> bool:
    now = datetime.now()
    intents = ledger.get("payment_intents", {})
    changed = False
    to_delete = []
    for iid, intent in intents.items():
        if not isinstance(intent, dict):
            to_delete.append(iid)
            changed = True
            continue
        if intent.get("status") == "pending":
            try:
                if now > datetime.fromisoformat(intent["expires_at"]):
                    intent["status"] = "expired"
                    payer_acc = ledger["accounts"].get(intent.get("payer_username", ""))
                    if payer_acc:
                        _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
                    changed = True
            except Exception:
                intent["status"] = "expired"
                changed = True
        else:
            try:
                created_dt = datetime.fromisoformat(intent["created_at"])
                if (now - created_dt) > timedelta(hours=24):
                    to_delete.append(iid)
                    changed = True
            except Exception:
                to_delete.append(iid)
                changed = True
    for iid in to_delete:
        intents.pop(iid, None)
    return changed


def _push_otp_unlocked(account: dict, title: str, context: str, ttl_seconds: int = OTP_TTL_SECONDS) -> dict:
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = datetime.now()
    expires = now + timedelta(seconds=max(30, int(ttl_seconds)))
    msg = {
        "id": f"BOTP-{secrets.token_hex(4).upper()}",
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": expires.isoformat(timespec="seconds"),
        "title": title,
        "context": context,
        "code": code,
        "status": "active",
    }
    account["otp_inbox"].insert(0, msg)
    account["otp_inbox"] = account["otp_inbox"][:MAX_OTP_MESSAGES]
    return msg


def _public_card(card: Optional[dict]) -> Optional[dict]:
    if not isinstance(card, dict):
        return None
    return {
        "bank_name": card.get("bank_name", "Celeste Bank"),
        "holder_name": card.get("holder_name", ""),
        "last4": card.get("last4", "0000"),
        "expiry": card.get("expiry", "--/--"),
        "created_at": card.get("created_at", ""),
        "card_type": str(card.get("card_type", "STANDARD")).upper(),
        "card_tier": str(card.get("card_tier", "regular")).lower(),
        "has_full_details": bool(card.get("card_number_enc") and card.get("cvv_enc")),
    }


def _public_intent(intent: Optional[dict]) -> Optional[dict]:
    if not isinstance(intent, dict):
        return None
    base_rp = int(intent.get("base_amount_rp", intent.get("net_merchant_rp", intent.get("gross_amount_rp", 0))))
    tax_rp = int(intent.get("tax_rp", 0))
    total_charged = int(intent.get("total_charged_rp", intent.get("gross_amount_rp", base_rp + tax_rp)))
    merchant_amt = int(intent.get("merchant_amount_rp", intent.get("net_merchant_rp", base_rp)))
    return {
        "intent_id": intent.get("intent_id"),
        "payer_username": intent.get("payer_username"),
        "merchant_username": intent.get("merchant_username"),
        "merchant_account_number": intent.get("merchant_account_number"),
        "base_amount_rp": base_rp,
        "tax_pct": float(intent.get("tax_pct", 0.0)),
        "tax_rp": tax_rp,
        "total_charged_rp": total_charged,
        "merchant_amount_rp": merchant_amt,
        # Alias kompatibilitas
        "gross_amount_rp": total_charged,
        "net_merchant_rp": merchant_amt,
        "card_last4": intent.get("card_last4", "0000"),
        "payer_tier": intent.get("payer_tier", "regular"),
        "payer_tier_label": intent.get("payer_tier_label", "Regular"),
        "estimated_cashback_rate_pct": float(intent.get("estimated_cashback_rate_pct", 0.0)),
        "estimated_cashback_rp": int(intent.get("estimated_cashback_rp", 0)),
        "description": intent.get("description", ""),
        "attempts_left": int(intent.get("attempts_left", 0)),
        "created_at": intent.get("created_at"),
        "expires_at": intent.get("expires_at"),
        "status": intent.get("status", "pending"),
    }


def _compute_tax_rp(base_amount_rp: int, tax_pct: float) -> int:
    base = max(0, int(base_amount_rp))
    pct = max(0.0, float(tax_pct))
    return max(0, int(round(base * pct / 100.0)))


def _execute_three_way_settlement_unlocked(
    ledger: dict,
    payer_username: str,
    merchant_username: str,
    base_amount_rp: int,
    tax_pct: float,
    tax_rp: int,
    total_charged_rp: int,
    card_last4: str,
    description: str,
    intent_id: Optional[str] = None,
) -> dict:
    """Eksekusi settlement 3-arah atomik (tax-exclusive): payer -(base+tax), treasury (+tax), merchant (+base)."""
    payer_acc, _ = _ensure_account_unlocked(ledger, payer_username)
    merchant_acc, _ = _ensure_account_unlocked(ledger, merchant_username)

    now = datetime.now()
    payment_id = f"BPAY-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}"
    base = int(base_amount_rp)
    tax = int(tax_rp)
    total_charged = int(total_charged_rp)
    desc_clean = (description or "Pembayaran Merchant").strip()[:80]

    # Kurangi saldo pembayar (harga paket + pajak bank)
    payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) - total_charged
    pay_detail = (
        f"{desc_clean} (harga {format_rupiah(base)} + pajak {format_rupiah(tax)}) • {payment_id}"
        if tax > 0
        else f"{desc_clean} ({payment_id})"
    )
    _append_mutation(
        payer_acc,
        "PAYMENT",
        pay_detail,
        -total_charged,
    )

    if tax > 0:
        _append_treasury_mutation(
            ledger,
            "PAJAK_LANGGANAN",
            f"Pajak {tax_pct:g}% {desc_clean} ({payment_id})",
            tax,
        )

    # Kredit penuh harga paket (100%) ke rekening merchant Admin /app
    merchant_acc["balance_rp"] = int(merchant_acc.get("balance_rp", 0)) + base
    _append_mutation(
        merchant_acc,
        "SETTLEMENT",
        f"Terima penuh {desc_clean} • {payment_id}",
        base,
    )

    # Evaluasi tier pembayar & terapkan cashback pembelian/langganan secara Double-Entry dari Kas Bank
    tcfg = ledger.get("tier_config")
    payer_eval = _eval_customer_tier(payer_acc, record_snapshot=False, tier_config=tcfg)
    payer_tier = payer_eval["tier_id"]
    _cand_cb_rate, cand_cb_rp = calculate_purchase_cashback(
        payer_tier, base, tx_category="subscription", tier_config=tcfg
    )
    treasury_after_tax = int(ledger.get("treasury", {}).get("balance_rp", 0))
    cashback_rp = 0
    cb_rec: dict = {}
    cashback_skipped_reason: Optional[str] = None
    cashback_note: Optional[str] = None
    if cand_cb_rp > 0:
        if treasury_after_tax >= cand_cb_rp:
            cb_applied, cashback_rp, cb_rec = apply_purchase_cashback(
                payer_acc,
                payer_tier,
                payment_id,
                base,
                description=desc_clean,
                tx_category="subscription",
                tier_config=tcfg,
            )
            if cb_applied and cashback_rp > 0:
                _append_treasury_mutation(
                    ledger,
                    "CASHBACK",
                    f"Promo cashback {cb_rec['rate_pct']:g}% ({payer_eval['tier_label']}) {payer_username} • {desc_clean} • {payment_id}",
                    -cashback_rp,
                )
                payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) + cashback_rp
                _append_mutation(
                    payer_acc,
                    "CASHBACK",
                    f"Cashback {cb_rec['rate_pct']:g}% ({payer_eval['tier_label']}) • {desc_clean} • {payment_id}",
                    cashback_rp,
                )
                ledger["promo_cashback_total_rp"] = int(ledger.get("promo_cashback_total_rp", 0)) + cashback_rp
        else:
            cashback_rp = 0
            cashback_skipped_reason = "treasury_insufficient"
            cashback_note = (
                f"Cashback promo ({format_rupiah(cand_cb_rp)}) tidak dibayarkan karena "
                f"saldo Kas Bank tidak mencukupi ({format_rupiah(treasury_after_tax)})."
            )

    # Perbarui snapshot harian & evaluasi tier kedua pihak setelah transaksi selesai
    _eval_customer_tier(payer_acc, tier_config=tcfg)
    _eval_customer_tier(merchant_acc, tier_config=tcfg)

    record = {
        "payment_id": payment_id,
        "intent_id": intent_id,
        "time": now.isoformat(timespec="seconds"),
        "payer_username": payer_username,
        "payer_tier": payer_tier,
        "merchant_username": merchant_username,
        "card_last4": card_last4,
        "description": desc_clean,
        "base_amount_rp": base,
        "tax_pct": float(tax_pct),
        "tax_rp": tax,
        "total_charged_rp": total_charged,
        "merchant_amount_rp": base,
        "cashback_rate_pct": float(cb_rec.get("rate_pct", 0.0)) if cashback_rp > 0 else 0.0,
        "cashback_rp": int(cashback_rp),
        "cashback_skipped_reason": cashback_skipped_reason,
        "cashback_note": cashback_note,
        # Alias kompatibilitas
        "gross_amount_rp": total_charged,
        "net_merchant_rp": base,
        "status": "SETTLED",
        "refund_reason": None,
        "refunded_at": None,
    }
    ledger["payments"].insert(0, record)
    ledger["payments"] = ledger["payments"][:MAX_PAYMENTS]
    return dict(record)


# ═══════════════════════════════════════════════════════════════
# AUTENTIKASI & VAULT MULTI-AKUN INDEPENDEN CELESTE BANK
# ═══════════════════════════════════════════════════════════════

def has_bank_admin() -> bool:
    with _bank_lock:
        users_data = _load_users_unlocked()
        return any(
            isinstance(u, dict) and u.get("role") == "bank_admin"
            for u in users_data["users"].values()
        )


def _create_bank_user_unlocked(
    users_data: dict,
    ledger: dict,
    username: str,
    password: str,
    role: str = "customer",
    display_name: str = "",
) -> Tuple[bool, str, Optional[dict]]:
    uname = _normalize_username(username)
    if not _USERNAME_RE.match(uname):
        return False, "Username bank harus 3–32 karakter (huruf kecil, angka, titik, garis bawah, atau strip).", None
    if uname in users_data["users"]:
        return False, f"Username bank `{uname}` sudah terdaftar.", None
    if not password or len(password) < 6:
        return False, "Password minimal 6 karakter.", None

    salt, pw_hash = _hash_secret(password)
    acc_num = _generate_account_number_unlocked(users_data)
    clean_display = (display_name or uname).strip()[:40] or uname
    rec = {
        "username": uname,
        "account_number": acc_num,
        "display_name": clean_display,
        "role": role,
        "password_salt": salt,
        "password_hash": pw_hash,
        "blocked": False,
        "block_reason": "",
        "blocked_at": None,
        "blocked_by": None,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    users_data["users"][uname] = rec
    _ensure_account_unlocked(ledger, uname)
    _save_users_unlocked(users_data)
    _save_ledger_unlocked(ledger)
    return True, "Akun bank berhasil dibuat.", _public_user(rec)


def _create_session_unlocked(sessions_data: dict, username: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    sessions_data["sessions"][token] = {
        "username": username,
        "created_at": now_iso,
        "last_seen": now_iso,
        "expires_at": (now + SESSION_TTL).isoformat(timespec="seconds"),
    }
    _save_sessions_unlocked(sessions_data)
    return token


def _revoke_user_sessions_unlocked(sessions_data: dict, username: str) -> int:
    uname = _normalize_username(username)
    tokens_to_drop = [
        tok for tok, meta in sessions_data["sessions"].items()
        if isinstance(meta, dict) and meta.get("username") == uname
    ]
    for tok in tokens_to_drop:
        sessions_data["sessions"].pop(tok, None)

    for vid, vault in list(sessions_data["vaults"].items()):
        if not isinstance(vault, dict):
            sessions_data["vaults"].pop(vid, None)
            continue
        accounts = vault.get("accounts", {})
        if isinstance(accounts, dict):
            if uname in accounts:
                accounts.pop(uname, None)
            for acc_u, acc_tok in list(accounts.items()):
                if acc_tok in tokens_to_drop:
                    accounts.pop(acc_u, None)
        last_active = vault.get("last_active", {})
        if isinstance(last_active, dict):
            for p_key, p_val in list(last_active.items()):
                if p_val == uname:
                    remaining = list(accounts.keys()) if isinstance(accounts, dict) else []
                    if remaining:
                        last_active[p_key] = remaining[0]
                    else:
                        last_active.pop(p_key, None)
        if not accounts:
            sessions_data["vaults"].pop(vid, None)

    if tokens_to_drop:
        _save_sessions_unlocked(sessions_data)
    return len(tokens_to_drop)


def _sync_to_dev_vault(username: str, password: str) -> None:
    try:
        from dev_vault import stage_credential
        stage_credential("bank", username, password)
    except Exception:
        pass


def setup_first_bank_admin(username: str, password: str, confirm_password: str, display_name: str = "") -> Tuple[bool, str, Optional[str]]:
    if password != confirm_password:
        return False, "Konfirmasi password tidak cocok.", None

    with _bank_lock:
        users_data = _load_users_unlocked()
        if any(isinstance(u, dict) and u.get("role") == "bank_admin" for u in users_data["users"].values()):
            return False, "Akun Admin Bank sudah pernah dibuat.", None
        ledger = _load_ledger_unlocked()
        ok, msg, pub = _create_bank_user_unlocked(
            users_data, ledger, username, password, role="bank_admin", display_name=display_name or "Admin Celeste Bank"
        )
        if not ok or not pub:
            return False, msg, None
        sessions_data = _load_sessions_unlocked()
        token = _create_session_unlocked(sessions_data, pub["username"])
        sync_uname = pub["username"]
        sync_acc = pub["account_number"]
    _sync_to_dev_vault(sync_uname, password)
    return True, f"Admin Bank **{sync_uname}** (`{sync_acc}`) berhasil dibuat!", token


def register_bank_customer(
    username: str,
    password: str,
    confirm_password: str,
    display_name: str = "",
    actor_session_token: Optional[str] = None,
) -> Tuple[bool, str, Optional[str]]:
    if password != confirm_password:
        return False, "Konfirmasi password tidak cocok.", None

    actor = get_bank_session_user(actor_session_token) if actor_session_token else None
    is_bank_admin_override = bool(actor and actor.get("role") == "bank_admin")

    with _bank_lock:
        users_data = _load_users_unlocked()
        if not any(isinstance(u, dict) and u.get("role") == "bank_admin" for u in users_data["users"].values()):
            return False, "Sistem Celeste Bank belum diinisialisasi oleh Admin Bank.", None
        ledger = _load_ledger_unlocked()
        if not ledger["settings"].get("allow_bank_registration", True) and not is_bank_admin_override:
            return False, "Pendaftaran nasabah baru sedang ditutup oleh Admin Celeste Bank.", None
        ok, msg, pub = _create_bank_user_unlocked(
            users_data, ledger, username, password, role="customer", display_name=display_name
        )
        if not ok or not pub:
            return False, msg, None
        sessions_data = _load_sessions_unlocked()
        token = _create_session_unlocked(sessions_data, pub["username"])
        sync_uname = pub["username"]
        sync_acc = pub["account_number"]
    _sync_to_dev_vault(sync_uname, password)
    return True, f"Rekening **{sync_uname}** (`{sync_acc}`) berhasil dibuka!", token


def login_bank_user(username: str, password: str) -> Tuple[bool, str, Optional[str]]:
    uname = _normalize_username(username)
    if not uname or not password:
        return False, "Username dan password wajib diisi.", None

    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = _find_user_by_identifier_unlocked(users_data, uname)
        if not rec:
            return False, "Username atau nomor rekening bank tidak ditemukan.", None
        if not _verify_secret(password, rec.get("password_salt", ""), rec.get("password_hash", "")):
            return False, "Password salah.", None
        if rec.get("blocked"):
            return False, _blocked_message(rec), None
        sessions_data = _load_sessions_unlocked()
        token = _create_session_unlocked(sessions_data, rec["username"])
        sync_uname = rec["username"]
        sync_acc = rec["account_number"]
    _sync_to_dev_vault(sync_uname, password)
    return True, f"Selamat datang, **{sync_uname}** (`{sync_acc}`).", token


def logout_bank_user(session_token: Optional[str]) -> None:
    if not session_token:
        return
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        if sessions_data["sessions"].pop(session_token, None) is not None:
            _save_sessions_unlocked(sessions_data)


def get_bank_session_user(session_token: Optional[str]) -> Optional[dict]:
    if not session_token:
        return None
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        meta = sessions_data["sessions"].get(session_token)
        if not isinstance(meta, dict):
            return None
        uname = meta.get("username", "")
        users_data = _load_users_unlocked()
        rec = users_data["users"].get(uname)
        if not isinstance(rec, dict) or rec.get("blocked"):
            sessions_data["sessions"].pop(session_token, None)
            _save_sessions_unlocked(sessions_data)
            return None
        return _public_user(rec)


def require_bank_session(session_token: Optional[str]) -> dict:
    user = get_bank_session_user(session_token)
    if not user:
        raise gr.Error("Sesi Celeste Bank tidak valid, telah berakhir, atau akun Anda sedang diblokir.")
    return user


def _new_bank_vault_id() -> str:
    return f"{_BANK_VAULT_PREFIX}{secrets.token_urlsafe(24)}"


def _prune_bank_vault_unlocked(sessions_data: dict, users_data: dict, vault_id: str) -> Optional[dict]:
    vault = sessions_data["vaults"].get(vault_id)
    if not isinstance(vault, dict):
        return None
    accounts = vault.get("accounts")
    if not isinstance(accounts, dict):
        accounts = {}
        vault["accounts"] = accounts
    changed = False
    for uname, tok in list(accounts.items()):
        meta = sessions_data["sessions"].get(tok)
        rec = users_data["users"].get(uname)
        if (
            not isinstance(meta, dict)
            or meta.get("username") != uname
            or not isinstance(rec, dict)
            or rec.get("blocked")
        ):
            accounts.pop(uname, None)
            changed = True
    if not accounts:
        sessions_data["vaults"].pop(vault_id, None)
        return None
    if not isinstance(vault.get("last_active"), dict):
        vault["last_active"] = {}
        changed = True
    if changed:
        _save_sessions_unlocked(sessions_data)
    return vault


def attach_bank_session_to_vault(
    vault_id: Optional[str],
    session_token: str,
    set_active: bool = True,
) -> str:
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        users_data = _load_users_unlocked()
        meta = sessions_data["sessions"].get(session_token)
        if not isinstance(meta, dict):
            raise ValueError("Token sesi bank tidak valid.")
        uname = meta["username"]
        vid = (vault_id or "").strip()
        if not vid or not vid.startswith(_BANK_VAULT_PREFIX):
            vid = _new_bank_vault_id()
        vault = sessions_data["vaults"].get(vid)
        if not isinstance(vault, dict):
            vault = {"accounts": {}, "last_active": {}, "updated_at": ""}
            sessions_data["vaults"][vid] = vault
        vault.setdefault("accounts", {})[uname] = session_token
        last_active = vault.setdefault("last_active", {})
        if set_active or not last_active.get("bank"):
            last_active["bank"] = uname
        vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_sessions_unlocked(sessions_data)
        return vid


def list_bank_vault_accounts(vault_id: Optional[str]) -> List[dict]:
    vid = (vault_id or "").strip()
    if not vid:
        return []
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        users_data = _load_users_unlocked()
        vault = _prune_bank_vault_unlocked(sessions_data, users_data, vid)
        if not vault:
            return []
        result = []
        for uname in vault["accounts"].keys():
            rec = users_data["users"].get(uname)
            if not isinstance(rec, dict) or rec.get("blocked"):
                continue
            role_lbl = "ADMIN BANK" if rec.get("role") == "bank_admin" else "NASABAH"
            result.append({
                "username": uname,
                "account_number": rec.get("account_number", ""),
                "role": rec.get("role", "customer"),
                "label": f"{uname} ({role_lbl})",
            })
        return result


def resolve_bank_vault_boot(vault_id: Optional[str], preferred_username: str = "") -> Tuple[str, Optional[str], Optional[str]]:
    vid = (vault_id or "").strip()
    pref = _normalize_username(preferred_username)
    if not vid:
        return "", None, None
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        users_data = _load_users_unlocked()
        vault = _prune_bank_vault_unlocked(sessions_data, users_data, vid)
        if not vault:
            return "", None, None
        accounts = vault["accounts"]
        target = None
        if pref and pref in accounts:
            target = pref
        else:
            last = vault.get("last_active", {}).get("bank")
            if last and last in accounts:
                target = last
            else:
                target = next(iter(accounts.keys()), None)
        if not target:
            return "", None, None
        vault.setdefault("last_active", {})["bank"] = target
        vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_sessions_unlocked(sessions_data)
        return vid, accounts[target], target


def switch_bank_vault_account(vault_id: Optional[str], target_username: str) -> Tuple[Optional[str], Optional[str]]:
    vid = (vault_id or "").strip()
    target = _normalize_username(target_username)
    if not vid or not target:
        return None, None
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        users_data = _load_users_unlocked()
        vault = _prune_bank_vault_unlocked(sessions_data, users_data, vid)
        if not vault or target not in vault["accounts"]:
            return None, None
        vault.setdefault("last_active", {})["bank"] = target
        vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_sessions_unlocked(sessions_data)
        return vault["accounts"][target], target


def logout_bank_vault_account(vault_id: Optional[str], current_token: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    vid = (vault_id or "").strip()
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        users_data = _load_users_unlocked()
        removed_user = None
        if current_token:
            meta = sessions_data["sessions"].pop(current_token, None)
            if isinstance(meta, dict):
                removed_user = meta.get("username")
        if not vid or vid not in sessions_data["vaults"]:
            _save_sessions_unlocked(sessions_data)
            return None, None
        vault = sessions_data["vaults"][vid]
        accounts = vault.get("accounts", {})
        if removed_user and removed_user in accounts and accounts[removed_user] == current_token:
            accounts.pop(removed_user, None)
        for u, t in list(accounts.items()):
            if t == current_token:
                accounts.pop(u, None)
        vault = _prune_bank_vault_unlocked(sessions_data, users_data, vid)
        if not vault:
            _save_sessions_unlocked(sessions_data)
            return None, None
        next_user = next(iter(vault["accounts"].keys()), None)
        if next_user:
            vault.setdefault("last_active", {})["bank"] = next_user
            vault["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked(sessions_data)
            return vault["accounts"][next_user], next_user
        _save_sessions_unlocked(sessions_data)
        return None, None


def logout_all_bank_vault_accounts(vault_id: Optional[str], current_token: Optional[str] = None) -> None:
    vid = (vault_id or "").strip()
    with _bank_lock:
        sessions_data = _load_sessions_unlocked()
        if vid and vid in sessions_data["vaults"]:
            vault = sessions_data["vaults"].pop(vid, None)
            if isinstance(vault, dict):
                for tok in vault.get("accounts", {}).values():
                    sessions_data["sessions"].pop(tok, None)
        if current_token:
            sessions_data["sessions"].pop(current_token, None)
        _save_sessions_unlocked(sessions_data)


# ═══════════════════════════════════════════════════════════════
# API NASABAH CELESTE BANK (Kartu, Saldo, Kerja, OTP, Transfer P2P)
# ═══════════════════════════════════════════════════════════════

def get_bank_snapshot(session_or_username: str, is_token: bool = False) -> dict:
    """Ambil ringkasan rekening nasabah tanpa membocorkan hash/salt/plaintext CVV."""
    if is_token:
        user = require_bank_session(session_or_username)
        uname = user["username"]
    else:
        uname = _normalize_username(session_or_username)
        with _bank_lock:
            users_data = _load_users_unlocked()
            user = _public_user(users_data["users"].get(uname))

    today_prefix = date.today().isoformat()
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, changed = _ensure_account_unlocked(ledger, uname)
        if _cleanup_intents_unlocked(ledger):
            changed = True

        tier_info = None
        if not (user and user.get("role") == "bank_admin"):
            tcfg = ledger.get("tier_config")
            eval_res = _eval_customer_tier(acc, tier_config=tcfg)
            if eval_res.get("changed"):
                changed = True
            tier_info = _build_combined_tier_profile(acc, tier_config=tcfg)

        if changed:
            _save_ledger_unlocked(ledger)

        mutations = list(acc.get("mutations", []))
        inbox = _refresh_otp_statuses(acc.get("otp_inbox", []))
        active_otp_count = sum(1 for m in inbox if m.get("status") == "active")
        settings = dict(ledger["settings"])
        if user and user.get("role") == "bank_admin":
            treasury = ledger.get("treasury", {})
            balance_rp = int(treasury.get("balance_rp", 0))
            earned_today = _compute_treasury_earned_today_rp(treasury.get("mutations", []), today_prefix)
        else:
            balance_rp = int(acc.get("balance_rp", 0))
            earned_today = sum(
                int(m.get("amount_rp", 0))
                for m in mutations
                if int(m.get("amount_rp", 0)) > 0 and str(m.get("time", "")).startswith(today_prefix)
            )

    return {
        "username": uname,
        "account_number": user.get("account_number", "-") if user else "-",
        "display_name": user.get("display_name", uname) if user else uname,
        "role": user.get("role", "customer") if user else "customer",
        "blocked": bool(user.get("blocked", False)) if user else False,
        "block_reason": user.get("block_reason", "") if user else "",
        "balance_rp": balance_rp,
        "earned_today_rp": earned_today,
        "card": _public_card(acc.get("card")),
        "tier": tier_info,
        "mutations": mutations,
        "otp_inbox": inbox,
        "active_otp_count": active_otp_count,
        "settings": settings,
    }


def get_customer_tier_profile(
    session_or_username: str,
    is_token: bool = False,
    as_of: Optional[date] = None,
) -> Optional[dict]:
    """Ambil & evaluasi profil tier + kuota benefit + feature flags nasabah."""
    if is_token:
        user = require_bank_session(session_or_username)
        if user.get("role") == "bank_admin":
            return None
        uname = user["username"]
    else:
        uname = _normalize_username(session_or_username)

    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = users_data["users"].get(uname)
        if not isinstance(rec, dict) or rec.get("role") == "bank_admin":
            return None
        ledger = _load_ledger_unlocked()
        tcfg = ledger.get("tier_config")
        acc, changed = _ensure_account_unlocked(ledger, uname)
        eval_res = _eval_customer_tier(acc, as_of=as_of, tier_config=tcfg)
        if changed or eval_res.get("changed"):
            _save_ledger_unlocked(ledger)
        return _build_combined_tier_profile(acc, as_of=as_of, tier_config=tcfg)


def check_customer_feature_access(
    session_or_username: str,
    feature_key: str,
    is_token: bool = False,
) -> bool:
    """Cek apakah nasabah memiliki akses ke fitur lanjutan berdasarkan tier aktif."""
    profile = get_customer_tier_profile(session_or_username, is_token=is_token)
    if not profile:
        return False
    return has_feature_access(profile["tier_id"], feature_key)


def preview_transfer_quote(session_token: Optional[str], amount_raw) -> Optional[dict]:
    """Hitung estimasi biaya admin, kuota gratis tier, & pajak transfer secara read-only."""
    user = get_bank_session_user(session_token)
    if not user or user.get("role") == "bank_admin":
        return None
    if amount_raw is None or str(amount_raw).strip() == "":
        return None
    try:
        amount = parse_whole_number(amount_raw)
    except ValueError:
        return None
    if not 1 <= amount <= MAX_TRANSFER_PER_TX:
        return None

    uname = user["username"]
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        settings = ledger["settings"]
        tcfg = ledger.get("tier_config")
        base_fee_rp = max(0, int(settings.get("transfer_fee_rp", 0)))
        tax_pct = max(0.0, float(settings.get("transfer_tax_pct", 0.0)))
        eval_res = _eval_customer_tier(acc, record_snapshot=False, tier_config=tcfg)
        quote = quote_transfer_charges(acc, eval_res["tier_id"], amount, base_fee_rp, tax_pct, tier_config=tcfg)
        return {
            **quote,
            "tier_id": eval_res["tier_id"],
            "tier_label": eval_res["tier_label"],
        }


def create_demo_card(session_token: Optional[str], holder_name: str = "") -> Tuple[bool, str, Optional[str]]:
    user = require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak memiliki layanan kartu debit nasabah.", None
    uname = user["username"]
    clean_holder = (holder_name or uname).strip()[:28].upper() or uname.upper()

    full_number = "9999" + "".join(str(secrets.randbelow(10)) for _ in range(12))
    last4 = full_number[-4:]
    dummy_cvv = f"{secrets.randbelow(1_000):03d}"
    now = datetime.now()
    expiry = f"{now.month:02d}/{(now.year + 3) % 100:02d}"
    cvv_salt, cvv_hash = _hash_secret(dummy_cvv)
    card_number_enc = _encrypt_demo_field(full_number)
    cvv_enc = _encrypt_demo_field(dummy_cvv)

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        acc["card"] = {
            "bank_name": "Celeste Bank",
            "holder_name": clean_holder,
            "last4": last4,
            "expiry": expiry,
            "cvv_salt": cvv_salt,
            "cvv_hash": cvv_hash,
            "card_number_enc": card_number_enc,
            "cvv_enc": cvv_enc,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _eval_customer_tier(acc, tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)

    return (
        True,
        f"Kartu virtual `9999 •••• •••• {last4}` berhasil diterbitkan! "
        "Klik **Perlihatkan Nomor & CVV** kapan saja di bawah kartu untuk melihat nomor 16 digit & CVV lengkap.",
        dummy_cvv,
    )


def link_dummy_card(
    session_token: Optional[str],
    holder_name: str,
    card_number: str,
    expiry: str,
    cvv: str,
) -> Tuple[bool, str]:
    user = require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak memiliki layanan kartu debit nasabah."
    uname = user["username"]
    clean_holder = (holder_name or uname).strip()[:28].upper()
    digits = re.sub(r"[\s-]+", "", card_number or "")
    cvv_clean = (cvv or "").strip()

    if not digits.isdigit() or len(digits) != 16:
        return False, "Nomor kartu simulasi harus tepat 16 digit angka."
    if not digits.startswith("9999"):
        return False, "Demi keamanan simulasi, gunakan nomor fiktif 16 digit yang diawali 9999."
    ok_exp, exp_or_err = _validate_expiry_str(expiry, check_not_expired=True)
    if not ok_exp:
        return False, exp_or_err
    if not cvv_clean.isdigit() or len(cvv_clean) != 3:
        return False, "CVV simulasi harus tepat 3 digit angka."

    last4 = digits[-4:]
    cvv_salt, cvv_hash = _hash_secret(cvv_clean)
    card_number_enc = _encrypt_demo_field(digits)
    cvv_enc = _encrypt_demo_field(cvv_clean)

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        acc["card"] = {
            "bank_name": "Celeste Bank",
            "holder_name": clean_holder,
            "last4": last4,
            "expiry": exp_or_err,
            "cvv_salt": cvv_salt,
            "cvv_hash": cvv_hash,
            "card_number_enc": card_number_enc,
            "cvv_enc": cvv_enc,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _eval_customer_tier(acc, tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)

    return True, f"Kartu simulasi `9999 •••• •••• {last4}` berhasil dihubungkan."


def get_revealed_card_details(session_token: Optional[str]) -> Tuple[bool, str, Optional[dict]]:
    user = require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak memiliki kartu debit nasabah.", None
    uname = user["username"]

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc = ledger["accounts"].get(uname)
        card = acc.get("card") if isinstance(acc, dict) else None
        if not isinstance(card, dict):
            return False, "Anda belum memiliki kartu debit virtual.", None
        enc_num = card.get("card_number_enc")
        enc_cvv = card.get("cvv_enc")
        expiry = card.get("expiry", "--/--")
        holder = card.get("holder_name", uname.upper())
        last4 = card.get("last4", "0000")

    if not enc_num or not enc_cvv:
        return (
            False,
            "Kartu Anda belum memiliki detail terenkripsi lengkap. Silakan terbitkan ulang atau simpan ulang kartu manual.",
            None,
        )
    full_num = _decrypt_demo_field(enc_num)
    cvv_val = _decrypt_demo_field(enc_cvv)
    if not full_num or not cvv_val or len(full_num) != 16:
        return False, "Detail kartu tidak dapat dibaca. Silakan terbitkan ulang kartu Anda.", None

    return True, "", {
        "card_number_raw": full_num,
        "card_number_formatted": _format_card_number(full_num),
        "cvv": cvv_val,
        "expiry": expiry,
        "holder_name": holder,
        "last4": last4,
    }


def claim_work_job(session_token: Optional[str], job_id: str) -> Tuple[bool, str]:
    """Jalur kerja legacy dinonaktifkan (fail-closed) agar tidak mencetak saldo tanpa lawan treasury."""
    return False, LEGACY_WORK_ENDPOINT_DISABLED_MSG


def deposit_wallet(session_token: Optional[str], amount_raw, note: str = "") -> Tuple[bool, str]:
    user = require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak memiliki saldo rekening pribadi; pendapatan bank dicatat otomatis di Kas Bank."
    if amount_raw is None or str(amount_raw).strip() == "":
        return False, "Masukkan nominal Rupiah terlebih dahulu."
    try:
        amount = parse_whole_number(amount_raw)
    except ValueError:
        return False, "Nominal harus berupa angka bulat."
    if amount <= 0:
        return False, "Nominal deposit harus lebih dari Rp 0."
    if amount > MAX_DEPOSIT_PER_TX:
        return False, f"Batas maksimal satu kali deposit adalah {format_rupiah(MAX_DEPOSIT_PER_TX)}."

    uname = user["username"]
    desc = (note or "").strip()[:60] or "Deposit Bebas (Simulasi)"

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        acc["balance_rp"] = int(acc.get("balance_rp", 0)) + amount
        _append_mutation(acc, "DEPOSIT", desc, amount)
        _eval_customer_tier(acc, tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)
        new_bal = int(acc["balance_rp"])

    return True, f"Deposit berhasil: +{format_rupiah(amount)} → Saldo: **{format_rupiah(new_bal)}**."


def push_test_otp(session_token: Optional[str]) -> dict:
    user = require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        raise gr.Error("Akun Admin Bank tidak memiliki Kotak Masuk OTP nasabah.")
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, user["username"])
        msg = _push_otp_unlocked(
            acc,
            title="Uji Coba Verifikasi OTP Celeste Bank",
            context="Simulasi kode verifikasi pembayaran (berlaku selama 5 menit).",
            ttl_seconds=OTP_TTL_SECONDS,
        )
        _save_ledger_unlocked(ledger)
    return msg


def transfer_between_users(
    session_token: Optional[str],
    recipient_identifier: str,
    amount_raw,
    note: str = "",
    idempotency_key: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Transfer P2P antar nasabah Celeste Bank (mendukung username atau nomor rekening 8801-XXXX-XXXX).
    - Memisahkan mutasi pengirim: TRANSFER_OUT (pokok), BIAYA_TRANSFER (admin), dan PAJAK_TRANSFER (pajak).
    - Kuota transfer gratis tier (Premium 20/bln, Priority 100/bln) hanya membebaskan biaya admin;
      pajak transfer tetap berlaku dan dicatat terpisah.
    - Mendukung `idempotency_key` opsional untuk mencegah eksekusi & pemotongan ganda.
    """
    sender = require_bank_session(session_token)
    if sender.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak dapat melakukan transfer antar nasabah."
    sender_uname = sender["username"]

    if amount_raw is None or str(amount_raw).strip() == "":
        return False, "Masukkan nominal transfer terlebih dahulu."
    try:
        amount = parse_whole_number(amount_raw)
    except ValueError:
        return False, "Nominal transfer harus berupa angka bulat."
    if amount <= 0:
        return False, "Nominal transfer harus lebih dari Rp 0."
    if amount > MAX_TRANSFER_PER_TX:
        return False, "Nominal transfer melebihi batas."

    clean_note = (note or "").strip()[:60]
    clean_idem = (idempotency_key or "").strip()[:80]
    scoped_idem_key = f"{sender_uname}:{clean_idem}" if clean_idem else ""

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        if scoped_idem_key:
            cached = ledger.get("transfer_idempotency", {}).get(scoped_idem_key)
            if isinstance(cached, dict):
                return bool(cached.get("ok", True)), str(cached.get("message", "Transfer sudah diproses sebelumnya."))

        users_data = _load_users_unlocked()
        sender_rec = users_data["users"].get(sender_uname)
        if not isinstance(sender_rec, dict) or sender_rec.get("blocked"):
            return False, "Rekening pengirim sedang diblokir."

        recipient_rec = _find_user_by_identifier_unlocked(users_data, recipient_identifier)
        if not recipient_rec:
            return False, "Rekening penerima tidak ditemukan. Masukkan username atau nomor rekening `8801-XXXX-XXXX` yang valid."
        if recipient_rec.get("role") == "bank_admin":
            return False, "Transfer ditolak: akun Admin Bank tidak dapat menerima transfer antar nasabah."
        recipient_uname = recipient_rec["username"]
        if recipient_uname == sender_uname:
            return False, "Tidak dapat melakukan transfer ke rekening sendiri."
        if recipient_rec.get("blocked"):
            return False, f"Transfer ditolak: rekening penerima `{recipient_uname}` sedang diblokir oleh Otoritas Celeste Bank."

        settings = ledger["settings"]
        base_fee_rp = max(0, int(settings.get("transfer_fee_rp", 0)))
        tax_pct = max(0.0, float(settings.get("transfer_tax_pct", 0.0)))

        sender_acc, _ = _ensure_account_unlocked(ledger, sender_uname)
        recipient_acc, _ = _ensure_account_unlocked(ledger, recipient_uname)

        tcfg = ledger.get("tier_config")
        sender_eval = _eval_customer_tier(sender_acc, record_snapshot=False, tier_config=tcfg)
        sender_tier = sender_eval["tier_id"]
        quote = quote_transfer_charges(sender_acc, sender_tier, amount, base_fee_rp, tax_pct, tier_config=tcfg)
        fee_waived = bool(quote["fee_waived"])
        fee_rp = int(quote["effective_fee_rp"])
        tax_rp = int(quote["tax_rp"])
        total_debit = int(quote["total_debit_rp"])

        sender_bal = int(sender_acc.get("balance_rp", 0))
        if sender_bal < total_debit:
            return (
                False,
                f"Saldo tidak cukup ({format_rupiah(sender_bal)} / butuh {format_rupiah(total_debit)} "
                f"termasuk biaya admin {format_rupiah(fee_rp)} & pajak {format_rupiah(tax_rp)}).",
            )

        transfer_id = f"BTR-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3).upper()}"
        note_suffix = f" ({clean_note})" if clean_note else ""

        # Pencatatan mutasi pengirim terpisah: pokok, biaya admin, dan pajak
        sender_acc["balance_rp"] = sender_bal - amount
        _append_mutation(
            sender_acc,
            "TRANSFER_OUT",
            f"Transfer ke {recipient_uname} [{recipient_rec['account_number']}]{note_suffix} • {transfer_id}",
            -amount,
        )
        if fee_rp > 0:
            sender_acc["balance_rp"] = int(sender_acc["balance_rp"]) - fee_rp
            _append_mutation(
                sender_acc,
                "BIAYA_TRANSFER",
                f"Biaya admin transfer ke {recipient_uname} • {transfer_id}",
                -fee_rp,
            )
        if tax_rp > 0:
            sender_acc["balance_rp"] = int(sender_acc["balance_rp"]) - tax_rp
            _append_mutation(
                sender_acc,
                "PAJAK_TRANSFER",
                f"Pajak transfer {tax_pct:g}% ke {recipient_uname} • {transfer_id}",
                -tax_rp,
            )

        record_transfer_quota_usage(sender_acc, sender_tier, transfer_id, fee_waived)

        # Log audit transfer untuk panel Admin (pokok, pajak, biaya admin / gratis kuota tier)
        transfer_log = ledger.setdefault("transfer_log", [])
        transfer_log.insert(0, {
            "transfer_id": transfer_id,
            "time": datetime.now().isoformat(timespec="seconds"),
            "sender_username": sender_uname,
            "recipient_username": recipient_uname,
            "sender_tier": sender_tier,
            "amount_rp": int(amount),
            "tax_pct": float(tax_pct),
            "tax_rp": int(tax_rp),
            "base_fee_rp": int(base_fee_rp),
            "fee_rp": int(fee_rp),
            "fee_waived": bool(fee_waived),
        })
        del transfer_log[MAX_TRANSFER_LOG:]

        recipient_acc["balance_rp"] = int(recipient_acc.get("balance_rp", 0)) + amount
        _append_mutation(
            recipient_acc,
            "TRANSFER_IN",
            f"Transfer dari {sender_uname} [{sender_rec['account_number']}]{note_suffix} • {transfer_id}",
            amount,
        )

        if fee_rp > 0:
            _append_treasury_mutation(
                ledger,
                "BIAYA_TRANSFER",
                f"Biaya transfer {sender_uname} → {recipient_uname} ({transfer_id})",
                fee_rp,
            )
        if tax_rp > 0:
            _append_treasury_mutation(
                ledger,
                "PAJAK_TRANSFER",
                f"Pajak transfer {tax_pct:g}% {sender_uname} → {recipient_uname} ({transfer_id})",
                tax_rp,
            )

        _eval_customer_tier(sender_acc, tier_config=tcfg)
        _eval_customer_tier(recipient_acc, tier_config=tcfg)

        new_sender_bal = int(sender_acc["balance_rp"])
        rem_quota = max(0, int(quote["quota"]["remaining"]) - (1 if fee_waived else 0))
        if fee_waived:
            fee_note = f"biaya admin **GRATIS** (kuota {sender_eval['tier_label']}, sisa {rem_quota}/{quote['quota']['limit']})"
        elif fee_rp > 0:
            fee_note = f"biaya admin {format_rupiah(fee_rp)}"
        else:
            fee_note = "biaya admin Rp 0"
        tax_note = f", pajak {format_rupiah(tax_rp)}" if tax_rp > 0 else ""
        msg = (
            f"Transfer **{format_rupiah(amount)}** ke **{recipient_uname}** (`{recipient_rec['account_number']}`) "
            f"berhasil ({fee_note}{tax_note}). Saldo Anda sekarang: **{format_rupiah(new_sender_bal)}**."
        )

        if scoped_idem_key:
            idem_map = ledger.setdefault("transfer_idempotency", {})
            idem_map[scoped_idem_key] = {
                "ok": True,
                "transfer_id": transfer_id,
                "message": msg,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            if len(idem_map) > MAX_TRANSFER_IDEMPOTENCY:
                for old_k in list(idem_map.keys())[:len(idem_map) - MAX_TRANSFER_IDEMPOTENCY]:
                    idem_map.pop(old_k, None)

        _save_ledger_unlocked(ledger)

    return True, msg


# ═══════════════════════════════════════════════════════════════
# OTORITAS BANK (KHUSUS role == 'bank_admin')
# ═══════════════════════════════════════════════════════════════

def _require_bank_admin(session_token: Optional[str]) -> dict:
    user = require_bank_session(session_token)
    if user.get("role") != "bank_admin":
        raise gr.Error("Akses ditolak: fitur ini khusus Admin Celeste Bank.")
    return user


def get_bank_settings() -> dict:
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        return dict(ledger["settings"])


def update_bank_settings(
    session_token: Optional[str],
    subscription_tax_pct,
    transfer_fee_rp,
    transfer_tax_pct,
    allow_bank_registration: bool,
) -> Tuple[bool, str, dict]:
    from numeric_input import parse_finite_number

    _require_bank_admin(session_token)
    try:
        sub_tax = parse_finite_number(subscription_tax_pct)
        trf_tax = parse_finite_number(transfer_tax_pct)
    except ValueError:
        return False, "Tarif pajak harus berupa angka terbatas yang valid.", get_bank_settings()

    try:
        if isinstance(transfer_fee_rp, float):
            raise ValueError
        fee_rp = parse_whole_number(transfer_fee_rp)
    except ValueError:
        return False, "Biaya admin transfer harus berupa nominal Rupiah bulat.", get_bank_settings()

    if not (0.0 <= sub_tax <= 50.0):
        return False, "Tarif pajak langganan harus di antara 0% dan 50%.", get_bank_settings()
    if fee_rp < 0:
        return False, "Biaya admin transfer tidak boleh bernilai negatif.", get_bank_settings()
    if fee_rp > MAX_MONTHLY_ADMIN_FEE_RP:
        return False, f"Biaya admin transfer maksimal {format_rupiah(MAX_MONTHLY_ADMIN_FEE_RP)}.", get_bank_settings()
    if not (0.0 <= trf_tax <= 50.0):
        return False, "Tarif pajak transfer harus di antara 0% dan 50%.", get_bank_settings()

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        ledger["settings"] = {
            "subscription_tax_pct": round(sub_tax, 2),
            "transfer_fee_rp": fee_rp,
            "transfer_tax_pct": round(trf_tax, 2),
            "allow_bank_registration": bool(allow_bank_registration),
        }
        _save_ledger_unlocked(ledger)
        saved = dict(ledger["settings"])

    return (
        True,
        f"Kebijakan Bank diperbarui: Pajak Langganan **{saved['subscription_tax_pct']:g}%**, "
        f"Biaya Transfer **{format_rupiah(saved['transfer_fee_rp'])}**, "
        f"Pajak Transfer **{saved['transfer_tax_pct']:g}%**.",
        saved,
    )


def list_bank_accounts_for_authority(session_token: Optional[str]) -> List[dict]:
    _require_bank_admin(session_token)
    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        items = []
        changed = False
        for uname, rec in sorted(users_data["users"].items()):
            if not isinstance(rec, dict):
                continue
            acc, c_acc = _ensure_account_unlocked(ledger, uname)
            if c_acc:
                changed = True
            card = acc.get("card") if isinstance(acc, dict) else None
            if rec.get("role") == "bank_admin":
                tier_id = "-"
                tier_label = "-"
                tier_info: dict = {}
            else:
                tcfg = ledger.get("tier_config")
                eval_res = _eval_customer_tier(acc, tier_config=tcfg)
                if eval_res.get("changed"):
                    changed = True
                tier_id = eval_res["tier_id"]
                tier_label = eval_res["tier_label"]
                tier_info = build_tier_public_summary(acc, tier_config=tcfg)
            items.append({
                "username": uname,
                "account_number": rec.get("account_number", "-"),
                "display_name": rec.get("display_name", uname),
                "role": rec.get("role", "customer"),
                "tier": tier_id,
                "tier_label": tier_label,
                "grace_pending_tier": tier_info.get("downgrade_pending_tier"),
                "grace_pending_label": tier_info.get("downgrade_pending_label"),
                "grace_days_remaining": int(tier_info.get("grace_days_remaining", 0) or 0),
                "grace_expires_at": tier_info.get("downgrade_grace_expires_at"),
                "override_active": bool(tier_info.get("manual_override_active", False)),
                "override_locked": bool(tier_info.get("manual_override_locked", False)),
                "override_expires_at": tier_info.get("manual_override_expires_at"),
                "override_days_remaining": int(tier_info.get("manual_override_days_remaining", 0) or 0),
                "avg_balance_30d_rp": int(tier_info.get("avg_balance_30d_rp", 0) or 0),
                "balance_rp": int(acc.get("balance_rp", 0)) if isinstance(acc, dict) else 0,
                "has_card": bool(isinstance(card, dict)),
                "card_last4": card.get("last4", "-") if isinstance(card, dict) else "-",
                "blocked": bool(rec.get("blocked", False)),
                "block_reason": rec.get("block_reason", ""),
                "created_at": rec.get("created_at", ""),
            })
        if changed:
            _save_ledger_unlocked(ledger)
        return items


def _apply_account_block(target: dict, blocked: bool, actor: str, reason: str) -> None:
    target["blocked"] = bool(blocked)
    target["block_reason"] = (reason or "Pelanggaran kebijakan Celeste Bank") if blocked else ""
    target["blocked_at"] = datetime.now().isoformat(timespec="seconds") if blocked else None
    target["blocked_by"] = actor if blocked else None


def _prepare_control_account_block_unlocked(username: str, blocked: bool):
    """Prepare a status-only write for the paired Vault, with the Bank lock held."""
    users_data = _load_users_unlocked(strict=True)
    target = users_data["users"].get(username)
    if not isinstance(target, dict) or target.get("role", "customer") != "customer":
        return False, None
    if bool(target.get("blocked")) == blocked:
        return True, None
    _apply_account_block(target, blocked, "Control Plane", "Diblokir melalui Control Plane")
    return True, users_data


def set_bank_account_block(
    session_token: Optional[str],
    target_identifier: str,
    blocked: bool,
    reason: str = "",
) -> Tuple[bool, str]:
    admin = _require_bank_admin(session_token)
    clean_reason = (reason or "").strip()[:160]

    with _bank_lock:
        users_data = _load_users_unlocked()
        target = _find_user_by_identifier_unlocked(users_data, target_identifier)
        if not target:
            return False, "Akun nasabah tidak ditemukan."
        if target.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak dapat diblokir."

        target_uname = target["username"]
        _apply_account_block(target, blocked, admin["username"], clean_reason)
        _save_users_unlocked(users_data)
        if blocked:
            # Cabut seluruh sesi aktif & vault
            sessions_data = _load_sessions_unlocked()
            revoked_sessions = _revoke_user_sessions_unlocked(sessions_data, target_uname)

            # Batalkan seluruh payment intent pending terkait nasabah ini (sebagai payer atau merchant)
            ledger = _load_ledger_unlocked()
            cancelled_intents = 0
            for intent in ledger.get("payment_intents", {}).values():
                if not isinstance(intent, dict) or intent.get("status") != "pending":
                    continue
                if intent.get("payer_username") == target_uname or intent.get("merchant_username") == target_uname:
                    intent["status"] = "cancelled"
                    payer_acc = ledger["accounts"].get(intent.get("payer_username", ""))
                    if payer_acc:
                        _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
                    cancelled_intents += 1
            if cancelled_intents > 0:
                _save_ledger_unlocked(ledger)

            return (
                True,
                f"Akun **{target_uname}** (`{target['account_number']}`) **DIBLOKIR**. "
                f"Sesi dicabut: **{revoked_sessions}**, transaksi pending dibatalkan: **{cancelled_intents}**.",
            )
        else:
            return (
                True,
                f"Blokir akun **{target_uname}** (`{target['account_number']}`) telah **DIBUKA**. "
                "Nasabah dapat kembali masuk dan bertransaksi.",
            )


def get_bank_treasury_report(session_token: Optional[str]) -> dict:
    _require_bank_admin(session_token)
    today_prefix = date.today().isoformat()
    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        treasury = ledger.get("treasury", {})
        mutations = list(treasury.get("mutations", []))
        payments = [dict(p) for p in ledger.get("payments", []) if isinstance(p, dict)]
        # Pendapatan kumulatif memakai akumulator per tipe (tidak terpangkas batas riwayat mutasi kas).
        totals = treasury.get("totals_by_type") if isinstance(treasury.get("totals_by_type"), dict) else {}
        tax_total = int(totals.get("PAJAK_LANGGANAN", 0)) + int(totals.get("REFUND_PAJAK", 0))
        fee_total = int(totals.get("BIAYA_TRANSFER", 0))
        trf_tax_total = int(totals.get("PAJAK_TRANSFER", 0))
        payroll_tax_total = int(totals.get("PAYROLL_TAX", 0))
        shop_cashout_fee_total = int(totals.get("SHOP_CASHOUT_FEE", 0))
        shop_topup_spread_total = int(totals.get("SHOP_TOPUP_SPREAD", 0))
        shop_fee_total = shop_cashout_fee_total + shop_topup_spread_total
        shop_topup_principal_total = int(totals.get("SHOP_TOPUP", 0))
        shop_cashout_payout_total = int(totals.get("SHOP_CASHOUT", 0))
        fx_spread_total = int(totals.get("FX_SPREAD", 0))
        fx_buy_principal_total = int(totals.get("FX_CONVERT_OUT", 0))
        fx_sell_payout_total = int(totals.get("FX_CONVERT_IN", 0))
        invest_fee_total = int(totals.get("INVEST_FEE", 0))
        invest_buy_principal_total = int(totals.get("INVEST_BUY", 0))
        invest_sell_payout_total = int(totals.get("INVEST_SELL", 0))
        monthly_admin_fee_total = int(totals.get("MONTHLY_ADMIN_FEE", 0))
        term_deposit_open_total = int(totals.get("TERM_DEPOSIT_OPEN", 0))
        term_deposit_mature_principal_total = int(totals.get("TERM_DEPOSIT_MATURE_PRINCIPAL", 0))
        term_deposit_interest_total = int(totals.get("TERM_DEPOSIT_INTEREST", 0))
        term_deposit_break_early_total = int(totals.get("TERM_DEPOSIT_BREAK_EARLY", 0))
        term_deposit_penalty_total = int(totals.get("TERM_DEPOSIT_PENALTY", 0))
        cb_loan_in_total = int(totals.get(CENTRAL_BANK_LOAN_IN_TX_TYPE, 0))
        cb_interest_total = int(totals.get(CENTRAL_BANK_INTEREST_TX_TYPE, 0))
        cb_repayment_total = int(totals.get(CENTRAL_BANK_REPAYMENT_TX_TYPE, 0))
        priority_fee_total = fx_spread_total + invest_fee_total
        treasury_cashback_total = int(totals.get("CASHBACK", 0))
        treasury_cashback_reversal_total = int(totals.get("CASHBACK_REVERSAL", 0))
        treasury_cashback_net_rp = -(treasury_cashback_total + treasury_cashback_reversal_total)
        earned_today = _compute_treasury_earned_today_rp(mutations, today_prefix)
        customers = [
            u for u in users_data["users"].values()
            if isinstance(u, dict) and u.get("role") != "bank_admin"
        ]
        active_customers = sum(1 for u in customers if not u.get("blocked"))
        blocked_customers = sum(1 for u in customers if u.get("blocked"))

        # Distribusi tier nasabah (akun bank_admin dikecualikan)
        tier_counts = {tid: 0 for tid in TIER_DEFINITIONS}
        grace_count = 0
        override_count = 0
        total_customer_arrears_rp = 0
        customers_with_arrears_count = 0
        ledger_changed = False
        for rec in customers:
            acc, c_acc = _ensure_account_unlocked(ledger, rec.get("username", ""))
            if c_acc:
                ledger_changed = True
            tcfg = ledger.get("tier_config")
            ev = _eval_customer_tier(acc, tier_config=tcfg)
            if ev.get("changed"):
                ledger_changed = True
            tier_counts[ev["tier_id"]] = tier_counts.get(ev["tier_id"], 0) + 1
            info = build_tier_public_summary(acc, tier_config=tcfg)
            if info.get("downgrade_pending_tier"):
                grace_count += 1
            if info.get("manual_override_active"):
                override_count += 1
            arr_rp = max(0, int(acc.get("total_arrears_rp", 0) or 0))
            if arr_rp > 0:
                total_customer_arrears_rp += arr_rp
                customers_with_arrears_count += 1
        if ledger_changed:
            _save_ledger_unlocked(ledger)

        tax_income_rp = tax_total + trf_tax_total + payroll_tax_total
        admin_fee_income_rp = fee_total + shop_fee_total + priority_fee_total + monthly_admin_fee_total + term_deposit_penalty_total
        cashback_paid_rp = int(ledger.get("promo_cashback_total_rp", 0))
        income_total_rp = tax_income_rp + admin_fee_income_rp
        return {
            "balance_rp": int(treasury.get("balance_rp", 0)),
            "earned_today_rp": earned_today,
            "subscription_tax_total_rp": tax_total,
            "transfer_fee_total_rp": fee_total,
            "transfer_tax_total_rp": trf_tax_total,
            "payroll_tax_total_rp": payroll_tax_total,
            "shop_cashout_fee_total_rp": shop_cashout_fee_total,
            "shop_topup_spread_total_rp": shop_topup_spread_total,
            "shop_fee_income_total_rp": shop_fee_total,
            "shop_topup_principal_total_rp": shop_topup_principal_total,
            "shop_cashout_payout_total_rp": shop_cashout_payout_total,
            "fx_spread_total_rp": fx_spread_total,
            "fx_buy_principal_total_rp": fx_buy_principal_total,
            "fx_sell_payout_total_rp": fx_sell_payout_total,
            "invest_fee_total_rp": invest_fee_total,
            "invest_buy_principal_total_rp": invest_buy_principal_total,
            "invest_sell_payout_total_rp": invest_sell_payout_total,
            "monthly_admin_fee_total_rp": monthly_admin_fee_total,
            "term_deposit_open_total_rp": term_deposit_open_total,
            "term_deposit_mature_principal_total_rp": term_deposit_mature_principal_total,
            "term_deposit_interest_total_rp": term_deposit_interest_total,
            "term_deposit_break_early_total_rp": term_deposit_break_early_total,
            "term_deposit_penalty_total_rp": term_deposit_penalty_total,
            "central_bank_loan_in_total_rp": cb_loan_in_total,
            "central_bank_interest_total_rp": cb_interest_total,
            "central_bank_repayment_total_rp": cb_repayment_total,
            "total_customer_arrears_rp": total_customer_arrears_rp,
            "customers_with_arrears_count": customers_with_arrears_count,
            "priority_fee_income_total_rp": priority_fee_total,
            "treasury_cashback_total_rp": treasury_cashback_total,
            "treasury_cashback_reversal_total_rp": treasury_cashback_reversal_total,
            "treasury_cashback_net_rp": treasury_cashback_net_rp,
            "promo_cashback_total_rp": cashback_paid_rp,
            "tax_income_total_rp": tax_income_rp,
            "admin_fee_income_total_rp": admin_fee_income_rp,
            "tax_and_fee_income_total_rp": income_total_rp,
            "cashback_paid_total_rp": cashback_paid_rp,
            "net_after_cashback_rp": income_total_rp - cashback_paid_rp,
            "tier_counts": tier_counts,
            "grace_customers_count": grace_count,
            "override_customers_count": override_count,
            "active_customers_count": active_customers,
            "blocked_customers_count": blocked_customers,
            "total_customers_count": len(customers),
            "mutations": mutations,
            "payments": payments,
        }


# ═══════════════════════════════════════════════════════════════
# TAHAP 5A: OVERRIDE TIER MANUAL, LOG AUDIT ADMIN & AUDIT TRANSAKSI
# ═══════════════════════════════════════════════════════════════

def _append_admin_audit_unlocked(ledger: dict, entry: dict) -> dict:
    rec = {
        "id": f"AUD-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}",
        "time": datetime.now().isoformat(timespec="seconds"),
        **entry,
    }
    log = ledger.setdefault("admin_audit_log", [])
    log.insert(0, rec)
    del log[MAX_ADMIN_AUDIT_LOG:]
    return rec


def _tier_label_of(tier_id: str) -> str:
    return TIER_DEFINITIONS.get(str(tier_id), {}).get("label", str(tier_id))


def override_customer_tier(
    session_token: Optional[str],
    target_identifier: str,
    new_tier: str,
    lock: bool = False,
    reason: str = "",
    lock_days=None,
) -> Tuple[bool, str]:
    """
    Override tier nasabah secara manual oleh Admin Bank.
    - lock=True  : tier dikunci sementara (default 90 hari) & tidak tertimpa evaluasi otomatis 30 hari.
    - lock=False : berlaku sampai evaluasi berikutnya (1 siklus 30 hari), lalu kembali otomatis.
    Setiap override dicatat ke log audit Admin (waktu, admin, nasabah, tier lama, tier baru, alasan).
    """
    admin = _require_bank_admin(session_token)
    tid = str(new_tier or "").strip().lower()
    if tid not in TIER_DEFINITIONS:
        return False, "Tier tujuan tidak valid. Pilih Regular, Premium, atau Priority."
    clean_reason = (reason or "").strip()[:120]
    if len(clean_reason) < 3:
        return False, "Alasan override wajib diisi (minimal 3 karakter) untuk keperluan audit."
    days_arg = None
    if lock and lock_days not in (None, ""):
        try:
            days_arg = int(lock_days)
        except (TypeError, ValueError):
            return False, "Durasi kunci tier harus berupa angka hari."
        if days_arg < 1:
            return False, "Durasi kunci tier minimal 1 hari."

    with _bank_lock:
        users_data = _load_users_unlocked()
        target = _find_user_by_identifier_unlocked(users_data, target_identifier)
        if not target:
            return False, "Akun nasabah tidak ditemukan."
        if target.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak memiliki tier nasabah."
        uname = target["username"]
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        _eval_customer_tier(acc, tier_config=ledger.get("tier_config"))  # pastikan tier lama mencerminkan kondisi terbaru
        res = apply_manual_tier_override(
            acc, tid, bool(lock), admin["username"], clean_reason, lock_days=days_arg,
        )
        mode = "KUNCI_SEMENTARA" if lock else "SAMPAI_EVALUASI_BERIKUTNYA"
        _append_admin_audit_unlocked(ledger, {
            "action": "TIER_OVERRIDE",
            "admin": admin["username"],
            "target_username": uname,
            "old_tier": res["old_tier"],
            "new_tier": res["new_tier"],
            "mode": mode,
            "expires_at": res["expires_at"],
            "reason": clean_reason,
        })
        _save_ledger_unlocked(ledger)

    mode_txt = (
        f"**dikunci sementara {res['days']} hari** (hingga {res['expires_at']}, tidak tertimpa evaluasi otomatis)"
        if lock
        else f"berlaku **sampai evaluasi berikutnya** ({res['expires_at']})"
    )
    return (
        True,
        f"Tier **{uname}** diubah **{_tier_label_of(res['old_tier'])} → {_tier_label_of(res['new_tier'])}** "
        f"({mode_txt}). Tindakan tercatat di log audit.",
    )


def release_customer_tier_override(
    session_token: Optional[str],
    target_identifier: str,
    reason: str = "",
) -> Tuple[bool, str]:
    """Lepas override tier aktif sehingga tier kembali mengikuti evaluasi otomatis (tercatat di log audit)."""
    admin = _require_bank_admin(session_token)
    clean_reason = (reason or "").strip()[:120]
    if len(clean_reason) < 3:
        return False, "Alasan pelepasan override wajib diisi (minimal 3 karakter) untuk keperluan audit."
    with _bank_lock:
        users_data = _load_users_unlocked()
        target = _find_user_by_identifier_unlocked(users_data, target_identifier)
        if not target:
            return False, "Akun nasabah tidak ditemukan."
        if target.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak memiliki tier nasabah."
        uname = target["username"]
        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        tcfg = ledger.get("tier_config")
        ev = _eval_customer_tier(acc, tier_config=tcfg)
        if not build_tier_public_summary(acc, tier_config=tcfg).get("manual_override_active"):
            if ev.get("changed"):
                _save_ledger_unlocked(ledger)
            return False, f"Nasabah **{uname}** tidak memiliki override tier yang aktif."
        res = release_manual_tier_override(acc, admin["username"], clean_reason, ev["eligible_tier"])
        _append_admin_audit_unlocked(ledger, {
            "action": "TIER_OVERRIDE_RELEASE",
            "admin": admin["username"],
            "target_username": uname,
            "old_tier": res["old_tier"],
            "new_tier": res["new_tier"],
            "mode": "DILEPAS",
            "expires_at": None,
            "reason": clean_reason,
        })
        _save_ledger_unlocked(ledger)
    return (
        True,
        f"Override tier **{uname}** dilepas: **{_tier_label_of(res['old_tier'])} → {_tier_label_of(res['new_tier'])}** "
        "(mengikuti evaluasi otomatis). Tindakan tercatat di log audit.",
    )


def list_admin_audit_log(session_token: Optional[str], limit: int = 200) -> List[dict]:
    _require_bank_admin(session_token)
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        return [dict(e) for e in ledger.get("admin_audit_log", [])[:max(1, int(limit))] if isinstance(e, dict)]


def get_admin_transaction_audit(session_token: Optional[str], keyword: str = "", limit: int = 300) -> dict:
    """
    Audit transaksi untuk Admin: memisahkan pajak, biaya administrasi (atau Gratis - Kuota Tier), dan cashback.
    Sumber: `transfer_log` (transfer P2P) + `payments` (pembelian/langganan via gateway).
    `totals` hanya menghitung transaksi non-refund sehingga dapat direkonsiliasi dengan laporan Kas Bank.
    """
    _require_bank_admin(session_token)
    kw = (keyword or "").strip().lower()
    rows: List[dict] = []
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        for t in ledger.get("transfer_log", []):
            if not isinstance(t, dict):
                continue
            waived = bool(t.get("fee_waived"))
            rows.append({
                "kind": "TRANSFER",
                "id": t.get("transfer_id", ""),
                "time": t.get("time", ""),
                "customer": t.get("sender_username", ""),
                "counterparty": t.get("recipient_username", ""),
                "tier": t.get("sender_tier", "regular"),
                "principal_rp": int(t.get("amount_rp", 0)),
                "tax_rp": int(t.get("tax_rp", 0)),
                "admin_fee_rp": int(t.get("fee_rp", 0)),
                "fee_waived": waived,
                "fee_label": "Gratis - Kuota Tier" if waived else format_rupiah(int(t.get("fee_rp", 0))),
                "cashback_rp": 0,
                "cashback_reversed_rp": 0,
                "status": "SELESAI",
            })
        for p in ledger.get("payments", []):
            if not isinstance(p, dict):
                continue
            refunded = p.get("status") == "REFUNDED"
            rows.append({
                "kind": "PEMBELIAN",
                "id": p.get("payment_id", ""),
                "time": p.get("time", ""),
                "customer": p.get("payer_username", ""),
                "counterparty": p.get("merchant_username", ""),
                "tier": p.get("payer_tier", "regular"),
                "principal_rp": int(p.get("base_amount_rp", 0)),
                "tax_rp": int(p.get("tax_rp", 0)),
                "admin_fee_rp": 0,
                "fee_waived": False,
                "fee_label": "-",
                "cashback_rp": int(p.get("cashback_rp", 0)),
                "cashback_reversed_rp": int(p.get("cashback_reversed_rp", 0)),
                "status": "REFUNDED" if refunded else "SELESAI",
            })

    rows.sort(key=lambda r: str(r.get("time", "")), reverse=True)
    for r in rows:
        r["tier_label"] = _tier_label_of(r["tier"])
    if kw:
        rows = [
            r for r in rows
            if kw in " ".join(str(r.get(k, "")) for k in ("id", "customer", "counterparty", "kind", "tier_label", "status", "fee_label")).lower()
        ]

    live = [r for r in rows if r["status"] != "REFUNDED"]
    totals = {
        "count": len(rows),
        "tax_rp": sum(r["tax_rp"] for r in live),
        "admin_fee_rp": sum(r["admin_fee_rp"] for r in live),
        "free_fee_count": sum(1 for r in live if r["fee_waived"]),
        "cashback_rp": sum(r["cashback_rp"] for r in live),
    }
    return {"rows": rows[:max(1, int(limit))], "totals": totals}


# ═══════════════════════════════════════════════════════════════
# TAHAP 5B: KONFIGURASI PARAMETER TIER DINAMIS (NO-CODE CONFIG)
# ═══════════════════════════════════════════════════════════════

def get_tier_config() -> dict:
    """Ambil salinan read-only konfigurasi parameter tier aktif."""
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        return sanitize_tier_config(ledger.get("tier_config"))


def _summarize_tier_config_changes(old_cfg: dict, new_cfg: dict) -> str:
    parts = []
    if old_cfg.get("premium_min_balance_rp") != new_cfg.get("premium_min_balance_rp"):
        parts.append(f"Premium min {format_rupiah(new_cfg['premium_min_balance_rp'])}")
    if old_cfg.get("priority_min_balance_rp") != new_cfg.get("priority_min_balance_rp"):
        parts.append(f"Priority > {format_rupiah(new_cfg['priority_min_balance_rp'])}")
    if old_cfg.get("downgrade_grace_days") != new_cfg.get("downgrade_grace_days"):
        parts.append(f"Grace {new_cfg['downgrade_grace_days']} hr")
    for tid in ("regular", "premium", "priority"):
        if old_cfg.get("monthly_free_transfers", {}).get(tid) != new_cfg.get("monthly_free_transfers", {}).get(tid):
            parts.append(f"Kuota {tid}={new_cfg['monthly_free_transfers'][tid]}")
        if old_cfg.get("cashback_rate_pct", {}).get(tid) != new_cfg.get("cashback_rate_pct", {}).get(tid):
            parts.append(f"CB {tid}={new_cfg['cashback_rate_pct'][tid]:g}%")
    for code in ("USD", "SGD", "EUR", "JPY"):
        if old_cfg.get("fx_rates_idr", {}).get(code) != new_cfg.get("fx_rates_idr", {}).get(code):
            parts.append(f"FX {code}={format_rupiah(new_cfg['fx_rates_idr'][code])}")
    if old_cfg.get("fx_spread_pct") != new_cfg.get("fx_spread_pct"):
        parts.append(f"Spread FX={float(new_cfg.get('fx_spread_pct', 0.0)):g}%")
    if old_cfg.get("invest_fee_pct") != new_cfg.get("invest_fee_pct"):
        parts.append(f"Fee Invest={float(new_cfg.get('invest_fee_pct', 0.0)):g}%")
    for tid in ("regular", "premium", "priority"):
        old_mf = old_cfg.get("monthly_admin_fee_rp", {}).get(tid, DEFAULT_MONTHLY_ADMIN_FEE_RP.get(tid, 0))
        new_mf = new_cfg.get("monthly_admin_fee_rp", {}).get(tid, DEFAULT_MONTHLY_ADMIN_FEE_RP.get(tid, 0))
        if old_mf != new_mf:
            parts.append(f"Admin {tid}={format_rupiah(int(new_mf))}/bln")
    if old_cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS) != new_cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS):
        parts.append(f"Batas tunggakan={int(new_cfg.get('max_arrears_months', DEFAULT_MAX_ARREARS_MONTHS))} bln")
    return (", ".join(parts) if parts else "Tanpa perubahan nilai")[:120]


_MONTHLY_FEE_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _validate_arrears_confirmation(
    max_arrears_months: int,
    confirm_checked: bool,
    confirm_phrase: str,
) -> Tuple[bool, str]:
    """Validasi konfirmasi bertingkat backend untuk max_arrears_months."""
    level = get_arrears_risk_level(max_arrears_months)
    if level == "normal":
        return True, ""
    if level in ("warn", "danger"):
        if not bool(confirm_checked):
            return False, "Batas tunggakan 4–60 bulan memerlukan centang konfirmasi risiko sebelum disimpan."
        return True, ""
    if level == "critical":
        phrase = str(confirm_phrase or "").strip()
        if not hmac.compare_digest(phrase, ARREARS_CONFIRM_PHRASE):
            return (
                False,
                f"Batas tunggakan ekstrem (> 60 bulan) ditolak. Ketik frasa konfirmasi eksak '{ARREARS_CONFIRM_PHRASE}'.",
            )
        return True, ""
    return (
        False,
        f"Batas maksimal tunggakan harus di antara {MIN_ARREARS_MONTHS} dan {MAX_ARREARS_MONTHS:,}".replace(",", ".") + " bulan.",
    )


def _validate_monthly_fee_period(period: str) -> Tuple[bool, str, str]:
    p = str(period or "").strip()
    if not _MONTHLY_FEE_PERIOD_RE.match(p):
        return False, "Format periode harus YYYY-MM (contoh: 2026-12).", ""
    return True, "", p


def update_tier_config(
    session_token: Optional[str],
    raw_config: dict,
    reason_override: str = "",
    confirm_checked: bool = False,
    confirm_phrase: str = "",
) -> Tuple[bool, str, dict]:
    """
    Simpan konfigurasi tier dinamis (admin-only, validasi ketat, forward-only).
    Tidak mengubah riwayat transaksi, saldo, cashback lama, atau tanggal grace period yang sedang aktif.
    """
    admin = _require_bank_admin(session_token)
    ok, err, clean_cfg = validate_tier_config(raw_config)
    if not ok:
        return False, err, get_tier_config()

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        old_cfg = sanitize_tier_config(ledger.get("tier_config"))
        if clean_cfg.get("max_arrears_months") != old_cfg.get("max_arrears_months"):
            ok_c, err_c = _validate_arrears_confirmation(
                int(clean_cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS)),
                confirm_checked,
                confirm_phrase,
            )
            if not ok_c:
                return False, err_c, old_cfg
        ledger["tier_config"] = clean_cfg
        summary = (reason_override or "").strip()[:120] or _summarize_tier_config_changes(old_cfg, clean_cfg)
        _append_admin_audit_unlocked(ledger, {
            "action": "TIER_CONFIG_UPDATE",
            "admin": admin["username"],
            "target_username": "-",
            "old_tier": "-",
            "new_tier": "-",
            "mode": "CONFIG",
            "expires_at": None,
            "reason": summary,
        })
        _save_ledger_unlocked(ledger)
        saved = sanitize_tier_config(ledger["tier_config"])

    return (
        True,
        "Konfigurasi parameter tier berhasil diperbarui (berlaku ke depan tanpa mengubah riwayat lama). "
        f"Perubahan: **{summary}**.",
        saved,
    )


def update_monthly_admin_fee_config(
    session_token: Optional[str],
    regular_fee_rp,
    premium_fee_rp,
    priority_fee_rp,
    max_arrears_months,
    confirm_checked: bool = False,
    confirm_phrase: str = "",
    reason: str = "",
) -> Tuple[bool, str, dict]:
    """Simpan konfigurasi biaya admin bulanan per tier & batas tunggakan (fail-closed, audit wajib)."""
    admin = _require_bank_admin(session_token)
    ok_f, err_f, fee_map, max_arrears_int = validate_monthly_admin_fee_fields(
        regular_fee_rp, premium_fee_rp, priority_fee_rp, max_arrears_months,
    )
    if not ok_f:
        return False, err_f, get_tier_config()

    ok_c, err_c = _validate_arrears_confirmation(max_arrears_int, confirm_checked, confirm_phrase)
    if not ok_c:
        return False, err_c, get_tier_config()

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        old_cfg = sanitize_tier_config(ledger.get("tier_config"))
        candidate = copy.deepcopy(old_cfg)
        candidate["monthly_admin_fee_rp"] = fee_map
        candidate["max_arrears_months"] = max_arrears_int
        ok_v, err_v, clean_cfg = validate_tier_config(candidate)
        if not ok_v:
            return False, err_v, old_cfg
        ledger["tier_config"] = clean_cfg
        summary = (reason or "").strip()[:120] or _summarize_tier_config_changes(old_cfg, clean_cfg)
        _append_admin_audit_unlocked(ledger, {
            "action": "MONTHLY_ADMIN_FEE_CONFIG",
            "admin": admin["username"],
            "target_username": "-",
            "old_tier": "-",
            "new_tier": "-",
            "mode": "CONFIG",
            "expires_at": None,
            "reason": summary,
        })
        _save_ledger_unlocked(ledger)
        saved = sanitize_tier_config(ledger["tier_config"])

    return (
        True,
        "Konfigurasi Biaya Admin Bulanan berhasil disimpan (berlaku ke depan). "
        f"Perubahan: **{summary}**.",
        saved,
    )


def get_monthly_admin_fee_stats(session_token: Optional[str]) -> dict:
    """Statistik baca-saja untuk estimasi dampak & tunggakan biaya admin bulanan (tanpa menulis ledger)."""
    _require_bank_admin(session_token)
    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        tcfg = sanitize_tier_config(ledger.get("tier_config"))
        active_tier_counts = {tid: 0 for tid in TIER_DEFINITIONS}
        active_balances_by_tier: Dict[str, List[int]] = {tid: [] for tid in TIER_DEFINITIONS}
        blocked_count = 0
        excluded_admin_count = 0
        total_customers_count = 0
        total_arrears_rp = 0
        customers_with_arrears_count = 0

        for uname in sorted(users_data.get("users", {}).keys()):
            rec = users_data["users"][uname]
            if not isinstance(rec, dict):
                continue
            if rec.get("role") == "bank_admin":
                excluded_admin_count += 1
                continue
            total_customers_count += 1
            raw_acc = ledger.get("accounts", {}).get(uname)
            acc_copy = copy.deepcopy(raw_acc) if isinstance(raw_acc, dict) else _new_account(uname)
            ensure_tier_schema(acc_copy)
            ensure_benefits_schema(acc_copy)
            _ensure_monthly_fee_schema(acc_copy)
            arr_rp = max(0, int(acc_copy.get("total_arrears_rp", 0) or 0))
            if arr_rp > 0:
                total_arrears_rp += arr_rp
                customers_with_arrears_count += 1
            if rec.get("blocked"):
                blocked_count += 1
                continue
            ev = _eval_customer_tier(acc_copy, record_snapshot=False, tier_config=tcfg)
            tid = ev["tier_id"]
            active_tier_counts[tid] = active_tier_counts.get(tid, 0) + 1
            active_balances_by_tier.setdefault(tid, []).append(int(acc_copy.get("balance_rp", 0) or 0))

        treasury = ledger.get("treasury", {})
        totals = treasury.get("totals_by_type") if isinstance(treasury.get("totals_by_type"), dict) else {}
        return {
            "tier_config": tcfg,
            "active_tier_counts": active_tier_counts,
            "active_balances_by_tier": active_balances_by_tier,
            "blocked_count": blocked_count,
            "excluded_admin_count": excluded_admin_count,
            "total_customers_count": total_customers_count,
            "total_arrears_rp": total_arrears_rp,
            "customers_with_arrears_count": customers_with_arrears_count,
            "treasury_balance_rp": int(treasury.get("balance_rp", 0) or 0),
            "monthly_admin_fee_total_rp": int(totals.get("MONTHLY_ADMIN_FEE", 0) or 0),
        }


def preview_monthly_admin_fee(session_token: Optional[str], period: str) -> Tuple[bool, str, dict]:
    """Pratinjau baca-saja dampak pemungutan biaya admin bulanan untuk periode YYYY-MM."""
    _require_bank_admin(session_token)
    ok_p, err_p, clean_period = _validate_monthly_fee_period(period)
    if not ok_p:
        return False, err_p, {}

    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        tcfg = sanitize_tier_config(ledger.get("tier_config"))
        fee_map = tcfg["monthly_admin_fee_rp"]
        max_arrears = int(tcfg["max_arrears_months"])
        counts = {
            "charged": 0,
            "free": 0,
            "skipped_blocked": 0,
            "already_processed": 0,
            "arrears": 0,
            "arrears_capped": 0,
            "excluded_admin": 0,
        }
        items: List[dict] = []
        total_charged_rp = 0
        total_new_arrears_rp = 0

        for uname in sorted(users_data.get("users", {}).keys()):
            rec = users_data["users"][uname]
            if not isinstance(rec, dict):
                continue
            if rec.get("role") == "bank_admin":
                counts["excluded_admin"] += 1
                continue
            raw_acc = ledger.get("accounts", {}).get(uname)
            acc_copy = copy.deepcopy(raw_acc) if isinstance(raw_acc, dict) else _new_account(uname)
            ensure_tier_schema(acc_copy)
            ensure_benefits_schema(acc_copy)
            _ensure_monthly_fee_schema(acc_copy)

            ev = _eval_customer_tier(acc_copy, record_snapshot=False, tier_config=tcfg)
            tier_before = ev["tier_id"]
            bal = int(acc_copy.get("balance_rp", 0) or 0)
            fee_rp = int(fee_map.get(tier_before, 0))
            active_arrears = int(acc_copy.get("active_arrears_months", 0) or 0)
            cur_arrears_rp = int(acc_copy.get("total_arrears_rp", 0) or 0)
            hist = acc_copy.get("monthly_fee_history", {})

            if clean_period in hist:
                existing = hist[clean_period] if isinstance(hist[clean_period], dict) else {}
                ex_status = str(existing.get("status", "-"))
                status = "already_processed"
                note = f"Sudah diproses ({ex_status}) — idempoten"
            elif rec.get("blocked"):
                status = "skipped_blocked"
                note = "Akun diblokir — dilewati"
            elif fee_rp == 0:
                status = "free"
                note = "Tarif tier Rp 0 — tanpa mutasi"
            elif bal >= fee_rp:
                status = "charged"
                total_charged_rp += fee_rp
                note = f"Saldo cukup (sisa {format_rupiah(bal - fee_rp)})"
            elif active_arrears < max_arrears:
                status = "arrears"
                total_new_arrears_rp += fee_rp
                note = f"Saldo kurang (fail-closed) — tunggakan ke-{active_arrears + 1}/{max_arrears}"
            else:
                status = "arrears_capped"
                note = f"Batas tunggakan tercapai ({active_arrears}/{max_arrears} bln)"

            counts[status] += 1
            items.append({
                "username": uname,
                "tier_at_charge": tier_before,
                "tier_label": _tier_label_of(tier_before),
                "balance_rp": bal,
                "fee_rp": fee_rp,
                "active_arrears_months": active_arrears,
                "total_arrears_rp": cur_arrears_rp,
                "status": status,
                "note": note,
            })

        report = {
            "mode": "preview",
            "period": clean_period,
            "tier_config": tcfg,
            "counts": counts,
            "total_charged_rp": total_charged_rp,
            "total_new_arrears_rp": total_new_arrears_rp,
            "items": items,
        }
    return (
        True,
        f"Pratinjau periode **{clean_period}**: {counts['charged']} dipungut ({format_rupiah(total_charged_rp)}), "
        f"{counts['arrears']} potensi tunggakan ({format_rupiah(total_new_arrears_rp)}), "
        f"{counts['arrears_capped']} capped, {counts['free']} gratis, "
        f"{counts['skipped_blocked']} diblokir, {counts['already_processed']} sudah diproses.",
        report,
    )


def execute_monthly_admin_fee(session_token: Optional[str], period: str) -> Tuple[bool, str, dict]:
    """
    Eksekusi eksplisit pemungutan biaya admin bulanan untuk periode YYYY-MM (khusus Admin Bank).
    - Double-entry atomik terhadap treasury (Δ = 0) untuk nasabah yang saldonya mencukupi.
    - Fail-closed untuk saldo < biaya: tidak memotong saldo, tidak menambah treasury, catat tunggakan s.d. max_arrears_months.
    - Idempoten per (nasabah, YYYY-MM) di `account["monthly_fee_history"]` (terpisah dari `mutations`).
    """
    admin = _require_bank_admin(session_token)
    ok_p, err_p, clean_period = _validate_monthly_fee_period(period)
    if not ok_p:
        return False, err_p, {}

    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        tcfg = sanitize_tier_config(ledger.get("tier_config"))
        fee_map = tcfg["monthly_admin_fee_rp"]
        max_arrears = int(tcfg["max_arrears_months"])
        now_iso = datetime.now().isoformat(timespec="seconds")

        counts = {
            "charged": 0,
            "free": 0,
            "skipped_blocked": 0,
            "already_processed": 0,
            "arrears": 0,
            "arrears_capped": 0,
            "excluded_admin": 0,
        }
        items: List[dict] = []
        total_charged_rp = 0
        total_new_arrears_rp = 0

        for uname in sorted(users_data.get("users", {}).keys()):
            rec = users_data["users"][uname]
            if not isinstance(rec, dict):
                continue
            if rec.get("role") == "bank_admin":
                counts["excluded_admin"] += 1
                continue

            acc, _ = _ensure_account_unlocked(ledger, uname)
            hist = acc["monthly_fee_history"]
            if clean_period in hist:
                existing = hist[clean_period] if isinstance(hist[clean_period], dict) else {}
                ex_status = str(existing.get("status", "-"))
                ex_tier = str(existing.get("tier_at_charge", "regular"))
                counts["already_processed"] += 1
                items.append({
                    "username": uname,
                    "tier_at_charge": ex_tier,
                    "tier_label": _tier_label_of(ex_tier),
                    "balance_rp": int(acc.get("balance_rp", 0) or 0),
                    "fee_rp": int(existing.get("amount_rp", 0) or 0),
                    "active_arrears_months": int(acc.get("active_arrears_months", 0) or 0),
                    "total_arrears_rp": int(acc.get("total_arrears_rp", 0) or 0),
                    "status": "already_processed",
                    "note": f"Sudah diproses ({ex_status}) — dilewati (idempoten)",
                })
                continue

            # Ambil tier efektif aktif SEBELUM pemotongan (memperhitungkan grace period & override manual)
            eval_before = _eval_customer_tier(acc, record_snapshot=False, tier_config=tcfg)
            tier_before = eval_before["tier_id"]
            fee_rp = int(fee_map.get(tier_before, 0))
            bal_before = int(acc.get("balance_rp", 0) or 0)
            tier_after = tier_before
            note = ""

            if rec.get("blocked"):
                status = "skipped_blocked"
                hist[clean_period] = {
                    "status": "skipped_blocked",
                    "amount_rp": 0,
                    "tier_at_charge": tier_before,
                    "mutation_id": None,
                    "processed_at": now_iso,
                }
                note = "Akun diblokir — dilewati"
            elif fee_rp == 0:
                status = "free"
                hist[clean_period] = {
                    "status": "free",
                    "amount_rp": 0,
                    "tier_at_charge": tier_before,
                    "mutation_id": None,
                    "processed_at": now_iso,
                }
                note = "Tarif tier Rp 0 — tanpa mutasi"
            elif bal_before >= fee_rp:
                status = "charged"
                acc["balance_rp"] = bal_before - fee_rp
                mut = _append_mutation(
                    acc,
                    "MONTHLY_ADMIN_FEE",
                    f"Biaya Admin Bulanan {clean_period} (Tier {_tier_label_of(tier_before)})",
                    -fee_rp,
                )
                _append_treasury_mutation(
                    ledger,
                    "MONTHLY_ADMIN_FEE",
                    f"Biaya Admin Bulanan {clean_period} — {uname} (Tier {_tier_label_of(tier_before)})",
                    fee_rp,
                )
                hist[clean_period] = {
                    "status": "charged",
                    "amount_rp": fee_rp,
                    "tier_at_charge": tier_before,
                    "mutation_id": mut["id"],
                    "processed_at": now_iso,
                }
                # Evaluasi ulang tier SESUDAH pemotongan selesai
                eval_after = _eval_customer_tier(acc, record_snapshot=True, tier_config=tcfg)
                tier_after = eval_after["tier_id"]
                total_charged_rp += fee_rp
                note = f"Berhasil dipotong (saldo akhir {format_rupiah(acc['balance_rp'])})"
                if eval_after.get("downgrade_pending_tier"):
                    pend_lbl = _tier_label_of(eval_after["downgrade_pending_tier"])
                    note += f" • grace downgrade → {pend_lbl}"
            else:
                # Fail-closed: saldo tidak dikurangi & treasury tidak bertambah
                active_arrears = int(acc.get("active_arrears_months", 0) or 0)
                if active_arrears < max_arrears:
                    status = "arrears"
                    acc["total_arrears_rp"] = int(acc.get("total_arrears_rp", 0) or 0) + fee_rp
                    acc["active_arrears_months"] = active_arrears + 1
                    hist[clean_period] = {
                        "status": "arrears",
                        "amount_rp": fee_rp,
                        "tier_at_charge": tier_before,
                        "mutation_id": None,
                        "processed_at": now_iso,
                    }
                    total_new_arrears_rp += fee_rp
                    note = f"Saldo kurang (fail-closed) — tunggakan {acc['active_arrears_months']}/{max_arrears}"
                else:
                    status = "arrears_capped"
                    hist[clean_period] = {
                        "status": "arrears_capped",
                        "amount_rp": 0,
                        "scheduled_fee_rp": fee_rp,
                        "tier_at_charge": tier_before,
                        "mutation_id": None,
                        "processed_at": now_iso,
                    }
                    note = f"Batas tunggakan tercapai ({active_arrears}/{max_arrears} bln)"

            counts[status] += 1
            items.append({
                "username": uname,
                "tier_at_charge": tier_before,
                "tier_after": tier_after,
                "tier_label": _tier_label_of(tier_before),
                "balance_rp": int(acc.get("balance_rp", 0) or 0),
                "fee_rp": fee_rp,
                "active_arrears_months": int(acc.get("active_arrears_months", 0) or 0),
                "total_arrears_rp": int(acc.get("total_arrears_rp", 0) or 0),
                "status": status,
                "note": note,
            })

        _append_admin_audit_unlocked(ledger, {
            "action": "MONTHLY_ADMIN_FEE_RUN",
            "admin": admin["username"],
            "target_username": "-",
            "old_tier": "-",
            "new_tier": "-",
            "mode": "MONTHLY_FEE",
            "expires_at": None,
            "reason": (
                f"Periode {clean_period}: charged={counts['charged']} ({format_rupiah(total_charged_rp)}), "
                f"arrears={counts['arrears']}, capped={counts['arrears_capped']}, "
                f"free={counts['free']}, blocked={counts['skipped_blocked']}, "
                f"idempoten={counts['already_processed']}"
            )[:120],
        })
        _save_ledger_unlocked(ledger)
        treasury_after = int(ledger.get("treasury", {}).get("balance_rp", 0) or 0)

    result = {
        "mode": "execute",
        "period": clean_period,
        "tier_config": tcfg,
        "counts": counts,
        "total_charged_rp": total_charged_rp,
        "total_new_arrears_rp": total_new_arrears_rp,
        "treasury_balance_after_rp": treasury_after,
        "items": items,
    }
    return (
        True,
        f"Eksekusi periode **{clean_period}** selesai: **{counts['charged']}** dipungut ({format_rupiah(total_charged_rp)} masuk Kas Bank), "
        f"**{counts['arrears']}** tunggakan baru ({format_rupiah(total_new_arrears_rp)}, belum masuk Kas Bank), "
        f"**{counts['arrears_capped']}** capped, **{counts['free']}** gratis, "
        f"**{counts['skipped_blocked']}** diblokir, **{counts['already_processed']}** dilewati (idempoten).",
        result,
    )


def reset_tier_config_to_default(session_token: Optional[str]) -> Tuple[bool, str, dict]:
    """Kembalikan seluruh parameter tier & kurs FX ke nilai default (tercatat di log audit)."""
    return update_tier_config(
        session_token,
        DEFAULT_TIER_CONFIG,
        reason_override="Reset konfigurasi tier ke nilai default",
    )


# ═══════════════════════════════════════════════════════════════
# KONTRAK PAYMENT GATEWAY (dipanggil oleh billing.py & main.py)
# ═══════════════════════════════════════════════════════════════

def gateway_get_tax_info() -> dict:
    """Informasi tarif pajak, biaya & cashback tier publik (read-only) untuk merchant/pengunjung."""
    if not is_bank_gateway_available():
        return {
            "available": False,
            "reason": BANK_GATEWAY_UNAVAILABLE_MSG,
            "subscription_tax_pct": float(DEFAULT_BANK_SETTINGS["subscription_tax_pct"]),
            "transfer_fee_rp": int(DEFAULT_BANK_SETTINGS["transfer_fee_rp"]),
            "transfer_tax_pct": float(DEFAULT_BANK_SETTINGS["transfer_tax_pct"]),
            "allow_bank_registration": False,
            "cashback_rate_pct": dict(DEFAULT_TIER_CONFIG["cashback_rate_pct"]),
        }
    settings = get_bank_settings()
    tcfg = get_tier_config()
    return {
        "subscription_tax_pct": float(settings.get("subscription_tax_pct", 11.0)),
        "transfer_fee_rp": int(settings.get("transfer_fee_rp", 2500)),
        "transfer_tax_pct": float(settings.get("transfer_tax_pct", 0.0)),
        "allow_bank_registration": bool(settings.get("allow_bank_registration", True)),
        "cashback_rate_pct": dict(tcfg.get("cashback_rate_pct", {})),
    }


def gateway_validate_merchant_account(identifier: str) -> dict:
    if not is_bank_gateway_available():
        return {
            "valid": False,
            "reason": BANK_GATEWAY_UNAVAILABLE_MSG,
            "username": "",
            "account_number": "",
            "display_name": "",
            "blocked": False,
        }
    raw = (identifier or "").strip()
    if not raw:
        return {
            "valid": False,
            "reason": "Rekening merchant belum ditautkan oleh Admin /app.",
            "username": "",
            "account_number": "",
            "display_name": "",
            "blocked": False,
        }
    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = _find_user_by_identifier_unlocked(users_data, raw)
        if not rec:
            return {
                "valid": False,
                "reason": f"Rekening bank `{raw}` tidak ditemukan di Celeste Bank.",
                "username": "",
                "account_number": "",
                "display_name": "",
                "blocked": False,
            }
        if rec.get("role") == "bank_admin":
            return {
                "valid": False,
                "reason": "Rekening Admin Bank tidak dapat ditautkan sebagai rekening merchant. Buat akun nasabah biasa di Celeste Bank (/bank/) untuk menampung dana langganan.",
                "username": rec["username"],
                "account_number": rec["account_number"],
                "display_name": rec.get("display_name", rec["username"]),
                "blocked": False,
            }
        if rec.get("blocked"):
            return {
                "valid": False,
                "reason": f"Rekening bank `{rec['username']}` ({rec['account_number']}) sedang diblokir oleh Otoritas Bank.",
                "username": rec["username"],
                "account_number": rec["account_number"],
                "display_name": rec.get("display_name", rec["username"]),
                "blocked": True,
            }
        return {
            "valid": True,
            "reason": "",
            "username": rec["username"],
            "account_number": rec["account_number"],
            "display_name": rec.get("display_name", rec["username"]),
            "blocked": False,
        }


def _find_card_owner_unlocked(ledger: dict, card_digits16: str) -> Tuple[Optional[str], Optional[dict]]:
    for uname, acc in ledger.get("accounts", {}).items():
        if not isinstance(acc, dict):
            continue
        card = acc.get("card")
        if not isinstance(card, dict):
            continue
        enc_num = card.get("card_number_enc")
        if not enc_num:
            continue
        decrypted = _decrypt_demo_field(enc_num)
        if decrypted and len(decrypted) == 16 and hmac.compare_digest(card_digits16, decrypted):
            return uname, card
    return None, None


def gateway_initiate_payment(
    card_number: str,
    expiry: str,
    cvv: str,
    base_amount_rp: int,
    merchant_identifier: str,
    description: str,
    require_otp: bool = True,
) -> Tuple[bool, str, Optional[dict], Optional[dict]]:
    """
    Gateway pembayaran kartu untuk merchant eksternal (seperti AI Studio /app).
    - Mencari pemilik kartu di buku besar Celeste Bank (independen dari username /app).
    - Memvalidasi status blokir & peran (bank_admin tidak dapat menjadi merchant/pembayar).
    - Skema pajak tax-exclusive (ditanggung pembeli):
      pembayar terdebit (base + tax_rp), Kas Bank menerima tax_rp, merchant menerima penuh base.
    """
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None, None
    digits = re.sub(r"[\s-]+", "", card_number or "")
    if not digits.isdigit() or len(digits) != 16:
        return False, "Nomor kartu debit harus tepat 16 digit angka.", None, None
    if not digits.startswith("9999"):
        return False, "Demi keamanan simulasi, gunakan kartu fiktif Celeste Bank yang diawali 9999.", None, None
    ok_exp, exp_or_err = _validate_expiry_str(expiry, check_not_expired=True)
    if not ok_exp:
        return False, exp_or_err, None, None
    cvv_clean = (cvv or "").strip()
    if not cvv_clean.isdigit() or len(cvv_clean) != 3:
        return False, "CVV simulasi harus tepat 3 digit angka.", None, None

    base = int(base_amount_rp)
    if base < 0:
        return False, "Nominal tagihan tidak valid.", None, None

    with _bank_lock:
        users_data = _load_users_unlocked()
        merchant_rec = _find_user_by_identifier_unlocked(users_data, merchant_identifier)
        if not merchant_rec:
            return False, "Rekening tujuan merchant belum ditautkan atau tidak ditemukan di Celeste Bank.", None, None
        if merchant_rec.get("role") == "bank_admin":
            return False, "Rekening Admin Bank tidak dapat ditautkan sebagai rekening merchant. Gunakan akun nasabah biasa di Celeste Bank (/bank/).", None, None
        if merchant_rec.get("blocked"):
            return False, "Pembayaran sementara tidak tersedia: rekening merchant sedang diblokir oleh Otoritas Bank.", None, None
        merchant_uname = merchant_rec["username"]

        ledger = _load_ledger_unlocked()
        _cleanup_intents_unlocked(ledger)

        payer_uname, card = _find_card_owner_unlocked(ledger, digits)
        if not payer_uname or not isinstance(card, dict):
            return False, "Nomor kartu debit tidak ditemukan atau belum diterbitkan di Celeste Bank (/bank/).", None, None

        payer_rec = users_data["users"].get(payer_uname)
        if not isinstance(payer_rec, dict):
            return False, "Akun pemilik kartu tidak valid di Celeste Bank.", None, None
        if payer_rec.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak dapat digunakan untuk transaksi kartu.", None, None
        if payer_rec.get("blocked"):
            return False, f"Transaksi ditolak: {_blocked_message(payer_rec)}", None, None

        if str(card.get("expiry", "")).strip() != exp_or_err:
            return False, "Tanggal kedaluwarsa (MM/YY) kartu tidak cocok.", None, None
        if not _verify_secret(cvv_clean, card.get("cvv_salt", ""), card.get("cvv_hash", "")):
            return False, "CVV kartu tidak cocok.", None, None

        tax_pct = float(ledger["settings"].get("subscription_tax_pct", 11.0))
        tax_rp = _compute_tax_rp(base, tax_pct)
        total_charged_rp = base + tax_rp
        card_last4 = str(card.get("last4", "0000"))

        payer_acc, _ = _ensure_account_unlocked(ledger, payer_uname)
        payer_bal = int(payer_acc.get("balance_rp", 0))
        if payer_bal < total_charged_rp:
            return (
                False,
                f"Saldo rekening Celeste Bank pemilik kartu tidak cukup "
                f"({format_rupiah(payer_bal)} / butuh {format_rupiah(total_charged_rp)}: "
                f"harga {format_rupiah(base)} + pajak {format_rupiah(tax_rp)}).",
                None,
                None,
            )

        if require_otp:
            # Batalkan intent pending sebelumnya milik pembayar agar OTP tetap jelas
            for prev in ledger["payment_intents"].values():
                if isinstance(prev, dict) and prev.get("payer_username") == payer_uname and prev.get("status") == "pending":
                    prev["status"] = "cancelled"
                    _mark_otp_status_unlocked(payer_acc, prev.get("otp_id"), "expired")

            tcfg = ledger.get("tier_config")
            payer_eval = _eval_customer_tier(payer_acc, record_snapshot=False, tier_config=tcfg)
            cb_rate, est_cb_rp = calculate_purchase_cashback(
                payer_eval["tier_id"], base, tx_category="subscription", tier_config=tcfg
            )
            cb_pct = round(cb_rate * 100.0, 2)
            cb_otp_note = (
                f" • Estimasi Cashback {payer_eval['tier_label']} {cb_pct:g}%: +{format_rupiah(est_cb_rp)}"
                if est_cb_rp > 0
                else ""
            )

            now = datetime.now()
            intent_id = f"BPI-{secrets.token_hex(4).upper()}"
            expires_at = (now + timedelta(seconds=OTP_TTL_SECONDS)).isoformat(timespec="seconds")
            otp_msg = _push_otp_unlocked(
                payer_acc,
                title="OTP Otorisasi Pembayaran Merchant",
                context=(
                    f"{description} • Harga {format_rupiah(base)} + Pajak {tax_pct:g}% ({format_rupiah(tax_rp)}) "
                    f"= Total {format_rupiah(total_charged_rp)}{cb_otp_note} • "
                    f"Kartu •••• {card_last4} • ID: {intent_id}. Berlaku 5 menit."
                ),
                ttl_seconds=OTP_TTL_SECONDS,
            )
            otp_salt, otp_hash = _hash_secret(otp_msg["code"])
            intent = {
                "intent_id": intent_id,
                "payer_username": payer_uname,
                "payer_tier": payer_eval["tier_id"],
                "payer_tier_label": payer_eval["tier_label"],
                "estimated_cashback_rate_pct": cb_pct,
                "estimated_cashback_rp": int(est_cb_rp),
                "merchant_username": merchant_uname,
                "merchant_account_number": merchant_rec["account_number"],
                "base_amount_rp": base,
                "tax_pct": tax_pct,
                "tax_rp": tax_rp,
                "total_charged_rp": total_charged_rp,
                "merchant_amount_rp": base,
                "gross_amount_rp": total_charged_rp,
                "net_merchant_rp": base,
                "card_last4": card_last4,
                "description": (description or "Pembayaran Merchant")[:80],
                "otp_id": otp_msg["id"],
                "otp_salt": otp_salt,
                "otp_hash": otp_hash,
                "attempts_left": OTP_MAX_ATTEMPTS,
                "created_at": now.isoformat(timespec="seconds"),
                "expires_at": expires_at,
                "status": "pending",
            }
            ledger["payment_intents"][intent_id] = intent
            _save_ledger_unlocked(ledger)
            return (
                True,
                f"Kode OTP 6 digit telah dikirim ke **Kotak Masuk Celeste Bank** pemilik kartu (**{payer_uname}**). "
                f"Berlaku 5 menit (ID Gateway: `{intent_id}`).",
                _public_intent(intent),
                None,
            )

        payment_record = _execute_three_way_settlement_unlocked(
            ledger=ledger,
            payer_username=payer_uname,
            merchant_username=merchant_uname,
            base_amount_rp=base,
            tax_pct=tax_pct,
            tax_rp=tax_rp,
            total_charged_rp=total_charged_rp,
            card_last4=card_last4,
            description=description,
        )
        _save_ledger_unlocked(ledger)
        return (
            True,
            f"Pembayaran berhasil diproses Celeste Bank (`{payment_record['payment_id']}`).",
            None,
            payment_record,
        )


def gateway_confirm_payment(intent_id: str, otp_code: str) -> Tuple[bool, str, Optional[dict]]:
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    iid = (intent_id or "").strip()
    otp_clean = re.sub(r"\s+", "", otp_code or "")
    if not iid:
        return False, "ID transaksi gateway tidak ditemukan.", None
    if not otp_clean.isdigit() or len(otp_clean) != 6:
        return False, "Kode OTP harus berupa 6 digit angka.", None

    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        _cleanup_intents_unlocked(ledger)

        intent = ledger["payment_intents"].get(iid)
        if not isinstance(intent, dict):
            return False, "Transaksi gateway tidak ditemukan.", None
        if intent.get("status") != "pending":
            return False, f"Transaksi tidak lagi aktif (status: {intent.get('status')}).", None

        payer_uname = intent["payer_username"]
        merchant_uname = intent["merchant_username"]
        payer_rec = users_data["users"].get(payer_uname)
        merchant_rec = users_data["users"].get(merchant_uname)
        payer_acc, _ = _ensure_account_unlocked(ledger, payer_uname)

        if not isinstance(payer_rec, dict) or payer_rec.get("role") == "bank_admin" or payer_rec.get("blocked"):
            intent["status"] = "cancelled"
            _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
            _save_ledger_unlocked(ledger)
            return False, "Transaksi dibatalkan: akun pemilik kartu tidak valid atau sedang diblokir oleh Otoritas Bank.", None

        if not isinstance(merchant_rec, dict) or merchant_rec.get("role") == "bank_admin" or merchant_rec.get("blocked"):
            intent["status"] = "cancelled"
            _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
            _save_ledger_unlocked(ledger)
            return False, "Transaksi dibatalkan: rekening merchant tidak valid atau sedang diblokir oleh Otoritas Bank.", None

        if not _verify_secret(otp_clean, intent.get("otp_salt", ""), intent.get("otp_hash", "")):
            left = max(0, int(intent.get("attempts_left", 1)) - 1)
            intent["attempts_left"] = left
            if left <= 0:
                intent["status"] = "failed"
                _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
                _save_ledger_unlocked(ledger)
                return False, "OTP salah 3 kali. Transaksi dibatalkan, silakan ulangi dari awal.", None
            _save_ledger_unlocked(ledger)
            return False, f"Kode OTP salah. Sisa percobaan: **{left}**.", None

        base_rp = int(intent.get("base_amount_rp", intent.get("net_merchant_rp", intent.get("gross_amount_rp", 0))))
        tax_rp = int(intent.get("tax_rp", 0))
        total_charged_rp = int(intent.get("total_charged_rp", intent.get("gross_amount_rp", base_rp + tax_rp)))

        payer_bal = int(payer_acc.get("balance_rp", 0))
        if payer_bal < total_charged_rp:
            intent["status"] = "failed"
            _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
            _save_ledger_unlocked(ledger)
            return (
                False,
                f"Saldo pemilik kartu ({format_rupiah(payer_bal)}) tidak cukup untuk total tagihan "
                f"{format_rupiah(total_charged_rp)} (harga {format_rupiah(base_rp)} + pajak {format_rupiah(tax_rp)}).",
                None,
            )

        payment_record = _execute_three_way_settlement_unlocked(
            ledger=ledger,
            payer_username=payer_uname,
            merchant_username=merchant_uname,
            base_amount_rp=base_rp,
            tax_pct=float(intent["tax_pct"]),
            tax_rp=tax_rp,
            total_charged_rp=total_charged_rp,
            card_last4=str(intent.get("card_last4", "0000")),
            description=str(intent.get("description", "Pembayaran Merchant")),
            intent_id=iid,
        )
        intent["status"] = "completed"
        _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "used")
        _save_ledger_unlocked(ledger)

    return True, f"Pembayaran berhasil diproses (`{payment_record['payment_id']}`).", payment_record


def gateway_cancel_payment(intent_id: str) -> Tuple[bool, str]:
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG
    iid = (intent_id or "").strip()
    if not iid:
        return False, "ID transaksi gateway kosong."
    with _bank_lock:
        ledger = _load_ledger_unlocked()
        intent = ledger["payment_intents"].get(iid)
        if not isinstance(intent, dict):
            return False, "Transaksi gateway tidak ditemukan."
        if intent.get("status") != "pending":
            return False, f"Transaksi sudah berstatus '{intent.get('status')}'."
        intent["status"] = "cancelled"
        payer_acc = ledger["accounts"].get(intent.get("payer_username", ""))
        if payer_acc:
            _mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
        _save_ledger_unlocked(ledger)
    return True, f"Transaksi gateway `{iid}` dibatalkan."


def gateway_refund_payment(payment_id: str, reason: str = "Refund merchant") -> Tuple[bool, str]:
    """Kembalikan settlement 3-arah secara atomik bila aktivasi merchant gagal."""
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG
    pid = (payment_id or "").strip()
    if not pid:
        return False, "ID pembayaran kosong."
    clean_reason = (reason or "Refund merchant").strip()[:80]

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        target = None
        for p in ledger.get("payments", []):
            if isinstance(p, dict) and p.get("payment_id") == pid:
                target = p
                break
        if not target:
            return False, f"Pembayaran `{pid}` tidak ditemukan."
        if target.get("status") == "REFUNDED":
            return False, f"Pembayaran `{pid}` sudah pernah direfund."

        payer_uname = target["payer_username"]
        merchant_uname = target["merchant_username"]
        merchant_amt = int(target.get("merchant_amount_rp", target.get("net_merchant_rp", 0)))
        tax = int(target.get("tax_rp", 0))
        total_charged = int(target.get("total_charged_rp", target.get("gross_amount_rp", merchant_amt + tax)))

        merchant_acc, _ = _ensure_account_unlocked(ledger, merchant_uname)
        payer_acc, _ = _ensure_account_unlocked(ledger, payer_uname)

        # Validasi kecukupan saldo sebelum mutasi agar saldo tidak pernah menjadi negatif.
        merchant_bal = int(merchant_acc.get("balance_rp", 0))
        payer_bal = int(payer_acc.get("balance_rp", 0))
        treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0))
        applied_cb = (
            payer_acc.get("benefit_usage", {})
            .get("applied_benefits", {})
            .get(f"cashback:{pid}")
        )
        expected_cb_rp = (
            max(0, int(applied_cb.get("cashback_rp", 0)))
            if isinstance(applied_cb, dict) and applied_cb.get("status") == "APPLIED"
            else 0
        )
        payer_projected_before_cb = (
            payer_bal
            - (merchant_amt if payer_uname == merchant_uname else 0)
            + total_charged
        )
        treasury_after_cb = treasury_bal + expected_cb_rp

        issues: List[str] = []
        if merchant_amt > 0 and merchant_bal < merchant_amt:
            issues.append(
                f"saldo merchant `{merchant_uname}` tidak cukup ({format_rupiah(merchant_bal)} / butuh {format_rupiah(merchant_amt)})"
            )
        if tax > 0 and treasury_after_cb < tax:
            issues.append(
                f"saldo Kas Bank setelah reversal cashback tidak cukup untuk reversal pajak "
                f"({format_rupiah(treasury_after_cb)} / butuh {format_rupiah(tax)})"
            )
        if expected_cb_rp > 0 and payer_projected_before_cb < expected_cb_rp:
            issues.append(
                f"saldo proyeksi pembayar `{payer_uname}` tidak cukup untuk reversal cashback "
                f"({format_rupiah(payer_projected_before_cb)} / butuh {format_rupiah(expected_cb_rp)})"
            )

        if issues:
            target["needs_reconciliation"] = True
            target["refund_reconciliation"] = {
                "recorded_at": datetime.now().isoformat(timespec="seconds"),
                "reason": clean_reason,
                "issues": issues,
                "merchant_balance_rp": merchant_bal,
                "merchant_required_rp": merchant_amt,
                "payer_balance_rp": payer_bal,
                "cashback_reversal_required_rp": expected_cb_rp,
                "treasury_balance_rp": treasury_bal,
                "treasury_after_cashback_reversal_rp": treasury_after_cb,
                "tax_required_rp": tax,
            }
            _append_admin_audit_unlocked(ledger, {
                "action": "REFUND_RECONCILIATION_REQUIRED",
                "admin": "system",
                "target_username": merchant_uname,
                "old_tier": "-",
                "new_tier": "-",
                "mode": "RECONCILIATION",
                "expires_at": None,
                "reason": f"Refund {pid} ditahan: {'; '.join(issues)}"[:120],
            })
            _save_ledger_unlocked(ledger)
            return False, "Refund ditahan untuk rekonsiliasi Admin Bank agar saldo tidak minus: " + "; ".join(issues)

        merchant_acc["balance_rp"] = merchant_bal - merchant_amt
        _append_mutation(merchant_acc, "REFUND_OUT", f"Reversal {pid}: {clean_reason}", -merchant_amt)

        payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) + total_charged
        _append_mutation(payer_acc, "REFUND", f"Refund {pid}: {clean_reason}", total_charged)

        rev_ok, rev_cb_rp, _ = reverse_purchase_cashback(payer_acc, pid, clean_reason)
        if rev_ok and rev_cb_rp > 0:
            payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) - rev_cb_rp
            _append_mutation(payer_acc, "CASHBACK_REVERSAL", f"Pembatalan cashback {pid}: {clean_reason}", -rev_cb_rp)
            _append_treasury_mutation(
                ledger,
                "CASHBACK_REVERSAL",
                f"Pengembalian promo cashback {pid}: {clean_reason}",
                rev_cb_rp,
            )
            ledger["promo_cashback_total_rp"] = max(0, int(ledger.get("promo_cashback_total_rp", 0)) - rev_cb_rp)
            target["cashback_reversed_rp"] = int(rev_cb_rp)

        if tax > 0:
            _append_treasury_mutation(ledger, "REFUND_PAJAK", f"Reversal pajak {pid}: {clean_reason}", -tax)

        tcfg = ledger.get("tier_config")
        _eval_customer_tier(payer_acc, tier_config=tcfg)
        _eval_customer_tier(merchant_acc, tier_config=tcfg)

        refunded_at = datetime.now().isoformat(timespec="seconds")
        target["status"] = "REFUNDED"
        target["refund_reason"] = clean_reason
        target["refunded_at"] = refunded_at
        if target.get("needs_reconciliation"):
            target["needs_reconciliation"] = False
            if isinstance(target.get("refund_reconciliation"), dict):
                target["refund_reconciliation"]["reconciled_at"] = refunded_at
        _save_ledger_unlocked(ledger)

    return True, f"Refund `{pid}` sebesar {format_rupiah(total_charged)} berhasil diproses."


# ═══════════════════════════════════════════════════════════════
# GATEWAY KARTU DEBIT UNTUK PORTAL KERJA (/work/)
# ═══════════════════════════════════════════════════════════════

def _card_fingerprint(card: dict) -> str:
    raw = (
        f"{card.get('last4', '')}|{card.get('expiry', '')}|"
        f"{card.get('cvv_hash', '')}|{card.get('created_at', '')}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _validate_card_binding_unlocked(
    users_data: dict,
    ledger: dict,
    bank_username: str,
    card_fingerprint: str,
) -> Tuple[bool, str, Optional[dict], Optional[dict]]:
    uname = _normalize_username(bank_username)
    rec = users_data.get("users", {}).get(uname)
    if not isinstance(rec, dict):
        return False, "Akun pemilik kartu tidak ditemukan di Celeste Bank.", None, None
    if rec.get("role") == "bank_admin":
        return False, "Akun Admin Bank tidak dapat digunakan pada Portal Kerja nasabah.", None, None
    if rec.get("blocked"):
        return False, f"Akses ditolak: {_blocked_message(rec)}", None, None

    acc, _ = _ensure_account_unlocked(ledger, uname)
    card = acc.get("card")
    if not isinstance(card, dict):
        return False, "Kartu debit virtual sudah tidak aktif atau belum diterbitkan di Celeste Bank (/bank/). Silakan verifikasi ulang kartu Anda.", None, None

    ok_exp, _ = _validate_expiry_str(card.get("expiry", ""), check_not_expired=True)
    if not ok_exp:
        return False, "Masa berlaku kartu debit Anda telah kedaluwarsa. Perbarui kartu di Celeste Bank (/bank/).", None, None

    expected_fp = _card_fingerprint(card)
    if not card_fingerprint or not hmac.compare_digest(expected_fp, str(card_fingerprint)):
        return False, "Kartu debit Anda telah diganti atau diterbitkan ulang di Celeste Bank (/bank/). Silakan verifikasi ulang dengan kartu terbaru.", None, None

    return True, "", rec, acc


def gateway_verify_debit_card(
    card_number: str,
    expiry: str,
    cvv: str,
) -> Tuple[bool, str, Optional[dict]]:
    """Verifikasi kartu debit virtual Celeste Bank untuk login Portal Kerja (/work/)."""
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    digits = re.sub(r"[\s-]+", "", card_number or "")
    if not digits.isdigit() or len(digits) != 16:
        return False, "Nomor kartu debit harus tepat 16 digit angka.", None
    if not digits.startswith("9999"):
        return False, "Demi keamanan simulasi, gunakan kartu fiktif Celeste Bank yang diawali 9999.", None
    ok_exp, exp_or_err = _validate_expiry_str(expiry, check_not_expired=True)
    if not ok_exp:
        return False, exp_or_err, None
    cvv_clean = (cvv or "").strip()
    if not cvv_clean.isdigit() or len(cvv_clean) != 3:
        return False, "CVV simulasi harus tepat 3 digit angka.", None

    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked()
        uname, card = _find_card_owner_unlocked(ledger, digits)
        if not uname or not isinstance(card, dict):
            return False, "Nomor kartu debit tidak ditemukan atau belum diterbitkan di Celeste Bank (/bank/).", None

        rec = users_data.get("users", {}).get(uname)
        if not isinstance(rec, dict):
            return False, "Akun pemilik kartu tidak valid di Celeste Bank.", None
        if rec.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak dapat digunakan pada Portal Kerja nasabah.", None
        if rec.get("blocked"):
            return False, f"Akses ditolak: {_blocked_message(rec)}", None

        if str(card.get("expiry", "")).strip() != exp_or_err:
            return False, "Tanggal kedaluwarsa (MM/YY) kartu tidak cocok.", None
        if not _verify_secret(cvv_clean, card.get("cvv_salt", ""), card.get("cvv_hash", "")):
            return False, "CVV kartu tidak cocok.", None

        acc, changed = _ensure_account_unlocked(ledger, uname)
        if changed:
            _save_ledger_unlocked(ledger)

        return True, "Kartu debit terverifikasi.", {
            "bank_username": uname,
            "account_number": rec.get("account_number", "-"),
            "display_name": rec.get("display_name") or uname,
            "holder_name": card.get("holder_name") or uname.upper(),
            "card_last4": str(card.get("last4", "0000")),
            "card_expiry": str(card.get("expiry", "")),
            "card_fingerprint": _card_fingerprint(card),
            "balance_rp": int(acc.get("balance_rp", 0)),
        }


def gateway_check_card_binding(
    bank_username: str,
    card_fingerprint: str,
) -> Tuple[bool, str, Optional[dict]]:
    """Validasi ulang keterikatan kartu debit & status rekening untuk sesi Portal Kerja."""
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    today_prefix = date.today().isoformat()
    with _bank_lock:
        users_data = _load_users_unlocked()
        ledger = _load_ledger_unlocked(strict=True)
        ok, err, rec, acc = _validate_card_binding_unlocked(
            users_data, ledger, bank_username, card_fingerprint
        )
        if not ok or rec is None or acc is None:
            return False, err, None

        card = acc["card"]
        mutations = list(acc.get("mutations", []))
        earned_today = sum(
            int(m.get("amount_rp", 0))
            for m in mutations
            if int(m.get("amount_rp", 0)) > 0 and str(m.get("time", "")).startswith(today_prefix)
        )
        uname = rec["username"]
        return True, "", {
            "bank_username": uname,
            "account_number": rec.get("account_number", "-"),
            "display_name": rec.get("display_name") or uname,
            "holder_name": card.get("holder_name") or uname.upper(),
            "card_last4": str(card.get("last4", "0000")),
            "card_expiry": str(card.get("expiry", "")),
            "card_fingerprint": _card_fingerprint(card),
            "balance_rp": int(acc.get("balance_rp", 0)),
            "earned_today_rp": earned_today,
        }


def gateway_credit_work_reward(
    bank_username: str,
    card_fingerprint: str,
    amount_rp: int,
    tx_type: str,
    description: str,
) -> Tuple[bool, str, Optional[int]]:
    """Jalur kredit reward kerja legacy dinonaktifkan (fail-closed) tanpa lawan treasury."""
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    return False, LEGACY_WORK_ENDPOINT_DISABLED_MSG, None


def gateway_execute_slot_wager(
    bank_username: str,
    card_fingerprint: str,
    bet_rp: int,
    payout_rp: int,
    bet_desc: str,
    win_desc: str,
) -> Tuple[bool, str, Optional[int]]:
    """Jalur taruhan slot legacy dinonaktifkan (fail-closed) tanpa lawan treasury."""
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    return False, LEGACY_WORK_ENDPOINT_DISABLED_MSG, None


# ═══════════════════════════════════════════════════════════════
# SUB-TAHAP 2C-1: DEPOSITO BERJANGKA (TERM DEPOSITS)
# ═══════════════════════════════════════════════════════════════

def _parse_term_deposit_int(val, label: str) -> Tuple[bool, str, int]:
    """Validasi angka bulat ketat untuk operasi deposito berjangka memakai numeric_input."""
    if isinstance(val, (bool, float)) or val is None:
        return False, f"{label} harus berupa angka bulat valid.", 0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0
        raw = s
    elif isinstance(val, int):
        raw = val
    else:
        return False, f"{label} harus berupa angka bulat valid.", 0
    try:
        whole = parse_whole_number(raw)
    except ValueError:
        return False, f"{label} harus berupa angka bulat valid.", 0
    return True, "", int(whole)


def _validate_optional_td_session(
    session_token: Optional[str],
    target_username: str,
) -> Tuple[bool, str]:
    if session_token is None:
        return True, ""
    try:
        sess_user = require_bank_session(session_token)
    except gr.Error as exc:
        return False, str(exc)
    if _normalize_username(sess_user.get("username", "")) != _normalize_username(target_username):
        return False, "Akses ditolak: sesi tidak cocok dengan pemilik rekening deposito."
    return True, ""


def _summarize_term_deposit_config_changes(old_cfg: dict, new_cfg: dict) -> str:
    parts: List[str] = []
    if old_cfg.get("enabled") != new_cfg.get("enabled"):
        parts.append(f"enabled={new_cfg.get('enabled')}")
    if old_cfg.get("tenors") != new_cfg.get("tenors"):
        ten_str = ", ".join(f"{d}hr:{r:g}%" for d, r in sorted(new_cfg.get("tenors", {}).items()))
        parts.append(f"tenors=[{ten_str}]")
    if old_cfg.get("min_principal_rp") != new_cfg.get("min_principal_rp"):
        parts.append(f"min={format_rupiah(int(new_cfg.get('min_principal_rp', 0)))}")
    if old_cfg.get("max_active_per_account") != new_cfg.get("max_active_per_account"):
        parts.append(f"max_aktif={new_cfg.get('max_active_per_account')}")
    if old_cfg.get("early_break_penalty_pct") != new_cfg.get("early_break_penalty_pct"):
        parts.append(f"penalti={float(new_cfg.get('early_break_penalty_pct', 0.0)):g}%")
    if old_cfg.get("treasury_liquidity_buffer_ratio") != new_cfg.get("treasury_liquidity_buffer_ratio"):
        parts.append(f"buffer={float(new_cfg.get('treasury_liquidity_buffer_ratio', 1.0)):g}")
    return (", ".join(parts) if parts else "Tanpa perubahan nilai")[:120]


def get_term_deposit_config() -> dict:
    """Ambil salinan read-only konfigurasi deposito berjangka aktif (fallback aman untuk ledger lama)."""
    with _bank_lock:
        if not os.path.exists(BANK_LEDGER_PATH):
            return sanitize_term_deposit_config(None)
        ledger = _load_ledger_unlocked(strict=True)
        return sanitize_term_deposit_config(ledger.get("term_deposit_config"))


def update_term_deposit_config(
    session_token: Optional[str],
    raw_config: dict,
    reason: str = "",
) -> Tuple[bool, str, dict]:
    """Simpan konfigurasi deposito berjangka (khusus Admin Bank, validasi fail-closed, tercatat di audit log)."""
    admin = _require_bank_admin(session_token)
    ok, err, clean_cfg = validate_term_deposit_config(raw_config)
    if not ok:
        return False, err, get_term_deposit_config()

    with _bank_lock:
        ledger = _load_ledger_unlocked()
        old_cfg = sanitize_term_deposit_config(ledger.get("term_deposit_config"))
        ledger["term_deposit_config"] = clean_cfg
        summary = (reason or "").strip()[:120] or _summarize_term_deposit_config_changes(old_cfg, clean_cfg)
        _append_admin_audit_unlocked(ledger, {
            "action": "TERM_DEPOSIT_CONFIG_UPDATE",
            "admin": admin["username"],
            "target_username": "-",
            "old_tier": "-",
            "new_tier": "-",
            "mode": "CONFIG",
            "expires_at": None,
            "reason": summary,
        })
        _save_ledger_unlocked(ledger)
        saved = sanitize_term_deposit_config(ledger["term_deposit_config"])

    return (
        True,
        f"Konfigurasi Deposito Berjangka berhasil diperbarui (rate berlaku untuk kontrak baru). Perubahan: **{summary}**.",
        saved,
    )


def open_term_deposit(
    username: str,
    principal_rp,
    tenor_days,
    now: Optional[datetime] = None,
    session_token: Optional[str] = None,
) -> Tuple[bool, str, Optional[dict]]:
    """
    Buka kontrak deposito berjangka baru secara atomik (double-entry Δ = 0).
    Pokok dipindahkan dari `balance_rp` nasabah ke `treasury` dengan tipe `TERM_DEPOSIT_OPEN`
    (dikecualikan dari pendapatan organik), dan kontrak disimpan di `account["term_deposits"]`
    terpisah dari `mutations` dengan `annual_rate_pct` & `early_break_penalty_pct` terkunci.
    """
    uname = _normalize_username(username)
    if not uname:
        return False, "Username nasabah wajib diisi.", None
    ok_sess, err_sess = _validate_optional_td_session(session_token, uname)
    if not ok_sess:
        return False, err_sess, None

    ok_p, err_p, principal = _parse_term_deposit_int(principal_rp, "Nominal pokok deposito")
    if not ok_p:
        return False, err_p, None
    if principal <= 0:
        return False, "Nominal pokok deposito harus lebih besar dari Rp 0.", None

    ok_t, err_t, tenor = _parse_term_deposit_int(tenor_days, "Tenor deposito (hari)")
    if not ok_t:
        return False, err_t, None
    if tenor <= 0:
        return False, "Tenor deposito harus lebih besar dari 0 hari.", None

    try:
        now_dt = normalize_datetime(now)
    except ValueError as exc:
        return False, str(exc), None

    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = users_data.get("users", {}).get(uname)
        if not isinstance(rec, dict):
            return False, "Akun nasabah tidak ditemukan.", None
        if rec.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak dapat membuka deposito berjangka.", None
        if rec.get("blocked"):
            return False, _blocked_message(rec), None

        ledger = _load_ledger_unlocked()
        cfg = sanitize_term_deposit_config(ledger.get("term_deposit_config"))
        if not cfg.get("enabled", True):
            return False, "Layanan deposito berjangka sedang dinonaktifkan sementara.", None

        min_principal = int(cfg["min_principal_rp"])
        if principal < min_principal:
            return False, f"Nominal pokok minimal deposito adalah {format_rupiah(min_principal)}.", None

        tenors = cfg.get("tenors", {})
        if tenor not in tenors:
            return False, f"Tenor {tenor} hari tidak tersedia pada konfigurasi deposito aktif.", None

        acc, _ = _ensure_account_unlocked(ledger, uname)
        balance = int(acc.get("balance_rp", 0))
        if balance < principal:
            return (
                False,
                f"Saldo tidak cukup ({format_rupiah(balance)} / butuh {format_rupiah(principal)}).",
                None,
            )

        max_active = int(cfg["max_active_per_account"])
        open_count = sum(
            1
            for c in acc["term_deposits"].values()
            if isinstance(c, dict) and str(c.get("status", "")).strip().lower() in OPEN_STATUSES
        )
        if open_count >= max_active:
            return (
                False,
                f"Batas maksimal kontrak deposito aktif ({max_active}) untuk akun ini telah tercapai.",
                None,
            )

        locked_rate_pct = float(tenors[tenor])
        locked_penalty_pct = float(cfg["early_break_penalty_pct"])
        expected_interest = calculate_expected_interest_rp(principal, locked_rate_pct, tenor)

        locked_principal_total, active_interest_total = compute_global_term_deposit_exposure(
            ledger.get("accounts", {})
        )
        treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0))
        buffer_ratio = float(cfg.get("treasury_liquidity_buffer_ratio", 1.0))
        ok_liq, budget_rp, projected_rp = check_treasury_interest_guardrail(
            treasury_balance_rp=treasury_bal,
            locked_principal_rp=locked_principal_total,
            active_interest_liability_rp=active_interest_total,
            new_interest_rp=expected_interest,
            buffer_ratio=buffer_ratio,
        )
        if not ok_liq:
            return (
                False,
                "Likuiditas Kas Bank belum mencukupi untuk menjamin kewajiban bunga deposito baru "
                f"(butuh proyeksi bunga {format_rupiah(projected_rp)} > anggaran {format_rupiah(budget_rp)}).",
                None,
            )

        # Buat deposit_id unik
        deposit_id = ""
        for _ in range(16):
            cand = f"TD-{now_dt.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4).upper()}"
            if cand not in acc["term_deposits"]:
                deposit_id = cand
                break
        if not deposit_id:
            return False, "Gagal membuat ID kontrak deposito unik.", None

        contract = build_term_deposit_contract(
            deposit_id=deposit_id,
            username=uname,
            principal_rp=principal,
            tenor_days=tenor,
            annual_rate_pct=locked_rate_pct,
            early_break_penalty_pct=locked_penalty_pct,
            opened_dt=now_dt,
        )

        # Double-entry Δ = 0: pokok pindah dari balance_rp nasabah ke treasury
        acc["balance_rp"] = balance - principal
        _append_mutation(
            acc,
            "TERM_DEPOSIT_OPEN",
            f"Pembukaan Deposito {deposit_id} ({tenor} hr @ {locked_rate_pct:g}% p.a.)",
            -principal,
        )
        _append_treasury_mutation(
            ledger,
            "TERM_DEPOSIT_OPEN",
            f"Tampungan Pokok Deposito {deposit_id} ({uname}, {tenor} hr)",
            principal,
        )
        acc["term_deposits"][deposit_id] = contract
        _eval_customer_tier(acc, as_of=now_dt.date(), tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)

    return (
        True,
        f"Deposito `{deposit_id}` berhasil dibuka sebesar {format_rupiah(principal)} "
        f"(tenor {tenor} hari, bunga terkunci {locked_rate_pct:g}% p.a., "
        f"estimasi bunga {format_rupiah(expected_interest)}).",
        copy.deepcopy(contract),
    )


def mature_or_settle_term_deposit(
    username: str,
    deposit_id: str,
    now: Optional[datetime] = None,
    session_token: Optional[str] = None,
) -> Tuple[bool, str, Optional[dict]]:
    """
    Cairkan kontrak deposito berjangka saat/setelah jatuh tempo (`active`/`matured` -> `settled`).
    Double-entry Δ = 0 dari `treasury` ke `balance_rp` nasabah (mutasi pokok dan bunga terpisah).
    Idempoten: kontrak berstatus akhir tidak pernah dibayar dua kali.
    """
    uname = _normalize_username(username)
    did = str(deposit_id or "").strip()
    if not uname or not did:
        return False, "Username dan ID deposito wajib diisi.", None
    ok_sess, err_sess = _validate_optional_td_session(session_token, uname)
    if not ok_sess:
        return False, err_sess, None

    try:
        now_dt = normalize_datetime(now)
    except ValueError as exc:
        return False, str(exc), None

    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = users_data.get("users", {}).get(uname)
        if not isinstance(rec, dict):
            return False, "Akun nasabah tidak ditemukan.", None
        if rec.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak memiliki deposito berjangka.", None
        if rec.get("blocked"):
            return False, _blocked_message(rec), None

        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        contract = acc["term_deposits"].get(did)
        if not isinstance(contract, dict):
            return False, f"Kontrak deposito `{did}` tidak ditemukan.", None

        cur_status = str(contract.get("status", "")).strip().lower()
        if cur_status == STATUS_SETTLED:
            return False, f"Deposito `{did}` sudah dicairkan sebelumnya (idempoten).", copy.deepcopy(contract)
        if cur_status == STATUS_BROKEN_EARLY:
            return False, f"Deposito `{did}` sudah dicairkan dini sebelumnya.", copy.deepcopy(contract)

        maturity_dt = parse_contract_datetime(contract.get("maturity_at"))
        if maturity_dt is None:
            return False, f"Tanggal jatuh tempo kontrak `{did}` tidak valid.", None

        ok_tr, err_tr = validate_transition(cur_status, STATUS_SETTLED, now_dt, maturity_dt)
        if not ok_tr:
            return False, err_tr, copy.deepcopy(contract)

        principal = int(contract.get("principal_rp", 0))
        interest = int(contract.get("expected_interest_rp", 0))
        total_payout = principal + interest

        treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0))
        if treasury_bal < total_payout:
            return (
                False,
                "Kas Bank belum mencukupi untuk mencairkan pokok dan bunga deposito ini "
                f"({format_rupiah(treasury_bal)} / butuh {format_rupiah(total_payout)}).",
                copy.deepcopy(contract),
            )

        # Double-entry Δ = 0: kembalikan pokok + bunga dari treasury ke nasabah
        acc["balance_rp"] = int(acc.get("balance_rp", 0)) + principal
        _append_mutation(
            acc,
            "TERM_DEPOSIT_MATURE_PRINCIPAL",
            f"Pencairan Pokok Deposito {did} (jatuh tempo)",
            principal,
        )
        _append_treasury_mutation(
            ledger,
            "TERM_DEPOSIT_MATURE_PRINCIPAL",
            f"Pencairan Pokok Deposito {did} ({uname})",
            -principal,
        )
        if interest > 0:
            acc["balance_rp"] = int(acc.get("balance_rp", 0)) + interest
            _append_mutation(
                acc,
                "TERM_DEPOSIT_INTEREST",
                f"Bunga Deposito {did} ({float(contract.get('annual_rate_pct', 0.0)):g}% p.a.)",
                interest,
            )
            _append_treasury_mutation(
                ledger,
                "TERM_DEPOSIT_INTEREST",
                f"Pembayaran Bunga Deposito {did} ({uname})",
                -interest,
            )

        contract["status"] = STATUS_SETTLED
        contract["settled_at"] = now_dt.isoformat(timespec="seconds")
        contract["payout_principal_rp"] = principal
        contract["payout_interest_rp"] = interest
        contract["penalty_rp"] = 0

        _eval_customer_tier(acc, as_of=now_dt.date(), tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)

    return (
        True,
        f"Deposito `{did}` berhasil dicairkan: pokok {format_rupiah(principal)} + bunga {format_rupiah(interest)} "
        f"= {format_rupiah(total_payout)}.",
        copy.deepcopy(contract),
    )


def break_term_deposit_early(
    username: str,
    deposit_id: str,
    now: Optional[datetime] = None,
    session_token: Optional[str] = None,
) -> Tuple[bool, str, Optional[dict]]:
    """
    Pencairan dini kontrak deposito berjangka sebelum jatuh tempo (`active` -> `broken_early`).
    - Bunga hangus (0).
    - Default `early_break_penalty_pct == 0.0`: 100% pokok kembali (Δ = 0).
    - Jika `early_break_penalty_pct > 0.0`: `penalty_rp` ditahan di `treasury` sebagai pendapatan
      organik `TERM_DEPOSIT_PENALTY` (dicatat lebih dulu sebelum debit pokok), sisanya kembali
      ke nasabah (Δ = 0).
    Idempoten: kontrak berstatus akhir tidak pernah dibayar dua kali.
    """
    uname = _normalize_username(username)
    did = str(deposit_id or "").strip()
    if not uname or not did:
        return False, "Username dan ID deposito wajib diisi.", None
    ok_sess, err_sess = _validate_optional_td_session(session_token, uname)
    if not ok_sess:
        return False, err_sess, None

    try:
        now_dt = normalize_datetime(now)
    except ValueError as exc:
        return False, str(exc), None

    with _bank_lock:
        users_data = _load_users_unlocked()
        rec = users_data.get("users", {}).get(uname)
        if not isinstance(rec, dict):
            return False, "Akun nasabah tidak ditemukan.", None
        if rec.get("role") == "bank_admin":
            return False, "Akun Admin Bank tidak memiliki deposito berjangka.", None
        if rec.get("blocked"):
            return False, _blocked_message(rec), None

        ledger = _load_ledger_unlocked()
        acc, _ = _ensure_account_unlocked(ledger, uname)
        contract = acc["term_deposits"].get(did)
        if not isinstance(contract, dict):
            return False, f"Kontrak deposito `{did}` tidak ditemukan.", None

        cur_status = str(contract.get("status", "")).strip().lower()
        if cur_status in TERMINAL_STATUSES:
            return False, f"Deposito `{did}` sudah berstatus akhir `{cur_status}` (idempoten).", copy.deepcopy(contract)

        maturity_dt = parse_contract_datetime(contract.get("maturity_at"))
        if maturity_dt is None:
            return False, f"Tanggal jatuh tempo kontrak `{did}` tidak valid.", None

        ok_tr, err_tr = validate_transition(cur_status, STATUS_BROKEN_EARLY, now_dt, maturity_dt)
        if not ok_tr:
            return False, err_tr, copy.deepcopy(contract)

        principal = int(contract.get("principal_rp", 0))
        penalty_pct = float(contract.get("early_break_penalty_pct", 0.0))
        penalty_rp = calculate_early_break_penalty_rp(principal, penalty_pct)
        payout_principal = principal - penalty_rp

        treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0))
        if treasury_bal < payout_principal:
            return (
                False,
                "Kas Bank belum mencukupi untuk pencairan dini deposito ini "
                f"({format_rupiah(treasury_bal)} / butuh {format_rupiah(payout_principal)}).",
                copy.deepcopy(contract),
            )

        # Double-entry Δ = 0
        if payout_principal > 0:
            acc["balance_rp"] = int(acc.get("balance_rp", 0)) + payout_principal
            pen_note = f", penalti {format_rupiah(penalty_rp)}" if penalty_rp > 0 else ""
            _append_mutation(
                acc,
                "TERM_DEPOSIT_BREAK_EARLY",
                f"Pencairan Dini Deposito {did} (bunga hangus{pen_note})",
                payout_principal,
            )

        if penalty_rp > 0:
            # Catat pendapatan penalti lebih dulu agar balance_after_rp treasury tidak pernah negatif
            _append_treasury_mutation(
                ledger,
                "TERM_DEPOSIT_PENALTY",
                f"Penalti Pencairan Dini Deposito {did} ({uname}, {penalty_pct:g}%)",
                penalty_rp,
            )
            _append_treasury_mutation(
                ledger,
                "TERM_DEPOSIT_BREAK_EARLY",
                f"Pengembalian Pokok Deposito Cair Dini {did} ({uname})",
                -principal,
            )
        else:
            _append_treasury_mutation(
                ledger,
                "TERM_DEPOSIT_BREAK_EARLY",
                f"Pengembalian Pokok Deposito Cair Dini {did} ({uname})",
                -principal,
            )

        contract["status"] = STATUS_BROKEN_EARLY
        contract["settled_at"] = now_dt.isoformat(timespec="seconds")
        contract["payout_principal_rp"] = payout_principal
        contract["payout_interest_rp"] = 0
        contract["penalty_rp"] = penalty_rp

        _eval_customer_tier(acc, as_of=now_dt.date(), tier_config=ledger.get("tier_config"))
        _save_ledger_unlocked(ledger)

    return (
        True,
        f"Deposito `{did}` dicairkan dini: pokok kembali {format_rupiah(payout_principal)}, "
        f"bunga Rp 0, penalti {format_rupiah(penalty_rp)}.",
        copy.deepcopy(contract),
    )


def list_term_deposits(
    username: Optional[str] = None,
    status: Optional[str] = None,
    now: Optional[datetime] = None,
) -> List[dict]:
    """Daftar baca-saja kontrak deposito berjangka (mempromosikan `active` -> `matured` di tampilan bila jatuh tempo)."""
    now_dt = normalize_datetime(now)
    filter_user = _normalize_username(username) if username is not None else None
    filter_status = str(status).strip().lower() if status is not None else None

    with _bank_lock:
        if not os.path.exists(BANK_LEDGER_PATH):
            return []
        ledger = _load_ledger_unlocked(strict=True)
        accounts = ledger.get("accounts", {})
        target_accounts = (
            [accounts.get(filter_user)] if filter_user is not None else list(accounts.values())
        )
        items: List[dict] = []
        for acc in target_accounts:
            if not isinstance(acc, dict):
                continue
            deposits = acc.get("term_deposits")
            if not isinstance(deposits, dict):
                continue
            for c in deposits.values():
                if not isinstance(c, dict):
                    continue
                item = copy.deepcopy(c)
                eff_status = compute_effective_status(item, now_dt)
                item["effective_status"] = eff_status
                if filter_status and eff_status != filter_status and item.get("status") != filter_status:
                    continue
                items.append(item)

    items.sort(key=lambda r: (str(r.get("opened_at", "")), str(r.get("deposit_id", ""))), reverse=True)
    return items


def get_term_deposit_summary(
    username: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Ringkasan baca-saja eksposur deposito berjangka (total pokok terkunci, kewajiban bunga aktif, jumlah kontrak)."""
    now_dt = normalize_datetime(now)
    filter_user = _normalize_username(username) if username is not None else None

    with _bank_lock:
        if not os.path.exists(BANK_LEDGER_PATH):
            ledger = _empty_ledger_store()
        else:
            ledger = _load_ledger_unlocked(strict=True)

        cfg = sanitize_term_deposit_config(ledger.get("term_deposit_config"))
        accounts = ledger.get("accounts", {})
        global_locked_principal, global_active_interest = compute_global_term_deposit_exposure(accounts)
        treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0))
        available_for_interest = max(0, treasury_bal - global_locked_principal)
        _, interest_budget_rp, _ = check_treasury_interest_guardrail(
            treasury_balance_rp=treasury_bal,
            locked_principal_rp=global_locked_principal,
            active_interest_liability_rp=0,
            new_interest_rp=0,
            buffer_ratio=float(cfg.get("treasury_liquidity_buffer_ratio", 1.0)),
        )
        remaining_interest_capacity = max(0, interest_budget_rp - global_active_interest)

        target_accounts = (
            [accounts.get(filter_user)] if filter_user is not None else list(accounts.values())
        )
        locked_principal_rp = 0
        active_interest_liability_rp = 0
        active_count = 0
        matured_ready_count = 0
        settled_count = 0
        broken_early_count = 0
        total_count = 0

        for acc in target_accounts:
            if not isinstance(acc, dict):
                continue
            deposits = acc.get("term_deposits")
            if not isinstance(deposits, dict):
                continue
            for c in deposits.values():
                if not isinstance(c, dict):
                    continue
                total_count += 1
                raw_status = str(c.get("status", "")).strip().lower()
                eff_status = compute_effective_status(c, now_dt)
                if raw_status in OPEN_STATUSES:
                    locked_principal_rp += max(0, int(c.get("principal_rp", 0) or 0))
                    active_interest_liability_rp += max(0, int(c.get("expected_interest_rp", 0) or 0))
                if eff_status == STATUS_ACTIVE:
                    active_count += 1
                elif eff_status == STATUS_MATURED:
                    matured_ready_count += 1
                elif raw_status == STATUS_SETTLED:
                    settled_count += 1
                elif raw_status == STATUS_BROKEN_EARLY:
                    broken_early_count += 1

    return {
        "username": filter_user,
        "locked_principal_rp": locked_principal_rp,
        "active_interest_liability_rp": active_interest_liability_rp,
        "open_count": active_count + matured_ready_count,
        "active_count": active_count,
        "matured_ready_count": matured_ready_count,
        "settled_count": settled_count,
        "broken_early_count": broken_early_count,
        "total_count": total_count,
        "global_locked_principal_rp": global_locked_principal,
        "global_active_interest_liability_rp": global_active_interest,
        "treasury_balance_rp": treasury_bal,
        "treasury_available_for_interest_rp": available_for_interest,
        "treasury_interest_budget_rp": interest_budget_rp,
        "treasury_remaining_interest_capacity_rp": remaining_interest_capacity,
        "config": cfg,
    }
