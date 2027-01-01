"""Server-authoritative solo races backed by the Work profile transaction."""

import json
import logging
import os
import re
import secrets
from pathlib import Path

import work_coin_pool
import work_service as work
from file_lock import write_json_atomic, write_text_atomic


LANES = {
    "marun": "Marun",
    "hitam": "Hitam",
    "merah": "Merah",
    "kuning": "Kuning",
    "hijau": "Hijau",
    "biru_muda": "Biru Muda",
}
MODES = {"random": "Acak (Normal)", "override_once": "Override 1x", "override_locked": "Kunci Pemenang"}
MAX_PAYOUT_MULTIPLIER = 20
MAX_DENOMINATION = 10_000_000
MAX_DENOMINATIONS = 12
AUDIT_NAME = "work_race_audit.jsonl"
RACE_POOL_INSUFFICIENT_MSG = (
    "Kas arena sedang tidak mencukupi untuk hadiah maksimal. "
    "Pilih nominal lebih kecil atau tunggu pengisian kas."
)
_REPLAY_LIMIT = 32
_DEFAULT_POOL_STATS = {
    "total_bet_in_coin": 0,
    "total_payout_out_coin": 0,
    "total_topup_coin": 0,
    "total_withdraw_coin": 0,
}
_DEFAULT_CONFIG = {
    "denominations": [{"amount": n, "enabled": True} for n in (2, 5, 10)],
    "payout_multiplier": 5,
    "mode": "random",
    "winner_color": None,
    "revision": 0,
}
_logger = logging.getLogger(__name__)


class RaceError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _validate_config(data):
    options = data.get("denominations")
    if not isinstance(options, list) or len(options) > MAX_DENOMINATIONS:
        raise RaceError(f"Maksimal {MAX_DENOMINATIONS} nominal balapan.")
    amounts = set()
    for option in options:
        if not isinstance(option, dict) or option.keys() != {"amount", "enabled"}:
            raise RaceError("Format nominal balapan tidak valid.")
        amount = option["amount"]
        if type(amount) is not int or not 1 <= amount <= MAX_DENOMINATION or type(option["enabled"]) is not bool:
            raise RaceError(f"Nominal harus bilangan bulat antara 1 dan {MAX_DENOMINATION:,} Coin.")
        if amount in amounts:
            raise RaceError("Nominal balapan tidak boleh berulang.")
        amounts.add(amount)
    if not any(option["enabled"] for option in options):
        raise RaceError("Sisakan minimal satu nominal aktif.")
    multiplier = data.get("payout_multiplier")
    if type(multiplier) is not int or not 1 <= multiplier <= MAX_PAYOUT_MULTIPLIER:
        raise RaceError(f"Pengali hadiah harus bilangan bulat antara 1 dan {MAX_PAYOUT_MULTIPLIER}.")
    mode, color = data.get("mode"), data.get("winner_color")
    if not isinstance(mode, str) or mode not in MODES:
        raise RaceError("Mode pemenang tidak valid.")
    if mode != "random" and (not isinstance(color, str) or color not in LANES):
        raise RaceError("Pilih warna pemenang untuk mode ini.")
    return {
        "denominations": sorted(options, key=lambda item: item["amount"]),
        "payout_multiplier": multiplier,
        "mode": mode,
        "winner_color": None if mode == "random" else color,
    }


def _config(store):
    data = store.get("race_config", _DEFAULT_CONFIG)
    try:
        if not isinstance(data, dict) or type(data.get("revision")) is not int or data["revision"] < 0:
            raise RaceError("Revisi tidak valid.")
        return {**_validate_config(data), "revision": data["revision"]}
    except RaceError as exc:
        raise work.WorkServiceError("Konfigurasi balapan sementara tidak tersedia.") from exc


def _authorize(token, store, required_role):
    role, info, error = work._resolve_session_unlocked(token, store, read_only=True)
    if not info:
        raise RaceError(error or "Sesi Work Hub tidak valid. Silakan masuk kembali.", 401)
    if role != required_role:
        message = "Akses khusus Admin Work Hub." if required_role == "work_admin" else "Balapan khusus pekerja Work Hub."
        raise RaceError(message, 403)
    return info


def _race_pool_balance(store):
    value = store.get("race_pool_balance", 0)
    if type(value) is not int or value < 0:
        raise work.WorkServiceError("Saldo kas Balap Warna sementara tidak tersedia.")
    return value


def _race_pool_stats(store):
    raw = store.get("race_pool_stats", {})
    if not isinstance(raw, dict):
        raise work.WorkServiceError("Statistik kas Balap Warna sementara tidak tersedia.")
    stats = {}
    for key in _DEFAULT_POOL_STATS:
        val = raw.get(key, 0)
        if type(val) is not int or val < 0:
            raise work.WorkServiceError("Statistik kas Balap Warna sementara tidak tersedia.")
        stats[key] = val
    stats["net_round_coin"] = stats["total_bet_in_coin"] - stats["total_payout_out_coin"]
    return stats


