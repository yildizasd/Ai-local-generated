"""Unit test Tahap 2 Payroll /work/office (`work_office_payroll.py`).

Seluruh pengujian berjalan terisolasi pada direktori sementara (`TemporaryDirectory`)
tanpa menyentuh `D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import control_plane_status
import work_office_payroll as wop
import work_office_service as wos
import work_service


class _FakeControlPlaneClient:
    def __init__(
        self,
        *,
        work_allowed: bool = True,
        bank_gateway_allowed: bool = True,
        work_exc: Exception | None = None,
        bank_exc: Exception | None = None,
    ) -> None:
        self._work_allowed = work_allowed
        self._bank_gateway_allowed = bank_gateway_allowed
        self._work_exc = work_exc
        self._bank_exc = bank_exc

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if self._work_exc is not None:
            raise self._work_exc
        if scope == "/work":
            return self._work_allowed
        return True

    def bank_requests_allowed(self, *, surface: str = "web") -> bool:
        if self._bank_exc is not None:
            raise self._bank_exc
        if surface == "gateway":
            return self._bank_gateway_allowed
        return True


class WorkOfficeStage2PayrollTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data_dir = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-office-stage2-")))

        self.bank_users_path = self.data_dir / "bank_users.json"
        self.bank_sessions_path = self.data_dir / "bank_sessions.json"
        self.bank_secret_path = self.data_dir / ".bank_browser_secret"
        self.bank_ledger_path = self.data_dir / "bank_ledger.json"
        self.billing_key_path = self.data_dir / ".billing_card_key"
        self.work_profiles_path = self.data_dir / "work_profiles.json"
        self.work_users_path = self.data_dir / "work_users.json"
        self.work_sessions_path = self.data_dir / "work_sessions.json"
        self.office_path = self.data_dir / "work_office.json"

        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.data_dir),
            BANK_USERS_PATH=str(self.bank_users_path),
            BANK_SESSIONS_PATH=str(self.bank_sessions_path),
            BANK_SECRET_PATH=str(self.bank_secret_path),
            BANK_LEDGER_PATH=str(self.bank_ledger_path),
            BILLING_KEY_PATH=str(self.billing_key_path),
        ))
        stack.enter_context(patch.multiple(
            work_service,
            WORK_USERS_PATH=str(self.work_users_path),
            WORK_SESSIONS_PATH=str(self.work_sessions_path),
            WORK_PROFILES_PATH=str(self.work_profiles_path),
        ))
        stack.enter_context(patch.multiple(
            wos,
            DATA_FOLDER=str(self.data_dir),
            WORK_OFFICE_PATH=str(self.office_path),
        ))
        stack.enter_context(patch.object(control_plane_status, "DATA_FOLDER", str(self.data_dir)))

        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank"
        )
        self.assertTrue(ok, msg)

        ok, msg, self.andi_token = bank_service.register_bank_customer(
            "andi", "UserPass123!", "UserPass123!", display_name="Andi"
        )
        self.assertTrue(ok, msg)

        # Seed work_profiles.json minimal agar collect_work_economy_status() dapat membaca
        self.work_profiles_path.write_text(
            json.dumps({"economy_version": 2, "profiles": {"andi": {"celeste_coin": 0, "suspended": False}}}),
            encoding="utf-8",
        )

    def _read_ledger(self) -> dict:
        return json.loads(self.bank_ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.bank_ledger_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _read_office(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _hire_worker(self, worker_id: str, *, now: datetime, daily_salary_rp: int = 100_000) -> dict:
        wos.apply_for_office(worker_id, "junior_1", now=now, rng=random.Random(1))
        raw = self._read_office()
        ans = {q["id"]: q["correct_answer"] for q in raw["employees"][worker_id]["entrance_test"]["questions"]}
        res = wos.submit_entrance_test(worker_id, ans, now=now)
        self.assertEqual(res["status"], wos.STATUS_PENDING_HRD)
        return wos.approve_application(
            worker_id, actor="hrd_boss", daily_salary_rp=daily_salary_rp, now=now
        )

    def _complete_shift(self, worker_id: str, *, now: datetime, num_correct: int = 3) -> dict:
        sh = wos.start_daily_shift(worker_id, now=now, rng=random.Random(7))
        raw = self._read_office()
        tasks = raw["shifts"][sh["shift_id"]]["tasks"]
        ans = {}
        for idx, t in enumerate(tasks):
            correct = t["correct_answer"]
            if idx < num_correct:
                ans[t["id"]] = correct
            else:
                ans[t["id"]] = next(k for k in wos.VALID_OPTION_KEYS if k != correct)
        return wos.submit_daily_shift(worker_id, sh["shift_id"], ans, now=now)

    def test_topup_cap_28_29_30_31_days_wib_and_idempotency(self) -> None:
        cases = [
            ("feb_2026_28", datetime(2026, 2, 10, 9, 0, tzinfo=wos.WIB_TZ), 28),
            ("feb_2028_29", datetime(2028, 2, 10, 9, 0, tzinfo=wos.WIB_TZ), 29),
            ("apr_2026_30", datetime(2026, 4, 10, 9, 0, tzinfo=wos.WIB_TZ), 30),
            ("dec_2026_31", datetime(2026, 12, 10, 9, 0, tzinfo=wos.WIB_TZ), 31),
            # 2026-02-28 18:00 UTC == 2026-03-01 01:00 WIB -> Maret (31 hari!)
            ("utc_to_wib_mar_31", datetime(2026, 2, 28, 18, 0, tzinfo=timezone.utc), 31),
        ]
        # Default config: active_quota = 5 + 1 = 6, max_active_tier_daily_salary = 1_165_000 (hrd)
        expected_quota = 6
        expected_max_daily = 1_165_000

        for label, dt, expected_days in cases:
            with self.subTest(case=label):
                # Reset system_accounts ke 0 untuk menguji tiap bulan dari awal
                ledger = self._read_ledger()
                ledger["system_accounts"] = bank_service._default_system_accounts()
                self._write_ledger(ledger)

                total_before = wop.compute_system_conservation_total(self._read_ledger())
                expected_cap = expected_quota * expected_max_daily * expected_days

                res = wop.topup_company_cash_to_cap(actor="treasurer", now=dt)
                self.assertEqual(res["days_in_month_wib"], expected_days)
                self.assertEqual(res["active_quota"], expected_quota)
                self.assertEqual(res["max_active_tier_daily_salary_rp"], expected_max_daily)
                self.assertEqual(res["cap_rp"], expected_cap)
                self.assertEqual(res["topup_rp"], expected_cap)
                self.assertFalse(res["idempotent_noop"])
                self.assertEqual(res["company_cash_after_rp"], expected_cap)
                self.assertEqual(res["issuance_after_rp"], -expected_cap)
                self.assertTrue(res["timestamp_wib"].endswith("+07:00"))

                ledger_after = self._read_ledger()
                self.assertEqual(wop.compute_system_conservation_total(ledger_after), total_before)
                self.assertGreaterEqual(ledger_after["system_accounts"]["company_cash"]["balance_rp"], 0)
                self.assertLessEqual(ledger_after["system_accounts"]["issuance_account"]["balance_rp"], 0)

                # Idempotensi saat sudah penuh: topup == 0
                res2 = wop.topup_company_cash_to_cap(actor="treasurer", now=dt)
                self.assertEqual(res2["topup_rp"], 0)
                self.assertTrue(res2["idempotent_noop"])
                self.assertEqual(res2["company_cash_after_rp"], expected_cap)
                self.assertEqual(res2["issuance_after_rp"], -expected_cap)
                self.assertIsNone(res2["company_cash_tx_id"])

                events = [e["event"] for e in wos.get_audit_log(limit=20)]
                self.assertIn("PAYROLL_COMPANY_CASH_TOPUP", events)

    def test_pay_completed_shift_atomic_conservation_and_treasury_report(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        wop.topup_company_cash_to_cap(actor="system", now=now)
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)

        done = self._complete_shift("andi", now=now, num_correct=3)
        sid = done["shift"]["shift_id"]
        slip = done["payroll_estimate"]
        self.assertEqual(slip["payout_status"], wos.PAYOUT_STATUS_PENDING_PHASE2)

        ledger_before = self._read_ledger()
        total_before = wop.compute_system_conservation_total(ledger_before)
        cc_before = ledger_before["system_accounts"]["company_cash"]["balance_rp"]
        tr_before = ledger_before["treasury"]["balance_rp"]
        emp_before = ledger_before["accounts"]["andi"]["balance_rp"]

        payout = wop.pay_completed_shift(sid, actor="payroll_bot", now=now)
        self.assertEqual(payout["idempotency_key"], f"payroll:{sid}")
        self.assertEqual(payout["payout_status"], wos.PAYOUT_STATUS_PAID)
        self.assertEqual(payout["company_cash_delta_rp"], -slip["gross_rp"])
        self.assertEqual(payout["employee_delta_rp"], slip["net_rp"])
        self.assertEqual(payout["treasury_delta_rp"], slip["tax_rp"])
        self.assertEqual(
            payout["company_cash_delta_rp"] + payout["employee_delta_rp"] + payout["treasury_delta_rp"],
            0,
        )

        ledger_after = self._read_ledger()
        self.assertEqual(wop.compute_system_conservation_total(ledger_after), total_before)
        self.assertEqual(ledger_after["system_accounts"]["company_cash"]["balance_rp"], cc_before - slip["gross_rp"])
        self.assertEqual(ledger_after["accounts"]["andi"]["balance_rp"], emp_before + slip["net_rp"])
        self.assertEqual(ledger_after["treasury"]["balance_rp"], tr_before + slip["tax_rp"])

        # Verifikasi tipe transaksi PAYROLL_SALARY & PAYROLL_TAX
        emp_mut = ledger_after["accounts"]["andi"]["mutations"][0]
        self.assertEqual(emp_mut["type"], "PAYROLL_SALARY")
        self.assertEqual(emp_mut["amount_rp"], slip["net_rp"])
        tr_mut = ledger_after["treasury"]["mutations"][0]
        self.assertEqual(tr_mut["type"], "PAYROLL_TAX")
        self.assertEqual(tr_mut["amount_rp"], slip["tax_rp"])
        self.assertEqual(ledger_after["treasury"]["totals_by_type"]["PAYROLL_TAX"], slip["tax_rp"])

        # Verifikasi record shift di work_office.json -> PAID + metadata tx
        raw_shift = self._read_office()["shifts"][sid]
        self.assertEqual(raw_shift["payroll_estimate"]["payout_status"], "PAID")
        self.assertEqual(raw_shift["payroll_estimate"]["idempotency_key"], f"payroll:{sid}")
        self.assertEqual(raw_shift["payroll_estimate"]["salary_tx_id"], payout["salary_tx_id"])
        self.assertEqual(raw_shift["payroll_estimate"]["tax_tx_id"], payout["tax_tx_id"])
        self.assertEqual(raw_shift["payroll_estimate"]["company_cash_tx_id"], payout["company_cash_tx_id"])

        # Verifikasi laporan treasury Bank mengklasifikasikan PAYROLL_TAX sebagai pendapatan pajak organik
        rep = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(rep["payroll_tax_total_rp"], slip["tax_rp"])
        self.assertEqual(rep["tax_income_total_rp"], slip["tax_rp"])
        self.assertEqual(rep["earned_today_rp"], slip["tax_rp"])

    def test_pay_completed_shift_zero_tax_no_zero_treasury_mutation(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        wos.update_office_config("admin", {"payroll_tax_pct": 0}, now=now)
        wop.topup_company_cash_to_cap(actor="system", now=now)
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)

        done = self._complete_shift("andi", now=now, num_correct=0)
        sid = done["shift"]["shift_id"]
        payout = wop.pay_completed_shift(sid, actor="payroll_bot", now=now)

        self.assertEqual(payout["tax_rp"], 0)
        self.assertEqual(payout["net_rp"], payout["gross_rp"])
        self.assertIsNone(payout["tax_tx_id"])
        self.assertEqual(
            payout["company_cash_delta_rp"] + payout["employee_delta_rp"] + payout["treasury_delta_rp"],
            0,
        )
        ledger = self._read_ledger()
        self.assertEqual(ledger["treasury"]["mutations"], [])

    def test_pay_completed_shift_idempotency_and_crash_reconcile(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        wop.topup_company_cash_to_cap(actor="system", now=now)
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)

        done = self._complete_shift("andi", now=now, num_correct=2)
        sid = done["shift"]["shift_id"]
        wop.pay_completed_shift(sid, actor="payroll_bot", now=now)

        snap_ledger = self._read_ledger()

        # Pemanggilan ulang ditolak dan saldo tidak berubah
        with self.assertRaises(wop.WorkOfficePayrollIdempotencyError):
            wop.pay_completed_shift(sid, actor="payroll_bot", now=now)
        self.assertEqual(self._read_ledger(), snap_ledger)

        # Simulasi crash: bank_ledger sudah mencatat payroll:{sid}, work_office masih PENDING_PHASE2
        office_raw = self._read_office()
        office_raw["shifts"][sid]["payroll_estimate"]["payout_status"] = wos.PAYOUT_STATUS_PENDING_PHASE2
        self.office_path.write_text(json.dumps(office_raw, ensure_ascii=False, indent=2), encoding="utf-8")

        with self.assertRaises(wop.WorkOfficePayrollIdempotencyError):
            wop.pay_completed_shift(sid, actor="payroll_bot", now=now)
        self.assertEqual(self._read_ledger(), snap_ledger)
        self.assertEqual(self._read_office()["shifts"][sid]["payroll_estimate"]["payout_status"], "PAID")

    def test_start_daily_shift_fail_closed_when_company_cash_insufficient(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)
        # Max gross = 100_000 + 20% = 120_000
        max_gross = wos.compute_max_possible_shift_gross_rp(100_000, 20)
        self.assertEqual(max_gross, 120_000)

        # Saat company_cash == 0 -> ditolak & tidak ada shift dibuat
        with self.assertRaises(wos.WorkOfficeInsufficientCashError):
            wos.start_daily_shift("andi", now=now)
        self.assertEqual(self._read_office()["shifts"], {})

        # Kurang Rp 1 dari batas maksimum -> tetap ditolak
        ledger = self._read_ledger()
        ledger["system_accounts"]["company_cash"]["balance_rp"] = max_gross - 1
        ledger["system_accounts"]["issuance_account"]["balance_rp"] = -(max_gross - 1)
        self._write_ledger(ledger)
        with self.assertRaises(wos.WorkOfficeInsufficientCashError):
            wos.start_daily_shift("andi", now=now)
        self.assertEqual(self._read_office()["shifts"], {})

        # Tepat sama dengan batas maksimum -> diizinkan
        ledger["system_accounts"]["company_cash"]["balance_rp"] = max_gross
        ledger["system_accounts"]["issuance_account"]["balance_rp"] = -max_gross
        self._write_ledger(ledger)
        sh = wos.start_daily_shift("andi", now=now)
        self.assertEqual(sh["status"], wos.SHIFT_STATUS_IN_PROGRESS)
        self.assertIn(sh["shift_id"], self._read_office()["shifts"])

    def test_dual_freeze_gate_fail_closed_before_locks(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        wop.topup_company_cash_to_cap(actor="system", now=now)
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)
        done = self._complete_shift("andi", now=now, num_correct=3)
        sid = done["shift"]["shift_id"]

        blocked_clients = [
            ("work_freeze", _FakeControlPlaneClient(work_allowed=False, bank_gateway_allowed=True)),
            ("bank_freeze_full", _FakeControlPlaneClient(work_allowed=True, bank_gateway_allowed=False)),
            ("global_freeze", _FakeControlPlaneClient(work_allowed=False, bank_gateway_allowed=False)),
            (
                "ipc_down",
                _FakeControlPlaneClient(
                    work_exc=RuntimeError("IPC down"), bank_exc=RuntimeError("IPC down")
                ),
            ),
        ]

        def _forbid_lock(*_args, **_kwargs):
            raise AssertionError("Lock tidak boleh diambil saat gate Freeze tertutup!")

        for label, client in blocked_clients:
            with self.subTest(gate=label):
                bank_service.set_control_plane_client(client)
                with patch.object(wop, "get_process_file_lock", side_effect=_forbid_lock):
                    with self.assertRaises(wop.WorkOfficeFreezeError):
                        wop.topup_company_cash_to_cap(actor="system", now=now)
                    with self.assertRaises(wop.WorkOfficeFreezeError):
                        wop.pay_completed_shift(sid, actor="system", now=now)

        # Bank freeze web_only (gateway tetap diizinkan) dan Work tidak freeze -> payroll diizinkan
        bank_service.set_control_plane_client(
            _FakeControlPlaneClient(work_allowed=True, bank_gateway_allowed=True)
        )
        res = wop.pay_completed_shift(sid, actor="system", now=now)
        self.assertEqual(res["payout_status"], "PAID")

    def test_lock_ordering_bank_before_work_before_office(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        real_get_lock = wop.get_process_file_lock
        acquired: list[str] = []

        def _spy_lock(path: str, *args, **kwargs):
            acquired.append(os.path.basename(str(path)))
            return real_get_lock(path, *args, **kwargs)

        with patch.object(wop, "get_process_file_lock", side_effect=_spy_lock):
            wop.topup_company_cash_to_cap(actor="system", now=now)
        self.assertEqual(acquired, [".bank.lock", ".work.lock", "work_office.json.lock"])

        acquired.clear()
        self._hire_worker("andi", now=now, daily_salary_rp=100_000)
        with patch.object(wos, "get_process_file_lock", side_effect=_spy_lock):
            sh = wos.start_daily_shift("andi", now=now)
        self.assertEqual(acquired, [".bank.lock", ".work.lock", "work_office.json.lock"])

        raw = self._read_office()
        ans = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh["shift_id"]]["tasks"]}
        wos.submit_daily_shift("andi", sh["shift_id"], ans, now=now)

        acquired.clear()
        with patch.object(wop, "get_process_file_lock", side_effect=_spy_lock):
            wop.pay_completed_shift(sh["shift_id"], actor="system", now=now)
        self.assertEqual(acquired, [".bank.lock", ".work.lock", "work_office.json.lock"])

    def test_system_accounts_isolated_from_customer_loops_admin_fee_and_control_plane(self) -> None:
        now = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        topup = wop.topup_company_cash_to_cap(actor="system", now=now)
        self.assertGreater(topup["company_cash_after_rp"], 0)
        self.assertLess(topup["issuance_after_rp"], 0)

        ledger = self._read_ledger()
        users_raw = json.loads(self.bank_users_path.read_text(encoding="utf-8"))
        for sys_key in ("company_cash", "issuance_account"):
            self.assertNotIn(sys_key, ledger["accounts"])
            self.assertNotIn(sys_key, users_raw["users"])
            self.assertIn(sys_key, ledger["system_accounts"])

        # Preview & eksekusi biaya admin bulanan tidak memproses system_accounts
        ok_p, msg_p, prev_rep = bank_service.preview_monthly_admin_fee(self.admin_token, "2026-12")
        self.assertTrue(ok_p, msg_p)
        item_users = {it["username"] for it in prev_rep["items"]}
        self.assertEqual(item_users, {"andi"})
        self.assertNotIn("company_cash", item_users)
        self.assertNotIn("issuance_account", item_users)

        ok_e, msg_e, exec_rep = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-12")
        self.assertTrue(ok_e, msg_e)
        exec_users = {it["username"] for it in exec_rep["items"]}
        self.assertEqual(exec_users, {"andi"})

        # Treasury report hanya menghitung nasabah asli
        trep = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(trep["total_customers_count"], 1)

        # Control Plane status tetap sehat walau issuance_account < 0
        summary = control_plane_status.collect_status_summary()
        self.assertEqual(summary["portals"]["bank"]["ledger"]["status"], "ok")
        self.assertEqual(summary["portals"]["bank"]["ledger"]["ledger_accounts"], len(ledger["accounts"]))
        self.assertNotEqual(summary["portals"]["bank"]["ledger"]["ledger_accounts"], 0)

        targets = control_plane_status.collect_bank_balance_targets()
        self.assertIsNotNone(targets)
        target_names = {t["username"] for t in targets}
        self.assertNotIn("company_cash", target_names)
        self.assertNotIn("issuance_account", target_names)

        econ = control_plane_status.collect_work_economy_status()
        self.assertIsNotNone(econ)


if __name__ == "__main__":
    unittest.main()
