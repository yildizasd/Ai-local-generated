"""
bank_premium_features.py: Modul fitur khusus Tier Premium & Priority Celeste Bank (/bank).

Fitur yang disediakan (seluruhnya dikontrol oleh feature flags dari bank_benefits_engine.py):
1. Financial Analytics (`financial_analytics`):
   - Ringkasan arus kas bulanan (pemasukan vs pengeluaran vs arus kas bersih).
   - Breakdown kategori transaksi dengan pemisahan tegas antara Pajak (PAJAK_TRANSFER + pajak pembelian)
     dan Biaya Administrasi (BIAYA_TRANSFER), serta Cashback diterima.
2. Savings Goals (`savings_goals`):
   - CRUD target tabungan (nama, nominal target, tenggat waktu, catatan).
   - Model Earmark Virtual Non-Destruktif: TIDAK PERNAH mengubah `balance_rp` utama maupun
     `daily_balance_snapshots` (perhitungan saldo rata-rata 30 hari tetap 100% utuh).
3. Monthly Statement (`monthly_statement`):
   - Rekonsiliasi bulanan akurat (saldo awal + uang masuk - uang keluar = saldo akhir) lengkap
     dengan rincian pajak, biaya admin, dan cashback.
   - Ekspor e-Statement HTML siap cetak / Print-to-PDF dan file CSV (UTF-8 BOM).
"""
import csv
import html
import os
import re
import secrets
import tempfile
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from bank_benefits_engine import has_feature_access
import bank_service
from bank_tier_engine import evaluate_customer_tier, get_tier_definition
from numeric_input import parse_whole_number

FEATURE_ANALYTICS = "financial_analytics"
FEATURE_GOALS = "savings_goals"
FEATURE_STATEMENT = "monthly_statement"

MAX_SAVINGS_GOALS = 20
MIN_GOAL_TARGET_RP = 1_000
MAX_GOAL_TARGET_RP = 10_000_000_000

STATEMENT_EXPORT_DIR = os.path.join(tempfile.gettempdir(), "celeste_bank_statements")
os.makedirs(STATEMENT_EXPORT_DIR, exist_ok=True)

_MONTH_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_PAYMENT_ID_RE = re.compile(r"(BPAY-[A-Z0-9-]+)")

_MONTH_NAMES_ID = {
    1: "Januari", 2: "Februari", 3: "Maret", 4: "April",
    5: "Mei", 6: "Juni", 7: "Juli", 8: "Agustus",
    9: "September", 10: "Oktober", 11: "November", 12: "Desember",
}


# ═══════════════════════════════════════════════════════════════
# UTILITAS SKEMA, TANGGAL & KONTROL AKSES FEATURE FLAG
# ═══════════════════════════════════════════════════════════════

def ensure_goals_schema(account: dict) -> bool:
    """Inisialisasi lazy field `savings_goals` agar kompatibel 100% dengan database lama."""
    if not isinstance(account.get("savings_goals"), list):
        account["savings_goals"] = []
        return True
    return False


def check_feature_gate(
    tier_id: str,
    feature_key: str,
    tier_config: Optional[dict] = None,
) -> Tuple[bool, str]:
    """Pastikan nasabah memiliki hak akses feature flag dari Tier Benefits Engine."""
    if has_feature_access(tier_id, feature_key):
        return True, ""
    cfg = tier_config if isinstance(tier_config, dict) else bank_service.get_tier_config()
    prem_min = int(cfg.get("premium_min_balance_rp", 20_000_000))
    cur_label = get_tier_definition(tier_id)["label"]
    return (
        False,
        f"Fitur ini khusus nasabah **Tier Premium** & **Priority** (tier Anda saat ini: **{cur_label}**). "
        f"Pertahankan saldo rata-rata 30 hari minimal **{bank_service.format_rupiah(prem_min)}** untuk membuka akses otomatis.",
    )


def _current_month_key() -> str:
    today = date.today()
    return f"{today.year:04d}-{today.month:02d}"


def _format_month_label(month_key: str) -> str:
    if month_key == "ALL":
        return "Semua Bulan"
    if not _MONTH_KEY_RE.match(str(month_key or "")):
        return str(month_key or "-")
    y, m = int(month_key[:4]), int(month_key[5:7])
    return f"{_MONTH_NAMES_ID.get(m, month_key[5:7])} {y}"


def _collect_available_months(account: dict) -> List[str]:
    months = {_current_month_key()}
    for m in account.get("mutations", []):
        if isinstance(m, dict):
            mk = str(m.get("time", ""))[:7]
            if _MONTH_KEY_RE.match(mk):
                months.add(mk)
    return sorted(months, reverse=True)


def _build_payment_tax_map(payments: List[dict], username: str) -> Dict[str, int]:
    uname = (username or "").strip().lower()
    tax_map: Dict[str, int] = {}
    for p in payments:
        if not isinstance(p, dict):
            continue
        if str(p.get("payer_username", "")).strip().lower() != uname:
            continue
        pid = str(p.get("payment_id", "")).strip()
        if pid:
            tax_map[pid] = max(0, int(p.get("tax_rp", 0)))
    return tax_map


