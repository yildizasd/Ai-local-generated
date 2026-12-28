"""central_bank_service.py: Core Bank Sentral CelesteImperia (Tahap 5C-2).

Ruang lingkup Tahap 5C-2:
- Storage: `D:\\CelesteImperia\\data\\central_bank.json` + cross-process lock
  `D:\\CelesteImperia\\data\\central_bank.json.lock` (seluruh path dapat di-override untuk tes).
- Jurnal dua-fase (PENDING -> mutasi file tujuan -> COMMITTED) di atas helper
  `bank_service.py` (Tahap 5C-1) dan `work_coin_pool.py` (Tahap 5B-1).
- Urutan lock baku (bebas deadlock):
  `central_bank.json.lock` -> `.bank.lock` -> `work_coin_pool.json.lock`.
- Aritmetika integer murni (menolak `bool` dan `float`, floor division `//`).
- Seluruh timestamp dan periode bulanan (`YYYY-MM`) memakai WIB (UTC+7).
- Belum menyentuh UI (`/control/`, `/bank`, `/work` dikerjakan di Tahap 5D).
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import copy
from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any, Callable, Dict, List, Mapping, Optional
import uuid

import bank_service
import config
from file_lock import get_process_file_lock, write_json_atomic
import work_coin_pool


# ═══════════════════════════════════════════════════════════════
# KONSTANTA & SKEMA
# ═══════════════════════════════════════════════════════════════

SCHEMA_VERSION = 1
WIB_TZ = timezone(timedelta(hours=7))

DATA_FOLDER = config.DATA_FOLDER
CENTRAL_BANK_FILENAME = "central_bank.json"
CENTRAL_BANK_LOCK_FILENAME = "central_bank.json.lock"
CENTRAL_BANK_PATH = os.path.join(DATA_FOLDER, CENTRAL_BANK_FILENAME)
_DEFAULT_CENTRAL_BANK_PATH = CENTRAL_BANK_PATH
CENTRAL_BANK_LOCK_PATH = os.path.join(DATA_FOLDER, CENTRAL_BANK_LOCK_FILENAME)
_DEFAULT_CENTRAL_BANK_LOCK_PATH = CENTRAL_BANK_LOCK_PATH

DEFAULT_CELESTE_FX_RATE_RP = 1_000
MIN_FX_RATE_RP = 100
MAX_FX_RATE_RP = 100_000

DEFAULT_FX_MAX_CHANGE_PCT = 25
MIN_FX_MAX_CHANGE_PCT = 1
MAX_FX_MAX_CHANGE_PCT = 50

DEFAULT_BANK_MONTHLY_INTEREST_BPS = 100
DEFAULT_WORK_MONTHLY_INTEREST_BPS = 100
MIN_INTEREST_BPS = 0
MAX_INTEREST_BPS = 2_000

DEFAULT_BANK_MAX_SINGLE_LOAN_RP = 100_000_000
DEFAULT_WORK_MAX_SINGLE_LOAN_COIN = 100_000

BPS_DENOMINATOR = 10_000

FX_HISTORY_MAX_ENTRIES = 500
LOAN_HISTORY_MAX_ENTRIES = 500
AUDIT_LOG_MAX_ENTRIES = 500

MIN_REASON_NON_SPACE_CHARS = 3
MAX_REASON_LENGTH = 300
MAX_IDEMPOTENCY_KEY_LENGTH = 128
MAX_ACTOR_LENGTH = 64

REQUIRED_SOVEREIGN_BUNDLE = "Sovereign"
_SOVEREIGN_ROLES = frozenset({"Sovereign", "control_sovereign"})
_ALLOWED_CONTROL_SURFACES = frozenset({None, "control", "/control"})
_SOVEREIGN_IPC_CAPABILITY = "work.economy.policy"

TX_STATUS_PENDING = "PENDING"
TX_STATUS_COMMITTED = "COMMITTED"
TX_STATUS_ABORTED = "ABORTED"
_VALID_TX_STATUSES = frozenset({TX_STATUS_PENDING, TX_STATUS_COMMITTED, TX_STATUS_ABORTED})

RUN_STATUS_PAID = "PAID"
RUN_STATUS_PARTIAL = "PARTIAL"
RUN_STATUS_ZERO_PRINCIPAL = "ZERO_PRINCIPAL"
RUN_STATUS_ZERO_INTEREST = "ZERO_INTEREST"
RUN_STATUS_ALREADY_RUN = "ALREADY_RUN"
RUN_STATUS_BLOCKED_BY_FREEZE = "BLOCKED_BY_FREEZE"

_VALID_TARGETS = ("bank", "work")
_VALID_RUN_TARGET_ARGS = ("all", "bank", "work")

_PERIOD_YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_WHITESPACE_RE = re.compile(r"\s+")

_CONFIG_INT_KEYS = (
    "celeste_fx_rate_rp",
    "fx_max_change_pct_per_update",
    "bank_monthly_interest_bps",
    "work_monthly_interest_bps",
    "bank_max_single_loan_rp",
    "work_max_single_loan_coin",
)

_RUPIAH_BOOK_INT_KEYS = (
    "total_issued_rp",
    "total_principal_repaid_rp",
    "total_interest_burned_rp",
    "outstanding_principal_rp",
    "accrued_interest_due_rp",
    "cb_rp_issuance_contra",
    "cb_rp_burn_sink",
)

_COIN_BOOK_INT_KEYS = (
    "total_issued_coin",
    "total_principal_repaid_coin",
    "total_interest_burned_coin",
    "total_interest_burned_equivalent_rp",
    "outstanding_principal_coin",
    "accrued_interest_due_coin",
    "cb_coin_issuance_contra",
    "cb_coin_burn_sink",
)

_REQUIRED_SCHEMA_KEYS = frozenset({
    "schema_version",
    "system_launch_ym",
    "config",
    "rupiah_book",
    "coin_book",
    "pending_txs",
    "interest_runs",
    "fx_history",
    "loan_history",
    "audit_log",
})


# ═══════════════════════════════════════════════════════════════
# EXCEPTION HIERARCHY
# ═══════════════════════════════════════════════════════════════

class CentralBankError(ValueError):
    """Error dasar modul Bank Sentral."""


class CentralBankValidationError(CentralBankError):
    """Input, batas nominal, kurs, bps, periode, atau idempotensi tidak valid."""


class CentralBankAuthorizationError(CentralBankError):
    """Aktor tidak memiliki otorisasi Admin /control (Sovereign)."""


class CentralBankFreezeError(CentralBankError):
    """Operasi ditolak fail-closed karena Freeze aktif atau IPC tidak tersedia."""


class CentralBankArrearsBlockError(CentralBankError):
    """Pinjaman baru ditolak karena masih terdapat tunggakan bunga."""


class CentralBankInsufficientBalanceError(CentralBankError):
    """Saldo tujuan tidak mencukupi untuk pelunasan."""


class CentralBankPendingTxError(CentralBankError):
    """Terdapat transaksi jurnal 2-fase berstatus PENDING yang belum direkonsiliasi."""


class CentralBankInvariantError(RuntimeError):
    """Invarian pembukuan Bank Sentral (`Δ == 0`) dilanggar."""


class CentralBankStorageError(RuntimeError):
    """File penyimpanan `central_bank.json` atau target lintas file rusak/tidak valid."""


# ═══════════════════════════════════════════════════════════════
# PATH, LOCK HIERARCHY, & UTILITAS WAKTU WIB
# ═══════════════════════════════════════════════════════════════

def _resolve_cb_path(
    data_folder: Optional[os.PathLike | str] = None,
    cb_path: Optional[os.PathLike | str] = None,
) -> str:
    if cb_path is not None:
        return os.path.abspath(str(cb_path))
    if data_folder is not None:
        return os.path.join(os.path.abspath(str(data_folder)), CENTRAL_BANK_FILENAME)
    if CENTRAL_BANK_PATH != _DEFAULT_CENTRAL_BANK_PATH:
        return os.path.abspath(CENTRAL_BANK_PATH)
    return os.path.join(os.path.abspath(DATA_FOLDER), CENTRAL_BANK_FILENAME)


def _resolve_cb_lock_path(
    data_folder: Optional[os.PathLike | str] = None,
    cb_path: Optional[os.PathLike | str] = None,
    lock_path: Optional[os.PathLike | str] = None,
) -> str:
    if lock_path is not None:
        return os.path.abspath(str(lock_path))
    if (
        cb_path is not None
        or data_folder is not None
        or CENTRAL_BANK_PATH != _DEFAULT_CENTRAL_BANK_PATH
    ):
        return f"{_resolve_cb_path(data_folder=data_folder, cb_path=cb_path)}.lock"
    if CENTRAL_BANK_LOCK_PATH != _DEFAULT_CENTRAL_BANK_LOCK_PATH:
        return os.path.abspath(CENTRAL_BANK_LOCK_PATH)
    return f"{_resolve_cb_path()}.lock"


def _resolve_ledger_path(
    data_folder: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
) -> str:
    if ledger_path is not None:
        return os.path.abspath(str(ledger_path))
    if data_folder is not None:
        return os.path.join(os.path.abspath(str(data_folder)), "bank_ledger.json")
    return os.path.abspath(bank_service.BANK_LEDGER_PATH)


def _resolve_bank_lock_path(
    data_folder: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
) -> str:
    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)
    lock_dir = os.path.dirname(resolved_ledger) or "."
    return os.path.join(lock_dir, ".bank.lock")


def _resolve_pool_path(
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> str:
    return work_coin_pool._resolve_pool_path(data_folder=data_folder, pool_path=pool_path)


@contextmanager
def central_bank_lock(
    data_folder: Optional[os.PathLike | str] = None,
    *,
    cb_path: Optional[os.PathLike | str] = None,
    lock_path: Optional[os.PathLike | str] = None,
    timeout: float = 15.0,
):
    """Context manager lock lintas proses untuk `central_bank.json`."""
    resolved = _resolve_cb_lock_path(
        data_folder=data_folder,
        cb_path=cb_path,
        lock_path=lock_path,
    )
    lk = get_process_file_lock(resolved, timeout=timeout)
    with lk:
        yield lk


@contextmanager
def _bank_file_lock(
    data_folder: Optional[os.PathLike | str] = None,
    *,
    ledger_path: Optional[os.PathLike | str] = None,
    timeout: float = 15.0,
):
    """Context manager `.bank.lock` sesuai path `bank_ledger.json` yang digunakan."""
    resolved = _resolve_bank_lock_path(data_folder=data_folder, ledger_path=ledger_path)
    lk = get_process_file_lock(resolved, timeout=timeout)
    with lk:
        yield lk


def _now_wib(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(WIB_TZ)
    if not isinstance(now, datetime):
        raise CentralBankValidationError("Parameter now harus berupa objek datetime.")
    if now.tzinfo is None:
        return now.replace(tzinfo=WIB_TZ)
    return now.astimezone(WIB_TZ)


def _format_wib_iso(dt: datetime) -> str:
    return dt.astimezone(WIB_TZ).isoformat(timespec="seconds")


def _current_ym_wib(now: Optional[datetime] = None) -> str:
    return _now_wib(now).strftime("%Y-%m")


# ═══════════════════════════════════════════════════════════════
# VALIDATOR KETAT (TANPA FLOAT / TANPA BOOL)
# ═══════════════════════════════════════════════════════════════

def _require_strict_int(
    value: Any,
    field_name: str,
    *,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
    allow_zero: bool = True,
) -> int:
    if isinstance(value, bool) or isinstance(value, float) or type(value) is not int:
        raise CentralBankValidationError(
            f"{field_name} harus berupa integer murni (tanpa bool atau float)."
        )
    if not allow_zero and value == 0:
        raise CentralBankValidationError(f"{field_name} tidak boleh bernilai 0.")
    if min_val is not None and value < min_val:
        raise CentralBankValidationError(f"{field_name} minimal {min_val}.")
    if max_val is not None and value > max_val:
        raise CentralBankValidationError(f"{field_name} maksimal {max_val}.")
    return value


def _validate_non_empty_text(
    value: Any,
    field_name: str,
    *,
    max_len: int = MAX_IDEMPOTENCY_KEY_LENGTH,
) -> str:
    if type(value) is not str:
        raise CentralBankValidationError(f"{field_name} harus berupa string.")
    cleaned = value.strip()
    if not cleaned:
        raise CentralBankValidationError(f"{field_name} tidak boleh kosong.")
    if len(cleaned) > max_len:
        raise CentralBankValidationError(f"{field_name} maksimal {max_len} karakter.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise CentralBankValidationError(f"{field_name} tidak boleh mengandung karakter kontrol.")
    return cleaned


def _validate_reason(reason: Any, *, allow_empty: bool = False) -> str:
    if type(reason) is not str:
        raise CentralBankValidationError("reason harus berupa string.")
    cleaned = reason.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise CentralBankValidationError("reason tidak boleh mengandung karakter kontrol.")
    if len(cleaned) > MAX_REASON_LENGTH:
        raise CentralBankValidationError(f"reason maksimal {MAX_REASON_LENGTH} karakter.")
    if not cleaned and allow_empty:
        return ""
    non_space_len = len(_WHITESPACE_RE.sub("", cleaned))
    if non_space_len < MIN_REASON_NON_SPACE_CHARS:
        raise CentralBankValidationError(
            f"reason minimal {MIN_REASON_NON_SPACE_CHARS} karakter non-spasi."
        )
    return cleaned


def _validate_period_ym(value: Any) -> str:
    if type(value) is not str:
        raise CentralBankValidationError("target_period_ym harus berupa string berformat YYYY-MM.")
    cleaned = value.strip()
    if _PERIOD_YM_RE.fullmatch(cleaned) is None:
        raise CentralBankValidationError("target_period_ym harus berformat YYYY-MM yang valid.")
    return cleaned


def _reject_json_constant(token: str) -> None:
    raise CentralBankStorageError(f"Konstanta JSON tidak valid terdeteksi: {token}")


# ═══════════════════════════════════════════════════════════════
# OTORISASI SOVEREIGN & FREEZE GATES (FAIL-CLOSED)
# ═══════════════════════════════════════════════════════════════

def _extract_actor_name(actor: Any, fallback: str = "sovereign") -> str:
    if isinstance(actor, Mapping):
        for key in ("actor", "username"):
            if key in actor:
                return _validate_non_empty_text(actor.get(key), f"actor.{key}", max_len=MAX_ACTOR_LENGTH)
        if "session_id" in actor and actor.get("session_id") is not None:
            return _validate_non_empty_text(
                actor.get("session_id"), "actor.session_id", max_len=MAX_ACTOR_LENGTH
            )
    return fallback


def verify_sovereign_authorization(
    actor: Any,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
) -> str:
    """Verifikasi otorisasi Admin `/control` (`Sovereign`) secara fail-closed."""
    if auth_verifier is not None:
        if not callable(auth_verifier):
            raise CentralBankAuthorizationError("auth_verifier harus berupa callable.")
        try:
            verdict = auth_verifier(actor)
        except CentralBankAuthorizationError:
            raise
        except Exception as exc:
            raise CentralBankAuthorizationError(
                "Verifikasi otorisasi Sovereign gagal."
            ) from exc
        if verdict is True:
            return _extract_actor_name(actor, fallback="control_sovereign")
        if isinstance(verdict, Mapping):
            if verdict.get("authorized") is False:
                raise CentralBankAuthorizationError(
                    "Akses ditolak: hanya Admin /control (Sovereign) yang diizinkan."
                )
            if verdict.get("authorized") is True or verdict.get("bundle") == REQUIRED_SOVEREIGN_BUNDLE:
                raw_name = verdict.get("actor") or verdict.get("username")
                if raw_name is not None:
                    return _validate_non_empty_text(raw_name, "actor", max_len=MAX_ACTOR_LENGTH)
                return _extract_actor_name(actor, fallback="control_sovereign")
        raise CentralBankAuthorizationError(
            "Akses ditolak: hanya Admin /control (Sovereign) yang diizinkan."
        )

    if isinstance(actor, Mapping):
        if actor.get("authenticated") is False or actor.get("logged_in") is False:
            raise CentralBankAuthorizationError("Akses ditolak: sesi belum login.")
        surface = actor.get("surface")
        if surface not in _ALLOWED_CONTROL_SURFACES:
            raise CentralBankAuthorizationError(
                "Akses ditolak: operasi Bank Sentral hanya diizinkan dari /control."
            )
        bundle = actor.get("bundle")
        role = actor.get("role")
        authorized = (
            (bundle == REQUIRED_SOVEREIGN_BUNDLE and (role is None or role in _SOVEREIGN_ROLES))
            or (bundle is None and role in _SOVEREIGN_ROLES)
        )
        if not authorized:
            raise CentralBankAuthorizationError(
                "Akses ditolak: hanya Admin /control (Sovereign) yang diizinkan."
            )
        return _extract_actor_name(actor, fallback="control_sovereign")

    if isinstance(actor, str):
        token = actor.strip()
        if not token:
            raise CentralBankAuthorizationError("Token otorisasi Sovereign wajib diisi.")
        try:
            client = bank_service.get_control_plane_client()
        except Exception as exc:
            raise CentralBankAuthorizationError(
                "Akses ditolak: klien Control Plane tidak tersedia."
            ) from exc
        if client is None:
            raise CentralBankAuthorizationError(
                "Akses ditolak: token mentah tanpa sesi Sovereign Control Plane ditolak."
            )
        checker = getattr(client, "allows", None)
        if not callable(checker):
            raise CentralBankAuthorizationError(
                "Akses ditolak: verifikator sesi Sovereign tidak tersedia."
            )
        try:
            allowed = checker(token, _SOVEREIGN_IPC_CAPABILITY) is True
        except Exception as exc:
            raise CentralBankAuthorizationError(
                "Akses ditolak: gagal memvalidasi sesi Sovereign."
            ) from exc
        if not allowed:
            raise CentralBankAuthorizationError(
                "Akses ditolak: sesi bukan Sovereign Control Plane."
            )
        # Jangan pernah menyimpan atau mencatat token mentah ke audit log.
        return "control_sovereign"

    raise CentralBankAuthorizationError(
        "Akses ditolak: identitas aktor Sovereign tidak valid."
    )


def _is_bank_freeze_open() -> bool:
    try:
        return bank_service.is_bank_gateway_available() is True
    except Exception:
        return False


def _is_work_freeze_open() -> bool:
    try:
        import work_service

        return work_service.is_work_portal_available() is True
    except Exception:
        return False


def _assert_bank_freeze_open() -> None:
    if not _is_bank_freeze_open():
        raise CentralBankFreezeError(
            "Operasi Bank Sentral (/bank) ditolak sementara karena Freeze aktif "
            "atau koneksi IPC tidak tersedia."
        )


def _assert_work_freeze_open() -> None:
    if not _is_work_freeze_open():
        raise CentralBankFreezeError(
            "Operasi Bank Sentral (/work) ditolak sementara karena Freeze aktif "
            "atau koneksi IPC tidak tersedia."
        )


# ═══════════════════════════════════════════════════════════════
# SKEMA, INVARIAN (`Δ == 0`), & PENYIMPANAN
# ═══════════════════════════════════════════════════════════════

def _default_config() -> Dict[str, int]:
    return {
        "celeste_fx_rate_rp": DEFAULT_CELESTE_FX_RATE_RP,
        "fx_max_change_pct_per_update": DEFAULT_FX_MAX_CHANGE_PCT,
        "bank_monthly_interest_bps": DEFAULT_BANK_MONTHLY_INTEREST_BPS,
        "work_monthly_interest_bps": DEFAULT_WORK_MONTHLY_INTEREST_BPS,
        "bank_max_single_loan_rp": DEFAULT_BANK_MAX_SINGLE_LOAN_RP,
        "work_max_single_loan_coin": DEFAULT_WORK_MAX_SINGLE_LOAN_COIN,
    }


def _default_rupiah_book() -> Dict[str, int]:
    return {
        "total_issued_rp": 0,
        "total_principal_repaid_rp": 0,
        "total_interest_burned_rp": 0,
        "outstanding_principal_rp": 0,
        "accrued_interest_due_rp": 0,
        "cb_rp_issuance_contra": 0,
        "cb_rp_burn_sink": 0,
    }


def _default_coin_book() -> Dict[str, int]:
    return {
        "total_issued_coin": 0,
        "total_principal_repaid_coin": 0,
        "total_interest_burned_coin": 0,
        "total_interest_burned_equivalent_rp": 0,
        "outstanding_principal_coin": 0,
        "accrued_interest_due_coin": 0,
        "cb_coin_issuance_contra": 0,
        "cb_coin_burn_sink": 0,
    }


def _default_cb_state(*, now: Optional[datetime] = None) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "system_launch_ym": _current_ym_wib(now),
        "config": _default_config(),
        "rupiah_book": _default_rupiah_book(),
        "coin_book": _default_coin_book(),
        "pending_txs": {},
        "interest_runs": {},
        "fx_history": [],
        "loan_history": [],
        "audit_log": [],
    }


def _assert_strict_int_mapping(mapping: Any, keys: tuple[str, ...], section: str) -> None:
    if not isinstance(mapping, Mapping):
        raise CentralBankInvariantError(f"Bagian '{section}' harus berupa mapping.")
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, bool) or isinstance(val, float) or type(val) is not int:
            raise CentralBankInvariantError(f"Field '{section}.{key}' bukan integer murni.")


def _assert_cb_invariants(state: Mapping[str, Any]) -> None:
    if not isinstance(state, Mapping):
        raise CentralBankInvariantError("State Bank Sentral harus berupa mapping.")

    cfg = state.get("config")
    _assert_strict_int_mapping(cfg, _CONFIG_INT_KEYS, "config")
    if not (MIN_FX_RATE_RP <= cfg["celeste_fx_rate_rp"] <= MAX_FX_RATE_RP):
        raise CentralBankInvariantError("config.celeste_fx_rate_rp di luar rentang valid.")
    if not (MIN_FX_MAX_CHANGE_PCT <= cfg["fx_max_change_pct_per_update"] <= MAX_FX_MAX_CHANGE_PCT):
        raise CentralBankInvariantError("config.fx_max_change_pct_per_update di luar rentang valid.")
    if not (MIN_INTEREST_BPS <= cfg["bank_monthly_interest_bps"] <= MAX_INTEREST_BPS):
        raise CentralBankInvariantError("config.bank_monthly_interest_bps di luar rentang valid.")
    if not (MIN_INTEREST_BPS <= cfg["work_monthly_interest_bps"] <= MAX_INTEREST_BPS):
        raise CentralBankInvariantError("config.work_monthly_interest_bps di luar rentang valid.")
    if cfg["bank_max_single_loan_rp"] < 1:
        raise CentralBankInvariantError("config.bank_max_single_loan_rp harus >= 1.")
    if cfg["work_max_single_loan_coin"] < 1:
        raise CentralBankInvariantError("config.work_max_single_loan_coin harus >= 1.")

    rb = state.get("rupiah_book")
    _assert_strict_int_mapping(rb, _RUPIAH_BOOK_INT_KEYS, "rupiah_book")
    for key in (
        "total_issued_rp",
        "total_principal_repaid_rp",
        "total_interest_burned_rp",
        "outstanding_principal_rp",
        "accrued_interest_due_rp",
        "cb_rp_burn_sink",
    ):
        if rb[key] < 0:
            raise CentralBankInvariantError(f"rupiah_book.{key} tidak boleh negatif.")
    if rb["outstanding_principal_rp"] != rb["total_issued_rp"] - rb["total_principal_repaid_rp"]:
        raise CentralBankInvariantError(
            "rupiah_book.outstanding_principal_rp != total_issued_rp - total_principal_repaid_rp."
        )
    if rb["cb_rp_issuance_contra"] != -rb["total_issued_rp"]:
        raise CentralBankInvariantError(
            "rupiah_book.cb_rp_issuance_contra != -total_issued_rp."
        )
    if rb["cb_rp_burn_sink"] != rb["total_principal_repaid_rp"] + rb["total_interest_burned_rp"]:
        raise CentralBankInvariantError(
            "rupiah_book.cb_rp_burn_sink != total_principal_repaid_rp + total_interest_burned_rp."
        )
    rp_delta = (
        (rb["outstanding_principal_rp"] - rb["total_interest_burned_rp"])
        + rb["cb_rp_issuance_contra"]
        + rb["cb_rp_burn_sink"]
    )
    if rp_delta != 0:
        raise CentralBankInvariantError(f"rupiah_book_delta != 0 ({rp_delta}).")

    cb = state.get("coin_book")
    _assert_strict_int_mapping(cb, _COIN_BOOK_INT_KEYS, "coin_book")
    for key in (
        "total_issued_coin",
        "total_principal_repaid_coin",
        "total_interest_burned_coin",
        "total_interest_burned_equivalent_rp",
        "outstanding_principal_coin",
        "accrued_interest_due_coin",
        "cb_coin_burn_sink",
    ):
        if cb[key] < 0:
            raise CentralBankInvariantError(f"coin_book.{key} tidak boleh negatif.")
    if cb["outstanding_principal_coin"] != cb["total_issued_coin"] - cb["total_principal_repaid_coin"]:
        raise CentralBankInvariantError(
            "coin_book.outstanding_principal_coin != total_issued_coin - total_principal_repaid_coin."
        )
    if cb["cb_coin_issuance_contra"] != -cb["total_issued_coin"]:
        raise CentralBankInvariantError(
            "coin_book.cb_coin_issuance_contra != -total_issued_coin."
        )
    if cb["cb_coin_burn_sink"] != cb["total_principal_repaid_coin"] + cb["total_interest_burned_coin"]:
        raise CentralBankInvariantError(
            "coin_book.cb_coin_burn_sink != total_principal_repaid_coin + total_interest_burned_coin."
        )
    coin_delta = (
        (cb["outstanding_principal_coin"] - cb["total_interest_burned_coin"])
        + cb["cb_coin_issuance_contra"]
        + cb["cb_coin_burn_sink"]
    )
    if coin_delta != 0:
        raise CentralBankInvariantError(f"coin_book_delta != 0 ({coin_delta}).")


def _validate_loaded_state(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise CentralBankStorageError("Root central_bank.json harus berupa objek JSON.")
    missing = _REQUIRED_SCHEMA_KEYS - set(raw.keys())
    if missing:
        raise CentralBankStorageError(
            f"Field wajib central_bank.json hilang: {', '.join(sorted(missing))}."
        )
    ver = raw.get("schema_version")
    if isinstance(ver, bool) or type(ver) is not int or ver != SCHEMA_VERSION:
        raise CentralBankStorageError("schema_version central_bank.json tidak didukung.")
    try:
        _validate_period_ym(raw.get("system_launch_ym"))
    except CentralBankValidationError as exc:
        raise CentralBankStorageError("system_launch_ym central_bank.json tidak valid.") from exc
    if not isinstance(raw.get("pending_txs"), dict):
        raise CentralBankStorageError("pending_txs harus berupa objek JSON.")
    for tx_id, tx_rec in raw["pending_txs"].items():
        if not isinstance(tx_rec, dict) or tx_rec.get("status") not in _VALID_TX_STATUSES:
            raise CentralBankStorageError(f"Entri pending_txs '{tx_id}' tidak valid.")
    if not isinstance(raw.get("interest_runs"), dict):
        raise CentralBankStorageError("interest_runs harus berupa objek JSON.")
    for list_key in ("fx_history", "loan_history", "audit_log"):
        if not isinstance(raw.get(list_key), list):
            raise CentralBankStorageError(f"{list_key} harus berupa array JSON.")
    try:
        _assert_cb_invariants(raw)
    except CentralBankInvariantError as exc:
        raise CentralBankStorageError(str(exc)) from exc
    return raw


def _load_state_unlocked(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh, parse_constant=_reject_json_constant)
    except (FileNotFoundError, CentralBankStorageError):
        raise
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise CentralBankStorageError(
            f"Gagal membaca central_bank.json: {type(exc).__name__}"
        ) from exc
    return _validate_loaded_state(raw)


def _load_or_init_state_locked(
    resolved_cb_path: str,
    *,
    now: Optional[datetime] = None,
    persist_if_new: bool = True,
) -> Dict[str, Any]:
    try:
        state = _load_state_unlocked(resolved_cb_path)
    except FileNotFoundError:
        state = _default_cb_state(now=now)
        if persist_if_new:
            ts_wib = _format_wib_iso(_now_wib(now))
            _append_audit_log(
                state,
                event="CENTRAL_BANK_INITIALIZED",
                actor="system",
                timestamp_wib=ts_wib,
                details={"system_launch_ym": state["system_launch_ym"]},
            )
            _save_state_locked(state, resolved_cb_path)
    return state


def _save_state_locked(state: Dict[str, Any], resolved_cb_path: str) -> None:
    _assert_cb_invariants(state)
    write_json_atomic(resolved_cb_path, state)


def _append_capped(target_list: List[Dict[str, Any]], entry: Dict[str, Any], max_len: int) -> None:
    target_list.append(entry)
    if len(target_list) > max_len:
        del target_list[:-max_len]


def _append_audit_log(
    state: Dict[str, Any],
    *,
    event: str,
    actor: str,
    timestamp_wib: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    entry: Dict[str, Any] = {
        "id": f"CBAUD-{uuid.uuid4().hex[:12].upper()}",
        "event": event,
        "actor": actor,
        "timestamp_wib": timestamp_wib,
        "details": copy.deepcopy(details) if details else {},
    }
    _append_capped(state["audit_log"], entry, AUDIT_LOG_MAX_ENTRIES)


def _read_bank_treasury_snapshot(resolved_ledger_path: str) -> Dict[str, Any]:
    """Baca snapshot ringkas `treasury` dari `bank_ledger.json` tanpa membuat file."""
    if not os.path.exists(resolved_ledger_path):
        return {
            "exists": False,
            "balance_rp": 0,
            "loan_in_rp": 0,
            "interest_rp": 0,
            "repayment_rp": 0,
        }
    try:
        with open(resolved_ledger_path, "r", encoding="utf-8") as fh:
            ledger = json.load(fh, parse_constant=_reject_json_constant)
    except (OSError, ValueError, TypeError, RecursionError, CentralBankStorageError) as exc:
        raise CentralBankStorageError(
            f"Gagal membaca bank_ledger.json: {type(exc).__name__}"
        ) from exc
    if not isinstance(ledger, dict):
        raise CentralBankStorageError("Root bank_ledger.json harus berupa objek JSON.")
    treasury = ledger.get("treasury")
    if not isinstance(treasury, dict):
        raise CentralBankStorageError("Bagian treasury bank_ledger.json tidak valid.")
    balance_rp = _require_strict_int(treasury.get("balance_rp", 0), "treasury.balance_rp", min_val=0)
    totals = treasury.get("totals_by_type")
    if not isinstance(totals, dict):
        totals = {}
    return {
        "exists": True,
        "balance_rp": balance_rp,
        "loan_in_rp": _require_strict_int(
            totals.get(bank_service.CENTRAL_BANK_LOAN_IN_TX_TYPE, 0),
            "treasury.totals_by_type.CENTRAL_BANK_LOAN_IN",
        ),
        "interest_rp": _require_strict_int(
            totals.get(bank_service.CENTRAL_BANK_INTEREST_TX_TYPE, 0),
            "treasury.totals_by_type.CENTRAL_BANK_INTEREST",
        ),
        "repayment_rp": _require_strict_int(
            totals.get(bank_service.CENTRAL_BANK_REPAYMENT_TX_TYPE, 0),
            "treasury.totals_by_type.CENTRAL_BANK_REPAYMENT",
        ),
    }


def _read_pool_cb_snapshot(resolved_pool_path: str) -> Dict[str, Any]:
    """Baca snapshot ringkas CB dari `work_coin_pool.json` tanpa membuat file."""
    if not os.path.exists(resolved_pool_path):
        return {
            "exists": False,
            "balance_coin": 0,
            "cb_issued_in_coin": 0,
            "cb_repaid_out_coin": 0,
            "cb_interest_burned_out_coin": 0,
            "cb_coin_issuance_contra": 0,
            "cb_coin_burn_sink": 0,
            "pool_invariant_delta": 0,
        }
    pool_state = work_coin_pool._load_state_unlocked(resolved_pool_path)
    return {
        "exists": True,
        "balance_coin": pool_state["balance_coin"],
        "cb_issued_in_coin": pool_state["cb_issued_in_coin"],
        "cb_repaid_out_coin": pool_state["cb_repaid_out_coin"],
        "cb_interest_burned_out_coin": pool_state["cb_interest_burned_out_coin"],
        "cb_coin_issuance_contra": pool_state["cb_coin_issuance_contra"],
        "cb_coin_burn_sink": pool_state["cb_coin_burn_sink"],
        "pool_invariant_delta": work_coin_pool.compute_pool_invariant_delta(pool_state),
    }


def compute_central_bank_invariants(
    state: Mapping[str, Any],
    *,
    ledger_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Hitung invarian internal buku Bank Sentral dan kesesuaian lintas file (`Δ == 0`)."""
    rb = state["rupiah_book"]
    cb = state["coin_book"]

    rupiah_book_delta = (
        (rb["outstanding_principal_rp"] - rb["total_interest_burned_rp"])
        + rb["cb_rp_issuance_contra"]
        + rb["cb_rp_burn_sink"]
    )
    rupiah_book_ok = (
        rupiah_book_delta == 0
        and rb["outstanding_principal_rp"] == rb["total_issued_rp"] - rb["total_principal_repaid_rp"]
        and rb["cb_rp_issuance_contra"] == -rb["total_issued_rp"]
        and rb["cb_rp_burn_sink"] == rb["total_principal_repaid_rp"] + rb["total_interest_burned_rp"]
    )

    coin_book_delta = (
        (cb["outstanding_principal_coin"] - cb["total_interest_burned_coin"])
        + cb["cb_coin_issuance_contra"]
        + cb["cb_coin_burn_sink"]
    )
    coin_book_ok = (
        coin_book_delta == 0
        and cb["outstanding_principal_coin"] == cb["total_issued_coin"] - cb["total_principal_repaid_coin"]
        and cb["cb_coin_issuance_contra"] == -cb["total_issued_coin"]
        and cb["cb_coin_burn_sink"] == cb["total_principal_repaid_coin"] + cb["total_interest_burned_coin"]
    )

    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)
    resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    bank_snap = _read_bank_treasury_snapshot(resolved_ledger)
    pool_snap = _read_pool_cb_snapshot(resolved_pool)

    cross_bank_delta_rp = (
        (bank_snap["loan_in_rp"] + bank_snap["repayment_rp"] + bank_snap["interest_rp"])
        + rb["cb_rp_issuance_contra"]
        + rb["cb_rp_burn_sink"]
    )
    cross_bank_ok = (
        cross_bank_delta_rp == 0
        and bank_snap["loan_in_rp"] == rb["total_issued_rp"]
        and bank_snap["repayment_rp"] == -rb["total_principal_repaid_rp"]
        and bank_snap["interest_rp"] == -rb["total_interest_burned_rp"]
    )

    cross_work_delta_coin = (
        (
            pool_snap["cb_issued_in_coin"]
            - pool_snap["cb_repaid_out_coin"]
            - pool_snap["cb_interest_burned_out_coin"]
        )
        + cb["cb_coin_issuance_contra"]
        + cb["cb_coin_burn_sink"]
    )
    cross_work_ok = (
        cross_work_delta_coin == 0
        and pool_snap["cb_issued_in_coin"] == cb["total_issued_coin"]
        and pool_snap["cb_repaid_out_coin"] == cb["total_principal_repaid_coin"]
        and pool_snap["cb_interest_burned_out_coin"] == cb["total_interest_burned_coin"]
        and pool_snap["cb_coin_issuance_contra"] == cb["cb_coin_issuance_contra"]
        and pool_snap["cb_coin_burn_sink"] == cb["cb_coin_burn_sink"]
        and pool_snap["pool_invariant_delta"] == 0
    )

    return {
        "rupiah_book_delta": rupiah_book_delta,
        "rupiah_book_ok": rupiah_book_ok,
        "coin_book_delta": coin_book_delta,
        "coin_book_ok": coin_book_ok,
        "cross_bank_delta_rp": cross_bank_delta_rp,
        "cross_bank_ok": cross_bank_ok,
        "cross_work_delta_coin": cross_work_delta_coin,
        "cross_work_ok": cross_work_ok,
        "work_pool_invariant_delta": pool_snap["pool_invariant_delta"],
        "bank_treasury_balance_rp": bank_snap["balance_rp"],
        "work_pool_balance_coin": pool_snap["balance_coin"],
        "all_ok": rupiah_book_ok and coin_book_ok and cross_bank_ok and cross_work_ok,
    }


