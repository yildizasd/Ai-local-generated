"""work_office_payroll.py: Tahap 2 Payroll /work/office (system_accounts, PAYROLL_SALARY, PAYROLL_TAX, & Gate Freeze ganda).

Prinsip & jaminan akuntansi:
- Menggunakan namespace terpisah `ledger["system_accounts"]` di `bank_ledger.json`:
  - `company_cash` (>= 0): sumber dana pembayaran gaji.
  - `issuance_account` (<= 0): akun kontra penerbitan dana kas perusahaan.
- Konservasi total selalu Δ = 0:
  `sum(user_balances) + treasury + company_cash + issuance_account == konstan`.
- Gate Freeze ganda wajib dijalankan SEBELUM mengambil lock:
  `work_service.is_work_portal_available()` AND `bank_service.is_bank_gateway_available()`.
- Urutan lock wajib: `.bank.lock` -> `.work.lock` -> `work_office.json.lock` (dilepas terbalik via ExitStack).
- Semua tanggal harian/bulanan & timestamp audit memakai WIB (UTC+7).
- Pembayaran gaji idempoten per `shift_id` dengan kunci `payroll:{shift_id}` di `ledger["payroll_idempotency"]`.
"""

from __future__ import annotations

import calendar
from contextlib import ExitStack
from datetime import datetime
import os
from typing import Any, Dict, Mapping, Optional, Tuple

import bank_service
from file_lock import get_process_file_lock, write_bytes_atomic
import work_office_service as wos
import work_service


# ═══════════════════════════════════════════════════════════════
# KONSTANTA & EXCEPTION
# ═══════════════════════════════════════════════════════════════

PAYROLL_SALARY_TX_TYPE = "PAYROLL_SALARY"
PAYROLL_TAX_TX_TYPE = "PAYROLL_TAX"
PAYROLL_DISBURSEMENT_TX_TYPE = "PAYROLL_DISBURSEMENT"
PAYROLL_TOPUP_TX_TYPE = "PAYROLL_COMPANY_TOPUP"

PAYROLL_FREEZE_MSG = (
    "Operasi payroll /work/office ditolak sementara karena Freeze Control Plane aktif "
    "atau koneksi IPC tidak tersedia."
)


class WorkOfficePayrollError(wos.WorkOfficeError):
    """Error dasar modul payroll /work/office."""


class WorkOfficeFreezeError(WorkOfficePayrollError):
    """Operasi ditolak fail-closed oleh gate Freeze ganda sebelum mengambil lock."""


WorkOfficeInsufficientCashError = wos.WorkOfficeInsufficientCashError


class WorkOfficePayrollIdempotencyError(WorkOfficePayrollError, wos.WorkOfficeStateError):
    """Pembayaran gaji untuk shift_id ini sudah pernah diproses."""


# ═══════════════════════════════════════════════════════════════
# PATH, LOCK & GATE FREEZE GANDA
# ═══════════════════════════════════════════════════════════════

def _resolve_paths(data_folder: Optional[os.PathLike | str] = None) -> Dict[str, str]:
    if data_folder is not None:
        base = os.path.abspath(str(data_folder))
        bank_ledger_path = os.path.join(base, "bank_ledger.json")
        bank_users_path = os.path.join(base, "bank_users.json")
        bank_dir = base
        office_path = wos._resolve_office_path(data_folder)
        office_lock_path = wos._resolve_lock_path(data_folder)
    else:
        bank_ledger_path = os.path.abspath(bank_service.BANK_LEDGER_PATH)
        bank_users_path = os.path.abspath(bank_service.BANK_USERS_PATH)
        bank_dir = os.path.dirname(bank_ledger_path) or os.path.abspath(bank_service.DATA_FOLDER)
        office_path = wos._resolve_office_path(None)
        office_lock_path = wos._resolve_lock_path(None)
    return {
        "bank_ledger_path": bank_ledger_path,
        "bank_users_path": bank_users_path,
        "bank_lock_path": os.path.join(bank_dir, ".bank.lock"),
        "work_lock_path": os.path.join(bank_dir, ".work.lock"),
        "office_path": office_path,
        "office_lock_path": office_lock_path,
    }


