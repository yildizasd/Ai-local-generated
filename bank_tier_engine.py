"""
bank_tier_engine.py: Modular Customer Tier Engine untuk Celeste Bank (/bank).

Catatan arsitektur:
- Modul murni (tidak mengimpor Gradio, ui_theme, bank_portal, atau bank_service).
- Seluruh fungsi evaluasi menerima parameter `as_of: Optional[date] = None` agar
  pengujian snapshot harian 30 hari & grace period downgrade bersifat deterministik.
- Sinkronisasi tipe kartu (`card_type`, `card_tier`) HANYA memperbarui atribut visual
  tanpa menyentuh `last4`, `expiry`, `cvv_hash`, `cvv_salt`, `card_number_enc`,
  `cvv_enc`, atau `created_at` sehingga fingerprint sesi `/work/` tetap valid.
"""
import copy
import math
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from numeric_input import parse_whole_number

TIER_REGULAR = "regular"
TIER_PREMIUM = "premium"
TIER_PRIORITY = "priority"

PREMIUM_MIN_BALANCE_RP = 20_000_000
PRIORITY_MIN_BALANCE_RP = 75_000_000  # Priority strictly > Rp 75.000.000

AVG_WINDOW_DAYS = 30
DOWNGRADE_GRACE_DAYS = 30
MAX_SNAPSHOT_HISTORY_DAYS = 90
MAX_TIER_HISTORY = 50

# Override tier manual oleh Admin (Tahap 5A)
OVERRIDE_EVAL_CYCLE_DAYS = 30   # override "sampai evaluasi berikutnya" = 1 siklus evaluasi 30 hari
OVERRIDE_DEFAULT_LOCK_DAYS = 90  # default durasi kunci tier sementara
OVERRIDE_MAX_LOCK_DAYS = 365

# Konfigurasi tier dinamis (Tahap 5B — No-Code Config)
MAX_GRACE_DAYS = 365
MAX_FREE_TRANSFERS = 10_000
MAX_CASHBACK_PCT = 50.0
SUPPORTED_FX_CODES = ("USD", "SGD", "EUR", "JPY")
DEFAULT_FX_SPREAD_PCT = 1.0
MAX_FX_SPREAD_PCT = 10.0
DEFAULT_INVEST_FEE_PCT = 0.5
MAX_INVEST_FEE_PCT = 10.0

# Biaya Admin Bulanan & Batas Tunggakan (Pilihan 2B)
DEFAULT_MONTHLY_ADMIN_FEE_RP: Dict[str, int] = {
    TIER_REGULAR: 5_000,
    TIER_PREMIUM: 0,
    TIER_PRIORITY: 0,
}
MAX_MONTHLY_ADMIN_FEE_RP = 10_000_000
DEFAULT_MAX_ARREARS_MONTHS = 3
MIN_ARREARS_MONTHS = 0
MAX_ARREARS_MONTHS = 1_200
ARREARS_CONFIRM_PHRASE = "SETUJUI BATAS EKSTREM"

DEFAULT_TIER_CONFIG: dict = {
    "premium_min_balance_rp": PREMIUM_MIN_BALANCE_RP,
    "priority_min_balance_rp": PRIORITY_MIN_BALANCE_RP,
    "downgrade_grace_days": DOWNGRADE_GRACE_DAYS,
    "monthly_free_transfers": {
        TIER_REGULAR: 0,
        TIER_PREMIUM: 20,
        TIER_PRIORITY: 100,
    },
    "cashback_rate_pct": {
        TIER_REGULAR: 0.0,
        TIER_PREMIUM: 1.0,
        TIER_PRIORITY: 2.0,
    },
    "fx_rates_idr": {
        "USD": 16_000,
        "SGD": 11_900,
        "EUR": 17_300,
        "JPY": 106,
    },
    "fx_spread_pct": DEFAULT_FX_SPREAD_PCT,
    "invest_fee_pct": DEFAULT_INVEST_FEE_PCT,
    "monthly_admin_fee_rp": dict(DEFAULT_MONTHLY_ADMIN_FEE_RP),
    "max_arrears_months": DEFAULT_MAX_ARREARS_MONTHS,
}


def _parse_whole_number_strict(val, label: str) -> Tuple[bool, str, int]:
    if isinstance(val, bool) or val is None:
        return False, f"{label} harus berupa angka bulat.", 0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0
        raw = s
    else:
        raw = val
    try:
        whole = parse_whole_number(raw)
    except ValueError:
        return False, f"{label} harus berupa angka bulat valid.", 0
    return True, "", int(whole)


def get_arrears_risk_level(months: int) -> str:
    """Klasifikasi zona risiko psikologis untuk batas tunggakan (0–1.200 bulan)."""
    try:
        m = int(months)
    except (TypeError, ValueError):
        return "invalid"
    if isinstance(months, bool):
        return "invalid"
    if MIN_ARREARS_MONTHS <= m <= 3:
        return "normal"
    if 4 <= m <= 12:
        return "warn"
    if 13 <= m <= 60:
        return "danger"
    if 61 <= m <= MAX_ARREARS_MONTHS:
        return "critical"
    return "invalid"