def _extract_payment_tax_from_mutation(mut: dict, payment_tax_map: Dict[str, int]) -> int:
    desc = str(mut.get("description", ""))
    amt_abs = abs(int(mut.get("amount_rp", 0)))
    match = _PAYMENT_ID_RE.search(desc)
    if match:
        pid = match.group(1)
        if pid in payment_tax_map:
            return min(amt_abs, int(payment_tax_map[pid]))
    return 0


def _fmt_rp(val: int) -> str:
    return bank_service.format_rupiah(val)


def _validate_goal_fields(name: str, target_rp, deadline: str = "", note: str = "") -> Tuple[bool, str, dict]:
    clean_name = str(name or "").strip()[:50]
    if len(clean_name) < 2:
        return False, "Nama target tabungan minimal 2 karakter.", {}
    try:
        target = parse_whole_number(target_rp)
    except ValueError:
        return False, "Nominal target tabungan harus berupa angka bulat.", {}
    if target < MIN_GOAL_TARGET_RP or target > MAX_GOAL_TARGET_RP:
        return False, f"Nominal target harus antara {_fmt_rp(MIN_GOAL_TARGET_RP)} s/d {_fmt_rp(MAX_GOAL_TARGET_RP)}.", {}

    clean_dl = str(deadline or "").strip()
    if clean_dl:
        try:
            date.fromisoformat(clean_dl)
        except ValueError:
            return False, "Format tenggat waktu harus YYYY-MM-DD (contoh: 2027-06-30) atau kosongkan.", {}

    clean_note = str(note or "").strip()[:120]
    return True, "", {
        "name": clean_name,
        "target_rp": target,
        "deadline": clean_dl,
        "note": clean_note,
    }


def _pct(part: int, whole: int) -> float:
    if whole <= 0 or part <= 0:
        return 0.0
    return round(min(100.0, (part / whole) * 100.0), 1)


def _require_customer_feature_unlocked(
    session_token: str,
    feature_key: str,
    ledger: dict,
    users_data: dict,
) -> Tuple[bool, str, Optional[dict], Optional[dict], Optional[dict]]:
    """Validasi sesi nasabah (bukan bank_admin) dan feature flag tier di bawah lock bank."""
    user = bank_service.require_bank_session(session_token)
    if user.get("role") == "bank_admin":
        return False, "Fitur khusus nasabah ini tidak tersedia untuk akun Admin Bank.", user, None, None

    uname = user["username"]
    tcfg = ledger.get("tier_config")
    acc, _ = bank_service._ensure_account_unlocked(ledger, uname)
    ensure_goals_schema(acc)
    eval_res = evaluate_customer_tier(acc, record_snapshot=False, tier_config=tcfg)
    allowed, err_msg = check_feature_gate(eval_res["tier_id"], feature_key, tier_config=tcfg)
    if not allowed:
        return False, err_msg, user, acc, eval_res
    return True, "", user, acc, eval_res


# ═══════════════════════════════════════════════════════════════
# 1. FINANCIAL ANALYTICS (PEMISAHAN PAJAK VS BIAYA ADMIN)
# ═══════════════════════════════════════════════════════════════

