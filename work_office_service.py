"""work_office_service.py: Fondasi backend Tahap 1 untuk fitur /work/office (/workBaru).

Ruang lingkup Tahap 1 (tanpa mutasi uang/ledger dan tanpa UI):
- Konfigurasi default 7 tier, kuota karyawan umum & HRD terpisah, mode periode bayar,
  pajak payroll (simulasi), masa percobaan, dan bonus akurasi maksimal.
- State machine lamaran & karyawan:
  APPLIED, TEST_FAILED, PENDING_HRD, PROBATION, PERMANENT, RESIGNED, TERMINATED.
- Generator tes masuk (3 soal acak) dan tugas shift harian (3 tugas acak) dengan
  kunci jawaban tersimpan eksklusif di server (tidak pernah dikirim ke payload).
- Persetujuan/penolakan HRD/admin, pembaruan konfigurasi fail-closed, dan hook
  penghapusan data karyawan (`remove_employee_data`) untuk menjaga slot kuota.
- Shift harian idempoten (1 shift selesai per hari kalender WIB UTC+7 per worker),
  penilaian akurasi, estimasi slip gaji/pajak (`payout_status="PENDING_PHASE2"`),
  serta promosi otomatis PROBATION -> PERMANENT.
- Audit log internal dengan timestamp WIB (`+07:00`) dan penyimpanan atomik
  menggunakan cross-process file lock terpisah (`work_office.json.lock`).

Tidak menyentuh `bank_ledger.json`, `treasury`, `bank_users.json`, maupun
`work_profiles.json`.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
from datetime import datetime, timedelta, timezone
import json
import math
import os
import random
import secrets
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid

import config
from file_lock import get_process_file_lock, write_json_atomic
from numeric_input import parse_whole_number


# ═══════════════════════════════════════════════════════════════
# KONSTANTA & SKEMA
# ═══════════════════════════════════════════════════════════════

SCHEMA_VERSION = 1
WIB_TZ = timezone(timedelta(hours=7))

WORK_OFFICE_FILENAME = "work_office.json"
WORK_OFFICE_LOCK_FILENAME = "work_office.json.lock"

DATA_FOLDER = config.DATA_FOLDER
WORK_OFFICE_PATH = os.path.join(DATA_FOLDER, WORK_OFFICE_FILENAME)
_DEFAULT_WORK_OFFICE_PATH = WORK_OFFICE_PATH

STATUS_APPLIED = "APPLIED"
STATUS_TEST_FAILED = "TEST_FAILED"
STATUS_PENDING_HRD = "PENDING_HRD"
STATUS_PROBATION = "PROBATION"
STATUS_PERMANENT = "PERMANENT"
STATUS_RESIGNED = "RESIGNED"
STATUS_TERMINATED = "TERMINATED"

ALL_EMPLOYEE_STATUSES = frozenset({
    STATUS_APPLIED,
    STATUS_TEST_FAILED,
    STATUS_PENDING_HRD,
    STATUS_PROBATION,
    STATUS_PERMANENT,
    STATUS_RESIGNED,
    STATUS_TERMINATED,
})
ACTIVE_EMPLOYMENT_STATUSES = frozenset({STATUS_PROBATION, STATUS_PERMANENT})
ACTIVE_PROFILE_STATUSES = frozenset({
    STATUS_APPLIED,
    STATUS_PENDING_HRD,
    STATUS_PROBATION,
    STATUS_PERMANENT,
})

SHIFT_STATUS_IN_PROGRESS = "IN_PROGRESS"
SHIFT_STATUS_COMPLETED = "COMPLETED"

PAY_PERIOD_MODES: Tuple[str, ...] = ("daily", "weekly", "monthly")
PAYOUT_STATUS_PENDING_PHASE2 = "PENDING_PHASE2"
PAYOUT_STATUS_PAID = "PAID"
PAYOUT_STATUS_DEBUG_SKIPPED = "DEBUG_SKIPPED"
MAX_DEBUG_SIMULATED_SHIFTS = 500

PROMOTION_STATUS_NONE = "NONE"
PROMOTION_STATUS_ELIGIBLE = "ELIGIBLE"
PROMOTION_STATUS_EXAM_IN_PROGRESS = "EXAM_IN_PROGRESS"
PROMOTION_STATUS_COOLDOWN = "COOLDOWN"
PROMOTION_STATUS_PENDING_HRD_APPROVAL = "PENDING_HRD_APPROVAL"

ALL_PROMOTION_STATUSES = frozenset({
    PROMOTION_STATUS_NONE,
    PROMOTION_STATUS_ELIGIBLE,
    PROMOTION_STATUS_EXAM_IN_PROGRESS,
    PROMOTION_STATUS_COOLDOWN,
    PROMOTION_STATUS_PENDING_HRD_APPROVAL,
})

MIN_PROMOTION_COOLDOWN_DAYS = 1
MAX_PROMOTION_COOLDOWN_DAYS = 30
MAX_PROMOTION_MIN_SHIFTS = 10_000
MAX_PROMOTION_REQUIRED_EXAMS = 3

MIN_VAULT_DEFENSE_STAGES = 1
MAX_VAULT_DEFENSE_STAGES = 6
DEFAULT_VAULT_DEFENSE_JUNIOR_STAGES = 2
DEFAULT_VAULT_DEFENSE_SENIOR_STAGES = 3

DEFAULT_PROMOTION_RULES: Dict[str, Dict[str, Any]] = {
    "junior_1": {
        "target_tier": "junior_2",
        "min_shifts_completed": 10,
        "min_avg_accuracy_pct": 70,
        "required_exams": 1,
        "manual_admin_only": False,
    },
    "junior_2": {
        "target_tier": "junior_3",
        "min_shifts_completed": 20,
        "min_avg_accuracy_pct": 75,
        "required_exams": 1,
        "manual_admin_only": False,
    },
    "junior_3": {
        "target_tier": "senior_1",
        "min_shifts_completed": 35,
        "min_avg_accuracy_pct": 80,
        "required_exams": 2,
        "manual_admin_only": False,
    },
    "senior_1": {
        "target_tier": "senior_2",
        "min_shifts_completed": 50,
        "min_avg_accuracy_pct": 82,
        "required_exams": 2,
        "manual_admin_only": False,
    },
    "senior_2": {
        "target_tier": "senior_3",
        "min_shifts_completed": 70,
        "min_avg_accuracy_pct": 85,
        "required_exams": 2,
        "manual_admin_only": False,
    },
    "senior_3": {
        "target_tier": "hrd",
        "min_shifts_completed": 0,
        "min_avg_accuracy_pct": 0,
        "required_exams": 0,
        "manual_admin_only": True,
    },
}

ENTRANCE_TEST_QUESTION_COUNT = 3
ENTRANCE_TEST_PASS_MIN = 2
DAILY_SHIFT_TASK_COUNT = 3

VALID_OPTION_KEYS: Tuple[str, ...] = ("A", "B", "C", "D")

ROLE_GROUP_REGULAR = "regular"
ROLE_GROUP_HRD = "hrd"

MAX_REGULAR_QUOTA_LIMIT = 10_000
MAX_HRD_QUOTA_LIMIT = 1_000
MAX_TAX_PCT = 50
MAX_PROBATION_SHIFTS = 30
MAX_ACCURACY_BONUS_PCT = 100
MAX_WORKER_ID_LEN = 64
MAX_ACTOR_LEN = 64
MAX_REASON_LEN = 300
MAX_AUDIT_LOG_ENTRIES = 5_000

DEFAULT_OFFICE_CONFIG: Dict[str, Any] = {
    "max_regular_quota": 5,
    "max_hrd_quota": 1,
    "pay_period_mode": "daily",
    "payroll_tax_pct": 10,
    "probation_shifts_required": 3,
    "open_application_tiers": ["junior_1"],
    "max_accuracy_bonus_pct": 20,
    "hrd_slot_locked": True,
    "promotion_cooldown_days": 2,
    "vault_defense_junior_stages": DEFAULT_VAULT_DEFENSE_JUNIOR_STAGES,
    "vault_defense_senior_stages": DEFAULT_VAULT_DEFENSE_SENIOR_STAGES,
    "debug_mode_enabled": False,
    "promotion_rules": copy.deepcopy(DEFAULT_PROMOTION_RULES),
    "tiers": {
        "junior_1": {
            "label": "Junior 1",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 35_000,
            "max_salary_rp": 165_000,
            "daily_salary_rp": 35_000,
        },
        "junior_2": {
            "label": "Junior 2",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 200_000,
            "max_salary_rp": 330_000,
            "daily_salary_rp": 200_000,
        },
        "junior_3": {
            "label": "Junior 3",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 365_000,
            "max_salary_rp": 465_000,
            "daily_salary_rp": 365_000,
        },
        "senior_1": {
            "label": "Senior 1",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 565_000,
            "max_salary_rp": 730_000,
            "daily_salary_rp": 565_000,
        },
        "senior_2": {
            "label": "Senior 2",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 765_000,
            "max_salary_rp": 835_000,
            "daily_salary_rp": 765_000,
        },
        "senior_3": {
            "label": "Senior 3",
            "role_group": ROLE_GROUP_REGULAR,
            "min_salary_rp": 865_000,
            "max_salary_rp": 965_000,
            "daily_salary_rp": 865_000,
        },
        "hrd": {
            "label": "HRD",
            "role_group": ROLE_GROUP_HRD,
            "min_salary_rp": 1_165_000,
            "max_salary_rp": 1_335_000,
            "daily_salary_rp": 1_165_000,
        },
    },
}

_LEGACY_REQUIRED_CONFIG_KEYS = frozenset({
    "max_regular_quota",
    "max_hrd_quota",
    "pay_period_mode",
    "payroll_tax_pct",
    "probation_shifts_required",
    "open_application_tiers",
    "max_accuracy_bonus_pct",
    "tiers",
})

_ALLOWED_CONFIG_KEYS = _LEGACY_REQUIRED_CONFIG_KEYS | frozenset({
    "hrd_slot_locked",
    "promotion_cooldown_days",
    "promotion_rules",
    "vault_defense_junior_stages",
    "vault_defense_senior_stages",
})

_ALLOWED_PROMOTION_RULE_KEYS = frozenset({
    "target_tier",
    "min_shifts_completed",
    "min_avg_accuracy_pct",
    "required_exams",
    "manual_admin_only",
})

_ALLOWED_TIER_UPDATE_KEYS = frozenset({
    "daily_salary_rp",
    "min_salary_rp",
    "max_salary_rp",
})

_REQUIRED_STORE_KEYS = frozenset({
    "version",
    "config",
    "employees",
    "shifts",
    "audit_log",
})


# ═══════════════════════════════════════════════════════════════
# EXCEPTION HIERARCHY
# ═══════════════════════════════════════════════════════════════

class WorkOfficeError(ValueError):
    """Error dasar modul /work/office."""


class WorkOfficeValidationError(WorkOfficeError):
    """Input atau konfigurasi tidak valid (fail-closed)."""


class WorkOfficeQuotaError(WorkOfficeError):
    """Kuota karyawan reguler atau HRD sudah penuh."""


class WorkOfficeStateError(WorkOfficeError):
    """Transisi status, cooldown, atau idempotensi ditolak."""


class WorkOfficeInsufficientCashError(WorkOfficeStateError):
    """Kas perusahaan tidak mencukupi untuk memulai shift baru atau membayar gaji."""


class WorkOfficeAntiCheatError(WorkOfficeStateError):
    """Permintaan ujian promosi ditolak karena pelanggaran anti-cheat server-side."""


class WorkOfficeDebugDisabledError(WorkOfficeStateError):
    """Mode testing/debug sedang nonaktif (fail-closed)."""


class WorkOfficeStorageError(RuntimeError):
    """File state rusak atau tidak memenuhi kontrak skema."""


# ═══════════════════════════════════════════════════════════════
# UTILITAS WAKTU WIB & VALIDASI
# ═══════════════════════════════════════════════════════════════

def _now_wib(now: Optional[datetime] = None) -> datetime:
    """Kembalikan datetime berzona waktu WIB (UTC+7).

    Datetime naive diperlakukan sebagai WIB agar injeksi jam tes bersifat
    eksplisit dan deterministik; datetime aware dikonversi ke WIB.
    """
    if now is None:
        return datetime.now(WIB_TZ)
    if not isinstance(now, datetime):
        raise WorkOfficeValidationError("Parameter now harus berupa objek datetime.")
    if now.tzinfo is None:
        return now.replace(tzinfo=WIB_TZ)
    return now.astimezone(WIB_TZ)


def _format_wib_iso(dt: datetime) -> str:
    return dt.astimezone(WIB_TZ).isoformat(timespec="seconds")


def _format_wib_date(dt: datetime) -> str:
    return dt.astimezone(WIB_TZ).strftime("%Y-%m-%d")


def _validate_text_identifier(value: Any, field_name: str, max_len: int) -> str:
    if type(value) is not str:
        raise WorkOfficeValidationError(f"{field_name} harus berupa string.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        raise WorkOfficeValidationError(f"{field_name} wajib diisi (1..{max_len} karakter).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise WorkOfficeValidationError(f"{field_name} tidak boleh mengandung karakter kontrol.")
    return cleaned


def _validate_strict_int(value: Any, field_name: str, min_val: int, max_val: int) -> int:
    if isinstance(value, (bool, float)):
        raise WorkOfficeValidationError(f"{field_name} harus berupa bilangan bulat murni.")
    try:
        parsed = parse_whole_number(value)
    except ValueError as exc:
        raise WorkOfficeValidationError(f"{field_name} harus berupa bilangan bulat valid.") from exc
    if parsed < min_val or parsed > max_val:
        raise WorkOfficeValidationError(f"{field_name} harus berada pada rentang {min_val}..{max_val}.")
    return parsed


def _reject_json_constant(token: str) -> None:
    raise WorkOfficeStorageError(f"Konstanta JSON tidak valid terdeteksi: {token}")


# ═══════════════════════════════════════════════════════════════
# PATH, LOCKING & PENYIMPANAN ATOMIK
# ═══════════════════════════════════════════════════════════════

def _resolve_office_path(data_folder: Optional[os.PathLike | str] = None) -> str:
    if data_folder is not None:
        return os.path.join(str(data_folder), WORK_OFFICE_FILENAME)
    if WORK_OFFICE_PATH != _DEFAULT_WORK_OFFICE_PATH:
        return WORK_OFFICE_PATH
    return os.path.join(DATA_FOLDER, WORK_OFFICE_FILENAME)


def _resolve_lock_path(data_folder: Optional[os.PathLike | str] = None) -> str:
    return f"{_resolve_office_path(data_folder)}.lock"


def _default_store() -> Dict[str, Any]:
    return {
        "version": SCHEMA_VERSION,
        "config": copy.deepcopy(DEFAULT_OFFICE_CONFIG),
        "employees": {},
        "shifts": {},
        "audit_log": [],
    }


def _validate_promotion_rules(rules: Any, tiers: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    if not isinstance(rules, Mapping) or not rules:
        raise WorkOfficeValidationError("promotion_rules harus berupa dict non-kosong.")
    validated: Dict[str, Dict[str, Any]] = {}
    for src_tier, raw_rule in rules.items():
        if type(src_tier) is not str or src_tier not in tiers:
            raise WorkOfficeValidationError(f"Tier sumber promosi '{src_tier}' tidak dikenal.")
        if not isinstance(raw_rule, Mapping):
            raise WorkOfficeValidationError(f"Aturan promosi '{src_tier}' harus berupa objek.")
        unknown_keys = set(raw_rule.keys()) - _ALLOWED_PROMOTION_RULE_KEYS
        if unknown_keys:
            raise WorkOfficeValidationError(
                f"Field aturan promosi '{src_tier}' tidak dikenal: {', '.join(sorted(map(str, unknown_keys)))}"
            )
        target_tier = raw_rule.get("target_tier")
        if type(target_tier) is not str or target_tier not in tiers:
            raise WorkOfficeValidationError(
                f"target_tier aturan promosi '{src_tier}' tidak dikenal."
            )
        if target_tier == src_tier:
            raise WorkOfficeValidationError(
                f"target_tier aturan promosi '{src_tier}' tidak boleh sama dengan tier sumber."
            )
        min_shifts = _validate_strict_int(
            raw_rule.get("min_shifts_completed", 0),
            f"promotion_rules.{src_tier}.min_shifts_completed",
            0,
            MAX_PROMOTION_MIN_SHIFTS,
        )
        min_acc = _validate_strict_int(
            raw_rule.get("min_avg_accuracy_pct", 0),
            f"promotion_rules.{src_tier}.min_avg_accuracy_pct",
            0,
            100,
        )
        manual_only = raw_rule.get("manual_admin_only", False)
        if type(manual_only) is not bool:
            raise WorkOfficeValidationError(
                f"promotion_rules.{src_tier}.manual_admin_only harus berupa boolean."
            )
        required_exams = _validate_strict_int(
            raw_rule.get("required_exams", 0 if manual_only else 1),
            f"promotion_rules.{src_tier}.required_exams",
            0,
            MAX_PROMOTION_REQUIRED_EXAMS,
        )
        target_group = tiers[target_tier].get("role_group")
        if target_group == ROLE_GROUP_HRD:
            if not manual_only or required_exams != 0:
                raise WorkOfficeValidationError(
                    f"Promosi menuju tier HRD ('{src_tier}' -> '{target_tier}') wajib manual_admin_only=True dan required_exams=0."
                )
        elif not manual_only and required_exams < 1:
            raise WorkOfficeValidationError(
                f"promotion_rules.{src_tier}.required_exams minimal 1 untuk promosi ujian."
            )
        validated[src_tier] = {
            "target_tier": target_tier,
            "min_shifts_completed": min_shifts,
            "min_avg_accuracy_pct": min_acc,
            "required_exams": required_exams,
            "manual_admin_only": manual_only,
        }
    return validated


def _validate_loaded_config(cfg: Any) -> Dict[str, Any]:
    if not isinstance(cfg, dict):
        raise WorkOfficeStorageError("Struktur config work_office.json tidak valid.")
    for req_key in _LEGACY_REQUIRED_CONFIG_KEYS:
        if req_key not in cfg:
            raise WorkOfficeStorageError(f"Field config '{req_key}' hilang.")
    try:
        _validate_strict_int(cfg["max_regular_quota"], "max_regular_quota", 0, MAX_REGULAR_QUOTA_LIMIT)
        _validate_strict_int(cfg["max_hrd_quota"], "max_hrd_quota", 0, MAX_HRD_QUOTA_LIMIT)
        if cfg["pay_period_mode"] not in PAY_PERIOD_MODES:
            raise WorkOfficeValidationError("pay_period_mode tidak valid.")
        _validate_strict_int(cfg["payroll_tax_pct"], "payroll_tax_pct", 0, MAX_TAX_PCT)
        _validate_strict_int(
            cfg["probation_shifts_required"],
            "probation_shifts_required",
            1,
            MAX_PROBATION_SHIFTS,
        )
        _validate_strict_int(
            cfg["max_accuracy_bonus_pct"],
            "max_accuracy_bonus_pct",
            0,
            MAX_ACCURACY_BONUS_PCT,
        )
        tiers = cfg["tiers"]
        if not isinstance(tiers, dict) or not tiers:
            raise WorkOfficeValidationError("tiers tidak valid.")
        for tid, tcfg in tiers.items():
            if type(tid) is not str or not isinstance(tcfg, dict):
                raise WorkOfficeValidationError("Entri tier tidak valid.")
            if tcfg.get("role_group") not in (ROLE_GROUP_REGULAR, ROLE_GROUP_HRD):
                raise WorkOfficeValidationError(f"role_group tier '{tid}' tidak valid.")
            min_s = _validate_strict_int(tcfg.get("min_salary_rp"), f"{tid}.min_salary_rp", 1, 1_000_000_000)
            max_s = _validate_strict_int(tcfg.get("max_salary_rp"), f"{tid}.max_salary_rp", 1, 1_000_000_000)
            day_s = _validate_strict_int(tcfg.get("daily_salary_rp"), f"{tid}.daily_salary_rp", 1, 1_000_000_000)
            if not (min_s <= day_s <= max_s):
                raise WorkOfficeValidationError(f"Rentang gaji tier '{tid}' tidak konsisten.")
        open_tiers = cfg["open_application_tiers"]
        if not isinstance(open_tiers, list) or not open_tiers:
            raise WorkOfficeValidationError("open_application_tiers tidak valid.")
        if any(type(t) is not str or t not in tiers for t in open_tiers):
            raise WorkOfficeValidationError("open_application_tiers memuat tier tidak dikenal.")

        # Field Tahap 4A (backward-compatible default jika belum ada di JSON lama)
        if "hrd_slot_locked" not in cfg:
            cfg["hrd_slot_locked"] = True
        elif type(cfg["hrd_slot_locked"]) is not bool:
            raise WorkOfficeValidationError("hrd_slot_locked harus berupa boolean.")

        if "promotion_cooldown_days" not in cfg:
            cfg["promotion_cooldown_days"] = 2
        else:
            cfg["promotion_cooldown_days"] = _validate_strict_int(
                cfg["promotion_cooldown_days"],
                "promotion_cooldown_days",
                MIN_PROMOTION_COOLDOWN_DAYS,
                MAX_PROMOTION_COOLDOWN_DAYS,
            )

        if "promotion_rules" not in cfg:
            cfg["promotion_rules"] = copy.deepcopy(DEFAULT_PROMOTION_RULES)
        else:
            cfg["promotion_rules"] = _validate_promotion_rules(cfg["promotion_rules"], tiers)

        # Field Mode Testing / Debug Khusus Admin (backward-compatible default: False)
        if "debug_mode_enabled" not in cfg:
            cfg["debug_mode_enabled"] = False
        elif type(cfg["debug_mode_enabled"]) is not bool:
            raise WorkOfficeValidationError("debug_mode_enabled harus berupa boolean.")

        # Field jumlah stage Vault Defense (backward-compatible default: junior=2, senior=3)
        if "vault_defense_junior_stages" not in cfg:
            cfg["vault_defense_junior_stages"] = DEFAULT_VAULT_DEFENSE_JUNIOR_STAGES
        else:
            cfg["vault_defense_junior_stages"] = _validate_strict_int(
                cfg["vault_defense_junior_stages"],
                "vault_defense_junior_stages",
                MIN_VAULT_DEFENSE_STAGES,
                MAX_VAULT_DEFENSE_STAGES,
            )

        if "vault_defense_senior_stages" not in cfg:
            cfg["vault_defense_senior_stages"] = DEFAULT_VAULT_DEFENSE_SENIOR_STAGES
        else:
            cfg["vault_defense_senior_stages"] = _validate_strict_int(
                cfg["vault_defense_senior_stages"],
                "vault_defense_senior_stages",
                MIN_VAULT_DEFENSE_STAGES,
                MAX_VAULT_DEFENSE_STAGES,
            )
    except WorkOfficeValidationError as exc:
        raise WorkOfficeStorageError(str(exc)) from exc
    return cfg


def _validate_loaded_store(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise WorkOfficeStorageError("Root work_office.json harus berupa objek JSON.")
    if not _REQUIRED_STORE_KEYS.issubset(data.keys()):
        raise WorkOfficeStorageError("Struktur root work_office.json tidak lengkap.")
    if type(data.get("version")) is not int or data["version"] != SCHEMA_VERSION:
        raise WorkOfficeStorageError("Versi skema work_office.json tidak didukung.")
    _validate_loaded_config(data.get("config"))
    if not isinstance(data.get("employees"), dict):
        raise WorkOfficeStorageError("Field employees harus berupa objek JSON.")
    if not isinstance(data.get("shifts"), dict):
        raise WorkOfficeStorageError("Field shifts harus berupa objek JSON.")
    if not isinstance(data.get("audit_log"), list):
        raise WorkOfficeStorageError("Field audit_log harus berupa array JSON.")
    return data


def _load_unlocked(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh, parse_constant=_reject_json_constant)
    except (FileNotFoundError, WorkOfficeStorageError):
        raise
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise WorkOfficeStorageError(f"Gagal membaca work_office.json: {type(exc).__name__}") from exc
    return _validate_loaded_store(raw)


def _load_or_init_unlocked(path: str) -> Dict[str, Any]:
    try:
        return _load_unlocked(path)
    except FileNotFoundError:
        state = _default_store()
        write_json_atomic(path, state)
        return state


def _save_unlocked(path: str, state: Dict[str, Any]) -> None:
    write_json_atomic(path, state)


def _append_audit(
    state: Dict[str, Any],
    *,
    event: str,
    actor: str,
    now_dt: datetime,
    worker_id: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    entry: Dict[str, Any] = {
        "id": f"AUD-{uuid.uuid4().hex[:12].upper()}",
        "event": event,
        "actor": actor,
        "worker_id": worker_id,
        "timestamp_wib": _format_wib_iso(now_dt),
        "date_wib": _format_wib_date(now_dt),
        "details": copy.deepcopy(details) if details else {},
    }
    log = state["audit_log"]
    log.append(entry)
    if len(log) > MAX_AUDIT_LOG_ENTRIES:
        del log[:-MAX_AUDIT_LOG_ENTRIES]


# ═══════════════════════════════════════════════════════════════
# KUOTA & SANITASI
# ═══════════════════════════════════════════════════════════════

def _tier_role_group(cfg: Dict[str, Any], tier_id: str) -> str:
    tier_cfg = cfg["tiers"].get(tier_id)
    if tier_cfg is None:
        raise WorkOfficeValidationError(f"Tier '{tier_id}' tidak dikenal.")
    return str(tier_cfg["role_group"])


def _employee_effective_tier(emp: Dict[str, Any]) -> str:
    return str(emp.get("tier_id") or emp.get("applied_tier_id") or "junior_1")


def _compute_quota_status(state: Dict[str, Any], *, exclude_worker_id: Optional[str] = None) -> Dict[str, Dict[str, int]]:
    cfg = state["config"]
    regular_used = 0
    hrd_used = 0
    for wid, emp in state["employees"].items():
        if exclude_worker_id is not None and wid == exclude_worker_id:
            continue
        if emp.get("status") not in ACTIVE_PROFILE_STATUSES:
            continue
        eff_tier = _employee_effective_tier(emp)
        group = cfg["tiers"].get(eff_tier, {}).get("role_group", ROLE_GROUP_REGULAR)
        if group == ROLE_GROUP_HRD:
            hrd_used += 1
        else:
            regular_used += 1

    max_regular = int(cfg["max_regular_quota"])
    max_hrd = int(cfg["max_hrd_quota"])
    return {
        ROLE_GROUP_REGULAR: {
            "used": regular_used,
            "max": max_regular,
            "remaining": max(0, max_regular - regular_used),
        },
        ROLE_GROUP_HRD: {
            "used": hrd_used,
            "max": max_hrd,
            "remaining": max(0, max_hrd - hrd_used),
        },
    }


def _check_quota_or_raise(state: Dict[str, Any], role_group: str, *, exclude_worker_id: Optional[str] = None) -> None:
    quota = _compute_quota_status(state, exclude_worker_id=exclude_worker_id)
    bucket = quota[role_group]
    if bucket["used"] >= bucket["max"]:
        label = "HRD" if role_group == ROLE_GROUP_HRD else "karyawan umum"
        raise WorkOfficeQuotaError(
            f"Kuota {label} sudah penuh ({bucket['used']}/{bucket['max']})."
        )


def _sanitize_question(item: Mapping[str, Any]) -> Dict[str, Any]:
    """Salin soal/tugas tanpa kunci jawaban."""
    return {
        "id": item["id"],
        "category": item["category"],
        "prompt": item["prompt"],
        "options": [{"key": opt["key"], "label": opt["label"]} for opt in item["options"]],
    }


def _sanitize_entrance_test(test_data: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(test_data, Mapping):
        return None
    sanitized: Dict[str, Any] = {
        "test_id": test_data.get("test_id"),
        "created_at_wib": test_data.get("created_at_wib"),
        "submitted_at_wib": test_data.get("submitted_at_wib"),
        "graded": bool(test_data.get("graded", False)),
        "passed": test_data.get("passed"),
        "correct_count": test_data.get("correct_count"),
        "total_questions": len(test_data.get("questions", [])),
        "questions": [_sanitize_question(q) for q in test_data.get("questions", [])],
    }
    return sanitized


def _ensure_employee_promotion_fields(emp: Dict[str, Any]) -> None:
    if emp.get("promotion_status") not in ALL_PROMOTION_STATUSES:
        emp["promotion_status"] = PROMOTION_STATUS_NONE
    emp.setdefault("promotion_target_tier", None)
    emp.setdefault("promotion_cooldown_until", None)
    emp.setdefault("promotion_exam", None)


def _sanitize_promotion_exam(exam_data: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(exam_data, Mapping):
        return None
    import work_office_promotion as _wopromo

    return _wopromo.sanitize_promotion_exam(exam_data)


def _sanitize_employee(emp: Mapping[str, Any]) -> Dict[str, Any]:
    promo_status = emp.get("promotion_status")
    if promo_status not in ALL_PROMOTION_STATUSES:
        promo_status = PROMOTION_STATUS_NONE
    return {
        "worker_id": emp["worker_id"],
        "status": emp["status"],
        "applied_tier_id": emp["applied_tier_id"],
        "tier_id": emp.get("tier_id"),
        "role_group": emp.get("role_group"),
        "daily_salary_rp": emp.get("daily_salary_rp"),
        "probation_shifts_done": int(emp.get("probation_shifts_done", 0)),
        "total_shifts_completed": int(emp.get("total_shifts_completed", 0)),
        "applied_at_wib": emp.get("applied_at_wib"),
        "cooldown_until_wib": emp.get("cooldown_until_wib"),
        "approved_by": emp.get("approved_by"),
        "approved_at_wib": emp.get("approved_at_wib"),
        "rejected_by": emp.get("rejected_by"),
        "rejected_at_wib": emp.get("rejected_at_wib"),
        "rejection_reason": emp.get("rejection_reason"),
        "promoted_to_permanent_at_wib": emp.get("promoted_to_permanent_at_wib"),
        "last_completed_shift_date_wib": emp.get("last_completed_shift_date_wib"),
        "entrance_test": _sanitize_entrance_test(emp.get("entrance_test")),
        "promotion_status": promo_status,
        "promotion_target_tier": emp.get("promotion_target_tier"),
        "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
        "promotion_exam": _sanitize_promotion_exam(emp.get("promotion_exam")),
    }


def _sanitize_shift(shift: Mapping[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "shift_id": shift["shift_id"],
        "worker_id": shift["worker_id"],
        "shift_date_wib": shift["shift_date_wib"],
        "status": shift["status"],
        "started_at_wib": shift["started_at_wib"],
        "completed_at_wib": shift.get("completed_at_wib"),
        "tasks": [_sanitize_question(t) for t in shift.get("tasks", [])],
        "correct_count": shift.get("correct_count"),
        "total_tasks": len(shift.get("tasks", [])),
        "accuracy_score": shift.get("accuracy_score"),
        "payroll_estimate": copy.deepcopy(shift.get("payroll_estimate")),
    }
    if shift.get("debug_reset_released") is True:
        out["debug_reset_released"] = True
        out["debug_reset_released_at_wib"] = shift.get("debug_reset_released_at_wib")
    return out


# ═══════════════════════════════════════════════════════════════
# GENERATOR SOAL TES MASUK & TUGAS SHIFT (SIMULASI KANTOR)
# ═══════════════════════════════════════════════════════════════

def _build_shuffled_options(
    correct_label: str,
    distractors: Sequence[str],
    rng: Any,
) -> Tuple[List[Dict[str, str]], str]:
    choices: List[Tuple[str, bool]] = [(correct_label, True)]
    seen = {correct_label}
    for d in distractors:
        if d not in seen:
            choices.append((d, False))
            seen.add(d)
        if len(choices) == 4:
            break
    rng.shuffle(choices)
    options: List[Dict[str, str]] = []
    correct_key = "A"
    for key, (label, is_correct) in zip(VALID_OPTION_KEYS, choices):
        options.append({"key": key, "label": label})
        if is_correct:
            correct_key = key
    return options, correct_key


def _fmt_rp(amount: int) -> str:
    return f"Rp {amount:,}".replace(",", ".")


def _gen_report_discrepancy(q_id: str, rng: Any) -> Dict[str, Any]:
    recorded = rng.randint(15, 95) * 10_000
    diff = rng.randint(2, 18) * 10_000
    sign = rng.choice((-1, 1))
    actual = recorded + sign * diff
    if actual <= 0:
        actual = recorded + diff
    selisih = abs(actual - recorded)
    direction = "kurang catat" if actual > recorded else "lebih catat"
    correct_label = f"{direction.capitalize()} {_fmt_rp(selisih)}"
    opposite = "lebih catat" if actual > recorded else "kurang catat"
    distractors = [
        f"{opposite.capitalize()} {_fmt_rp(selisih)}",
        f"{direction.capitalize()} {_fmt_rp(selisih + 10_000)}",
        f"{direction.capitalize()} {_fmt_rp(max(10_000, selisih - 10_000))}",
    ]
    options, correct_key = _build_shuffled_options(correct_label, distractors, rng)
    prompt = (
        f"Laporan harian mencatat pemasukan {_fmt_rp(recorded)}, sedangkan mutasi riil "
        f"sebesar {_fmt_rp(actual)}. Berapa selisih pencatatan laporan tersebut?"
    )
    return {
        "id": q_id,
        "category": "report_discrepancy",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_invoice_verification(q_id: str, rng: Any) -> Dict[str, Any]:
    qty = rng.randint(3, 12)
    unit_price = rng.randint(5, 25) * 5_000
    subtotal = qty * unit_price
    admin_fee = rng.choice((5_000, 10_000, 15_000, 20_000))
    total = subtotal + admin_fee
    inv_code = f"INV-{rng.randint(100, 999)}"
    correct_label = _fmt_rp(total)
    distractors = [
        _fmt_rp(subtotal),
        _fmt_rp(total + unit_price),
        _fmt_rp(max(5_000, total - admin_fee // 2 if admin_fee > 5_000 else total + 5_000)),
    ]
    options, correct_key = _build_shuffled_options(correct_label, distractors, rng)
    prompt = (
        f"Verifikasi {inv_code}: {qty} unit perlengkapan kantor @ {_fmt_rp(unit_price)} "
        f"ditambah biaya administrasi {_fmt_rp(admin_fee)}. Berapa total tagihan yang benar?"
    )
    return {
        "id": q_id,
        "category": "invoice_verification",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_priority_triage(q_id: str, rng: Any) -> Dict[str, Any]:
    scenarios = [
        (
            "Ada 3 tugas masuk pukul 09.00 WIB: (1) Laporan audit darurat batas 10.00 WIB, "
            "(2) Perapihan arsip bulan depan, (3) Pemesanan ATK rutin. Mana yang harus diprioritaskan pertama?",
            "Laporan audit darurat batas 10.00 WIB",
            [
                "Perapihan arsip bulan depan",
                "Pemesanan ATK rutin",
                "Menunggu jam istirahat siang dulu",
            ],
        ),
        (
            "Terdapat 3 antrean: (1) Koreksi salah nominal gaji batas hari ini, "
            "(2) Desain ulang template memo internal, (3) Rangkuman berita mingguan. "
            "Urutan tindakan paling tepat untuk dikerjakan pertama adalah?",
            "Koreksi salah nominal gaji batas hari ini",
            [
                "Desain ulang template memo internal",
                "Rangkuman berita mingguan",
                "Menunda semuanya hingga besok pagi",
            ],
        ),
        (
            "Divisi operasional menerima: (1) Pengingat pembaruan kalender triwulan depan, "
            "(2) Keluhan invoice ganda dari klien yang menunggu konfirmasi hari ini, "
            "(3) Inventaris kursi ruang rapat. Mana prioritas tertinggi?",
            "Keluhan invoice ganda dari klien yang menunggu konfirmasi hari ini",
            [
                "Pengingat pembaruan kalender triwulan depan",
                "Inventaris kursi ruang rapat",
                "Mengarsipkan keluhan tanpa verifikasi",
            ],
        ),
    ]
    prompt, correct_label, distractors = rng.choice(scenarios)
    options, correct_key = _build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "priority_triage",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_budget_reconciliation(q_id: str, rng: Any) -> Dict[str, Any]:
    budget = rng.randint(20, 60) * 50_000
    exp_a = rng.randint(3, 10) * 50_000
    exp_b = rng.randint(2, 8) * 50_000
    remaining = budget - exp_a - exp_b
    correct_label = _fmt_rp(remaining)
    distractors = [
        _fmt_rp(budget - exp_a),
        _fmt_rp(budget - exp_b),
        _fmt_rp(remaining + 50_000),
    ]
    options, correct_key = _build_shuffled_options(correct_label, distractors, rng)
    prompt = (
        f"Anggaran operasional divisi {_fmt_rp(budget)}. Pengeluaran tercatat: "
        f"logistik {_fmt_rp(exp_a)} dan rapat {_fmt_rp(exp_b)}. Berapa sisa anggaran?"
    )
    return {
        "id": q_id,
        "category": "budget_reconciliation",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_document_routing(q_id: str, rng: Any) -> Dict[str, Any]:
    cases = [
        (
            "Dokumen kontrak pelamar baru yang sudah lulus tes masuk harus diteruskan ke bagian mana?",
            "HRD untuk persetujuan dan penetapan masa percobaan",
            [
                "Divisi kebersihan untuk pengarsipan fisik",
                "Dihapus dari sistem setelah dibaca",
                "Dipublikasikan ke papan pengumuman umum",
            ],
        ),
        (
            "Formulir klaim lembur tanpa tanda tangan atasan langsung ditemukan saat rekap. "
            "Tindakan administrasi yang tepat adalah?",
            "Kembalikan ke pengaju untuk dilengkapi otorisasi atasan",
            [
                "Langsung tandatangani atas nama atasan",
                "Tambahkan nominal bonus acak agar rapi",
                "Abaikan dan arsipkan sebagai selesai",
            ],
        ),
        (
            "Terdapat dua revisi file laporan keuangan dengan tanggal berbeda. Versi mana yang dipakai untuk rekonsiliasi?",
            "Versi final terbaru yang sudah diverifikasi nomor dokumennya",
            [
                "Versi draf terlama tanpa tanda verifikasi",
                "Gabungan acak baris dari kedua file",
                "File dengan ukuran terkecil tanpa dicek",
            ],
        ),
    ]
    prompt, correct_label, distractors = rng.choice(cases)
    options, correct_key = _build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "document_routing",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


_QUESTION_GENERATORS = (
    _gen_report_discrepancy,
    _gen_invoice_verification,
    _gen_priority_triage,
    _gen_budget_reconciliation,
    _gen_document_routing,
)


def _generate_questions(
    *,
    count: int = 3,
    id_prefix: str = "q",
    rng: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    generator_rng = rng if rng is not None else secrets.SystemRandom()
    if count > len(_QUESTION_GENERATORS):
        chosen = [generator_rng.choice(_QUESTION_GENERATORS) for _ in range(count)]
    else:
        chosen = generator_rng.sample(list(_QUESTION_GENERATORS), count)
    return [
        gen(f"{id_prefix}_{idx}_{uuid.uuid4().hex[:6]}", generator_rng)
        for idx, gen in enumerate(chosen, start=1)
    ]


def _normalize_and_grade_answers(
    items: Sequence[Mapping[str, Any]],
    answers: Any,
) -> int:
    expected_ids = [str(item["id"]) for item in items]
    answer_map: Dict[str, str] = {}

    if isinstance(answers, Mapping):
        provided_keys = set(answers.keys())
        expected_set = set(expected_ids)
        if provided_keys != expected_set:
            raise WorkOfficeValidationError(
                "Daftar ID jawaban tidak cocok dengan soal/tugas yang diberikan."
            )
        for qid in expected_ids:
            val = answers[qid]
            if type(val) is not str:
                raise WorkOfficeValidationError("Setiap jawaban harus berupa string pilihan (A/B/C/D).")
            norm = val.strip().upper()
            if norm not in VALID_OPTION_KEYS:
                raise WorkOfficeValidationError(f"Pilihan jawaban tidak valid untuk {qid}.")
            answer_map[qid] = norm
    elif isinstance(answers, (list, tuple)):
        if len(answers) != len(expected_ids):
            raise WorkOfficeValidationError(
                f"Jumlah jawaban harus tepat {len(expected_ids)}."
            )
        for qid, val in zip(expected_ids, answers):
            if type(val) is not str:
                raise WorkOfficeValidationError("Setiap jawaban harus berupa string pilihan (A/B/C/D).")
            norm = val.strip().upper()
            if norm not in VALID_OPTION_KEYS:
                raise WorkOfficeValidationError(f"Pilihan jawaban tidak valid untuk {qid}.")
            answer_map[qid] = norm
    else:
        raise WorkOfficeValidationError("Format jawaban harus berupa dict (id->pilihan) atau list pilihan.")

    correct = 0
    for item in items:
        if answer_map[str(item["id"])] == str(item["correct_answer"]).strip().upper():
            correct += 1
    return correct


def _calculate_payroll_estimate(
    *,
    base_salary_rp: int,
    correct_count: int,
    total_tasks: int,
    max_accuracy_bonus_pct: int,
    payroll_tax_pct: int,
    pay_period_mode: str,
) -> Dict[str, Any]:
    bonus_rp = (base_salary_rp * max_accuracy_bonus_pct * correct_count) // (100 * total_tasks)
    gross_rp = base_salary_rp + bonus_rp
    tax_rp = (gross_rp * payroll_tax_pct) // 100
    net_rp = gross_rp - tax_rp
    return {
        "pay_period_mode": pay_period_mode,
        "base_salary_rp": base_salary_rp,
        "accuracy_bonus_pct_max": max_accuracy_bonus_pct,
        "bonus_rp": bonus_rp,
        "gross_rp": gross_rp,
        "payroll_tax_pct": payroll_tax_pct,
        "tax_rp": tax_rp,
        "net_rp": net_rp,
        "payout_status": PAYOUT_STATUS_PENDING_PHASE2,
    }


def compute_max_possible_shift_gross_rp(base_salary_rp: int, max_accuracy_bonus_pct: int) -> int:
    """Hitung batas maksimum gaji kotor shift (akurasi 100%)."""
    base = _validate_strict_int(base_salary_rp, "base_salary_rp", 1, 1_000_000_000)
    pct = _validate_strict_int(max_accuracy_bonus_pct, "max_accuracy_bonus_pct", 0, MAX_ACCURACY_BONUS_PCT)
    return base + (base * pct) // 100


def _reserved_shift_gross_rp_unlocked(state: Mapping[str, Any], today_wib: str) -> int:
    """Hitung kas yang masih terikat pada shift aktif dan payroll tertunda."""
    reserved_rp = 0
    bonus_pct = state["config"]["max_accuracy_bonus_pct"]
    for shift in state["shifts"].values():
        if shift.get("debug_reset_released") is True:
            continue
        slip = shift.get("payroll_estimate")
        payout_status = slip.get("payout_status") if isinstance(slip, Mapping) else None
        if payout_status == PAYOUT_STATUS_DEBUG_SKIPPED:
            continue

        if shift["status"] == SHIFT_STATUS_IN_PROGRESS and shift["shift_date_wib"] >= today_wib:
            employee = state["employees"].get(shift["worker_id"])
            if employee is None:
                raise WorkOfficeStorageError("Karyawan untuk shift aktif tidak ditemukan.")
            reserved_rp += compute_max_possible_shift_gross_rp(employee["daily_salary_rp"], bonus_pct)
        elif shift["status"] == SHIFT_STATUS_COMPLETED and payout_status == PAYOUT_STATUS_PENDING_PHASE2:
            reserved_rp += _validate_strict_int(slip.get("gross_rp"), "gross_rp", 1, 10**12)
    return reserved_rp


def mark_shift_paid_unlocked(
    state: Dict[str, Any],
    shift_id: str,
    *,
    paid_at_wib: str,
    idempotency_key: str,
    bank_username: str,
    company_cash_tx_id: str,
    salary_tx_id: str,
    tax_tx_id: Optional[str],
    actor: str,
    now_dt: datetime,
) -> Dict[str, Any]:
    """Tandai shift selesai sebagai PAID beserta metadata transaksi & audit log."""
    shift = state["shifts"].get(shift_id)
    if not isinstance(shift, dict):
        raise WorkOfficeStateError(f"Shift '{shift_id}' tidak ditemukan.")
    if shift.get("status") != SHIFT_STATUS_COMPLETED:
        raise WorkOfficeStateError(f"Shift '{shift_id}' belum selesai.")
    slip = shift.get("payroll_estimate")
    if not isinstance(slip, dict):
        raise WorkOfficeStorageError(f"Slip payroll shift '{shift_id}' tidak valid.")

    slip["payout_status"] = PAYOUT_STATUS_PAID
    slip["paid_at_wib"] = paid_at_wib
    slip["idempotency_key"] = idempotency_key
    slip["bank_username"] = bank_username
    slip["company_cash_tx_id"] = company_cash_tx_id
    slip["salary_tx_id"] = salary_tx_id
    slip["tax_tx_id"] = tax_tx_id

    _append_audit(
        state,
        event="SHIFT_PAYROLL_PAID",
        actor=actor,
        worker_id=str(shift.get("worker_id", "")),
        now_dt=now_dt,
        details={
            "shift_id": shift_id,
            "idempotency_key": idempotency_key,
            "bank_username": bank_username,
            "gross_rp": int(slip.get("gross_rp", 0)),
            "tax_rp": int(slip.get("tax_rp", 0)),
            "net_rp": int(slip.get("net_rp", 0)),
            "company_cash_tx_id": company_cash_tx_id,
            "salary_tx_id": salary_tx_id,
            "tax_tx_id": tax_tx_id,
            "payout_status": PAYOUT_STATUS_PAID,
        },
    )
    return _sanitize_shift(shift)


def _resolve_cash_check_context(
    office_path: str,
    check_company_cash: Optional[bool],
    data_folder: Optional[os.PathLike | str],
) -> Tuple[bool, Optional[str]]:
    """Tentukan apakah cek kas perusahaan wajib aktif dan path ledger targetnya."""
    if check_company_cash is False:
        return False, None

    import bank_service

    office_dir_abs = os.path.abspath(os.path.dirname(office_path) or ".")
    office_dir = os.path.normcase(office_dir_abs)
    bank_ledger_path = os.path.abspath(bank_service.BANK_LEDGER_PATH)
    bank_dir = os.path.normcase(os.path.dirname(bank_ledger_path))
    local_ledger = os.path.join(office_dir_abs, "bank_ledger.json")

    if check_company_cash is True:
        if office_dir != bank_dir and os.path.exists(local_ledger):
            return True, local_ledger
        return True, local_ledger if data_folder is not None else bank_ledger_path

    # Mode otomatis (None): aktif di produksi maupun tes Tahap 2 saat ledger ada bersama work_office.json;
    # nonaktif hanya pada tes Tahap 1 terisolasi yang tidak menyediakan bank_ledger.json.
    if office_dir == bank_dir:
        return True, bank_ledger_path
    if os.path.exists(local_ledger):
        return True, local_ledger
    return False, None


# ═══════════════════════════════════════════════════════════════
# API PUBLIK TAHAP 1
# ═══════════════════════════════════════════════════════════════

def ensure_work_office_store(*, data_folder: Optional[os.PathLike | str] = None) -> Dict[str, Any]:
    """Pastikan file `work_office.json` tersedia dan valid."""
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        return {
            "version": state["version"],
            "config": copy.deepcopy(state["config"]),
            "quota": _compute_quota_status(state),
            "employee_count": len(state["employees"]),
            "shift_count": len(state["shifts"]),
        }


def get_office_config(*, data_folder: Optional[os.PathLike | str] = None) -> Dict[str, Any]:
    """Ambil salinan konfigurasi `/work/office` aktif."""
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        return copy.deepcopy(state["config"])


def get_office_config_readonly(*, data_folder: Optional[os.PathLike | str] = None) -> Dict[str, Any]:
    """Ambil salinan konfigurasi `/work/office` secara murni baca-saja (O(1), tanpa lock, tanpa tulis).

    Membaca `work_office.json` hanya bila file sudah ada; jika belum ada, rusak,
    atau gagal dibaca, langsung fallback ke `copy.deepcopy(DEFAULT_OFFICE_CONFIG)`
    tanpa pernah membuat `work_office.json` maupun `work_office.json.lock`.
    """
    path = _resolve_office_path(data_folder)
    try:
        state = _load_unlocked(path)
    except (FileNotFoundError, WorkOfficeStorageError, OSError, ValueError, TypeError, KeyError, RecursionError):
        return copy.deepcopy(DEFAULT_OFFICE_CONFIG)
    cfg = state.get("config")
    if not isinstance(cfg, dict):
        return copy.deepcopy(DEFAULT_OFFICE_CONFIG)
    return copy.deepcopy(cfg)


def get_quota_status(*, data_folder: Optional[os.PathLike | str] = None) -> Dict[str, Dict[str, int]]:
    """Ambil status pemakaian kuota karyawan umum dan HRD."""
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        return _compute_quota_status(state)


def get_employee_profile(
    worker_id: str,
    *,
    data_folder: Optional[os.PathLike | str] = None,
) -> Optional[Dict[str, Any]]:
    """Ambil profil karyawan ter-sanitasi (tanpa kunci jawaban), atau None bila tidak ada."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        emp = state["employees"].get(wid)
        if emp is None:
            return None
        return _sanitize_employee(emp)