def validate_monthly_admin_fee_fields(
    regular_fee_rp,
    premium_fee_rp,
    priority_fee_rp,
    max_arrears_months,
) -> Tuple[bool, str, dict, int]:
    """Validasi fail-closed tarif biaya admin bulanan per tier dan batas tunggakan."""
    fee_map: Dict[str, int] = {}
    inputs = (
        (TIER_REGULAR, "Regular", regular_fee_rp),
        (TIER_PREMIUM, "Premium", premium_fee_rp),
        (TIER_PRIORITY, "Priority", priority_fee_rp),
    )
    for tid, lbl, raw_val in inputs:
        ok, err, mv = _parse_whole_number_strict(raw_val, f"Biaya admin bulanan {lbl}")
        if not ok:
            return False, err, {}, 0
        if mv < 0:
            return False, f"Biaya admin bulanan {lbl} tidak boleh negatif (minimal Rp 0).", {}, 0
        if mv > MAX_MONTHLY_ADMIN_FEE_RP:
            return (
                False,
                f"Biaya admin bulanan {lbl} melebihi batas aman Rp {MAX_MONTHLY_ADMIN_FEE_RP:,}".replace(",", ".") + ".",
                {},
                0,
            )
        fee_map[tid] = mv

    ok, err, ma = _parse_whole_number_strict(max_arrears_months, "Batas maksimal tunggakan (bulan)")
    if not ok:
        return False, err, {}, 0
    if not (MIN_ARREARS_MONTHS <= ma <= MAX_ARREARS_MONTHS):
        return (
            False,
            f"Batas maksimal tunggakan harus di antara {MIN_ARREARS_MONTHS} dan {MAX_ARREARS_MONTHS:,}".replace(",", ".") + " bulan.",
            {},
            0,
        )
    return True, "", fee_map, ma


def _parse_strict_int(val, label: str) -> Tuple[bool, str, int]:
    if isinstance(val, bool) or val is None:
        return False, f"{label} harus berupa angka bulat.", 0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0
        try:
            fval = float(s)
        except ValueError:
            return False, f"{label} harus berupa angka bulat.", 0
    elif isinstance(val, (int, float)):
        fval = float(val)
    else:
        return False, f"{label} harus berupa angka bulat.", 0
    if not math.isfinite(fval):
        return False, f"{label} harus berupa angka valid.", 0
    if fval != int(fval):
        return False, f"{label} harus berupa angka bulat.", 0
    return True, "", int(fval)


def _parse_strict_float(val, label: str) -> Tuple[bool, str, float]:
    if isinstance(val, bool) or val is None:
        return False, f"{label} harus berupa angka.", 0.0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0.0
        try:
            fval = float(s)
        except ValueError:
            return False, f"{label} harus berupa angka.", 0.0
    elif isinstance(val, (int, float)):
        fval = float(val)
    else:
        return False, f"{label} harus berupa angka.", 0.0
    if not math.isfinite(fval):
        return False, f"{label} harus berupa angka valid.", 0.0
    return True, "", fval


