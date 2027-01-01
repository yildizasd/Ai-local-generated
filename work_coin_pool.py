"""work_coin_pool.py: Core service & storage Pool Celeste Coin (/work) — Tahap 5B-1.

Ruang lingkup Tahap 5B-1:
- Modul terisolasi (belum di-wire ke `work_service.spin_mini_slot()`).
- Storage: `D:\\CelesteImperia\\data\\work_coin_pool.json` + cross-process lock
  `D:\\CelesteImperia\\data\\work_coin_pool.json.lock` (path dapat di-override untuk tes).
- Aritmetika integer murni (menolak `bool` dan `float` secara eksplisit).
- Seluruh timestamp menggunakan WIB (UTC+7).
- 3 store idempotensi terpisah:
  1. `slot_processed_idempotency_keys` (rotasi TTL 7 hari / maks 2.000 entri)
  2. `manual_adjust_processed_keys` (permanen)
  3. `cb_processed_tx_keys` (permanen / append-only untuk jurnal 2-fase Tahap 5C)
- Tidak mengimpor `work_service` di level modul agar aman dari circular import pada Tahap 5B-2.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
from datetime import date, datetime, timedelta, timezone
import json
import os
import re
import threading
import time
from typing import Any, Dict, Mapping, Optional
import uuid

import config
from file_lock import get_process_file_lock, write_json_atomic


# ═══════════════════════════════════════════════════════════════
# KONSTANTA & SKEMA
# ═══════════════════════════════════════════════════════════════

SCHEMA_VERSION = 1
WIB_TZ = timezone(timedelta(hours=7))

DATA_FOLDER = config.DATA_FOLDER
WORK_COIN_POOL_FILENAME = "work_coin_pool.json"
WORK_COIN_POOL_LOCK_FILENAME = "work_coin_pool.json.lock"
WORK_COIN_POOL_PATH = os.path.join(DATA_FOLDER, WORK_COIN_POOL_FILENAME)
_DEFAULT_WORK_COIN_POOL_PATH = WORK_COIN_POOL_PATH
WORK_COIN_POOL_LOCK_PATH = os.path.join(DATA_FOLDER, WORK_COIN_POOL_LOCK_FILENAME)
_DEFAULT_WORK_COIN_POOL_LOCK_PATH = WORK_COIN_POOL_LOCK_PATH

DEFAULT_MAX_MANUAL_ADJUST_COIN = 100_000
DEFAULT_SLOT_MAX_MULT = 27
SLOT_IDEMPOTENCY_TTL_DAYS = 7
SLOT_IDEMPOTENCY_MAX_ENTRIES = 2_000
RECENT_SPINS_MAX_ENTRIES = 200
AUDIT_LOG_MAX_ENTRIES = 500
MIN_REASON_NON_SPACE_CHARS = 3
MAX_REASON_LENGTH = 300
MAX_IDEMPOTENCY_KEY_LENGTH = 128

_WHITESPACE_RE = re.compile(r"\s+")

_INT_COUNTER_KEYS = (
    "balance_coin",
    "manual_adjustment_contra_coin",
    "manual_adjustment_net_coin",
    "cb_issued_in_coin",
    "cb_repaid_out_coin",
    "cb_interest_burned_out_coin",
    "cb_coin_issuance_contra",
    "cb_coin_burn_sink",
    "total_wagers_in_coin",
    "total_payouts_out_coin",
    "opening_migration_net_coin",
    "opening_migration_contra_coin",
    "max_manual_adjust_coin",
)

_IDEMPOTENCY_STORE_KEYS = (
    "slot_processed_idempotency_keys",
    "manual_adjust_processed_keys",
    "cb_processed_tx_keys",
)

_REQUIRED_SCHEMA_KEYS = frozenset({
    "schema_version",
    "migration_initialized",
    "recent_spins",
    "audit_log",
    *_INT_COUNTER_KEYS,
    *_IDEMPOTENCY_STORE_KEYS,
})


# ═══════════════════════════════════════════════════════════════
# EXCEPTION HIERARCHY
# ═══════════════════════════════════════════════════════════════

class WorkCoinPoolError(ValueError):
    """Error dasar modul Pool Celeste Coin."""


class WorkCoinPoolValidationError(WorkCoinPoolError):
    """Input, batas nominal, atau kontrak idempotensi tidak valid (fail-closed)."""


class WorkCoinPoolAuthorizationError(WorkCoinPoolError):
    """Aktor tidak memiliki otoritas Admin /work (`role == 'work_admin'`)."""


class WorkCoinPoolFreezeError(WorkCoinPoolError):
    """Operasi ditolak fail-closed karena Global Freeze, Work Freeze, atau IPC tidak tersedia."""


class WorkCoinPoolInsufficientBalanceError(WorkCoinPoolError):
    """Saldo Pool tidak mencukupi untuk operasi yang diminta."""


class WorkCoinPoolInvariantError(RuntimeError):
    """Invarian akuntansi internal Pool (`Δ == 0`) dilanggar."""


class WorkCoinPoolStorageError(RuntimeError):
    """File penyimpanan `work_coin_pool.json` rusak atau tidak sesuai skema."""


# ═══════════════════════════════════════════════════════════════
# PATH, LOCKING, & UTILITAS WAKTU WIB
# ═══════════════════════════════════════════════════════════════

def _resolve_pool_path(
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> str:
    if pool_path is not None:
        return os.path.abspath(str(pool_path))
    if data_folder is not None:
        return os.path.join(os.path.abspath(str(data_folder)), WORK_COIN_POOL_FILENAME)
    if WORK_COIN_POOL_PATH != _DEFAULT_WORK_COIN_POOL_PATH:
        return os.path.abspath(WORK_COIN_POOL_PATH)
    return os.path.join(os.path.abspath(DATA_FOLDER), WORK_COIN_POOL_FILENAME)


def _resolve_lock_path(
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    lock_path: Optional[os.PathLike | str] = None,
) -> str:
    if lock_path is not None:
        return os.path.abspath(str(lock_path))
    if (
        pool_path is not None
        or data_folder is not None
        or WORK_COIN_POOL_PATH != _DEFAULT_WORK_COIN_POOL_PATH
    ):
        return f"{_resolve_pool_path(data_folder=data_folder, pool_path=pool_path)}.lock"
    if WORK_COIN_POOL_LOCK_PATH != _DEFAULT_WORK_COIN_POOL_LOCK_PATH:
        return os.path.abspath(WORK_COIN_POOL_LOCK_PATH)
    return f"{_resolve_pool_path()}.lock"


@contextmanager
def work_coin_pool_lock(
    data_folder: Optional[os.PathLike | str] = None,
    *,
    pool_path: Optional[os.PathLike | str] = None,
    lock_path: Optional[os.PathLike | str] = None,
    timeout: float = 15.0,
):
    """Context manager lock lintas proses untuk `work_coin_pool.json`."""
    resolved = _resolve_lock_path(
        data_folder=data_folder,
        pool_path=pool_path,
        lock_path=lock_path,
    )
    lk = get_process_file_lock(resolved, timeout=timeout)
    with lk:
        yield lk


def _now_wib(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(WIB_TZ)
    if not isinstance(now, datetime):
        raise WorkCoinPoolValidationError("Parameter now harus berupa objek datetime.")
    if now.tzinfo is None:
        return now.replace(tzinfo=WIB_TZ)
    return now.astimezone(WIB_TZ)


def _format_wib_iso(dt: datetime, *, microseconds: bool = False) -> str:
    timespec = "microseconds" if microseconds else "seconds"
    return dt.astimezone(WIB_TZ).isoformat(timespec=timespec)


def _parse_wib_timestamp(value: Any, field_name: str = "timestamp") -> datetime:
    if isinstance(value, datetime):
        return _now_wib(value)
    if type(value) is not str:
        raise WorkCoinPoolValidationError(f"{field_name} harus berupa string ISO atau datetime.")
    raw = value.strip()
    if not raw:
        raise WorkCoinPoolValidationError(f"{field_name} tidak boleh kosong.")
    normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise WorkCoinPoolValidationError(f"{field_name} tidak memiliki format waktu ISO valid.") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=WIB_TZ)
    return parsed.astimezone(WIB_TZ)


def _normalize_executed_at_wib(value: Any) -> str:
    if value is None:
        return _format_wib_iso(_now_wib())
    return _format_wib_iso(_parse_wib_timestamp(value, "executed_at_wib"))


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
        raise WorkCoinPoolValidationError(
            f"{field_name} harus berupa integer murni (tanpa bool atau float)."
        )
    if not allow_zero and value == 0:
        raise WorkCoinPoolValidationError(f"{field_name} tidak boleh bernilai 0.")
    if min_val is not None and value < min_val:
        raise WorkCoinPoolValidationError(f"{field_name} minimal {min_val}.")
    if max_val is not None and value > max_val:
        raise WorkCoinPoolValidationError(f"{field_name} maksimal {max_val}.")
    return value


def _validate_non_empty_text(
    value: Any,
    field_name: str,
    *,
    max_len: int = MAX_IDEMPOTENCY_KEY_LENGTH,
) -> str:
    if type(value) is not str:
        raise WorkCoinPoolValidationError(f"{field_name} harus berupa string.")
    cleaned = value.strip()
    if not cleaned:
        raise WorkCoinPoolValidationError(f"{field_name} tidak boleh kosong.")
    if len(cleaned) > max_len:
        raise WorkCoinPoolValidationError(f"{field_name} maksimal {max_len} karakter.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise WorkCoinPoolValidationError(f"{field_name} tidak boleh mengandung karakter kontrol.")
    return cleaned


def _validate_reason(reason: Any) -> str:
    if type(reason) is not str:
        raise WorkCoinPoolValidationError("reason harus berupa string.")
    cleaned = reason.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise WorkCoinPoolValidationError("reason tidak boleh mengandung karakter kontrol.")
    if len(cleaned) > MAX_REASON_LENGTH:
        raise WorkCoinPoolValidationError(f"reason maksimal {MAX_REASON_LENGTH} karakter.")
    non_space_len = len(_WHITESPACE_RE.sub("", cleaned))
    if non_space_len < MIN_REASON_NON_SPACE_CHARS:
        raise WorkCoinPoolValidationError(
            f"reason minimal {MIN_REASON_NON_SPACE_CHARS} karakter non-spasi."
        )
    return cleaned


def _reject_json_constant(token: str) -> None:
    raise WorkCoinPoolStorageError(f"Konstanta JSON tidak valid terdeteksi: {token}")


# ═══════════════════════════════════════════════════════════════
# SKEMA, INVARIAN, & PENYIMPANAN
# ═══════════════════════════════════════════════════════════════

def _default_pool_state() -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "balance_coin": 0,
        "manual_adjustment_contra_coin": 0,
        "manual_adjustment_net_coin": 0,
        "cb_issued_in_coin": 0,
        "cb_repaid_out_coin": 0,
        "cb_interest_burned_out_coin": 0,
        "cb_coin_issuance_contra": 0,
        "cb_coin_burn_sink": 0,
        "total_wagers_in_coin": 0,
        "total_payouts_out_coin": 0,
        "opening_migration_net_coin": 0,
        "opening_migration_contra_coin": 0,
        "migration_initialized": False,
        "max_manual_adjust_coin": DEFAULT_MAX_MANUAL_ADJUST_COIN,
        "slot_processed_idempotency_keys": {},
        "manual_adjust_processed_keys": {},
        "cb_processed_tx_keys": {},
        "recent_spins": [],
        "audit_log": [],
    }


def compute_pool_invariant_delta(state: Mapping[str, Any]) -> int:
    """Hitung selisih invarian internal Pool (wajib selalu == 0)."""
    if not isinstance(state, Mapping):
        raise WorkCoinPoolValidationError("state harus berupa mapping.")
    balance = _require_strict_int(state.get("balance_coin"), "balance_coin")
    manual_contra = _require_strict_int(
        state.get("manual_adjustment_contra_coin"), "manual_adjustment_contra_coin"
    )
    cb_contra = _require_strict_int(
        state.get("cb_coin_issuance_contra"), "cb_coin_issuance_contra"
    )
    cb_burn = _require_strict_int(state.get("cb_coin_burn_sink"), "cb_coin_burn_sink")
    total_payouts = _require_strict_int(
        state.get("total_payouts_out_coin"), "total_payouts_out_coin"
    )
    total_wagers = _require_strict_int(
        state.get("total_wagers_in_coin"), "total_wagers_in_coin"
    )
    race_transfer_net = _require_strict_int(
        state.get("race_pool_transfer_net_coin", 0), "race_pool_transfer_net_coin"
    )
    shooter_transfer_net = _require_strict_int(
        state.get("shooter_pool_transfer_net_coin", 0), "shooter_pool_transfer_net_coin"
    )
    tower_transfer_net = _require_strict_int(
        state.get("tower_pool_transfer_net_coin", 0), "tower_pool_transfer_net_coin"
    )
    return (
        balance
        + manual_contra
        + cb_contra
        + cb_burn
        + (total_payouts - total_wagers)
        + race_transfer_net
        + shooter_transfer_net
        + tower_transfer_net
    )


def _assert_pool_invariants(state: Mapping[str, Any]) -> None:
    if not isinstance(state, Mapping):
        raise WorkCoinPoolInvariantError("State Pool harus berupa mapping.")

    for key in _INT_COUNTER_KEYS:
        val = state.get(key)
        if isinstance(val, bool) or isinstance(val, float) or type(val) is not int:
            raise WorkCoinPoolInvariantError(f"Field '{key}' bukan integer murni.")
    if "race_pool_transfer_net_coin" in state:
        race_net = state.get("race_pool_transfer_net_coin")
        if isinstance(race_net, bool) or isinstance(race_net, float) or type(race_net) is not int:
            raise WorkCoinPoolInvariantError("Field 'race_pool_transfer_net_coin' bukan integer murni.")
    if "shooter_pool_transfer_net_coin" in state:
        shooter_net = state.get("shooter_pool_transfer_net_coin")
        if isinstance(shooter_net, bool) or isinstance(shooter_net, float) or type(shooter_net) is not int:
            raise WorkCoinPoolInvariantError("Field 'shooter_pool_transfer_net_coin' bukan integer murni.")
    if "tower_pool_transfer_net_coin" in state:
        tower_net = state.get("tower_pool_transfer_net_coin")
        if isinstance(tower_net, bool) or isinstance(tower_net, float) or type(tower_net) is not int:
            raise WorkCoinPoolInvariantError("Field 'tower_pool_transfer_net_coin' bukan integer murni.")

    if state["balance_coin"] < 0:
        raise WorkCoinPoolInvariantError("balance_coin tidak boleh negatif.")
    if state["manual_adjustment_net_coin"] != -state["manual_adjustment_contra_coin"]:
        raise WorkCoinPoolInvariantError(
            "manual_adjustment_net_coin harus sama dengan -manual_adjustment_contra_coin."
        )
    if state["cb_issued_in_coin"] < 0:
        raise WorkCoinPoolInvariantError("cb_issued_in_coin tidak boleh negatif.")
    if state["cb_coin_issuance_contra"] != -state["cb_issued_in_coin"]:
        raise WorkCoinPoolInvariantError(
            "cb_coin_issuance_contra harus sama dengan -cb_issued_in_coin."
        )
    if state["cb_repaid_out_coin"] < 0:
        raise WorkCoinPoolInvariantError("cb_repaid_out_coin tidak boleh negatif.")
    if state["cb_interest_burned_out_coin"] < 0:
        raise WorkCoinPoolInvariantError("cb_interest_burned_out_coin tidak boleh negatif.")
    if state["cb_coin_burn_sink"] != (
        state["cb_repaid_out_coin"] + state["cb_interest_burned_out_coin"]
    ):
        raise WorkCoinPoolInvariantError(
            "cb_coin_burn_sink harus sama dengan cb_repaid_out_coin + cb_interest_burned_out_coin."
        )
    if state["total_wagers_in_coin"] < 0:
        raise WorkCoinPoolInvariantError("total_wagers_in_coin tidak boleh negatif.")
    if state["total_payouts_out_coin"] < 0:
        raise WorkCoinPoolInvariantError("total_payouts_out_coin tidak boleh negatif.")
    if state["opening_migration_net_coin"] < 0:
        raise WorkCoinPoolInvariantError("opening_migration_net_coin tidak boleh negatif.")
    if state["opening_migration_contra_coin"] != -state["opening_migration_net_coin"]:
        raise WorkCoinPoolInvariantError(
            "opening_migration_contra_coin harus sama dengan -opening_migration_net_coin."
        )
    if state["max_manual_adjust_coin"] < 1:
        raise WorkCoinPoolInvariantError("max_manual_adjust_coin harus >= 1.")

    delta = compute_pool_invariant_delta(state)
    if delta != 0:
        raise WorkCoinPoolInvariantError(f"pool_invariant_delta != 0 ({delta}).")


def _validate_loaded_state(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise WorkCoinPoolStorageError("Root work_coin_pool.json harus berupa objek JSON.")
    missing = _REQUIRED_SCHEMA_KEYS - set(raw.keys())
    if missing:
        raise WorkCoinPoolStorageError(
            f"Field wajib work_coin_pool.json hilang: {', '.join(sorted(missing))}."
        )
    ver = raw.get("schema_version")
    if isinstance(ver, bool) or type(ver) is not int or ver != SCHEMA_VERSION:
        raise WorkCoinPoolStorageError("schema_version work_coin_pool.json tidak didukung.")
    if type(raw.get("migration_initialized")) is not bool:
        raise WorkCoinPoolStorageError("migration_initialized harus berupa boolean.")
    for key in _INT_COUNTER_KEYS:
        val = raw.get(key)
        if isinstance(val, bool) or isinstance(val, float) or type(val) is not int:
            raise WorkCoinPoolStorageError(f"Field '{key}' harus berupa integer murni.")
    if "race_pool_transfer_net_coin" in raw:
        race_net = raw.get("race_pool_transfer_net_coin")
        if isinstance(race_net, bool) or isinstance(race_net, float) or type(race_net) is not int:
            raise WorkCoinPoolStorageError("Field 'race_pool_transfer_net_coin' harus berupa integer murni.")
    if "shooter_pool_transfer_net_coin" in raw:
        shooter_net = raw.get("shooter_pool_transfer_net_coin")
        if isinstance(shooter_net, bool) or isinstance(shooter_net, float) or type(shooter_net) is not int:
            raise WorkCoinPoolStorageError("Field 'shooter_pool_transfer_net_coin' harus berupa integer murni.")
    if "tower_pool_transfer_net_coin" in raw:
        tower_net = raw.get("tower_pool_transfer_net_coin")
        if isinstance(tower_net, bool) or isinstance(tower_net, float) or type(tower_net) is not int:
            raise WorkCoinPoolStorageError("Field 'tower_pool_transfer_net_coin' harus berupa integer murni.")
    for key in _IDEMPOTENCY_STORE_KEYS:
        if not isinstance(raw.get(key), dict):
            raise WorkCoinPoolStorageError(f"Store idempotensi '{key}' harus berupa objek JSON.")
    if not isinstance(raw.get("recent_spins"), list):
        raise WorkCoinPoolStorageError("recent_spins harus berupa array JSON.")
    if not isinstance(raw.get("audit_log"), list):
        raise WorkCoinPoolStorageError("audit_log harus berupa array JSON.")
    try:
        _assert_pool_invariants(raw)
    except (WorkCoinPoolInvariantError, WorkCoinPoolValidationError) as exc:
        raise WorkCoinPoolStorageError(str(exc)) from exc
    return raw


_POOL_READONLY_CACHE_LOCK = threading.Lock()
_POOL_READONLY_CACHE: Dict[str, tuple[tuple[int, int, int], Dict[str, Any]]] = {}
_POOL_READONLY_CACHE_MAX_PATHS = 16
_POOL_READONLY_AUDIT_LIMIT = 50
_RECENT_SPIN_STRIP_META_KEYS = frozenset({"response_result", "response_message", "rounds"})


def _invalidate_readonly_cache(path: str) -> None:
    key = os.path.normcase(os.path.abspath(path))
    with _POOL_READONLY_CACHE_LOCK:
        _POOL_READONLY_CACHE.pop(key, None)


def _compact_recent_spin_meta(receipt_meta: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    if not receipt_meta:
        return {}
    return {
        k: copy.deepcopy(v)
        for k, v in receipt_meta.items()
        if k not in _RECENT_SPIN_STRIP_META_KEYS
    }


def _build_readonly_summary(state: Mapping[str, Any]) -> Dict[str, Any]:
    invariant_delta = compute_pool_invariant_delta(state)
    manual_receipts_raw = []
    for receipt in state["manual_adjust_processed_keys"].values():
        if isinstance(receipt, dict):
            manual_receipts_raw.append((True, receipt.get("delta_coin"), receipt.get("executed_at_wib")))
        else:
            manual_receipts_raw.append((False, None, None))
    return {
        "schema_version": state["schema_version"],
        "migration_initialized": state["migration_initialized"],
        "balance_coin": state["balance_coin"],
        "max_manual_adjust_coin": state["max_manual_adjust_coin"],
        "manual_adjustment_net_coin": state["manual_adjustment_net_coin"],
        "manual_adjustment_contra_coin": state["manual_adjustment_contra_coin"],
        "cb_issued_in_coin": state["cb_issued_in_coin"],
        "cb_repaid_out_coin": state["cb_repaid_out_coin"],
        "cb_interest_burned_out_coin": state["cb_interest_burned_out_coin"],
        "cb_coin_issuance_contra": state["cb_coin_issuance_contra"],
        "cb_coin_burn_sink": state["cb_coin_burn_sink"],
        "total_wagers_in_coin": state["total_wagers_in_coin"],
        "total_payouts_out_coin": state["total_payouts_out_coin"],
        "opening_migration_net_coin": state["opening_migration_net_coin"],
        "opening_migration_contra_coin": state["opening_migration_contra_coin"],
        "pool_invariant_delta": invariant_delta,
        "recent_spins_count": len(state["recent_spins"]),
        "audit_log_count": len(state["audit_log"]),
        "slot_idempotency_count": len(state["slot_processed_idempotency_keys"]),
        "manual_adjust_idempotency_count": len(state["manual_adjust_processed_keys"]),
        "cb_idempotency_count": len(state["cb_processed_tx_keys"]),
        "manual_receipts_raw": manual_receipts_raw,
        "recent_audit_log": copy.deepcopy(list(reversed(state["audit_log"]))[:_POOL_READONLY_AUDIT_LIMIT]),
    }


def _load_readonly_summary(resolved: str) -> Optional[Dict[str, Any]]:
    cache_key = os.path.normcase(os.path.abspath(resolved))
    try:
        st = os.stat(resolved)
    except FileNotFoundError:
        with _POOL_READONLY_CACHE_LOCK:
            _POOL_READONLY_CACHE.pop(cache_key, None)
        return None
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _POOL_READONLY_CACHE_LOCK:
        cached = _POOL_READONLY_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    try:
        state = _load_state_unlocked(resolved)
    except FileNotFoundError:
        with _POOL_READONLY_CACHE_LOCK:
            _POOL_READONLY_CACHE.pop(cache_key, None)
        return None
    summary = _build_readonly_summary(state)
    with _POOL_READONLY_CACHE_LOCK:
        _POOL_READONLY_CACHE.pop(cache_key, None)
        _POOL_READONLY_CACHE[cache_key] = (sig, summary)
        while len(_POOL_READONLY_CACHE) > _POOL_READONLY_CACHE_MAX_PATHS:
            _POOL_READONLY_CACHE.pop(next(iter(_POOL_READONLY_CACHE)))
    return summary


def _load_state_unlocked(path: str) -> Dict[str, Any]:
    raw: Any = None
    try:
        for attempt in range(4):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh, parse_constant=_reject_json_constant)
                break
            except PermissionError:
                if attempt >= 3:
                    raise
                time.sleep(0.01)
    except (FileNotFoundError, WorkCoinPoolStorageError):
        raise
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise WorkCoinPoolStorageError(
            f"Gagal membaca work_coin_pool.json: {type(exc).__name__}"
        ) from exc
    return _validate_loaded_state(raw)


def save_pool_state_locked(
    state: Dict[str, Any],
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> None:
    """Validasi invarian lalu tulis state Pool secara atomik (lock harus sudah dipegang)."""
    _assert_pool_invariants(state)
    resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    write_json_atomic(resolved, state, compact=True)
    _invalidate_readonly_cache(resolved)


def _append_audit_log(
    state: Dict[str, Any],
    *,
    event: str,
    actor: str,
    timestamp_wib: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    entry: Dict[str, Any] = {
        "id": f"PAUD-{uuid.uuid4().hex[:12].upper()}",
        "event": event,
        "actor": actor,
        "timestamp_wib": timestamp_wib,
        "details": copy.deepcopy(details) if details else {},
    }
    log = state["audit_log"]
    log.append(entry)
    if len(log) > AUDIT_LOG_MAX_ENTRIES:
        del log[:-AUDIT_LOG_MAX_ENTRIES]


# ═══════════════════════════════════════════════════════════════
# PEMBACAAN PROFIL & REKONSILIASI
# ═══════════════════════════════════════════════════════════════

def _sum_profiles_coin(
    profiles_snapshot: Any = None,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> int:
    if profiles_snapshot is None:
        resolved_pool = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
        profiles_path = os.path.join(os.path.dirname(resolved_pool), "work_profiles.json")
        if not os.path.exists(profiles_path):
            return 0
        try:
            with open(profiles_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh, parse_constant=_reject_json_constant)
        except (OSError, ValueError, TypeError, RecursionError, WorkCoinPoolStorageError) as exc:
            raise WorkCoinPoolStorageError(
                f"Gagal membaca work_profiles.json: {type(exc).__name__}"
            ) from exc
        profiles_snapshot = loaded

    if not isinstance(profiles_snapshot, Mapping):
        raise WorkCoinPoolValidationError("profiles_snapshot harus berupa mapping.")

    if "profiles" in profiles_snapshot and isinstance(profiles_snapshot.get("profiles"), Mapping):
        mapping = profiles_snapshot["profiles"]
    else:
        mapping = profiles_snapshot

    total = 0
    for username, entry in mapping.items():
        if isinstance(entry, Mapping):
            coin_val = entry.get("celeste_coin", 0)
        else:
            coin_val = entry
        total += _require_strict_int(coin_val, f"profiles.{username}.celeste_coin", min_val=0)
    return total


def compute_coin_reconciliation(
    profiles_snapshot: Any = None,
    *,
    state: Optional[Mapping[str, Any]] = None,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Hitung invarian internal Pool dan `external_coin_delta_inferred` (baca-saja)."""
    if state is None:
        resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
        if os.path.exists(resolved):
            with work_coin_pool_lock(data_folder=data_folder, pool_path=pool_path):
                pool_state: Mapping[str, Any] = _load_state_unlocked(resolved)
        else:
            pool_state = _default_pool_state()
    else:
        if not isinstance(state, Mapping):
            raise WorkCoinPoolValidationError("state harus berupa mapping.")
        pool_state = state

    sum_user_coin = _sum_profiles_coin(
        profiles_snapshot, data_folder=data_folder, pool_path=pool_path
    )
    pool_invariant_delta = compute_pool_invariant_delta(pool_state)
    opening_net = _require_strict_int(
        pool_state.get("opening_migration_net_coin"), "opening_migration_net_coin", min_val=0
    )
    opening_contra = _require_strict_int(
        pool_state.get("opening_migration_contra_coin"), "opening_migration_contra_coin"
    )
    total_wagers = _require_strict_int(
        pool_state.get("total_wagers_in_coin"), "total_wagers_in_coin", min_val=0
    )
    total_payouts = _require_strict_int(
        pool_state.get("total_payouts_out_coin"), "total_payouts_out_coin", min_val=0
    )
    balance_coin = _require_strict_int(
        pool_state.get("balance_coin"), "balance_coin", min_val=0
    )

    net_slot_flow_to_pool = total_wagers - total_payouts
    external_coin_delta_inferred = (
        sum_user_coin - opening_net + net_slot_flow_to_pool
    )
    return {
        "pool_invariant_delta": pool_invariant_delta,
        "external_coin_delta_inferred": external_coin_delta_inferred,
        "sum_user_coin": sum_user_coin,
        "balance_coin": balance_coin,
        "opening_migration_net_coin": opening_net,
        "opening_migration_contra_coin": opening_contra,
        "migration_initialized": bool(pool_state.get("migration_initialized", False)),
        "total_wagers_in_coin": total_wagers,
        "total_payouts_out_coin": total_payouts,
        "net_slot_flow_to_pool_coin": net_slot_flow_to_pool,
        "invariant_ok": pool_invariant_delta == 0,
    }


