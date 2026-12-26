"""
billing.py: Modul billing merchant AI Studio (/app).
- Tidak mengelola saldo, kartu, OTP, atau buku besar bank secara langsung.
- Seluruh pembayaran langganan diproses melalui payment gateway pihak ketiga (bank_service.py).
- Menyimpan state checkout pending & riwayat invoice merchant di app_billing.json.
"""
import logging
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
    get_user_record,
    is_trial_account_eligible,
    require_session,
    restore_user_tier_state,
)
from bank_service import (
    BANK_GATEWAY_UNAVAILABLE_MSG,
    format_rupiah,
    gateway_cancel_payment,
    gateway_confirm_payment,
    gateway_get_tax_info,
    gateway_initiate_payment,
    gateway_refund_payment,
    gateway_validate_merchant_account,
    is_bank_gateway_available,
)
from config import DATA_FOLDER
from file_lock import DynamicCrossProcessRLock, write_json_atomic
from credit_system import (
    adjust_daily_for_tier_change,
    grant_bonus_credits,
    restore_daily_balance,
    revoke_bonus_credits,
)
from settings_store import (
    get_merchant_bank_account,
    get_plan_quote,
    get_settings,
)

_logger = logging.getLogger(__name__)

APP_BILLING_PATH = os.path.join(DATA_FOLDER, "app_billing.json")
_app_billing_lock = DynamicCrossProcessRLock(lambda: APP_BILLING_PATH + ".lock")
_checkout_lock = DynamicCrossProcessRLock(lambda: APP_BILLING_PATH + ".checkout.lock")
_checkout_guard_lock = threading.Lock()
_in_flight_checkouts: set = set()
MAX_CHECKOUT_IDEMPOTENCY = 500
DIRECT_CHECKOUT_DEDUP_SECONDS = 3.0
PENDING_ARCHIVE_HOURS = 24


def _empty_store() -> dict:
    return {
        "version": 1,
        "pending_checkouts": {},
        "invoices": [],
        "checkout_idempotency": {},
        "trial_settlements": {},
    }


def _save_unlocked(data: dict) -> None:
    write_json_atomic(APP_BILLING_PATH, data)


def _load_unlocked() -> dict:
    if not os.path.exists(APP_BILLING_PATH):
        data = _empty_store()
        _save_unlocked(data)
        return data
    with open(APP_BILLING_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("invoices", []), list):
        raise ValueError("Data billing tidak valid.")
    data.setdefault("invoices", [])
    if not isinstance(data.get("pending_checkouts"), dict):
        data["pending_checkouts"] = {}
    if not isinstance(data.get("checkout_idempotency"), dict):
        data["checkout_idempotency"] = {}
    if not isinstance(data.setdefault("trial_settlements", {}), dict):
        raise ValueError("Data settlement Trial tidak valid.")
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
        "is_trial": bool(pending.get("is_trial", False)),
        "price_rp": price_rp,
        "original_price_rp": int(pending.get("original_price_rp", price_rp)),
        "discount_amount_rp": int(pending.get("discount_amount_rp", 0)),
        "discount_badge": str(pending.get("discount_badge", "")),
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


TRIAL_UNAVAILABLE = "Trial tidak tersedia untuk akun ini."


def _trial_eligible(username: str) -> bool:
    if not is_trial_account_eligible(get_user_record(username)):
        return False
    with _app_billing_lock:
        data = _load_unlocked()
        return username not in data["trial_settlements"] and not any(
            isinstance(invoice, dict)
            and invoice.get("username") == username
            and invoice.get("status") == "LUNAS"
            for invoice in data["invoices"]
        )


