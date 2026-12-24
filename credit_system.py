"""
credit_system.py (v3): sistem 2 kantong kredit (daily_balance + bonus_balance).
- daily_balance : diisi ulang ke daily_quota tier aktif setiap pergantian hari.
- bonus_balance : menyimpan bonus 20% paket 30 hari & top-up Admin (tidak hangus saat downgrade/rollover).
- Urutan potong : daily_balance lebih dulu, lalu bonus_balance jika kurang.
"""
import json
import math
import os
import threading
from datetime import date
from typing import Dict, List, Optional, Tuple

from auth import require_admin
from config import DATA_FOLDER
from file_lock import DynamicCrossProcessRLock, write_json_atomic
from numeric_input import parse_whole_number
from settings_store import get_settings, get_tier_config

MAX_ADMIN_TOPUP = 1_000_000

LEDGER_PATH = os.path.join(DATA_FOLDER, "credit_ledger.json")
LEDGER_VERSION = 3
_ledger_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(LEDGER_PATH) or DATA_FOLDER, ".credit_ledger.lock")
)


def _normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def _new_entry(tier: str) -> dict:
    daily_quota = int(get_tier_config(tier)["daily_quota"])
    return {
        "daily_balance": daily_quota,
        "bonus_balance": 0,
        "used_today": 0,
        "last_refill": date.today().isoformat(),
        "total_spent": 0,
        "images": 0,
        "unlimited_images": 0,
        "total_time": 0.0,
        "by_model": {},
        "by_size": {},
    }


def _save_unlocked(data: dict) -> None:
    write_json_atomic(LEDGER_PATH, data)


def _migrate_v2_to_v3(data: dict) -> dict:
    old_users = data.get("users", {})
    new_users = {}
    for uname, entry in old_users.items():
        if not isinstance(entry, dict):
            continue
        old_bal = max(0, int(entry.get("balance", 0)))
        new_users[_normalize_username(uname)] = {
            "daily_balance": 0,
            "bonus_balance": 0,
            "migrated_pending": True,
            "raw_legacy_balance": old_bal,
            "used_today": max(0, int(entry.get("used_today", 0))),
            "last_refill": str(entry.get("last_refill", "")),
            "total_spent": max(0, int(entry.get("total_spent", 0))),
            "images": max(0, int(entry.get("images", 0))),
            "unlimited_images": max(0, int(entry.get("unlimited_images", 0))),
            "total_time": float(entry.get("total_time", 0.0) or 0.0),
            "by_model": dict(entry.get("by_model", {})) if isinstance(entry.get("by_model"), dict) else {},
            "by_size": dict(entry.get("by_size", {})) if isinstance(entry.get("by_size"), dict) else {},
        }
    return {"version": LEDGER_VERSION, "users": new_users}


def _load_unlocked() -> dict:
    if not os.path.exists(LEDGER_PATH):
        data = {"version": LEDGER_VERSION, "users": {}}
        _save_unlocked(data)
        return data

    try:
        with open(LEDGER_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"⚠️ Gagal membaca {LEDGER_PATH} ({e}), membuat ledger baru.")
        data = {"version": LEDGER_VERSION, "users": {}}
        _save_unlocked(data)
        return data

    if not isinstance(data, dict):
        migrated = {"version": LEDGER_VERSION, "users": {}, "legacy_backup": data}
        _save_unlocked(migrated)
        return migrated

    if data.get("version") == 2 and isinstance(data.get("users"), dict):
        migrated = _migrate_v2_to_v3(data)
        _save_unlocked(migrated)
        return migrated

    if data.get("version") != LEDGER_VERSION or not isinstance(data.get("users"), dict):
        migrated = {"version": LEDGER_VERSION, "users": {}, "legacy_backup": data}
        _save_unlocked(migrated)
        return migrated

    return data


