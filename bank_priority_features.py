"""
bank_priority_features.py: Modul 5 fitur eksklusif Tier Priority Celeste Bank (/bank).

Seluruh fitur dikontrol oleh feature flags dari bank_benefits_engine.py:
1. Wealth Dashboard (`wealth_dashboard`)
2. Multi-Currency Wallet Virtual (`multi_currency_wallet`)
3. Investment Simulator (`investment_simulator`)
4. Personal Banking Advisor (`personal_banking_advisor`)
5. Advanced Financial Reports (`advanced_financial_reports`)

Catatan konsistensi AUM:
- Total Aset (AUM) = Saldo IDR Utama (`balance_rp`) + Nilai FX eq. IDR + Nilai Pasar Investasi.
- Savings Goals merupakan earmark virtual DI DALAM `balance_rp` sehingga TIDAK PERNAH dihitung ganda.
- Seluruh konversi valas & transaksi beli/jual investasi mendukung `idempotency_key` untuk
  mencegah eksekusi / mutasi ganda.
"""
import csv
import hashlib
import html
import os
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from bank_benefits_engine import has_feature_access
from bank_premium_features import (
    STATEMENT_EXPORT_DIR,
    _build_payment_tax_map,
    _extract_payment_tax_from_mutation,
    ensure_goals_schema,
    summarize_savings_goals,
)
import bank_service
from numeric_input import parse_finite_number, parse_whole_number
from bank_tier_engine import (
    PRIORITY_MIN_BALANCE_RP,
    build_tier_public_summary,
    evaluate_customer_tier,
    get_tier_definition,
    sanitize_tier_config,
)

FEATURE_WEALTH = "wealth_dashboard"
FEATURE_FX = "multi_currency_wallet"
FEATURE_INVEST = "investment_simulator"
FEATURE_ADVISOR = "personal_banking_advisor"
FEATURE_ADV_REPORTS = "advanced_financial_reports"

FX_REFERENCE_RATES: Dict[str, dict] = {
    "USD": {"code": "USD", "name": "US Dollar", "symbol": "$", "rate_idr": 16_000, "decimals": 2},
    "SGD": {"code": "SGD", "name": "Singapore Dollar", "symbol": "S$", "rate_idr": 11_900, "decimals": 2},
    "EUR": {"code": "EUR", "name": "Euro", "symbol": "€", "rate_idr": 17_300, "decimals": 2},
    "JPY": {"code": "JPY", "name": "Japanese Yen", "symbol": "¥", "rate_idr": 106, "decimals": 0},
}

INVESTMENT_INSTRUMENTS: Dict[str, dict] = {
    "RDPU": {
        "code": "RDPU",
        "name": "Reksa Dana Pasar Uang Celeste",
        "type": "Reksa Dana",
        "risk": "Rendah",
        "base_nav_rp": 1_500.0,
        "daily_drift": 0.00025,
        "daily_vol": 0.0007,
    },
    "SBN": {
        "code": "SBN",
        "name": "Obligasi Negara Simulasi (SBN-01)",
        "type": "Obligasi",
        "risk": "Rendah-Menengah",
        "base_nav_rp": 10_000.0,
        "daily_drift": 0.00035,
        "daily_vol": 0.0028,
    },
    "EQ_BLUE": {
        "code": "EQ_BLUE",
        "name": "Saham Bluechip Imperia (CLST)",
        "type": "Saham Simulasi",
        "risk": "Tinggi",
        "base_nav_rp": 5_000.0,
        "daily_drift": 0.0006,
        "daily_vol": 0.0185,
    },
    "GOLD": {
        "code": "GOLD",
        "name": "Emas Digital Simulasi (XAU-ID)",
        "type": "Komoditas",
        "risk": "Menengah",
        "base_nav_rp": 15_000.0,
        "daily_drift": 0.00045,
        "daily_vol": 0.0095,
    },
}

MAX_FX_TX = 200
MAX_INVEST_TX = 250
MAX_WEALTH_SNAPSHOTS = 90
MAX_PRIORITY_IDEMPOTENCY = 1000
MIN_CONVERT_IDR = 10_000
MIN_INVEST_BUY_IDR = 10_000


def _fmt_rp(val: int) -> str:
    return bank_service.format_rupiah(val)


def _fmt_fx(code: str, amount: float) -> str:
    meta = FX_REFERENCE_RATES.get(code.upper(), {"symbol": code + " ", "decimals": 2})
    dec = int(meta["decimals"])
    if dec == 0:
        return f"{meta['symbol']}{int(round(amount)):,}".replace(",", ".")
    return f"{meta['symbol']}{float(amount):,.{dec}f}"


def ensure_priority_schema(account: dict) -> bool:
    """Inisialisasi lazy field Priority Lounge agar kompatibel penuh dengan database lama."""
    changed = False
    if not isinstance(account.get("fx_wallets"), dict):
        account["fx_wallets"] = {c: 0.0 for c in FX_REFERENCE_RATES}
        changed = True
    else:
        for c in FX_REFERENCE_RATES:
            if c not in account["fx_wallets"]:
                account["fx_wallets"][c] = 0.0
                changed = True

    if not isinstance(account.get("fx_transactions"), list):
        account["fx_transactions"] = []
        changed = True

    inv = account.get("investment_portfolio")
    if not isinstance(inv, dict):
        account["investment_portfolio"] = {
            "market_day_offset": 0,
            "holdings": {},
            "realized_pl_rp": 0,
            "transactions": [],
        }
        changed = True
    else:
        if "market_day_offset" not in inv:
            inv["market_day_offset"] = 0
            changed = True
        if not isinstance(inv.get("holdings"), dict):
            inv["holdings"] = {}
            changed = True
        if "realized_pl_rp" not in inv:
            inv["realized_pl_rp"] = 0
            changed = True
        if not isinstance(inv.get("transactions"), list):
            inv["transactions"] = []
            changed = True

    if not isinstance(account.get("wealth_snapshots"), dict):
        account["wealth_snapshots"] = {}
        changed = True
    if not isinstance(account.get("priority_idempotency"), dict):
        account["priority_idempotency"] = {}
        changed = True
    if ensure_goals_schema(account):
        changed = True
    return changed


def _deterministic_nav(code: str, target_day: date) -> float:
    """Hitung NAV harian deterministik berdasarkan SHA-256 `(code, day_iso)`."""
    meta = INVESTMENT_INSTRUMENTS[code]
    base = float(meta["base_nav_rp"])
    drift = float(meta["daily_drift"])
    vol = float(meta["daily_vol"])
    anchor = date(2026, 1, 1)
    days_elapsed = max(-180, min(730, (target_day - anchor).days))

    # Simulasi pergerakan harian deterministik (smooth, reproducible, bebas RNG tak tentu)
    # Gunakan hash hari ini sebagai noise harian + tren drift halus
    h_day = int(hashlib.sha256(f"{code}:{target_day.isoformat()}".encode("utf-8")).hexdigest()[:8], 16)
    noise = ((h_day / 0xFFFFFFFF) * 2.0 - 1.0) * vol
    # Gunakan wave lambat berdasarkan epoch agar kumulatif tampak alami
    wave_h = int(hashlib.sha256(f"{code}:w:{target_day.year}-{target_day.timetuple().tm_yday // 7}".encode("utf-8")).hexdigest()[:8], 16)
    wave = ((wave_h / 0xFFFFFFFF) * 2.0 - 1.0) * (vol * 1.4)
    factor = max(0.55, 1.0 + days_elapsed * drift + wave + noise)
    return round(base * factor, 2)


