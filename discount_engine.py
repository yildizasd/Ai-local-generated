"""
discount_engine.py: Engine murni Sistem Diskon Subscription Dinamis untuk /app.

Catatan arsitektur:
- Modul murni (tidak mengimpor Gradio, settings_store, billing, atau ui).
- Mendukung 4 slot paket (PRO 7H, PRO 30H, ULTRA 7H, ULTRA 30H) dengan pilihan edit massal
  `pro_all` dan `ultra_all`.
- Mendukung tipe diskon persentase (`percent`) dan nominal tetap (`fixed`), dengan tanggal
  mulai & berakhir opsional (format YYYY-MM-DD, inklusif).
- Harga akhir selalu di-clamp ke >= Rp 0 (tidak pernah minus).
"""
import copy
import re
from datetime import date
from typing import Dict, List, Optional, Tuple

from numeric_input import parse_finite_number

DISCOUNT_SLOTS = ("pro_7d", "pro_30d", "ultra_7d", "ultra_30d")
DISCOUNT_TYPES = ("percent", "fixed")

DISCOUNT_SLOT_META: Dict[str, Tuple[str, int, str]] = {
    "pro_7d": ("pro", 7, "PRO — 7 Hari"),
    "pro_30d": ("pro", 30, "PRO — 30 Hari"),
    "ultra_7d": ("ultra", 7, "ULTRA — 7 Hari"),
    "ultra_30d": ("ultra", 30, "ULTRA — 30 Hari"),
}

DISCOUNT_TARGET_CHOICES = [
    ("PRO — 7 Hari", "pro_7d"),
    ("PRO — 30 Hari", "pro_30d"),
    ("PRO — Semua Durasi (7 & 30 Hari)", "pro_all"),
    ("ULTRA — 7 Hari", "ultra_7d"),
    ("ULTRA — 30 Hari", "ultra_30d"),
    ("ULTRA — Semua Durasi (7 & 30 Hari)", "ultra_all"),
]

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def discount_slot_key(tier: str, duration_days: int) -> str:
    t = str(tier or "").strip().lower()
    d = int(duration_days)
    key = f"{t}_{d}d"
    if key not in DISCOUNT_SLOTS:
        raise ValueError(f"Slot paket tidak valid: {tier} {duration_days} hari.")
    return key


def expand_target_slots(target_key: str) -> List[str]:
    tk = str(target_key or "").strip().lower()
    if tk == "pro_all":
        return ["pro_7d", "pro_30d"]
    if tk == "ultra_all":
        return ["ultra_7d", "ultra_30d"]
    if tk in DISCOUNT_SLOTS:
        return [tk]
    raise ValueError("Target paket diskon tidak valid.")


def _fmt_rp_plain(amount: int) -> str:
    n = max(0, int(amount))
    return f"Rp {n:,}".replace(",", ".")


def _parse_iso_date_strict(raw: str, label: str) -> Tuple[bool, str, Optional[date], str]:
    s = str(raw or "").strip()
    if not s:
        return True, "", None, ""
    if not _ISO_DATE_RE.match(s):
        return False, f"{label} harus berformat YYYY-MM-DD (contoh: 2026-12-31) atau dikosongkan.", None, ""
    try:
        dt = date.fromisoformat(s)
    except ValueError:
        return False, f"{label} bukan tanggal kalender yang valid.", None, ""
    return True, "", dt, dt.isoformat()


def _parse_iso_date_safe(raw: Optional[str]) -> Optional[date]:
    s = str(raw or "").strip()
    if not s or not _ISO_DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def default_discount_rule() -> dict:
    return {
        "enabled": False,
        "type": "percent",
        "value": 0.0,
        "start_date": "",
        "end_date": "",
        "label": "",
    }


def default_discounts() -> Dict[str, dict]:
    return {slot: default_discount_rule() for slot in DISCOUNT_SLOTS}


def sanitize_discount_rule(raw: Optional[dict]) -> dict:
    rule = default_discount_rule()
    if not isinstance(raw, dict):
        return rule

    if "enabled" in raw:
        rule["enabled"] = bool(raw["enabled"])

    dtype = str(raw.get("type", "percent") or "percent").strip().lower()
    if dtype in DISCOUNT_TYPES:
        rule["type"] = dtype

    val_raw = raw.get("value", 0.0)
    try:
        fval = parse_finite_number(val_raw)
        if fval >= 0:
            if rule["type"] == "percent":
                if fval <= 100.0:
                    rule["value"] = round(fval, 2)
            else:
                rule["value"] = int(round(fval))
    except ValueError:
        pass

    start_dt = _parse_iso_date_safe(raw.get("start_date"))
    end_dt = _parse_iso_date_safe(raw.get("end_date"))
    if start_dt and end_dt and end_dt < start_dt:
        start_dt = None
        end_dt = None
    rule["start_date"] = start_dt.isoformat() if start_dt else ""
    rule["end_date"] = end_dt.isoformat() if end_dt else ""
    rule["label"] = str(raw.get("label") or "").strip()[:40]
    return rule