def _rollover_entry_unlocked(entry: dict, tier: str) -> bool:
    """Selesaikan migrasi tertunda (bila ada) dan reset daily_balance tiap pergantian hari."""
    changed = False
    daily_quota = int(get_tier_config(tier)["daily_quota"])
    today = date.today().isoformat()

    if entry.get("migrated_pending"):
        raw_bal = max(0, int(entry.pop("raw_legacy_balance", 0)))
        entry.pop("migrated_pending", None)
        entry["daily_balance"] = min(raw_bal, daily_quota)
        entry["bonus_balance"] = max(0, raw_bal - daily_quota)
        changed = True

    entry["daily_balance"] = max(0, int(entry.get("daily_balance", 0)))
    entry["bonus_balance"] = max(0, int(entry.get("bonus_balance", 0)))

    if entry.get("last_refill") != today:
        entry["daily_balance"] = daily_quota
        entry["used_today"] = 0
        entry["last_refill"] = today
        changed = True

    return changed


def _ensure_user_entry_unlocked(data: dict, username: str, tier: str = "free") -> Tuple[dict, bool]:
    uname = _normalize_username(username)
    changed = False
    if uname not in data["users"] or not isinstance(data["users"][uname], dict):
        data["users"][uname] = _new_entry(tier)
        changed = True
    entry = data["users"][uname]
    if _rollover_entry_unlocked(entry, tier):
        changed = True
    return entry, changed


def _total_balance(entry: dict) -> int:
    return int(entry.get("daily_balance", 0)) + int(entry.get("bonus_balance", 0))


def estimate_cost(model_name: str, steps: int, width: int, height: int, mode: str = "txt2img") -> int:
    """Rumus biaya: ceil(biaya_tier_ukuran × multiplier_model × multiplier_mode)."""
    settings = get_settings()
    area = max(1, int(width) * int(height))

    base_cost = int(settings.get("above_max_cost", 10))
    for max_area, credits in settings.get("size_tiers", []):
        if area <= int(max_area):
            base_cost = int(credits)
            break

    model_mult = float(settings.get("model_multipliers", {}).get(model_name, 1.0))
    mode_mult = float(settings.get("img2img_cost_multiplier", 1.2)) if mode == "img2img" else 1.0
    return max(1, math.ceil(base_cost * model_mult * mode_mult))


def get_balances(username: str, tier: str = "free") -> dict:
    with _ledger_lock:
        data = _load_unlocked()
        entry, changed = _ensure_user_entry_unlocked(data, username, tier)
        if changed:
            _save_unlocked(data)
        daily_bal = int(entry["daily_balance"])
        bonus_bal = int(entry["bonus_balance"])
        return {
            "daily_balance": daily_bal,
            "bonus_balance": bonus_bal,
            "balance": daily_bal + bonus_bal,
            "used_today": int(entry.get("used_today", 0)),
            "daily_quota": int(get_tier_config(tier)["daily_quota"]),
        }


def top_up(username: str, amount: int, tier: str = "free", *, session_token: str) -> int:
    """Tambahkan kredit top-up Admin ke bonus_balance (aman dari rollover & downgrade)."""
    require_admin(session_token)
    amt = parse_whole_number(amount)
    if not 1 <= amt <= MAX_ADMIN_TOPUP:
        raise ValueError(f"Jumlah top-up harus di antara 1 dan {MAX_ADMIN_TOPUP:,} kredit.")
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        entry["bonus_balance"] = int(entry.get("bonus_balance", 0)) + amt
        _save_unlocked(data)
        return _total_balance(entry)