# ═══════════════════════════════════════════════════════════════
# HELPER JURNAL DUA-FASE & IDEMPOTENSI
# ═══════════════════════════════════════════════════════════════

def _list_pending_tx_ids(state: Mapping[str, Any], *, target: Optional[str] = None) -> List[str]:
    result: List[str] = []
    for tx_id, tx_rec in state["pending_txs"].items():
        if tx_rec.get("status") != TX_STATUS_PENDING:
            continue
        if target is not None and tx_rec.get("target") != target:
            continue
        result.append(tx_id)
    return result


def _find_tx_by_idempotency_key(state: Mapping[str, Any], idem_key: str) -> Optional[Dict[str, Any]]:
    for tx_rec in state["pending_txs"].values():
        if tx_rec.get("idempotency_key") == idem_key:
            return tx_rec
    return None


def _build_tx_id(prefix: str) -> str:
    return f"CB-{prefix}-{uuid.uuid4().hex[:12].upper()}"


def _check_idempotency_or_pending(
    state: Mapping[str, Any],
    *,
    idem_key: str,
    kind: str,
    target: str,
    amount: int,
) -> Optional[Dict[str, Any]]:
    existing = _find_tx_by_idempotency_key(state, idem_key)
    if existing is not None:
        status = existing.get("status")
        if status == TX_STATUS_PENDING:
            raise CentralBankPendingTxError(
                f"Transaksi '{existing.get('tx_id')}' masih berstatus PENDING; "
                "jalankan reconcile_pending_txs() terlebih dahulu."
            )
        if status == TX_STATUS_ABORTED:
            raise CentralBankValidationError(
                "idempotency_key sudah pernah tercatat dengan status ABORTED; gunakan kunci baru."
            )
        if (
            existing.get("kind") != kind
            or existing.get("target") != target
            or existing.get("amount") != amount
        ):
            raise CentralBankValidationError(
                "idempotency_key sudah digunakan dengan payload berbeda."
            )
        return copy.deepcopy(existing)

    pending_ids = _list_pending_tx_ids(state)
    if pending_ids:
        raise CentralBankPendingTxError(
            f"Terdapat transaksi PENDING ({', '.join(pending_ids)}); "
            "jalankan reconcile_pending_txs() sebelum mutasi baru."
        )
    return None