def compute_financial_analytics(
    account: dict,
    payments: List[dict],
    username: str,
    month_key: Optional[str] = None,
) -> dict:
    available_months = _collect_available_months(account)
    req_mk = str(month_key or "").strip()
    if req_mk == "ALL":
        selected_mk = "ALL"
    elif _MONTH_KEY_RE.match(req_mk):
        selected_mk = req_mk
        if selected_mk not in available_months:
            available_months = sorted(set(available_months + [selected_mk]), reverse=True)
    else:
        selected_mk = available_months[0] if available_months else _current_month_key()

    payment_tax_map = _build_payment_tax_map(payments, username)
    all_muts = [m for m in account.get("mutations", []) if isinstance(m, dict)]
    if selected_mk == "ALL":
        filtered = all_muts
    else:
        filtered = [m for m in all_muts if str(m.get("time", "")).startswith(selected_mk)]

    total_inflow = 0
    total_outflow = 0
    transfer_in = 0
    transfer_out_principal = 0
    transfer_admin_fee = 0
    monthly_admin_fee = 0
    transfer_tax = 0
    payment_gross = 0
    payment_tax = 0
    cashback_gross = 0
    cashback_reversal = 0
    deposit_simulation = 0
    payroll_salary = 0
    work_income = 0
    refund_and_settlement = 0
    term_deposit_open = 0
    term_deposit_mature_principal = 0
    term_deposit_break_early = 0
    term_deposit_interest = 0
    term_deposit_penalty = 0
    other_outflow = 0

    for m in filtered:
        amt = int(m.get("amount_rp", 0))
        tx_type = str(m.get("type", "")).upper()
        if amt > 0:
            total_inflow += amt
            if tx_type == "TRANSFER_IN":
                transfer_in += amt
            elif tx_type == "CASHBACK":
                cashback_gross += amt
            elif tx_type in ("REFUND", "SETTLEMENT"):
                refund_and_settlement += amt
            elif tx_type == "DEPOSIT":
                deposit_simulation += amt
            elif tx_type == "PAYROLL_SALARY":
                payroll_salary += amt
            elif tx_type == "TERM_DEPOSIT_MATURE_PRINCIPAL":
                term_deposit_mature_principal += amt
            elif tx_type == "TERM_DEPOSIT_BREAK_EARLY":
                term_deposit_break_early += amt
            elif tx_type == "TERM_DEPOSIT_INTEREST":
                term_deposit_interest += amt
            else:
                work_income += amt
        elif amt < 0:
            val = abs(amt)
            total_outflow += val
            if tx_type == "TRANSFER_OUT":
                transfer_out_principal += val
            elif tx_type == "BIAYA_TRANSFER":
                transfer_admin_fee += val
            elif tx_type == "MONTHLY_ADMIN_FEE":
                monthly_admin_fee += val
            elif tx_type == "PAJAK_TRANSFER":
                transfer_tax += val
            elif tx_type == "PAYMENT":
                payment_gross += val
                payment_tax += _extract_payment_tax_from_mutation(m, payment_tax_map)
            elif tx_type == "CASHBACK_REVERSAL":
                cashback_reversal += val
            elif tx_type == "TERM_DEPOSIT_OPEN":
                term_deposit_open += val
            elif tx_type == "TERM_DEPOSIT_PENALTY":
                term_deposit_penalty += val
            else:
                other_outflow += val

    deposit_and_work = deposit_simulation + work_income
    term_deposit_principal_return = term_deposit_mature_principal + term_deposit_break_early
    purchase_principal = max(0, payment_gross - payment_tax)
    total_tax = transfer_tax + payment_tax
    cashback_net = cashback_gross - cashback_reversal
    net_cashflow = total_inflow - total_outflow

    outflow_categories = [
        {"key": "transfer", "label": "Transfer Keluar (Pokok)", "amount_rp": transfer_out_principal, "pct": _pct(transfer_out_principal, total_outflow), "color": "transfer"},
        {"key": "purchase", "label": "Pembelian / Langganan (Pokok)", "amount_rp": purchase_principal, "pct": _pct(purchase_principal, total_outflow), "color": "purchase"},
        {"key": "term_deposit_open", "label": "Penempatan Deposito Berjangka", "amount_rp": term_deposit_open, "pct": _pct(term_deposit_open, total_outflow), "color": "transfer"},
        {"key": "term_deposit_penalty", "label": "Penalti Pencairan Dini Deposito", "amount_rp": term_deposit_penalty, "pct": _pct(term_deposit_penalty, total_outflow), "color": "tax"},
        {"key": "tax", "label": "Pajak (Transfer + Pembelian)", "amount_rp": total_tax, "pct": _pct(total_tax, total_outflow), "color": "tax"},
        {"key": "admin_fee", "label": "Biaya Admin Transfer", "amount_rp": transfer_admin_fee, "pct": _pct(transfer_admin_fee, total_outflow), "color": "fee"},
        {"key": "bank_service_fees", "label": "Biaya Admin & Layanan Bank", "amount_rp": monthly_admin_fee, "pct": _pct(monthly_admin_fee, total_outflow), "color": "fee"},
        {"key": "other", "label": "Lainnya & Reversal Cashback", "amount_rp": other_outflow + cashback_reversal, "pct": _pct(other_outflow + cashback_reversal, total_outflow), "color": "other"},
    ]
    inflow_categories = [
        {"key": "deposit_simulation", "label": "Deposit Simulasi (Non-Kas Bank)", "amount_rp": deposit_simulation, "pct": _pct(deposit_simulation, total_inflow), "color": "fee"},
        {"key": "payroll_salary", "label": "Gaji Kantor (/work/office)", "amount_rp": payroll_salary, "pct": _pct(payroll_salary, total_inflow), "color": "inflow"},
        {"key": "work_income", "label": "Pendapatan Kerja", "amount_rp": work_income, "pct": _pct(work_income, total_inflow), "color": "inflow"},
        {"key": "term_deposit_principal_return", "label": "Pengembalian Pokok Deposito", "amount_rp": term_deposit_principal_return, "pct": _pct(term_deposit_principal_return, total_inflow), "color": "transfer"},
        {"key": "term_deposit_interest", "label": "Bunga Deposito Berjangka", "amount_rp": term_deposit_interest, "pct": _pct(term_deposit_interest, total_inflow), "color": "cashback"},
        {"key": "transfer_in", "label": "Transfer Masuk", "amount_rp": transfer_in, "pct": _pct(transfer_in, total_inflow), "color": "transfer"},
        {"key": "cashback", "label": "Cashback Diterima (Bruto)", "amount_rp": cashback_gross, "pct": _pct(cashback_gross, total_inflow), "color": "cashback"},
        {"key": "refund_settlement", "label": "Refund & Settlement", "amount_rp": refund_and_settlement, "pct": _pct(refund_and_settlement, total_inflow), "color": "other"},
    ]

    # Tren bulanan (maks. 6 bulan terakhir yang ada di histori)
    by_month: Dict[str, dict] = {}
    for m in all_muts:
        mk = str(m.get("time", ""))[:7]
        if not _MONTH_KEY_RE.match(mk):
            continue
        bucket = by_month.setdefault(mk, {"month_key": mk, "inflow_rp": 0, "outflow_rp": 0})
        amt = int(m.get("amount_rp", 0))
        if amt > 0:
            bucket["inflow_rp"] += amt
        elif amt < 0:
            bucket["outflow_rp"] += abs(amt)
    monthly_series = [by_month[k] for k in sorted(by_month.keys())[-6:]]

    return {
        "allowed": True,
        "month_key": selected_mk,
        "month_label": _format_month_label(selected_mk),
        "available_months": available_months,
        "tx_count": len(filtered),
        "total_inflow_rp": total_inflow,
        "total_outflow_rp": total_outflow,
        "net_cashflow_rp": net_cashflow,
        "transfer_in_rp": transfer_in,
        "transfer_out_principal_rp": transfer_out_principal,
        "purchase_principal_rp": purchase_principal,
        "transfer_admin_fee_rp": transfer_admin_fee,
        "monthly_admin_fee_rp": monthly_admin_fee,
        "bank_service_fees_rp": monthly_admin_fee,
        "transfer_tax_rp": transfer_tax,
        "payment_tax_rp": payment_tax,
        "total_tax_rp": total_tax,
        "cashback_gross_rp": cashback_gross,
        "cashback_reversal_rp": cashback_reversal,
        "cashback_net_rp": cashback_net,
        "deposit_simulation_rp": deposit_simulation,
        "payroll_salary_rp": payroll_salary,
        "work_income_rp": work_income,
        "deposit_and_work_rp": deposit_and_work,
        "refund_and_settlement_rp": refund_and_settlement,
        "term_deposit_open_rp": term_deposit_open,
        "term_deposit_mature_principal_rp": term_deposit_mature_principal,
        "term_deposit_break_early_rp": term_deposit_break_early,
        "term_deposit_principal_return_rp": term_deposit_principal_return,
        "term_deposit_interest_rp": term_deposit_interest,
        "term_deposit_penalty_rp": term_deposit_penalty,
        "other_outflow_rp": other_outflow,
        "outflow_categories": outflow_categories,
        "inflow_categories": inflow_categories,
        "monthly_series": monthly_series,
    }