def deduct_credits_admin(username: str, amount: int, tier: str = "free", *, session_token: str) -> dict:
    """
    Kurangi kredit akun oleh Admin secara aman (tidak pernah menjadi minus).
    Urutan pemotongan: bonus_balance dulu, lalu daily_balance jika masih kurang.
    Tidak mengubah statistik pemakaian (`used_today`, `total_spent`, `images`).
    """
    require_admin(session_token)
    try:
        amt = parse_whole_number(amount)
    except ValueError:
        return {
            "ok": False,
            "reason": "Jumlah pengurangan kredit harus berupa angka bulat positif.",
            "deducted_bonus": 0,
            "deducted_daily": 0,
            "total_deducted": 0,
        }
    if amt <= 0:
        return {
            "ok": False,
            "reason": "Jumlah pengurangan kredit harus lebih dari 0.",
            "deducted_bonus": 0,
            "deducted_daily": 0,
            "total_deducted": 0,
        }

    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        daily_bal = int(entry["daily_balance"])
        bonus_bal = int(entry["bonus_balance"])
        total_bal = daily_bal + bonus_bal

        if amt > total_bal:
            return {
                "ok": False,
                "reason": (
                    f"Saldo kredit tidak mencukupi (tersedia: {total_bal}, diminta kurangi: {amt}). "
                    "Saldo tidak boleh minus."
                ),
                "daily_balance": daily_bal,
                "bonus_balance": bonus_bal,
                "balance": total_bal,
                "deducted_bonus": 0,
                "deducted_daily": 0,
                "total_deducted": 0,
            }

        deducted_bonus = min(bonus_bal, amt)
        deducted_daily = amt - deducted_bonus
        entry["bonus_balance"] = bonus_bal - deducted_bonus
        entry["daily_balance"] = daily_bal - deducted_daily
        _save_unlocked(data)
        return {
            "ok": True,
            "deducted_bonus": deducted_bonus,
            "deducted_daily": deducted_daily,
            "total_deducted": amt,
            "daily_balance": int(entry["daily_balance"]),
            "bonus_balance": int(entry["bonus_balance"]),
            "balance": _total_balance(entry),
        }


def grant_bonus_credits(username: str, amount: int, tier: str = "free") -> int:
    """Tambahkan bonus kredit (mis. bonus 20% paket 30 hari) ke bonus_balance."""
    amt = max(0, int(amount))
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        if amt > 0:
            entry["bonus_balance"] = int(entry.get("bonus_balance", 0)) + amt
        _save_unlocked(data)
        return int(entry["bonus_balance"])


def revoke_bonus_credits(username: str, amount: int, tier: str = "free") -> int:
    """Kurangi bonus_balance secara aman (untuk rollback saat transaksi gagal)."""
    amt = max(0, int(amount))
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        if amt > 0:
            entry["bonus_balance"] = max(0, int(entry.get("bonus_balance", 0)) - amt)
        _save_unlocked(data)
        return int(entry["bonus_balance"])


def reset_balance(username: str, tier: str = "free", *, session_token: str) -> int:
    """Reset daily_balance ke kuota harian tier aktif tanpa menghapus bonus_balance."""
    require_admin(session_token)
    daily_quota = int(get_tier_config(tier)["daily_quota"])
    today = date.today().isoformat()
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        entry["daily_balance"] = daily_quota
        entry["used_today"] = 0
        entry["last_refill"] = today
        _save_unlocked(data)
        return _total_balance(entry)


def adjust_daily_for_tier_change(username: str, old_tier: str, new_tier: str) -> dict:
    """
    Sesuaikan daily_balance saat tier berubah berdasarkan selisih kuota harian.
    bonus_balance tidak tersentuh.
    """
    old_quota = int(get_tier_config(old_tier)["daily_quota"])
    new_quota = int(get_tier_config(new_tier)["daily_quota"])

    with _ledger_lock:
        data = _load_unlocked()
        entry, changed = _ensure_user_entry_unlocked(data, username, new_tier)
        prev_daily = int(entry["daily_balance"])
        if changed:
            _save_unlocked(data)
            return {
                "prev_daily_balance": prev_daily,
                "daily_balance": int(entry["daily_balance"]),
                "bonus_balance": int(entry["bonus_balance"]),
                "balance": _total_balance(entry),
                "delta": 0,
                "mode": "rollover",
            }

        delta = new_quota - old_quota
        if delta != 0:
            updated = max(0, min(new_quota, prev_daily + delta))
            entry["daily_balance"] = updated
            _save_unlocked(data)

        return {
            "prev_daily_balance": prev_daily,
            "daily_balance": int(entry["daily_balance"]),
            "bonus_balance": int(entry["bonus_balance"]),
            "balance": _total_balance(entry),
            "delta": int(entry["daily_balance"]) - prev_daily,
            "mode": "adjusted",
        }