def _apply_committed_tx_to_books(
    state: Dict[str, Any],
    tx_record: Dict[str, Any],
    *,
    resolved_at_wib: str,
    reconciled_by: Optional[str] = None,
) -> None:
    """Finalisasi satu transaksi jurnal 2-fase ke buku besar & histori (deterministik & tunggal)."""
    tx_id = tx_record["tx_id"]
    kind = tx_record["kind"]
    target = tx_record["target"]
    amount = tx_record["amount"]
    interest_part = tx_record["interest_part"]
    principal_part = tx_record["principal_part"]
    fx_rate_used = tx_record["fx_rate_used"]
    meta = tx_record.get("meta") if isinstance(tx_record.get("meta"), dict) else {}
    actor = str(meta.get("actor") or "sovereign")
    reason = str(meta.get("reason") or "")
    executed_at_wib = str(tx_record.get("created_at_wib") or resolved_at_wib)
    is_reconciled = reconciled_by is not None

    rb = state["rupiah_book"]
    cb = state["coin_book"]

    if kind == "loan" and target == "bank":
        rb["total_issued_rp"] += amount
        rb["outstanding_principal_rp"] = rb["total_issued_rp"] - rb["total_principal_repaid_rp"]
        rb["cb_rp_issuance_contra"] = -rb["total_issued_rp"]
        _append_capped(
            state["loan_history"],
            {
                "tx_id": tx_id,
                "idempotency_key": tx_record["idempotency_key"],
                "kind": "loan",
                "target": "bank",
                "amount_rp": amount,
                "fx_rate_used": None,
                "equivalent_rp": amount,
                "reason": reason,
                "actor": actor,
                "executed_at_wib": executed_at_wib,
                "reconciled": is_reconciled,
            },
            LOAN_HISTORY_MAX_ENTRIES,
        )
        _append_audit_log(
            state,
            event="PENDING_TX_RECONCILED_COMMITTED" if is_reconciled else "BANK_LOAN_INJECTED",
            actor=reconciled_by if is_reconciled else actor,
            timestamp_wib=resolved_at_wib,
            details={
                "tx_id": tx_id,
                "kind": kind,
                "target": target,
                "amount_rp": amount,
                "reason": reason,
            },
        )
    elif kind == "loan" and target == "work":
        equiv_rp = amount * fx_rate_used
        cb["total_issued_coin"] += amount
        cb["outstanding_principal_coin"] = cb["total_issued_coin"] - cb["total_principal_repaid_coin"]
        cb["cb_coin_issuance_contra"] = -cb["total_issued_coin"]
        _append_capped(
            state["loan_history"],
            {
                "tx_id": tx_id,
                "idempotency_key": tx_record["idempotency_key"],
                "kind": "loan",
                "target": "work",
                "amount_coin": amount,
                "fx_rate_used": fx_rate_used,
                "equivalent_rp": equiv_rp,
                "reason": reason,
                "actor": actor,
                "executed_at_wib": executed_at_wib,
                "reconciled": is_reconciled,
            },
            LOAN_HISTORY_MAX_ENTRIES,
        )
        _append_audit_log(
            state,
            event="PENDING_TX_RECONCILED_COMMITTED" if is_reconciled else "WORK_COIN_LOAN_INJECTED",
            actor=reconciled_by if is_reconciled else actor,
            timestamp_wib=resolved_at_wib,
            details={
                "tx_id": tx_id,
                "kind": kind,
                "target": target,
                "amount_coin": amount,
                "fx_rate_used": fx_rate_used,
                "equivalent_rp": equiv_rp,
                "reason": reason,
            },
        )
    elif kind == "repay" and target == "bank":
        rb["accrued_interest_due_rp"] -= interest_part
        rb["total_interest_burned_rp"] += interest_part
        rb["total_principal_repaid_rp"] += principal_part
        rb["outstanding_principal_rp"] = rb["total_issued_rp"] - rb["total_principal_repaid_rp"]
        rb["cb_rp_burn_sink"] = rb["total_principal_repaid_rp"] + rb["total_interest_burned_rp"]
        _append_capped(
            state["loan_history"],
            {
                "tx_id": tx_id,
                "idempotency_key": tx_record["idempotency_key"],
                "kind": "repay",
                "target": "bank",
                "amount_rp": amount,
                "interest_paid_rp": interest_part,
                "principal_repaid_rp": principal_part,
                "fx_rate_used": None,
                "equivalent_rp": amount,
                "reason": reason,
                "actor": actor,
                "executed_at_wib": executed_at_wib,
                "reconciled": is_reconciled,
            },
            LOAN_HISTORY_MAX_ENTRIES,
        )
        _append_audit_log(
            state,
            event="PENDING_TX_RECONCILED_COMMITTED" if is_reconciled else "BANK_OBLIGATION_REPAID",
            actor=reconciled_by if is_reconciled else actor,
            timestamp_wib=resolved_at_wib,
            details={
                "tx_id": tx_id,
                "kind": kind,
                "target": target,
                "amount_rp": amount,
                "interest_paid_rp": interest_part,
                "principal_repaid_rp": principal_part,
                "reason": reason,
            },
        )
    elif kind == "repay" and target == "work":
        interest_equiv_rp = interest_part * fx_rate_used if interest_part > 0 else 0
        cb["accrued_interest_due_coin"] -= interest_part
        cb["total_interest_burned_coin"] += interest_part
        if interest_part > 0:
            cb["total_interest_burned_equivalent_rp"] += interest_equiv_rp
        cb["total_principal_repaid_coin"] += principal_part
        cb["outstanding_principal_coin"] = cb["total_issued_coin"] - cb["total_principal_repaid_coin"]
        cb["cb_coin_burn_sink"] = cb["total_principal_repaid_coin"] + cb["total_interest_burned_coin"]
        _append_capped(
            state["loan_history"],
            {
                "tx_id": tx_id,
                "idempotency_key": tx_record["idempotency_key"],
                "kind": "repay",
                "target": "work",
                "amount_coin": amount,
                "interest_paid_coin": interest_part,
                "principal_repaid_coin": principal_part,
                "fx_rate_used": fx_rate_used if interest_part > 0 else fx_rate_used,
                "interest_equivalent_rp": interest_equiv_rp,
                "equivalent_rp": amount * fx_rate_used,
                "reason": reason,
                "actor": actor,
                "executed_at_wib": executed_at_wib,
                "reconciled": is_reconciled,
            },
            LOAN_HISTORY_MAX_ENTRIES,
        )
        _append_audit_log(
            state,
            event="PENDING_TX_RECONCILED_COMMITTED" if is_reconciled else "WORK_OBLIGATION_REPAID",
            actor=reconciled_by if is_reconciled else actor,
            timestamp_wib=resolved_at_wib,
            details={
                "tx_id": tx_id,
                "kind": kind,
                "target": target,
                "amount_coin": amount,
                "interest_paid_coin": interest_part,
                "principal_repaid_coin": principal_part,
                "fx_rate_used": fx_rate_used,
                "interest_equivalent_rp": interest_equiv_rp,
                "reason": reason,
            },
        )
    elif kind == "monthly_interest":
        run_key = str(meta["run_key"])
        paid_now = int(meta["paid_now"])
        added_to_arrears = int(meta["added_to_arrears"])
        principal_snapshot = int(meta["principal_snapshot"])
        rate_bps_used = int(meta["rate_bps_used"])
        interest_charged = int(meta["interest_charged"])
        run_status = str(meta["run_status"])
        equivalent_rp = meta.get("equivalent_rp")

        if target == "bank":
            rb["total_interest_burned_rp"] += paid_now
            rb["cb_rp_burn_sink"] = rb["total_principal_repaid_rp"] + rb["total_interest_burned_rp"]
            rb["accrued_interest_due_rp"] += added_to_arrears
        elif target == "work":
            cb["total_interest_burned_coin"] += paid_now
            cb["total_interest_burned_equivalent_rp"] += paid_now * fx_rate_used
            cb["cb_coin_burn_sink"] = cb["total_principal_repaid_coin"] + cb["total_interest_burned_coin"]
            cb["accrued_interest_due_coin"] += added_to_arrears
        else:
            raise CentralBankStorageError(f"Target monthly_interest tidak dikenal: {target}")

        state["interest_runs"][run_key] = {
            "status": run_status,
            "principal_snapshot": principal_snapshot,
            "rate_bps_used": rate_bps_used,
            "interest_charged": interest_charged,
            "paid_now": paid_now,
            "added_to_arrears": added_to_arrears,
            "fx_rate_used": fx_rate_used if target == "work" else None,
            "equivalent_rp": equivalent_rp,
            "executed_at_wib": executed_at_wib,
            "actor": actor,
            "tx_id": tx_id,
        }
        _append_audit_log(
            state,
            event="PENDING_TX_RECONCILED_COMMITTED" if is_reconciled else "MONTHLY_INTEREST_RUN",
            actor=reconciled_by if is_reconciled else actor,
            timestamp_wib=resolved_at_wib,
            details={
                "tx_id": tx_id,
                "run_key": run_key,
                "target": target,
                "status": run_status,
                "interest_charged": interest_charged,
                "paid_now": paid_now,
                "added_to_arrears": added_to_arrears,
                "fx_rate_used": fx_rate_used if target == "work" else None,
                "equivalent_rp": equivalent_rp,
            },
        )
    else:
        raise CentralBankStorageError(f"Jenis transaksi jurnal tidak dikenal: {kind}/{target}")

    tx_record["status"] = TX_STATUS_COMMITTED
    tx_record["resolved_at_wib"] = resolved_at_wib