def _main_pool_balance_readonly():
    try:
        data_dir = os.path.dirname(work.WORK_PROFILES_PATH)
        return work_coin_pool.get_pool_status(data_folder=data_dir)["balance_coin"]
    except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError, ValueError) as exc:
        _logger.warning("Saldo kas utama /work gagal dibaca (%s).", type(exc).__name__)
        return None


def _admin_state_payload(store, config, *, main_pool_balance=None):
    pool_balance = _race_pool_balance(store)
    if main_pool_balance is None:
        main_pool_balance = _main_pool_balance_readonly()
    max_active_denomination = max(_active_denominations(config), default=0)
    max_active_payout = max_active_denomination * config["payout_multiplier"]
    return {
        **config,
        "race_pool_balance": pool_balance,
        "main_pool_balance": main_pool_balance,
        "max_active_denomination": max_active_denomination,
        "max_active_payout": max_active_payout,
        "pool_low": pool_balance < max_active_payout,
        "pool_stats": _race_pool_stats(store),
    }


def _commit(store):
    # The ledger, configuration and primary audit entry become visible together.
    write_json_atomic(work.WORK_PROFILES_PATH, store)
    try:
        # Rebuild the bounded JSONL export from committed Work audit entries.
        lines = (
            json.dumps(entry, ensure_ascii=False)
            for entry in reversed(store["audit_log"])
            if isinstance(entry, dict) and entry.get("category") in ("WORK_RACE_ROUND", "WORK_RACE_CONFIG", "WORK_RACE_POOL")
        )
        audit_path = Path(work.WORK_PROFILES_PATH).with_name(AUDIT_NAME)
        write_text_atomic(str(audit_path), "".join(line + "\n" for line in lines))
    except OSError:
        _logger.warning("Ekspor JSONL balapan akan diperbarui pada transaksi balapan berikutnya.", exc_info=True)


def _active_denominations(config):
    return [item["amount"] for item in config["denominations"] if item["enabled"]]


def authorize_session(token, *, admin=False):
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        return _authorize(token, store, "work_admin" if admin else "worker")


def get_state(token, *, admin=False):
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "work_admin" if admin else "worker")
        config = _config(store)
        if admin:
            return _admin_state_payload(store, config)
        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_balance = _race_pool_balance(store)
        active = _active_denominations(config)
        return {
            "denominations": active,
            "pool_ready_denominations": [
                amt for amt in active if amt * config["payout_multiplier"] <= pool_balance
            ],
            "payout_multiplier": config["payout_multiplier"],
            "balance_coin": profile["celeste_coin"],
        }


def update_config(token, data):
    work._ensure_work_portal_available()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        current = _config(store)
        revision = data.get("revision")
        if type(revision) is not int or revision != current["revision"]:
            raise RaceError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)
        updated = {**_validate_config(data), "revision": revision}
        if updated == current:
            return _admin_state_payload(store, current)
        updated["revision"] += 1
        store["race_config"] = updated
        work._append_audit(store, {
            "category": "WORK_RACE_CONFIG",
            "title": "Pengaturan Balap Warna diubah",
            "admin_username": admin["username"],
            "before": current,
            "after": updated,
        })
        _commit(store)
        return _admin_state_payload(store, updated)


def _finish_data(winner):
    rng = secrets.SystemRandom()
    remaining = [color for color in LANES if color != winner]
    rng.shuffle(remaining)
    order = [winner, *remaining]
    pace = list(LANES)
    rng.shuffle(pace)
    checkpoints = [pace[:], pace[::-1]]
    for _ in range(2):
        rng.shuffle(pace)
        checkpoints.append(pace[:])
    return [
        {
            "color": color,
            "finish_ms": 4580 + rank * 140,
            "progress": [
                round(base + (2.5 - colors.index(color)) * 0.02, 3)
                for base, colors in zip((0.18, 0.36, 0.55, 0.73), checkpoints)
            ],
        }
        for rank, color in enumerate(order)
    ]