def sanitize_discounts(raw: Optional[dict]) -> Dict[str, dict]:
    out = default_discounts()
    if not isinstance(raw, dict):
        return out
    for slot in DISCOUNT_SLOTS:
        if slot in raw:
            out[slot] = sanitize_discount_rule(raw.get(slot))
    return out


def validate_discount_rule(
    enabled: bool,
    disc_type: str,
    value,
    start_date: str = "",
    end_date: str = "",
    label: str = "",
) -> Tuple[bool, str, dict]:
    dtype = str(disc_type or "").strip().lower()
    if dtype not in DISCOUNT_TYPES:
        return False, "Tipe diskon harus Persentase (%) atau Nominal Tetap (Rp).", {}

    try:
        fval = parse_finite_number(value)
    except ValueError:
        return False, "Nilai diskon harus berupa angka valid.", {}
    if fval < 0:
        return False, "Nilai diskon tidak boleh bernilai negatif.", {}

    if dtype == "percent":
        if fval > 100.0:
            return False, "Diskon persentase tidak boleh melebihi 100%.", {}
        clean_val = round(fval, 2)
    else:
        if fval != int(fval):
            return False, "Diskon nominal tetap harus berupa angka bulat (Rupiah).", {}
        clean_val = int(fval)

    ok_s, err_s, start_dt, start_str = _parse_iso_date_strict(start_date, "Tanggal mulai")
    if not ok_s:
        return False, err_s, {}
    ok_e, err_e, end_dt, end_str = _parse_iso_date_strict(end_date, "Tanggal berakhir")
    if not ok_e:
        return False, err_e, {}
    if start_dt and end_dt and end_dt < start_dt:
        return False, "Tanggal berakhir tidak boleh lebih awal dari tanggal mulai.", {}

    clean_label = str(label or "").strip()[:40]
    return True, "", {
        "enabled": bool(enabled),
        "type": dtype,
        "value": clean_val,
        "start_date": start_str,
        "end_date": end_str,
        "label": clean_label,
    }


def evaluate_discount(
    original_price_rp: int,
    rule: Optional[dict],
    as_of: Optional[date] = None,
) -> dict:
    """
    Evaluasi aturan diskon terhadap `original_price_rp` pada tanggal `as_of`.
    Harga akhir selalu di-clamp ke >= Rp 0.
    """
    orig = max(0, int(original_price_rp))
    today = as_of or date.today()
    r = sanitize_discount_rule(rule)

    start_dt = _parse_iso_date_safe(r["start_date"])
    end_dt = _parse_iso_date_safe(r["end_date"])

    if not r["enabled"] or float(r["value"]) <= 0:
        status = "INACTIVE"
    elif start_dt is not None and today < start_dt:
        status = "SCHEDULED"
    elif end_dt is not None and today > end_dt:
        status = "EXPIRED"
    else:
        status = "ACTIVE"

    if status == "ACTIVE" and orig > 0:
        if r["type"] == "percent":
            raw_disc = int(round(orig * float(r["value"]) / 100.0))
        else:
            raw_disc = int(r["value"])
        clamped_to_zero = raw_disc > orig
        discount_amount_rp = min(orig, max(0, raw_disc))
        final_price_rp = max(0, orig - discount_amount_rp)
        effective_pct = round((discount_amount_rp / orig) * 100.0, 1)
        if r["type"] == "percent":
            core_val = f"{float(r['value']):g}%"
        else:
            core_val = _fmt_rp_plain(discount_amount_rp)
        if r["label"]:
            badge_text = f"{r['label']} (-{core_val})"
        else:
            badge_text = f"Hemat {core_val}"
        active = discount_amount_rp > 0
    else:
        clamped_to_zero = False
        discount_amount_rp = 0
        final_price_rp = orig
        effective_pct = 0.0
        badge_text = ""
        active = False

    return {
        "active": active,
        "status": status,
        "original_price_rp": orig,
        "discount_amount_rp": discount_amount_rp,
        "final_price_rp": final_price_rp,
        "clamped_to_zero": clamped_to_zero,
        "effective_pct": effective_pct,
        "badge_text": badge_text,
        "type": r["type"],
        "value": r["value"],
        "start_date": r["start_date"],
        "end_date": r["end_date"],
        "label": r["label"],
    }


def evaluate_trial_discount(regular_price_rp: int, offer: dict) -> dict:
    # Trial berharga tetap. Aturan promo slot reguler tidak ikut dievaluasi.
    price = offer["trial_price"]
    discount = regular_price_rp - price
    return {
        "active": discount > 0,
        "status": "ACTIVE",
        "original_price_rp": regular_price_rp,
        "discount_amount_rp": discount,
        "final_price_rp": price,
        "clamped_to_zero": False,
        "effective_pct": round(discount * 100 / regular_price_rp, 1),
        "badge_text": offer["label"],
        "type": "fixed",
        "value": discount,
        "start_date": "",
        "end_date": "",
        "label": offer["label"],
    }


def format_discount_value_short(rule: dict) -> str:
    r = sanitize_discount_rule(rule)
    if float(r["value"]) <= 0:
        return "-"
    if r["type"] == "percent":
        return f"{float(r['value']):g}%"
    return _fmt_rp_plain(int(r["value"]))