def restore_daily_balance(username: str, daily_balance: int, tier: str = "free") -> None:
    """Pulihkan daily_balance tepat ke nilai sebelumnya (untuk rollback transaksi)."""
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        entry["daily_balance"] = max(0, int(daily_balance))
        _save_unlocked(data)


# Alias kompatibilitas dengan patch tahap sebelumnya
def adjust_balance_for_tier_change(username: str, old_tier: str, new_tier: str) -> dict:
    return adjust_daily_for_tier_change(username, old_tier, new_tier)


def charge_credits(
    username: str,
    amount: int,
    tier: str = "free",
    model: str = "",
    size: str = "",
    gen_time: float = 0.0,
) -> dict:
    """
    Potong kredit dengan urutan: daily_balance dulu, sisanya dari bonus_balance.
    Kembalikan rincian charged_daily & charged_bonus untuk kebutuhan refund presisi.
    """
    cost = max(0, int(amount))
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        daily_bal = int(entry["daily_balance"])
        bonus_bal = int(entry["bonus_balance"])
        total_bal = daily_bal + bonus_bal

        if total_bal < cost:
            return {
                "ok": False,
                "reason": "Kredit tidak cukup.",
                "daily_balance": daily_bal,
                "bonus_balance": bonus_bal,
                "balance": total_bal,
                "charged_daily": 0,
                "charged_bonus": 0,
            }

        charged_daily = min(daily_bal, cost)
        charged_bonus = cost - charged_daily

        entry["daily_balance"] = daily_bal - charged_daily
        entry["bonus_balance"] = bonus_bal - charged_bonus
        entry["used_today"] = int(entry.get("used_today", 0)) + cost
        entry["total_spent"] = int(entry.get("total_spent", 0)) + cost
        entry["images"] = int(entry.get("images", 0)) + 1
        entry["total_time"] = float(entry.get("total_time", 0.0)) + float(gen_time or 0.0)

        if model:
            by_model = entry.setdefault("by_model", {})
            by_model[model] = int(by_model.get(model, 0)) + cost
        if size:
            by_size = entry.setdefault("by_size", {})
            by_size[size] = int(by_size.get(size, 0)) + 1

        _save_unlocked(data)
        return {
            "ok": True,
            "charged_daily": charged_daily,
            "charged_bonus": charged_bonus,
            "total_charged": cost,
            "daily_balance": int(entry["daily_balance"]),
            "bonus_balance": int(entry["bonus_balance"]),
            "balance": _total_balance(entry),
        }


def refund_credits(
    username: str,
    charged_daily: int,
    charged_bonus: int,
    tier: str = "free",
    model: str = "",
    size: str = "",
    gen_time: float = 0.0,
) -> dict:
    """Kembalikan kredit tepat ke kantong asalnya jika proses generate gagal."""
    r_daily = max(0, int(charged_daily))
    r_bonus = max(0, int(charged_bonus))
    total_refund = r_daily + r_bonus
    daily_quota = int(get_tier_config(tier)["daily_quota"])

    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)

        entry["daily_balance"] = min(daily_quota, int(entry["daily_balance"]) + r_daily)
        entry["bonus_balance"] = int(entry["bonus_balance"]) + r_bonus
        entry["used_today"] = max(0, int(entry.get("used_today", 0)) - total_refund)
        entry["total_spent"] = max(0, int(entry.get("total_spent", 0)) - total_refund)
        entry["images"] = max(0, int(entry.get("images", 0)) - 1)
        entry["total_time"] = max(0.0, float(entry.get("total_time", 0.0)) - float(gen_time or 0.0))

        if model and isinstance(entry.get("by_model"), dict) and model in entry["by_model"]:
            new_m = int(entry["by_model"][model]) - total_refund
            if new_m <= 0:
                entry["by_model"].pop(model, None)
            else:
                entry["by_model"][model] = new_m

        if size and isinstance(entry.get("by_size"), dict) and size in entry["by_size"]:
            new_s = int(entry["by_size"][size]) - 1
            if new_s <= 0:
                entry["by_size"].pop(size, None)
            else:
                entry["by_size"][size] = new_s

        _save_unlocked(data)
        return {
            "daily_balance": int(entry["daily_balance"]),
            "bonus_balance": int(entry["bonus_balance"]),
            "balance": _total_balance(entry),
        }