def get_financial_analytics_report(
    session_token: str,
    month_key: Optional[str] = None,
) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_ANALYTICS, ledger, users_data
        )
        if not ok or user is None or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        report = compute_financial_analytics(acc, ledger.get("payments", []), user["username"], month_key=month_key)
        report["tier_label"] = eval_res["tier_label"]
        return True, "", report


# ═══════════════════════════════════════════════════════════════
# 2. SAVINGS GOALS (EARMARK VIRTUAL NON-DESTRUKTIF)
# ═══════════════════════════════════════════════════════════════

def summarize_savings_goals(account: dict) -> dict:
    ensure_goals_schema(account)
    balance_rp = int(account.get("balance_rp", 0))
    today = date.today()
    raw_goals = list(account.get("savings_goals", []))
    enriched: List[dict] = []
    total_allocated = 0

    for g in raw_goals:
        if not isinstance(g, dict):
            continue
        alloc = max(0, int(g.get("allocated_rp", 0)))
        target = max(1, int(g.get("target_rp", 1)))
        total_allocated += alloc
        prog = round(min(100.0, (alloc / target) * 100.0), 1)
        dl_str = str(g.get("deadline", "") or "").strip()
        days_left = None
        if dl_str:
            try:
                days_left = (date.fromisoformat(dl_str) - today).days
            except ValueError:
                days_left = None
        enriched.append({
            "goal_id": str(g.get("goal_id", "")),
            "name": str(g.get("name", "Target Tabungan")),
            "target_rp": target,
            "allocated_rp": alloc,
            "remaining_rp": max(0, target - alloc),
            "progress_pct": prog,
            "completed": alloc >= target,
            "deadline": dl_str,
            "days_left": days_left,
            "note": str(g.get("note", "") or ""),
            "created_at": str(g.get("created_at", "")),
            "updated_at": str(g.get("updated_at", "")),
        })

    available_unallocated = max(0, balance_rp - total_allocated)
    over_allocated = max(0, total_allocated - balance_rp)
    return {
        "allowed": True,
        "balance_rp": balance_rp,
        "total_allocated_rp": total_allocated,
        "available_unallocated_rp": available_unallocated,
        "over_allocated_rp": over_allocated,
        "goal_count": len(enriched),
        "max_goals": MAX_SAVINGS_GOALS,
        "goals": enriched,
    }


def list_savings_goals(session_token: str) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_GOALS, ledger, users_data
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        summary = summarize_savings_goals(acc)
        summary["tier_label"] = eval_res["tier_label"]
        return True, "", summary