def sanitize_tier_config(raw: Optional[dict]) -> dict:
    """Normalisasi dict konfigurasi tier dengan fallback aman ke DEFAULT_TIER_CONFIG."""
    cfg = copy.deepcopy(DEFAULT_TIER_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    ok, _, prem = _parse_strict_int(raw.get("premium_min_balance_rp"), "Batas Premium")
    if ok and prem >= 1:
        cfg["premium_min_balance_rp"] = prem

    ok, _, prio = _parse_strict_int(raw.get("priority_min_balance_rp"), "Batas Priority")
    if ok and prio >= 1:
        cfg["priority_min_balance_rp"] = prio

    if cfg["priority_min_balance_rp"] <= cfg["premium_min_balance_rp"]:
        cfg["premium_min_balance_rp"] = DEFAULT_TIER_CONFIG["premium_min_balance_rp"]
        cfg["priority_min_balance_rp"] = DEFAULT_TIER_CONFIG["priority_min_balance_rp"]

    ok, _, gdays = _parse_strict_int(raw.get("downgrade_grace_days"), "Grace period")
    if ok and 1 <= gdays <= MAX_GRACE_DAYS:
        cfg["downgrade_grace_days"] = gdays

    raw_q = raw.get("monthly_free_transfers")
    if isinstance(raw_q, dict):
        for tid in (TIER_REGULAR, TIER_PREMIUM, TIER_PRIORITY):
            if tid in raw_q:
                ok, _, qv = _parse_strict_int(raw_q.get(tid), f"Kuota {tid}")
                if ok and 0 <= qv <= MAX_FREE_TRANSFERS:
                    cfg["monthly_free_transfers"][tid] = qv

    raw_cb = raw.get("cashback_rate_pct")
    if isinstance(raw_cb, dict):
        for tid in (TIER_REGULAR, TIER_PREMIUM, TIER_PRIORITY):
            if tid in raw_cb:
                ok, _, cv = _parse_strict_float(raw_cb.get(tid), f"Cashback {tid}")
                if ok and 0.0 <= cv <= MAX_CASHBACK_PCT:
                    cfg["cashback_rate_pct"][tid] = round(cv, 2)

    raw_fx = raw.get("fx_rates_idr")
    if isinstance(raw_fx, dict):
        for code in SUPPORTED_FX_CODES:
            if code in raw_fx:
                ok, _, fv = _parse_strict_int(raw_fx.get(code), f"Kurs {code}")
                if ok and fv >= 1:
                    cfg["fx_rates_idr"][code] = fv

    if "fx_spread_pct" in raw:
        ok, _, sv = _parse_strict_float(raw.get("fx_spread_pct"), "Spread FX")
        if ok and 0.0 <= sv <= MAX_FX_SPREAD_PCT:
            cfg["fx_spread_pct"] = round(sv, 2)

    if "invest_fee_pct" in raw:
        ok, _, iv = _parse_strict_float(raw.get("invest_fee_pct"), "Biaya transaksi investasi")
        if ok and 0.0 <= iv <= MAX_INVEST_FEE_PCT:
            cfg["invest_fee_pct"] = round(iv, 2)

    raw_mfee = raw.get("monthly_admin_fee_rp")
    if isinstance(raw_mfee, dict):
        for tid in (TIER_REGULAR, TIER_PREMIUM, TIER_PRIORITY):
            if tid in raw_mfee:
                ok, _, mv = _parse_whole_number_strict(raw_mfee.get(tid), f"Biaya admin bulanan {tid}")
                if ok and 0 <= mv <= MAX_MONTHLY_ADMIN_FEE_RP:
                    cfg["monthly_admin_fee_rp"][tid] = mv

    if "max_arrears_months" in raw:
        ok, _, ma = _parse_whole_number_strict(raw.get("max_arrears_months"), "Batas maksimal tunggakan (bulan)")
        if ok and MIN_ARREARS_MONTHS <= ma <= MAX_ARREARS_MONTHS:
            cfg["max_arrears_months"] = ma

    return cfg


def validate_tier_config(raw: dict) -> Tuple[bool, str, dict]:
    """Validasi ketat seluruh parameter konfigurasi tier dinamis dari Admin."""
    if not isinstance(raw, dict):
        return False, "Format konfigurasi tier tidak valid.", copy.deepcopy(DEFAULT_TIER_CONFIG)

    ok, err, prem = _parse_strict_int(raw.get("premium_min_balance_rp"), "Batas saldo Premium")
    if not ok:
        return False, err, {}
    if prem < 1:
        return False, "Batas saldo minimal Premium harus minimal Rp 1.", {}

    ok, err, prio = _parse_strict_int(raw.get("priority_min_balance_rp"), "Batas saldo Priority")
    if not ok:
        return False, err, {}
    if prio <= prem:
        return False, "Batas saldo Priority harus lebih besar dari batas saldo Premium.", {}

    ok, err, gdays = _parse_strict_int(raw.get("downgrade_grace_days"), "Durasi masa tenggang (grace period)")
    if not ok:
        return False, err, {}
    if not (1 <= gdays <= MAX_GRACE_DAYS):
        return False, f"Durasi masa tenggang harus di antara 1 dan {MAX_GRACE_DAYS} hari.", {}

    raw_q = raw.get("monthly_free_transfers")
    if not isinstance(raw_q, dict):
        return False, "Data kuota transfer gratis tidak valid.", {}
    quotas: Dict[str, int] = {}
    for tid, lbl in ((TIER_REGULAR, "Regular"), (TIER_PREMIUM, "Premium"), (TIER_PRIORITY, "Priority")):
        ok, err, qv = _parse_strict_int(raw_q.get(tid), f"Kuota transfer gratis {lbl}")
        if not ok:
            return False, err, {}
        if not (0 <= qv <= MAX_FREE_TRANSFERS):
            return False, f"Kuota transfer gratis {lbl} harus di antara 0 dan {MAX_FREE_TRANSFERS}.", {}
        quotas[tid] = qv

    raw_cb = raw.get("cashback_rate_pct")
    if not isinstance(raw_cb, dict):
        return False, "Data persentase cashback tidak valid.", {}
    cashbacks: Dict[str, float] = {}
    for tid, lbl in ((TIER_REGULAR, "Regular"), (TIER_PREMIUM, "Premium"), (TIER_PRIORITY, "Priority")):
        ok, err, cv = _parse_strict_float(raw_cb.get(tid), f"Persentase cashback {lbl}")
        if not ok:
            return False, err, {}
        if not (0.0 <= cv <= MAX_CASHBACK_PCT):
            return False, f"Persentase cashback {lbl} harus di antara 0% dan {MAX_CASHBACK_PCT:g}%.", {}
        cashbacks[tid] = round(cv, 2)

    raw_fx = raw.get("fx_rates_idr")
    if not isinstance(raw_fx, dict):
        return False, "Data kurs referensi FX tidak valid.", {}
    fx_rates: Dict[str, int] = {}
    for code in SUPPORTED_FX_CODES:
        ok, err, fv = _parse_strict_int(raw_fx.get(code), f"Kurs referensi {code}")
        if not ok:
            return False, err, {}
        if fv < 1:
            return False, f"Kurs referensi {code} harus lebih besar dari Rp 0.", {}
        fx_rates[code] = fv

    fx_spread_pct = DEFAULT_FX_SPREAD_PCT
    if "fx_spread_pct" in raw:
        ok, err, sv = _parse_strict_float(raw.get("fx_spread_pct"), "Spread FX")
        if not ok:
            return False, err, {}
        if not (0.0 <= sv <= MAX_FX_SPREAD_PCT):
            return False, f"Spread FX harus di antara 0% dan {MAX_FX_SPREAD_PCT:g}%.", {}
        fx_spread_pct = round(sv, 2)

    invest_fee_pct = DEFAULT_INVEST_FEE_PCT
    if "invest_fee_pct" in raw:
        ok, err, iv = _parse_strict_float(raw.get("invest_fee_pct"), "Biaya transaksi investasi")
        if not ok:
            return False, err, {}
        if not (0.0 <= iv <= MAX_INVEST_FEE_PCT):
            return False, f"Biaya transaksi investasi harus di antara 0% dan {MAX_INVEST_FEE_PCT:g}%.", {}
        invest_fee_pct = round(iv, 2)

    monthly_admin_fee_rp = dict(DEFAULT_MONTHLY_ADMIN_FEE_RP)
    if "monthly_admin_fee_rp" in raw:
        raw_mfee = raw.get("monthly_admin_fee_rp")
        if not isinstance(raw_mfee, dict):
            return False, "Data biaya admin bulanan per tier tidak valid.", {}
        for tid, lbl in ((TIER_REGULAR, "Regular"), (TIER_PREMIUM, "Premium"), (TIER_PRIORITY, "Priority")):
            ok, err, mv = _parse_whole_number_strict(raw_mfee.get(tid), f"Biaya admin bulanan {lbl}")
            if not ok:
                return False, err, {}
            if mv < 0:
                return False, f"Biaya admin bulanan {lbl} tidak boleh negatif (minimal Rp 0).", {}
            if mv > MAX_MONTHLY_ADMIN_FEE_RP:
                return (
                    False,
                    f"Biaya admin bulanan {lbl} melebihi batas aman Rp {MAX_MONTHLY_ADMIN_FEE_RP:,}".replace(",", ".") + ".",
                    {},
                )
            monthly_admin_fee_rp[tid] = mv

    max_arrears_months = DEFAULT_MAX_ARREARS_MONTHS
    if "max_arrears_months" in raw:
        ok, err, ma = _parse_whole_number_strict(raw.get("max_arrears_months"), "Batas maksimal tunggakan (bulan)")
        if not ok:
            return False, err, {}
        if not (MIN_ARREARS_MONTHS <= ma <= MAX_ARREARS_MONTHS):
            return (
                False,
                f"Batas maksimal tunggakan harus di antara {MIN_ARREARS_MONTHS} dan {MAX_ARREARS_MONTHS:,}".replace(",", ".") + " bulan.",
                {},
            )
        max_arrears_months = ma

    return True, "", {
        "premium_min_balance_rp": prem,
        "priority_min_balance_rp": prio,
        "downgrade_grace_days": gdays,
        "monthly_free_transfers": quotas,
        "cashback_rate_pct": cashbacks,
        "fx_rates_idr": fx_rates,
        "fx_spread_pct": fx_spread_pct,
        "invest_fee_pct": invest_fee_pct,
        "monthly_admin_fee_rp": monthly_admin_fee_rp,
        "max_arrears_months": max_arrears_months,
    }

TIER_DEFINITIONS: Dict[str, dict] = {
    TIER_REGULAR: {
        "id": TIER_REGULAR,
        "label": "Regular",
        "rank": 0,
        "card_type": "STANDARD",
        "card_badge": "DEBIT VIRTUAL",
        "min_balance_rp": 0,
        "max_balance_rp": PREMIUM_MIN_BALANCE_RP - 1,
    },
    TIER_PREMIUM: {
        "id": TIER_PREMIUM,
        "label": "Premium",
        "rank": 1,
        "card_type": "PLATINUM",
        "card_badge": "PLATINUM DEBIT",
        "min_balance_rp": PREMIUM_MIN_BALANCE_RP,
        "max_balance_rp": PRIORITY_MIN_BALANCE_RP,
    },
    TIER_PRIORITY: {
        "id": TIER_PRIORITY,
        "label": "Priority",
        "rank": 2,
        "card_type": "INFINITE",
        "card_badge": "INFINITE DEBIT",
        "min_balance_rp": PRIORITY_MIN_BALANCE_RP + 1,
        "max_balance_rp": None,
    },
}


def get_tier_definition(tier_id: str) -> dict:
    tid = str(tier_id or TIER_REGULAR).strip().lower()
    if tid not in TIER_DEFINITIONS:
        tid = TIER_REGULAR
    return dict(TIER_DEFINITIONS[tid])


def tier_rank(tier_id: str) -> int:
    return int(get_tier_definition(tier_id)["rank"])


def determine_eligible_tier(avg_balance_rp: int, tier_config: Optional[dict] = None) -> str:
    cfg = sanitize_tier_config(tier_config)
    prem_min = int(cfg["premium_min_balance_rp"])
    prio_min = int(cfg["priority_min_balance_rp"])
    bal = int(avg_balance_rp)
    if bal > prio_min:
        return TIER_PRIORITY
    if bal >= prem_min:
        return TIER_PREMIUM
    return TIER_REGULAR


def _default_tier_state() -> dict:
    return {
        "current_tier": TIER_REGULAR,
        "eligible_tier": TIER_REGULAR,
        "avg_balance_30d_rp": 0,
        "snapshot_days_count": 0,
        "used_current_balance_fallback": True,
        "downgrade_pending_tier": None,
        "downgrade_grace_started_at": None,
        "downgrade_grace_expires_at": None,
        "downgrade_grace_days": None,
        "last_evaluated_date": "",
        "last_tier_change_at": "",
        "manual_override": None,
        "history": [],
    }


def ensure_tier_schema(account: dict) -> bool:
    """Inisialisasi skema tier_state & daily_balance_snapshots secara aman pada akun lama/baru."""
    changed = False
    if not isinstance(account.get("daily_balance_snapshots"), dict):
        account["daily_balance_snapshots"] = {}
        changed = True

    defaults = _default_tier_state()
    state = account.get("tier_state")
    if not isinstance(state, dict):
        account["tier_state"] = defaults
        return True

    for key, default_val in defaults.items():
        if key not in state:
            state[key] = list(default_val) if isinstance(default_val, list) else default_val
            changed = True

    if state.get("current_tier") not in TIER_DEFINITIONS:
        state["current_tier"] = TIER_REGULAR
        changed = True
    if state.get("eligible_tier") not in TIER_DEFINITIONS:
        state["eligible_tier"] = state["current_tier"]
        changed = True
    if not isinstance(state.get("history"), list):
        state["history"] = []
        changed = True
    if state.get("manual_override") is not None and not isinstance(state.get("manual_override"), dict):
        state["manual_override"] = None
        changed = True

    return changed


def _parse_iso_date(raw: Optional[str]) -> Optional[date]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _append_tier_history(
    state: dict,
    event_type: str,
    from_tier: str,
    to_tier: str,
    avg_balance_rp: int,
    as_of: date,
    note: str = "",
) -> None:
    history = state.setdefault("history", [])
    entry = {
        "event": event_type,
        "date": as_of.isoformat(),
        "time": datetime.now().isoformat(timespec="seconds"),
        "from_tier": from_tier,
        "to_tier": to_tier,
        "avg_balance_30d_rp": int(avg_balance_rp),
        "note": note,
    }
    history.insert(0, entry)
    state["history"] = history[:MAX_TIER_HISTORY]


def record_daily_balance_snapshot(
    account: dict,
    as_of: Optional[date] = None,
    effective_balance_rp: Optional[int] = None,
) -> bool:
    """Catat/perbarui snapshot saldo/AUM harian untuk tanggal `as_of` dan pangkas > 90 hari."""
    changed = ensure_tier_schema(account)
    today = as_of or date.today()
    today_key = today.isoformat()
    current_bal = (
        int(effective_balance_rp)
        if effective_balance_rp is not None
        else int(account.get("balance_rp", 0))
    )

    snapshots: dict = account["daily_balance_snapshots"]
    if snapshots.get(today_key) != current_bal:
        snapshots[today_key] = current_bal
        changed = True

    cutoff = today - timedelta(days=MAX_SNAPSHOT_HISTORY_DAYS)
    for k in list(snapshots.keys()):
        snap_dt = _parse_iso_date(k)
        if snap_dt is None or snap_dt < cutoff:
            snapshots.pop(k, None)
            changed = True

    return changed


def compute_30d_average_balance(
    account: dict,
    as_of: Optional[date] = None,
    effective_balance_rp: Optional[int] = None,
) -> dict:
    """
    Hitung saldo/AUM rata-rata rolling 30 hari kalender.
    Jika snapshot harian dalam jendela 30 hari belum mencapai 30 hari,
    gunakan saldo/AUM saat ini sebagai fallback sementara sambil tetap mencatat snapshot.
    """
    ensure_tier_schema(account)
    today = as_of or date.today()
    window_start = today - timedelta(days=AVG_WINDOW_DAYS - 1)
    current_bal = (
        int(effective_balance_rp)
        if effective_balance_rp is not None
        else int(account.get("balance_rp", 0))
    )

    window_values: List[int] = []
    for key, raw_val in account.get("daily_balance_snapshots", {}).items():
        snap_dt = _parse_iso_date(key)
        if snap_dt is None:
            continue
        if window_start <= snap_dt <= today:
            try:
                window_values.append(int(raw_val))
            except (TypeError, ValueError):
                continue

    snap_count = len(window_values)
    recorded_avg = int(round(sum(window_values) / snap_count)) if snap_count > 0 else current_bal

    if snap_count >= AVG_WINDOW_DAYS:
        return {
            "avg_balance_30d_rp": recorded_avg,
            "recorded_days_avg_rp": recorded_avg,
            "snapshot_days_count": snap_count,
            "used_current_balance_fallback": False,
        }

    return {
        "avg_balance_30d_rp": current_bal,
        "recorded_days_avg_rp": recorded_avg,
        "snapshot_days_count": snap_count,
        "used_current_balance_fallback": True,
    }


def _clear_manual_override(
    state: dict,
    event_type: str,
    from_tier: str,
    to_tier: str,
    avg_balance_rp: int,
    as_of: date,
    note: str = "",
) -> None:
    ov = state.get("manual_override")
    if isinstance(ov, dict):
        ov["active"] = False
        ov["ended_at"] = as_of.isoformat()
    state["manual_override"] = None
    _append_tier_history(state, event_type, from_tier, to_tier, avg_balance_rp, as_of, note=note)


def apply_manual_tier_override(
    account: dict,
    new_tier: str,
    locked: bool,
    admin_username: str,
    reason: str,
    lock_days: Optional[int] = None,
    as_of: Optional[date] = None,
) -> dict:
    """
    Terapkan override tier manual oleh Admin (pemanggil sebaiknya sudah mengevaluasi tier lebih dulu).
    - locked=True  : tier dikunci sementara selama `lock_days` (default 90, maks 365) dan tidak tertimpa evaluasi 30 hari.
    - locked=False : berlaku sampai evaluasi berikutnya (1 siklus 30 hari), setelah itu kembali otomatis.
    Saat berakhir/dilepas, tier langsung mengikuti hasil evaluasi otomatis (tanpa masa tenggang tambahan).
    """
    tid = str(new_tier or "").strip().lower()
    if tid not in TIER_DEFINITIONS:
        raise ValueError("Tier tujuan tidak valid.")
    ensure_tier_schema(account)
    today = as_of or date.today()
    state = account["tier_state"]
    old_tier = str(state.get("current_tier", TIER_REGULAR))
    if old_tier not in TIER_DEFINITIONS:
        old_tier = TIER_REGULAR

    if locked:
        days = OVERRIDE_DEFAULT_LOCK_DAYS if lock_days is None else int(lock_days)
        days = max(1, min(OVERRIDE_MAX_LOCK_DAYS, days))
    else:
        days = OVERRIDE_EVAL_CYCLE_DAYS
    expires = today + timedelta(days=days)

    state["manual_override"] = {
        "active": True,
        "tier": tid,
        "locked": bool(locked),
        "mode": "LOCKED" if locked else "UNTIL_NEXT_EVAL",
        "previous_tier": old_tier,
        "set_by": str(admin_username or ""),
        "set_at": datetime.now().isoformat(timespec="seconds"),
        "starts_at": today.isoformat(),
        "expires_at": expires.isoformat(),
        "days": days,
        "reason": str(reason or "").strip()[:120],
    }
    state["current_tier"] = tid
    state["downgrade_pending_tier"] = None
    state["downgrade_grace_started_at"] = None
    state["downgrade_grace_expires_at"] = None
    state["downgrade_grace_days"] = None
    state["last_tier_change_at"] = today.isoformat()
    mode_lbl = f"dikunci {days} hari" if locked else f"sampai evaluasi berikutnya ({days} hari)"
    _append_tier_history(
        state,
        "ADMIN_OVERRIDE",
        old_tier,
        tid,
        int(state.get("avg_balance_30d_rp", int(account.get("balance_rp", 0)))),
        today,
        note=f"Override Admin {admin_username} ({mode_lbl}): {state['manual_override']['reason']}",
    )
    sync_card_visual_type(account, tid)
    return {
        "old_tier": old_tier,
        "new_tier": tid,
        "locked": bool(locked),
        "expires_at": expires.isoformat(),
        "days": days,
    }


def release_manual_tier_override(
    account: dict,
    admin_username: str,
    reason: str,
    eligible_tier: str,
    as_of: Optional[date] = None,
) -> Optional[dict]:
    """Lepas override aktif dan kembalikan tier ke hasil evaluasi otomatis (`eligible_tier`). None bila tidak ada override."""
    ensure_tier_schema(account)
    state = account["tier_state"]
    ov = state.get("manual_override")
    if not isinstance(ov, dict) or not ov.get("active"):
        return None
    today = as_of or date.today()
    old_tier = str(state.get("current_tier", TIER_REGULAR))
    target = eligible_tier if eligible_tier in TIER_DEFINITIONS else TIER_REGULAR
    _clear_manual_override(
        state, "OVERRIDE_RELEASED", old_tier, target,
        int(state.get("avg_balance_30d_rp", int(account.get("balance_rp", 0)))), today,
        note=f"Override dilepas oleh Admin {admin_username}: {str(reason or '').strip()[:120]}",
    )
    state["current_tier"] = target
    state["last_tier_change_at"] = today.isoformat()
    sync_card_visual_type(account, target)
    return {"old_tier": old_tier, "new_tier": target}


def sync_card_visual_type(account: dict, tier_id: str) -> bool:
    """
    Sinkronkan tipe & badge kartu secara non-destruktif mengikuti tier aktif.
    Tidak menyentuh last4, expiry, cvv_hash, cvv_salt, card_number_enc, cvv_enc, atau created_at.
    """
    card = account.get("card")
    if not isinstance(card, dict):
        return False
    tdef = get_tier_definition(tier_id)
    changed = False
    if card.get("card_type") != tdef["card_type"]:
        card["card_type"] = tdef["card_type"]
        changed = True
    if card.get("card_tier") != tdef["id"]:
        card["card_tier"] = tdef["id"]
        changed = True
    return changed


def evaluate_customer_tier(
    account: dict,
    as_of: Optional[date] = None,
    record_snapshot: bool = True,
    effective_balance_rp: Optional[int] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    """
    Evaluasi tier nasabah berdasarkan saldo/AUM rata-rata 30 hari (atau fallback saldo/AUM saat ini).
    - Upgrade langsung terjadi jika saldo memenuhi syarat tier lebih tinggi.
    - Downgrade memakai masa tenggang (grace period) sesuai konfigurasi sebelum turun.
    - Perubahan `tier_config` bersifat forward-only: masa tenggang yang sudah berjalan tetap
      memakai tanggal kedaluwarsa awal yang tercatat.
    """
    cfg = sanitize_tier_config(tier_config)
    grace_days_cfg = int(cfg["downgrade_grace_days"])
    changed = ensure_tier_schema(account)
    today = as_of or date.today()
    today_iso = today.isoformat()

    if record_snapshot:
        if record_daily_balance_snapshot(account, as_of=today, effective_balance_rp=effective_balance_rp):
            changed = True

    avg_info = compute_30d_average_balance(account, as_of=today, effective_balance_rp=effective_balance_rp)
    avg_bal = int(avg_info["avg_balance_30d_rp"])
    eligible_tier = determine_eligible_tier(avg_bal, tier_config=cfg)

    state = account["tier_state"]
    event_emitted = ""

    # Override manual Admin: tahan tier selama masih berlaku; setelah kedaluwarsa kembali ke hasil evaluasi otomatis.
    override_hold = False
    ov = state.get("manual_override")
    if isinstance(ov, dict) and ov.get("active"):
        ov_exp = _parse_iso_date(ov.get("expires_at"))
        if ov_exp is not None and today >= ov_exp:
            ov_prev = str(state.get("current_tier", TIER_REGULAR))
            _clear_manual_override(
                state, "OVERRIDE_EXPIRED", ov_prev, eligible_tier, avg_bal, today,
                note="Override manual Admin berakhir; tier kembali mengikuti evaluasi otomatis",
            )
            state["current_tier"] = eligible_tier
            state["last_tier_change_at"] = today_iso
            event_emitted = "OVERRIDE_EXPIRED"
            changed = True
        else:
            override_hold = True
            ov_tier = str(ov.get("tier", state.get("current_tier", TIER_REGULAR)))
            if ov_tier not in TIER_DEFINITIONS:
                ov_tier = TIER_REGULAR
            if state.get("current_tier") != ov_tier:
                state["current_tier"] = ov_tier
                changed = True
            if state.get("downgrade_pending_tier") or state.get("downgrade_grace_expires_at"):
                state["downgrade_pending_tier"] = None
                state["downgrade_grace_started_at"] = None
                state["downgrade_grace_expires_at"] = None
                state["downgrade_grace_days"] = None
                changed = True

    prev_tier = str(state.get("current_tier", TIER_REGULAR))
    if prev_tier not in TIER_DEFINITIONS:
        prev_tier = TIER_REGULAR

    cur_rank = tier_rank(prev_tier)
    elig_rank = tier_rank(eligible_tier)
    new_tier = prev_tier

    if override_hold:
        pass
    elif elig_rank > cur_rank:
        # Upgrade otomatis & batalkan grace period bila ada
        new_tier = eligible_tier
        state["current_tier"] = new_tier
        state["downgrade_pending_tier"] = None
        state["downgrade_grace_started_at"] = None
        state["downgrade_grace_expires_at"] = None
        state["downgrade_grace_days"] = None
        state["last_tier_change_at"] = today_iso
        _append_tier_history(
            state,
            "UPGRADE",
            prev_tier,
            new_tier,
            avg_bal,
            today,
            note=f"Upgrade otomatis ke {get_tier_definition(new_tier)['label']}",
        )
        event_emitted = "UPGRADE"
        changed = True
    elif elig_rank == cur_rank:
        # Saldo pulih atau stabil: batalkan masa tenggang downgrade jika sedang aktif
        if state.get("downgrade_pending_tier") or state.get("downgrade_grace_expires_at"):
            _append_tier_history(
                state,
                "GRACE_CANCELLED",
                prev_tier,
                prev_tier,
                avg_bal,
                today,
                note="Saldo kembali memenuhi syarat; masa tenggang downgrade dibatalkan",
            )
            state["downgrade_pending_tier"] = None
            state["downgrade_grace_started_at"] = None
            state["downgrade_grace_expires_at"] = None
            state["downgrade_grace_days"] = None
            event_emitted = "GRACE_CANCELLED"
            changed = True
    else:
        # elig_rank < cur_rank: mulai atau lanjutkan grace period (forward-only: grace aktif tidak diubah)
        grace_exp_dt = _parse_iso_date(state.get("downgrade_grace_expires_at"))
        if grace_exp_dt is None:
            exp_dt = today + timedelta(days=grace_days_cfg)
            state["downgrade_pending_tier"] = eligible_tier
            state["downgrade_grace_started_at"] = today_iso
            state["downgrade_grace_expires_at"] = exp_dt.isoformat()
            state["downgrade_grace_days"] = grace_days_cfg
            _append_tier_history(
                state,
                "GRACE_STARTED",
                prev_tier,
                eligible_tier,
                avg_bal,
                today,
                note=f"Masa tenggang {grace_days_cfg} hari dimulai hingga {exp_dt.isoformat()}",
            )
            event_emitted = "GRACE_STARTED"
            changed = True
        else:
            if state.get("downgrade_pending_tier") != eligible_tier:
                state["downgrade_pending_tier"] = eligible_tier
                changed = True
            if today >= grace_exp_dt:
                used_grace_days = int(state.get("downgrade_grace_days") or grace_days_cfg)
                new_tier = eligible_tier
                state["current_tier"] = new_tier
                state["downgrade_pending_tier"] = None
                state["downgrade_grace_started_at"] = None
                state["downgrade_grace_expires_at"] = None
                state["downgrade_grace_days"] = None
                state["last_tier_change_at"] = today_iso
                _append_tier_history(
                    state,
                    "DOWNGRADE",
                    prev_tier,
                    new_tier,
                    avg_bal,
                    today,
                    note=f"Downgrade setelah masa tenggang {used_grace_days} hari berakhir",
                )
                event_emitted = "DOWNGRADE"
                changed = True

    if state.get("eligible_tier") != eligible_tier:
        state["eligible_tier"] = eligible_tier
        changed = True
    if state.get("avg_balance_30d_rp") != avg_bal:
        state["avg_balance_30d_rp"] = avg_bal
        changed = True
    if state.get("snapshot_days_count") != avg_info["snapshot_days_count"]:
        state["snapshot_days_count"] = avg_info["snapshot_days_count"]
        changed = True
    if state.get("used_current_balance_fallback") != avg_info["used_current_balance_fallback"]:
        state["used_current_balance_fallback"] = avg_info["used_current_balance_fallback"]
        changed = True
    if state.get("last_evaluated_date") != today_iso:
        state["last_evaluated_date"] = today_iso
        changed = True

    if sync_card_visual_type(account, new_tier):
        changed = True

    tdef = get_tier_definition(new_tier)
    return {
        "changed": changed,
        "event": event_emitted,
        "tier_id": new_tier,
        "tier_label": tdef["label"],
        "card_type": tdef["card_type"],
        "card_badge": tdef["card_badge"],
        "eligible_tier": eligible_tier,
        "avg_balance_30d_rp": avg_bal,
        "recorded_days_avg_rp": avg_info["recorded_days_avg_rp"],
        "snapshot_days_count": avg_info["snapshot_days_count"],
        "used_current_balance_fallback": avg_info["used_current_balance_fallback"],
        "downgrade_pending_tier": state.get("downgrade_pending_tier"),
        "downgrade_grace_started_at": state.get("downgrade_grace_started_at"),
        "downgrade_grace_expires_at": state.get("downgrade_grace_expires_at"),
    }


def build_tier_public_summary(
    account: dict,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    """Bangun ringkasan publik tier untuk dashboard, API, dan audit."""
    cfg = sanitize_tier_config(tier_config)
    prem_min = int(cfg["premium_min_balance_rp"])
    prio_min = int(cfg["priority_min_balance_rp"])
    ensure_tier_schema(account)
    today = as_of or date.today()
    state = account["tier_state"]
    cur_tier = str(state.get("current_tier", TIER_REGULAR))
    tdef = get_tier_definition(cur_tier)

    pending_tier = state.get("downgrade_pending_tier")
    grace_exp_str = state.get("downgrade_grace_expires_at")
    grace_exp_dt = _parse_iso_date(grace_exp_str)
    grace_days_remaining = 0
    if pending_tier and grace_exp_dt is not None:
        grace_days_remaining = max(0, (grace_exp_dt - today).days)
    grace_period_days = int(state.get("downgrade_grace_days") or cfg["downgrade_grace_days"])

    ov = state.get("manual_override") if isinstance(state.get("manual_override"), dict) else None
    ov_active = bool(ov and ov.get("active"))
    ov_exp_dt = _parse_iso_date(ov.get("expires_at")) if ov_active else None
    ov_tier = str(ov.get("tier")) if ov_active else None

    avg_bal = int(state.get("avg_balance_30d_rp", int(account.get("balance_rp", 0))))
    if cur_tier == TIER_REGULAR:
        next_tier = TIER_PREMIUM
        next_tier_label = TIER_DEFINITIONS[TIER_PREMIUM]["label"]
        next_tier_min_rp = prem_min
        amount_to_next = max(0, prem_min - avg_bal)
    elif cur_tier == TIER_PREMIUM:
        next_tier = TIER_PRIORITY
        next_tier_label = TIER_DEFINITIONS[TIER_PRIORITY]["label"]
        next_tier_min_rp = prio_min + 1
        amount_to_next = max(0, (prio_min + 1) - avg_bal)
    else:
        next_tier = None
        next_tier_label = "Tier Tertinggi"
        next_tier_min_rp = None
        amount_to_next = 0

    return {
        "tier_id": cur_tier,
        "tier_label": tdef["label"],
        "tier_rank": tdef["rank"],
        "card_type": tdef["card_type"],
        "card_badge": tdef["card_badge"],
        "eligible_tier": state.get("eligible_tier", cur_tier),
        "avg_balance_30d_rp": avg_bal,
        "snapshot_days_count": int(state.get("snapshot_days_count", 0)),
        "used_current_balance_fallback": bool(state.get("used_current_balance_fallback", True)),
        "downgrade_pending_tier": pending_tier,
        "downgrade_pending_label": get_tier_definition(pending_tier)["label"] if pending_tier else None,
        "downgrade_grace_started_at": state.get("downgrade_grace_started_at"),
        "downgrade_grace_expires_at": grace_exp_str,
        "grace_days_remaining": grace_days_remaining,
        "grace_period_days": grace_period_days,
        "premium_min_balance_rp": prem_min,
        "priority_min_balance_rp": prio_min,
        "next_tier": next_tier,
        "next_tier_label": next_tier_label,
        "next_tier_min_rp": next_tier_min_rp,
        "amount_to_next_tier_rp": amount_to_next,
        "last_evaluated_date": state.get("last_evaluated_date", ""),
        "last_tier_change_at": state.get("last_tier_change_at", ""),
        "manual_override_active": ov_active,
        "manual_override_tier": ov_tier,
        "manual_override_label": get_tier_definition(ov_tier)["label"] if ov_tier else None,
        "manual_override_locked": bool(ov.get("locked")) if ov_active else False,
        "manual_override_expires_at": ov.get("expires_at") if ov_active else None,
        "manual_override_days_remaining": max(0, (ov_exp_dt - today).days) if ov_exp_dt else 0,
        "manual_override_set_by": ov.get("set_by") if ov_active else None,
        "manual_override_reason": ov.get("reason") if ov_active else None,
        "history": list(state.get("history", [])[:15]),
    }
