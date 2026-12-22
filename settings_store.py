"""
settings_store.py: pembaca & penulis pengaturan aplikasi
(harga kredit, multiplier, aturan tier, dan harga paket langganan).
"""
import copy
import json
import os
import threading
from typing import Dict, List, Optional

from config import ASPECT_RATIOS, DATA_FOLDER, DEFAULT_SETTINGS, MODELS, SETTINGS_PATH

_settings_lock = threading.Lock()
EDITABLE_USER_TIERS = ("free", "pro", "ultra")
PAID_TIERS = ("pro", "ultra")
ALLOWED_DURATIONS = (7, 30)
TIER_RANK = {"free": 0, "pro": 1, "ultra": 2, "admin": 99}

_FALLBACK_SUBSCRIPTION_PLANS = {
    "pro": {"price_7d": 15000, "price_30d": 49000},
    "ultra": {"price_7d": 35000, "price_30d": 99000},
}
_FALLBACK_30D_BONUS_PCT = 20
_FALLBACK_CHECKOUT_REQUIRE_OTP = True
_FALLBACK_MERCHANT_BANK_ACCOUNT = ""
_QUEUE_PRIORITY_TIERS = ("admin", "ultra", "pro", "free")
_FALLBACK_QUEUE_SETTINGS = {
    "tier_base_priority": {
        "admin": 1000.0,
        "ultra": 300.0,
        "pro": 200.0,
        "free": 100.0,
    },
    "aging_points_per_minute": 25.0,
    "max_aging_bonus": 250.0,
    "admin_strict_priority": True,
}


def _base_defaults() -> dict:
    data = copy.deepcopy(DEFAULT_SETTINGS)
    data.setdefault("subscription_plans", copy.deepcopy(_FALLBACK_SUBSCRIPTION_PLANS))
    data.setdefault("subscription_30d_bonus_pct", _FALLBACK_30D_BONUS_PCT)
    data.setdefault("checkout_require_otp", _FALLBACK_CHECKOUT_REQUIRE_OTP)
    data.setdefault("merchant_bank_account", _FALLBACK_MERCHANT_BANK_ACCOUNT)
    data.setdefault("queue_settings", copy.deepcopy(_FALLBACK_QUEUE_SETTINGS))
    return data


def _sanitize_size_tiers(raw_tiers, fallback: list) -> list:
    if not isinstance(raw_tiers, list) or not raw_tiers:
        return copy.deepcopy(fallback)

    cleaned = []
    for item in raw_tiers:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        try:
            area = int(item[0])
            credits = int(item[1])
        except (TypeError, ValueError):
            continue
        if area > 0 and credits >= 1:
            cleaned.append([area, credits])

    if not cleaned:
        return copy.deepcopy(fallback)

    cleaned.sort(key=lambda pair: pair[0])
    return cleaned