def get_instrument_quote(code: str, as_of: Optional[date] = None, market_day_offset: int = 0) -> dict:
    clean = str(code or "").strip().upper()
    if clean not in INVESTMENT_INSTRUMENTS:
        raise ValueError(f"Instrumen `{clean}` tidak dikenal.")
    meta = INVESTMENT_INSTRUMENTS[clean]
    eff_day = (as_of or date.today()) + timedelta(days=int(market_day_offset))
    prev_day = eff_day - timedelta(days=1)
    nav_now = _deterministic_nav(clean, eff_day)
    nav_prev = _deterministic_nav(clean, prev_day)
    chg_rp = round(nav_now - nav_prev, 2)
    chg_pct = round(((nav_now - nav_prev) / nav_prev) * 100.0, 2) if nav_prev > 0 else 0.0
    return {
        "code": clean,
        "name": meta["name"],
        "type": meta["type"],
        "risk": meta["risk"],
        "effective_date": eff_day.isoformat(),
        "nav_rp": nav_now,
        "prev_nav_rp": nav_prev,
        "daily_change_rp": chg_rp,
        "daily_change_pct": chg_pct,
    }


def get_fx_reference_rates(tier_config: Optional[dict] = None) -> Dict[str, dict]:
    """Gabungkan metadata FX dengan kurs referensi IDR dinamis dari konfigurasi tier."""
    cfg = sanitize_tier_config(tier_config if tier_config is not None else bank_service.get_tier_config())
    rate_map = cfg.get("fx_rates_idr", {})
    out: Dict[str, dict] = {}
    for code, meta in FX_REFERENCE_RATES.items():
        merged = dict(meta)
        dyn_rate = rate_map.get(code)
        if dyn_rate is not None:
            try:
                if int(dyn_rate) >= 1:
                    merged["rate_idr"] = int(dyn_rate)
            except (TypeError, ValueError):
                pass
        out[code] = merged
    return out


def compute_fx_valuation(account: dict, tier_config: Optional[dict] = None) -> dict:
    ensure_priority_schema(account)
    wallets = account.get("fx_wallets", {})
    rates = get_fx_reference_rates(tier_config)
    items = []
    total_idr = 0
    for code, meta in rates.items():
        bal = float(wallets.get(code, 0.0) or 0.0)
        bal = round(max(0.0, bal), int(meta["decimals"]))
        val_idr = int(round(bal * float(meta["rate_idr"])))
        total_idr += val_idr
        items.append({
            "code": code,
            "name": meta["name"],
            "symbol": meta["symbol"],
            "rate_idr": int(meta["rate_idr"]),
            "decimals": int(meta["decimals"]),
            "balance": bal,
            "balance_formatted": _fmt_fx(code, bal),
            "value_idr": val_idr,
        })
    return {
        "wallets": items,
        "total_fx_idr": total_idr,
        "transactions": list(account.get("fx_transactions", [])[:MAX_FX_TX]),
    }


def compute_investment_valuation(account: dict, as_of: Optional[date] = None) -> dict:
    ensure_priority_schema(account)
    inv = account["investment_portfolio"]
    offset = int(inv.get("market_day_offset", 0) or 0)
    holdings = inv.get("holdings", {})
    eff_day = (as_of or date.today()) + timedelta(days=offset)

    rows = []
    total_cost = 0
    total_market = 0
    total_daily_pl = 0
    total_unrealized_pl = 0

    for code in INVESTMENT_INSTRUMENTS:
        q = get_instrument_quote(code, as_of=as_of, market_day_offset=offset)
        h = holdings.get(code) if isinstance(holdings.get(code), dict) else {}
        units = float(h.get("units", 0.0) or 0.0)
        cost_basis = int(round(float(h.get("total_cost_rp", 0) or 0))) if units > 1e-6 else 0
        avg_cost = round(cost_basis / units, 2) if units > 1e-6 else 0.0
        market_val = int(round(units * q["nav_rp"])) if units > 1e-6 else 0
        prev_val = int(round(units * q["prev_nav_rp"])) if units > 1e-6 else 0
        daily_pl = market_val - prev_val
        unreal_pl = market_val - cost_basis
        unreal_pct = round((unreal_pl / cost_basis) * 100.0, 2) if cost_basis > 0 else 0.0

        total_cost += cost_basis
        total_market += market_val
        total_daily_pl += daily_pl
        total_unrealized_pl += unreal_pl

        rows.append({
            **q,
            "units": round(units, 6),
            "avg_cost_rp": avg_cost,
            "cost_basis_rp": cost_basis,
            "market_value_rp": market_val,
            "daily_pl_rp": daily_pl,
            "unrealized_pl_rp": unreal_pl,
            "unrealized_pl_pct": unreal_pct,
        })

    realized_pl = int(inv.get("realized_pl_rp", 0) or 0)
    return {
        "market_day_offset": offset,
        "effective_date": eff_day.isoformat(),
        "instruments": rows,
        "total_cost_rp": total_cost,
        "total_market_value_rp": total_market,
        "total_daily_pl_rp": total_daily_pl,
        "total_unrealized_pl_rp": total_unrealized_pl,
        "realized_pl_rp": realized_pl,
        "total_pl_rp": total_unrealized_pl + realized_pl,
        "transactions": list(inv.get("transactions", [])[:MAX_INVEST_TX]),
    }


