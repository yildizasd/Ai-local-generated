"""
billing.py: Modul billing merchant AI Studio (/app).
- Tidak mengelola saldo, kartu, OTP, atau buku besar bank secara langsung.
- Seluruh pembayaran langganan diproses melalui payment gateway pihak ketiga (bank_service.py).
- Menyimpan state checkout pending & riwayat invoice merchant di app_billing.json.
"""
import json
import os
import re
import secrets
import threading
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from auth import (
    activate_subscription_tier,
    can_purchase_plan,
    require_session,
    restore_user_tier_state,
)
from bank_service import (
    format_rupiah,
    gateway_cancel_payment,
    gateway_confirm_payment,
    gateway_get_tax_info,
    gateway_initiate_payment,
    gateway_refund_payment,
    gateway_validate_merchant_account,
)
from config import DATA_FOLDER
from credit_system import (
    adjust_daily_for_tier_change,
    grant_bonus_credits,
    restore_daily_balance,
    revoke_bonus_credits,
)
from settings_store import (
    get_merchant_bank_account,
    get_plan_quote,
    is_checkout_otp_required,
)

APP_BILLING_PATH = os.path.join(DATA_FOLDER, "app_billing.json")
_app_billing_lock = threading.Lock()
MAX_INVOICES = 2000
PENDING_ARCHIVE_HOURS = 24


def _empty_store() -> dict:
    return {
        "version": 1,
        "pending_checkouts": {},
        "invoices": [],
    }


def _save_unlocked(data: dict) -> None:
    os.makedirs(DATA_FOLDER, exist_ok=True)
    tmp_path = APP_BILLING_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, APP_BILLING_PATH)


