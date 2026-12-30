"""Server-authoritative solo races backed by the Work profile transaction."""

import json
import logging
import re
import secrets
from pathlib import Path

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
_REPLAY_LIMIT = 32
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


def _commit(store):
    # The ledger, configuration and primary audit entry become visible together.
    write_json_atomic(work.WORK_PROFILES_PATH, store)
    try:
        # Rebuild the bounded JSONL export from committed Work audit entries.
        lines = (
            json.dumps(entry, ensure_ascii=False)
            for entry in reversed(store["audit_log"])
            if isinstance(entry, dict) and entry.get("category") in ("WORK_RACE_ROUND", "WORK_RACE_CONFIG")
        )
        audit_path = Path(work.WORK_PROFILES_PATH).with_name(AUDIT_NAME)
        write_text_atomic(str(audit_path), "".join(line + "\n" for line in lines))
    except OSError:
        _logger.warning("Ekspor JSONL balapan akan diperbarui pada transaksi balapan berikutnya.", exc_info=True)


def _active_denominations(config):
    return [item["amount"] for item in config["denominations"] if item["enabled"]]


def get_state(token, *, admin=False):
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "work_admin" if admin else "worker")
        config = _config(store)
        if admin:
            return config
        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        return {
            "denominations": _active_denominations(config),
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
            return current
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
        return updated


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

        profile["celeste_coin"] = before - amount
        mode = config["mode"]
        winner = secrets.choice(tuple(LANES)) if mode == "random" else config["winner_color"]
        won = winner == color
        payout = amount * config["payout_multiplier"] if won else 0
        profile["celeste_coin"] += payout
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
        )
        _commit(store)
        return result
