"""Server-authoritative Pertahanan Benteng mini-game backed by Work profile transactions."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import work_coin_pool
import work_service as work
from file_lock import write_json_atomic, write_text_atomic


DIFFICULTIES = ("easy", "normal", "hard")
DIFFICULTY_LABELS = {
    "easy": "Mudah",
    "normal": "Normal",
    "hard": "Sulit",
}
UPGRADE_CHOICES = ("double_shot", "repair")
FINISH_OUTCOMES = ("victory", "defeat", "abandoned")
ACTIVE_STATUSES = ("playing", "awaiting_upgrade", "boss")

AUDIT_NAME = "work_shooter_audit.jsonl"
AUDIT_CATEGORIES = frozenset({
    "WORK_SHOOTER_START",
    "WORK_SHOOTER_STAGE_CLEAR",
    "WORK_SHOOTER_UPGRADE",
    "WORK_SHOOTER_FINISH",
    "WORK_SHOOTER_EXPIRE",
    "WORK_SHOOTER_CONFIG",
    "WORK_SHOOTER_POOL",
})

RUN_TTL_SECONDS = 15 * 60
_CLOSED_RUNS_LIMIT = 64

SHOOTER_POOL_INSUFFICIENT_MSG = (
    "Kas Pertahanan Benteng sedang tidak mencukupi untuk hadiah maksimal. "
    "Pilih tingkat lebih rendah atau tunggu pengisian kas."
)

WEAPON_SPEC = {
    "base_fire_interval_ms": 200,
    "base_bullet_damage": 15,
    "max_double_shot_level": 3,
    "bullets_per_shot_formula": "1 + double_shot_level",
    "shots_fired_unit": "projectiles",
    "repair_mode": "flat_clamped",
    "shield_bonus_ratio": 0.0,
    "max_barrier_hp_ratio": 1.0,
    "stage_min_duration_floor_s": 1.5,
    "stage_min_hp_per_mob_multiplier": 1.4,
    "stage_min_duration_dps_ratio": 0.75,
    "stage_min_spawn_interval_s": 0.25,
    "boss_min_duration_floor_s": 3.0,
    "boss_min_duration_ratio": 0.75,
    "fire_rate_tolerance": 1.25,
}

_DEFAULT_BARRIER_REPAIR_AMOUNTS = {
    "easy": 35,
    "normal": 45,
    "hard": 55,
}

_CONFIG_INT_BOUNDS = {
    "entry_cost": (1, 10_000_000),
    "stage_count": (1, 10),
    "stage_seconds": (10, 90),
    "stage_reward": (0, 10_000_000),
    "boss_reward": (0, 10_000_000),
    "mobs_per_stage": (4, 60),
    "boss_mobs_count": (0, 60),
    "barrier_hp": (20, 100_000),
    "barrier_repair_amount": (1, 100_000),
    "boss_hp": (50, 1_000_000),
}
_DIFFICULTY_CFG_KEYS = frozenset({"enabled", *_CONFIG_INT_BOUNDS.keys()})

_DEFAULT_CONFIG = {
    "difficulties": {
        "easy": {
            "enabled": True,
            "entry_cost": 25,
            "stage_count": 3,
            "stage_seconds": 20,
            "stage_reward": 15,
            "boss_reward": 90,
            "mobs_per_stage": 12,
            "boss_mobs_count": 10,
            "barrier_hp": 120,
            "barrier_repair_amount": 35,
            "boss_hp": 450,
        },
        "normal": {
            "enabled": True,
            "entry_cost": 50,
            "stage_count": 4,
            "stage_seconds": 25,
            "stage_reward": 20,
            "boss_reward": 95,
            "mobs_per_stage": 18,
            "boss_mobs_count": 16,
            "barrier_hp": 140,
            "barrier_repair_amount": 45,
            "boss_hp": 750,
        },
        "hard": {
            "enabled": True,
            "entry_cost": 75,
            "stage_count": 5,
            "stage_seconds": 30,
            "stage_reward": 25,
            "boss_reward": 100,
            "mobs_per_stage": 24,
            "boss_mobs_count": 22,
            "barrier_hp": 160,
            "barrier_repair_amount": 55,
            "boss_hp": 1100,
        },
    },
    "revision": 0,
}

_STAT_COUNTER_KEYS = (
    "total_in",
    "total_out",
    "rounds_started",
    "rounds_victory",
    "rounds_defeat",
    "rounds_abandoned",
    "rounds_expired",
    "total_topup",
    "total_withdraw",
)
_DEFAULT_POOL_STATS = {
    "total_in": 0,
    "total_out": 0,
    "net": 0,
    "rounds_started": 0,
    "rounds_victory": 0,
    "rounds_defeat": 0,
    "rounds_abandoned": 0,
    "rounds_expired": 0,
    "total_topup": 0,
    "total_withdraw": 0,
}

_logger = logging.getLogger(__name__)


class ShooterError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ═══════════════════════════════════════════════════════════════
# WAKTU, SENJATA & VALIDATOR DASAR
# ═══════════════════════════════════════════════════════════════

def _now_dt(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        raise ShooterError("Parameter waktu tidak valid.", 400)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _format_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_ts(raw: str) -> datetime:
    if type(raw) is not str or not raw.strip():
        raise work.WorkServiceError("Timestamp ronde Pertahanan Benteng tidak valid.")
    text = raw.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise work.WorkServiceError("Timestamp ronde Pertahanan Benteng rusak.") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _require_strict_int(value, field_name: str, *, min_val: int | None = None, max_val: int | None = None) -> int:
    if type(value) is not int:
        raise ShooterError(f"{field_name} harus berupa bilangan bulat murni.", 400)
    if min_val is not None and value < min_val:
        raise ShooterError(f"{field_name} minimal {min_val}.", 400)
    if max_val is not None and value > max_val:
        raise ShooterError(f"{field_name} maksimal {max_val}.", 400)
    return value


def _require_run_id(run_id) -> str:
    if type(run_id) is not str or not run_id.strip():
        raise ShooterError("run_id tidak valid.", 400)
    return run_id.strip()


def _bullets_per_shot(double_shot_level: int) -> int:
    return 1 + double_shot_level


def _max_theoretical_dps(double_shot_level: int) -> float:
    shots_per_second = 1000.0 / WEAPON_SPEC["base_fire_interval_ms"]
    return _bullets_per_shot(double_shot_level) * shots_per_second * WEAPON_SPEC["base_bullet_damage"]


def _max_barrier_hp(base_barrier_hp: int, repair_count: int = 0) -> int:
    return int(base_barrier_hp)


def _run_barrier_repair_amount(run: dict) -> int:
    barrier_hp = int(run["barrier_hp"])
    raw = run.get("barrier_repair_amount")
    if type(raw) is int and 1 <= raw <= barrier_hp:
        return raw
    default_amt = _DEFAULT_BARRIER_REPAIR_AMOUNTS.get(run.get("difficulty", "normal"), 45)
    return min(default_amt, barrier_hp)


def _min_stage_duration_s(run: dict) -> float:
    diff_scale = {"easy": 1.0, "normal": 1.12, "hard": 1.35}.get(run.get("difficulty", "easy"), 1.0)
    stage_idx = max(1, int(run.get("current_stage", 1)))
    stage_scale = 1.0 + (stage_idx - 1) * 0.18
    mobs_count = int(run["mobs_per_stage"])
    min_mob_hp = (
        WEAPON_SPEC["base_bullet_damage"]
        * WEAPON_SPEC["stage_min_hp_per_mob_multiplier"]
        * diff_scale
        * stage_scale
    )
    max_dps = _max_theoretical_dps(run["double_shot_level"])
    dps_floor = ((mobs_count * min_mob_hp) / max_dps) * WEAPON_SPEC["stage_min_duration_dps_ratio"]
    spawn_floor = mobs_count * WEAPON_SPEC["stage_min_spawn_interval_s"]
    return max(WEAPON_SPEC["stage_min_duration_floor_s"], dps_floor, spawn_floor)


def _total_max_reward(cfg: dict) -> int:
    return cfg["stage_count"] * cfg["stage_reward"] + cfg["boss_reward"]


# ═══════════════════════════════════════════════════════════════
# KONFIGURASI & STORAGE HELPERS
# ═══════════════════════════════════════════════════════════════

def _validate_difficulty_cfg(
    difficulty: str,
    raw: dict,
    *,
    existing_cfg: dict | None = None,
    allow_missing_repair_amount: bool = False,
) -> dict:
    if not isinstance(raw, dict):
        raise ShooterError(f"Konfigurasi tingkat '{difficulty}' harus berupa objek.", 400)
    keys = set(raw.keys())
    allowed = _DIFFICULTY_CFG_KEYS | {"label"}
    unknown = keys - allowed
    if unknown:
        raise ShooterError(f"Field tidak dikenal pada tingkat '{difficulty}': {', '.join(sorted(unknown))}.", 400)
    missing = _DIFFICULTY_CFG_KEYS - keys
    can_infer_repair = (
        "barrier_repair_amount" in missing
        and (existing_cfg is not None or allow_missing_repair_amount)
    )
    if can_infer_repair:
        missing = missing - {"barrier_repair_amount"}
    if missing:
        raise ShooterError(f"Field wajib hilang pada tingkat '{difficulty}': {', '.join(sorted(missing))}.", 400)
    if "label" in raw and raw["label"] != DIFFICULTY_LABELS[difficulty]:
        raise ShooterError(f"Label tingkat '{difficulty}' tidak sesuai.", 400)

    enabled = raw["enabled"]
    if type(enabled) is not bool:
        raise ShooterError(f"enabled pada tingkat '{difficulty}' harus berupa boolean.", 400)

    cleaned = {"enabled": enabled}
    for key, (low, high) in _CONFIG_INT_BOUNDS.items():
        if key == "barrier_repair_amount" and key not in raw:
            if existing_cfg is not None:
                cleaned[key] = _require_strict_int(
                    existing_cfg["barrier_repair_amount"],
                    f"{difficulty}.{key}",
                    min_val=low,
                    max_val=high,
                )
            else:
                cleaned[key] = min(_DEFAULT_BARRIER_REPAIR_AMOUNTS[difficulty], cleaned["barrier_hp"])
            continue
        cleaned[key] = _require_strict_int(raw[key], f"{difficulty}.{key}", min_val=low, max_val=high)

    if cleaned["barrier_repair_amount"] > cleaned["barrier_hp"]:
        raise ShooterError(
            f"{difficulty}.barrier_repair_amount ({cleaned['barrier_repair_amount']}) "
            f"tidak boleh melebihi {difficulty}.barrier_hp ({cleaned['barrier_hp']}).",
            400,
        )
    return cleaned


def _validate_config(data: dict, *, allow_missing_repair_amount: bool = False) -> dict:
    if not isinstance(data, dict):
        raise ShooterError("Konfigurasi Pertahanan Benteng harus berupa objek.", 400)
    diffs = data.get("difficulties")
    if not isinstance(diffs, dict) or set(diffs.keys()) != set(DIFFICULTIES):
        raise ShooterError("Konfigurasi harus memuat tepat tingkat easy, normal, dan hard.", 400)
    return {
        "difficulties": {
            diff: _validate_difficulty_cfg(
                diff, diffs[diff], allow_missing_repair_amount=allow_missing_repair_amount
            )
            for diff in DIFFICULTIES
        }
    }


def _config(store: dict) -> dict:
    raw = store.get("shooter_config")
    if raw is None:
        return copy.deepcopy(_DEFAULT_CONFIG)
    try:
        if not isinstance(raw, dict) or type(raw.get("revision")) is not int or raw["revision"] < 0:
            raise ShooterError("Revisi tidak valid.")
        validated = _validate_config(raw, allow_missing_repair_amount=True)
        return {**validated, "revision": raw["revision"]}
    except ShooterError as exc:
        raise work.WorkServiceError("Konfigurasi Pertahanan Benteng sementara tidak tersedia.") from exc


def _shooter_pool_balance(store: dict) -> int:
    value = store.get("shooter_pool_balance", 0)
    if type(value) is not int or value < 0:
        raise work.WorkServiceError("Saldo kas Pertahanan Benteng sementara tidak tersedia.")
    return value


def _shooter_pool_stats(store: dict) -> dict:
    raw = store.get("shooter_pool_stats", {})
    if not isinstance(raw, dict):
        raise work.WorkServiceError("Statistik kas Pertahanan Benteng sementara tidak tersedia.")
    stats = {}
    for key in _STAT_COUNTER_KEYS:
        val = raw.get(key, 0)
        if type(val) is not int or val < 0:
            raise work.WorkServiceError("Statistik kas Pertahanan Benteng sementara tidak tersedia.")
        stats[key] = val
    stats["net"] = stats["total_in"] - stats["total_out"]
    return stats


def _raw_stats_for_write(store: dict) -> dict:
    return copy.deepcopy(_shooter_pool_stats(store))


def _active_runs(store: dict) -> dict:
    runs = store.setdefault("shooter_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Pertahanan Benteng tidak valid.")
    return runs


def _closed_runs(store: dict) -> dict:
    closed = store.setdefault("shooter_recent_closed_runs", {})
    if not isinstance(closed, dict):
        raise work.WorkServiceError("Data riwayat ronde Pertahanan Benteng tidak valid.")
    return closed


def _record_closed_run(store: dict, run_id: str, status: str) -> None:
    closed = _closed_runs(store)
    closed[run_id] = status
    while len(closed) > _CLOSED_RUNS_LIMIT:
        del closed[next(iter(closed))]


def _remaining_reservation(run: dict) -> int:
    return max(0, run["total_max_reward"] - run["paid_partial_reward"])


def _reserved_pool(store: dict) -> int:
    runs = store.get("shooter_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Pertahanan Benteng tidak valid.")
    return sum(_remaining_reservation(run) for run in runs.values() if isinstance(run, dict))


def _find_user_active_run(store: dict, username: str) -> tuple[str | None, dict | None]:
    runs = store.get("shooter_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Pertahanan Benteng tidak valid.")
    for run_id, run in runs.items():
        if isinstance(run, dict) and run.get("worker") == username:
            return run_id, run
    return None, None


def _public_difficulty(difficulty: str, cfg: dict, available_pool: int) -> dict:
    total_max = _total_max_reward(cfg)
    return {
        "label": DIFFICULTY_LABELS[difficulty],
        **cfg,
        "total_max_reward": total_max,
        "pool_ready": bool(cfg["enabled"] and available_pool >= total_max),
    }


def _public_run(run: dict | None) -> dict | None:
    if run is None:
        return None
    return {
        "run_id": run["run_id"],
        "difficulty": run["difficulty"],
        "difficulty_label": DIFFICULTY_LABELS[run["difficulty"]],
        "status": run["status"],
        "entry_cost": run["entry_cost"],
        "stage_count": run["stage_count"],
        "stage_seconds": run["stage_seconds"],
        "stage_reward": run["stage_reward"],
        "boss_reward": run["boss_reward"],
        "total_max_reward": run["total_max_reward"],
        "mobs_per_stage": run["mobs_per_stage"],
        "boss_mobs_count": run["boss_mobs_count"],
        "barrier_hp": run["barrier_hp"],
        "barrier_repair_amount": _run_barrier_repair_amount(run),
        "max_barrier_hp": _max_barrier_hp(run["barrier_hp"], run["repair_count"]),
        "boss_hp": run["boss_hp"],
        "current_stage": run["current_stage"],
        "cleared_stages": run["cleared_stages"],
        "double_shot_level": run["double_shot_level"],
        "repair_count": run["repair_count"],
        "paid_partial_reward": run["paid_partial_reward"],
        "remaining_reservation": _remaining_reservation(run),
        "phase_started_at": run["phase_started_at"],
        "last_activity_at": run["last_activity_at"],
        "expires_at": run["expires_at"],
    }


def _main_pool_balance_readonly() -> int | None:
    try:
        data_dir = os.path.dirname(work.WORK_PROFILES_PATH)
        return work_coin_pool.get_pool_status(data_folder=data_dir)["balance_coin"]
    except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError, ValueError) as exc:
        _logger.warning("Saldo kas utama /work gagal dibaca (%s).", type(exc).__name__)
        return None


def _commit(store: dict) -> None:
    write_json_atomic(work.WORK_PROFILES_PATH, store)
    try:
        lines = (
            json.dumps(entry, ensure_ascii=False)
            for entry in reversed(store["audit_log"])
            if isinstance(entry, dict) and entry.get("category") in AUDIT_CATEGORIES
        )
        audit_path = Path(work.WORK_PROFILES_PATH).with_name(AUDIT_NAME)
        write_text_atomic(str(audit_path), "".join(line + "\n" for line in lines))
    except OSError:
        _logger.warning("Ekspor JSONL Pertahanan Benteng akan diperbarui pada transaksi berikutnya.", exc_info=True)


# ═══════════════════════════════════════════════════════════════
# PEMBERSIHAN RONDE KEDALUWARSA (TTL)
# ═══════════════════════════════════════════════════════════════

def _expire_stale_runs_unlocked(store: dict, *, now: datetime | None = None) -> list[dict]:
    runs = store.get("shooter_active_runs")
    if not isinstance(runs, dict) or not runs:
        return []
    now_dt = _now_dt(now)
    expired_ids = []
    for run_id, run in runs.items():
        if not isinstance(run, dict):
            continue
        last_activity = _parse_ts(run["last_activity_at"])
        if (now_dt - last_activity).total_seconds() >= RUN_TTL_SECONDS:
            expired_ids.append(run_id)
    if not expired_ids:
        return []

    pool_balance = _shooter_pool_balance(store)
    stats = _raw_stats_for_write(store)
    expired_records = []
    for run_id in expired_ids:
        run = runs.pop(run_id)
        released = _remaining_reservation(run)
        _record_closed_run(store, run_id, "expired")
        stats["rounds_expired"] += 1
        work._append_audit(store, {
            "category": "WORK_SHOOTER_EXPIRE",
            "title": "Ronde Pertahanan Benteng kedaluwarsa",
            "run_id": run_id,
            "worker": run["worker"],
            "difficulty": run["difficulty"],
            "previous_status": run["status"],
            "cleared_stages": run["cleared_stages"],
            "paid_partial_reward": run["paid_partial_reward"],
            "released_reservation_coin": released,
            "shooter_pool_before_coin": pool_balance,
            "shooter_pool_after_coin": pool_balance,
            "shooter_pool_delta_coin": 0,
        })
        expired_records.append(run)
    store["shooter_pool_stats"] = stats
    return expired_records


def cleanup_expired_runs(*, now: datetime | None = None) -> int:
    """Bersihkan ronde aktif yang melewati TTL 15 menit dan lepas sisa reservasinya."""
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        expired = _expire_stale_runs_unlocked(store, now=now)
        if expired:
            _commit(store)
        return len(expired)


# ═══════════════════════════════════════════════════════════════
# OTORISASI & STATE PAYLOAD
# ═══════════════════════════════════════════════════════════════

def _authorize(token: str, store: dict, required_role: str) -> dict:
    role, info, error = work._resolve_session_unlocked(token, store, read_only=True)
    if not info:
        raise ShooterError(error or "Sesi Work Hub tidak valid. Silakan masuk kembali.", 401)
    if role != required_role:
        message = (
            "Akses khusus Admin Work Hub."
            if required_role == "work_admin"
            else "Pertahanan Benteng khusus pekerja Work Hub."
        )
        raise ShooterError(message, 403)
    return info


def resolve_session_role(token: str) -> tuple[str, dict]:
    """Validasi sesi read-only untuk endpoint gabungan GET /state."""
    work._ensure_work_portal_available()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        role, info, error = work._resolve_session_unlocked(token, store, read_only=True)
        if not info or role not in ("worker", "work_admin"):
            raise ShooterError(error or "Sesi Work Hub tidak valid. Silakan masuk kembali.", 401)
        return role, info


def authorize_session(token: str, *, admin: bool = False) -> dict:
    """Validasi sesi dan role secara read-only (digunakan sebelum cek Origin/CSRF)."""
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        return _authorize(token, store, "work_admin" if admin else "worker")


def _admin_state_payload(
    store: dict,
    config: dict,
    *,
    actor_username: str | None = None,
    main_pool_balance: int | None = None,
) -> dict:
    pool_balance = _shooter_pool_balance(store)
    reserved = _reserved_pool(store)
    available = pool_balance - reserved
    if main_pool_balance is None:
        main_pool_balance = _main_pool_balance_readonly()
    difficulties_payload = {
        diff: _public_difficulty(diff, config["difficulties"][diff], available)
        for diff in DIFFICULTIES
    }
    pool_ready_map = {diff: difficulties_payload[diff]["pool_ready"] for diff in DIFFICULTIES}
    max_active_payout = max(
        (_total_max_reward(cfg) for cfg in config["difficulties"].values() if cfg["enabled"]),
        default=0,
    )
    own_balance = 0
    own_run = None
    if actor_username:
        prof = store.get("profiles", {}).get(actor_username)
        if isinstance(prof, dict) and type(prof.get("celeste_coin")) is int:
            own_balance = prof["celeste_coin"]
        _, own_run = _find_user_active_run(store, actor_username)

    runs = store.get("shooter_active_runs", {})
    return {
        "difficulties": difficulties_payload,
        "pool_ready": pool_ready_map,
        "revision": config["revision"],
        "weapon_spec": copy.deepcopy(WEAPON_SPEC),
        "balance_coin": own_balance,
        "active_run": _public_run(own_run),
        "shooter_pool_balance": pool_balance,
        "reserved_pool": reserved,
        "available_pool": available,
        "main_pool_balance": main_pool_balance,
        "max_active_payout": max_active_payout,
        "pool_low": available < max_active_payout,
        "pool_stats": _shooter_pool_stats(store),
        "active_runs_count": len(runs) if isinstance(runs, dict) else 0,
    }


def get_state(token: str, *, admin: bool = False, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "work_admin" if admin else "worker")
        expired = _expire_stale_runs_unlocked(store, now=now)
        if expired:
            _commit(store)
        config = _config(store)
        if admin:
            return _admin_state_payload(store, config, actor_username=info["username"])

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_balance = _shooter_pool_balance(store)
        available = pool_balance - _reserved_pool(store)
        difficulties_payload = {
            diff: _public_difficulty(diff, config["difficulties"][diff], available)
            for diff in DIFFICULTIES
        }
        pool_ready_map = {diff: difficulties_payload[diff]["pool_ready"] for diff in DIFFICULTIES}
        _, own_run = _find_user_active_run(store, info["bank_username"])
        return {
            "difficulties": difficulties_payload,
            "pool_ready": pool_ready_map,
            "weapon_spec": copy.deepcopy(WEAPON_SPEC),
            "balance_coin": profile["celeste_coin"],
            "active_run": _public_run(own_run),
        }


# ═══════════════════════════════════════════════════════════════
# KONFIGURASI ADMIN
# ═══════════════════════════════════════════════════════════════

def update_config(token: str, data: dict) -> dict:
    work._ensure_work_portal_available()
    if not isinstance(data, dict):
        raise ShooterError("Payload konfigurasi tidak valid.", 400)
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        expired = _expire_stale_runs_unlocked(store)
        current = _config(store)

        if "revision" not in data or data["revision"] is None:
            if expired:
                _commit(store)
            raise ShooterError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)
        revision = data["revision"]
        if isinstance(revision, bool) or type(revision) is not int:
            if expired:
                _commit(store)
            raise ShooterError("revision harus berupa bilangan bulat.", 400)
        if revision != current["revision"]:
            if expired:
                _commit(store)
            raise ShooterError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)

        incoming_diffs = data.get("difficulties")
        if not isinstance(incoming_diffs, dict) or not incoming_diffs:
            if expired:
                _commit(store)
            raise ShooterError("Field difficulties wajib berupa objek tidak kosong.", 400)
        unknown_diffs = set(incoming_diffs.keys()) - set(DIFFICULTIES)
        if unknown_diffs:
            if expired:
                _commit(store)
            raise ShooterError(
                f"Tingkat kesulitan tidak dikenal: {', '.join(sorted(unknown_diffs))}.", 400
            )

        merged_diffs = copy.deepcopy(current["difficulties"])
        try:
            for diff, raw_cfg in incoming_diffs.items():
                merged_diffs[diff] = _validate_difficulty_cfg(
                    diff, raw_cfg, existing_cfg=current["difficulties"][diff]
                )
        except ShooterError:
            if expired:
                _commit(store)
            raise

        updated = {"difficulties": merged_diffs, "revision": current["revision"]}
        if updated == current:
            if expired:
                _commit(store)
            return _admin_state_payload(store, current, actor_username=admin["username"])

        updated["revision"] += 1
        store["shooter_config"] = updated
        pool_balance = _shooter_pool_balance(store)
        work._append_audit(store, {
            "category": "WORK_SHOOTER_CONFIG",
            "title": "Pengaturan Pertahanan Benteng diubah",
            "admin_username": admin["username"],
            "before": current,
            "after": updated,
            "shooter_pool_before_coin": pool_balance,
            "shooter_pool_after_coin": pool_balance,
            "shooter_pool_delta_coin": 0,
        })
        _commit(store)
        return _admin_state_payload(store, updated, actor_username=admin["username"])


# ═══════════════════════════════════════════════════════════════
# ALUR RONDE SERVER-AUTHORITATIVE
# ═══════════════════════════════════════════════════════════════

def _lookup_owned_active_run(store: dict, run_id: str, username: str, expired_records: list[dict]) -> dict:
    runs = _active_runs(store)
    run = runs.get(run_id)
    if run is None:
        if any(item.get("run_id") == run_id for item in expired_records):
            _commit(store)
            raise ShooterError("Ronde Pertahanan Benteng telah kedaluwarsa.", 409)
        closed_status = _closed_runs(store).get(run_id)
        if closed_status is not None:
            if expired_records:
                _commit(store)
            raise ShooterError(f"Ronde Pertahanan Benteng sudah ditutup ({closed_status}).", 409)
        if expired_records:
            _commit(store)
        raise ShooterError("Ronde Pertahanan Benteng tidak ditemukan.", 404)
    if run.get("worker") != username:
        if expired_records:
            _commit(store)
        raise ShooterError("Ronde ini bukan milik akun Anda.", 403)
    return run


def start(token: str, difficulty: str, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    now_dt = _now_dt(now)
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)

        if type(difficulty) is not str or difficulty not in DIFFICULTIES:
            if expired:
                _commit(store)
            raise ShooterError("Pilih tingkat kesulitan easy, normal, atau hard.", 400)

        config = _config(store)
        diff_cfg = config["difficulties"][difficulty]
        if not diff_cfg["enabled"]:
            if expired:
                _commit(store)
            raise ShooterError("Tingkat kesulitan tersebut sedang dinonaktifkan.", 422)

        username = info["bank_username"]
        existing_id, _ = _find_user_active_run(store, username)
        if existing_id is not None:
            if expired:
                _commit(store)
            raise ShooterError("Selesaikan atau batalkan ronde Pertahanan Benteng yang masih aktif.", 409)

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        entry_cost = diff_cfg["entry_cost"]
        total_max = _total_max_reward(diff_cfg)
        pool_before = _shooter_pool_balance(store)
        reserved_before = _reserved_pool(store)
        available_before = pool_before - reserved_before

        if profile["celeste_coin"] < entry_cost:
            if expired:
                _commit(store)
            raise ShooterError("Saldo Celeste Coin tidak cukup.", 409)
        if available_before < total_max:
            if expired:
                _commit(store)
            raise ShooterError(SHOOTER_POOL_INSUFFICIENT_MSG, 409)

        user_before = profile["celeste_coin"]
        user_after = user_before - entry_cost
        pool_after = pool_before + entry_cost
        profile["celeste_coin"] = user_after
        store["shooter_pool_balance"] = pool_after

        stats = _raw_stats_for_write(store)
        stats["total_in"] += entry_cost
        stats["net"] = stats["total_in"] - stats["total_out"]
        stats["rounds_started"] += 1
        store["shooter_pool_stats"] = stats

        run_id = secrets.token_hex(16)
        now_iso = _format_ts(now_dt)
        expires_iso = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))
        run = {
            "run_id": run_id,
            "worker": username,
            "difficulty": difficulty,
            "status": "playing",
            "entry_cost": entry_cost,
            "stage_count": diff_cfg["stage_count"],
            "stage_seconds": diff_cfg["stage_seconds"],
            "stage_reward": diff_cfg["stage_reward"],
            "boss_reward": diff_cfg["boss_reward"],
            "total_max_reward": total_max,
            "mobs_per_stage": diff_cfg["mobs_per_stage"],
            "boss_mobs_count": diff_cfg["boss_mobs_count"],
            "barrier_hp": diff_cfg["barrier_hp"],
            "barrier_repair_amount": diff_cfg["barrier_repair_amount"],
            "boss_hp": diff_cfg["boss_hp"],
            "current_stage": 1,
            "cleared_stages": 0,
            "double_shot_level": 0,
            "repair_count": 0,
            "paid_partial_reward": 0,
            "phase_started_at": now_iso,
            "last_activity_at": now_iso,
            "expires_at": expires_iso,
        }
        _active_runs(store)[run_id] = run

        work._record_activity_unlocked(
            store, profile, "WORK_SHOOTER_START",
            f"Pertahanan Benteng ({DIFFICULTY_LABELS[difficulty]})", -entry_cost, 0,
            run_id=run_id,
            difficulty=difficulty,
            entry_cost=entry_cost,
            reserved_reward_coin=total_max,
            balance_before_coin=user_before,
            balance_after_coin=user_after,
            shooter_pool_before_coin=pool_before,
            shooter_pool_after_coin=pool_after,
            shooter_pool_delta_coin=entry_cost,
        )
        _commit(store)
        return {
            **_public_run(run),
            "balance_coin": user_after,
            "weapon_spec": copy.deepcopy(WEAPON_SPEC),
        }


def stage_clear(token: str, run_id: str, stage_index: int, telemetry: dict, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    stage_idx = _require_strict_int(stage_index, "stage_index", min_val=1)
    if not isinstance(telemetry, dict):
        raise ShooterError("Telemetri stage wajib berupa objek.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] != "playing":
            if expired:
                _commit(store)
            raise ShooterError("Ronde tidak sedang berada pada fase stage.", 409)
        expected_stage = run["cleared_stages"] + 1
        if stage_idx != expected_stage:
            if expired:
                _commit(store)
            raise ShooterError(f"Urutan stage tidak valid (harus stage {expected_stage}).", 409)

        elapsed_s = (now_dt - _parse_ts(run["phase_started_at"])).total_seconds()
        min_stage_s = _min_stage_duration_s(run)
        if elapsed_s < min_stage_s:
            if expired:
                _commit(store)
            raise ShooterError("Klaim stage terlalu cepat.", 400)

        bullets_per_shot = _bullets_per_shot(run["double_shot_level"])
        shots_per_second = 1000.0 / WEAPON_SPEC["base_fire_interval_ms"]
        effective_duration = max(elapsed_s, min_stage_s)
        max_stage_shots = int(
            (effective_duration + 2.0) * shots_per_second * bullets_per_shot * WEAPON_SPEC["fire_rate_tolerance"]
        ) + bullets_per_shot
        max_hp = _max_barrier_hp(run["barrier_hp"], run["repair_count"])
        expected_mobs = _require_strict_int(run["mobs_per_stage"], "mobs_per_stage", min_val=1)

        try:
            mobs_killed = _require_strict_int(
                telemetry.get("mobs_killed"), "mobs_killed", min_val=0
            )
            if mobs_killed != expected_mobs:
                raise ShooterError(
                    f"mobs_killed ({mobs_killed}) harus sama dengan mobs_per_stage ({expected_mobs}).",
                    400,
                )
            shots_fired = _require_strict_int(
                telemetry.get("shots_fired"), "shots_fired", min_val=mobs_killed, max_val=max_stage_shots
            )
            mob_hits = _require_strict_int(
                telemetry.get("mob_hits"), "mob_hits", min_val=mobs_killed, max_val=shots_fired
            )
            barrier_hp_after = _require_strict_int(
                telemetry.get("barrier_hp_after"), "barrier_hp_after", min_val=1, max_val=max_hp
            )
        except ShooterError:
            if expired:
                _commit(store)
            raise

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        reward = run["stage_reward"]
        pool_before = _shooter_pool_balance(store)
        if pool_before < reward:
            if expired:
                _commit(store)
            raise work.WorkServiceError("Saldo kas Pertahanan Benteng tidak mencukupi untuk hadiah stage.")

        user_before = profile["celeste_coin"]
        user_after = user_before + reward
        pool_after = pool_before - reward
        profile["celeste_coin"] = user_after
        store["shooter_pool_balance"] = pool_after

        stats = _raw_stats_for_write(store)
        stats["total_out"] += reward
        stats["net"] = stats["total_in"] - stats["total_out"]
        store["shooter_pool_stats"] = stats

        now_iso = _format_ts(now_dt)
        run["paid_partial_reward"] += reward
        run["cleared_stages"] += 1
        run["status"] = "awaiting_upgrade"
        run["last_activity_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))
        next_phase = "boss" if run["cleared_stages"] >= run["stage_count"] else "stage"

        work._record_activity_unlocked(
            store, profile, "WORK_SHOOTER_STAGE_CLEAR",
            f"Pertahanan Benteng — Stage {stage_idx} lulus", reward, 0,
            run_id=clean_run_id,
            difficulty=run["difficulty"],
            stage_index=stage_idx,
            stage_reward_coin=reward,
            next_phase=next_phase,
            mobs_killed=mobs_killed,
            mobs_per_stage=expected_mobs,
            shots_fired=shots_fired,
            mob_hits=mob_hits,
            barrier_hp_after=barrier_hp_after,
            elapsed_seconds=round(elapsed_s, 3),
            balance_before_coin=user_before,
            balance_after_coin=user_after,
            shooter_pool_before_coin=pool_before,
            shooter_pool_after_coin=pool_after,
            shooter_pool_delta_coin=-reward,
        )
        _commit(store)
        return {
            **_public_run(run),
            "stage_reward_coin": reward,
            "next_phase": next_phase,
            "balance_coin": user_after,
        }


def choose_upgrade(token: str, run_id: str, upgrade_choice: str, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    if type(upgrade_choice) is not str or upgrade_choice not in UPGRADE_CHOICES:
        raise ShooterError("Pilihan upgrade harus 'double_shot' atau 'repair'.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] != "awaiting_upgrade":
            if expired:
                _commit(store)
            raise ShooterError("Upgrade hanya dapat dipilih setelah stage lulus.", 409)

        if upgrade_choice == "double_shot":
            run["double_shot_level"] = min(
                run["double_shot_level"] + 1, WEAPON_SPEC["max_double_shot_level"]
            )
        else:
            run["repair_count"] += 1

        if run["cleared_stages"] < run["stage_count"]:
            run["status"] = "playing"
            run["current_stage"] = run["cleared_stages"] + 1
        else:
            run["status"] = "boss"

        now_iso = _format_ts(now_dt)
        run["phase_started_at"] = now_iso
        run["last_activity_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_balance = _shooter_pool_balance(store)
        work._record_activity_unlocked(
            store, profile, "WORK_SHOOTER_UPGRADE",
            f"Pertahanan Benteng — Upgrade {upgrade_choice}", 0, 0,
            run_id=clean_run_id,
            difficulty=run["difficulty"],
            upgrade_choice=upgrade_choice,
            double_shot_level=run["double_shot_level"],
            repair_count=run["repair_count"],
            next_status=run["status"],
            shooter_pool_before_coin=pool_balance,
            shooter_pool_after_coin=pool_balance,
            shooter_pool_delta_coin=0,
        )
        _commit(store)
        return {
            **_public_run(run),
            "upgrade_choice": upgrade_choice,
            "balance_coin": profile["celeste_coin"],
        }


def finish(token: str, run_id: str, outcome: str, telemetry: dict | None = None, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    if type(outcome) is not str or outcome not in FINISH_OUTCOMES:
        raise ShooterError("outcome harus 'victory', 'defeat', atau 'abandoned'.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_before = _shooter_pool_balance(store)
        user_before = profile["celeste_coin"]
        released = _remaining_reservation(run)
        audit_extra: dict = {}

        if outcome == "victory":
            if run["status"] != "boss" or run["cleared_stages"] != run["stage_count"]:
                if expired:
                    _commit(store)
                raise ShooterError("Kemenangan hanya dapat diklaim pada fase Boss setelah seluruh stage lulus.", 409)
            if not isinstance(telemetry, dict):
                if expired:
                    _commit(store)
                raise ShooterError("Telemetri Boss wajib berupa objek.", 400)

            elapsed_s = (now_dt - _parse_ts(run["phase_started_at"])).total_seconds()
            bullets_per_shot = _bullets_per_shot(run["double_shot_level"])
            shots_per_second = 1000.0 / WEAPON_SPEC["base_fire_interval_ms"]
            max_dps = _max_theoretical_dps(run["double_shot_level"])
            min_boss_s = max(
                WEAPON_SPEC["boss_min_duration_floor_s"],
                (run["boss_hp"] / max_dps) * WEAPON_SPEC["boss_min_duration_ratio"],
            )
            if elapsed_s < min_boss_s:
                if expired:
                    _commit(store)
                raise ShooterError("Klaim kemenangan Boss terlalu cepat.", 400)

            max_boss_shots = int(
                (elapsed_s + 2.0) * shots_per_second * bullets_per_shot * WEAPON_SPEC["fire_rate_tolerance"]
            ) + bullets_per_shot
            try:
                shots_fired = _require_strict_int(
                    telemetry.get("shots_fired"), "shots_fired", min_val=1, max_val=max_boss_shots
                )
                damage_dealt_boss = _require_strict_int(
                    telemetry.get("damage_dealt_boss"),
                    "damage_dealt_boss",
                    min_val=run["boss_hp"],
                )
                if damage_dealt_boss > shots_fired * WEAPON_SPEC["base_bullet_damage"]:
                    raise ShooterError("damage_dealt_boss melebihi batas damage proyektil.", 400)
                if "barrier_hp_after" in telemetry:
                    max_hp = _max_barrier_hp(run["barrier_hp"], run["repair_count"])
                    audit_extra["barrier_hp_after"] = _require_strict_int(
                        telemetry.get("barrier_hp_after"), "barrier_hp_after", min_val=1, max_val=max_hp
                    )
            except ShooterError:
                if expired:
                    _commit(store)
                raise

            reward = run["boss_reward"]
            if pool_before < reward:
                if expired:
                    _commit(store)
                raise work.WorkServiceError("Saldo kas Pertahanan Benteng tidak mencukupi untuk bonus Boss.")

            user_after = user_before + reward
            pool_after = pool_before - reward
            profile["celeste_coin"] = user_after
            store["shooter_pool_balance"] = pool_after
            stats = _raw_stats_for_write(store)
            stats["total_out"] += reward
            stats["net"] = stats["total_in"] - stats["total_out"]
            stats["rounds_victory"] += 1
            store["shooter_pool_stats"] = stats
            audit_extra.update(
                shots_fired=shots_fired,
                damage_dealt_boss=damage_dealt_boss,
                elapsed_seconds=round(elapsed_s, 3),
                boss_reward_coin=reward,
            )
            title = f"Pertahanan Benteng ({DIFFICULTY_LABELS[run['difficulty']]}) — Menang"
        else:
            if run["status"] not in ACTIVE_STATUSES:
                if expired:
                    _commit(store)
                raise ShooterError("Ronde tidak sedang aktif.", 409)
            reward = 0
            user_after = user_before
            pool_after = pool_before
            stats = _raw_stats_for_write(store)
            stats["rounds_defeat" if outcome == "defeat" else "rounds_abandoned"] += 1
            store["shooter_pool_stats"] = stats
            title = (
                f"Pertahanan Benteng ({DIFFICULTY_LABELS[run['difficulty']]}) — Kalah"
                if outcome == "defeat"
                else f"Pertahanan Benteng ({DIFFICULTY_LABELS[run['difficulty']]}) — Dibatalkan"
            )

        _active_runs(store).pop(clean_run_id, None)
        _record_closed_run(store, clean_run_id, outcome)
        work._record_activity_unlocked(
            store, profile, "WORK_SHOOTER_FINISH", title, reward, 0,
            run_id=clean_run_id,
            difficulty=run["difficulty"],
            outcome=outcome,
            previous_status=run["status"],
            cleared_stages=run["cleared_stages"],
            paid_partial_reward=run["paid_partial_reward"],
            total_reward_coin=run["paid_partial_reward"] + reward,
            released_reservation_coin=released,
            balance_before_coin=user_before,
            balance_after_coin=user_after,
            shooter_pool_before_coin=pool_before,
            shooter_pool_after_coin=pool_after,
            shooter_pool_delta_coin=-reward,
            **audit_extra,
        )
        _commit(store)
        return {
            "run_id": clean_run_id,
            "difficulty": run["difficulty"],
            "outcome": outcome,
            "cleared_stages": run["cleared_stages"],
            "paid_partial_reward": run["paid_partial_reward"],
            "boss_reward_coin": reward,
            "total_reward_coin": run["paid_partial_reward"] + reward,
            "released_reservation_coin": released,
            "balance_coin": user_after,
        }


# ═══════════════════════════════════════════════════════════════
# TRANSFER KAS ADMIN (TOP-UP / WITHDRAW)
# ═══════════════════════════════════════════════════════════════

def transfer_shooter_pool(token: str, action: str, amount: int, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    if action == "top_up":
        norm_action = "topup"
    elif action in ("topup", "withdraw"):
        norm_action = action
    else:
        raise ShooterError("Aksi kas Pertahanan Benteng tidak valid.", 400)
    if type(amount) is not int or amount < 1:
        raise ShooterError("Nominal harus berupa bilangan bulat positif.", 400)
    now_dt = _now_dt(now)

    with work._slot_pool_state_lock() as data_dir:
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)

        shooter_before = _shooter_pool_balance(store)
        reserved = _reserved_pool(store)
        available = shooter_before - reserved
        pool_path = work_coin_pool._resolve_pool_path(data_folder=data_dir)
        pool_exists = os.path.exists(pool_path)
        prev_pool_bytes = Path(pool_path).read_bytes() if pool_exists else None

        if norm_action == "topup":
            if not pool_exists:
                if expired:
                    _commit(store)
                raise ShooterError("Saldo kas utama /work tidak mencukupi.", 409)
            try:
                pool_state = work_coin_pool._load_state_unlocked(pool_path)
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            if main_before < amount:
                if expired:
                    _commit(store)
                raise ShooterError("Saldo kas utama /work tidak mencukupi.", 409)
            pool_delta = -amount
            shooter_after = shooter_before + amount
        else:
            if shooter_before < amount or available < amount:
                if expired:
                    _commit(store)
                raise ShooterError(
                    "Saldo bebas kas Pertahanan Benteng tidak mencukupi (dana sedang direservasi ronde aktif).",
                    409,
                )
            try:
                pool_state = work_coin_pool.ensure_pool_initialized_locked(
                    profiles_snapshot=store, data_folder=data_dir
                )
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            pool_delta = amount
            shooter_after = shooter_before - amount

        try:
            work_coin_pool.apply_shooter_pool_transfer_to_state(
                pool_state, pool_delta, admin["username"], norm_action
            )
        except work_coin_pool.WorkCoinPoolInsufficientBalanceError as exc:
            raise ShooterError(str(exc), 409) from exc
        except work_coin_pool.WorkCoinPoolError as exc:
            raise ShooterError(str(exc), 400) from exc

        main_after = pool_state["balance_coin"]
        store["shooter_pool_balance"] = shooter_after
        stats = _raw_stats_for_write(store)
        if norm_action == "topup":
            stats["total_topup"] += amount
        else:
            stats["total_withdraw"] += amount
        store["shooter_pool_stats"] = stats

        work._append_audit(store, {
            "category": "WORK_SHOOTER_POOL",
            "action": norm_action,
            "title": (
                "Top-Up Kas Pertahanan Benteng"
                if norm_action == "topup"
                else "Tarik Kas Pertahanan Benteng"
            ),
            "admin_username": admin["username"],
            "amount_coin": amount,
            "reserved_pool_coin": reserved,
            "shooter_pool_before_coin": shooter_before,
            "shooter_pool_after_coin": shooter_after,
            "shooter_pool_delta_coin": shooter_after - shooter_before,
            "main_pool_before_coin": main_before,
            "main_pool_after_coin": main_after,
            "main_pool_delta_coin": main_after - main_before,
        })

        work_coin_pool.save_pool_state_locked(pool_state, data_folder=data_dir)
        try:
            _commit(store)
        except Exception:
            try:
                if prev_pool_bytes is not None:
                    work.write_bytes_atomic(pool_path, prev_pool_bytes)
                elif os.path.exists(pool_path):
                    os.unlink(pool_path)
            except OSError:
                _logger.error(
                    "Gagal memulihkan work_coin_pool.json setelah gagal komit Pertahanan Benteng.",
                    exc_info=True,
                )
            raise

        return {
            **_admin_state_payload(
                store, _config(store), actor_username=admin["username"], main_pool_balance=main_after
            ),
            "action": norm_action,
            "amount_coin": amount,
        }