# ═══════════════════════════════════════════════════════════════
# API PUBLIK — READ-ONLY
# ═══════════════════════════════════════════════════════════════

def get_celeste_fx_rate_rp(
    *,
    cb_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> int:
    """Ambil kurs tunggal Celeste Coin (Rp/Coin) secara baca-saja tanpa membuat file/lock."""
    resolved = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    if not os.path.exists(resolved):
        return DEFAULT_CELESTE_FX_RATE_RP
    with central_bank_lock(data_folder=data_folder, cb_path=cb_path):
        state = _load_state_unlocked(resolved)
    return state["config"]["celeste_fx_rate_rp"]


def get_central_bank_status(
    *,
    cb_path: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Status lengkap Bank Sentral baca-saja (tidak membuat file atau lock bila belum ada)."""
    resolved = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    initialized = os.path.exists(resolved)
    if initialized:
        with central_bank_lock(data_folder=data_folder, cb_path=cb_path):
            state = _load_state_unlocked(resolved)
    else:
        state = _default_cb_state(now=now)

    fx_rate = state["config"]["celeste_fx_rate_rp"]
    rb = copy.deepcopy(state["rupiah_book"])
    cb = copy.deepcopy(state["coin_book"])
    pending_ids = _list_pending_tx_ids(state)
    invariants = compute_central_bank_invariants(
        state,
        ledger_path=ledger_path,
        pool_path=pool_path,
        data_folder=data_folder,
    )

    outstanding_coin_rp = cb["outstanding_principal_coin"] * fx_rate
    accrued_coin_rp = cb["accrued_interest_due_coin"] * fx_rate
    equivalent_rp = {
        "fx_rate_rp": fx_rate,
        "total_issued_coin_rp": cb["total_issued_coin"] * fx_rate,
        "outstanding_principal_coin_rp": outstanding_coin_rp,
        "accrued_interest_due_coin_rp": accrued_coin_rp,
        "total_obligation_coin_rp": outstanding_coin_rp + accrued_coin_rp,
        "total_combined_principal_rp": rb["outstanding_principal_rp"] + outstanding_coin_rp,
        "total_combined_obligation_rp": (
            rb["outstanding_principal_rp"]
            + rb["accrued_interest_due_rp"]
            + outstanding_coin_rp
            + accrued_coin_rp
        ),
    }

    return {
        "schema_version": state["schema_version"],
        "initialized": initialized,
        "system_launch_ym": state["system_launch_ym"],
        "config": copy.deepcopy(state["config"]),
        "celeste_fx_rate_rp": fx_rate,
        "rupiah_book": rb,
        "coin_book": cb,
        "equivalent_rp": equivalent_rp,
        "historical_interest_burned_equivalent_rp": cb["total_interest_burned_equivalent_rp"],
        "pending_count": len(pending_ids),
        "pending_tx_ids": pending_ids,
        "interest_runs": copy.deepcopy(state["interest_runs"]),
        "interest_runs_count": len(state["interest_runs"]),
        "fx_history_count": len(state["fx_history"]),
        "loan_history_count": len(state["loan_history"]),
        "audit_log_count": len(state["audit_log"]),
        "invariants": invariants,
        "invariant_ok": invariants["all_ok"],
    }


# ═══════════════════════════════════════════════════════════════
# API PUBLIK — KURS & SUKU BUNGA
# ═══════════════════════════════════════════════════════════════

def update_celeste_fx_rate(
    actor: Any,
    new_rate_rp: int,
    reason: str,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Perbarui kurs tunggal Celeste Coin (Rp/Coin) tanpa mengubah snapshot historis."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    new_rate = _require_strict_int(
        new_rate_rp, "new_rate_rp", min_val=MIN_FX_RATE_RP, max_val=MAX_FX_RATE_RP
    )
    clean_reason = _validate_reason(reason)
    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)

    with central_bank_lock(data_folder=data_folder, cb_path=cb_path):
        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        cfg = state["config"]
        old_rate = cfg["celeste_fx_rate_rp"]
        max_pct = cfg["fx_max_change_pct_per_update"]

        if abs(new_rate - old_rate) * 100 > old_rate * max_pct:
            raise CentralBankValidationError(
                f"Perubahan kurs melebihi batas ±{max_pct}% per pembaruan "
                f"(dari {old_rate} ke {new_rate})."
            )

        ts_wib = _format_wib_iso(_now_wib(now))
        cfg["celeste_fx_rate_rp"] = new_rate
        record = {
            "id": f"CBFX-{uuid.uuid4().hex[:12].upper()}",
            "old_rate_rp": old_rate,
            "new_rate_rp": new_rate,
            "max_change_pct": max_pct,
            "reason": clean_reason,
            "actor": actor_name,
            "executed_at_wib": ts_wib,
        }
        _append_capped(state["fx_history"], record, FX_HISTORY_MAX_ENTRIES)
        _append_audit_log(
            state,
            event="CELESTE_FX_RATE_UPDATED",
            actor=actor_name,
            timestamp_wib=ts_wib,
            details=copy.deepcopy(record),
        )
        _save_state_locked(state, resolved_cb)

    return copy.deepcopy(record)


def update_interest_rates(
    actor: Any,
    bank_bps: Optional[int] = None,
    work_bps: Optional[int] = None,
    reason: str = "",
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Perbarui suku bunga bulanan (basis points `0..2000`) untuk `/bank` dan/atau `/work`."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    if bank_bps is None and work_bps is None:
        raise CentralBankValidationError(
            "Minimal salah satu dari bank_bps atau work_bps harus diisi."
        )
    new_bank_bps = (
        _require_strict_int(bank_bps, "bank_bps", min_val=MIN_INTEREST_BPS, max_val=MAX_INTEREST_BPS)
        if bank_bps is not None
        else None
    )
    new_work_bps = (
        _require_strict_int(work_bps, "work_bps", min_val=MIN_INTEREST_BPS, max_val=MAX_INTEREST_BPS)
        if work_bps is not None
        else None
    )
    clean_reason = _validate_reason(reason, allow_empty=True)
    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)

    with central_bank_lock(data_folder=data_folder, cb_path=cb_path):
        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        cfg = state["config"]
        old_bank_bps = cfg["bank_monthly_interest_bps"]
        old_work_bps = cfg["work_monthly_interest_bps"]
        if new_bank_bps is not None:
            cfg["bank_monthly_interest_bps"] = new_bank_bps
        if new_work_bps is not None:
            cfg["work_monthly_interest_bps"] = new_work_bps

        ts_wib = _format_wib_iso(_now_wib(now))
        details = {
            "old_bank_monthly_interest_bps": old_bank_bps,
            "new_bank_monthly_interest_bps": cfg["bank_monthly_interest_bps"],
            "old_work_monthly_interest_bps": old_work_bps,
            "new_work_monthly_interest_bps": cfg["work_monthly_interest_bps"],
            "reason": clean_reason,
        }
        _append_audit_log(
            state,
            event="INTEREST_RATES_UPDATED",
            actor=actor_name,
            timestamp_wib=ts_wib,
            details=details,
        )
        _save_state_locked(state, resolved_cb)

    return {
        "bank_monthly_interest_bps": cfg["bank_monthly_interest_bps"],
        "work_monthly_interest_bps": cfg["work_monthly_interest_bps"],
        "old_bank_monthly_interest_bps": old_bank_bps,
        "old_work_monthly_interest_bps": old_work_bps,
        "reason": clean_reason,
        "actor": actor_name,
        "executed_at_wib": ts_wib,
    }


# ═══════════════════════════════════════════════════════════════
# API PUBLIK — PINJAMAN & PELUNASAN (JURNAL 2-FASE)
# ═══════════════════════════════════════════════════════════════

def inject_bank_loan_rp(
    actor: Any,
    amount_rp: int,
    reason: str,
    idempotency_key: str,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Salurkan pinjaman Rupiah dari Bank Sentral ke `ledger['treasury']` (jurnal 2-fase)."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    _assert_bank_freeze_open()
    amount = _require_strict_int(amount_rp, "amount_rp", min_val=1)
    clean_reason = _validate_reason(reason)
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)

    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        stack.enter_context(_bank_file_lock(data_folder=data_folder, ledger_path=ledger_path))

        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        replay = _check_idempotency_or_pending(
            state, idem_key=idem_key, kind="loan", target="bank", amount=amount
        )
        if replay is not None:
            return {
                "tx_id": replay["tx_id"],
                "idempotency_key": idem_key,
                "target": "bank",
                "kind": "loan",
                "amount_rp": replay["amount"],
                "status": replay["status"],
                "idempotent_replay": True,
                "executed_at_wib": replay["created_at_wib"],
            }

        if state["rupiah_book"]["accrued_interest_due_rp"] > 0:
            raise CentralBankArrearsBlockError(
                "Pinjaman baru /bank ditolak: masih terdapat tunggakan bunga Rupiah."
            )
        max_loan = state["config"]["bank_max_single_loan_rp"]
        if amount > max_loan:
            raise CentralBankValidationError(
                f"amount_rp melebihi batas bank_max_single_loan_rp ({max_loan})."
            )

        # Fase 1: tulis jurnal PENDING
        ts_wib = _format_wib_iso(_now_wib(now))
        tx_id = _build_tx_id("BL")
        tx_record: Dict[str, Any] = {
            "tx_id": tx_id,
            "idempotency_key": idem_key,
            "kind": "loan",
            "target": "bank",
            "amount": amount,
            "interest_part": 0,
            "principal_part": amount,
            "fx_rate_used": None,
            "status": TX_STATUS_PENDING,
            "created_at_wib": ts_wib,
            "resolved_at_wib": None,
            "meta": {"actor": actor_name, "reason": clean_reason},
        }
        state["pending_txs"][tx_id] = tx_record
        _save_state_locked(state, resolved_cb)

        # Fase 2: mutasi target (bank_ledger.json) dengan .bank.lock sudah dipegang
        target_receipt = bank_service.apply_cb_treasury_loan(
            tx_id=tx_id,
            idempotency_key=idem_key,
            amount_rp=amount,
            reason=clean_reason,
            actor=actor_name,
            executed_at_wib=ts_wib,
            ledger_path=resolved_ledger,
            lock_held=True,
        )

        # Fase 3: update buku besar & tandai COMMITTED
        _apply_committed_tx_to_books(state, tx_record, resolved_at_wib=ts_wib)
        _save_state_locked(state, resolved_cb)

    return {
        "tx_id": tx_id,
        "idempotency_key": idem_key,
        "target": "bank",
        "kind": "loan",
        "amount_rp": amount,
        "status": TX_STATUS_COMMITTED,
        "idempotent_replay": False,
        "executed_at_wib": ts_wib,
        "target_receipt": target_receipt,
    }


def inject_work_coin_loan(
    actor: Any,
    amount_coin: int,
    reason: str,
    idempotency_key: str,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Salurkan pinjaman Celeste Coin dari Bank Sentral ke `work_coin_pool` (jurnal 2-fase)."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    _assert_work_freeze_open()
    amount = _require_strict_int(amount_coin, "amount_coin", min_val=1)
    clean_reason = _validate_reason(reason)
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)

    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        stack.enter_context(work_coin_pool.work_coin_pool_lock(pool_path=resolved_pool))

        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        replay = _check_idempotency_or_pending(
            state, idem_key=idem_key, kind="loan", target="work", amount=amount
        )
        if replay is not None:
            return {
                "tx_id": replay["tx_id"],
                "idempotency_key": idem_key,
                "target": "work",
                "kind": "loan",
                "amount_coin": replay["amount"],
                "fx_rate_used": replay["fx_rate_used"],
                "equivalent_rp": replay["amount"] * replay["fx_rate_used"],
                "status": replay["status"],
                "idempotent_replay": True,
                "executed_at_wib": replay["created_at_wib"],
            }

        if state["coin_book"]["accrued_interest_due_coin"] > 0:
            raise CentralBankArrearsBlockError(
                "Pinjaman baru /work ditolak: masih terdapat tunggakan bunga Coin."
            )
        max_loan = state["config"]["work_max_single_loan_coin"]
        if amount > max_loan:
            raise CentralBankValidationError(
                f"amount_coin melebihi batas work_max_single_loan_coin ({max_loan})."
            )

        # Fase 1: tulis jurnal PENDING dengan snapshot fx_rate_used
        fx_rate_used = state["config"]["celeste_fx_rate_rp"]
        ts_wib = _format_wib_iso(_now_wib(now))
        tx_id = _build_tx_id("WL")
        tx_record: Dict[str, Any] = {
            "tx_id": tx_id,
            "idempotency_key": idem_key,
            "kind": "loan",
            "target": "work",
            "amount": amount,
            "interest_part": 0,
            "principal_part": amount,
            "fx_rate_used": fx_rate_used,
            "status": TX_STATUS_PENDING,
            "created_at_wib": ts_wib,
            "resolved_at_wib": None,
            "meta": {"actor": actor_name, "reason": clean_reason},
        }
        state["pending_txs"][tx_id] = tx_record
        _save_state_locked(state, resolved_cb)

        # Fase 2: mutasi target (work_coin_pool.json)
        target_receipt = work_coin_pool.apply_cb_coin_loan(
            tx_id=tx_id,
            idempotency_key=idem_key,
            amount_coin=amount,
            fx_rate_used=fx_rate_used,
            reason=clean_reason,
            actor=actor_name,
            executed_at_wib=ts_wib,
            pool_path=resolved_pool,
            profiles_snapshot=profiles_snapshot,
        )

        # Fase 3: update buku besar & tandai COMMITTED
        _apply_committed_tx_to_books(state, tx_record, resolved_at_wib=ts_wib)
        _save_state_locked(state, resolved_cb)

    return {
        "tx_id": tx_id,
        "idempotency_key": idem_key,
        "target": "work",
        "kind": "loan",
        "amount_coin": amount,
        "fx_rate_used": fx_rate_used,
        "equivalent_rp": amount * fx_rate_used,
        "status": TX_STATUS_COMMITTED,
        "idempotent_replay": False,
        "executed_at_wib": ts_wib,
        "target_receipt": target_receipt,
    }


def repay_bank_obligation_rp(
    actor: Any,
    amount_rp: int,
    reason: str,
    idempotency_key: str,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Lunasi kewajiban `/bank` (prioritas tunggakan bunga -> pokok) via jurnal 2-fase."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    _assert_bank_freeze_open()
    amount = _require_strict_int(amount_rp, "amount_rp", min_val=1)
    clean_reason = _validate_reason(reason)
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)

    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        stack.enter_context(_bank_file_lock(data_folder=data_folder, ledger_path=ledger_path))

        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        replay = _check_idempotency_or_pending(
            state, idem_key=idem_key, kind="repay", target="bank", amount=amount
        )
        if replay is not None:
            return {
                "tx_id": replay["tx_id"],
                "idempotency_key": idem_key,
                "target": "bank",
                "kind": "repay",
                "amount_rp": replay["amount"],
                "interest_paid_rp": replay["interest_part"],
                "principal_repaid_rp": replay["principal_part"],
                "status": replay["status"],
                "idempotent_replay": True,
                "executed_at_wib": replay["created_at_wib"],
            }

        rb = state["rupiah_book"]
        total_due = rb["accrued_interest_due_rp"] + rb["outstanding_principal_rp"]
        if total_due <= 0:
            raise CentralBankValidationError("Tidak ada kewajiban Rupiah yang harus dilunasi.")
        if amount > total_due:
            raise CentralBankValidationError(
                f"Kelebihan bayar: nominal {amount} melebihi total kewajiban {total_due}."
            )

        bank_snap = _read_bank_treasury_snapshot(resolved_ledger)
        if bank_snap["balance_rp"] < amount:
            raise CentralBankInsufficientBalanceError(
                f"Saldo treasury tidak mencukupi ({bank_snap['balance_rp']} < {amount})."
            )

        interest_part = min(amount, rb["accrued_interest_due_rp"])
        principal_part = amount - interest_part

        # Fase 1: tulis jurnal PENDING
        ts_wib = _format_wib_iso(_now_wib(now))
        tx_id = _build_tx_id("BR")
        tx_record: Dict[str, Any] = {
            "tx_id": tx_id,
            "idempotency_key": idem_key,
            "kind": "repay",
            "target": "bank",
            "amount": amount,
            "interest_part": interest_part,
            "principal_part": principal_part,
            "fx_rate_used": None,
            "status": TX_STATUS_PENDING,
            "created_at_wib": ts_wib,
            "resolved_at_wib": None,
            "meta": {"actor": actor_name, "reason": clean_reason},
        }
        state["pending_txs"][tx_id] = tx_record
        _save_state_locked(state, resolved_cb)

        # Fase 2: mutasi target (pecah otomatis 2 entri bila campuran bunga + pokok)
        target_receipt = bank_service.apply_cb_treasury_debit(
            tx_id=tx_id,
            idempotency_key=idem_key,
            interest_paid_rp=interest_part,
            principal_repaid_rp=principal_part,
            reason=clean_reason,
            actor=actor_name,
            executed_at_wib=ts_wib,
            ledger_path=resolved_ledger,
            lock_held=True,
        )

        # Fase 3: update buku besar & tandai COMMITTED
        _apply_committed_tx_to_books(state, tx_record, resolved_at_wib=ts_wib)
        _save_state_locked(state, resolved_cb)

    return {
        "tx_id": tx_id,
        "idempotency_key": idem_key,
        "target": "bank",
        "kind": "repay",
        "amount_rp": amount,
        "interest_paid_rp": interest_part,
        "principal_repaid_rp": principal_part,
        "status": TX_STATUS_COMMITTED,
        "idempotent_replay": False,
        "executed_at_wib": ts_wib,
        "target_receipt": target_receipt,
    }


def repay_work_coin_obligation(
    actor: Any,
    amount_coin: int,
    reason: str,
    idempotency_key: str,
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Lunasi kewajiban Coin `/work` (prioritas tunggakan bunga -> pokok) via jurnal 2-fase."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    _assert_work_freeze_open()
    amount = _require_strict_int(amount_coin, "amount_coin", min_val=1)
    clean_reason = _validate_reason(reason)
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)

    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        stack.enter_context(work_coin_pool.work_coin_pool_lock(pool_path=resolved_pool))

        state = _load_or_init_state_locked(resolved_cb, now=now, persist_if_new=True)
        replay = _check_idempotency_or_pending(
            state, idem_key=idem_key, kind="repay", target="work", amount=amount
        )
        if replay is not None:
            return {
                "tx_id": replay["tx_id"],
                "idempotency_key": idem_key,
                "target": "work",
                "kind": "repay",
                "amount_coin": replay["amount"],
                "interest_paid_coin": replay["interest_part"],
                "principal_repaid_coin": replay["principal_part"],
                "fx_rate_used": replay["fx_rate_used"],
                "interest_equivalent_rp": replay["interest_part"] * replay["fx_rate_used"],
                "status": replay["status"],
                "idempotent_replay": True,
                "executed_at_wib": replay["created_at_wib"],
            }

        cb = state["coin_book"]
        total_due = cb["accrued_interest_due_coin"] + cb["outstanding_principal_coin"]
        if total_due <= 0:
            raise CentralBankValidationError("Tidak ada kewajiban Coin yang harus dilunasi.")
        if amount > total_due:
            raise CentralBankValidationError(
                f"Kelebihan bayar: nominal {amount} melebihi total kewajiban {total_due}."
            )

        pool_snap = _read_pool_cb_snapshot(resolved_pool)
        if pool_snap["balance_coin"] < amount:
            raise CentralBankInsufficientBalanceError(
                f"Saldo work_coin_pool tidak mencukupi ({pool_snap['balance_coin']} < {amount})."
            )

        interest_part = min(amount, cb["accrued_interest_due_coin"])
        principal_part = amount - interest_part
        fx_rate_used = state["config"]["celeste_fx_rate_rp"]

        # Fase 1: tulis jurnal PENDING dengan snapshot fx_rate_used saat pelunasan
        ts_wib = _format_wib_iso(_now_wib(now))
        tx_id = _build_tx_id("WR")
        tx_record: Dict[str, Any] = {
            "tx_id": tx_id,
            "idempotency_key": idem_key,
            "kind": "repay",
            "target": "work",
            "amount": amount,
            "interest_part": interest_part,
            "principal_part": principal_part,
            "fx_rate_used": fx_rate_used,
            "status": TX_STATUS_PENDING,
            "created_at_wib": ts_wib,
            "resolved_at_wib": None,
            "meta": {"actor": actor_name, "reason": clean_reason},
        }
        state["pending_txs"][tx_id] = tx_record
        _save_state_locked(state, resolved_cb)

        # Fase 2: mutasi target (work_coin_pool.json)
        target_receipt = work_coin_pool.apply_cb_coin_debit(
            tx_id=tx_id,
            idempotency_key=idem_key,
            interest_paid_coin=interest_part,
            principal_repaid_coin=principal_part,
            fx_rate_used=fx_rate_used,
            reason=clean_reason,
            actor=actor_name,
            executed_at_wib=ts_wib,
            pool_path=resolved_pool,
            profiles_snapshot=profiles_snapshot,
        )

        # Fase 3: update buku besar & tandai COMMITTED
        _apply_committed_tx_to_books(state, tx_record, resolved_at_wib=ts_wib)
        _save_state_locked(state, resolved_cb)

    return {
        "tx_id": tx_id,
        "idempotency_key": idem_key,
        "target": "work",
        "kind": "repay",
        "amount_coin": amount,
        "interest_paid_coin": interest_part,
        "principal_repaid_coin": principal_part,
        "fx_rate_used": fx_rate_used,
        "interest_equivalent_rp": interest_part * fx_rate_used if interest_part > 0 else 0,
        "status": TX_STATUS_COMMITTED,
        "idempotent_replay": False,
        "executed_at_wib": ts_wib,
        "target_receipt": target_receipt,
    }


# ═══════════════════════════════════════════════════════════════
# API PUBLIK — BUNGA BULANAN WIB
# ═══════════════════════════════════════════════════════════════

def run_monthly_interest(
    actor: Any,
    target_period_ym: str,
    *,
    now: Optional[datetime] = None,
    target: str = "all",
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
) -> Dict[str, Any]:
    """Jalankan pembebanan bunga bulanan WIB (`YYYY-MM`) untuk `/bank` dan/atau `/work`."""
    actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)
    period_ym = _validate_period_ym(target_period_ym)
    if target not in _VALID_RUN_TARGET_ARGS:
        raise CentralBankValidationError("target harus berupa 'all', 'bank', atau 'work'.")

    now_dt = _now_wib(now)
    current_ym = now_dt.strftime("%Y-%m")
    if period_ym > current_ym:
        raise CentralBankValidationError(
            f"Periode masa depan ditolak: {period_ym} > {current_ym} (WIB)."
        )

    targets = list(_VALID_TARGETS) if target == "all" else [target]
    bank_requested = "bank" in targets
    work_requested = "work" in targets

    bank_open = _is_bank_freeze_open() if bank_requested else False
    work_open = _is_work_freeze_open() if work_requested else False

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)
    resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)

    results: Dict[str, Dict[str, Any]] = {}

    # Urutan lock baku ketat: central_bank.json.lock -> .bank.lock -> work_coin_pool.json.lock
    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        if bank_requested and bank_open:
            stack.enter_context(_bank_file_lock(data_folder=data_folder, ledger_path=ledger_path))
        if work_requested and work_open:
            stack.enter_context(work_coin_pool.work_coin_pool_lock(pool_path=resolved_pool))

        state = _load_or_init_state_locked(resolved_cb, now=now_dt, persist_if_new=True)
        launch_ym = state["system_launch_ym"]
        if period_ym < launch_ym:
            raise CentralBankValidationError(
                f"Periode {period_ym} lebih awal dari system_launch_ym ({launch_ym})."
            )

        pending_ids = _list_pending_tx_ids(state)
        if pending_ids:
            raise CentralBankPendingTxError(
                f"Terdapat transaksi PENDING ({', '.join(pending_ids)}); "
                "jalankan reconcile_pending_txs() sebelum menjalankan bunga bulanan."
            )

        ts_wib = _format_wib_iso(now_dt)

        for tgt in targets:
            run_key = f"{tgt}:{period_ym}"
            if run_key in state["interest_runs"]:
                existing_run = copy.deepcopy(state["interest_runs"][run_key])
                results[tgt] = {
                    "status": RUN_STATUS_ALREADY_RUN,
                    "run_key": run_key,
                    "existing_run": existing_run,
                }
                continue

            if tgt == "bank" and not bank_open:
                results[tgt] = {
                    "status": RUN_STATUS_BLOCKED_BY_FREEZE,
                    "run_key": run_key,
                }
                continue
            if tgt == "work" and not work_open:
                results[tgt] = {
                    "status": RUN_STATUS_BLOCKED_BY_FREEZE,
                    "run_key": run_key,
                }
                continue

            if tgt == "bank":
                principal = state["rupiah_book"]["outstanding_principal_rp"]
                rate_bps = state["config"]["bank_monthly_interest_bps"]
                fx_rate_used = None
                available = _read_bank_treasury_snapshot(resolved_ledger)["balance_rp"]
            else:
                principal = state["coin_book"]["outstanding_principal_coin"]
                rate_bps = state["config"]["work_monthly_interest_bps"]
                fx_rate_used = state["config"]["celeste_fx_rate_rp"]
                available = _read_pool_cb_snapshot(resolved_pool)["balance_coin"]

            interest_due = (principal * rate_bps) // BPS_DENOMINATOR

            if principal == 0:
                run_status = RUN_STATUS_ZERO_PRINCIPAL
                paid_now = 0
                added_to_arrears = 0
            elif interest_due == 0:
                run_status = RUN_STATUS_ZERO_INTEREST
                paid_now = 0
                added_to_arrears = 0
            else:
                paid_now = min(available, interest_due)
                added_to_arrears = interest_due - paid_now
                run_status = RUN_STATUS_PAID if added_to_arrears == 0 else RUN_STATUS_PARTIAL

            equivalent_rp = (
                interest_due * fx_rate_used if tgt == "work" and fx_rate_used is not None else None
            )

            if paid_now > 0:
                tx_id = _build_tx_id("BI" if tgt == "bank" else "WI")
                idem_key = f"cb:interest:{tgt}:{period_ym}"
                reason_text = f"Bunga bulanan {period_ym} ({tgt})"
                tx_record: Dict[str, Any] = {
                    "tx_id": tx_id,
                    "idempotency_key": idem_key,
                    "kind": "monthly_interest",
                    "target": tgt,
                    "amount": paid_now,
                    "interest_part": paid_now,
                    "principal_part": 0,
                    "fx_rate_used": fx_rate_used,
                    "status": TX_STATUS_PENDING,
                    "created_at_wib": ts_wib,
                    "resolved_at_wib": None,
                    "meta": {
                        "actor": actor_name,
                        "reason": reason_text,
                        "run_key": run_key,
                        "period_ym": period_ym,
                        "principal_snapshot": principal,
                        "rate_bps_used": rate_bps,
                        "interest_charged": interest_due,
                        "paid_now": paid_now,
                        "added_to_arrears": added_to_arrears,
                        "run_status": run_status,
                        "equivalent_rp": equivalent_rp,
                    },
                }
                # Fase 1: tulis jurnal PENDING
                state["pending_txs"][tx_id] = tx_record
                _save_state_locked(state, resolved_cb)

                # Fase 2: mutasi target
                if tgt == "bank":
                    bank_service.apply_cb_treasury_debit(
                        tx_id=tx_id,
                        idempotency_key=idem_key,
                        interest_paid_rp=paid_now,
                        principal_repaid_rp=0,
                        reason=reason_text,
                        actor=actor_name,
                        executed_at_wib=ts_wib,
                        ledger_path=resolved_ledger,
                        lock_held=True,
                    )
                else:
                    work_coin_pool.apply_cb_coin_debit(
                        tx_id=tx_id,
                        idempotency_key=idem_key,
                        interest_paid_coin=paid_now,
                        principal_repaid_coin=0,
                        fx_rate_used=fx_rate_used,
                        reason=reason_text,
                        actor=actor_name,
                        executed_at_wib=ts_wib,
                        pool_path=resolved_pool,
                        profiles_snapshot=profiles_snapshot,
                    )

                # Fase 3: update buku besar, interest_runs, & tandai COMMITTED
                _apply_committed_tx_to_books(state, tx_record, resolved_at_wib=ts_wib)
                _save_state_locked(state, resolved_cb)
                results[tgt] = {
                    "run_key": run_key,
                    **copy.deepcopy(state["interest_runs"][run_key]),
                }
            else:
                if added_to_arrears > 0:
                    if tgt == "bank":
                        state["rupiah_book"]["accrued_interest_due_rp"] += added_to_arrears
                    else:
                        state["coin_book"]["accrued_interest_due_coin"] += added_to_arrears
                run_entry = {
                    "status": run_status,
                    "principal_snapshot": principal,
                    "rate_bps_used": rate_bps,
                    "interest_charged": interest_due,
                    "paid_now": 0,
                    "added_to_arrears": added_to_arrears,
                    "fx_rate_used": fx_rate_used,
                    "equivalent_rp": equivalent_rp,
                    "executed_at_wib": ts_wib,
                    "actor": actor_name,
                    "tx_id": None,
                }
                state["interest_runs"][run_key] = run_entry
                _append_audit_log(
                    state,
                    event="MONTHLY_INTEREST_RUN",
                    actor=actor_name,
                    timestamp_wib=ts_wib,
                    details={
                        "run_key": run_key,
                        "target": tgt,
                        "status": run_status,
                        "interest_charged": interest_due,
                        "paid_now": 0,
                        "added_to_arrears": added_to_arrears,
                        "fx_rate_used": fx_rate_used,
                        "equivalent_rp": equivalent_rp,
                    },
                )
                _save_state_locked(state, resolved_cb)
                results[tgt] = {"run_key": run_key, **copy.deepcopy(run_entry)}

    return {
        "period_ym": period_ym,
        "target": target,
        "executed_at_wib": _format_wib_iso(now_dt),
        "results": results,
    }


# ═══════════════════════════════════════════════════════════════
# API PUBLIK — REKONSILIASI CRASH SAFETY 2-FASE
# ═══════════════════════════════════════════════════════════════

def reconcile_pending_txs(
    actor: Any = "system",
    *,
    auth_verifier: Optional[Callable[[Any], Any]] = None,
    cb_path: Optional[os.PathLike | str] = None,
    ledger_path: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    data_folder: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Rekonsiliasi seluruh transaksi jurnal `PENDING` terhadap receipt di file tujuan."""
    if actor == "system" and auth_verifier is None:
        actor_name = "system"
    else:
        actor_name = verify_sovereign_authorization(actor, auth_verifier=auth_verifier)

    resolved_cb = _resolve_cb_path(data_folder=data_folder, cb_path=cb_path)
    resolved_ledger = _resolve_ledger_path(data_folder=data_folder, ledger_path=ledger_path)
    resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)

    if not os.path.exists(resolved_cb):
        return {
            "reconciled_committed": [],
            "reconciled_aborted": [],
            "pending_remaining": 0,
            "checked": 0,
        }

    # Pra-baca target yang butuh lock di dalam central_bank_lock terlebih dahulu,
    # lalu ambil lock dalam urutan baku penuh bila diperlukan.
    with central_bank_lock(data_folder=data_folder, cb_path=cb_path):
        preview = _load_state_unlocked(resolved_cb)
        pending_ids = _list_pending_tx_ids(preview)
        if not pending_ids:
            return {
                "reconciled_committed": [],
                "reconciled_aborted": [],
                "pending_remaining": 0,
                "checked": 0,
            }
        need_bank = any(preview["pending_txs"][tid].get("target") == "bank" for tid in pending_ids)
        need_work = any(preview["pending_txs"][tid].get("target") == "work" for tid in pending_ids)

    committed: List[str] = []
    aborted: List[str] = []
    ts_wib = _format_wib_iso(_now_wib(now))

    with ExitStack() as stack:
        stack.enter_context(central_bank_lock(data_folder=data_folder, cb_path=cb_path))
        if need_bank:
            stack.enter_context(_bank_file_lock(data_folder=data_folder, ledger_path=ledger_path))
        if need_work:
            stack.enter_context(work_coin_pool.work_coin_pool_lock(pool_path=resolved_pool))

        state = _load_state_unlocked(resolved_cb)
        changed = False
        for tx_id in _list_pending_tx_ids(state):
            tx_rec = state["pending_txs"][tx_id]
            target = tx_rec.get("target")
            idem_key = tx_rec.get("idempotency_key")
            if target == "bank":
                if not need_bank:
                    continue
                receipt_found = (
                    bank_service.has_cb_treasury_tx_key(
                        idem_key, ledger_path=resolved_ledger, lock_held=True
                    )
                    is not None
                )
            elif target == "work":
                if not need_work:
                    continue
                receipt_found = work_coin_pool.has_cb_processed_tx_key(
                    idem_key, pool_path=resolved_pool
                )
            else:
                raise CentralBankStorageError(
                    f"Target pending_txs '{tx_id}' tidak valid: {target!r}."
                )

            if receipt_found:
                _apply_committed_tx_to_books(
                    state,
                    tx_rec,
                    resolved_at_wib=ts_wib,
                    reconciled_by=actor_name,
                )
                committed.append(tx_id)
            else:
                tx_rec["status"] = TX_STATUS_ABORTED
                tx_rec["resolved_at_wib"] = ts_wib
                _append_audit_log(
                    state,
                    event="PENDING_TX_RECONCILED_ABORTED",
                    actor=actor_name,
                    timestamp_wib=ts_wib,
                    details={
                        "tx_id": tx_id,
                        "idempotency_key": idem_key,
                        "kind": tx_rec.get("kind"),
                        "target": target,
                    },
                )
                aborted.append(tx_id)
            changed = True

        if changed:
            _save_state_locked(state, resolved_cb)
        remaining = len(_list_pending_tx_ids(state))

    return {
        "reconciled_committed": committed,
        "reconciled_aborted": aborted,
        "pending_remaining": remaining,
        "checked": len(committed) + len(aborted),
    }
