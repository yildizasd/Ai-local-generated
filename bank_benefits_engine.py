"""
bank_benefits_engine.py: Modular Tier Benefits Engine untuk Celeste Bank (/bank).

Catatan arsitektur:
- Mengatur kebijakan benefit per tier (kuota transfer gratis bulanan, cashback pembelian,
  tipe kartu debit, dan feature flags akses fitur lanjutan).
- Seluruh penerapan benefit (kuota transfer gratis, cashback pembelian/langganan,
  dan reversal cashback saat refund) bersifat IDEMPOTENT menggunakan kunci unik di
  `account["benefit_usage"]["applied_benefits"]`.
- Kuota transfer gratis HANYA membebaskan biaya administrasi transfer (BIAYA_TRANSFER);
  pajak transfer (PAJAK_TRANSFER) tetap dihitung dan dicatat terpisah.
- Cashback dihitung dari nominal pokok sebelum pajak (`base_amount_rp`).
"""
import copy
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from bank_tier_engine import TIER_PREMIUM, TIER_PRIORITY, TIER_REGULAR

FEATURE_LABELS: Dict[str, str] = {
    "financial_analytics": "Financial Analytics",
    "savings_goals": "Savings Goals",
    "monthly_statement": "Monthly Statement",
    "wealth_dashboard": "Wealth Dashboard",
    "multi_currency_wallet": "Multi-Currency Wallet",
    "investment_simulator": "Investment Simulator",
    "personal_banking_advisor": "Personal Banking Advisor",
    "advanced_financial_reports": "Advanced Financial Reports",
}

TIER_BENEFITS: Dict[str, dict] = {
    TIER_REGULAR: {
        "card_type": "STANDARD",
        "monthly_free_transfers": 0,
        "cashback_rate": 0.0,
        "features": {k: False for k in FEATURE_LABELS},
    },
    TIER_PREMIUM: {
        "card_type": "PLATINUM",
        "monthly_free_transfers": 20,
        "cashback_rate": 0.01,
        "features": {
            "financial_analytics": True,
            "savings_goals": True,
            "monthly_statement": True,
            "wealth_dashboard": False,
            "multi_currency_wallet": False,
            "investment_simulator": False,
            "personal_banking_advisor": False,
            "advanced_financial_reports": False,
        },
    },
    TIER_PRIORITY: {
        "card_type": "INFINITE",
        "monthly_free_transfers": 100,
        "cashback_rate": 0.02,
        "features": {k: True for k in FEATURE_LABELS},
    },
}

ELIGIBLE_CASHBACK_CATEGORIES = frozenset({"purchase", "subscription", "merchant_payment"})
MAX_APPLIED_BENEFITS = 2500
MAX_QUOTA_MONTHS = 18


def _norm_tier(tier_id: str) -> str:
    tid = str(tier_id or TIER_REGULAR).strip().lower()
    return tid if tid in TIER_BENEFITS else TIER_REGULAR


def _month_key(as_of: Optional[date] = None) -> str:
    dt = as_of or date.today()
    return f"{dt.year:04d}-{dt.month:02d}"


def ensure_benefits_schema(account: dict) -> bool:
    """Inisialisasi skema benefit_usage secara aman pada akun lama/baru."""
    changed = False
    bu = account.get("benefit_usage")
    if not isinstance(bu, dict):
        account["benefit_usage"] = {
            "transfer_quota_by_month": {},
            "cashback_total_rp": 0,
            "applied_benefits": {},
        }
        return True

    if not isinstance(bu.get("transfer_quota_by_month"), dict):
        bu["transfer_quota_by_month"] = {}
        changed = True
    if not isinstance(bu.get("applied_benefits"), dict):
        bu["applied_benefits"] = {}
        changed = True
    if "cashback_total_rp" not in bu:
        bu["cashback_total_rp"] = 0
        changed = True

    return changed


def _prune_applied_benefits(applied: dict) -> None:
    if len(applied) <= MAX_APPLIED_BENEFITS:
        return
    overflow = len(applied) - MAX_APPLIED_BENEFITS
    for old_key in list(applied.keys())[:overflow]:
        applied.pop(old_key, None)


def _prune_quota_months(quota_map: dict) -> None:
    if len(quota_map) <= MAX_QUOTA_MONTHS:
        return
    for old_month in sorted(quota_map.keys())[:-MAX_QUOTA_MONTHS]:
        quota_map.pop(old_month, None)


def _resolve_tier_quota(tier_id: str, tier_config: Optional[dict]) -> int:
    tid = _norm_tier(tier_id)
    if isinstance(tier_config, dict):
        qmap = tier_config.get("monthly_free_transfers")
        if isinstance(qmap, dict) and tid in qmap:
            try:
                return max(0, int(qmap[tid]))
            except (TypeError, ValueError):
                pass
    return int(TIER_BENEFITS[tid]["monthly_free_transfers"])