def check_payroll_freeze_gates() -> Tuple[bool, str]:
    """Periksa gate Freeze ganda (Work portal + Bank gateway) secara fail-closed."""
    try:
        work_ok = work_service.is_work_portal_available() is True
    except Exception:
        work_ok = False
    try:
        bank_ok = bank_service.is_bank_gateway_available() is True
    except Exception:
        bank_ok = False
    if not (work_ok and bank_ok):
        return False, PAYROLL_FREEZE_MSG
    return True, ""


def assert_payroll_gates_open() -> None:
    """Tolak fail-closed bila salah satu gate Freeze tertutup atau IPC putus."""
    ok, msg = check_payroll_freeze_gates()
    if not ok:
        raise WorkOfficeFreezeError(msg)


# ═══════════════════════════════════════════════════════════════
# UTILITAS PERHITUNGAN & KONSERVASI
# ═══════════════════════════════════════════════════════════════

def compute_system_conservation_total(ledger: Mapping[str, Any]) -> int:
    """Hitung total konservasi: sum(user_balances) + treasury + company_cash + issuance_account."""
    accounts = ledger.get("accounts")
    if not isinstance(accounts, Mapping):
        raise wos.WorkOfficeStorageError("Field accounts bank_ledger.json tidak valid.")
    treasury = ledger.get("treasury")
    if not isinstance(treasury, Mapping) or type(treasury.get("balance_rp")) is not int:
        raise wos.WorkOfficeStorageError("Field treasury bank_ledger.json tidak valid.")
    sa = ledger.get("system_accounts")
    if not isinstance(sa, Mapping):
        raise wos.WorkOfficeStorageError("Field system_accounts bank_ledger.json tidak valid.")
    cc = sa.get(bank_service.SYSTEM_ACCOUNT_COMPANY_CASH)
    iss = sa.get(bank_service.SYSTEM_ACCOUNT_ISSUANCE)
    if (
        not isinstance(cc, Mapping)
        or type(cc.get("balance_rp")) is not int
        or not isinstance(iss, Mapping)
        or type(iss.get("balance_rp")) is not int
    ):
        raise wos.WorkOfficeStorageError("Entri system_accounts tidak valid.")

    user_sum = 0
    for uname, acc in accounts.items():
        if not isinstance(acc, Mapping) or type(acc.get("balance_rp")) is not int:
            raise wos.WorkOfficeStorageError(f"Saldo akun nasabah '{uname}' tidak valid.")
        user_sum += int(acc["balance_rp"])

    return user_sum + int(treasury["balance_rp"]) + int(cc["balance_rp"]) + int(iss["balance_rp"])