def list_employees(
    *,
    status: Optional[str] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> List[Dict[str, Any]]:
    """Daftar seluruh profil karyawan ter-sanitasi (opsional filter status)."""
    if status is not None and status not in ALL_EMPLOYEE_STATUSES:
        raise WorkOfficeValidationError(f"Filter status tidak dikenal: {status}")
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        result = []
        for wid in sorted(state["employees"].keys()):
            emp = state["employees"][wid]
            if status is not None and emp.get("status") != status:
                continue
            result.append(_sanitize_employee(emp))
        return result


def get_audit_log(
    *,
    limit: int = 100,
    data_folder: Optional[os.PathLike | str] = None,
) -> List[Dict[str, Any]]:
    """Ambil entri audit log internal terbaru."""
    lim = _validate_strict_int(limit, "limit", 1, MAX_AUDIT_LOG_ENTRIES)
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        return copy.deepcopy(state["audit_log"][-lim:])


def apply_for_office(
    worker_id: str,
    tier_id: str = "junior_1",
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
    rng: Optional[Any] = None,
) -> Dict[str, Any]:
    """Ajukan lamaran baru dan terbitkan tes masuk 3 soal (tanpa kunci jawaban)."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    tid = _validate_text_identifier(tier_id, "tier_id", 32)
    now_dt = _now_wib(now)
    today_wib = _format_wib_date(now_dt)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]

        if tid not in cfg["tiers"]:
            raise WorkOfficeValidationError(f"Tier '{tid}' tidak tersedia.")
        if tid not in cfg["open_application_tiers"]:
            raise WorkOfficeValidationError(f"Tier '{tid}' sedang tidak dibuka untuk lamaran baru.")

        existing = state["employees"].get(wid)
        if existing is not None:
            ex_status = existing.get("status")
            if ex_status in ACTIVE_PROFILE_STATUSES:
                raise WorkOfficeStateError(
                    f"worker_id '{wid}' sudah memiliki profil aktif ({ex_status})."
                )
            if ex_status == STATUS_TEST_FAILED:
                cooldown_until = existing.get("cooldown_until_wib")
                if cooldown_until and today_wib < str(cooldown_until):
                    raise WorkOfficeStateError(
                        f"Pelamar masih dalam masa tunggu tes ulang hingga {cooldown_until} (WIB)."
                    )

        role_group = _tier_role_group(cfg, tid)
        _check_quota_or_raise(state, role_group)

        questions = _generate_questions(
            count=ENTRANCE_TEST_QUESTION_COUNT,
            id_prefix="et",
            rng=rng,
        )
        test_record: Dict[str, Any] = {
            "test_id": f"TST-{uuid.uuid4().hex[:12].upper()}",
            "created_at_wib": now_iso,
            "submitted_at_wib": None,
            "graded": False,
            "passed": None,
            "correct_count": None,
            "questions": questions,
        }

        employee: Dict[str, Any] = {
            "worker_id": wid,
            "status": STATUS_APPLIED,
            "applied_tier_id": tid,
            "tier_id": None,
            "role_group": role_group,
            "daily_salary_rp": None,
            "probation_shifts_done": 0,
            "total_shifts_completed": 0,
            "applied_at_wib": now_iso,
            "cooldown_until_wib": None,
            "approved_by": None,
            "approved_at_wib": None,
            "rejected_by": None,
            "rejected_at_wib": None,
            "rejection_reason": None,
            "promoted_to_permanent_at_wib": None,
            "last_completed_shift_date_wib": None,
            "entrance_test": test_record,
            "promotion_status": PROMOTION_STATUS_NONE,
            "promotion_target_tier": None,
            "promotion_cooldown_until": None,
            "promotion_exam": None,
        }
        state["employees"][wid] = employee
        _append_audit(
            state,
            event="APPLICATION_SUBMITTED",
            actor=wid,
            worker_id=wid,
            now_dt=now_dt,
            details={"tier_id": tid, "role_group": role_group, "test_id": test_record["test_id"]},
        )
        _save_unlocked(path, state)
        return _sanitize_employee(employee)


def submit_entrance_test(
    worker_id: str,
    answers: Any,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Nilai jawaban tes masuk 3 soal. Lulus jika >= 2 benar -> PENDING_HRD."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil pelamar '{wid}' tidak ditemukan.")
        if emp.get("status") != STATUS_APPLIED:
            raise WorkOfficeStateError(
                f"Tes masuk tidak dapat dikirim pada status '{emp.get('status')}'."
            )
        test_record = emp.get("entrance_test")
        if not isinstance(test_record, dict) or test_record.get("graded"):
            raise WorkOfficeStateError("Tes masuk sudah dinilai atau tidak tersedia.")

        questions = test_record.get("questions", [])
        correct_count = _normalize_and_grade_answers(questions, answers)
        passed = correct_count >= ENTRANCE_TEST_PASS_MIN

        test_record["graded"] = True
        test_record["submitted_at_wib"] = now_iso
        test_record["correct_count"] = correct_count
        test_record["passed"] = passed

        if passed:
            emp["status"] = STATUS_PENDING_HRD
            emp["cooldown_until_wib"] = None
            event_name = "ENTRANCE_TEST_PASSED"
        else:
            next_day_wib = (now_dt.date() + timedelta(days=1)).strftime("%Y-%m-%d")
            emp["status"] = STATUS_TEST_FAILED
            emp["cooldown_until_wib"] = next_day_wib
            event_name = "ENTRANCE_TEST_FAILED"

        _append_audit(
            state,
            event=event_name,
            actor=wid,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "test_id": test_record.get("test_id"),
                "correct_count": correct_count,
                "total_questions": len(questions),
                "passed": passed,
                "cooldown_until_wib": emp.get("cooldown_until_wib"),
            },
        )
        _save_unlocked(path, state)
        return {
            "worker_id": wid,
            "status": emp["status"],
            "passed": passed,
            "correct_count": correct_count,
            "total_questions": len(questions),
            "cooldown_until_wib": emp.get("cooldown_until_wib"),
            "submitted_at_wib": now_iso,
        }


def approve_application(
    worker_id: str,
    actor: str,
    tier_id: Optional[str] = None,
    daily_salary_rp: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Setujui lamaran berstatus PENDING_HRD menjadi PROBATION."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil pelamar '{wid}' tidak ditemukan.")
        if emp.get("status") != STATUS_PENDING_HRD:
            raise WorkOfficeStateError(
                f"Hanya status '{STATUS_PENDING_HRD}' yang dapat disetujui (status saat ini: '{emp.get('status')}')."
            )

        target_tier = _validate_text_identifier(
            tier_id if tier_id is not None else emp["applied_tier_id"],
            "tier_id",
            32,
        )
        if target_tier not in cfg["tiers"]:
            raise WorkOfficeValidationError(f"Tier '{target_tier}' tidak dikenal.")

        tier_cfg = cfg["tiers"][target_tier]
        target_group = str(tier_cfg["role_group"])
        _check_quota_or_raise(state, target_group, exclude_worker_id=wid)

        if daily_salary_rp is None:
            salary = int(tier_cfg["daily_salary_rp"])
        else:
            salary = _validate_strict_int(
                daily_salary_rp,
                "daily_salary_rp",
                int(tier_cfg["min_salary_rp"]),
                int(tier_cfg["max_salary_rp"]),
            )

        emp["status"] = STATUS_PROBATION
        emp["tier_id"] = target_tier
        emp["role_group"] = target_group
        emp["daily_salary_rp"] = salary
        emp["probation_shifts_done"] = 0
        emp["approved_by"] = act
        emp["approved_at_wib"] = now_iso

        _append_audit(
            state,
            event="APPLICATION_APPROVED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "tier_id": target_tier,
                "role_group": target_group,
                "daily_salary_rp": salary,
            },
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


def reject_application(
    worker_id: str,
    actor: str,
    reason: str,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Tolak lamaran berstatus APPLIED atau PENDING_HRD menjadi TERMINATED."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    rsn = _validate_text_identifier(reason, "reason", MAX_REASON_LEN)
    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil pelamar '{wid}' tidak ditemukan.")
        if emp.get("status") not in (STATUS_APPLIED, STATUS_PENDING_HRD):
            raise WorkOfficeStateError(
                f"Lamaran pada status '{emp.get('status')}' tidak dapat ditolak."
            )

        emp["status"] = STATUS_TERMINATED
        emp["rejected_by"] = act
        emp["rejected_at_wib"] = now_iso
        emp["rejection_reason"] = rsn

        _append_audit(
            state,
            event="APPLICATION_REJECTED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={"reason": rsn},
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


def update_office_config(
    actor: str,
    updates: Mapping[str, Any],
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Perbarui konfigurasi `/work/office` dengan validasi fail-closed."""
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    if not isinstance(updates, Mapping) or not updates:
        raise WorkOfficeValidationError("updates harus berupa dict non-kosong.")
    unknown_keys = set(updates.keys()) - _ALLOWED_CONFIG_KEYS
    if unknown_keys:
        raise WorkOfficeValidationError(
            f"Key konfigurasi tidak dikenal: {', '.join(sorted(map(str, unknown_keys)))}"
        )

    now_dt = _now_wib(now)
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        new_cfg = copy.deepcopy(state["config"])

        if "max_regular_quota" in updates:
            new_cfg["max_regular_quota"] = _validate_strict_int(
                updates["max_regular_quota"], "max_regular_quota", 0, MAX_REGULAR_QUOTA_LIMIT
            )
        if "max_hrd_quota" in updates:
            new_cfg["max_hrd_quota"] = _validate_strict_int(
                updates["max_hrd_quota"], "max_hrd_quota", 0, MAX_HRD_QUOTA_LIMIT
            )
        if "pay_period_mode" in updates:
            mode = updates["pay_period_mode"]
            if type(mode) is not str or mode not in PAY_PERIOD_MODES:
                raise WorkOfficeValidationError(
                    f"pay_period_mode harus salah satu dari {PAY_PERIOD_MODES}."
                )
            new_cfg["pay_period_mode"] = mode
        if "payroll_tax_pct" in updates:
            new_cfg["payroll_tax_pct"] = _validate_strict_int(
                updates["payroll_tax_pct"], "payroll_tax_pct", 0, MAX_TAX_PCT
            )
        if "probation_shifts_required" in updates:
            new_cfg["probation_shifts_required"] = _validate_strict_int(
                updates["probation_shifts_required"],
                "probation_shifts_required",
                1,
                MAX_PROBATION_SHIFTS,
            )
        if "max_accuracy_bonus_pct" in updates:
            new_cfg["max_accuracy_bonus_pct"] = _validate_strict_int(
                updates["max_accuracy_bonus_pct"],
                "max_accuracy_bonus_pct",
                0,
                MAX_ACCURACY_BONUS_PCT,
            )
        if "tiers" in updates:
            tier_updates = updates["tiers"]
            if not isinstance(tier_updates, Mapping) or not tier_updates:
                raise WorkOfficeValidationError("tiers harus berupa dict non-kosong.")
            for tid, val in tier_updates.items():
                if tid not in new_cfg["tiers"]:
                    raise WorkOfficeValidationError(f"Tier '{tid}' tidak dikenal.")
                target = new_cfg["tiers"][tid]
                if isinstance(val, Mapping):
                    unknown_tier_keys = set(val.keys()) - _ALLOWED_TIER_UPDATE_KEYS
                    if unknown_tier_keys:
                        raise WorkOfficeValidationError(
                            f"Field tier '{tid}' tidak dikenal: {', '.join(sorted(map(str, unknown_tier_keys)))}"
                        )
                    min_s = (
                        _validate_strict_int(val["min_salary_rp"], f"{tid}.min_salary_rp", 1, 1_000_000_000)
                        if "min_salary_rp" in val
                        else int(target["min_salary_rp"])
                    )
                    max_s = (
                        _validate_strict_int(val["max_salary_rp"], f"{tid}.max_salary_rp", 1, 1_000_000_000)
                        if "max_salary_rp" in val
                        else int(target["max_salary_rp"])
                    )
                    day_s = (
                        _validate_strict_int(val["daily_salary_rp"], f"{tid}.daily_salary_rp", 1, 1_000_000_000)
                        if "daily_salary_rp" in val
                        else int(target["daily_salary_rp"])
                    )
                    if not (min_s <= day_s <= max_s):
                        raise WorkOfficeValidationError(
                            f"Gaji tier '{tid}' tidak memenuhi min ({min_s}) <= daily ({day_s}) <= max ({max_s})."
                        )
                    target["min_salary_rp"] = min_s
                    target["max_salary_rp"] = max_s
                    target["daily_salary_rp"] = day_s
                else:
                    day_s = _validate_strict_int(
                        val,
                        f"{tid}.daily_salary_rp",
                        int(target["min_salary_rp"]),
                        int(target["max_salary_rp"]),
                    )
                    target["daily_salary_rp"] = day_s
        if "open_application_tiers" in updates:
            open_list = updates["open_application_tiers"]
            if not isinstance(open_list, list) or not open_list:
                raise WorkOfficeValidationError("open_application_tiers harus berupa list non-kosong.")
            deduped: List[str] = []
            for tid in open_list:
                if type(tid) is not str or tid not in new_cfg["tiers"]:
                    raise WorkOfficeValidationError(f"Tier terbuka '{tid}' tidak dikenal.")
                if tid in deduped:
                    raise WorkOfficeValidationError(f"Tier terbuka duplikat: '{tid}'.")
                deduped.append(tid)
            new_cfg["open_application_tiers"] = deduped
        if "hrd_slot_locked" in updates:
            locked = updates["hrd_slot_locked"]
            if type(locked) is not bool:
                raise WorkOfficeValidationError("hrd_slot_locked harus berupa boolean.")
            new_cfg["hrd_slot_locked"] = locked
        if "promotion_cooldown_days" in updates:
            new_cfg["promotion_cooldown_days"] = _validate_strict_int(
                updates["promotion_cooldown_days"],
                "promotion_cooldown_days",
                MIN_PROMOTION_COOLDOWN_DAYS,
                MAX_PROMOTION_COOLDOWN_DAYS,
            )
        if "vault_defense_junior_stages" in updates:
            new_cfg["vault_defense_junior_stages"] = _validate_strict_int(
                updates["vault_defense_junior_stages"],
                "vault_defense_junior_stages",
                MIN_VAULT_DEFENSE_STAGES,
                MAX_VAULT_DEFENSE_STAGES,
            )
        if "vault_defense_senior_stages" in updates:
            new_cfg["vault_defense_senior_stages"] = _validate_strict_int(
                updates["vault_defense_senior_stages"],
                "vault_defense_senior_stages",
                MIN_VAULT_DEFENSE_STAGES,
                MAX_VAULT_DEFENSE_STAGES,
            )
        if "promotion_rules" in updates:
            rule_updates = updates["promotion_rules"]
            if not isinstance(rule_updates, Mapping) or not rule_updates:
                raise WorkOfficeValidationError("promotion_rules harus berupa dict non-kosong.")
            merged_rules = copy.deepcopy(new_cfg.get("promotion_rules") or DEFAULT_PROMOTION_RULES)
            for src_tier, raw_rule in rule_updates.items():
                if type(src_tier) is not str or src_tier not in new_cfg["tiers"]:
                    raise WorkOfficeValidationError(f"Tier sumber promosi '{src_tier}' tidak dikenal.")
                if not isinstance(raw_rule, Mapping):
                    raise WorkOfficeValidationError(f"Aturan promosi '{src_tier}' harus berupa objek.")
                unknown_rule_keys = set(raw_rule.keys()) - _ALLOWED_PROMOTION_RULE_KEYS
                if unknown_rule_keys:
                    raise WorkOfficeValidationError(
                        f"Field aturan promosi '{src_tier}' tidak dikenal: "
                        f"{', '.join(sorted(map(str, unknown_rule_keys)))}"
                    )
                base_rule = copy.deepcopy(merged_rules.get(src_tier, {}))
                base_rule.update(raw_rule)
                merged_rules[src_tier] = base_rule
            new_cfg["promotion_rules"] = _validate_promotion_rules(merged_rules, new_cfg["tiers"])

        state["config"] = new_cfg
        audit_details: Dict[str, Any] = {"updated_keys": sorted(updates.keys())}
        if "vault_defense_junior_stages" in updates or "vault_defense_senior_stages" in updates:
            audit_details["vault_defense_junior_stages"] = new_cfg["vault_defense_junior_stages"]
            audit_details["vault_defense_senior_stages"] = new_cfg["vault_defense_senior_stages"]
        _append_audit(
            state,
            event="CONFIG_UPDATED",
            actor=act,
            worker_id=None,
            now_dt=now_dt,
            details=audit_details,
        )
        _save_unlocked(path, state)
        return copy.deepcopy(new_cfg)


def remove_employee_data(
    worker_id: str,
    actor: str = "system",
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Hook bersih untuk menghapus data karyawan & shift terkait (membebaskan kuota)."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        result = _remove_employee_data_unlocked(state, wid, act, now_dt=now_dt)
        _save_unlocked(path, state)
        return result


def _remove_employee_data_unlocked(
    state: Dict[str, Any], worker_id: str, actor: str, *, now_dt: datetime,
) -> Dict[str, Any]:
    """Siapkan penghapusan di memori saat pemanggil memegang lock Kantor."""
    existed = worker_id in state["employees"]
    removed_emp = state["employees"].pop(worker_id, None)
    shift_ids = [sid for sid, shift in state["shifts"].items() if shift.get("worker_id") == worker_id]
    for sid in shift_ids:
        del state["shifts"][sid]

    _append_audit(
        state,
        event="EMPLOYEE_DATA_REMOVED",
        actor=actor,
        worker_id=worker_id,
        now_dt=now_dt,
        details={
            "removed": existed,
            "previous_status": removed_emp.get("status") if removed_emp else None,
            "removed_shifts": len(shift_ids),
        },
    )
    return {"worker_id": worker_id, "removed": existed, "removed_shifts": len(shift_ids)}


def start_daily_shift(
    worker_id: str,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
    rng: Optional[Any] = None,
    check_company_cash: Optional[bool] = None,
) -> Dict[str, Any]:
    """Mulai shift harian (3 tugas acak tanpa kunci jawaban) secara idempoten per hari WIB.

    Fail-closed: saat cek kas perusahaan aktif, shift baru ditolak jika
    `company_cash - reserved_rp < max_possible_shift_gross_rp`.
    Urutan lock wajib: `.bank.lock` -> `.work.lock` -> `work_office.json.lock`.
    """
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    now_dt = _now_wib(now)
    today_wib = _format_wib_date(now_dt)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    should_check, target_ledger_path = _resolve_cash_check_context(
        path, check_company_cash, data_folder
    )

    with ExitStack() as stack:
        if should_check and target_ledger_path is not None:
            ledger_dir = os.path.dirname(target_ledger_path) or "."
            stack.enter_context(get_process_file_lock(os.path.join(ledger_dir, ".bank.lock")))
            stack.enter_context(get_process_file_lock(os.path.join(ledger_dir, ".work.lock")))
        stack.enter_context(get_process_file_lock(lock_path))

        state = _load_or_init_unlocked(path)
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        if emp.get("status") not in ACTIVE_EMPLOYMENT_STATUSES:
            raise WorkOfficeStateError(
                f"Hanya karyawan PROBATION/PERMANENT yang dapat memulai shift (status: '{emp.get('status')}')."
            )

        active_shift: Optional[Dict[str, Any]] = None
        for sh in state["shifts"].values():
            if sh.get("worker_id") != wid or sh.get("shift_date_wib") != today_wib:
                continue
            if sh.get("debug_reset_released") is True:
                continue
            if sh.get("status") == SHIFT_STATUS_COMPLETED:
                raise WorkOfficeStateError(
                    f"Karyawan '{wid}' sudah menyelesaikan shift hari ini ({today_wib} WIB)."
                )
            if sh.get("status") == SHIFT_STATUS_IN_PROGRESS:
                active_shift = sh

        if active_shift is not None:
            return _sanitize_shift(active_shift)

        if should_check and target_ledger_path is not None:
            import bank_service

            max_gross_rp = compute_max_possible_shift_gross_rp(
                int(emp["daily_salary_rp"]),
                int(state["config"]["max_accuracy_bonus_pct"]),
            )
            if not os.path.exists(target_ledger_path):
                company_cash_rp = 0
            else:
                try:
                    ledger = bank_service._load_ledger_unlocked(
                        strict=True, ledger_path=target_ledger_path
                    )
                    sa = bank_service._ensure_system_accounts_unlocked(ledger, strict=True)
                    company_cash_rp = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
                except Exception as exc:
                    raise WorkOfficeStorageError(
                        f"Gagal membaca saldo kas perusahaan: {type(exc).__name__}"
                    ) from exc
            reserved_rp = _reserved_shift_gross_rp_unlocked(state, today_wib)
            available_rp = max(0, company_cash_rp - reserved_rp)
            if available_rp < max_gross_rp:
                raise WorkOfficeInsufficientCashError(
                    f"Kas perusahaan tidak mencukupi untuk memulai shift baru "
                    f"(dibutuhkan minimal {_fmt_rp(max_gross_rp)}, tersedia {_fmt_rp(available_rp)}). "
                    f"Shift ditolak fail-closed tanpa utang gaji."
                )

        shift_id = f"SHF-{today_wib.replace('-', '')}-{uuid.uuid4().hex[:10].upper()}"
        tasks = _generate_questions(
            count=DAILY_SHIFT_TASK_COUNT,
            id_prefix="tk",
            rng=rng,
        )
        shift_record: Dict[str, Any] = {
            "shift_id": shift_id,
            "worker_id": wid,
            "shift_date_wib": today_wib,
            "status": SHIFT_STATUS_IN_PROGRESS,
            "started_at_wib": now_iso,
            "completed_at_wib": None,
            "tasks": tasks,
            "correct_count": None,
            "accuracy_score": None,
            "payroll_estimate": None,
        }
        state["shifts"][shift_id] = shift_record
        _append_audit(
            state,
            event="SHIFT_STARTED",
            actor=wid,
            worker_id=wid,
            now_dt=now_dt,
            details={"shift_id": shift_id, "shift_date_wib": today_wib},
        )
        _save_unlocked(path, state)
        return _sanitize_shift(shift_record)


def submit_daily_shift(
    worker_id: str,
    shift_id: str,
    answers: Any,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Nilai 3 tugas shift, hitung simulasi gaji/pajak, dan promosi masa percobaan."""
    import work_office_payroll as _wop

    _wop.assert_payroll_gates_open()
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    sid = _validate_text_identifier(shift_id, "shift_id", 64)
    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        if emp.get("status") not in ACTIVE_EMPLOYMENT_STATUSES:
            raise WorkOfficeStateError(
                f"Karyawan dengan status '{emp.get('status')}' tidak dapat mengirim shift."
            )

        shift = state["shifts"].get(sid)
        if shift is None or shift.get("worker_id") != wid:
            raise WorkOfficeStateError(f"Shift '{sid}' tidak ditemukan untuk '{wid}'.")
        if shift.get("status") != SHIFT_STATUS_IN_PROGRESS:
            raise WorkOfficeStateError(
                f"Shift '{sid}' sudah selesai atau tidak aktif (status: '{shift.get('status')}')."
            )
        if shift["shift_date_wib"] < _format_wib_date(now_dt):
            raise WorkOfficeStateError(f"Shift '{sid}' sudah kedaluwarsa.")

        tasks = shift.get("tasks", [])
        correct_count = _normalize_and_grade_answers(tasks, answers)
        total_tasks = len(tasks)
        accuracy_score = round((correct_count / total_tasks) * 100.0, 2) if total_tasks else 0.0

        base_salary_rp = int(emp["daily_salary_rp"])
        payroll_estimate = _calculate_payroll_estimate(
            base_salary_rp=base_salary_rp,
            correct_count=correct_count,
            total_tasks=total_tasks,
            max_accuracy_bonus_pct=int(cfg["max_accuracy_bonus_pct"]),
            payroll_tax_pct=int(cfg["payroll_tax_pct"]),
            pay_period_mode=str(cfg["pay_period_mode"]),
        )

        shift["status"] = SHIFT_STATUS_COMPLETED
        shift["completed_at_wib"] = now_iso
        shift["correct_count"] = correct_count
        shift["accuracy_score"] = accuracy_score
        shift["payroll_estimate"] = payroll_estimate

        emp["total_shifts_completed"] = int(emp.get("total_shifts_completed", 0)) + 1
        emp["last_completed_shift_date_wib"] = shift["shift_date_wib"]

        promoted = False
        if emp.get("status") == STATUS_PROBATION:
            emp["probation_shifts_done"] = int(emp.get("probation_shifts_done", 0)) + 1
            if emp["probation_shifts_done"] >= int(cfg["probation_shifts_required"]):
                emp["status"] = STATUS_PERMANENT
                emp["promoted_to_permanent_at_wib"] = now_iso
                promoted = True

        _append_audit(
            state,
            event="SHIFT_COMPLETED",
            actor=wid,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "shift_id": sid,
                "shift_date_wib": shift["shift_date_wib"],
                "correct_count": correct_count,
                "accuracy_score": accuracy_score,
                "gross_rp": payroll_estimate["gross_rp"],
                "tax_rp": payroll_estimate["tax_rp"],
                "net_rp": payroll_estimate["net_rp"],
                "payout_status": PAYOUT_STATUS_PENDING_PHASE2,
            },
        )
        if promoted:
            _append_audit(
                state,
                event="PROBATION_PROMOTED",
                actor="system",
                worker_id=wid,
                now_dt=now_dt,
                details={
                    "probation_shifts_done": emp["probation_shifts_done"],
                    "new_status": STATUS_PERMANENT,
                },
            )
        import work_office_promotion as _wopromo

        _wopromo.evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        _save_unlocked(path, state)
        return {
            "shift": _sanitize_shift(shift),
            "employee": _sanitize_employee(emp),
            "correct_count": correct_count,
            "accuracy_score": accuracy_score,
            "payroll_estimate": copy.deepcopy(payroll_estimate),
            "promoted_to_permanent": promoted,
        }


# ═══════════════════════════════════════════════════════════════
# API PUBLIK TAHAP 4A: PROMOSI ANTAR-TIER & KONTROL SLOT HRD
# ═══════════════════════════════════════════════════════════════

def approve_promotion(
    worker_id: str,
    actor: str,
    daily_salary_rp: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Setujui promosi karyawan berstatus PENDING_HRD_APPROVAL ke target tier non-HRD."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        _ensure_employee_promotion_fields(emp)
        if emp.get("status") != STATUS_PERMANENT:
            raise WorkOfficeStateError(
                f"Hanya karyawan PERMANENT yang dapat dipromosikan (status: '{emp.get('status')}')."
            )
        if emp.get("promotion_status") != PROMOTION_STATUS_PENDING_HRD_APPROVAL:
            raise WorkOfficeStateError(
                f"Status promosi harus '{PROMOTION_STATUS_PENDING_HRD_APPROVAL}' "
                f"(saat ini: '{emp.get('promotion_status')}')."
            )

        target_tier = emp.get("promotion_target_tier")
        if type(target_tier) is not str or target_tier not in cfg["tiers"]:
            raise WorkOfficeValidationError("Target tier promosi tidak valid.")
        tier_cfg = cfg["tiers"][target_tier]
        target_group = str(tier_cfg["role_group"])
        if target_group == ROLE_GROUP_HRD:
            raise WorkOfficeStateError(
                "Promosi ke tier HRD tidak dapat melalui approve_promotion; gunakan pengangkatan manual slot HRD."
            )

        exam_state = emp.get("promotion_exam")
        if not isinstance(exam_state, Mapping) or exam_state.get("overall_passed") is not True:
            raise WorkOfficeStateError("Ujian promosi belum lulus secara keseluruhan.")

        if daily_salary_rp is None:
            new_salary = int(tier_cfg["daily_salary_rp"])
        else:
            new_salary = _validate_strict_int(
                daily_salary_rp,
                "daily_salary_rp",
                int(tier_cfg["min_salary_rp"]),
                int(tier_cfg["max_salary_rp"]),
            )

        from_tier = emp.get("tier_id")
        old_salary = emp.get("daily_salary_rp")

        emp["tier_id"] = target_tier
        emp["role_group"] = target_group
        emp["daily_salary_rp"] = new_salary
        emp["promotion_status"] = PROMOTION_STATUS_NONE
        emp["promotion_target_tier"] = None
        emp["promotion_cooldown_until"] = None
        emp["promotion_exam"] = None

        _append_audit(
            state,
            event="PROMOTION_APPROVED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "from_tier": from_tier,
                "to_tier": target_tier,
                "old_daily_salary_rp": old_salary,
                "new_daily_salary_rp": new_salary,
                "approved_at_wib": now_iso,
            },
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


def reject_promotion(
    worker_id: str,
    actor: str,
    reason: str,
    *,
    apply_cooldown: bool = False,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Tolak promosi karyawan berstatus PENDING_HRD_APPROVAL tanpa mengubah tier atau gaji."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    rsn = _validate_text_identifier(reason, "reason", MAX_REASON_LEN)
    if type(apply_cooldown) is not bool:
        raise WorkOfficeValidationError("apply_cooldown harus berupa boolean.")
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        _ensure_employee_promotion_fields(emp)
        if emp.get("status") != STATUS_PERMANENT:
            raise WorkOfficeStateError(
                f"Hanya karyawan PERMANENT yang dapat diproses penolakan promosi (status: '{emp.get('status')}')."
            )
        if emp.get("promotion_status") != PROMOTION_STATUS_PENDING_HRD_APPROVAL:
            raise WorkOfficeStateError(
                f"Status promosi harus '{PROMOTION_STATUS_PENDING_HRD_APPROVAL}' "
                f"(saat ini: '{emp.get('promotion_status')}')."
            )

        from_tier = emp.get("tier_id")
        rejected_target = emp.get("promotion_target_tier")

        emp["promotion_exam"] = None
        emp["promotion_target_tier"] = None
        if apply_cooldown:
            cooldown_days = int(cfg["promotion_cooldown_days"])
            cooldown_until = (now_dt.date() + timedelta(days=cooldown_days)).strftime("%Y-%m-%d")
            emp["promotion_status"] = PROMOTION_STATUS_COOLDOWN
            emp["promotion_cooldown_until"] = cooldown_until
        else:
            emp["promotion_status"] = PROMOTION_STATUS_NONE
            emp["promotion_cooldown_until"] = None

        _append_audit(
            state,
            event="PROMOTION_REJECTED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "from_tier": from_tier,
                "rejected_target_tier": rejected_target,
                "reason": rsn,
                "apply_cooldown": apply_cooldown,
                "promotion_cooldown_until": emp["promotion_cooldown_until"],
            },
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


def set_hrd_slot_locked(
    actor: str,
    locked: bool,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Buka atau kunci slot pengangkatan manual tier HRD."""
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    if type(locked) is not bool:
        raise WorkOfficeValidationError("locked harus berupa boolean.")
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        previous_locked = bool(state["config"].get("hrd_slot_locked", True))
        state["config"]["hrd_slot_locked"] = locked
        _append_audit(
            state,
            event="HRD_SLOT_LOCK_UPDATED",
            actor=act,
            worker_id=None,
            now_dt=now_dt,
            details={"previous_locked": previous_locked, "hrd_slot_locked": locked},
        )
        _save_unlocked(path, state)
        return {
            "hrd_slot_locked": locked,
            "quota": _compute_quota_status(state),
            "config": copy.deepcopy(state["config"]),
        }


def appoint_hrd_manual(
    worker_id: str,
    actor: str,
    daily_salary_rp: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Angkat manual karyawan PERMANENT tier senior_3 ke tier simulasi hrd.

    Fail-closed jika `hrd_slot_locked` masih True atau `max_hrd_quota` penuh.
    Tier `hrd` adalah jabatan simulasi semata dan TIDAK memberi hak Admin `/work`.
    """
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        if cfg.get("hrd_slot_locked", True) is not False:
            raise WorkOfficeStateError(
                "Slot HRD sedang terkunci. Buka kunci slot HRD terlebih dahulu untuk mengangkat karyawan."
            )

        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        _ensure_employee_promotion_fields(emp)
        if emp.get("status") != STATUS_PERMANENT:
            raise WorkOfficeStateError(
                f"Hanya karyawan PERMANENT yang dapat diangkat menjadi HRD (status: '{emp.get('status')}')."
            )
        if emp.get("tier_id") != "senior_3":
            raise WorkOfficeStateError(
                f"Hanya karyawan tier 'senior_3' yang dapat diangkat menjadi HRD (tier saat ini: '{emp.get('tier_id')}')."
            )

        hrd_cfg = cfg["tiers"].get("hrd")
        if not isinstance(hrd_cfg, Mapping):
            raise WorkOfficeStorageError("Konfigurasi tier 'hrd' tidak ditemukan.")

        _check_quota_or_raise(state, ROLE_GROUP_HRD, exclude_worker_id=wid)

        if daily_salary_rp is None:
            new_salary = int(hrd_cfg["daily_salary_rp"])
        else:
            new_salary = _validate_strict_int(
                daily_salary_rp,
                "daily_salary_rp",
                int(hrd_cfg["min_salary_rp"]),
                int(hrd_cfg["max_salary_rp"]),
            )

        old_salary = emp.get("daily_salary_rp")
        emp["tier_id"] = "hrd"
        emp["role_group"] = ROLE_GROUP_HRD
        emp["daily_salary_rp"] = new_salary
        emp["promotion_status"] = PROMOTION_STATUS_NONE
        emp["promotion_target_tier"] = None
        emp["promotion_cooldown_until"] = None
        emp["promotion_exam"] = None

        _append_audit(
            state,
            event="HRD_APPOINTED_MANUAL",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "from_tier": "senior_3",
                "to_tier": "hrd",
                "old_daily_salary_rp": old_salary,
                "new_daily_salary_rp": new_salary,
                "simulated_role_only": True,
            },
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


def demote_hrd_to_senior3(
    worker_id: str,
    actor: str,
    daily_salary_rp: Optional[int] = None,
    reason: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Turunkan karyawan PERMANENT tier hrd kembali ke tier senior_3 (cek kuota reguler)."""
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    cleaned_reason: Optional[str] = None
    if reason is not None:
        cleaned_reason = _validate_text_identifier(reason, "reason", MAX_REASON_LEN)
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")
        _ensure_employee_promotion_fields(emp)
        if emp.get("status") != STATUS_PERMANENT:
            raise WorkOfficeStateError(
                f"Hanya karyawan PERMANENT yang dapat diturunkan dari HRD (status: '{emp.get('status')}')."
            )
        if emp.get("tier_id") != "hrd":
            raise WorkOfficeStateError(
                f"Karyawan bukan berada di tier 'hrd' (tier saat ini: '{emp.get('tier_id')}')."
            )

        s3_cfg = cfg["tiers"].get("senior_3")
        if not isinstance(s3_cfg, Mapping):
            raise WorkOfficeStorageError("Konfigurasi tier 'senior_3' tidak ditemukan.")

        _check_quota_or_raise(state, ROLE_GROUP_REGULAR, exclude_worker_id=wid)

        if daily_salary_rp is None:
            new_salary = int(s3_cfg["daily_salary_rp"])
        else:
            new_salary = _validate_strict_int(
                daily_salary_rp,
                "daily_salary_rp",
                int(s3_cfg["min_salary_rp"]),
                int(s3_cfg["max_salary_rp"]),
            )

        old_salary = emp.get("daily_salary_rp")
        emp["tier_id"] = "senior_3"
        emp["role_group"] = ROLE_GROUP_REGULAR
        emp["daily_salary_rp"] = new_salary
        emp["promotion_status"] = PROMOTION_STATUS_NONE
        emp["promotion_target_tier"] = None
        emp["promotion_cooldown_until"] = None
        emp["promotion_exam"] = None

        audit_details: Dict[str, Any] = {
            "from_tier": "hrd",
            "to_tier": "senior_3",
            "old_daily_salary_rp": old_salary,
            "new_daily_salary_rp": new_salary,
        }
        if cleaned_reason is not None:
            audit_details["reason"] = cleaned_reason
        _append_audit(
            state,
            event="HRD_DEMOTED_TO_SENIOR3",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details=audit_details,
        )
        _save_unlocked(path, state)
        return _sanitize_employee(emp)


# ═══════════════════════════════════════════════════════════════
# API PUBLIK MODE TESTING / DEBUG KHUSUS ADMIN (OPSI B)
# ═══════════════════════════════════════════════════════════════

def is_debug_mode_enabled(
    data_folder: Optional[os.PathLike | str] = None,
) -> bool:
    """Periksa status flag `config['debug_mode_enabled']` secara fail-closed."""
    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        return state["config"].get("debug_mode_enabled") is True


def set_debug_mode_enabled(
    actor: str,
    enabled: bool,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Aktifkan atau nonaktifkan Mode Testing Admin `/work/office` dengan audit `DEBUG_*`."""
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    if type(enabled) is not bool:
        raise WorkOfficeValidationError("enabled harus berupa boolean.")
    now_dt = _now_wib(now)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        previous = state["config"].get("debug_mode_enabled") is True
        state["config"]["debug_mode_enabled"] = enabled
        _append_audit(
            state,
            event="DEBUG_MODE_TOGGLED",
            actor=act,
            worker_id=None,
            now_dt=now_dt,
            details={
                "previous_enabled": previous,
                "debug_mode_enabled": enabled,
            },
        )
        _save_unlocked(path, state)
        return {
            "debug_mode_enabled": enabled,
            "previous_enabled": previous,
        }


def debug_set_employee_state(
    worker_id: str,
    actor: str,
    *,
    status: Optional[str] = None,
    tier: Optional[str] = None,
    completed_shifts: Optional[int] = None,
    accuracy_pct: Optional[float | int] = None,
    clear_cooldown: bool = False,
    reset_promotion: bool = False,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Atur state karyawan & shift simulasi metadata murni untuk pengujian Admin.

    Hanya aktif saat `config['debug_mode_enabled'] is True`. Shift simulasi
    menggunakan `payout_status = "DEBUG_SKIPPED"` dan TIDAK pernah menyentuh
    `bank_ledger.json`, `treasury`, `company_cash`, atau `issuance_account`.
    """
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    if type(clear_cooldown) is not bool:
        raise WorkOfficeValidationError("clear_cooldown harus berupa boolean.")
    if type(reset_promotion) is not bool:
        raise WorkOfficeValidationError("reset_promotion harus berupa boolean.")

    if status is not None:
        if type(status) is not str or status not in (STATUS_PERMANENT, STATUS_PROBATION):
            raise WorkOfficeValidationError("status debug hanya boleh PERMANENT atau PROBATION.")

    shifts_val: Optional[int] = None
    if completed_shifts is not None:
        shifts_val = _validate_strict_int(
            completed_shifts, "completed_shifts", 0, MAX_DEBUG_SIMULATED_SHIFTS
        )

    accuracy_val: Optional[float] = None
    if accuracy_pct is not None:
        if isinstance(accuracy_pct, bool):
            raise WorkOfficeValidationError("accuracy_pct tidak boleh berupa boolean.")
        if isinstance(accuracy_pct, float):
            if not math.isfinite(accuracy_pct) or accuracy_pct < 0.0 or accuracy_pct > 100.0:
                raise WorkOfficeValidationError("accuracy_pct harus berada pada rentang 0..100.")
            accuracy_val = round(float(accuracy_pct), 2)
        else:
            accuracy_val = float(_validate_strict_int(accuracy_pct, "accuracy_pct", 0, 100))

    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)
    today_wib = _format_wib_date(now_dt)

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        cfg = state["config"]
        if cfg.get("debug_mode_enabled") is not True:
            raise WorkOfficeDebugDisabledError("Mode testing/debug sedang nonaktif.")

        if tier is not None:
            if type(tier) is not str or tier not in cfg["tiers"]:
                raise WorkOfficeValidationError(f"Tier '{tier}' tidak dikenal.")
            if cfg["tiers"][tier].get("role_group") != ROLE_GROUP_REGULAR:
                raise WorkOfficeValidationError(
                    "Tier debug hanya boleh junior_1..senior_3 (gunakan alur manual slot HRD untuk tier hrd)."
                )

        emp = state["employees"].get(wid)
        if emp is None:
            init_tier = tier or "junior_1"
            init_tcfg = cfg["tiers"][init_tier]
            emp = {
                "worker_id": wid,
                "status": status or STATUS_PERMANENT,
                "applied_tier_id": init_tier,
                "tier_id": init_tier,
                "role_group": str(init_tcfg["role_group"]),
                "daily_salary_rp": int(init_tcfg["daily_salary_rp"]),
                "probation_shifts_done": 0,
                "total_shifts_completed": 0,
                "applied_at_wib": now_iso,
                "cooldown_until_wib": None,
                "approved_by": act,
                "approved_at_wib": now_iso,
                "rejected_by": None,
                "rejected_at_wib": None,
                "rejection_reason": None,
                "promoted_to_permanent_at_wib": None,
                "last_completed_shift_date_wib": None,
                "entrance_test": None,
            }
            _ensure_employee_promotion_fields(emp)
            state["employees"][wid] = emp
        else:
            _ensure_employee_promotion_fields(emp)

        old_tier = emp.get("tier_id")
        if tier is not None:
            tcfg = cfg["tiers"][tier]
            emp["tier_id"] = tier
            emp["role_group"] = str(tcfg["role_group"])
            emp["daily_salary_rp"] = int(tcfg["daily_salary_rp"])
            if tier != old_tier:
                emp["promotion_status"] = PROMOTION_STATUS_NONE
                emp["promotion_target_tier"] = None
                emp["promotion_exam"] = None

        prob_req = int(cfg["probation_shifts_required"])
        effective_status = status if status is not None else emp.get("status")
        if status is not None:
            ensured_tier = str(emp.get("tier_id") or emp.get("applied_tier_id") or "junior_1")
            ensured_tcfg = cfg["tiers"][ensured_tier]
            emp["tier_id"] = ensured_tier
            emp["role_group"] = str(ensured_tcfg["role_group"])
            emp["daily_salary_rp"] = int(ensured_tcfg["daily_salary_rp"])
            emp["approved_by"] = emp.get("approved_by") or act
            emp["approved_at_wib"] = emp.get("approved_at_wib") or now_iso
            emp["cooldown_until_wib"] = None
            emp["status"] = status
            if status == STATUS_PERMANENT:
                emp["probation_shifts_done"] = max(int(emp.get("probation_shifts_done", 0)), prob_req)
                emp["promoted_to_permanent_at_wib"] = emp.get("promoted_to_permanent_at_wib") or now_iso
            else:
                emp["probation_shifts_done"] = min(int(emp.get("probation_shifts_done", 0)), max(0, prob_req - 1))
                emp["promoted_to_permanent_at_wib"] = None
            effective_status = status

        if clear_cooldown:
            emp["cooldown_until_wib"] = None
            emp["promotion_cooldown_until"] = None
            if emp.get("promotion_status") == PROMOTION_STATUS_COOLDOWN:
                emp["promotion_status"] = PROMOTION_STATUS_NONE
                emp["promotion_exam"] = None

        if reset_promotion:
            emp["promotion_status"] = PROMOTION_STATUS_NONE
            emp["promotion_target_tier"] = None
            emp["promotion_cooldown_until"] = None
            emp["promotion_exam"] = None

        debug_shifts_created = 0
        if shifts_val is not None:
            old_debug_ids = [
                sid for sid, sh in state["shifts"].items()
                if isinstance(sh, Mapping)
                and sh.get("worker_id") == wid
                and isinstance(sh.get("payroll_estimate"), Mapping)
                and sh["payroll_estimate"].get("payout_status") == PAYOUT_STATUS_DEBUG_SKIPPED
            ]
            for sid in old_debug_ids:
                state["shifts"].pop(sid, None)

            existing_completed_count = 0
            used_dates = {today_wib}
            for sh in state["shifts"].values():
                if not isinstance(sh, Mapping) or sh.get("worker_id") != wid:
                    continue
                if sh.get("shift_date_wib"):
                    used_dates.add(str(sh["shift_date_wib"]))
                if sh.get("status") == SHIFT_STATUS_COMPLETED:
                    existing_completed_count += 1

            needed = max(0, shifts_val - existing_completed_count)
            acc_val = accuracy_val if accuracy_val is not None else 90.0
            base_salary_rp = int(emp.get("daily_salary_rp") or cfg["tiers"]["junior_1"]["daily_salary_rp"])
            cursor_dt = now_dt - timedelta(days=1)

            for i in range(needed):
                while _format_wib_date(cursor_dt) in used_dates:
                    cursor_dt -= timedelta(days=1)
                shift_date = _format_wib_date(cursor_dt)
                used_dates.add(shift_date)
                sid = f"SHF-DBG-{shift_date.replace('-', '')}-{uuid.uuid4().hex[:8].upper()}"
                correct_count = min(
                    DAILY_SHIFT_TASK_COUNT,
                    max(0, round((acc_val / 100.0) * DAILY_SHIFT_TASK_COUNT)),
                )
                state["shifts"][sid] = {
                    "shift_id": sid,
                    "worker_id": wid,
                    "shift_date_wib": shift_date,
                    "status": SHIFT_STATUS_COMPLETED,
                    "started_at_wib": _format_wib_iso(cursor_dt),
                    "completed_at_wib": _format_wib_iso(cursor_dt + timedelta(minutes=5)),
                    "tasks": [],
                    "correct_count": correct_count,
                    "accuracy_score": acc_val,
                    "payroll_estimate": {
                        "base_salary_rp": base_salary_rp,
                        "bonus_rp": 0,
                        "gross_rp": 0,
                        "tax_pct": 0,
                        "tax_rp": 0,
                        "net_rp": 0,
                        "pay_period_mode": str(cfg["pay_period_mode"]),
                        "payout_status": PAYOUT_STATUS_DEBUG_SKIPPED,
                        "debug_simulated": True,
                    },
                }
                debug_shifts_created += 1
                cursor_dt -= timedelta(days=1)

            emp["total_shifts_completed"] = existing_completed_count + needed if shifts_val >= existing_completed_count else shifts_val

        import work_office_promotion as _wopromo

        promo_report = _wopromo.evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        _append_audit(
            state,
            event="DEBUG_EMPLOYEE_STATE_UPDATED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "status": effective_status,
                "tier_id": emp.get("tier_id"),
                "completed_shifts_requested": shifts_val,
                "debug_shifts_created": debug_shifts_created,
                "accuracy_pct": accuracy_val,
                "clear_cooldown": clear_cooldown,
                "reset_promotion": reset_promotion,
                "promotion_status": emp.get("promotion_status"),
            },
        )
        _save_unlocked(path, state)
        return {
            "employee": _sanitize_employee(emp),
            "promotion": promo_report,
            "debug_shifts_created": debug_shifts_created,
        }


def debug_reset_daily_shift(
    worker_id: str,
    actor: str,
    *,
    target_date_wib: Optional[str] = None,
    mode: str = "today",
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Reset/bebaskan slot shift harian khusus mode debug (non-destruktif finansial).

    - `mode="today"`: bebaskan slot shift harian tanggal hari ini WIB (atau `target_date_wib`).
      Shift `IN_PROGRESS` dan shift simulasi `DEBUG_SKIPPED` dihapus; shift `COMPLETED` asli
      (`PAID` / `PENDING_PHASE2`) TIDAK dihapus dan TIDAK memutasi ledger/saldo, melainkan
      ditandai `debug_reset_released = True` agar riwayat pembayaran tetap utuh untuk audit.
    - `mode="debug_only"`: hapus seluruh shift simulasi `DEBUG_SKIPPED` milik worker serta
      shift `IN_PROGRESS` pada `target_date_wib`, tanpa menghapus riwayat `PAID` / `PENDING_PHASE2`.
    """
    wid = _validate_text_identifier(worker_id, "worker_id", MAX_WORKER_ID_LEN)
    act = _validate_text_identifier(actor, "actor", MAX_ACTOR_LEN)
    if type(mode) is not str or mode not in ("today", "debug_only"):
        raise WorkOfficeValidationError("mode reset shift harus 'today' atau 'debug_only'.")

    now_dt = _now_wib(now)
    now_iso = _format_wib_iso(now_dt)
    if target_date_wib is None:
        date_wib = _format_wib_date(now_dt)
    else:
        if type(target_date_wib) is not str:
            raise WorkOfficeValidationError("target_date_wib harus berupa string YYYY-MM-DD.")
        cleaned_date = target_date_wib.strip()
        try:
            datetime.strptime(cleaned_date, "%Y-%m-%d")
        except ValueError as exc:
            raise WorkOfficeValidationError("target_date_wib harus berformat YYYY-MM-DD yang valid.") from exc
        date_wib = cleaned_date

    path = _resolve_office_path(data_folder)
    lock_path = _resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = _load_or_init_unlocked(path)
        if state["config"].get("debug_mode_enabled") is not True:
            raise WorkOfficeDebugDisabledError("Mode testing/debug sedang nonaktif.")

        emp = state["employees"].get(wid)
        if emp is None:
            raise WorkOfficeStateError(f"Profil karyawan '{wid}' tidak ditemukan.")

        released_shift_ids: List[str] = []
        removed_shift_ids: List[str] = []
        removed_debug_completed = 0

        if mode == "today":
            for sid, sh in list(state["shifts"].items()):
                if not isinstance(sh, dict):
                    continue
                if sh.get("worker_id") != wid or sh.get("shift_date_wib") != date_wib:
                    continue
                if sh.get("debug_reset_released") is True:
                    continue
                sh_status = sh.get("status")
                if sh_status == SHIFT_STATUS_IN_PROGRESS:
                    state["shifts"].pop(sid, None)
                    removed_shift_ids.append(sid)
                elif sh_status == SHIFT_STATUS_COMPLETED:
                    pe = sh.get("payroll_estimate")
                    payout_status = pe.get("payout_status") if isinstance(pe, Mapping) else None
                    if payout_status == PAYOUT_STATUS_DEBUG_SKIPPED:
                        state["shifts"].pop(sid, None)
                        removed_shift_ids.append(sid)
                        removed_debug_completed += 1
                    else:
                        sh["debug_reset_released"] = True
                        sh["debug_reset_released_at_wib"] = now_iso
                        sh["debug_reset_released_by"] = act
                        released_shift_ids.append(sid)
        else:
            for sid, sh in list(state["shifts"].items()):
                if not isinstance(sh, dict) or sh.get("worker_id") != wid:
                    continue
                pe = sh.get("payroll_estimate")
                payout_status = pe.get("payout_status") if isinstance(pe, Mapping) else None
                if payout_status == PAYOUT_STATUS_DEBUG_SKIPPED:
                    state["shifts"].pop(sid, None)
                    removed_shift_ids.append(sid)
                    if sh.get("status") == SHIFT_STATUS_COMPLETED:
                        removed_debug_completed += 1
                elif sh.get("shift_date_wib") == date_wib and sh.get("status") == SHIFT_STATUS_IN_PROGRESS:
                    state["shifts"].pop(sid, None)
                    removed_shift_ids.append(sid)

        if removed_debug_completed > 0:
            emp["total_shifts_completed"] = max(
                0, int(emp.get("total_shifts_completed", 0)) - removed_debug_completed
            )

        if mode == "today" and emp.get("last_completed_shift_date_wib") == date_wib:
            remaining_dates = [
                str(sh.get("shift_date_wib"))
                for sh in state["shifts"].values()
                if isinstance(sh, Mapping)
                and sh.get("worker_id") == wid
                and sh.get("status") == SHIFT_STATUS_COMPLETED
                and sh.get("debug_reset_released") is not True
                and sh.get("shift_date_wib")
            ]
            emp["last_completed_shift_date_wib"] = max(remaining_dates) if remaining_dates else None

        if mode == "debug_only":
            import work_office_promotion as _wopromo

            _wopromo.evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)

        _append_audit(
            state,
            event="DEBUG_RESET_DAILY_SHIFT",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "mode": mode,
                "target_date_wib": date_wib,
                "released_shift_ids": released_shift_ids,
                "removed_shift_ids": removed_shift_ids,
            },
        )
        _save_unlocked(path, state)
        return {
            "worker_id": wid,
            "mode": mode,
            "target_date_wib": date_wib,
            "released_shift_ids": released_shift_ids,
            "removed_shift_ids": removed_shift_ids,
            "released_count": len(released_shift_ids),
            "removed_count": len(removed_shift_ids),
            "employee": _sanitize_employee(emp),
        }