def _resolve_cashback_rate(tier_id: str, tier_config: Optional[dict]) -> float:
    tid = _norm_tier(tier_id)
    if isinstance(tier_config, dict):
        cmap = tier_config.get("cashback_rate_pct")
        if isinstance(cmap, dict) and tid in cmap:
            try:
                pct = float(cmap[tid])
                if 0.0 <= pct <= 50.0:
                    return pct / 100.0
            except (TypeError, ValueError):
                pass
    return float(TIER_BENEFITS[tid]["cashback_rate"])


def get_tier_benefits(tier_id: str, tier_config: Optional[dict] = None) -> dict:
    tid = _norm_tier(tier_id)
    raw = copy.deepcopy(TIER_BENEFITS[tid])
    raw["monthly_free_transfers"] = _resolve_tier_quota(tid, tier_config)
    raw["cashback_rate"] = _resolve_cashback_rate(tid, tier_config)
    enabled_features: List[str] = [k for k, v in raw["features"].items() if v]
    raw["tier_id"] = tid
    raw["cashback_rate_pct"] = round(float(raw["cashback_rate"]) * 100.0, 2)
    raw["enabled_features"] = enabled_features
    raw["enabled_feature_labels"] = [FEATURE_LABELS[k] for k in enabled_features]
    return raw


def has_feature_access(tier_id: str, feature_key: str) -> bool:
    tid = _norm_tier(tier_id)
    fk = str(feature_key or "").strip().lower()
    return bool(TIER_BENEFITS[tid]["features"].get(fk, False))