def create_savings_goal(
    session_token: str,
    name: str,
    target_rp,
    deadline: str = "",
    note: str = "",
) -> Tuple[bool, str, dict]:
    ok_f, err_f, clean = _validate_goal_fields(name, target_rp, deadline, note)
    if not ok_f:
        return False, err_f, {}

    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_GOALS, ledger, users_data
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        goals = acc["savings_goals"]
        if len(goals) >= MAX_SAVINGS_GOALS:
            return False, f"Maksimal {MAX_SAVINGS_GOALS} target tabungan aktif.", summarize_savings_goals(acc)

        now_iso = datetime.now().isoformat(timespec="seconds")
        goal = {
            "goal_id": f"GOAL-{secrets.token_hex(4).upper()}",
            "name": clean["name"],
            "target_rp": clean["target_rp"],
            "allocated_rp": 0,
            "deadline": clean["deadline"],
            "note": clean["note"],
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        goals.append(goal)
        bank_service._save_ledger_unlocked(ledger)
        summary = summarize_savings_goals(acc)
        summary["tier_label"] = eval_res["tier_label"]
        return True, f"Target tabungan **{goal['name']}** ({_fmt_rp(goal['target_rp'])}) berhasil dibuat.", summary


def update_savings_goal(
    session_token: str,
    goal_id: str,
    name: str,
    target_rp,
    deadline: str = "",
    note: str = "",
) -> Tuple[bool, str, dict]:
    gid = str(goal_id or "").strip()
    if not gid:
        return False, "Pilih target tabungan yang akan diperbarui.", {}
    ok_f, err_f, clean = _validate_goal_fields(name, target_rp, deadline, note)
    if not ok_f:
        return False, err_f, {}

    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_GOALS, ledger, users_data
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        target_goal = next((g for g in acc["savings_goals"] if isinstance(g, dict) and g.get("goal_id") == gid), None)
        if not target_goal:
            return False, "Target tabungan tidak ditemukan.", summarize_savings_goals(acc)

        target_goal["name"] = clean["name"]
        target_goal["target_rp"] = clean["target_rp"]
        target_goal["deadline"] = clean["deadline"]
        target_goal["note"] = clean["note"]
        target_goal["updated_at"] = datetime.now().isoformat(timespec="seconds")
        bank_service._save_ledger_unlocked(ledger)
        summary = summarize_savings_goals(acc)
        summary["tier_label"] = eval_res["tier_label"]
        return True, f"Target tabungan **{target_goal['name']}** berhasil diperbarui.", summary


def allocate_savings_goal(
    session_token: str,
    goal_id: str,
    amount_rp,
    direction: str = "allocate",
) -> Tuple[bool, str, dict]:
    """
    Alokasi / tarik earmark virtual pada goal tabungan.
    TIDAK mengubah `account["balance_rp"]` atau `account["daily_balance_snapshots"]`.
    """
    gid = str(goal_id or "").strip()
    if not gid:
        return False, "Pilih target tabungan terlebih dahulu.", {}
    try:
        amount = parse_whole_number(amount_rp)
    except ValueError:
        return False, "Nominal alokasi harus berupa angka bulat.", {}
    if amount <= 0:
        return False, "Nominal alokasi harus lebih dari Rp 0.", {}

    dir_key = str(direction or "allocate").strip().lower()
    if dir_key not in ("allocate", "withdraw"):
        return False, "Arah alokasi tidak valid.", {}

    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_GOALS, ledger, users_data
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        target_goal = next((g for g in acc["savings_goals"] if isinstance(g, dict) and g.get("goal_id") == gid), None)
        if not target_goal:
            return False, "Target tabungan tidak ditemukan.", summarize_savings_goals(acc)

        cur_summary = summarize_savings_goals(acc)
        cur_alloc = max(0, int(target_goal.get("allocated_rp", 0)))

        if dir_key == "allocate":
            if cur_summary["total_allocated_rp"] + amount > cur_summary["balance_rp"]:
                return (
                    False,
                    f"Saldo bebas tidak cukup untuk dialokasikan "
                    f"(tersedia {_fmt_rp(cur_summary['available_unallocated_rp'])} / butuh {_fmt_rp(amount)}).",
                    cur_summary,
                )
            target_goal["allocated_rp"] = cur_alloc + amount
            msg = (
                f"Berhasil mengalokasikan **+{_fmt_rp(amount)}** ke **{target_goal['name']}** "
                f"(progres: {_fmt_rp(target_goal['allocated_rp'])} / {_fmt_rp(target_goal['target_rp'])}). "
                "Saldo utama & rata-rata 30 hari tidak berubah."
            )
        else:
            if amount > cur_alloc:
                return (
                    False,
                    f"Alokasi pada goal ini hanya {_fmt_rp(cur_alloc)}; tidak dapat menarik {_fmt_rp(amount)}.",
                    cur_summary,
                )
            target_goal["allocated_rp"] = cur_alloc - amount
            msg = (
                f"Berhasil menarik earmark **{_fmt_rp(amount)}** dari **{target_goal['name']}** kembali ke saldo bebas. "
                "Saldo utama & rata-rata 30 hari tidak berubah."
            )

        target_goal["updated_at"] = datetime.now().isoformat(timespec="seconds")
        bank_service._save_ledger_unlocked(ledger)
        summary = summarize_savings_goals(acc)
        summary["tier_label"] = eval_res["tier_label"]
        return True, msg, summary


def delete_savings_goal(session_token: str, goal_id: str) -> Tuple[bool, str, dict]:
    gid = str(goal_id or "").strip()
    if not gid:
        return False, "Pilih target tabungan yang akan dihapus.", {}

    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, _user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_GOALS, ledger, users_data
        )
        if not ok or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}

        goals = acc["savings_goals"]
        idx = next((i for i, g in enumerate(goals) if isinstance(g, dict) and g.get("goal_id") == gid), None)
        if idx is None:
            return False, "Target tabungan tidak ditemukan.", summarize_savings_goals(acc)

        removed = goals.pop(idx)
        bank_service._save_ledger_unlocked(ledger)
        summary = summarize_savings_goals(acc)
        summary["tier_label"] = eval_res["tier_label"]
        return (
            True,
            f"Target tabungan **{removed.get('name', gid)}** telah dihapus (earmark otomatis dilepas ke saldo bebas).",
            summary,
        )