def _merge_defaults(loaded: dict) -> dict:
    merged = _base_defaults()
    if not isinstance(loaded, dict):
        return merged

    if "allow_registration" in loaded:
        merged["allow_registration"] = bool(loaded["allow_registration"])

    default_tier = str(loaded.get("default_user_tier", merged["default_user_tier"])).lower()
    if default_tier in EDITABLE_USER_TIERS:
        merged["default_user_tier"] = default_tier

    merged["size_tiers"] = _sanitize_size_tiers(
        loaded.get("size_tiers"), merged["size_tiers"]
    )

    try:
        above_cost = int(loaded.get("above_max_cost", merged["above_max_cost"]))
        if above_cost >= 1:
            merged["above_max_cost"] = above_cost
    except (TypeError, ValueError):
        pass

    try:
        i2i_mult = float(loaded.get("img2img_cost_multiplier", merged["img2img_cost_multiplier"]))
        if i2i_mult >= 0.1:
            merged["img2img_cost_multiplier"] = round(i2i_mult, 2)
    except (TypeError, ValueError):
        pass

    if isinstance(loaded.get("model_multipliers"), dict):
        for model_name, raw_mult in loaded["model_multipliers"].items():
            if model_name not in MODELS:
                continue
            try:
                val = float(raw_mult)
                if val >= 0.1:
                    merged["model_multipliers"][model_name] = round(val, 2)
            except (TypeError, ValueError):
                continue

    if isinstance(loaded.get("tiers"), dict):
        for tier_name in EDITABLE_USER_TIERS:
            tier_val = loaded["tiers"].get(tier_name)
            if isinstance(tier_val, dict):
                merged["tiers"][tier_name].update(tier_val)

    if isinstance(loaded.get("subscription_plans"), dict):
        for tier_name in PAID_TIERS:
            raw_plan = loaded["subscription_plans"].get(tier_name)
            if not isinstance(raw_plan, dict):
                continue
            for key in ("price_7d", "price_30d"):
                if key in raw_plan:
                    try:
                        val = int(raw_plan[key])
                        if val >= 0:
                            merged["subscription_plans"][tier_name][key] = val
                    except (TypeError, ValueError):
                        pass

    if "subscription_30d_bonus_pct" in loaded:
        try:
            pct = int(loaded["subscription_30d_bonus_pct"])
            if 0 <= pct <= 500:
                merged["subscription_30d_bonus_pct"] = pct
        except (TypeError, ValueError):
            pass

    if "checkout_require_otp" in loaded:
        merged["checkout_require_otp"] = bool(loaded["checkout_require_otp"])

    if "merchant_bank_account" in loaded:
        merged["merchant_bank_account"] = str(loaded.get("merchant_bank_account") or "").strip()[:64]

    if isinstance(loaded.get("queue_settings"), dict):
        raw_q = loaded["queue_settings"]
        merged_q = merged["queue_settings"]
        if isinstance(raw_q.get("tier_base_priority"), dict):
            for t_name in _QUEUE_PRIORITY_TIERS:
                if t_name in raw_q["tier_base_priority"]:
                    try:
                        val = float(raw_q["tier_base_priority"][t_name])
                        if val >= 0:
                            merged_q["tier_base_priority"][t_name] = round(val, 2)
                    except (TypeError, ValueError):
                        pass
        for key in ("aging_points_per_minute", "max_aging_bonus"):
            if key in raw_q:
                try:
                    val = float(raw_q[key])
                    if val >= 0:
                        merged_q[key] = round(val, 2)
                except (TypeError, ValueError):
                    pass
        if "admin_strict_priority" in raw_q:
            merged_q["admin_strict_priority"] = bool(raw_q["admin_strict_priority"])

    # Pastikan hak akses tier admin selalu utuh
    merged["tiers"]["admin"] = copy.deepcopy(DEFAULT_SETTINGS["tiers"]["admin"])
    merged["tiers"]["admin"]["allowed_models"] = list(MODELS.keys())
    return merged


def _save_unlocked(data: dict) -> None:
    os.makedirs(DATA_FOLDER, exist_ok=True)
    tmp_path = SETTINGS_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, SETTINGS_PATH)


def _load_unlocked() -> dict:
    if not os.path.exists(SETTINGS_PATH):
        data = _base_defaults()
        _save_unlocked(data)
        return copy.deepcopy(data)

    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            loaded = json.load(f)
    except Exception:
        loaded = {}

    return _merge_defaults(loaded)


def get_settings() -> dict:
    with _settings_lock:
        return copy.deepcopy(_load_unlocked())


def save_settings(new_settings: dict) -> dict:
    with _settings_lock:
        merged = _merge_defaults(new_settings)
        _save_unlocked(merged)
        return copy.deepcopy(merged)


def reset_settings_to_default() -> dict:
    with _settings_lock:
        data = _base_defaults()
        _save_unlocked(data)
        return copy.deepcopy(data)