def _mark_trial_settlement(username: str, checkout_id: str, bank_intent_id: str = "") -> None:
    with _app_billing_lock:
        data = _load_unlocked()
        data["trial_settlements"][username] = {
            "checkout_id": checkout_id,
            "bank_intent_id": bank_intent_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_unlocked(data)


def _clear_trial_settlement(username: str) -> None:
    with _app_billing_lock:
        data = _load_unlocked()
        data["trial_settlements"].pop(username, None)
        _save_unlocked(data)


def get_trial_quote(session_token: Optional[str]) -> Optional[dict]:
    user = require_session(session_token)
    try:
        quote = get_plan_quote("pro", 7, trial=True)
        if _trial_eligible(user["username"]):
            allowed, _, _ = can_purchase_plan(user["username"], "pro", quote["duration_days"], trial=True)
            if allowed:
                return quote
    except (OSError, ValueError):
        _logger.debug("Penawaran Trial tidak tersedia", exc_info=True)
    return None


def _finalize_subscription_activation(
    username: str,
    checkout_id: str,
    plan_tier: str,
    duration_days: int,
    bonus_credits: int,
    payment_record: dict,
    original_price_rp: Optional[int] = None,
    discount_amount_rp: int = 0,
    discount_badge: str = "",
    trial: bool = False,
    scoped_idem: str = "",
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
        sub_res = activate_subscription_tier(username, plan_tier, duration_days, trial=trial)
        daily_res = adjust_daily_for_tier_change(username, sub_res["old_tier"], plan_tier)
        if bonus_credits > 0:
            grant_bonus_credits(username, bonus_credits, tier=plan_tier)
            bonus_granted = bonus_credits
        now = datetime.now()
        invoice = {
            "invoice_id": f"INV-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}",
            "checkout_id": checkout_id,
            "bank_payment_id": payment_id,
            "time": now.isoformat(timespec="seconds"),
            "username": username,
            "plan_tier": plan_tier,
            "duration_days": duration_days,
            "is_trial": trial,
            "action": sub_res["action"],
            "base_amount_rp": base_rp,
            "original_price_rp": int(original_price_rp) if original_price_rp is not None else base_rp,
            "discount_amount_rp": max(0, int(discount_amount_rp or 0)),
            "discount_badge": str(discount_badge or ""),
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

        bonus_note = f" + bonus sekali pakai **{bonus_credits} kredit**" if bonus_credits > 0 else ""
        cb_note = (
            f" • Cashback **{payer_tier.title()} {cb_rate_pct:g}% (+{format_rupiah(cb_rp)})** otomatis masuk ke rekening Celeste Bank"
            if cb_rp > 0
            else ""
        )
        message = (
            f"Pembayaran **LUNAS** (`{invoice['invoice_id']}` / Bank `{payment_id}`)! "
            f"Paket **{plan_tier.upper()} ({duration_days} hari)** aktif sampai **{sub_res['new_expires_at'][:10]}**{bonus_note}{cb_note}."
        )
        with _app_billing_lock:
            data = _load_unlocked()
            data["invoices"].insert(0, invoice)
            if trial:
                data["trial_settlements"].pop(username, None)
            pending = data["pending_checkouts"].get(checkout_id)
            if isinstance(pending, dict):
                pending["status"] = "completed"
            if scoped_idem:
                idem = data["checkout_idempotency"]
                idem[scoped_idem] = {"message": message, "invoice": invoice}
                if len(idem) > MAX_CHECKOUT_IDEMPOTENCY:
                    del idem[next(iter(idem))]
            _save_unlocked(data)
        return True, message, invoice
    except Exception:
        _logger.exception("Gagal mengaktifkan langganan")
        if sub_res is not None:
            restore_user_tier_state(
                username, sub_res["old_tier"], sub_res["previous_expires_at"],
                previous_history=sub_res["previous_history"],
            )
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
        ok_ref, ref_msg = gateway_refund_payment(payment_id, reason=f"Aktivasi {checkout_id} gagal")
        with _app_billing_lock:
            data = _load_unlocked()
            pending = data["pending_checkouts"].get(checkout_id)
            if isinstance(pending, dict):
                pending["status"] = "failed" if ok_ref else "refund_reconciliation"
            _save_unlocked(data)
        if trial and ok_ref:
            _clear_trial_settlement(username)
        if not ok_ref:
            _logger.warning("Pengembalian dana setelah aktivasi gagal perlu diperiksa: %s", ref_msg)
            return False, "Aktivasi gagal. Pengembalian dana sedang diperiksa oleh Admin Bank.", None
        return False, "Aktivasi gagal. Pembayaran dibatalkan dan dana dikembalikan melalui Celeste Bank.", None


def initiate_subscription_checkout(
    session_token: Optional[str],
    plan_tier: str,
    duration_days: int,
    card_number: str,
    expiry: str,
    cvv: str,
    idempotency_key: Optional[str] = None,
    *, trial: bool = False,
) -> Tuple[bool, str, Optional[dict], Optional[dict]]:
    """
    Langkah 1 Checkout melalui gateway Celeste Bank:
    - Wajib merchant_bank_account sudah ditautkan & tidak diblokir.
    - Pemilik kartu dicari independen dari username /app.
    - Pajak transaksi dihitung tax-exclusive oleh Celeste Bank (ditanggung pembeli, masuk Kas Bank;
      Admin /app menerima 100% harga paket penuh).
    - Dilindungi per-user in-flight guard non-blocking, idempotency_key opsional, dan deduplikasi
      cepat untuk mencegah double-charge / double-bonus saat mode non-OTP.
    """
    user = require_session(session_token)
    username = user["username"]

    with _checkout_guard_lock:
        if username in _in_flight_checkouts:
            return (
                False,
                "Proses checkout sebelumnya masih berlangsung. Mohon tunggu hingga selesai sebelum mencoba lagi.",
                None,
                None,
            )
        _in_flight_checkouts.add(username)

    try:
        if not is_bank_gateway_available():
            return False, BANK_GATEWAY_UNAVAILABLE_MSG, None, None
        with _checkout_lock:
            require_session(session_token)
            settings = get_settings()
            clean_idem = str(idempotency_key or "").strip()[:80]
            scoped_idem = f"{username}:{clean_idem}" if clean_idem else ""
            if scoped_idem:
                with _app_billing_lock:
                    cached = _load_unlocked()["checkout_idempotency"].get(scoped_idem)
                if isinstance(cached, dict) and isinstance(cached.get("invoice"), dict):
                    msg = str(cached.get("message", "Pembayaran sudah diproses."))
                    return True, msg, None, cached["invoice"]

            if trial and (str(plan_tier).strip().lower() != "pro" or not _trial_eligible(username)):
                return False, TRIAL_UNAVAILABLE, None, None
            try:
                quote = get_plan_quote(plan_tier, duration_days, trial=trial, settings=settings)
            except (TypeError, ValueError):
                msg = TRIAL_UNAVAILABLE if trial else "Penawaran paket tidak dapat dimuat."
                return False, msg, None, None

            ok_plan, plan_msg, _ = can_purchase_plan(username, quote["tier"], quote["duration_days"], trial=trial)
            if not ok_plan:
                return False, plan_msg, None, None
            action = plan_msg

            merchant_id = settings["merchant_bank_account"]
            if not merchant_id:
                return (
                    False,
                    "Pembayaran belum tersedia: Admin /app belum menautkan rekening tujuan Celeste Bank di Panel Admin.",
                    None,
                    None,
                )

            require_otp = settings["checkout_require_otp"]
            if not require_otp and not scoped_idem:
                now_check = datetime.now()
                with _app_billing_lock:
                    data = _load_unlocked()
                    for inv in data.get("invoices", []):
                        if not isinstance(inv, dict):
                            continue
                        if (
                            inv.get("status") == "LUNAS"
                            and inv.get("username") == username
                            and inv.get("plan_tier") == quote["tier"]
                            and bool(inv.get("is_trial", False)) == trial
                            and int(inv.get("duration_days", 0)) == quote["duration_days"]
                        ):
                            try:
                                inv_dt = datetime.fromisoformat(str(inv.get("time", "")))
                                if abs((now_check - inv_dt).total_seconds()) < DIRECT_CHECKOUT_DEDUP_SECONDS:
                                    return (
                                        False,
                                        "Pembayaran paket ini baru saja diproses beberapa detik lalu. "
                                        "Periksa riwayat invoice Anda sebelum mencoba lagi.",
                                        None,
                                        None,
                                    )
                            except Exception:
                                pass

            price_rp = int(quote["price_rp"])
            orig_price_rp = int(quote.get("original_price_rp", price_rp))
            disc_amt_rp = int(quote.get("discount_amount_rp", 0))
            disc_badge = str(quote.get("discount_badge", ""))
            bonus_credits = int(quote["bonus_credits"])
            checkout_id = f"CHK-{secrets.token_hex(4).upper()}"
            description = f"AI Studio {quote['tier'].upper()} ({quote['duration_days']} Hari) • {checkout_id}"

            if trial and not require_otp:
                _mark_trial_settlement(username, checkout_id)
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
                if trial and not require_otp:
                    _clear_trial_settlement(username)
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
                        "is_trial": trial,
                        "price_rp": price_rp,
                        "original_price_rp": orig_price_rp,
                        "discount_amount_rp": disc_amt_rp,
                        "discount_badge": disc_badge,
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
                original_price_rp=orig_price_rp,
                discount_amount_rp=disc_amt_rp,
                discount_badge=disc_badge,
                trial=trial,
                scoped_idem=scoped_idem,
            )
            if not ok_act:
                return False, act_msg, None, None

            return True, act_msg, None, invoice
    except Exception:
        _logger.exception("Checkout langganan gagal")
        message = "Checkout tidak dapat diproses. Periksa riwayat pembayaran sebelum mencoba lagi."
        return False, message, None, None
    finally:
        with _checkout_guard_lock:
            _in_flight_checkouts.discard(username)


def cancel_subscription_checkout(session_token: Optional[str], checkout_id: str) -> Tuple[bool, str]:
    user = require_session(session_token)
    username = user["username"]
    cid = (checkout_id or "").strip()
    if not cid:
        return False, "Tidak ada transaksi pending yang dipilih."
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG
    with _checkout_lock:
        require_session(session_token)
        return _cancel_pending_checkout(username, cid)


def _cancel_pending_checkout(username: str, cid: str) -> Tuple[bool, str]:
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

    with _checkout_guard_lock:
        if username in _in_flight_checkouts:
            return False, "Proses checkout sebelumnya masih berlangsung. Mohon tunggu hingga selesai sebelum mencoba lagi.", None
        _in_flight_checkouts.add(username)

    try:
        if not is_bank_gateway_available():
            return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
        with _checkout_lock:
            require_session(session_token)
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
                trial = pending.get("is_trial", False)
                bonus_credits = int(pending["bonus_credits"])
                orig_price_rp = int(pending.get("original_price_rp", pending.get("price_rp", 0)))
                disc_amt_rp = int(pending.get("discount_amount_rp", 0))
                disc_badge = str(pending.get("discount_badge", ""))

            if trial:
                quote = get_trial_quote(session_token)
                if (quote is None or quote["duration_days"] != duration_days
                        or quote["price_rp"] != pending["price_rp"]):
                    _cancel_pending_checkout(username, cid)
                    return False, "Penawaran Trial tidak lagi tersedia. Mulai checkout baru.", None

            ok_plan, plan_msg, _ = can_purchase_plan(username, plan_tier, duration_days, trial=trial)
            if not ok_plan:
                return False, f"Checkout tidak dapat dilanjutkan: {plan_msg}", None

            if trial:
                _mark_trial_settlement(username, cid, bank_intent_id)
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
                    if trial:
                        data["trial_settlements"].pop(username, None)
                    _save_unlocked(data)
                return False, gw_msg, None

            if payment_record is None:
                return False, "Respons payment gateway tidak lengkap.", None
            return _finalize_subscription_activation(
                username=username,
                checkout_id=cid,
                plan_tier=plan_tier,
                duration_days=duration_days,
                bonus_credits=bonus_credits,
                payment_record=payment_record,
                original_price_rp=orig_price_rp,
                discount_amount_rp=disc_amt_rp,
                discount_badge=disc_badge,
                trial=trial,
            )
    except Exception:
        _logger.exception("Checkout langganan gagal")
        message = "Checkout tidak dapat diproses. Periksa riwayat pembayaran sebelum mencoba lagi."
        return False, message, None
    finally:
        with _checkout_guard_lock:
            _in_flight_checkouts.discard(username)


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