def _load_unlocked() -> dict:
    if not os.path.exists(APP_BILLING_PATH):
        data = _empty_store()
        _save_unlocked(data)
        return data
    try:
        with open(APP_BILLING_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = _empty_store()
        _save_unlocked(data)
        return data
    if not isinstance(data, dict):
        data = _empty_store()
    if not isinstance(data.get("pending_checkouts"), dict):
        data["pending_checkouts"] = {}
    if not isinstance(data.get("invoices"), list):
        data["invoices"] = []
    data.setdefault("version", 1)
    return data


def _cleanup_pending_unlocked(data: dict) -> bool:
    now = datetime.now()
    pending_map = data.get("pending_checkouts", {})
    changed = False
    to_delete = []
    for cid, p in pending_map.items():
        if not isinstance(p, dict):
            to_delete.append(cid)
            changed = True
            continue
        if p.get("status") == "pending":
            try:
                if now > datetime.fromisoformat(p["expires_at"]):
                    p["status"] = "expired"
                    changed = True
            except Exception:
                p["status"] = "expired"
                changed = True
        else:
            try:
                created_dt = datetime.fromisoformat(p["created_at"])
                if (now - created_dt) > timedelta(hours=PENDING_ARCHIVE_HOURS):
                    to_delete.append(cid)
                    changed = True
            except Exception:
                to_delete.append(cid)
                changed = True
    for cid in to_delete:
        pending_map.pop(cid, None)
    return changed


def _public_pending(pending: Optional[dict]) -> Optional[dict]:
    if not isinstance(pending, dict):
        return None
    price_rp = int(pending.get("price_rp", 0))
    tax_rp = int(pending.get("tax_rp", 0))
    total_paid_rp = int(pending.get("total_paid_rp", price_rp + tax_rp))
    merchant_amount_rp = int(pending.get("merchant_amount_rp", price_rp))
    return {
        "checkout_id": pending.get("checkout_id"),
        "bank_intent_id": pending.get("bank_intent_id"),
        "username": pending.get("username"),
        "plan_tier": pending.get("plan_tier"),
        "duration_days": int(pending.get("duration_days", 0)),
        "action": pending.get("action", "subscribe"),
        "price_rp": price_rp,
        "tax_pct": float(pending.get("tax_pct", 0.0)),
        "tax_rp": tax_rp,
        "total_paid_rp": total_paid_rp,
        "merchant_amount_rp": merchant_amount_rp,
        "net_merchant_rp": merchant_amount_rp,
        "bonus_credits": int(pending.get("bonus_credits", 0)),
        "card_last4": pending.get("card_last4", "0000"),
        "payer_tier": pending.get("payer_tier", "regular"),
        "payer_tier_label": pending.get("payer_tier_label", "Regular"),
        "estimated_cashback_rate_pct": float(pending.get("estimated_cashback_rate_pct", 0.0)),
        "estimated_cashback_rp": int(pending.get("estimated_cashback_rp", 0)),
        "attempts_left": int(pending.get("attempts_left", 0)),
        "created_at": pending.get("created_at"),
        "expires_at": pending.get("expires_at"),
        "status": pending.get("status", "pending"),
    }


def validate_merchant_bank_account(identifier: str) -> dict:
    """Wrapper validasi rekening bank merchant melalui gateway Celeste Bank."""
    return gateway_validate_merchant_account(identifier)


def get_merchant_gateway_status() -> dict:
    """Status koneksi gateway Celeste Bank & tarif pajak aktif untuk UI /app."""
    merchant_id = get_merchant_bank_account()
    tax_info = gateway_get_tax_info()
    merchant_check = gateway_validate_merchant_account(merchant_id)
    ready = bool(merchant_id) and bool(merchant_check.get("valid"))
    return {
        "ready": ready,
        "merchant_identifier": merchant_id,
        "merchant_username": merchant_check.get("username", ""),
        "merchant_account_number": merchant_check.get("account_number", ""),
        "merchant_display_name": merchant_check.get("display_name", ""),
        "merchant_blocked": bool(merchant_check.get("blocked", False)),
        "reason": merchant_check.get("reason", ""),
        "subscription_tax_pct": float(tax_info.get("subscription_tax_pct", 11.0)),
        "transfer_fee_rp": int(tax_info.get("transfer_fee_rp", 2500)),
        "transfer_tax_pct": float(tax_info.get("transfer_tax_pct", 0.0)),
        "cashback_rate_pct": dict(tax_info.get("cashback_rate_pct", {"regular": 0.0, "premium": 1.0, "priority": 2.0})),
    }


def get_pending_checkout(username: str) -> Optional[dict]:
    uname = (username or "").strip().lower()
    with _app_billing_lock:
        data = _load_unlocked()
        if _cleanup_pending_unlocked(data):
            _save_unlocked(data)
        active = [
            p for p in data["pending_checkouts"].values()
            if isinstance(p, dict) and p.get("username") == uname and p.get("status") == "pending"
        ]
        if not active:
            return None
        active.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return _public_pending(active[0])


def _finalize_subscription_activation(
    username: str,
    checkout_id: str,
    plan_tier: str,
    duration_days: int,
    bonus_credits: int,
    payment_record: dict,
) -> Tuple[bool, str, Optional[dict]]:
    """Aktivasi tier, kuota harian, bonus 30 hari; bila gagal otomatis refund 3-arah via gateway."""
    payment_id = str(payment_record.get("payment_id", ""))
    base_rp = int(payment_record.get("base_amount_rp", payment_record.get("net_merchant_rp", payment_record.get("gross_amount_rp", 0))))
    tax_pct = float(payment_record.get("tax_pct", 0.0))
    tax_rp = int(payment_record.get("tax_rp", 0))
    total_paid_rp = int(payment_record.get("total_charged_rp", payment_record.get("gross_amount_rp", base_rp + tax_rp)))
    card_last4 = str(payment_record.get("card_last4", "0000"))
    payer_tier = str(payment_record.get("payer_tier", "regular"))
    cb_rate_pct = float(payment_record.get("cashback_rate_pct", 0.0))
    cb_rp = int(payment_record.get("cashback_rp", 0))

    sub_res = None
    daily_res = None
    bonus_granted = 0
    try:
        sub_res = activate_subscription_tier(username, plan_tier, duration_days)
        daily_res = adjust_daily_for_tier_change(username, sub_res["old_tier"], plan_tier)
        if bonus_credits > 0:
            grant_bonus_credits(username, bonus_credits, tier=plan_tier)
            bonus_granted = bonus_credits
    except Exception as e:
        if sub_res is not None:
            restore_user_tier_state(username, sub_res["old_tier"], sub_res["previous_expires_at"])
        if daily_res is not None:
            restore_daily_balance(
                username,
                daily_res["prev_daily_balance"],
                tier=(sub_res["old_tier"] if sub_res else "free"),
            )
        if bonus_granted > 0:
            revoke_bonus_credits(
                username,
                bonus_granted,
                tier=(sub_res["old_tier"] if sub_res else "free"),
            )
        gateway_refund_payment(payment_id, reason=f"Aktivasi {checkout_id} gagal")
        with _app_billing_lock:
            data = _load_unlocked()
            pending = data["pending_checkouts"].get(checkout_id)
            if isinstance(pending, dict):
                pending["status"] = "failed"
            _save_unlocked(data)
        return False, f"Pembayaran dibatalkan & dana dikembalikan melalui Celeste Bank karena kendala aktivasi: {e}", None

    now = datetime.now()
    invoice = {
        "invoice_id": f"INV-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}",
        "checkout_id": checkout_id,
        "bank_payment_id": payment_id,
        "time": now.isoformat(timespec="seconds"),
        "username": username,
        "plan_tier": plan_tier,
        "duration_days": duration_days,
        "action": sub_res["action"],
        "base_amount_rp": base_rp,
        "tax_pct": tax_pct,
        "tax_rp": tax_rp,
        "total_paid_rp": total_paid_rp,
        "amount_rp": base_rp,
        "net_merchant_rp": base_rp,
        "bonus_credits": bonus_credits,
        "card_last4": card_last4,
        "payer_tier": payer_tier,
        "cashback_rate_pct": cb_rate_pct,
        "cashback_rp": cb_rp,
        "expires_at": sub_res["new_expires_at"],
        "status": "LUNAS",
    }

    with _app_billing_lock:
        data = _load_unlocked()
        data["invoices"].insert(0, invoice)
        data["invoices"] = data["invoices"][:MAX_INVOICES]
        _save_unlocked(data)

    bonus_note = f" + bonus sekali pakai **{bonus_credits} kredit**" if bonus_credits > 0 else ""
    cb_note = (
        f" • Cashback **{payer_tier.title()} {cb_rate_pct:g}% (+{format_rupiah(cb_rp)})** otomatis masuk ke rekening Celeste Bank"
        if cb_rp > 0
        else ""
    )
    return (
        True,
        f"Pembayaran **LUNAS** (`{invoice['invoice_id']}` / Bank `{payment_id}`)! "
        f"Paket **{plan_tier.upper()} ({duration_days} hari)** aktif sampai **{sub_res['new_expires_at'][:10]}**{bonus_note}{cb_note}.",
        invoice,
    )


def initiate_subscription_checkout(
    session_token: Optional[str],
    plan_tier: str,
    duration_days: int,
    card_number: str,
    expiry: str,
    cvv: str,
) -> Tuple[bool, str, Optional[dict], Optional[dict]]:
    """
    Langkah 1 Checkout melalui gateway Celeste Bank:
    - Wajib merchant_bank_account sudah ditautkan & tidak diblokir.
    - Pemilik kartu dicari independen dari username /app.
    - Pajak transaksi dihitung tax-exclusive oleh Celeste Bank (ditanggung pembeli, masuk Kas Bank;
      Admin /app menerima 100% harga paket penuh).
    """
    user = require_session(session_token)
    username = user["username"]

    try:
        quote = get_plan_quote(plan_tier, duration_days)
    except (TypeError, ValueError) as e:
        return False, str(e), None, None

    ok_plan, plan_msg, _ = can_purchase_plan(username, quote["tier"], quote["duration_days"])
    if not ok_plan:
        return False, plan_msg, None, None
    action = plan_msg

    merchant_id = get_merchant_bank_account()
    if not merchant_id:
        return (
            False,
            "Pembayaran belum tersedia: Admin /app belum menautkan rekening tujuan Celeste Bank di Panel Admin.",
            None,
            None,
        )

    require_otp = is_checkout_otp_required()
    price_rp = int(quote["price_rp"])
    bonus_credits = int(quote["bonus_credits"])
    checkout_id = f"CHK-{secrets.token_hex(4).upper()}"
    description = f"AI Studio {quote['tier'].upper()} ({quote['duration_days']} Hari) • {checkout_id}"

    ok_gw, gw_msg, intent, payment_record = gateway_initiate_payment(
        card_number=card_number,
        expiry=expiry,
        cvv=cvv,
        base_amount_rp=price_rp,
        merchant_identifier=merchant_id,
        description=description,
        require_otp=require_otp,
    )
    if not ok_gw:
        return False, gw_msg, None, None

    if require_otp and intent is not None:
        now = datetime.now()
        old_intent_ids = []
        with _app_billing_lock:
            data = _load_unlocked()
            _cleanup_pending_unlocked(data)
            for prev in data["pending_checkouts"].values():
                if isinstance(prev, dict) and prev.get("username") == username and prev.get("status") == "pending":
                    prev["status"] = "cancelled"
                    if prev.get("bank_intent_id"):
                        old_intent_ids.append(prev["bank_intent_id"])

            pending = {
                "checkout_id": checkout_id,
                "bank_intent_id": intent["intent_id"],
                "username": username,
                "plan_tier": quote["tier"],
                "duration_days": quote["duration_days"],
                "action": action,
                "price_rp": price_rp,
                "tax_pct": float(intent.get("tax_pct", 0.0)),
                "tax_rp": int(intent.get("tax_rp", 0)),
                "total_paid_rp": int(intent.get("total_charged_rp", price_rp + int(intent.get("tax_rp", 0)))),
                "merchant_amount_rp": int(intent.get("merchant_amount_rp", price_rp)),
                "net_merchant_rp": int(intent.get("merchant_amount_rp", price_rp)),
                "bonus_credits": bonus_credits,
                "card_last4": str(intent.get("card_last4", "0000")),
                "payer_tier": str(intent.get("payer_tier", "regular")),
                "payer_tier_label": str(intent.get("payer_tier_label", "Regular")),
                "estimated_cashback_rate_pct": float(intent.get("estimated_cashback_rate_pct", 0.0)),
                "estimated_cashback_rp": int(intent.get("estimated_cashback_rp", 0)),
                "attempts_left": int(intent.get("attempts_left", 3)),
                "created_at": now.isoformat(timespec="seconds"),
                "expires_at": intent.get("expires_at"),
                "status": "pending",
            }
            data["pending_checkouts"][checkout_id] = pending
            _save_unlocked(data)
            public_info = _public_pending(pending)

        for old_iid in old_intent_ids:
            if old_iid != intent["intent_id"]:
                gateway_cancel_payment(old_iid)

        return (
            True,
            f"{gw_msg} (ID Checkout: `{checkout_id}`).",
            public_info,
            None,
        )

    if payment_record is None:
        return False, "Respons payment gateway tidak lengkap.", None, None

    ok_act, act_msg, invoice = _finalize_subscription_activation(
        username=username,
        checkout_id=checkout_id,
        plan_tier=quote["tier"],
        duration_days=quote["duration_days"],
        bonus_credits=bonus_credits,
        payment_record=payment_record,
    )
    if not ok_act:
        return False, act_msg, None, None
    return True, act_msg, None, invoice


def cancel_subscription_checkout(session_token: Optional[str], checkout_id: str) -> Tuple[bool, str]:
    user = require_session(session_token)
    username = user["username"]
    cid = (checkout_id or "").strip()
    if not cid:
        return False, "Tidak ada transaksi pending yang dipilih."

    bank_intent_id = ""
    with _app_billing_lock:
        data = _load_unlocked()
        pending = data["pending_checkouts"].get(cid)
        if not isinstance(pending, dict) or pending.get("username") != username:
            return False, "Transaksi checkout tidak ditemukan."
        if pending.get("status") != "pending":
            return False, f"Transaksi sudah berstatus '{pending.get('status')}'."
        pending["status"] = "cancelled"
        bank_intent_id = str(pending.get("bank_intent_id") or "")
        _save_unlocked(data)

    if bank_intent_id:
        gateway_cancel_payment(bank_intent_id)

    return True, f"Checkout `{cid}` dibatalkan. Saldo belum dipotong."


def confirm_subscription_checkout(
    session_token: Optional[str],
    checkout_id: str,
    otp_code: str,
) -> Tuple[bool, str, Optional[dict]]:
    """Langkah 2 Checkout: konfirmasi OTP ke gateway Celeste Bank & aktifkan paket."""
    user = require_session(session_token)
    username = user["username"]
    cid = (checkout_id or "").strip()
    otp_clean = re.sub(r"\s+", "", otp_code or "")

    if not cid:
        return False, "Tidak ada transaksi pending. Mulai checkout dari langkah 1 dulu.", None
    if not otp_clean.isdigit() or len(otp_clean) != 6:
        return False, "Kode OTP harus berupa 6 digit angka.", None

    with _app_billing_lock:
        data = _load_unlocked()
        _cleanup_pending_unlocked(data)
        pending = data["pending_checkouts"].get(cid)
        if not isinstance(pending, dict) or pending.get("username") != username:
            return False, "Transaksi checkout tidak ditemukan.", None
        if pending.get("status") != "pending":
            return False, f"Transaksi tidak lagi aktif (status: {pending.get('status')}).", None
        bank_intent_id = str(pending.get("bank_intent_id") or "")
        plan_tier = str(pending["plan_tier"])
        duration_days = int(pending["duration_days"])
        bonus_credits = int(pending["bonus_credits"])

    ok_plan, plan_msg, _ = can_purchase_plan(username, plan_tier, duration_days)
    if not ok_plan:
        return False, f"Checkout tidak dapat dilanjutkan: {plan_msg}", None

    ok_gw, gw_msg, payment_record = gateway_confirm_payment(bank_intent_id, otp_clean)
    if not ok_gw:
        with _app_billing_lock:
            data = _load_unlocked()
            p = data["pending_checkouts"].get(cid)
            if isinstance(p, dict) and p.get("status") == "pending":
                lower_msg = gw_msg.lower()
                if "sisa percobaan" in lower_msg:
                    m = re.search(r"(\d+)", gw_msg)
                    if m:
                        p["attempts_left"] = int(m.group(1))
                    else:
                        p["attempts_left"] = max(0, int(p.get("attempts_left", 1)) - 1)
                else:
                    p["status"] = "failed"
            _save_unlocked(data)
        return False, gw_msg, None

    with _app_billing_lock:
        data = _load_unlocked()
        p = data["pending_checkouts"].get(cid)
        if isinstance(p, dict):
            p["status"] = "completed"
        _save_unlocked(data)

    return _finalize_subscription_activation(
        username=username,
        checkout_id=cid,
        plan_tier=plan_tier,
        duration_days=duration_days,
        bonus_credits=bonus_credits,
        payment_record=payment_record or {},
    )


def list_user_invoices(session_token: Optional[str]) -> List[dict]:
    user = require_session(session_token)
    username = user["username"]
    with _app_billing_lock:
        data = _load_unlocked()
        return [
            dict(inv)
            for inv in data.get("invoices", [])
            if isinstance(inv, dict) and inv.get("username") == username
        ]


def list_all_invoices_for_admin(session_token: Optional[str]) -> dict:
    admin = require_session(session_token)
    if admin["role"] != "admin":
        raise PermissionError("Akses ditolak: khusus Admin.")

    with _app_billing_lock:
        data = _load_unlocked()
        invoices = [dict(inv) for inv in data.get("invoices", []) if isinstance(inv, dict)]

    lunas = [i for i in invoices if i.get("status") == "LUNAS"]
    total_revenue = 0
    total_tax = 0
    total_buyer_paid = 0
    by_tier: Dict[str, int] = {}
    for inv in lunas:
        base_amt = int(inv.get("base_amount_rp", inv.get("net_merchant_rp", inv.get("amount_rp", 0))))
        tax_amt = int(inv.get("tax_rp", 0))
        buyer_paid = int(inv.get("total_paid_rp", inv.get("amount_rp", base_amt + tax_amt)))
        total_revenue += base_amt
        total_tax += tax_amt
        total_buyer_paid += buyer_paid
        t = str(inv.get("plan_tier", "")).upper()
        by_tier[t] = by_tier.get(t, 0) + base_amt

    return {
        "invoices": invoices,
        "total_invoices": len(invoices),
        "total_revenue_rp": total_revenue,
        "total_tax_rp": total_tax,
        "total_buyer_paid_rp": total_buyer_paid,
        "total_net_revenue_rp": total_revenue,
        "by_tier": by_tier,
    }