def get_monthly_transfer_quota(
    account: dict,
    tier_id: str,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    ensure_benefits_schema(account)
    tid = _norm_tier(tier_id)
    mk = _month_key(as_of)
    limit = _resolve_tier_quota(tid, tier_config)
    rec = account["benefit_usage"]["transfer_quota_by_month"].get(mk)
    used = int(rec.get("free_used", 0)) if isinstance(rec, dict) else 0
    paid_used = int(rec.get("paid_used", 0)) if isinstance(rec, dict) else 0
    return {
        "month_key": mk,
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "paid_used": paid_used,
    }


def quote_transfer_charges(
    account: dict,
    tier_id: str,
    amount_rp: int,
    base_fee_rp: int,
    transfer_tax_pct: float,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    """
    Hitung pokok, biaya administrasi transfer (dapat dibebaskan kuota tier),
    dan pajak transfer (terpisah & tidak pernah dibebaskan kuota tier).
    """
    amount = max(0, int(amount_rp))
    base_fee = max(0, int(base_fee_rp))
    tax_pct = max(0.0, float(transfer_tax_pct))
    quota = get_monthly_transfer_quota(account, tier_id, as_of=as_of, tier_config=tier_config)

    fee_waived = bool(quota["limit"] > 0 and quota["used"] < quota["limit"] and base_fee > 0)
    effective_fee_rp = 0 if fee_waived else base_fee
    tax_rp = max(0, int(round(amount * tax_pct / 100.0))) if tax_pct > 0 else 0
    total_debit_rp = amount + effective_fee_rp + tax_rp

    return {
        "amount_rp": amount,
        "base_fee_rp": base_fee,
        "fee_waived": fee_waived,
        "effective_fee_rp": effective_fee_rp,
        "tax_pct": tax_pct,
        "tax_rp": tax_rp,
        "total_debit_rp": total_debit_rp,
        "quota": quota,
    }


def record_transfer_quota_usage(
    account: dict,
    tier_id: str,
    transfer_id: str,
    fee_waived: bool,
    as_of: Optional[date] = None,
) -> Tuple[bool, dict]:
    """Catat pemakaian kuota transfer secara idempotent berdasarkan `transfer_id`."""
    ensure_benefits_schema(account)
    tid = _norm_tier(tier_id)
    tx_id = str(transfer_id or "").strip()
    if not tx_id:
        return False, {}

    idem_key = f"transfer_fee:{tx_id}"
    applied = account["benefit_usage"]["applied_benefits"]
    if idem_key in applied:
        return False, dict(applied[idem_key])

    mk = _month_key(as_of)
    quota_map = account["benefit_usage"]["transfer_quota_by_month"]
    m_rec = quota_map.get(mk)
    if not isinstance(m_rec, dict):
        m_rec = {"free_used": 0, "paid_used": 0, "transfer_keys": []}
        quota_map[mk] = m_rec

    if fee_waived:
        m_rec["free_used"] = int(m_rec.get("free_used", 0)) + 1
    else:
        m_rec["paid_used"] = int(m_rec.get("paid_used", 0)) + 1

    keys = m_rec.setdefault("transfer_keys", [])
    keys.append(tx_id)
    m_rec["transfer_keys"] = keys[-500:]
    _prune_quota_months(quota_map)

    entry = {
        "kind": "transfer_fee",
        "transfer_id": tx_id,
        "month_key": mk,
        "tier_id": tid,
        "fee_waived": bool(fee_waived),
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
    }
    applied[idem_key] = entry
    _prune_applied_benefits(applied)
    return True, dict(entry)


def calculate_purchase_cashback(
    tier_id: str,
    base_amount_rp: int,
    tx_category: str = "purchase",
    tier_config: Optional[dict] = None,
) -> Tuple[float, int]:
    """Hitung cashback dari harga pokok sebelum pajak (khusus kategori pembelian/langganan)."""
    tid = _norm_tier(tier_id)
    cat = str(tx_category or "").strip().lower()
    if cat not in ELIGIBLE_CASHBACK_CATEGORIES:
        return 0.0, 0
    base = max(0, int(base_amount_rp))
    rate = _resolve_cashback_rate(tid, tier_config)
    if rate <= 0.0 or base <= 0:
        return 0.0, 0
    cashback_rp = max(0, int(round(base * rate)))
    return rate, cashback_rp


def apply_purchase_cashback(
    account: dict,
    tier_id: str,
    payment_id: str,
    base_amount_rp: int,
    description: str = "",
    tx_category: str = "purchase",
    tier_config: Optional[dict] = None,
) -> Tuple[bool, int, dict]:
    """
    Terapkan cashback pembelian/langganan secara idempotent berdasarkan `payment_id`.
    Mengembalikan `(applied: bool, cashback_rp: int, record: dict)`.
    """
    ensure_benefits_schema(account)
    pid = str(payment_id or "").strip()
    if not pid:
        return False, 0, {}

    idem_key = f"cashback:{pid}"
    applied = account["benefit_usage"]["applied_benefits"]
    if idem_key in applied:
        return False, 0, dict(applied[idem_key])

    tid = _norm_tier(tier_id)
    rate, cashback_rp = calculate_purchase_cashback(
        tid, base_amount_rp, tx_category=tx_category, tier_config=tier_config
    )
    if cashback_rp <= 0:
        return False, 0, {}

    bu = account["benefit_usage"]
    bu["cashback_total_rp"] = int(bu.get("cashback_total_rp", 0)) + cashback_rp

    record = {
        "kind": "cashback",
        "status": "APPLIED",
        "payment_id": pid,
        "tier_id": tid,
        "tx_category": str(tx_category or "purchase").strip().lower(),
        "rate": rate,
        "rate_pct": round(rate * 100.0, 2),
        "base_amount_rp": int(base_amount_rp),
        "cashback_rp": cashback_rp,
        "description": (description or "").strip()[:80],
        "applied_at": datetime.now().isoformat(timespec="seconds"),
    }
    applied[idem_key] = record
    _prune_applied_benefits(applied)
    return True, cashback_rp, dict(record)


def reverse_purchase_cashback(
    account: dict,
    payment_id: str,
    reason: str = "",
) -> Tuple[bool, int, dict]:
    """Balikkan cashback secara idempotent ketika pembayaran terkait di-refund."""
    ensure_benefits_schema(account)
    pid = str(payment_id or "").strip()
    if not pid:
        return False, 0, {}

    idem_key = f"cashback:{pid}"
    applied = account["benefit_usage"]["applied_benefits"]
    entry = applied.get(idem_key)
    if not isinstance(entry, dict) or entry.get("status") != "APPLIED":
        return False, 0, dict(entry) if isinstance(entry, dict) else {}

    cb_rp = max(0, int(entry.get("cashback_rp", 0)))
    bu = account["benefit_usage"]
    bu["cashback_total_rp"] = max(0, int(bu.get("cashback_total_rp", 0)) - cb_rp)

    entry["status"] = "REVERSED"
    entry["reversed_at"] = datetime.now().isoformat(timespec="seconds")
    entry["reverse_reason"] = (reason or "").strip()[:80]
    return True, cb_rp, dict(entry)


def build_benefits_public_summary(
    account: dict,
    tier_id: str,
    as_of: Optional[date] = None,
    tier_config: Optional[dict] = None,
) -> dict:
    ensure_benefits_schema(account)
    policy = get_tier_benefits(tier_id, tier_config=tier_config)
    quota = get_monthly_transfer_quota(account, tier_id, as_of=as_of, tier_config=tier_config)
    return {
        "monthly_free_transfers_limit": quota["limit"],
        "monthly_free_transfers_used": quota["used"],
        "monthly_free_transfers_remaining": quota["remaining"],
        "monthly_paid_transfers_used": quota["paid_used"],
        "transfer_quota_month": quota["month_key"],
        "cashback_rate": policy["cashback_rate"],
        "cashback_rate_pct": policy["cashback_rate_pct"],
        "cashback_total_rp": int(account["benefit_usage"].get("cashback_total_rp", 0)),
        "features": policy["features"],
        "enabled_features": policy["enabled_features"],
        "enabled_feature_labels": policy["enabled_feature_labels"],
    }