# ═══════════════════════════════════════════════════════════════
# 3. MONTHLY STATEMENT & EKSPOR (HTML SIAP CETAK + CSV)
# ═══════════════════════════════════════════════════════════════

def compute_monthly_statement(
    account: dict,
    payments: List[dict],
    user_info: dict,
    tier_info: dict,
    month_key: Optional[str] = None,
) -> dict:
    available_months = _collect_available_months(account)
    req_mk = str(month_key or "").strip()
    if _MONTH_KEY_RE.match(req_mk):
        selected_mk = req_mk
        if selected_mk not in available_months:
            available_months = sorted(set(available_months + [selected_mk]), reverse=True)
    else:
        selected_mk = available_months[0] if available_months else _current_month_key()

    uname = str(user_info.get("username", ""))
    payment_tax_map = _build_payment_tax_map(payments, uname)
    all_muts = [m for m in account.get("mutations", []) if isinstance(m, dict)]
    month_muts = [m for m in all_muts if str(m.get("time", "")).startswith(selected_mk)]

    if month_muts:
        oldest_m = month_muts[-1]
        newest_m = month_muts[0]
        opening_bal = int(oldest_m.get("balance_after_rp", 0)) - int(oldest_m.get("amount_rp", 0))
        closing_bal = int(newest_m.get("balance_after_rp", 0))
    else:
        prior = [m for m in all_muts if str(m.get("time", ""))[:7] < selected_mk]
        if prior:
            opening_bal = closing_bal = int(prior[0].get("balance_after_rp", 0))
        elif selected_mk == _current_month_key():
            opening_bal = closing_bal = int(account.get("balance_rp", 0))
        else:
            opening_bal = closing_bal = 0

    total_inflow = 0
    total_outflow = 0
    transfer_tax = 0
    payment_tax = 0
    transfer_admin_fee = 0
    monthly_admin_fee = 0
    cashback_gross = 0
    cashback_reversal = 0
    term_deposit_open = 0
    term_deposit_mature_principal = 0
    term_deposit_break_early = 0
    term_deposit_interest = 0
    term_deposit_penalty = 0

    for m in month_muts:
        amt = int(m.get("amount_rp", 0))
        tx_type = str(m.get("type", "")).upper()
        if amt > 0:
            total_inflow += amt
            if tx_type == "CASHBACK":
                cashback_gross += amt
            elif tx_type == "TERM_DEPOSIT_MATURE_PRINCIPAL":
                term_deposit_mature_principal += amt
            elif tx_type == "TERM_DEPOSIT_BREAK_EARLY":
                term_deposit_break_early += amt
            elif tx_type == "TERM_DEPOSIT_INTEREST":
                term_deposit_interest += amt
        elif amt < 0:
            val = abs(amt)
            total_outflow += val
            if tx_type == "BIAYA_TRANSFER":
                transfer_admin_fee += val
            elif tx_type == "MONTHLY_ADMIN_FEE":
                monthly_admin_fee += val
            elif tx_type == "PAJAK_TRANSFER":
                transfer_tax += val
            elif tx_type == "PAYMENT":
                payment_tax += _extract_payment_tax_from_mutation(m, payment_tax_map)
            elif tx_type == "CASHBACK_REVERSAL":
                cashback_reversal += val
            elif tx_type == "TERM_DEPOSIT_OPEN":
                term_deposit_open += val
            elif tx_type == "TERM_DEPOSIT_PENALTY":
                term_deposit_penalty += val

    total_admin_fee = transfer_admin_fee + monthly_admin_fee
    term_deposit_principal_return = term_deposit_mature_principal + term_deposit_break_early
    chronological_txs = list(reversed(month_muts))
    return {
        "allowed": True,
        "username": uname,
        "display_name": str(user_info.get("display_name") or uname),
        "account_number": str(user_info.get("account_number", "-")),
        "tier_label": str(tier_info.get("tier_label", "Premium")),
        "month_key": selected_mk,
        "month_label": _format_month_label(selected_mk),
        "available_months": available_months,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "opening_balance_rp": opening_bal,
        "total_inflow_rp": total_inflow,
        "total_outflow_rp": total_outflow,
        "transfer_tax_rp": transfer_tax,
        "payment_tax_rp": payment_tax,
        "total_tax_rp": transfer_tax + payment_tax,
        "transfer_admin_fee_rp": transfer_admin_fee,
        "monthly_admin_fee_rp": monthly_admin_fee,
        "total_admin_fee_rp": total_admin_fee,
        "cashback_gross_rp": cashback_gross,
        "cashback_reversal_rp": cashback_reversal,
        "total_cashback_rp": cashback_gross - cashback_reversal,
        "term_deposit_open_rp": term_deposit_open,
        "term_deposit_mature_principal_rp": term_deposit_mature_principal,
        "term_deposit_break_early_rp": term_deposit_break_early,
        "term_deposit_principal_return_rp": term_deposit_principal_return,
        "term_deposit_interest_rp": term_deposit_interest,
        "term_deposit_penalty_rp": term_deposit_penalty,
        "closing_balance_rp": closing_bal,
        "transaction_count": len(chronological_txs),
        "transactions": chronological_txs,
    }