def compute_account_total_wealth_rp(
    account: dict,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> int:
    """Total Aset (AUM) = Saldo IDR utama + FX eq. IDR + Nilai Pasar Investasi (Goals tidak dihitung ganda)."""
    idr_bal = int(account.get("balance_rp", 0))
    fx_val = compute_fx_valuation(account, tier_config=tier_config)["total_fx_idr"]
    inv_val = compute_investment_valuation(account, as_of=as_of)["total_market_value_rp"]
    return idr_bal + fx_val + inv_val


def record_wealth_snapshot(
    account: dict,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> bool:
    ensure_priority_schema(account)
    today = as_of or date.today()
    today_iso = today.isoformat()
    total_w = compute_account_total_wealth_rp(account, as_of=today, tier_config=tier_config)
    snaps = account["wealth_snapshots"]
    changed = snaps.get(today_iso) != total_w
    snaps[today_iso] = total_w
    cutoff = today - timedelta(days=MAX_WEALTH_SNAPSHOTS)
    for k in list(snaps.keys()):
        try:
            if date.fromisoformat(k[:10]) < cutoff:
                snaps.pop(k, None)
                changed = True
        except ValueError:
            snaps.pop(k, None)
            changed = True
    return changed


def _check_priority_gate(
    tier_id: str,
    feature_key: str,
    tier_config: Optional[dict] = None,
) -> Tuple[bool, str]:
    if has_feature_access(tier_id, feature_key):
        return True, ""
    cfg = sanitize_tier_config(tier_config)
    prio_min = int(cfg["priority_min_balance_rp"])
    cur_label = get_tier_definition(tier_id)["label"]
    return (
        False,
        f"Fitur eksklusif ini khusus nasabah **Tier Priority** (tier Anda saat ini: **{cur_label}**). "
        f"Pertahankan Total Aset (AUM) rata-rata 30 hari di atas **{_fmt_rp(prio_min)}** untuk membuka Priority Lounge.",
    )


def _require_priority_feature_unlocked(
    session_token: str,
    feature_key: str,
    ledger: dict,
) -> Tuple[bool, str, Optional[dict], Optional[dict], Optional[dict]]:
    user = bank_service.require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Priority Lounge khusus nasabah pribadi (tidak tersedia untuk Admin Bank).", user, None, None
    tcfg = ledger.get("tier_config")
    acc, _ = bank_service._ensure_account_unlocked(ledger, user["username"])
    ensure_priority_schema(acc)
    aum = compute_account_total_wealth_rp(acc, tier_config=tcfg)
    eval_res = evaluate_customer_tier(acc, record_snapshot=False, effective_balance_rp=aum, tier_config=tcfg)
    allowed, err = _check_priority_gate(eval_res["tier_id"], feature_key, tier_config=tcfg)
    if not allowed:
        return False, err, user, acc, eval_res
    return True, "", user, acc, eval_res


def _store_idem(account: dict, key: str, result: dict) -> None:
    if not key:
        return
    idem_map = account.setdefault("priority_idempotency", {})
    idem_map[key] = result
    if len(idem_map) > MAX_PRIORITY_IDEMPOTENCY:
        overflow = len(idem_map) - MAX_PRIORITY_IDEMPOTENCY
        for old_k in list(idem_map.keys())[:overflow]:
            idem_map.pop(old_k, None)


# ═══════════════════════════════════════════════════════════════
# 1. WEALTH DASHBOARD (TOTAL AUM, ALOKASI & PERTUMBUHAN)
# ═══════════════════════════════════════════════════════════════

def _build_wealth_report_unlocked(
    account: dict,
    tier_eval: dict,
    tier_config: Optional[dict] = None,
) -> dict:
    record_wealth_snapshot(account, tier_config=tier_config)
    balance_rp = int(account.get("balance_rp", 0))
    goals_sum = summarize_savings_goals(account)
    goals_earmark = min(balance_rp, int(goals_sum["total_allocated_rp"]))
    free_idr = max(0, balance_rp - goals_earmark)

    fx_val = compute_fx_valuation(account, tier_config=tier_config)
    inv_val = compute_investment_valuation(account)
    fx_idr = int(fx_val["total_fx_idr"])
    inv_idr = int(inv_val["total_market_value_rp"])
    total_wealth = balance_rp + fx_idr + inv_idr

    def _p(part: int) -> float:
        return round((part / total_wealth) * 100.0, 1) if total_wealth > 0 else 0.0

    allocations = [
        {"key": "free_idr", "label": "Kas IDR Bebas", "amount_rp": free_idr, "pct": _p(free_idr), "color": "inflow"},
        {"key": "goals", "label": "Alokasi Savings Goals (Earmark)", "amount_rp": goals_earmark, "pct": _p(goals_earmark), "color": "cashback"},
        {"key": "fx", "label": "Dompet Multi-Mata Uang (eq. IDR)", "amount_rp": fx_idr, "pct": _p(fx_idr), "color": "transfer"},
        {"key": "invest", "label": "Portofolio Investasi (Nilai Pasar)", "amount_rp": inv_idr, "pct": _p(inv_idr), "color": "purchase"},
    ]

    # Gabungkan daily_balance_snapshots & wealth_snapshots untuk histori pertumbuhan
    merged_snaps: Dict[str, int] = {}
    for k, v in account.get("daily_balance_snapshots", {}).items():
        try:
            merged_snaps[str(k)[:10]] = int(v)
        except (TypeError, ValueError):
            continue
    for k, v in account.get("wealth_snapshots", {}).items():
        try:
            merged_snaps[str(k)[:10]] = int(v)
        except (TypeError, ValueError):
            continue

    sorted_keys = sorted(merged_snaps.keys())[-14:]
    growth_series = [{"date": k, "wealth_rp": merged_snaps[k]} for k in sorted_keys]
    if len(growth_series) >= 2:
        g_delta = growth_series[-1]["wealth_rp"] - growth_series[0]["wealth_rp"]
        g_base = growth_series[0]["wealth_rp"]
        g_pct = round((g_delta / g_base) * 100.0, 2) if g_base > 0 else 0.0
    else:
        g_delta = 0
        g_pct = 0.0

    return {
        "allowed": True,
        "tier_label": tier_eval["tier_label"],
        "total_wealth_rp": total_wealth,
        "balance_rp": balance_rp,
        "free_idr_rp": free_idr,
        "goals_earmark_rp": goals_earmark,
        "fx_value_idr": fx_idr,
        "invest_value_idr": inv_idr,
        "invest_daily_pl_rp": int(inv_val["total_daily_pl_rp"]),
        "invest_total_pl_rp": int(inv_val["total_pl_rp"]),
        "allocations": allocations,
        "growth_series": growth_series,
        "growth_delta_rp": g_delta,
        "growth_pct": g_pct,
    }


def get_wealth_dashboard_report(session_token: str) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_WEALTH, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        rep = _build_wealth_report_unlocked(acc, eval_res, tier_config=ledger.get("tier_config"))
        bank_service._save_ledger_unlocked(ledger)
        return True, "", rep


# ═══════════════════════════════════════════════════════════════
# 2. MULTI-CURRENCY WALLET VIRTUAL (USD, SGD, EUR, JPY)
# ═══════════════════════════════════════════════════════════════

def get_fx_wallet_report(session_token: str) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_FX, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        val = compute_fx_valuation(acc, tier_config=ledger.get("tier_config"))
        val["allowed"] = True
        val["balance_idr"] = int(acc.get("balance_rp", 0))
        val["tier_label"] = eval_res["tier_label"]
        return True, "", val


def convert_currency(
    session_token: str,
    currency_code: str,
    direction: str,
    amount_raw,
    idempotency_key: Optional[str] = None,
) -> Tuple[bool, str, dict]:
    code = str(currency_code or "").strip().upper()
    if code not in FX_REFERENCE_RATES:
        return False, f"Mata uang `{code}` tidak didukung (pilih USD, SGD, EUR, atau JPY).", {}
    dir_key = str(direction or "idr_to_fx").strip().lower()
    if dir_key not in ("idr_to_fx", "fx_to_idr"):
        return False, "Arah konversi tidak valid.", {}
    clean_idem = f"fx:{str(idempotency_key or '').strip()[:80]}" if str(idempotency_key or "").strip() else ""

    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        tcfg = ledger.get("tier_config")
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_FX, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        meta = get_fx_reference_rates(tcfg)[code]
        rate_idr = float(meta["rate_idr"])
        decimals = int(meta["decimals"])

        if clean_idem and clean_idem in acc.get("priority_idempotency", {}):
            cached = acc["priority_idempotency"][clean_idem]
            val = compute_fx_valuation(acc, tier_config=tcfg)
            val["allowed"] = True
            val["balance_idr"] = int(acc.get("balance_rp", 0))
            return True, str(cached.get("message", "Konversi sudah diproses sebelumnya.")), val

        tx_id = f"FX-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}"
        now_iso = datetime.now().isoformat(timespec="seconds")
        cur_idr = int(acc.get("balance_rp", 0))
        cur_fx = float(acc["fx_wallets"].get(code, 0.0) or 0.0)

        if dir_key == "idr_to_fx":
            try:
                amt_idr = parse_whole_number(amount_raw)
            except ValueError:
                return False, "Nominal IDR harus berupa angka bulat.", {}
            if amt_idr < MIN_CONVERT_IDR:
                return False, f"Minimal konversi adalah {_fmt_rp(MIN_CONVERT_IDR)}.", {}
            if cur_idr < amt_idr:
                return False, f"Saldo IDR tidak cukup ({_fmt_rp(cur_idr)} / butuh {_fmt_rp(amt_idr)}).", {}
            fx_gain = round(amt_idr / rate_idr, decimals)
            if fx_gain <= 0:
                return False, "Nominal konversi terlalu kecil untuk menghasilkan unit mata uang asing.", {}

            acc["balance_rp"] = cur_idr - amt_idr
            acc["fx_wallets"][code] = round(cur_fx + fx_gain, decimals)
            bank_service._append_mutation(
                acc, "FX_CONVERT_OUT",
                f"Tukar {_fmt_rp(amt_idr)} → {_fmt_fx(code, fx_gain)} (kurs {_fmt_rp(int(rate_idr))}/{code}) • {tx_id}",
                -amt_idr,
            )
            fx_entry = {
                "id": tx_id, "time": now_iso, "direction": "IDR → " + code,
                "currency": code, "rate_idr": int(rate_idr),
                "idr_amount": amt_idr, "fx_amount": fx_gain,
                "fx_formatted": f"+{_fmt_fx(code, fx_gain)}",
            }
            msg = f"Konversi berhasil: **{_fmt_rp(amt_idr)} → {_fmt_fx(code, fx_gain)}** (kurs referensi {_fmt_rp(int(rate_idr))}/{code})."
        else:
            try:
                fx_amt = round(parse_finite_number(amount_raw), decimals)
            except ValueError:
                return False, f"Nominal {code} tidak valid.", {}
            if fx_amt <= 0:
                return False, f"Nominal {code} harus lebih dari 0.", {}
            if cur_fx + 1e-9 < fx_amt:
                return False, f"Saldo {code} tidak cukup ({_fmt_fx(code, cur_fx)} / butuh {_fmt_fx(code, fx_amt)}).", {}
            idr_gain = int(round(fx_amt * rate_idr))
            if idr_gain <= 0:
                return False, "Hasil konversi IDR terlalu kecil.", {}

            acc["fx_wallets"][code] = round(max(0.0, cur_fx - fx_amt), decimals)
            acc["balance_rp"] = cur_idr + idr_gain
            bank_service._append_mutation(
                acc, "FX_CONVERT_IN",
                f"Tukar {_fmt_fx(code, fx_amt)} → {_fmt_rp(idr_gain)} (kurs {_fmt_rp(int(rate_idr))}/{code}) • {tx_id}",
                idr_gain,
            )
            fx_entry = {
                "id": tx_id, "time": now_iso, "direction": code + " → IDR",
                "currency": code, "rate_idr": int(rate_idr),
                "idr_amount": idr_gain, "fx_amount": fx_amt,
                "fx_formatted": f"-{_fmt_fx(code, fx_amt)}",
            }
            msg = f"Konversi berhasil: **{_fmt_fx(code, fx_amt)} → {_fmt_rp(idr_gain)}** (kurs referensi {_fmt_rp(int(rate_idr))}/{code})."

        acc["fx_transactions"].insert(0, fx_entry)
        acc["fx_transactions"] = acc["fx_transactions"][:MAX_FX_TX]
        record_wealth_snapshot(acc, tier_config=tcfg)
        aum = compute_account_total_wealth_rp(acc, tier_config=tcfg)
        evaluate_customer_tier(acc, effective_balance_rp=aum, tier_config=tcfg)
        _store_idem(acc, clean_idem, {"tx_id": tx_id, "message": msg})
        bank_service._save_ledger_unlocked(ledger)

        val = compute_fx_valuation(acc, tier_config=tcfg)
        val["allowed"] = True
        val["balance_idr"] = int(acc.get("balance_rp", 0))
        val["tier_label"] = eval_res["tier_label"]
        return True, msg, val


# ═══════════════════════════════════════════════════════════════
# 3. INVESTMENT SIMULATOR (NAV DETERMINISTIK + SIMULATE NEXT DAY)
# ═══════════════════════════════════════════════════════════════

def get_investment_portfolio_report(session_token: str) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_INVEST, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        val = compute_investment_valuation(acc)
        val["allowed"] = True
        val["balance_idr"] = int(acc.get("balance_rp", 0))
        val["tier_label"] = eval_res["tier_label"]
        return True, "", val


def trade_investment(
    session_token: str,
    instrument_code: str,
    action: str,
    amount_or_units,
    sell_all: bool = False,
    idempotency_key: Optional[str] = None,
) -> Tuple[bool, str, dict]:
    code = str(instrument_code or "").strip().upper()
    if code not in INVESTMENT_INSTRUMENTS:
        return False, f"Instrumen `{code}` tidak tersedia.", {}
    act = str(action or "buy").strip().lower()
    if act not in ("buy", "sell"):
        return False, "Aksi order harus `buy` atau `sell`.", {}
    clean_idem = f"inv:{str(idempotency_key or '').strip()[:80]}" if str(idempotency_key or "").strip() else ""

    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_INVEST, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        if clean_idem and clean_idem in acc.get("priority_idempotency", {}):
            cached = acc["priority_idempotency"][clean_idem]
            val = compute_investment_valuation(acc)
            val["allowed"] = True
            val["balance_idr"] = int(acc.get("balance_rp", 0))
            return True, str(cached.get("message", "Order investasi sudah diproses sebelumnya.")), val

        inv = acc["investment_portfolio"]
        offset = int(inv.get("market_day_offset", 0) or 0)
        quote = get_instrument_quote(code, market_day_offset=offset)
        nav_rp = float(quote["nav_rp"])
        holdings = inv["holdings"]
        cur_h = holdings.get(code) if isinstance(holdings.get(code), dict) else {"units": 0.0, "total_cost_rp": 0}
        cur_units = float(cur_h.get("units", 0.0) or 0.0)
        cur_cost = float(cur_h.get("total_cost_rp", 0) or 0)
        cur_idr = int(acc.get("balance_rp", 0))
        tx_id = f"INV-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}"
        now_iso = datetime.now().isoformat(timespec="seconds")

        if act == "buy":
            try:
                amt_idr = parse_whole_number(amount_or_units)
            except ValueError:
                return False, "Nominal pembelian harus berupa angka bulat.", {}
            if amt_idr < MIN_INVEST_BUY_IDR:
                return False, f"Minimal pembelian investasi adalah {_fmt_rp(MIN_INVEST_BUY_IDR)}.", {}
            if cur_idr < amt_idr:
                return False, f"Saldo IDR tidak cukup ({_fmt_rp(cur_idr)} / butuh {_fmt_rp(amt_idr)}).", {}

            buy_units = round(amt_idr / nav_rp, 6)
            acc["balance_rp"] = cur_idr - amt_idr
            holdings[code] = {
                "units": round(cur_units + buy_units, 6),
                "total_cost_rp": int(round(cur_cost + amt_idr)),
            }
            bank_service._append_mutation(
                acc, "INVEST_BUY",
                f"Beli {buy_units:.4f} unit {code} @ {_fmt_rp(int(round(nav_rp)))} • {tx_id}",
                -amt_idr,
            )
            inv_tx = {
                "id": tx_id, "time": now_iso, "action": "BUY", "code": code,
                "units": buy_units, "nav_rp": nav_rp, "amount_rp": amt_idr, "realized_pl_rp": 0,
            }
            msg = f"Pembelian berhasil: **{buy_units:.4f} unit {code}** senilai **{_fmt_rp(amt_idr)}** (@ NAV {_fmt_rp(int(round(nav_rp)))})."
        else:
            if cur_units <= 1e-6:
                return False, f"Anda belum memiliki unit **{code}** untuk dijual.", {}
            if sell_all:
                sell_units = cur_units
            else:
                try:
                    sell_units = round(parse_finite_number(amount_or_units), 6)
                except ValueError:
                    return False, "Jumlah unit jual tidak valid.", {}
                if sell_units <= 0:
                    return False, "Jumlah unit jual harus lebih dari 0.", {}
                if sell_units > cur_units + 1e-6:
                    return False, f"Unit {code} tidak cukup (tersedia {cur_units:.4f} / minta {sell_units:.4f}).", {}
                sell_units = min(sell_units, cur_units)

            avg_cost = cur_cost / cur_units if cur_units > 0 else nav_rp
            cost_sold = int(round(sell_units * avg_cost))
            proceeds_idr = int(round(sell_units * nav_rp))
            realized = proceeds_idr - cost_sold
            rem_units = round(max(0.0, cur_units - sell_units), 6)
            if rem_units < 1e-5:
                holdings[code] = {"units": 0.0, "total_cost_rp": 0}
            else:
                holdings[code] = {"units": rem_units, "total_cost_rp": max(0, int(round(cur_cost - cost_sold)))}

            inv["realized_pl_rp"] = int(inv.get("realized_pl_rp", 0)) + realized
            acc["balance_rp"] = cur_idr + proceeds_idr
            bank_service._append_mutation(
                acc, "INVEST_SELL",
                f"Jual {sell_units:.4f} unit {code} @ {_fmt_rp(int(round(nav_rp)))} (P/L {('+' if realized > 0 else '')}{_fmt_rp(realized)}) • {tx_id}",
                proceeds_idr,
            )
            inv_tx = {
                "id": tx_id, "time": now_iso, "action": "SELL", "code": code,
                "units": sell_units, "nav_rp": nav_rp, "amount_rp": proceeds_idr, "realized_pl_rp": realized,
            }
            pl_str = f"+{_fmt_rp(realized)}" if realized > 0 else _fmt_rp(realized)
            msg = f"Penjualan berhasil: **{sell_units:.4f} unit {code}** → **{_fmt_rp(proceeds_idr)}** (Realized P/L: **{pl_str}**)."

        tcfg = ledger.get("tier_config")
        inv["transactions"].insert(0, inv_tx)
        inv["transactions"] = inv["transactions"][:MAX_INVEST_TX]
        record_wealth_snapshot(acc, tier_config=tcfg)
        aum = compute_account_total_wealth_rp(acc, tier_config=tcfg)
        evaluate_customer_tier(acc, effective_balance_rp=aum, tier_config=tcfg)
        _store_idem(acc, clean_idem, {"tx_id": tx_id, "message": msg})
        bank_service._save_ledger_unlocked(ledger)

        val = compute_investment_valuation(acc)
        val["allowed"] = True
        val["balance_idr"] = int(acc.get("balance_rp", 0))
        val["tier_label"] = eval_res["tier_label"]
        return True, msg, val


def advance_market_simulation_day(
    session_token: str,
    step_days: int = 1,
    reset: bool = False,
) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_INVEST, ledger
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        inv = acc["investment_portfolio"]
        if reset:
            inv["market_day_offset"] = 0
            msg = "Hari pasar simulasi dikembalikan ke tanggal hari ini (real-time referensi)."
        else:
            try:
                step = max(1, min(30, parse_whole_number(step_days)))
            except ValueError:
                return False, "Jumlah hari simulasi harus berupa angka bulat.", {}
            inv["market_day_offset"] = min(365, int(inv.get("market_day_offset", 0) or 0) + step)
            msg = f"Simulasi maju **+{step} hari pasar** (Hari ke-+{inv['market_day_offset']}). NAV & P/L harian diperbarui!"

        tcfg = ledger.get("tier_config")
        record_wealth_snapshot(acc, tier_config=tcfg)
        aum = compute_account_total_wealth_rp(acc, tier_config=tcfg)
        evaluate_customer_tier(acc, effective_balance_rp=aum, tier_config=tcfg)
        bank_service._save_ledger_unlocked(ledger)

        val = compute_investment_valuation(acc)
        val["allowed"] = True
        val["balance_idr"] = int(acc.get("balance_rp", 0))
        val["tier_label"] = eval_res["tier_label"]
        return True, msg, val


# ═══════════════════════════════════════════════════════════════
# 4. PERSONAL BANKING ADVISOR (RULE-BASED OTOMATIS)
# ═══════════════════════════════════════════════════════════════

def get_personal_advisor_report(session_token: str) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        ledger = bank_service._load_ledger_unlocked()
        tcfg = sanitize_tier_config(ledger.get("tier_config"))
        prio_min_rp = int(tcfg["priority_min_balance_rp"])
        prio_quota = int(tcfg["monthly_free_transfers"]["priority"])
        prio_cb_pct = float(tcfg["cashback_rate_pct"]["priority"])
        ok, err, user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_ADVISOR, ledger
        )
        if not ok or user is None or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        tier_sum = build_tier_public_summary(acc, tier_config=tcfg)
        wealth = _build_wealth_report_unlocked(acc, eval_res, tier_config=tcfg)
        goals_sum = summarize_savings_goals(acc)
        inv_val = compute_investment_valuation(acc)
        total_w = max(1, int(wealth["total_wealth_rp"]))

        # Arus kas 30 hari terakhir
        cutoff_iso = (date.today() - timedelta(days=30)).isoformat()
        inflow_30 = 0
        outflow_30 = 0
        cb_30 = 0
        for m in acc.get("mutations", []):
            if str(m.get("time", ""))[:10] < cutoff_iso:
                continue
            amt = int(m.get("amount_rp", 0))
            if amt > 0:
                inflow_30 += amt
                if str(m.get("type", "")).upper() == "CASHBACK":
                    cb_30 += amt
            elif amt < 0:
                outflow_30 += abs(amt)
        savings_rate = round(((inflow_30 - outflow_30) / inflow_30) * 100.0, 1) if inflow_30 > 0 else 0.0

        score = 60
        recs: List[dict] = []

        # Rule 1: Kesehatan Arus Kas
        if inflow_30 > 0 and savings_rate >= 25:
            score += 12
            recs.append({
                "priority": "OPTIMAL", "category": "Arus Kas",
                "title": f"Rasio tabungan 30 hari sangat sehat ({savings_rate:g}%)",
                "detail": f"Pemasukan {_fmt_rp(inflow_30)} vs pengeluaran {_fmt_rp(outflow_30)}.",
                "action_hint": "Pertimbangkan memindahkan kelebihan kas ke instrumen RDPU/SBN agar produktif.",
            })
        elif inflow_30 > 0 and outflow_30 > inflow_30:
            score -= 15
            recs.append({
                "priority": "PENTING", "category": "Arus Kas",
                "title": "Pengeluaran 30 hari melebihi pemasukan",
                "detail": f"Defisit arus kas sebesar {_fmt_rp(outflow_30 - inflow_30)} dalam 30 hari terakhir.",
                "action_hint": "Tinjau kategori terbesar di Tab Analitik Keuangan untuk menjaga buffer AUM Priority.",
            })
        else:
            score += 4
            recs.append({
                "priority": "SARAN", "category": "Arus Kas",
                "title": "Jaga konsistensi arus kas bulanan",
                "detail": f"Rasio tabungan 30 hari saat ini {savings_rate:g}%.",
                "action_hint": "Sisihkan minimal 20% pemasukan ke Target Tabungan atau portofolio simulasi.",
            })

        # Rule 2: Status Tier & Buffer AUM > batas Priority dinamis
        aum_buffer = int(wealth["total_wealth_rp"]) - prio_min_rp
        if tier_sum.get("downgrade_pending_tier"):
            score -= 18
            recs.append({
                "priority": "PENTING", "category": "Status Tier",
                "title": f"Masa tenggang downgrade aktif ({tier_sum['grace_days_remaining']} hari tersisa)",
                "detail": f"Total AUM rata-rata 30 hari berada di bawah ambang Tier Priority (> {_fmt_rp(prio_min_rp)}).",
                "action_hint": f"Tambahkan dana atau pertahankan nilai aset FX/Investasi di atas {_fmt_rp(prio_min_rp)}.",
            })
        elif aum_buffer < 10_000_000:
            score -= 4
            recs.append({
                "priority": "SARAN", "category": "Status Tier",
                "title": f"Buffer AUM Priority cukup tipis ({_fmt_rp(max(0, aum_buffer))})",
                "detail": f"Total AUM Anda {_fmt_rp(wealth['total_wealth_rp'])} dekat dengan batas {_fmt_rp(prio_min_rp)}.",
                "action_hint": "Siapkan cadangan minimal Rp 10.000.000 di atas batas agar aman dari fluktuasi NAV.",
            })
        else:
            score += 10
            recs.append({
                "priority": "OPTIMAL", "category": "Status Tier",
                "title": f"Status Priority sangat aman (buffer {_fmt_rp(aum_buffer)})",
                "detail": f"Total aset jauh melampaui syarat > {_fmt_rp(prio_min_rp)}.",
                "action_hint": f"Manfaatkan seluruh benefit kartu Infinite, {prio_quota} transfer gratis/bln, & cashback {prio_cb_pct:g}%.",
            })

        # Rule 3: Savings Goals
        if goals_sum["over_allocated_rp"] > 0:
            score -= 12
            recs.append({
                "priority": "PENTING", "category": "Savings Goals",
                "title": "Total alokasi Savings Goals melebihi saldo IDR",
                "detail": f"Terdapat selisih over-allocation sebesar {_fmt_rp(goals_sum['over_allocated_rp'])}.",
                "action_hint": "Buka Tab Target Tabungan dan tarik sebagian earmark agar kembali seimbang.",
            })
        elif goals_sum["goal_count"] == 0:
            recs.append({
                "priority": "SARAN", "category": "Savings Goals",
                "title": "Belum ada target tabungan aktif",
                "detail": "Alokasi earmark membantu memisahkan dana darurat dari kas belanja.",
                "action_hint": "Buat minimal 1 target Dana Darurat di Tab Target Tabungan.",
            })
        else:
            urgent = [g for g in goals_sum["goals"] if not g["completed"] and g["days_left"] is not None and g["days_left"] <= 30]
            if urgent:
                recs.append({
                    "priority": "SARAN", "category": "Savings Goals",
                    "title": f"{len(urgent)} target tabungan mendekati tenggat (≤ 30 hari)",
                    "detail": f"Contoh: {urgent[0]['name']} sisa {_fmt_rp(urgent[0]['remaining_rp'])}.",
                    "action_hint": "Pertimbangkan menambah alokasi earmark dari kas IDR bebas Anda.",
                })
            else:
                score += 8
                recs.append({
                    "priority": "OPTIMAL", "category": "Savings Goals",
                    "title": f"{goals_sum['goal_count']} target tabungan berjalan baik",
                    "detail": f"Total earmark {_fmt_rp(goals_sum['total_allocated_rp'])} terpantau rapi.",
                    "action_hint": "Pertahankan disiplin alokasi rutin setiap bulan.",
                })

        # Rule 4: Diversifikasi Aset (IDR vs FX vs Investasi)
        fx_pct = round((wealth["fx_value_idr"] / total_w) * 100.0, 1)
        inv_pct = round((wealth["invest_value_idr"] / total_w) * 100.0, 1)
        high_risk_val = sum(i["market_value_rp"] for i in inv_val["instruments"] if i["risk"] == "Tinggi")
        hr_pct = round((high_risk_val / total_w) * 100.0, 1)
        if inv_pct == 0 and fx_pct == 0:
            recs.append({
                "priority": "SARAN", "category": "Diversifikasi",
                "title": "100% aset masih berada di kas IDR",
                "detail": "Belum ada eksposur valuta asing maupun instrumen investasi simulasi.",
                "action_hint": "Pertimbangkan diversifikasi 10–25% ke USD/SGD dan RDPU/SBN.",
            })
        elif hr_pct > 50:
            score -= 6
            recs.append({
                "priority": "PENTING", "category": "Risiko Portofolio",
                "title": f"Eksposur risiko tinggi dominan ({hr_pct:g}% total AUM)",
                "detail": "Porsi saham simulasi yang besar meningkatkan volatilitas aset harian.",
                "action_hint": "Seimbangkan sebagian ke instrumen RDPU/SBN atau Emas Digital.",
            })
        else:
            score += 10
            recs.append({
                "priority": "OPTIMAL", "category": "Diversifikasi",
                "title": f"Komposisi aset terdiversifikasi (FX {fx_pct:g}% • Investasi {inv_pct:g}%)",
                "detail": "Risiko portofolio berada pada kisaran seimbang untuk profil Priority.",
                "action_hint": "Evaluasi ulang alokasi setiap kali NAV harian berubah signifikan.",
            })

        # Rule 5: Optimalisasi Cashback Priority
        if cb_30 == 0 and prio_cb_pct > 0:
            recs.append({
                "priority": "SARAN", "category": "Optimalisasi Benefit",
                "title": f"Cashback Priority {prio_cb_pct:g}% belum dimanfaatkan bulan ini",
                "detail": f"Pembayaran/langganan dengan kartu Infinite berhak cashback {prio_cb_pct:g}% sebelum pajak.",
                "action_hint": "Gunakan kartu debit Infinite untuk transaksi langganan di /app/.",
            })

        score = max(0, min(100, int(score)))
        grade = "Prima" if score >= 80 else ("Baik" if score >= 60 else "Perlu Perhatian")
        return True, "", {
            "allowed": True,
            "tier_label": eval_res["tier_label"],
            "health_score": score,
            "health_grade": grade,
            "savings_rate_30d_pct": savings_rate,
            "aum_rp": wealth["total_wealth_rp"],
            "aum_buffer_rp": aum_buffer,
            "recommendations": recs,
        }


# ═══════════════════════════════════════════════════════════════
# 5. ADVANCED FINANCIAL REPORTS (CUSTOM DATE RANGE + EXPORT)
# ═══════════════════════════════════════════════════════════════

def get_advanced_financial_report(
    session_token: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Tuple[bool, str, dict]:
    today = date.today()
    default_start = today.replace(day=1).isoformat()
    default_end = today.isoformat()
    s_str = str(start_date or "").strip() or default_start
    e_str = str(end_date or "").strip() or default_end

    try:
        s_dt = date.fromisoformat(s_str)
        e_dt = date.fromisoformat(e_str)
    except ValueError:
        return False, "Format tanggal harus YYYY-MM-DD (contoh: 2026-12-01).", {}
    if s_dt > e_dt:
        return False, "Tanggal mulai tidak boleh lebih besar dari tanggal akhir.", {}

    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, user, acc, eval_res = _require_priority_feature_unlocked(
            session_token, FEATURE_ADV_REPORTS, ledger
        )
        if not ok or user is None or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        payment_tax_map = _build_payment_tax_map(ledger.get("payments", []), user["username"])
        base_fee_rp = max(0, int(ledger["settings"].get("transfer_fee_rp", 0)))

        filtered_muts = []
        inflow = 0
        outflow = 0
        trf_tax = 0
        pay_tax = 0
        admin_fee = 0
        cb_gross = 0
        cb_rev = 0
        for m in acc.get("mutations", []):
            d_str = str(m.get("time", ""))[:10]
            if not (s_str <= d_str <= e_str):
                continue
            filtered_muts.append(m)
            amt = int(m.get("amount_rp", 0))
            tt = str(m.get("type", "")).upper()
            if amt > 0:
                inflow += amt
                if tt == "CASHBACK":
                    cb_gross += amt
            elif amt < 0:
                val = abs(amt)
                outflow += val
                if tt == "PAJAK_TRANSFER":
                    trf_tax += val
                elif tt == "BIAYA_TRANSFER":
                    admin_fee += val
                elif tt == "PAYMENT":
                    pay_tax += _extract_payment_tax_from_mutation(m, payment_tax_map)
                elif tt == "CASHBACK_REVERSAL":
                    cb_rev += val

        # Hitung efisiensi kuota transfer gratis dalam rentang tanggal
        free_trf_cnt = 0
        for entry in acc.get("benefit_usage", {}).get("applied_benefits", {}).values():
            if not isinstance(entry, dict) or entry.get("kind") != "transfer_fee":
                continue
            if not entry.get("fee_waived"):
                continue
            rec_d = str(entry.get("recorded_at", ""))[:10]
            if s_str <= rec_d <= e_str:
                free_trf_cnt += 1

        fee_saved_rp = free_trf_cnt * base_fee_rp
        cb_net = cb_gross - cb_rev
        total_tax = trf_tax + pay_tax
        total_charges = total_tax + admin_fee
        total_benefit = cb_net + fee_saved_rp
        net_efficiency = total_benefit - total_charges

        tcfg = sanitize_tier_config(ledger.get("tier_config"))
        fx_val = compute_fx_valuation(acc, tier_config=tcfg)
        inv_val = compute_investment_valuation(acc)
        wealth = _build_wealth_report_unlocked(acc, eval_res, tier_config=tcfg)

        report = {
            "allowed": True,
            "username": user["username"],
            "display_name": user.get("display_name") or user["username"],
            "account_number": user.get("account_number", "-"),
            "tier_label": eval_res["tier_label"],
            "cashback_rate_pct": float(tcfg["cashback_rate_pct"]["priority"]),
            "start_date": s_str,
            "end_date": e_str,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "tx_count": len(filtered_muts),
            "total_inflow_rp": inflow,
            "total_outflow_rp": outflow,
            "net_cashflow_rp": inflow - outflow,
            "transfer_tax_rp": trf_tax,
            "payment_tax_rp": pay_tax,
            "total_tax_rp": total_tax,
            "total_admin_fee_rp": admin_fee,
            "total_charges_rp": total_charges,
            "cashback_net_rp": cb_net,
            "free_transfers_used_period": free_trf_cnt,
            "estimated_fee_saved_rp": fee_saved_rp,
            "total_tier_benefit_rp": total_benefit,
            "net_benefit_vs_charges_rp": net_efficiency,
            "total_wealth_rp": wealth["total_wealth_rp"],
            "fx_total_idr": fx_val["total_fx_idr"],
            "invest_market_value_rp": inv_val["total_market_value_rp"],
            "invest_cost_basis_rp": inv_val["total_cost_rp"],
            "invest_unrealized_pl_rp": inv_val["total_unrealized_pl_rp"],
            "invest_realized_pl_rp": inv_val["realized_pl_rp"],
            "invest_daily_pl_rp": inv_val["total_daily_pl_rp"],
            "fx_wallets": fx_val["wallets"],
            "investments": inv_val["instruments"],
            "transactions": list(reversed(filtered_muts)),
        }
        return True, "", report


def export_advanced_report_html(report: dict) -> str:
    os.makedirs(STATEMENT_EXPORT_DIR, exist_ok=True)
    safe_user = re.sub(r"[^a-zA-Z0-9_-]+", "", str(report.get("username", "priority"))) or "priority"
    fname = f"celeste_advanced_{safe_user}_{report['start_date']}_{report['end_date']}.html"
    path = os.path.join(STATEMENT_EXPORT_DIR, fname)

    def _tx_row_html(t: dict) -> str:
        amt = int(t.get("amount_rp", 0) or 0)
        amt_cls = "pos" if amt > 0 else ("neg" if amt < 0 else "")
        t_type = str(t.get("type", ""))
        return (
            f"<tr><td>{html.escape(str(t.get('time', '')))}</td>"
            f"<td><span class='tag'>{html.escape(t_type)}</span></td>"
            f"<td>{html.escape(str(t.get('description', '')))}</td>"
            f"<td class='num {amt_cls}'>{html.escape(_fmt_rp(amt))}</td>"
            f"<td class='num'>{html.escape(_fmt_rp(t.get('balance_after_rp', 0)))}</td></tr>"
        )

    tx_rows = "".join(_tx_row_html(t) for t in report.get("transactions", [])) or (
        "<tr><td colspan='5' style='text-align:center;color:#64748b;padding:20px;'>Tidak ada transaksi pada rentang tanggal ini.</td></tr>"
    )

    unr_pl = int(report.get("invest_unrealized_pl_rp", 0) or 0)
    real_pl = int(report.get("invest_realized_pl_rp", 0) or 0)
    unr_cls = "pos" if unr_pl > 0 else ("neg" if unr_pl < 0 else "")
    real_cls = "pos" if real_pl > 0 else ("neg" if real_pl < 0 else "")

    doc = f"""<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8"/>
<title>Advanced Financial Report — {html.escape(report['username'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #0f172a; margin: 24px; background: #f8fafc; }}
  .sheet {{ max-width: 980px; margin: 0 auto; background: #fff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 26px 30px; }}
  .head {{ display: flex; justify-content: space-between; border-bottom: 2px solid #b45309; padding-bottom: 12px; margin-bottom: 16px; }}
  .brand {{ font-size: 20px; font-weight: 800; color: #92400e; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 9px; margin-bottom: 16px; }}
  .kpi {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 9px 11px; background: #f8fafc; }}
  .lbl {{ font-size: 10px; font-weight: 700; color: #64748b; text-transform: uppercase; }}
  .val {{ font-size: 14px; font-weight: 800; margin-top: 3px; }}
  .pos {{ color: #047857; font-weight: 700; }}
  .neg {{ color: #b91c1c; font-weight: 700; }}
  .tag {{ display: inline-block; font-size: 10px; font-weight: 700; padding: 2px 7px; border-radius: 999px; background: #fef3c7; color: #92400e; border: 1px solid #fde68a; white-space: nowrap; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11.5px; margin-top: 10px; }}
  th {{ background: #f1f5f9; text-align: left; padding: 7px 8px; border-bottom: 1px solid #cbd5e1; }}
  td {{ padding: 6px 8px; border-bottom: 1px solid #e2e8f0; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .print-btn {{ background: #b45309; color: #fff; border: none; padding: 8px 14px; border-radius: 7px; font-weight: 700; cursor: pointer; margin-bottom: 12px; }}
  @media print {{ body {{ margin: 0; background: #fff; }} .sheet {{ border: none; padding: 0; }} .print-btn {{ display: none; }} }}
</style></head><body><div class="sheet">
<button class="print-btn" onclick="window.print()">Cetak / Simpan PDF</button>
<div class="head"><div><div class="brand">CELESTE BANK &bull; PRIORITY REPORT</div>
<div style="font-size:12px;color:#475569;">Advanced Financial &amp; Cross-Asset Report</div></div>
<div style="text-align:right;font-size:12px;"><strong>{html.escape(report['display_name'])}</strong> ({html.escape(report['account_number'])})<br/>
Periode: <strong>{html.escape(report['start_date'])} s/d {html.escape(report['end_date'])}</strong></div></div>
<div class="grid">
  <div class="kpi"><div class="lbl">Total AUM</div><div class="val">{html.escape(_fmt_rp(report['total_wealth_rp']))}</div></div>
  <div class="kpi"><div class="lbl">Masuk / Keluar</div><div class="val">{html.escape(_fmt_rp(report['total_inflow_rp']))} / {html.escape(_fmt_rp(report['total_outflow_rp']))}</div></div>
  <div class="kpi"><div class="lbl">Efisiensi Benefit</div><div class="val pos">{html.escape(_fmt_rp(report['total_tier_benefit_rp']))}</div></div>
  <div class="kpi"><div class="lbl">Pajak + Biaya Admin</div><div class="val neg">{html.escape(_fmt_rp(report['total_charges_rp']))}</div></div>
  <div class="kpi"><div class="lbl">Dompet FX (eq. IDR)</div><div class="val">{html.escape(_fmt_rp(report['fx_total_idr']))}</div></div>
  <div class="kpi"><div class="lbl">Investasi (Market)</div><div class="val">{html.escape(_fmt_rp(report['invest_market_value_rp']))}</div></div>
  <div class="kpi"><div class="lbl">Unrealized P/L</div><div class="val {unr_cls}">{html.escape(_fmt_rp(unr_pl))}</div></div>
  <div class="kpi"><div class="lbl">Realized P/L</div><div class="val {real_cls}">{html.escape(_fmt_rp(real_pl))}</div></div>
</div>
<table><thead><tr><th>Waktu</th><th>Tipe</th><th>Keterangan</th><th class="num">Nominal</th><th class="num">Saldo Akhir</th></tr></thead>
<tbody>{tx_rows}</tbody></table>
<div style="font-size:11px;color:#64748b;margin-top:14px;">Dicetak: {html.escape(report['generated_at'])} &bull; Cashback: {html.escape(_fmt_rp(report['cashback_net_rp']))} | Hemat Biaya Admin: {html.escape(_fmt_rp(report['estimated_fee_saved_rp']))} | Pajak: {html.escape(_fmt_rp(report['total_tax_rp']))} | Biaya Admin Dibayar: {html.escape(_fmt_rp(report['total_admin_fee_rp']))}</div>
</div></body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path


def export_advanced_report_csv(report: dict) -> str:
    os.makedirs(STATEMENT_EXPORT_DIR, exist_ok=True)
    safe_user = re.sub(r"[^a-zA-Z0-9_-]+", "", str(report.get("username", "priority"))) or "priority"
    fname = f"celeste_advanced_{safe_user}_{report['start_date']}_{report['end_date']}.csv"
    path = os.path.join(STATEMENT_EXPORT_DIR, fname)

    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Celeste Bank Priority - Advanced Financial Report"])
        w.writerow(["Nasabah", f"{report['display_name']} ({report['username']})"])
        w.writerow(["Periode", f"{report['start_date']} s/d {report['end_date']}"])
        w.writerow(["Total AUM (Rp)", report["total_wealth_rp"]])
        w.writerow(["Total Pemasukan (Rp)", report["total_inflow_rp"]])
        w.writerow(["Total Pengeluaran (Rp)", report["total_outflow_rp"]])
        w.writerow(["Arus Kas Bersih (Rp)", report["net_cashflow_rp"]])
        w.writerow(["Cashback Bersih (Rp)", report["cashback_net_rp"]])
        w.writerow(["Hemat Biaya Admin Transfer Gratis (Rp)", report["estimated_fee_saved_rp"]])
        w.writerow(["Total Benefit Tier (Rp)", report["total_tier_benefit_rp"]])
        w.writerow(["Total Pajak (Rp)", report["total_tax_rp"]])
        w.writerow(["Total Biaya Admin Dibayar (Rp)", report["total_admin_fee_rp"]])
        w.writerow(["FX eq. IDR (Rp)", report["fx_total_idr"]])
        w.writerow(["Investasi Nilai Pasar (Rp)", report["invest_market_value_rp"]])
        w.writerow(["Investasi Unrealized P/L (Rp)", report["invest_unrealized_pl_rp"]])
        w.writerow(["Investasi Realized P/L (Rp)", report["invest_realized_pl_rp"]])
        w.writerow([])
        w.writerow(["Waktu", "ID", "Tipe", "Keterangan", "Nominal (Rp)", "Saldo Akhir (Rp)"])
        for t in report.get("transactions", []):
            w.writerow([t.get("time", ""), t.get("id", ""), t.get("type", ""), t.get("description", ""), int(t.get("amount_rp", 0)), int(t.get("balance_after_rp", 0))])
    return path


def generate_advanced_report_files(
    session_token: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Tuple[bool, str, Optional[str], Optional[str], dict]:
    ok, err, rep = get_advanced_financial_report(session_token, start_date=start_date, end_date=end_date)
    if not ok:
        return False, err, None, None, rep
    hp = export_advanced_report_html(rep)
    cp = export_advanced_report_csv(rep)
    return True, f"Laporan lanjutan **{rep['start_date']} s/d {rep['end_date']}** siap diunduh.", hp, cp, rep