def update_registration_settings(allow_registration: bool, default_user_tier: str) -> dict:
    tier = str(default_user_tier or "free").strip().lower()
    if tier not in EDITABLE_USER_TIERS:
        raise ValueError("Tier default harus salah satu dari: free, pro, atau ultra.")

    with _settings_lock:
        data = _load_unlocked()
        data["allow_registration"] = bool(allow_registration)
        data["default_user_tier"] = tier
        _save_unlocked(data)
        return copy.deepcopy(data)


def update_pricing_settings(
    size_tiers: List[List[int]],
    above_max_cost: int,
    img2img_cost_multiplier: float,
    model_multipliers: Dict[str, float],
) -> dict:
    cleaned_tiers = []
    seen_areas = set()
    for pair in size_tiers:
        if len(pair) != 2:
            raise ValueError("Format tier ukuran tidak valid.")
        area = int(pair[0])
        credits = int(pair[1])
        if area <= 0 or credits < 1:
            raise ValueError("Luas piksel harus > 0 dan biaya kredit minimal 1.")
        if area in seen_areas:
            raise ValueError(f"Luas piksel {area} terduplikasi di tier ukuran.")
        seen_areas.add(area)
        cleaned_tiers.append([area, credits])

    if not cleaned_tiers:
        raise ValueError("Minimal harus ada 1 tier ukuran.")
    cleaned_tiers.sort(key=lambda item: item[0])

    above_cost = int(above_max_cost)
    if above_cost < 1:
        raise ValueError("Biaya di atas tier tertinggi minimal 1 kredit.")

    i2i_mult = float(img2img_cost_multiplier)
    if i2i_mult < 0.1:
        raise ValueError("Multiplier Image to Image minimal 0.1.")

    cleaned_mults = {}
    for model_name in MODELS.keys():
        raw_val = model_multipliers.get(model_name, 1.0)
        val = float(raw_val)
        if val < 0.1:
            raise ValueError(f"Multiplier model '{model_name}' minimal 0.1.")
        cleaned_mults[model_name] = round(val, 2)

    with _settings_lock:
        data = _load_unlocked()
        data["size_tiers"] = cleaned_tiers
        data["above_max_cost"] = above_cost
        data["img2img_cost_multiplier"] = round(i2i_mult, 2)
        data["model_multipliers"] = cleaned_mults
        _save_unlocked(data)
        return copy.deepcopy(data)


def update_subscription_settings(
    pro_price_7d: int,
    pro_price_30d: int,
    ultra_price_7d: int,
    ultra_price_30d: int,
    bonus_30d_pct: int,
    checkout_require_otp: Optional[bool] = None,
    merchant_bank_account: Optional[str] = None,
) -> dict:
    p7 = int(pro_price_7d)
    p30 = int(pro_price_30d)
    u7 = int(ultra_price_7d)
    u30 = int(ultra_price_30d)
    pct = int(bonus_30d_pct)

    if any(v < 0 for v in (p7, p30, u7, u30)):
        raise ValueError("Harga paket tidak boleh bernilai negatif.")
    if not (0 <= pct <= 500):
        raise ValueError("Persentase bonus 30 hari harus di antara 0 dan 500.")

    with _settings_lock:
        data = _load_unlocked()
        data["subscription_plans"] = {
            "pro": {"price_7d": p7, "price_30d": p30},
            "ultra": {"price_7d": u7, "price_30d": u30},
        }
        data["subscription_30d_bonus_pct"] = pct
        if checkout_require_otp is not None:
            data["checkout_require_otp"] = bool(checkout_require_otp)
        if merchant_bank_account is not None:
            data["merchant_bank_account"] = str(merchant_bank_account or "").strip()[:64]
        _save_unlocked(data)
        return copy.deepcopy(data)


def is_checkout_otp_required() -> bool:
    """Kembalikan apakah checkout PRO/ULTRA mewajibkan verifikasi OTP 6 digit."""
    return bool(get_settings().get("checkout_require_otp", _FALLBACK_CHECKOUT_REQUIRE_OTP))