def start_race(token, color, amount, request_id):
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        if not isinstance(color, str) or color not in LANES:
            raise RaceError("Pilih salah satu dari enam warna balapan.")
        if type(amount) is not int:
            raise RaceError("Nominal Celeste Coin harus berupa bilangan bulat.")
        if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
            raise RaceError("ID ronde tidak valid.")
        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        replays = profile.setdefault("race_replays", {})
        prior = replays.get(request_id)
        if prior is not None:
            if (prior["selected_color"], prior["bet_coin"]) != (color, amount):
                raise RaceError("ID ronde sudah digunakan untuk pilihan lain.", 409)
            return prior

        config = _config(store)
        if amount not in _active_denominations(config):
            raise RaceError("Nominal tersebut sedang tidak aktif.", 422)
        before = profile["celeste_coin"]
        if before < amount:
            raise RaceError("Saldo Celeste Coin tidak cukup.", 409)

        max_payout = amount * config["payout_multiplier"]
        pool_before = _race_pool_balance(store)
        if pool_before < max_payout:
            raise RaceError(RACE_POOL_INSUFFICIENT_MSG, 409)

        mode = config["mode"]
        winner = secrets.choice(tuple(LANES)) if mode == "random" else config["winner_color"]
        won = winner == color
        payout = max_payout if won else 0
        user_after = before - amount + payout
        pool_after = pool_before + amount - payout
        if (
            user_after < 0
            or pool_after < 0
            or (user_after + pool_after) != (before + pool_before)
        ):
            raise RaceError(RACE_POOL_INSUFFICIENT_MSG, 409)

        profile["celeste_coin"] = user_after
        store["race_pool_balance"] = pool_after
        stats = {**_DEFAULT_POOL_STATS, **{k: v for k, v in _race_pool_stats(store).items() if k in _DEFAULT_POOL_STATS}}
        stats["total_bet_in_coin"] += amount
        stats["total_payout_out_coin"] += payout
        store["race_pool_stats"] = stats
        if mode == "override_once":
            store["race_config"] = {**config, "mode": "random", "winner_color": None, "revision": config["revision"] + 1}
        result = {
            "round_id": request_id,
            "selected_color": color,
            "winner_color": winner,
            "won": won,
            "bet_coin": amount,
            "payout_coin": payout,
            "balance_coin": profile["celeste_coin"],
            "finish_order": _finish_data(winner),
        }
        replays[request_id] = result
        # JSON object order is insertion order, so replay retention stays bounded across restarts.
        if len(replays) > _REPLAY_LIMIT:
            del replays[next(iter(replays))]
        audit_entry = {key: value for key, value in result.items() if key != "finish_order"}
        work._record_activity_unlocked(
            store, profile, "WORK_RACE_ROUND", "Balap Warna", payout - amount, 0,
            **audit_entry, mode=mode, payout_multiplier=config["payout_multiplier"],
            override_consumed=mode == "override_once", balance_before_coin=before,
            balance_after_coin=profile["celeste_coin"],
            race_pool_before_coin=pool_before, race_pool_after_coin=pool_after,
            race_pool_delta_coin=amount - payout,
        )
        _commit(store)
        return result


def transfer_race_pool(token, action, amount):
    work._ensure_work_portal_available()
    if action not in ("top_up", "withdraw"):
        raise RaceError("Aksi kas Balap Warna tidak valid.", 400)
    if type(amount) is not int or amount < 1:
        raise RaceError("Nominal harus berupa bilangan bulat positif.", 400)

    with work._slot_pool_state_lock() as data_dir:
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        race_before = _race_pool_balance(store)
        pool_path = work_coin_pool._resolve_pool_path(data_folder=data_dir)
        pool_exists = os.path.exists(pool_path)
        prev_pool_bytes = Path(pool_path).read_bytes() if pool_exists else None

        if action == "top_up":
            if not pool_exists:
                raise RaceError("Saldo kas utama /work tidak mencukupi.", 409)
            try:
                pool_state = work_coin_pool._load_state_unlocked(pool_path)
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            if main_before < amount:
                raise RaceError("Saldo kas utama /work tidak mencukupi.", 409)
            pool_delta = -amount
            race_after = race_before + amount
        else:
            if race_before < amount:
                raise RaceError("Saldo kas Balap Warna tidak mencukupi untuk penarikan.", 409)
            try:
                pool_state = work_coin_pool.ensure_pool_initialized_locked(
                    profiles_snapshot=store, data_folder=data_dir
                )
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            pool_delta = amount
            race_after = race_before - amount

        try:
            work_coin_pool.apply_race_pool_transfer_to_state(
                pool_state, pool_delta, admin["username"], action
            )
        except work_coin_pool.WorkCoinPoolInsufficientBalanceError as exc:
            raise RaceError(str(exc), 409) from exc
        except work_coin_pool.WorkCoinPoolError as exc:
            raise RaceError(str(exc), 400) from exc

        main_after = pool_state["balance_coin"]
        store["race_pool_balance"] = race_after
        stats = {**_DEFAULT_POOL_STATS, **{k: v for k, v in _race_pool_stats(store).items() if k in _DEFAULT_POOL_STATS}}
        if action == "top_up":
            stats["total_topup_coin"] += amount
        else:
            stats["total_withdraw_coin"] += amount
        store["race_pool_stats"] = stats
        work._append_audit(store, {
            "category": "WORK_RACE_POOL",
            "action": action,
            "title": "Top-Up Kas Balap Warna" if action == "top_up" else "Tarik Kas Balap Warna",
            "admin_username": admin["username"],
            "amount_coin": amount,
            "race_pool_before_coin": race_before,
            "race_pool_after_coin": race_after,
            "main_pool_before_coin": main_before,
            "main_pool_after_coin": main_after,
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
                _logger.error("Gagal memulihkan work_coin_pool.json setelah gagal komit Balap Warna.", exc_info=True)
            raise

        return {
            **_admin_state_payload(store, _config(store), main_pool_balance=main_after),
            "action": action,
            "amount_coin": amount,
        }