def export_monthly_statement_html(statement: dict) -> str:
    os.makedirs(STATEMENT_EXPORT_DIR, exist_ok=True)
    safe_user = re.sub(r"[^a-zA-Z0-9_-]+", "", str(statement.get("username", "nasabah"))) or "nasabah"
    mk = str(statement.get("month_key", _current_month_key()))
    path = os.path.join(STATEMENT_EXPORT_DIR, f"celeste_statement_{safe_user}_{mk}.html")

    rows_html = []
    for tx in statement.get("transactions", []):
        amt = int(tx.get("amount_rp", 0))
        amt_str = f"+{_fmt_rp(amt)}" if amt > 0 else _fmt_rp(amt)
        amt_cls = "pos" if amt > 0 else "neg"
        rows_html.append(
            f"<tr>"
            f"<td>{html.escape(str(tx.get('time', '')))}</td>"
            f"<td><span class='tag'>{html.escape(str(tx.get('type', '')))}</span></td>"
            f"<td>{html.escape(str(tx.get('description', '')))}</td>"
            f"<td class='num {amt_cls}'>{html.escape(amt_str)}</td>"
            f"<td class='num'>{html.escape(_fmt_rp(tx.get('balance_after_rp', 0)))}</td>"
            f"</tr>"
        )
    table_body = "".join(rows_html) or "<tr><td colspan='5' style='text-align:center;color:#64748b;padding:24px;'>Tidak ada transaksi pada periode ini.</td></tr>"

    doc = f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="utf-8"/>