def compute_monthly_company_cash_cap(
    office_config: Mapping[str, Any],
    *,
    employees: Optional[Mapping[str, Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Hitung batas kas perusahaan bulanan berdasarkan kalender WIB (28/29/30/31 hari).

    `cap = active_quota * max_active_tier_daily_salary * days_in_current_month_wib`
    """
    now_wib = wos._now_wib(now)
    _, days_in_month = calendar.monthrange(now_wib.year, now_wib.month)
    max_reg = wos._validate_strict_int(
        office_config.get("max_regular_quota"), "max_regular_quota", 0, wos.MAX_REGULAR_QUOTA_LIMIT
    )
    max_hrd = wos._validate_strict_int(
        office_config.get("max_hrd_quota"), "max_hrd_quota", 0, wos.MAX_HRD_QUOTA_LIMIT
    )
    active_quota = max_reg + max_hrd

    tiers = office_config.get("tiers")
    if not isinstance(tiers, Mapping) or not tiers:
        raise wos.WorkOfficeValidationError("Konfigurasi tiers tidak valid.")

    candidates = []
    for tid, tcfg in tiers.items():
        if not isinstance(tcfg, Mapping):
            continue
        group = tcfg.get("role_group")
        if (group == wos.ROLE_GROUP_REGULAR and max_reg > 0) or (
            group == wos.ROLE_GROUP_HRD and max_hrd > 0
        ):
            candidates.append(
                wos._validate_strict_int(
                    tcfg.get("daily_salary_rp"), f"{tid}.daily_salary_rp", 1, 1_000_000_000
                )
            )
    if isinstance(employees, Mapping):
        for wid, emp in employees.items():
            if not isinstance(emp, Mapping):
                continue
            if emp.get("status") not in wos.ACTIVE_EMPLOYMENT_STATUSES:
                continue
            sal = emp.get("daily_salary_rp")
            if type(sal) is int and sal > 0:
                candidates.append(sal)

    max_daily = max(candidates) if (active_quota > 0 and candidates) else 0
    cap_rp = active_quota * max_daily * days_in_month
    return {
        "month_wib": now_wib.strftime("%Y-%m"),
        "days_in_month_wib": days_in_month,
        "active_quota": active_quota,
        "max_active_tier_daily_salary_rp": max_daily,
        "cap_rp": cap_rp,
    }


def _read_file_bytes_if_exists(path: str) -> Optional[bytes]:
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def _restore_file_bytes(path: str, previous_bytes: Optional[bytes]) -> None:
    if previous_bytes is not None:
        write_bytes_atomic(path, previous_bytes)
    else:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


# ═══════════════════════════════════════════════════════════════
# API PUBLIK TAHAP 2
# ═══════════════════════════════════════════════════════════════

def get_company_cash_status(
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Ambil status saldo `company_cash`, `issuance_account`, dan batas bulan berjalan WIB."""
    paths = _resolve_paths(data_folder)
    now_wib = wos._now_wib(now)

    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(paths["bank_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["work_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["office_lock_path"]))

        state = wos._load_or_init_unlocked(paths["office_path"])
        cap_info = compute_monthly_company_cash_cap(
            state["config"], employees=state["employees"], now=now_wib
        )
        if not os.path.exists(paths["bank_ledger_path"]):
            company_cash_rp = 0
            issuance_rp = 0
        else:
            ledger = bank_service._load_ledger_unlocked(
                strict=True, ledger_path=paths["bank_ledger_path"]
            )
            sa = bank_service._ensure_system_accounts_unlocked(ledger, strict=True)
            company_cash_rp = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
            issuance_rp = int(sa[bank_service.SYSTEM_ACCOUNT_ISSUANCE]["balance_rp"])

        return {
            **cap_info,
            "company_cash_rp": company_cash_rp,
            "issuance_account_rp": issuance_rp,
            "shortfall_rp": max(0, cap_info["cap_rp"] - company_cash_rp),
        }


def check_company_cash_sufficient(
    required_rp: int,
    *,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Periksa apakah saldo `company_cash` mencukupi untuk nominal wajib tertentu."""
    req = wos._validate_strict_int(required_rp, "required_rp", 0, 10**15)
    paths = _resolve_paths(data_folder)
    with get_process_file_lock(paths["bank_lock_path"]):
        if not os.path.exists(paths["bank_ledger_path"]):
            company_cash_rp = 0
        else:
            ledger = bank_service._load_ledger_unlocked(
                strict=True, ledger_path=paths["bank_ledger_path"]
            )
            sa = bank_service._ensure_system_accounts_unlocked(ledger, strict=True)
            company_cash_rp = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
    return {
        "sufficient": company_cash_rp >= req,
        "company_cash_rp": company_cash_rp,
        "required_rp": req,
        "shortfall_rp": max(0, req - company_cash_rp),
    }


def topup_company_cash_to_cap(
    *,
    actor: str = "system",
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Top-up kas perusahaan ke batas bulan berjalan WIB secara idempoten (Δ = 0).

    - Gate Freeze ganda diperiksa SEBELUM mengambil lock.
    - Jika `company_cash < cap`:
      - `company_cash += (cap - company_cash)`
      - `issuance_account -= (cap - company_cash)`
    - Jika sudah di batas (`topup == 0`), tidak memodifikasi `bank_ledger.json`.
    - Mencatat audit log pada `work_office.json`.
    """
    act = wos._validate_text_identifier(actor, "actor", wos.MAX_ACTOR_LEN)
    now_wib = wos._now_wib(now)
    now_iso = wos._format_wib_iso(now_wib)

    # Gate Freeze ganda wajib sebelum mengambil lock apa pun.
    assert_payroll_gates_open()

    paths = _resolve_paths(data_folder)
    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(paths["bank_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["work_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["office_lock_path"]))

        state = wos._load_or_init_unlocked(paths["office_path"])
        cap_info = compute_monthly_company_cash_cap(
            state["config"], employees=state["employees"], now=now_wib
        )
        ledger_exists = os.path.exists(paths["bank_ledger_path"])
        ledger_before_bytes = _read_file_bytes_if_exists(paths["bank_ledger_path"])
        ledger = bank_service._load_ledger_unlocked(
            strict=ledger_exists, ledger_path=paths["bank_ledger_path"]
        )
        sa = bank_service._ensure_system_accounts_unlocked(ledger, strict=True)

        cc_before = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
        iss_before = int(sa[bank_service.SYSTEM_ACCOUNT_ISSUANCE]["balance_rp"])
        cap_rp = int(cap_info["cap_rp"])

        cc_tx_id: Optional[str] = None
        iss_tx_id: Optional[str] = None

        if cc_before < cap_rp:
            topup_rp = cap_rp - cc_before
            desc = (
                f"Top-up kas perusahaan {cap_info['month_wib']} "
                f"(cap {wos._fmt_rp(cap_rp)}, {cap_info['days_in_month_wib']} hari WIB)"
            )
            extra = {
                "month_wib": cap_info["month_wib"],
                "cap_rp": cap_rp,
                "days_in_month_wib": cap_info["days_in_month_wib"],
                "active_quota": cap_info["active_quota"],
                "max_active_tier_daily_salary_rp": cap_info["max_active_tier_daily_salary_rp"],
                "actor": act,
            }
            cc_tx = bank_service._append_system_account_mutation(
                ledger,
                bank_service.SYSTEM_ACCOUNT_COMPANY_CASH,
                PAYROLL_TOPUP_TX_TYPE,
                desc,
                topup_rp,
                timestamp_iso=now_iso,
                extra=extra,
            )
            iss_tx = bank_service._append_system_account_mutation(
                ledger,
                bank_service.SYSTEM_ACCOUNT_ISSUANCE,
                PAYROLL_TOPUP_TX_TYPE,
                f"Kontra penerbitan: {desc}",
                -topup_rp,
                timestamp_iso=now_iso,
                extra=extra,
            )
            cc_after = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
            iss_after = int(sa[bank_service.SYSTEM_ACCOUNT_ISSUANCE]["balance_rp"])
            if (cc_after - cc_before) + (iss_after - iss_before) != 0:
                raise WorkOfficePayrollError("Konservasi top-up kas perusahaan tidak seimbang (Δ != 0).")

            cc_tx_id = cc_tx["id"]
            iss_tx_id = iss_tx["id"]
            idempotent_noop = False

            bank_service._save_ledger_unlocked(ledger, ledger_path=paths["bank_ledger_path"])
            try:
                wos._append_audit(
                    state,
                    event="PAYROLL_COMPANY_CASH_TOPUP",
                    actor=act,
                    worker_id=None,
                    now_dt=now_wib,
                    details={
                        **cap_info,
                        "company_cash_before_rp": cc_before,
                        "company_cash_after_rp": cc_after,
                        "issuance_before_rp": iss_before,
                        "issuance_after_rp": iss_after,
                        "topup_rp": topup_rp,
                        "idempotent_noop": False,
                        "company_cash_tx_id": cc_tx_id,
                        "issuance_tx_id": iss_tx_id,
                    },
                )
                wos._save_unlocked(paths["office_path"], state)
            except Exception:
                _restore_file_bytes(paths["bank_ledger_path"], ledger_before_bytes)
                raise
        else:
            topup_rp = 0
            cc_after = cc_before
            iss_after = iss_before
            idempotent_noop = True
            wos._append_audit(
                state,
                event="PAYROLL_COMPANY_CASH_TOPUP",
                actor=act,
                worker_id=None,
                now_dt=now_wib,
                details={
                    **cap_info,
                    "company_cash_before_rp": cc_before,
                    "company_cash_after_rp": cc_after,
                    "issuance_before_rp": iss_before,
                    "issuance_after_rp": iss_after,
                    "topup_rp": 0,
                    "idempotent_noop": True,
                },
            )
            wos._save_unlocked(paths["office_path"], state)

        return {
            **cap_info,
            "company_cash_before_rp": cc_before,
            "company_cash_after_rp": cc_after,
            "issuance_before_rp": iss_before,
            "issuance_after_rp": iss_after,
            "topup_rp": topup_rp,
            "idempotent_noop": idempotent_noop,
            "company_cash_tx_id": cc_tx_id,
            "issuance_tx_id": iss_tx_id,
            "timestamp_wib": now_iso,
        }


def pay_completed_shift(
    shift_id: str,
    *,
    actor: str = "system",
    bank_username: Optional[str] = None,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Bayar gaji shift selesai secara atomik dengan idempotensi `payroll:{shift_id}`.

    - Gate Freeze ganda diperiksa SEBELUM mengambil lock.
    - Urutan lock: `.bank.lock` -> `.work.lock` -> `work_office.json.lock`.
    - Mutasi atomik (Δ = 0):
      - `company_cash -= gross_rp` (`PAYROLL_DISBURSEMENT`)
      - `employee.balance_rp += net_rp` (`PAYROLL_SALARY`)
      - `treasury.balance_rp += tax_rp` (`PAYROLL_TAX`, bila `tax_rp > 0`)
    - Memperbarui record shift di `work_office.json` menjadi `payout_status = "PAID"`.
    """
    sid = wos._validate_text_identifier(shift_id, "shift_id", 64)
    act = wos._validate_text_identifier(actor, "actor", wos.MAX_ACTOR_LEN)
    now_wib = wos._now_wib(now)
    now_iso = wos._format_wib_iso(now_wib)
    idempotency_key = f"payroll:{sid}"

    # Gate Freeze ganda wajib sebelum mengambil lock apa pun.
    assert_payroll_gates_open()

    paths = _resolve_paths(data_folder)
    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(paths["bank_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["work_lock_path"]))
        stack.enter_context(get_process_file_lock(paths["office_lock_path"]))

        state = wos._load_or_init_unlocked(paths["office_path"])
        shift = state["shifts"].get(sid)
        if not isinstance(shift, dict):
            raise wos.WorkOfficeStateError(f"Shift '{sid}' tidak ditemukan.")
        if shift.get("status") != wos.SHIFT_STATUS_COMPLETED:
            raise wos.WorkOfficeStateError(
                f"Shift '{sid}' belum selesai (status: '{shift.get('status')}')."
            )
        slip = shift.get("payroll_estimate")
        if not isinstance(slip, dict):
            raise wos.WorkOfficeStorageError(f"Slip payroll shift '{sid}' tidak valid.")

        if slip.get("payout_status") == wos.PAYOUT_STATUS_PAID:
            raise WorkOfficePayrollIdempotencyError(
                f"Payroll untuk shift '{sid}' ({idempotency_key}) sudah dibayarkan."
            )

        gross_rp = wos._validate_strict_int(slip.get("gross_rp"), "gross_rp", 1, 10**12)
        tax_rp = wos._validate_strict_int(slip.get("tax_rp"), "tax_rp", 0, gross_rp)
        net_rp = wos._validate_strict_int(slip.get("net_rp"), "net_rp", 0, gross_rp)
        if tax_rp + net_rp != gross_rp:
            raise wos.WorkOfficeStorageError(
                f"Nominal slip payroll tidak konsisten (tax {tax_rp} + net {net_rp} != gross {gross_rp})."
            )

        raw_target_user = bank_username if bank_username is not None else str(shift.get("worker_id", ""))
        target_bank_user = bank_service._normalize_username(raw_target_user)
        if not target_bank_user:
            raise wos.WorkOfficeValidationError("bank_username penerima gaji tidak valid.")

        users_data = bank_service._load_users_unlocked(strict=True, users_path=paths["bank_users_path"])
        user_rec = users_data.get("users", {}).get(target_bank_user)
        if not isinstance(user_rec, dict):
            raise WorkOfficePayrollError(f"Akun bank '{target_bank_user}' tidak ditemukan.")
        if user_rec.get("role") == "bank_admin":
            raise WorkOfficePayrollError("Akun bank_admin tidak dapat menerima payroll karyawan.")
        if user_rec.get("blocked"):
            raise WorkOfficePayrollError(f"Akun bank '{target_bank_user}' sedang diblokir.")

        ledger_before_bytes = _read_file_bytes_if_exists(paths["bank_ledger_path"])
        if ledger_before_bytes is None:
            raise wos.WorkOfficeStorageError("bank_ledger.json tidak ditemukan.")
        ledger = bank_service._load_ledger_unlocked(
            strict=True, ledger_path=paths["bank_ledger_path"]
        )
        sa = bank_service._ensure_system_accounts_unlocked(ledger, strict=True)
        idem_store = ledger.setdefault("payroll_idempotency", {})
        if not isinstance(idem_store, dict):
            raise wos.WorkOfficeStorageError("payroll_idempotency tidak valid.")

        if idempotency_key in idem_store:
            existing = idem_store[idempotency_key]
            if isinstance(existing, dict) and slip.get("payout_status") != wos.PAYOUT_STATUS_PAID:
                # Rekonsiliasi status shift bila ledger sudah terlanjur committed sebelumnya.
                wos.mark_shift_paid_unlocked(
                    state,
                    sid,
                    paid_at_wib=str(existing.get("paid_at_wib") or now_iso),
                    idempotency_key=idempotency_key,
                    bank_username=str(existing.get("bank_username") or target_bank_user),
                    company_cash_tx_id=str(existing.get("company_cash_tx_id") or ""),
                    salary_tx_id=str(existing.get("salary_tx_id") or ""),
                    tax_tx_id=existing.get("tax_tx_id"),
                    actor=act,
                    now_dt=now_wib,
                )
                wos._save_unlocked(paths["office_path"], state)
            raise WorkOfficePayrollIdempotencyError(
                f"Payroll untuk shift '{sid}' ({idempotency_key}) sudah tercatat idempoten di ledger."
            )

        cc_before = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
        if cc_before < gross_rp:
            raise WorkOfficeInsufficientCashError(
                f"Kas perusahaan tidak mencukupi untuk membayar shift '{sid}' "
                f"(dibutuhkan {wos._fmt_rp(gross_rp)}, tersedia {wos._fmt_rp(cc_before)})."
            )

        emp_acc, _ = bank_service._ensure_account_unlocked(ledger, target_bank_user)
        if type(emp_acc.get("balance_rp")) is not int or emp_acc["balance_rp"] < 0:
            raise wos.WorkOfficeStorageError("Saldo akun karyawan tidak valid.")
        treasury = ledger.get("treasury")
        if not isinstance(treasury, dict) or type(treasury.get("balance_rp")) is not int:
            raise wos.WorkOfficeStorageError("Saldo treasury tidak valid.")
        if treasury["balance_rp"] < 0:
            raise wos.WorkOfficeStorageError("Saldo treasury negatif.")

        emp_before = int(emp_acc["balance_rp"])
        tr_before = int(treasury["balance_rp"])

        # Mutasi atomik dalam memori.
        cc_tx = bank_service._append_system_account_mutation(
            ledger,
            bank_service.SYSTEM_ACCOUNT_COMPANY_CASH,
            PAYROLL_DISBURSEMENT_TX_TYPE,
            f"Pembayaran payroll shift {sid} ({target_bank_user})",
            -gross_rp,
            timestamp_iso=now_iso,
            extra={
                "shift_id": sid,
                "worker_id": str(shift.get("worker_id", "")),
                "bank_username": target_bank_user,
                "idempotency_key": idempotency_key,
                "gross_rp": gross_rp,
                "tax_rp": tax_rp,
                "net_rp": net_rp,
                "actor": act,
            },
        )

        emp_acc["balance_rp"] = emp_before + net_rp
        salary_tx = bank_service._append_mutation(
            emp_acc,
            PAYROLL_SALARY_TX_TYPE,
            f"Gaji /work/office shift {sid} (bruto {wos._fmt_rp(gross_rp)}, pajak {wos._fmt_rp(tax_rp)})",
            net_rp,
        )
        bank_service._sync_customer_tier_unlocked(ledger, users_data, target_bank_user)

        tax_tx: Optional[dict] = None
        if tax_rp > 0:
            tax_tx = bank_service._append_treasury_mutation(
                ledger,
                PAYROLL_TAX_TX_TYPE,
                f"Pajak payroll /work/office shift {sid} ({target_bank_user})",
                tax_rp,
            )

        cc_after = int(sa[bank_service.SYSTEM_ACCOUNT_COMPANY_CASH]["balance_rp"])
        emp_after = int(emp_acc["balance_rp"])
        tr_after = int(treasury["balance_rp"])

        company_cash_delta = cc_after - cc_before
        employee_delta = emp_after - emp_before
        treasury_delta = tr_after - tr_before
        if company_cash_delta + employee_delta + treasury_delta != 0:
            raise WorkOfficePayrollError(
                f"Konservasi payroll tidak seimbang (Δ = {company_cash_delta + employee_delta + treasury_delta})."
            )

        idem_store[idempotency_key] = {
            "shift_id": sid,
            "worker_id": str(shift.get("worker_id", "")),
            "bank_username": target_bank_user,
            "gross_rp": gross_rp,
            "tax_rp": tax_rp,
            "net_rp": net_rp,
            "company_cash_tx_id": cc_tx["id"],
            "salary_tx_id": salary_tx["id"],
            "tax_tx_id": tax_tx["id"] if tax_tx is not None else None,
            "paid_at_wib": now_iso,
            "actor": act,
        }

        updated_shift = wos.mark_shift_paid_unlocked(
            state,
            sid,
            paid_at_wib=now_iso,
            idempotency_key=idempotency_key,
            bank_username=target_bank_user,
            company_cash_tx_id=cc_tx["id"],
            salary_tx_id=salary_tx["id"],
            tax_tx_id=tax_tx["id"] if tax_tx is not None else None,
            actor=act,
            now_dt=now_wib,
        )

        # Commit atomik bank_ledger.json terlebih dahulu, lalu work_office.json;
        # rollback byte bank_ledger.json jika penulisan work_office.json gagal.
        bank_service._save_ledger_unlocked(ledger, ledger_path=paths["bank_ledger_path"])
        try:
            wos._save_unlocked(paths["office_path"], state)
        except Exception:
            _restore_file_bytes(paths["bank_ledger_path"], ledger_before_bytes)
            raise

        return {
            "shift_id": sid,
            "idempotency_key": idempotency_key,
            "worker_id": str(shift.get("worker_id", "")),
            "bank_username": target_bank_user,
            "gross_rp": gross_rp,
            "tax_rp": tax_rp,
            "net_rp": net_rp,
            "company_cash_before_rp": cc_before,
            "company_cash_after_rp": cc_after,
            "employee_before_rp": emp_before,
            "employee_after_rp": emp_after,
            "treasury_before_rp": tr_before,
            "treasury_after_rp": tr_after,
            "company_cash_delta_rp": company_cash_delta,
            "employee_delta_rp": employee_delta,
            "treasury_delta_rp": treasury_delta,
            "company_cash_tx_id": cc_tx["id"],
            "salary_tx_id": salary_tx["id"],
            "tax_tx_id": tax_tx["id"] if tax_tx is not None else None,
            "payout_status": wos.PAYOUT_STATUS_PAID,
            "paid_at_wib": now_iso,
            "shift": updated_shift,
        }