def get_merchant_bank_account() -> str:
    """Kembalikan identifier rekening tujuan settlement Celeste Bank milik Admin /app."""
    return str(get_settings().get("merchant_bank_account", _FALLBACK_MERCHANT_BANK_ACCOUNT) or "").strip()


def get_queue_settings() -> dict:
    """Kembalikan konfigurasi Hybrid Priority Render Queue."""
    settings = get_settings()
    raw = settings.get("queue_settings", _FALLBACK_QUEUE_SETTINGS)
    return copy.deepcopy(raw)


def update_queue_settings(
    aging_points_per_minute: float,
    max_aging_bonus: float,
    admin_strict_priority: bool = True,
    tier_base_priority: Optional[Dict[str, float]] = None,
) -> dict:
    aging_rate = float(aging_points_per_minute)
    max_bonus = float(max_aging_bonus)
    if aging_rate < 0:
        raise ValueError("aging_points_per_minute tidak boleh negatif.")
    if max_bonus < 0:
        raise ValueError("max_aging_bonus tidak boleh negatif.")

    with _settings_lock:
        data = _load_unlocked()
        qcfg = data.setdefault("queue_settings", copy.deepcopy(_FALLBACK_QUEUE_SETTINGS))
        qcfg["aging_points_per_minute"] = round(aging_rate, 2)
        qcfg["max_aging_bonus"] = round(max_bonus, 2)
        qcfg["admin_strict_priority"] = bool(admin_strict_priority)

        if tier_base_priority is not None:
            if not isinstance(tier_base_priority, dict):
                raise ValueError("tier_base_priority harus berupa dict.")
            base_map = qcfg.setdefault(
                "tier_base_priority",
                copy.deepcopy(_FALLBACK_QUEUE_SETTINGS["tier_base_priority"]),
            )
            for t_name in _QUEUE_PRIORITY_TIERS:
                if t_name in tier_base_priority:
                    val = float(tier_base_priority[t_name])
                    if val < 0:
                        raise ValueError(f"Prioritas dasar tier '{t_name}' tidak boleh negatif.")
                    base_map[t_name] = round(val, 2)

        _save_unlocked(data)
        return copy.deepcopy(data)


def update_tier_rules(tier_name: str, updates: dict) -> dict:
    tier = str(tier_name or "").strip().lower()
    if tier not in EDITABLE_USER_TIERS:
        raise ValueError("Hanya tier free, pro, atau ultra yang dapat diubah.")

    daily_quota = int(updates["daily_quota"])
    max_per_run = int(updates["max_per_run"])
    max_steps = int(updates["max_steps"])
    max_count = int(updates["max_count"])
    raw_max_area = updates.get("max_area")
    max_area: Optional[int] = None if raw_max_area in (None, 0, "") else int(raw_max_area)

    if daily_quota < 1:
        raise ValueError("Kuota harian minimal 1 kredit.")
    if max_per_run < 1:
        raise ValueError("Batas kredit per klik minimal 1.")
    if not (1 <= max_steps <= 50):
        raise ValueError("Batas steps harus di antara 1 dan 50.")
    if max_count < 1:
        raise ValueError("Batas jumlah gambar per klik minimal 1.")
    if max_area is not None and max_area <= 0:
        raise ValueError("Batas resolusi tidak valid.")

    allowed_models = [m for m in updates.get("allowed_models", []) if m in MODELS]
    if not allowed_models:
        raise ValueError("Minimal pilih 1 model yang diizinkan untuk tier ini.")

    bool_keys = (
        "allow_face_restore",
        "allow_img2img",
        "allow_recipe_load",
        "recipe_own_only",
        "allow_negative_edit",
        "allow_steps_edit",
        "allow_guidance_edit",
        "allow_seed_edit",
        "allow_lora",
        "allow_advanced_stats",
    )

    with _settings_lock:
        data = _load_unlocked()
        target = data["tiers"][tier]
        target["daily_quota"] = daily_quota
        target["max_per_run"] = max_per_run
        target["max_area"] = max_area
        target["max_steps"] = max_steps
        target["max_count"] = max_count
        target["allowed_models"] = allowed_models
        for k in bool_keys:
            if k in updates:
                target[k] = bool(updates[k])
        _save_unlocked(data)
        return copy.deepcopy(data)