# ═══════════════════════════════════════════════════════════════
# INISIALISASI, MATEMATIKA BET/PAYOUT, & STATUS READ-ONLY
# ═══════════════════════════════════════════════════════════════

def ensure_pool_initialized_locked(
    profiles_snapshot: Any = None,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Inisialisasi file Pool & migrasi `S_0` tepat sekali seumur hidup (lock harus dipegang)."""
    resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    try:
        state = _load_state_unlocked(resolved)
    except FileNotFoundError:
        state = _default_pool_state()

    if not state["migration_initialized"]:
        s0 = _sum_profiles_coin(
            profiles_snapshot, data_folder=data_folder, pool_path=pool_path
        )
        ts_wib = _format_wib_iso(_now_wib(now))
        state["opening_migration_net_coin"] = s0
        state["opening_migration_contra_coin"] = -s0
        state["migration_initialized"] = True
        _append_audit_log(
            state,
            event="POOL_MIGRATION_INITIALIZED",
            actor="system",
            timestamp_wib=ts_wib,
            details={
                "opening_migration_net_coin": s0,
                "opening_migration_contra_coin": -s0,
            },
        )
        _assert_pool_invariants(state)
        write_json_atomic(resolved, state, compact=True)
        _invalidate_readonly_cache(resolved)
    else:
        _assert_pool_invariants(state)

    return state


def compute_max_slot_payout(total_bet: int, max_mult: int) -> int:
    """Hitung batas payout maksimum slot dengan aritmetika integer murni."""
    bet = _require_strict_int(total_bet, "total_bet", min_val=0)
    mult = _require_strict_int(max_mult, "max_mult", min_val=0)
    return bet * mult


def compute_max_allowed_bet(balance_coin: int, max_mult: int) -> int:
    """Hitung taruhan maksimum yang diizinkan memakai integer floor division murni."""
    bal = _require_strict_int(balance_coin, "balance_coin", min_val=0)
    mult = _require_strict_int(max_mult, "max_mult", min_val=1)
    return bal // mult


def get_pool_status(
    max_mult: int = DEFAULT_SLOT_MAX_MULT,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Status Pool baca-saja (tidak membuat file/lock bila `work_coin_pool.json` belum ada)."""
    mult = _require_strict_int(max_mult, "max_mult", min_val=1)
    resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    summary = _load_readonly_summary(resolved)
    if summary is None:
        summary = _build_readonly_summary(_default_pool_state())
        pool_exists = False
    else:
        pool_exists = True

    invariant_delta = summary["pool_invariant_delta"]
    balance = summary["balance_coin"]
    return {
        "schema_version": summary["schema_version"],
        "pool_exists": pool_exists,
        "migration_initialized": summary["migration_initialized"],
        "balance_coin": balance,
        "max_mult": mult,
        "max_allowed_bet": compute_max_allowed_bet(balance, mult),
        "max_manual_adjust_coin": summary["max_manual_adjust_coin"],
        "manual_adjustment_net_coin": summary["manual_adjustment_net_coin"],
        "manual_adjustment_contra_coin": summary["manual_adjustment_contra_coin"],
        "cb_issued_in_coin": summary["cb_issued_in_coin"],
        "cb_repaid_out_coin": summary["cb_repaid_out_coin"],
        "cb_interest_burned_out_coin": summary["cb_interest_burned_out_coin"],
        "cb_coin_issuance_contra": summary["cb_coin_issuance_contra"],
        "cb_coin_burn_sink": summary["cb_coin_burn_sink"],
        "cb_outstanding_principal_coin": summary["cb_issued_in_coin"] - summary["cb_repaid_out_coin"],
        "total_wagers_in_coin": summary["total_wagers_in_coin"],
        "total_payouts_out_coin": summary["total_payouts_out_coin"],
        "net_slot_house_coin": summary["total_wagers_in_coin"] - summary["total_payouts_out_coin"],
        "opening_migration_net_coin": summary["opening_migration_net_coin"],
        "opening_migration_contra_coin": summary["opening_migration_contra_coin"],
        "pool_invariant_delta": invariant_delta,
        "invariant_ok": invariant_delta == 0,
        "recent_spins_count": summary["recent_spins_count"],
        "audit_log_count": summary["audit_log_count"],
        "slot_idempotency_count": summary["slot_idempotency_count"],
        "manual_adjust_idempotency_count": summary["manual_adjust_idempotency_count"],
        "cb_idempotency_count": summary["cb_idempotency_count"],
    }


def get_recent_pool_audit_log(
    limit: int = 25,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> list[Dict[str, Any]]:
    """Ambil entri audit Pool terbaru secara baca-saja (berbagi cache ringkasan)."""
    resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    if limit <= _POOL_READONLY_AUDIT_LIMIT:
        summary = _load_readonly_summary(resolved)
        if summary is None:
            return []
        return copy.deepcopy(summary["recent_audit_log"][:max(0, limit)])
    try:
        state = _load_state_unlocked(resolved)
    except FileNotFoundError:
        return []
    return list(reversed(state.get("audit_log") or []))[:max(0, limit)]


def get_manual_coin_issuance(
    *, today: date, data_folder: os.PathLike | str,
) -> tuple[int, int]:
    """Hitung kredit bruto dari receipt manual dalam satu snapshot baca-saja."""
    summary = _load_readonly_summary(_resolve_pool_path(data_folder=data_folder))
    if summary is None:
        return 0, 0

    daily = total = 0
    for is_dict, delta, executed_raw in summary["manual_receipts_raw"]:
        if not is_dict or type(delta) is not int:
            raise WorkCoinPoolStorageError("Receipt penyesuaian Pool tidak valid.")
        if delta > 0:
            executed = _parse_wib_timestamp(executed_raw)
            total += delta
            if executed.astimezone().date() == today:
                daily += delta
    return daily, total


# ═══════════════════════════════════════════════════════════════
# OTORISASI, GATE FREEZE, & PENYESUAIAN MANUAL ADMIN /WORK
# ═══════════════════════════════════════════════════════════════

def _assert_work_freeze_open() -> None:
    """Tolak fail-closed bila Global Freeze, Work Freeze, atau IPC tidak tersedia."""
    try:
        import work_service

        allowed = work_service.is_work_portal_available() is True
    except Exception:
        allowed = False
    if not allowed:
        raise WorkCoinPoolFreezeError(
            "Penyesuaian Pool Celeste Coin ditolak sementara karena Freeze aktif "
            "atau koneksi IPC tidak tersedia."
        )


def _resolve_work_admin_actor(actor_session_token_or_user: Any) -> str:
    """Validasi otorisasi Admin `/work` (`role == 'work_admin'`) secara fail-closed."""
    if isinstance(actor_session_token_or_user, str):
        token = actor_session_token_or_user.strip()
        if not token:
            raise WorkCoinPoolAuthorizationError("Sesi Admin /work wajib diisi.")
        try:
            import work_service

            role, info, _ = work_service.resolve_work_session(token)
        except Exception as exc:
            raise WorkCoinPoolAuthorizationError(
                "Gagal memvalidasi sesi Admin /work."
            ) from exc
        if role != "work_admin" or not isinstance(info, Mapping):
            raise WorkCoinPoolAuthorizationError(
                "Akses ditolak: hanya Admin /work (work_admin) yang diizinkan."
            )
        return _validate_non_empty_text(info.get("username"), "actor.username", max_len=64)

    if isinstance(actor_session_token_or_user, Mapping):
        if actor_session_token_or_user.get("role") != "work_admin":
            raise WorkCoinPoolAuthorizationError(
                "Akses ditolak: hanya Admin /work (work_admin) yang diizinkan."
            )
        raw_user = actor_session_token_or_user.get("username")
        if raw_user is None:
            raw_user = actor_session_token_or_user.get("actor")
        return _validate_non_empty_text(raw_user, "actor.username", max_len=64)

    raise WorkCoinPoolAuthorizationError("Identitas aktor Admin /work tidak valid.")


def admin_adjust_work_coin_pool(
    actor_session_token_or_user: Any,
    delta_coin: int,
    reason: str,
    idempotency_key: str,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Penyesuaian manual saldo Pool oleh Admin `/work` (fail-closed & idempoten)."""
    # Pre-lock gates: jangan mengambil lock jika freeze aktif atau otorisasi gagal.
    _assert_work_freeze_open()
    actor_name = _resolve_work_admin_actor(actor_session_token_or_user)

    delta = _require_strict_int(
        delta_coin, "delta_coin", allow_zero=False,
        min_val=-DEFAULT_MAX_MANUAL_ADJUST_COIN, max_val=DEFAULT_MAX_MANUAL_ADJUST_COIN,
    )
    clean_reason = _validate_reason(reason)
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")

    with work_coin_pool_lock(data_folder=data_folder, pool_path=pool_path):
        resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
        try:
            state = _load_state_unlocked(resolved)
        except FileNotFoundError:
            state = _default_pool_state()
        max_adjust = _require_strict_int(
            state["max_manual_adjust_coin"], "max_manual_adjust_coin",
            min_val=1, max_val=DEFAULT_MAX_MANUAL_ADJUST_COIN,
        )
        if abs(delta) > max_adjust:
            raise WorkCoinPoolValidationError(
                f"abs(delta_coin) melebihi batas max_manual_adjust_coin ({max_adjust})."
            )
        if not state["migration_initialized"]:
            state = ensure_pool_initialized_locked(
                profiles_snapshot=profiles_snapshot, data_folder=data_folder, pool_path=pool_path, now=now,
            )

        manual_keys = state["manual_adjust_processed_keys"]
        existing = manual_keys.get(idem_key)
        if existing is not None:
            if existing.get("delta_coin") != delta:
                raise WorkCoinPoolValidationError(
                    "idempotency_key sudah digunakan dengan delta_coin berbeda."
                )
            return {
                **copy.deepcopy(existing),
                "idempotent_replay": True,
                "pool_invariant_delta": compute_pool_invariant_delta(state),
            }

        balance_before = state["balance_coin"]
        balance_after = balance_before + delta
        if balance_after < 0:
            raise WorkCoinPoolInsufficientBalanceError(
                "Saldo Pool tidak mencukupi untuk penyesuaian negatif."
            )

        ts_wib = _format_wib_iso(_now_wib(now))
        state["balance_coin"] = balance_after
        state["manual_adjustment_net_coin"] += delta
        state["manual_adjustment_contra_coin"] -= delta

        receipt: Dict[str, Any] = {
            "idempotency_key": idem_key,
            "actor": actor_name,
            "delta_coin": delta,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
            "reason": clean_reason,
            "executed_at_wib": ts_wib,
        }
        manual_keys[idem_key] = copy.deepcopy(receipt)
        _append_audit_log(
            state,
            event="ADMIN_MANUAL_ADJUST",
            actor=actor_name,
            timestamp_wib=ts_wib,
            details={
                "idempotency_key": idem_key,
                "delta_coin": delta,
                "balance_before_coin": balance_before,
                "balance_after_coin": balance_after,
                "reason": clean_reason,
            },
        )
        save_pool_state_locked(state, data_folder=data_folder, pool_path=pool_path)

    return {
        **copy.deepcopy(receipt),
        "idempotent_replay": False,
        "pool_invariant_delta": 0,
    }


# ═══════════════════════════════════════════════════════════════
# HELPER INTERNAL TAHAP 5C (CENTRAL BANK <-> POOL)
# ═══════════════════════════════════════════════════════════════

def has_cb_processed_tx_key(
    idempotency_key: str,
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
) -> bool:
    """Cek apakah kunci transaksi CB sudah tercatat permanen (tanpa membuat file baru)."""
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")
    resolved = _resolve_pool_path(data_folder=data_folder, pool_path=pool_path)
    if not os.path.exists(resolved):
        return False
    with work_coin_pool_lock(data_folder=data_folder, pool_path=pool_path):
        state = _load_state_unlocked(resolved)
    return idem_key in state["cb_processed_tx_keys"]


def apply_cb_coin_loan(
    tx_id: str,
    idempotency_key: str,
    amount_coin: int,
    fx_rate_used: int,
    reason: str,
    actor: str,
    executed_at_wib: Optional[Any],
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
) -> Dict[str, Any]:
    """Catat pinjaman/injeksi Coin dari Central Bank ke Pool secara idempoten."""
    clean_tx_id = _validate_non_empty_text(tx_id, "tx_id")
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")
    amount = _require_strict_int(amount_coin, "amount_coin", min_val=1)
    fx_rate = _require_strict_int(fx_rate_used, "fx_rate_used", min_val=1)
    clean_reason = _validate_reason(reason)
    clean_actor = _validate_non_empty_text(actor, "actor", max_len=64)
    ts_wib = _normalize_executed_at_wib(executed_at_wib)

    with work_coin_pool_lock(data_folder=data_folder, pool_path=pool_path):
        state = ensure_pool_initialized_locked(
            profiles_snapshot=profiles_snapshot,
            data_folder=data_folder,
            pool_path=pool_path,
        )
        cb_keys = state["cb_processed_tx_keys"]
        existing = cb_keys.get(idem_key)
        if existing is not None:
            if existing.get("op") != "cb_coin_loan" or existing.get("amount_coin") != amount:
                raise WorkCoinPoolValidationError(
                    "idempotency_key CB sudah digunakan dengan payload berbeda."
                )
            return {
                **copy.deepcopy(existing),
                "idempotent_replay": True,
                "pool_invariant_delta": compute_pool_invariant_delta(state),
            }

        balance_before = state["balance_coin"]
        balance_after = balance_before + amount
        state["balance_coin"] = balance_after
        state["cb_issued_in_coin"] += amount
        state["cb_coin_issuance_contra"] = -state["cb_issued_in_coin"]

        receipt: Dict[str, Any] = {
            "op": "cb_coin_loan",
            "tx_id": clean_tx_id,
            "idempotency_key": idem_key,
            "amount_coin": amount,
            "fx_rate_used": fx_rate,
            "reason": clean_reason,
            "actor": clean_actor,
            "executed_at_wib": ts_wib,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
        }
        cb_keys[idem_key] = copy.deepcopy(receipt)
        _append_audit_log(
            state,
            event="CB_COIN_LOAN",
            actor=clean_actor,
            timestamp_wib=ts_wib,
            details={
                "tx_id": clean_tx_id,
                "idempotency_key": idem_key,
                "amount_coin": amount,
                "fx_rate_used": fx_rate,
                "reason": clean_reason,
                "balance_before_coin": balance_before,
                "balance_after_coin": balance_after,
            },
        )
        save_pool_state_locked(state, data_folder=data_folder, pool_path=pool_path)

    return {
        **copy.deepcopy(receipt),
        "idempotent_replay": False,
        "pool_invariant_delta": 0,
    }


def apply_cb_coin_debit(
    tx_id: str,
    idempotency_key: str,
    interest_paid_coin: int,
    principal_repaid_coin: int,
    fx_rate_used: int,
    reason: str,
    actor: str,
    executed_at_wib: Optional[Any],
    *,
    data_folder: Optional[os.PathLike | str] = None,
    pool_path: Optional[os.PathLike | str] = None,
    profiles_snapshot: Any = None,
) -> Dict[str, Any]:
    """Catat pembayaran bunga & cicilan pokok Coin dari Pool ke Central Bank (burn sink)."""
    clean_tx_id = _validate_non_empty_text(tx_id, "tx_id")
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")
    interest = _require_strict_int(interest_paid_coin, "interest_paid_coin", min_val=0)
    principal = _require_strict_int(principal_repaid_coin, "principal_repaid_coin", min_val=0)
    total_debit = interest + principal
    if total_debit <= 0:
        raise WorkCoinPoolValidationError(
            "Total interest_paid_coin + principal_repaid_coin harus > 0."
        )
    fx_rate = _require_strict_int(fx_rate_used, "fx_rate_used", min_val=1)
    clean_reason = _validate_reason(reason)
    clean_actor = _validate_non_empty_text(actor, "actor", max_len=64)
    ts_wib = _normalize_executed_at_wib(executed_at_wib)

    with work_coin_pool_lock(data_folder=data_folder, pool_path=pool_path):
        state = ensure_pool_initialized_locked(
            profiles_snapshot=profiles_snapshot,
            data_folder=data_folder,
            pool_path=pool_path,
        )
        cb_keys = state["cb_processed_tx_keys"]
        existing = cb_keys.get(idem_key)
        if existing is not None:
            if (
                existing.get("op") != "cb_coin_debit"
                or existing.get("interest_paid_coin") != interest
                or existing.get("principal_repaid_coin") != principal
            ):
                raise WorkCoinPoolValidationError(
                    "idempotency_key CB sudah digunakan dengan payload berbeda."
                )
            return {
                **copy.deepcopy(existing),
                "idempotent_replay": True,
                "pool_invariant_delta": compute_pool_invariant_delta(state),
            }

        balance_before = state["balance_coin"]
        if balance_before < total_debit:
            raise WorkCoinPoolInsufficientBalanceError(
                "Saldo Pool tidak mencukupi untuk debit CB."
            )
        balance_after = balance_before - total_debit
        state["balance_coin"] = balance_after
        state["cb_repaid_out_coin"] += principal
        state["cb_interest_burned_out_coin"] += interest
        state["cb_coin_burn_sink"] = (
            state["cb_repaid_out_coin"] + state["cb_interest_burned_out_coin"]
        )

        receipt: Dict[str, Any] = {
            "op": "cb_coin_debit",
            "tx_id": clean_tx_id,
            "idempotency_key": idem_key,
            "interest_paid_coin": interest,
            "principal_repaid_coin": principal,
            "total_debit_coin": total_debit,
            "fx_rate_used": fx_rate,
            "reason": clean_reason,
            "actor": clean_actor,
            "executed_at_wib": ts_wib,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
        }
        cb_keys[idem_key] = copy.deepcopy(receipt)
        _append_audit_log(
            state,
            event="CB_COIN_DEBIT",
            actor=clean_actor,
            timestamp_wib=ts_wib,
            details={
                "tx_id": clean_tx_id,
                "idempotency_key": idem_key,
                "interest_paid_coin": interest,
                "principal_repaid_coin": principal,
                "total_debit_coin": total_debit,
                "fx_rate_used": fx_rate,
                "reason": clean_reason,
                "balance_before_coin": balance_before,
                "balance_after_coin": balance_after,
            },
        )
        save_pool_state_locked(state, data_folder=data_folder, pool_path=pool_path)

    return {
        **copy.deepcopy(receipt),
        "idempotent_replay": False,
        "pool_invariant_delta": 0,
    }


# ═══════════════════════════════════════════════════════════════
# HELPER ATOMIK TAHAP 5B-2 (SLOT MINI <-> POOL)
# ═══════════════════════════════════════════════════════════════

def _rotate_slot_idempotency_keys(
    slot_keys: Dict[str, Any],
    *,
    now_dt: datetime,
) -> None:
    """Pangkas HANYA `slot_processed_idempotency_keys` berdasarkan TTL 7 hari & batas 2.000 entri."""
    cutoff = now_dt - timedelta(days=SLOT_IDEMPOTENCY_TTL_DAYS)
    kept_entries = []
    for order_idx, (key, entry) in enumerate(slot_keys.items()):
        if not isinstance(entry, Mapping):
            continue
        raw_ts = entry.get("recorded_at_wib") or entry.get("executed_at_wib")
        if raw_ts is None:
            parsed_ts = now_dt
        else:
            try:
                parsed_ts = _parse_wib_timestamp(raw_ts, "recorded_at_wib")
            except WorkCoinPoolValidationError:
                continue
        if parsed_ts < cutoff:
            continue
        kept_entries.append((parsed_ts, order_idx, key, entry))

    if len(kept_entries) > SLOT_IDEMPOTENCY_MAX_ENTRIES:
        kept_entries.sort(key=lambda item: (item[0], item[1]))
        kept_entries = kept_entries[-SLOT_IDEMPOTENCY_MAX_ENTRIES:]

    slot_keys.clear()
    for _, _, key, entry in kept_entries:
        slot_keys[key] = entry


def get_slot_idempotency_receipt(
    state: Mapping[str, Any],
    idempotency_key: str,
    *,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Ambil receipt idempotensi putaran slot bila masih aktif dalam TTL 7 hari."""
    if not isinstance(state, Mapping):
        raise WorkCoinPoolValidationError("state harus berupa mapping.")
    idem_key = _validate_non_empty_text(idempotency_key, "idempotency_key")
    slot_keys = state.get("slot_processed_idempotency_keys")
    if not isinstance(slot_keys, Mapping):
        return None
    entry = slot_keys.get(idem_key)
    if not isinstance(entry, Mapping):
        return None
    raw_ts = entry.get("recorded_at_wib") or entry.get("executed_at_wib")
    if raw_ts is not None:
        now_dt = _now_wib(now)
        cutoff = now_dt - timedelta(days=SLOT_IDEMPOTENCY_TTL_DAYS)
        try:
            recorded_dt = _parse_wib_timestamp(raw_ts, "recorded_at_wib")
        except WorkCoinPoolValidationError:
            return None
        if recorded_dt < cutoff:
            return None
    return copy.deepcopy(dict(entry))


def apply_slot_round_to_pool_state(
    state: Dict[str, Any],
    wager_coin: int,
    payout_coin: int,
    idempotency_key: Optional[str] = None,
    receipt_meta: Optional[Mapping[str, Any]] = None,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Terapkan satu putaran Slot Mini ke `state` Pool di memori (saat lock sudah dipegang)."""
    _assert_pool_invariants(state)
    wager = _require_strict_int(wager_coin, "wager_coin", min_val=1)
    payout = _require_strict_int(payout_coin, "payout_coin", min_val=0)
    idem_key = (
        _validate_non_empty_text(idempotency_key, "idempotency_key")
        if idempotency_key is not None
        else None
    )
    if receipt_meta is not None and not isinstance(receipt_meta, Mapping):
        raise WorkCoinPoolValidationError("receipt_meta harus berupa mapping atau None.")

    now_dt = _now_wib(now)
    if idem_key is not None:
        existing = get_slot_idempotency_receipt(state, idem_key, now=now_dt)
        if existing is not None:
            return {
                **existing,
                "idempotent_replay": True,
                "pool_invariant_delta": compute_pool_invariant_delta(state),
            }

    balance_before = state["balance_coin"]
    balance_after = balance_before + wager - payout
    if balance_after < 0:
        raise WorkCoinPoolInsufficientBalanceError(
            "Saldo Pool tidak mencukupi untuk menutup payout Slot Mini."
        )

    ts_wib = _format_wib_iso(now_dt, microseconds=True)
    state["balance_coin"] = balance_after
    state["total_wagers_in_coin"] += wager
    state["total_payouts_out_coin"] += payout

    receipt: Dict[str, Any] = {
        "idempotency_key": idem_key,
        "wager_coin": wager,
        "payout_coin": payout,
        "net_pool_delta_coin": wager - payout,
        "balance_before_coin": balance_before,
        "balance_after_coin": balance_after,
        "recorded_at_wib": ts_wib,
        "meta": copy.deepcopy(dict(receipt_meta)) if receipt_meta else {},
    }

    slot_keys = state["slot_processed_idempotency_keys"]
    if idem_key is not None:
        slot_keys[idem_key] = copy.deepcopy(receipt)
    _rotate_slot_idempotency_keys(slot_keys, now_dt=now_dt)

    recent_spins = state["recent_spins"]
    recent_spins.append({
        "idempotency_key": idem_key,
        "wager_coin": wager,
        "payout_coin": payout,
        "balance_after_coin": balance_after,
        "recorded_at_wib": ts_wib,
        "meta": _compact_recent_spin_meta(receipt_meta),
    })
    if len(recent_spins) > RECENT_SPINS_MAX_ENTRIES:
        del recent_spins[:-RECENT_SPINS_MAX_ENTRIES]

    _assert_pool_invariants(state)
    return {
        **copy.deepcopy(receipt),
        "idempotent_replay": False,
        "pool_invariant_delta": 0,
    }


# ═══════════════════════════════════════════════════════════════
# HELPER ATOMIK TRANSFER KAS BALAP WARNA <-> POOL UTAMA /WORK
# ═══════════════════════════════════════════════════════════════

def apply_race_pool_transfer_to_state(
    state: Dict[str, Any],
    delta_coin: int,
    actor: str,
    action: str,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Catat transfer kas utama /work <-> kas Balap Warna di memori (lock harus sudah dipegang)."""
    _assert_pool_invariants(state)
    delta = _require_strict_int(delta_coin, "delta_coin", allow_zero=False)
    clean_actor = _validate_non_empty_text(actor, "actor", max_len=64)
    if action not in ("top_up", "withdraw"):
        raise WorkCoinPoolValidationError("Aksi transfer kas Balap Warna tidak valid.")
    if action == "top_up" and delta >= 0:
        raise WorkCoinPoolValidationError("Top-Up ke Balap Warna harus mengurangi kas utama.")
    if action == "withdraw" and delta <= 0:
        raise WorkCoinPoolValidationError("Penarikan dari Balap Warna harus menambah kas utama.")

    balance_before = state["balance_coin"]
    balance_after = balance_before + delta
    if balance_after < 0:
        raise WorkCoinPoolInsufficientBalanceError("Saldo kas utama /work tidak mencukupi.")

    state["balance_coin"] = balance_after
    state["race_pool_transfer_net_coin"] = state.get("race_pool_transfer_net_coin", 0) - delta

    ts_wib = _format_wib_iso(_now_wib(now))
    receipt: Dict[str, Any] = {
        "action": action,
        "actor": clean_actor,
        "amount_coin": abs(delta),
        "delta_coin": delta,
        "balance_before_coin": balance_before,
        "balance_after_coin": balance_after,
        "executed_at_wib": ts_wib,
    }
    _append_audit_log(
        state,
        event="RACE_POOL_TOPUP" if action == "top_up" else "RACE_POOL_WITHDRAW",
        actor=clean_actor,
        timestamp_wib=ts_wib,
        details={
            "action": action,
            "amount_coin": abs(delta),
            "delta_coin": delta,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
        },
    )
    _assert_pool_invariants(state)
    return receipt


# ═══════════════════════════════════════════════════════════════
# HELPER ATOMIK TRANSFER KAS PERTAHANAN BENTENG <-> POOL UTAMA
# ═══════════════════════════════════════════════════════════════

def apply_shooter_pool_transfer_to_state(
    state: Dict[str, Any],
    delta_coin: int,
    actor: str,
    action: str,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Catat transfer kas utama /work <-> kas Pertahanan Benteng di memori (lock harus sudah dipegang)."""
    _assert_pool_invariants(state)
    delta = _require_strict_int(delta_coin, "delta_coin", allow_zero=False)
    clean_actor = _validate_non_empty_text(actor, "actor", max_len=64)
    if action == "top_up":
        norm_action = "topup"
    elif action in ("topup", "withdraw"):
        norm_action = action
    else:
        raise WorkCoinPoolValidationError("Aksi transfer kas Pertahanan Benteng tidak valid.")
    if norm_action == "topup" and delta >= 0:
        raise WorkCoinPoolValidationError("Top-Up ke Pertahanan Benteng harus mengurangi kas utama.")
    if norm_action == "withdraw" and delta <= 0:
        raise WorkCoinPoolValidationError("Penarikan dari Pertahanan Benteng harus menambah kas utama.")

    balance_before = state["balance_coin"]
    balance_after = balance_before + delta
    if balance_after < 0:
        raise WorkCoinPoolInsufficientBalanceError("Saldo kas utama /work tidak mencukupi.")

    state["balance_coin"] = balance_after
    state["shooter_pool_transfer_net_coin"] = state.get("shooter_pool_transfer_net_coin", 0) - delta

    ts_wib = _format_wib_iso(_now_wib(now))
    receipt: Dict[str, Any] = {
        "action": norm_action,
        "actor": clean_actor,
        "amount_coin": abs(delta),
        "delta_coin": delta,
        "balance_before_coin": balance_before,
        "balance_after_coin": balance_after,
        "executed_at_wib": ts_wib,
    }
    _append_audit_log(
        state,
        event="SHOOTER_POOL_TOPUP" if norm_action == "topup" else "SHOOTER_POOL_WITHDRAW",
        actor=clean_actor,
        timestamp_wib=ts_wib,
        details={
            "action": norm_action,
            "amount_coin": abs(delta),
            "delta_coin": delta,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
        },
    )
    _assert_pool_invariants(state)
    return receipt


# ═══════════════════════════════════════════════════════════════
# HELPER ATOMIK TRANSFER KAS MENARA TAKTIS <-> POOL UTAMA
# ═══════════════════════════════════════════════════════════════

def apply_tower_pool_transfer_to_state(
    state: Dict[str, Any],
    delta_coin: int,
    actor: str,
    action: str,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Catat transfer kas utama /work <-> kas Menara Taktis di memori (lock harus sudah dipegang)."""
    _assert_pool_invariants(state)
    delta = _require_strict_int(delta_coin, "delta_coin", allow_zero=False)
    clean_actor = _validate_non_empty_text(actor, "actor", max_len=64)
    if action == "top_up":
        norm_action = "topup"
    elif action in ("topup", "withdraw"):
        norm_action = action
    else:
        raise WorkCoinPoolValidationError("Aksi transfer kas Menara Taktis tidak valid.")
    if norm_action == "topup" and delta >= 0:
        raise WorkCoinPoolValidationError("Top-Up ke Menara Taktis harus mengurangi kas utama.")
    if norm_action == "withdraw" and delta <= 0:
        raise WorkCoinPoolValidationError("Penarikan dari Menara Taktis harus menambah kas utama.")

    balance_before = state["balance_coin"]
    balance_after = balance_before + delta
    if balance_after < 0:
        raise WorkCoinPoolInsufficientBalanceError("Saldo kas utama /work tidak mencukupi.")

    state["balance_coin"] = balance_after
    state["tower_pool_transfer_net_coin"] = state.get("tower_pool_transfer_net_coin", 0) - delta

    ts_wib = _format_wib_iso(_now_wib(now))
    receipt: Dict[str, Any] = {
        "action": norm_action,
        "actor": clean_actor,
        "amount_coin": abs(delta),
        "delta_coin": delta,
        "balance_before_coin": balance_before,
        "balance_after_coin": balance_after,
        "executed_at_wib": ts_wib,
    }
    _append_audit_log(
        state,
        event="TOWER_POOL_TOPUP" if norm_action == "topup" else "TOWER_POOL_WITHDRAW",
        actor=clean_actor,
        timestamp_wib=ts_wib,
        details={
            "action": norm_action,
            "amount_coin": abs(delta),
            "delta_coin": delta,
            "balance_before_coin": balance_before,
            "balance_after_coin": balance_after,
        },
    )
    _assert_pool_invariants(state)
    return receipt