<title>e-Statement Celeste Bank — {html.escape(statement['month_label'])} ({html.escape(statement['username'])})</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #0f172a; margin: 28px; background: #f8fafc; }}
  .sheet {{ max-width: 960px; margin: 0 auto; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 28px 32px; }}
  .head {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #0f766e; padding-bottom: 14px; margin-bottom: 18px; }}
  .brand {{ font-size: 22px; font-weight: 800; color: #0f766e; letter-spacing: 0.04em; }}
  .sub {{ font-size: 12px; color: #475569; margin-top: 3px; }}
  .meta {{ text-align: right; font-size: 12px; color: #334155; line-height: 1.55; }}
  .tier {{ display: inline-block; background: #0f172a; color: #fde68a; font-size: 11px; font-weight: 700; padding: 2px 9px; border-radius: 999px; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 18px; }}
  .kpi {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px 12px; background: #f8fafc; }}
  .kpi-lbl {{ font-size: 10px; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em; }}
  .kpi-val {{ font-size: 15px; font-weight: 800; margin-top: 3px; color: #0f172a; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th {{ background: #f1f5f9; color: #334155; text-align: left; padding: 8px 9px; border-bottom: 1px solid #cbd5e1; font-size: 11px; text-transform: uppercase; }}
  td {{ padding: 7px 9px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .pos {{ color: #047857; font-weight: 700; }}
  .neg {{ color: #b91c1c; font-weight: 700; }}
  .tag {{ font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 4px; background: #e2e8f0; color: #1e293b; }}
  .foot {{ margin-top: 18px; font-size: 11px; color: #64748b; display: flex; justify-content: space-between; }}
  .print-btn {{ background: #0f766e; color: #fff; border: none; padding: 8px 16px; border-radius: 8px; font-weight: 700; cursor: pointer; margin-bottom: 14px; }}
  @media print {{
    body {{ margin: 0; background: #fff; }}
    .sheet {{ border: none; padding: 0; }}
    .print-btn {{ display: none; }}
  }}
</style>
</head>
<body>
<div class="sheet">
  <button class="print-btn" onclick="window.print()">Cetak / Simpan PDF</button>
  <div class="head">
    <div>
      <div class="brand">CELESTE BANK</div>
      <div class="sub">Laporan Rekening Bulanan Resmi (e-Statement &bull; Mode Simulasi Lokal)</div>
    </div>
    <div class="meta">
      <span class="tier">TIER {html.escape(statement['tier_label'].upper())}</span><br/>
      <strong>{html.escape(statement['display_name'])}</strong> ({html.escape(statement['username'])})<br/>
      No. Rekening: <strong>{html.escape(statement['account_number'])}</strong><br/>
      Periode: <strong>{html.escape(statement['month_label'])}</strong>
    </div>
  </div>
  <div class="grid">
    <div class="kpi"><div class="kpi-lbl">Saldo Awal</div><div class="kpi-val">{html.escape(_fmt_rp(statement['opening_balance_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Total Uang Masuk</div><div class="kpi-val pos">{html.escape(_fmt_rp(statement['total_inflow_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Total Uang Keluar</div><div class="kpi-val neg">{html.escape(_fmt_rp(statement['total_outflow_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Saldo Akhir</div><div class="kpi-val">{html.escape(_fmt_rp(statement['closing_balance_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Total Pajak (Terpisah)</div><div class="kpi-val">{html.escape(_fmt_rp(statement['total_tax_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Total Biaya Admin</div><div class="kpi-val">{html.escape(_fmt_rp(statement['total_admin_fee_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Cashback Diterima</div><div class="kpi-val pos">{html.escape(_fmt_rp(statement['total_cashback_rp']))}</div></div>
    <div class="kpi"><div class="kpi-lbl">Jumlah Transaksi</div><div class="kpi-val">{int(statement['transaction_count'])} tx</div></div>
  </div>
  <table>
    <thead>
      <tr><th>Waktu</th><th>Tipe</th><th>Keterangan</th><th class="num">Nominal</th><th class="num">Saldo Akhir</th></tr>
    </thead>
    <tbody>{table_body}</tbody>
  </table>
  <div class="foot">
    <span>Dicetak otomatis: {html.escape(statement['generated_at'])}</span>
    <span>Rincian Pajak &mdash; Transfer: {html.escape(_fmt_rp(statement['transfer_tax_rp']))} | Pembelian: {html.escape(_fmt_rp(statement['payment_tax_rp']))}</span>
  </div>
</div>
</body>
</html>"""

    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path


def export_monthly_statement_csv(statement: dict) -> str:
    os.makedirs(STATEMENT_EXPORT_DIR, exist_ok=True)
    safe_user = re.sub(r"[^a-zA-Z0-9_-]+", "", str(statement.get("username", "nasabah"))) or "nasabah"
    mk = str(statement.get("month_key", _current_month_key()))
    path = os.path.join(STATEMENT_EXPORT_DIR, f"celeste_statement_{safe_user}_{mk}.csv")

    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Celeste Bank - Monthly Statement (e-Statement)"])
        writer.writerow(["Nasabah", f"{statement['display_name']} ({statement['username']})"])
        writer.writerow(["No. Rekening", statement["account_number"]])
        writer.writerow(["Tier", statement["tier_label"]])
        writer.writerow(["Periode", statement["month_label"]])
        writer.writerow(["Saldo Awal (Rp)", statement["opening_balance_rp"]])
        writer.writerow(["Total Uang Masuk (Rp)", statement["total_inflow_rp"]])
        writer.writerow(["Total Uang Keluar (Rp)", statement["total_outflow_rp"]])
        writer.writerow(["Total Pajak (Rp)", statement["total_tax_rp"]])
        writer.writerow(["Pajak Transfer (Rp)", statement["transfer_tax_rp"]])
        writer.writerow(["Pajak Pembelian/Langganan (Rp)", statement["payment_tax_rp"]])
        writer.writerow(["Total Biaya Admin (Rp)", statement["total_admin_fee_rp"]])
        writer.writerow(["Total Cashback Diterima (Rp)", statement["total_cashback_rp"]])
        writer.writerow(["Saldo Akhir (Rp)", statement["closing_balance_rp"]])
        writer.writerow([])
        writer.writerow(["Waktu", "ID Transaksi", "Tipe", "Keterangan", "Nominal (Rp)", "Saldo Akhir (Rp)"])
        for tx in statement.get("transactions", []):
            writer.writerow([
                tx.get("time", ""),
                tx.get("id", ""),
                tx.get("type", ""),
                tx.get("description", ""),
                int(tx.get("amount_rp", 0)),
                int(tx.get("balance_after_rp", 0)),
            ])
    return path


def get_monthly_statement_report(
    session_token: str,
    month_key: Optional[str] = None,
) -> Tuple[bool, str, dict]:
    with bank_service._bank_lock:
        users_data = bank_service._load_users_unlocked()
        ledger = bank_service._load_ledger_unlocked()
        ok, err, user, acc, eval_res = _require_customer_feature_unlocked(
            session_token, FEATURE_STATEMENT, ledger, users_data
        )
        if not ok or user is None or acc is None or eval_res is None:
            return False, err, {"allowed": False, "reason": err}
        stmt = compute_monthly_statement(acc, ledger.get("payments", []), user, eval_res, month_key=month_key)
        return True, "", stmt


def generate_monthly_statement_files(
    session_token: str,
    month_key: Optional[str] = None,
) -> Tuple[bool, str, Optional[str], Optional[str], dict]:
    ok, err, stmt = get_monthly_statement_report(session_token, month_key=month_key)
    if not ok:
        return False, err, None, None, stmt
    html_path = export_monthly_statement_html(stmt)
    csv_path = export_monthly_statement_csv(stmt)
    return True, f"e-Statement periode **{stmt['month_label']}** siap diunduh.", html_path, csv_path, stmt