def get_tier_config(tier_name: str) -> dict:
    settings = get_settings()
    tiers = settings.get("tiers", {})
    key = (tier_name or "free").lower()
    if key not in tiers:
        key = "free"
    return copy.deepcopy(tiers[key])


def get_subscription_plans() -> dict:
    """Kembalikan ringkasan harga paket 7/30 hari dan estimasi bonus kredit 30 hari."""
    settings = get_settings()
    plans_cfg = settings.get("subscription_plans", _FALLBACK_SUBSCRIPTION_PLANS)
    bonus_pct = int(settings.get("subscription_30d_bonus_pct", _FALLBACK_30D_BONUS_PCT))

    result = {}
    for tier_name in PAID_TIERS:
        tier_cfg = settings.get("tiers", {}).get(tier_name, {})
        daily_quota = int(tier_cfg.get("daily_quota", 0))
        raw_plan = plans_cfg.get(tier_name, _FALLBACK_SUBSCRIPTION_PLANS[tier_name])
        bonus_30d = int(round(daily_quota * bonus_pct / 100.0))
        result[tier_name] = {
            "tier": tier_name,
            "daily_quota": daily_quota,
            "price_7d": int(raw_plan.get("price_7d", 0)),
            "price_30d": int(raw_plan.get("price_30d", 0)),
            "bonus_30d_pct": bonus_pct,
            "bonus_30d_credits": bonus_30d,
        }
    return result


def get_plan_quote(tier_name: str, duration_days: int) -> dict:
    tier = str(tier_name or "").strip().lower()
    if tier not in PAID_TIERS:
        raise ValueError("Paket yang dapat dibeli hanya PRO atau ULTRA.")
    days = int(duration_days)
    if days not in ALLOWED_DURATIONS:
        raise ValueError("Durasi langganan harus 7 atau 30 hari.")

    plan = get_subscription_plans()[tier]
    price_rp = plan["price_7d"] if days == 7 else plan["price_30d"]
    bonus_credits = plan["bonus_30d_credits"] if days == 30 else 0
    bonus_pct = plan["bonus_30d_pct"] if days == 30 else 0

    return {
        "tier": tier,
        "duration_days": days,
        "price_rp": int(price_rp),
        "daily_quota": int(plan["daily_quota"]),
        "bonus_pct": int(bonus_pct),
        "bonus_credits": int(bonus_credits),
    }


def get_allowed_models(tier_name: str, for_img2img: bool = False) -> list:
    tier_cfg = get_tier_config(tier_name)
    allowed_set = set(tier_cfg.get("allowed_models", []))
    result = []
    for model_name, info in MODELS.items():
        if model_name not in allowed_set:
            continue
        if for_img2img and info.get("type") == "openvino-sdxl":
            continue
        result.append(model_name)
    return result


def is_model_allowed(tier_name: str, model_name: str, for_img2img: bool = False) -> bool:
    if model_name not in MODELS:
        return False
    return model_name in get_allowed_models(tier_name, for_img2img=for_img2img)


def get_allowed_aspect_ratios(tier_name: str) -> list:
    tier_cfg = get_tier_config(tier_name)
    max_area = tier_cfg.get("max_area")
    if max_area is None:
        return list(ASPECT_RATIOS)
    filtered = [item for item in ASPECT_RATIOS if item[1] * item[2] <= int(max_area)]
    return filtered or [("512×512 | 1:1", 512, 512)]