def record_unlimited_usage(username: str, tier: str = "admin", gen_time: float = 0.0, size: str = "") -> None:
    """Catat jumlah gambar untuk sesi Admin Mode Unlimited tanpa memotong kredit."""
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        entry["unlimited_images"] = int(entry.get("unlimited_images", 0)) + 1
        entry["total_time"] = float(entry.get("total_time", 0.0)) + float(gen_time or 0.0)
        if size:
            by_size = entry.setdefault("by_size", {})
            by_size[size] = int(by_size.get(size, 0)) + 1
        _save_unlocked(data)

def get_balance(username: str, tier: str = "free") -> int:
    """Kompatibilitas: kembalikan total saldo (daily_balance + bonus_balance)."""
    return int(get_balances(username, tier=tier)["balance"])


def record_gen_time(username: str, gen_time: float, tier: str = "free") -> None:
    """Tambahkan durasi waktu render ke total_time setelah gambar berhasil disimpan."""
    elapsed = max(0.0, float(gen_time or 0.0))
    if elapsed <= 0.0:
        return
    with _ledger_lock:
        data = _load_unlocked()
        entry, _ = _ensure_user_entry_unlocked(data, username, tier)
        entry["total_time"] = float(entry.get("total_time", 0.0)) + elapsed
        _save_unlocked(data)


def usage_summary(username: str, tier: str = "free") -> dict:
    daily_quota = int(get_tier_config(tier)["daily_quota"])
    with _ledger_lock:
        data = _load_unlocked()
        entry, changed = _ensure_user_entry_unlocked(data, username, tier)
        if changed:
            _save_unlocked(data)

        daily_bal = int(entry["daily_balance"])
        bonus_bal = int(entry["bonus_balance"])
        images = int(entry.get("images", 0))
        unlimited_images = int(entry.get("unlimited_images", 0))
        total_count = images + unlimited_images
        total_time = float(entry.get("total_time", 0.0))

        return {
            "username": _normalize_username(username),
            "tier": (tier or "free").lower(),
            "daily_balance": daily_bal,
            "bonus_balance": bonus_bal,
            "balance": daily_bal + bonus_bal,
            "used_today": int(entry.get("used_today", 0)),
            "daily_quota": daily_quota,
            "total_spent": int(entry.get("total_spent", 0)),
            "images": images,
            "unlimited_images": unlimited_images,
            "avg_time": (total_time / total_count) if total_count > 0 else 0.0,
            "by_model": dict(entry.get("by_model", {})),
            "by_size": dict(entry.get("by_size", {})),
        }


def all_users_usage_summary(tier_map: Dict[str, str]) -> List[dict]:
    results = []
    for uname in sorted(tier_map.keys()):
        results.append(usage_summary(uname, tier=tier_map[uname]))
    return results


def status_markdown(username: str, tier: str = "free", unlimited: bool = False) -> str:
    s = usage_summary(username, tier=tier)
    if unlimited:
        bonus_note = f" | Bonus tersimpan: **{s['bonus_balance']}**" if s["bonus_balance"] > 0 else ""
        return f"**Mode Unlimited Aktif** (Admin){bonus_note}"
    return (
        f"**Total Kredit: {s['balance']}** "
        f"(Harian: **{s['daily_balance']}/{s['daily_quota']}** | Bonus: **{s['bonus_balance']}**) &bull; "
        f"Terpakai hari ini: **{s['used_today']}/{s['daily_quota']}**"
    )