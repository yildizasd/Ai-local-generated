"""Unit tests Tahap 5C-2 untuk `central_bank_service.py`.

Seluruh pengujian berjalan terisolasi pada `TemporaryDirectory` tanpa menyentuh
`D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import central_bank_service as cbs
import file_lock
import work_coin_pool as wcp
import work_service


_WIB = timezone(timedelta(hours=7))


class _FakeControlPlaneClient:
    """Stub klien IPC Control Plane untuk pengujian freeze gate & otorisasi Sovereign."""

    def __init__(
        self,
        *,
        bank_gateway_allowed: bool = True,
        work_allowed: bool = True,
        sovereign_token: str | None = None,
        exc: Exception | None = None,
    ) -> None:
        self._bank_gateway_allowed = bank_gateway_allowed
        self._work_allowed = work_allowed
        self._sovereign_token = sovereign_token
        self._exc = exc

    def bank_requests_allowed(self, *, surface: str = "gateway") -> bool:
        if self._exc is not None:
            raise self._exc
        if surface == "gateway":
            return self._bank_gateway_allowed
        return self._bank_gateway_allowed

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if self._exc is not None:
            raise self._exc
        if scope == "/work":
            return self._work_allowed
        return self._work_allowed

    def allows(self, token: str, capability: str = "control.status.read") -> bool:
        if self._exc is not None:
            raise self._exc
        return (
            self._sovereign_token is not None
            and token == self._sovereign_token
            and capability == "work.economy.policy"
        )


class Stage5CCentralBankTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-5c2-cb-")))

        self.cb_path = self.root / "central_bank.json"
        self.cb_lock_path = self.root / "central_bank.json.lock"
        self.ledger_path = self.root / "bank_ledger.json"
        self.pool_path = self.root / "work_coin_pool.json"
        self.pool_lock_path = self.root / "work_coin_pool.json.lock"

        stack.enter_context(
            patch.multiple(
                cbs,
                DATA_FOLDER=str(self.root),
                CENTRAL_BANK_PATH=str(self.cb_path),
                CENTRAL_BANK_LOCK_PATH=str(self.cb_lock_path),
            )
        )
        stack.enter_context(
            patch.multiple(
                bank_service,
                DATA_FOLDER=str(self.root),
                BANK_USERS_PATH=str(self.root / "bank_users.json"),
                BANK_SESSIONS_PATH=str(self.root / "bank_sessions.json"),
                BANK_SECRET_PATH=str(self.root / ".bank_browser_secret"),
                BANK_LEDGER_PATH=str(self.ledger_path),
                BILLING_KEY_PATH=str(self.root / ".billing_card_key"),
            )
        )
        stack.enter_context(
            patch.multiple(
                wcp,
                DATA_FOLDER=str(self.root),
                WORK_COIN_POOL_PATH=str(self.pool_path),
                WORK_COIN_POOL_LOCK_PATH=str(self.pool_lock_path),
            )
        )
        stack.enter_context(
            patch.multiple(
                work_service,
                WORK_USERS_PATH=str(self.root / "work_users.json"),
                WORK_SESSIONS_PATH=str(self.root / "work_sessions.json"),
                WORK_PROFILES_PATH=str(self.root / "work_profiles.json"),
                WORK_SETTINGS_PATH=str(self.root / "work_settings.json"),
                WORK_SECRET_PATH=str(self.root / ".work_browser_secret"),
            )
        )
        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        ok, msg, self.bank_admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank"
        )
        self.assertTrue(ok, msg)
        ok, msg, self.bank_user_token = bank_service.register_bank_customer(
            "nasabah_cb", "UserPass123!", "UserPass123!", display_name="Nasabah Uji"
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.bank_user_token, 5_000_000, "Deposit awal")
        self.assertTrue(ok, msg)

        # Seed system_accounts agar isolasi dari pinjaman Bank Sentral bisa diverifikasi.
        ledger = self._read_ledger()
        ledger["system_accounts"]["company_cash"]["balance_rp"] = 2_000_000
        ledger["system_accounts"]["issuance_account"]["balance_rp"] = -2_000_000
        self._write_ledger(ledger)

        self.sovereign = {"bundle": "Sovereign", "actor": "control_admin", "surface": "control"}
        self.t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=_WIB)

    def _read_cb(self) -> dict:
        return json.loads(self.cb_path.read_text(encoding="utf-8"))

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _read_pool(self) -> dict:
        return json.loads(self.pool_path.read_text(encoding="utf-8"))

    # ═══════════════════════════════════════════════════════════════
    # 1. READ-ONLY DEFAULTS, KURS TUNGGAL, & SUKU BUNGA
    # ═══════════════════════════════════════════════════════════════

    def test_read_only_defaults_and_fx_rate_rules(self) -> None:
        self.assertFalse(self.cb_path.exists())
        self.assertFalse(self.cb_lock_path.exists())

        self.assertEqual(cbs.get_celeste_fx_rate_rp(), 1_000)
        st0 = cbs.get_central_bank_status(now=self.t0)
        self.assertFalse(st0["initialized"])
        self.assertEqual(st0["schema_version"], 1)
        self.assertEqual(st0["system_launch_ym"], "2026-12")
        self.assertEqual(st0["celeste_fx_rate_rp"], 1_000)
        self.assertEqual(st0["pending_count"], 0)
        self.assertTrue(st0["invariant_ok"])
        self.assertFalse(self.cb_path.exists())
        self.assertFalse(self.cb_lock_path.exists())

        # Tolak > +25% dan < -25%.
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.update_celeste_fx_rate(self.sovereign, 1_251, "Kenaikan berlebih", now=self.t0)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.update_celeste_fx_rate(self.sovereign, 749, "Penurunan berlebih", now=self.t0)

        # Tolak bool / float / non-int.
        for bad in (True, False, 1_000.0, 1_050.5, "1000", None):
            with self.assertRaises(cbs.CentralBankValidationError, msg=f"bad fx={bad!r}"):
                cbs.update_celeste_fx_rate(self.sovereign, bad, "Uji validasi", now=self.t0)

        # Batas tepat ±25% diizinkan.
        rec_up = cbs.update_celeste_fx_rate(self.sovereign, 1_250, "Naik batas 25%", now=self.t0)
        self.assertEqual(rec_up["old_rate_rp"], 1_000)
        self.assertEqual(rec_up["new_rate_rp"], 1_250)
        self.assertEqual(cbs.get_celeste_fx_rate_rp(), 1_250)

        # Uji batas keras bawah [100] & atas [100_000] dengan langkah bertahap ≤ 25%.
        rate = 1_250
        while rate > 100:
            nxt = max(100, (rate * 3 + 3) // 4)
            cbs.update_celeste_fx_rate(self.sovereign, nxt, "Turun bertahap", now=self.t0)
            rate = nxt
        self.assertEqual(cbs.get_celeste_fx_rate_rp(), 100)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.update_celeste_fx_rate(self.sovereign, 99, "Di bawah batas keras", now=self.t0)

        while rate < 100_000:
            nxt = min(100_000, (rate * 5) // 4)
            cbs.update_celeste_fx_rate(self.sovereign, nxt, "Naik bertahap", now=self.t0)
            rate = nxt
        self.assertEqual(cbs.get_celeste_fx_rate_rp(), 100_000)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.update_celeste_fx_rate(self.sovereign, 100_001, "Di atas batas keras", now=self.t0)

        # Suku bunga valid & tidak valid.
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.update_interest_rates(self.sovereign, bank_bps=None, work_bps=None)
        for bad_bps in (-1, 2_001, True, False, 100.0, 50.5, "100"):
            with self.assertRaises(cbs.CentralBankValidationError, msg=f"bad bps={bad_bps!r}"):
                cbs.update_interest_rates(self.sovereign, bank_bps=bad_bps)
            with self.assertRaises(cbs.CentralBankValidationError, msg=f"bad work bps={bad_bps!r}"):
                cbs.update_interest_rates(self.sovereign, work_bps=bad_bps)
        upd = cbs.update_interest_rates(self.sovereign, bank_bps=0, work_bps=2_000, now=self.t0)
        self.assertEqual(upd["bank_monthly_interest_bps"], 0)
        self.assertEqual(upd["work_monthly_interest_bps"], 2_000)

    def test_fx_update_preserves_historical_snapshots(self) -> None:
        cbs.inject_work_coin_loan(
            self.sovereign, 10_000, "Pinjaman awal Coin", "cb:fx-snap:loan", now=self.t0
        )
        run1 = cbs.run_monthly_interest(
            self.sovereign, "2026-12", now=self.t0, target="work"
        )
        self.assertEqual(run1["results"]["work"]["status"], "PAID")
        self.assertEqual(run1["results"]["work"]["interest_charged"], 100)
        self.assertEqual(run1["results"]["work"]["fx_rate_used"], 1_000)
        self.assertEqual(run1["results"]["work"]["equivalent_rp"], 100_000)

        # Ubah kurs ke 1.200 -> valuasi berjalan naik, snapshot historis TIDAK berubah.
        cbs.update_celeste_fx_rate(self.sovereign, 1_200, "Penyesuaian kurs pasar", now=self.t0)
        status = cbs.get_central_bank_status(now=self.t0)
        self.assertEqual(status["equivalent_rp"]["outstanding_principal_coin_rp"], 12_000_000)
        self.assertEqual(status["historical_interest_burned_equivalent_rp"], 100_000)
        self.assertEqual(
            status["coin_book"]["total_interest_burned_equivalent_rp"], 100_000
        )
        self.assertEqual(status["interest_runs"]["work:2026-12"]["fx_rate_used"], 1_000)
        self.assertEqual(status["interest_runs"]["work:2026-12"]["equivalent_rp"], 100_000)
        raw_cb = self._read_cb()
        self.assertEqual(raw_cb["loan_history"][0]["fx_rate_used"], 1_000)
        self.assertEqual(raw_cb["loan_history"][0]["equivalent_rp"], 10_000_000)
        self.assertTrue(status["invariant_ok"])

    # ═══════════════════════════════════════════════════════════════
    # 2. PINJAMAN & PELUNASAN /bank (ledger["treasury"])
    # ═══════════════════════════════════════════════════════════════

    def test_bank_loan_and_mixed_repayment_preserve_delta_zero_and_isolation(self) -> None:
        before = self._read_ledger()
        sys_acc_before = copy.deepcopy(before["system_accounts"])
        cust_before = before["accounts"]["nasabah_cb"]["balance_rp"]

        # Tambahkan pendapatan organik hari ini sebagai kontrol.
        with bank_service._bank_lock:
            l_org = bank_service._load_ledger_unlocked(strict=True)
            bank_service._append_treasury_mutation(
                l_org,
                "MONTHLY_ADMIN_FEE",
                "Pendapatan organik kontrol",
                10_000,
                timestamp_iso=cbs._format_wib_iso(self.t0),
            )
            bank_service._save_ledger_unlocked(l_org)

        # Pinjaman melebihi batas atau non-int ditolak.
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.inject_bank_loan_rp(
                self.sovereign, 100_000_001, "Melebihi plafon", "cb:bank:over-cap", now=self.t0
            )
        for bad in (True, False, 1_000.0, 0, -500):
            with self.assertRaises(cbs.CentralBankValidationError):
                cbs.inject_bank_loan_rp(
                    self.sovereign, bad, "Nominal salah", "cb:bank:bad", now=self.t0
                )

        # Pinjaman valid Rp 100.000.
        loan = cbs.inject_bank_loan_rp(
            self.sovereign, 100_000, "Injeksi likuiditas bank", "cb:bank:loan-1", now=self.t0
        )
        self.assertFalse(loan["idempotent_replay"])
        self.assertEqual(loan["status"], "COMMITTED")

        # Replay idempoten + konflik payload.
        replay = cbs.inject_bank_loan_rp(
            self.sovereign, 100_000, "Injeksi likuiditas bank", "cb:bank:loan-1", now=self.t0
        )
        self.assertTrue(replay["idempotent_replay"])
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.inject_bank_loan_rp(
                self.sovereign, 200_000, "Konflik nominal", "cb:bank:loan-1", now=self.t0
            )

        # Simulasikan saldo treasury kecil (100) agar bunga bulanan (1.000) menjadi PARTIAL -> arrears 900.
        ledger_tmp = self._read_ledger()
        ledger_tmp["treasury"]["balance_rp"] = 100
        self._write_ledger(ledger_tmp)

        m_res = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="bank")
        self.assertEqual(m_res["results"]["bank"]["status"], "PARTIAL")
        self.assertEqual(m_res["results"]["bank"]["interest_charged"], 1_000)
        self.assertEqual(m_res["results"]["bank"]["paid_now"], 100)
        self.assertEqual(m_res["results"]["bank"]["added_to_arrears"], 900)

        # Pinjaman baru wajib diblokir saat ada tunggakan bunga.
        with self.assertRaises(cbs.CentralBankArrearsBlockError):
            cbs.inject_bank_loan_rp(
                self.sovereign, 50_000, "Harus ditolak arrears", "cb:bank:blocked", now=self.t0
            )

        # Saldo treasury kurang -> tolak tanpa menulis PENDING / mutasi.
        with self.assertRaises(cbs.CentralBankInsufficientBalanceError):
            cbs.repay_bank_obligation_rp(
                self.sovereign, 1_000, "Saldo kurang", "cb:bank:insuff", now=self.t0
            )
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["pending_count"], 0)

        # Kelebihan bayar (total kewajiban = 100.000 + 900 = 100.900) -> tolak.
        ledger_tmp = self._read_ledger()
        ledger_tmp["treasury"]["balance_rp"] = 200_000
        self._write_ledger(ledger_tmp)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.repay_bank_obligation_rp(
                self.sovereign, 100_901, "Kelebihan bayar", "cb:bank:overpay", now=self.t0
            )

        # Pelunasan campuran: Rp 10.900 -> bunga Rp 900 + pokok Rp 10.000 (tepat 2 mutasi).
        rep = cbs.repay_bank_obligation_rp(
            self.sovereign, 10_900, "Lunasi tunggakan dan cicil pokok", "cb:bank:rep-mix", now=self.t0
        )
        self.assertEqual(rep["interest_paid_rp"], 900)
        self.assertEqual(rep["principal_repaid_rp"], 10_000)
        self.assertEqual(
            rep["target_receipt"]["tx_types"],
            ["CENTRAL_BANK_INTEREST", "CENTRAL_BANK_REPAYMENT"],
        )

        after = self._read_ledger()
        mut_prin, mut_int = after["treasury"]["mutations"][:2]
        self.assertEqual(mut_int["type"], "CENTRAL_BANK_INTEREST")
        self.assertEqual(mut_int["amount_rp"], -900)
        self.assertEqual(mut_prin["type"], "CENTRAL_BANK_REPAYMENT")
        self.assertEqual(mut_prin["amount_rp"], -10_000)
        self.assertEqual(after["system_accounts"], sys_acc_before)
        self.assertEqual(after["accounts"]["nasabah_cb"]["balance_rp"], cust_before)

        # Setelah tunggakan lunas, pinjaman baru kembali diizinkan.
        loan2 = cbs.inject_bank_loan_rp(
            self.sovereign, 25_000, "Pinjaman lanjutan", "cb:bank:loan-2", now=self.t0
        )
        self.assertEqual(loan2["status"], "COMMITTED")

        # earned_today_rp hanya menghitung MONTHLY_ADMIN_FEE (10.000), bukan mutasi CB.
        treasury_report = bank_service.get_bank_treasury_report(self.bank_admin_token)
        # Note: _compute_treasury_earned_today_rp checks date.today(), so verify totals_by_type & non-revenue.
        self.assertIn("CENTRAL_BANK_LOAN_IN", bank_service._TREASURY_NON_REVENUE_TYPES)
        self.assertIn("CENTRAL_BANK_INTEREST", bank_service._TREASURY_NON_REVENUE_TYPES)
        self.assertIn("CENTRAL_BANK_REPAYMENT", bank_service._TREASURY_NON_REVENUE_TYPES)
        self.assertEqual(treasury_report["central_bank_loan_in_total_rp"], 125_000)
        self.assertEqual(treasury_report["central_bank_interest_total_rp"], -1_000)
        self.assertEqual(treasury_report["central_bank_repayment_total_rp"], -10_000)

        status = cbs.get_central_bank_status(now=self.t0)
        self.assertEqual(status["rupiah_book"]["outstanding_principal_rp"], 115_000)
        self.assertEqual(status["rupiah_book"]["accrued_interest_due_rp"], 0)
        self.assertEqual(status["rupiah_book"]["total_interest_burned_rp"], 1_000)
        self.assertEqual(status["invariants"]["rupiah_book_delta"], 0)
        self.assertEqual(status["invariants"]["cross_bank_delta_rp"], 0)
        self.assertTrue(status["invariant_ok"])

    # ═══════════════════════════════════════════════════════════════
    # 3. PINJAMAN & PELUNASAN /work (work_coin_pool)
    # ═══════════════════════════════════════════════════════════════

    def test_work_coin_loan_repayment_and_historical_interest_fx_no_double_count(self) -> None:
        cbs.inject_work_coin_loan(
            self.sovereign, 10_000, "Injeksi modal slot", "cb:work:loan-1", now=self.t0
        )

        # Kurangi saldo pool menjadi 30 Coin sehingga bunga 1% (100 Coin) menjadi PARTIAL:
        # paid_now = 30 (pada kurs 1.000 => 30.000 Rp), added_to_arrears = 70 Coin.
        wcp.admin_adjust_work_coin_pool(
            {"role": "work_admin", "username": "admin_w"},
            -9_970,
            "Penyesuaian uji bunga parsial",
            "adj:cb-partial-test",
            now=self.t0,
        )
        m1 = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="work")
        self.assertEqual(m1["results"]["work"]["status"], "PARTIAL")
        self.assertEqual(m1["results"]["work"]["paid_now"], 30)
        self.assertEqual(m1["results"]["work"]["added_to_arrears"], 70)
        self.assertEqual(
            cbs.get_central_bank_status(now=self.t0)["coin_book"]["total_interest_burned_equivalent_rp"],
            30_000,
        )

        # Pinjaman baru wajib diblokir saat ada tunggakan bunga Coin.
        with self.assertRaises(cbs.CentralBankArrearsBlockError):
            cbs.inject_work_coin_loan(
                self.sovereign, 500, "Ditolak tunggakan coin", "cb:work:blocked", now=self.t0
            )

        # Ubah kurs ke 1.250 sebelum melunasi tunggakan bunga.
        cbs.update_celeste_fx_rate(self.sovereign, 1_250, "Kurs naik sebelum pelunasan", now=self.t0)

        # Isi ulang saldo pool untuk pelunasan.
        wcp.admin_adjust_work_coin_pool(
            {"role": "work_admin", "username": "admin_w"},
            2_000,
            "Dana pelunasan pool",
            "adj:cb-repay-fund",
            now=self.t0,
        )

        # Pelunasan saldo kurang & kelebihan bayar wajib ditolak.
        with self.assertRaises(cbs.CentralBankInsufficientBalanceError):
            cbs.repay_work_coin_obligation(
                self.sovereign, 2_001, "Saldo pool kurang", "cb:work:insuff", now=self.t0
            )
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.repay_work_coin_obligation(
                self.sovereign, 10_071, "Kelebihan bayar coin", "cb:work:overpay", now=self.t0
            )

        # Bayar 570 Coin -> 70 tunggakan bunga (@1.250 = 87.500 Rp) + 500 pokok.
        rep = cbs.repay_work_coin_obligation(
            self.sovereign, 570, "Pelunasan tunggakan dan pokok coin", "cb:work:rep-1", now=self.t0
        )
        self.assertEqual(rep["interest_paid_coin"], 70)
        self.assertEqual(rep["principal_repaid_coin"], 500)
        self.assertEqual(rep["fx_rate_used"], 1_250)
        self.assertEqual(rep["interest_equivalent_rp"], 87_500)

        # Total historis bunga terbakar dalam Rp: 30 * 1.000 + 70 * 1.250 = 117.500 (tanpa dobel hitung).
        status = cbs.get_central_bank_status(now=self.t0)
        cb_book = status["coin_book"]
        self.assertEqual(cb_book["total_interest_burned_coin"], 100)
        self.assertEqual(cb_book["total_interest_burned_equivalent_rp"], 117_500)
        self.assertEqual(cb_book["accrued_interest_due_coin"], 0)
        self.assertEqual(cb_book["outstanding_principal_coin"], 9_500)
        self.assertEqual(status["invariants"]["coin_book_delta"], 0)
        self.assertEqual(status["invariants"]["cross_work_delta_coin"], 0)
        self.assertEqual(status["invariants"]["work_pool_invariant_delta"], 0)
        self.assertTrue(status["invariant_ok"])
        self.assertEqual(wcp.compute_pool_invariant_delta(self._read_pool()), 0)

    # ═══════════════════════════════════════════════════════════════
    # 4. BUNGA BULANAN WIB
    # ═══════════════════════════════════════════════════════════════

    def test_monthly_interest_wib_rounding_guards_and_statuses(self) -> None:
        # Inisialisasi launch_ym = 2026-12 pada t0 (2026-12-10 WIB).
        z_res = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
        self.assertEqual(z_res["results"]["bank"]["status"], "ZERO_PRINCIPAL")
        self.assertEqual(z_res["results"]["work"]["status"], "ZERO_PRINCIPAL")

        # ALREADY_RUN saat dijalankan ulang untuk bulan yang sama.
        again = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
        self.assertEqual(again["results"]["bank"]["status"], "ALREADY_RUN")
        self.assertEqual(again["results"]["work"]["status"], "ALREADY_RUN")

        # Tolak format tidak valid, < system_launch_ym, dan bulan masa depan WIB.
        for bad_ym in ("2026-13", "2026-00", "26-12", "2026/12", 202612, None):
            with self.assertRaises(cbs.CentralBankValidationError, msg=f"bad ym={bad_ym!r}"):
                cbs.run_monthly_interest(self.sovereign, bad_ym, now=self.t0)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.run_monthly_interest(self.sovereign, "2026-11", now=self.t0)
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.run_monthly_interest(self.sovereign, "2027-01", now=self.t0)

        # Uji batas UTC -> WIB: 2026-12-31T18:00:00Z == 2027-01-01T01:00:00+07:00 (2027-01 WIB).
        jan_wib = datetime(2026, 12, 31, 18, 0, 0, tzinfo=timezone.utc)
        cbs.update_interest_rates(self.sovereign, bank_bps=100, work_bps=137, now=jan_wib)
        cbs.inject_bank_loan_rp(self.sovereign, 99, "Pokok kecil uji ZERO_INTEREST", "cb:z:bank", now=jan_wib)
        cbs.inject_work_coin_loan(self.sovereign, 333, "Pokok ganjil uji floor", "cb:z:work", now=jan_wib)

        r_jan = cbs.run_monthly_interest(self.sovereign, "2027-01", now=jan_wib, target="all")
        # Bank: 99 * 100 // 10_000 == 0 -> ZERO_INTEREST
        self.assertEqual(r_jan["results"]["bank"]["status"], "ZERO_INTEREST")
        self.assertEqual(r_jan["results"]["bank"]["interest_charged"], 0)
        # Work: 333 * 137 // 10_000 == 45621 // 10_000 == 4 (floor)
        self.assertEqual(r_jan["results"]["work"]["status"], "PAID")
        self.assertEqual(r_jan["results"]["work"]["interest_charged"], 4)
        self.assertEqual(r_jan["results"]["work"]["paid_now"], 4)
        self.assertEqual(r_jan["results"]["work"]["added_to_arrears"], 0)

        # Bulan 2027-02 masih masa depan pada 2026-12-31T18:00:00Z.
        with self.assertRaises(cbs.CentralBankValidationError):
            cbs.run_monthly_interest(self.sovereign, "2027-02", now=jan_wib, target="all")

        self.assertTrue(cbs.get_central_bank_status(now=jan_wib)["invariant_ok"])

    # ═══════════════════════════════════════════════════════════════
    # 5. CRASH SAFETY 2-FASE & REKONSILIASI
    # ═══════════════════════════════════════════════════════════════

    def test_crash_after_pending_before_target_aborts_cleanly(self) -> None:
        # 1. Bank loan crash sebelum mutasi tujuan.
        with patch.object(
            bank_service, "apply_cb_treasury_loan", side_effect=RuntimeError("simulated crash")
        ):
            with self.assertRaises(RuntimeError):
                cbs.inject_bank_loan_rp(
                    self.sovereign, 10_000, "Crash fase 2 bank", "cb:crash:b1", now=self.t0
                )
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["pending_count"], 1)
        # Mutasi baru diblokir selama masih ada PENDING.
        with self.assertRaises(cbs.CentralBankPendingTxError):
            cbs.inject_work_coin_loan(
                self.sovereign, 100, "Harus diblokir pending", "cb:crash:block", now=self.t0
            )
        rec1 = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(rec1["reconciled_aborted"]), 1)
        self.assertEqual(rec1["reconciled_committed"], [])
        self.assertEqual(rec1["pending_remaining"], 0)
        self.assertIsNone(bank_service.has_cb_treasury_tx_key("cb:crash:b1"))
        self.assertTrue(cbs.get_central_bank_status(now=self.t0)["invariant_ok"])

        # 2. Work loan crash sebelum mutasi tujuan.
        with patch.object(
            wcp, "apply_cb_coin_loan", side_effect=RuntimeError("simulated crash")
        ):
            with self.assertRaises(RuntimeError):
                cbs.inject_work_coin_loan(
                    self.sovereign, 500, "Crash fase 2 work", "cb:crash:w1", now=self.t0
                )
        rec2 = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(rec2["reconciled_aborted"]), 1)
        self.assertFalse(wcp.has_cb_processed_tx_key("cb:crash:w1"))
        self.assertTrue(cbs.get_central_bank_status(now=self.t0)["invariant_ok"])

    def test_crash_after_target_before_committed_finalizes_without_duplication(self) -> None:
        real_write = file_lock.write_json_atomic

        def _fail_on_nth_cb_write(fail_at: int):
            calls = {"n": 0}

            def _wrapped(path: str, payload: dict) -> None:
                if Path(path).resolve() == self.cb_path.resolve():
                    calls["n"] += 1
                    if calls["n"] == fail_at:
                        raise OSError("simulated crash before COMMITTED")
                real_write(path, payload)

            return _wrapped

        # 1. Bank loan: file belum ada -> write #1 init, #2 PENDING, #3 COMMITTED (fail).
        with patch.object(cbs, "write_json_atomic", side_effect=_fail_on_nth_cb_write(3)):
            with self.assertRaises(OSError):
                cbs.inject_bank_loan_rp(
                    self.sovereign, 100_000, "Crash commit bank loan", "cb:rc:bl", now=self.t0
                )
        self.assertIsNotNone(bank_service.has_cb_treasury_tx_key("cb:rc:bl"))
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["pending_count"], 1)
        r_bl = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(r_bl["reconciled_committed"]), 1)
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["rupiah_book"]["total_issued_rp"], 100_000)
        self.assertTrue(cbs.get_central_bank_status(now=self.t0)["invariant_ok"])

        # 2. Work loan: file sudah ada -> write #1 PENDING, #2 COMMITTED (fail).
        with patch.object(cbs, "write_json_atomic", side_effect=_fail_on_nth_cb_write(2)):
            with self.assertRaises(OSError):
                cbs.inject_work_coin_loan(
                    self.sovereign, 1_000, "Crash commit work loan", "cb:rc:wl", now=self.t0
                )
        self.assertTrue(wcp.has_cb_processed_tx_key("cb:rc:wl"))
        r_wl = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(r_wl["reconciled_committed"]), 1)
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["coin_book"]["total_issued_coin"], 1_000)
        self.assertTrue(cbs.get_central_bank_status(now=self.t0)["invariant_ok"])

        # 3. Monthly interest (bank + work) crash sebelum COMMITTED pada target work.
        with patch.object(cbs, "write_json_atomic", side_effect=_fail_on_nth_cb_write(4)):
            with self.assertRaises(OSError):
                cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
        self.assertEqual(cbs.get_central_bank_status(now=self.t0)["pending_count"], 1)
        r_mi = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(r_mi["reconciled_committed"]), 1)
        st_mi = cbs.get_central_bank_status(now=self.t0)
        self.assertIn("bank:2026-12", st_mi["interest_runs"])
        self.assertIn("work:2026-12", st_mi["interest_runs"])
        self.assertTrue(st_mi["invariant_ok"])

        # 4. Bank repay crash sebelum COMMITTED.
        with patch.object(cbs, "write_json_atomic", side_effect=_fail_on_nth_cb_write(2)):
            with self.assertRaises(OSError):
                cbs.repay_bank_obligation_rp(
                    self.sovereign, 20_000, "Crash commit bank repay", "cb:rc:br", now=self.t0
                )
        r_br = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(r_br["reconciled_committed"]), 1)

        # 5. Work repay crash sebelum COMMITTED.
        with patch.object(cbs, "write_json_atomic", side_effect=_fail_on_nth_cb_write(2)):
            with self.assertRaises(OSError):
                cbs.repay_work_coin_obligation(
                    self.sovereign, 200, "Crash commit work repay", "cb:rc:wr", now=self.t0
                )
        r_wr = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(len(r_wr["reconciled_committed"]), 1)

        # Rekonsiliasi ulang bersifat no-op.
        noop = cbs.reconcile_pending_txs(now=self.t0)
        self.assertEqual(noop["checked"], 0)
        self.assertEqual(noop["pending_remaining"], 0)

        final_st = cbs.get_central_bank_status(now=self.t0)
        self.assertEqual(final_st["rupiah_book"]["outstanding_principal_rp"], 80_000)
        self.assertEqual(final_st["rupiah_book"]["total_interest_burned_rp"], 1_000)
        self.assertEqual(final_st["coin_book"]["outstanding_principal_coin"], 800)
        self.assertEqual(final_st["coin_book"]["total_interest_burned_coin"], 10)
        self.assertTrue(final_st["invariant_ok"])

    # ═══════════════════════════════════════════════════════════════
    # 6. FREEZE GATES, URUTAN LOCK BAKU, & OTORISASI FAIL-CLOSED
    # ═══════════════════════════════════════════════════════════════

    def test_freeze_gates_and_cross_isolation(self) -> None:
        # Bank Freeze aktif -> operasi bank diblokir, work tetap jalan.
        bank_service.set_control_plane_client(
            _FakeControlPlaneClient(bank_gateway_allowed=False, work_allowed=True)
        )
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.inject_bank_loan_rp(self.sovereign, 10_000, "Freeze bank", "cb:fz:b1", now=self.t0)
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.repay_bank_obligation_rp(self.sovereign, 1_000, "Freeze bank", "cb:fz:b2", now=self.t0)
        cbs.inject_work_coin_loan(self.sovereign, 100, "Work tetap aktif", "cb:fz:w1", now=self.t0)
        r_mixed1 = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
        self.assertEqual(r_mixed1["results"]["bank"]["status"], "BLOCKED_BY_FREEZE")
        self.assertNotIn("bank:2026-12", self._read_cb()["interest_runs"])
        self.assertEqual(r_mixed1["results"]["work"]["status"], "PAID")

        # Work Freeze aktif -> operasi work diblokir, bank tetap jalan.
        bank_service.set_control_plane_client(
            _FakeControlPlaneClient(bank_gateway_allowed=True, work_allowed=False)
        )
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.inject_work_coin_loan(self.sovereign, 100, "Freeze work", "cb:fz:w2", now=self.t0)
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.repay_work_coin_obligation(self.sovereign, 10, "Freeze work", "cb:fz:w3", now=self.t0)
        cbs.inject_bank_loan_rp(self.sovereign, 10_000, "Bank tetap aktif", "cb:fz:b3", now=self.t0)
        r_mixed2 = cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
        self.assertEqual(r_mixed2["results"]["bank"]["status"], "PAID")
        self.assertEqual(r_mixed2["results"]["work"]["status"], "ALREADY_RUN")

        # Global Freeze / IPC error -> semua target diblokir fail-closed.
        bank_service.set_control_plane_client(
            _FakeControlPlaneClient(exc=RuntimeError("IPC down"))
        )
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.inject_bank_loan_rp(self.sovereign, 10_000, "IPC putus", "cb:fz:ipc-b", now=self.t0)
        with self.assertRaises(cbs.CentralBankFreezeError):
            cbs.inject_work_coin_loan(self.sovereign, 100, "IPC putus", "cb:fz:ipc-w", now=self.t0)

    def test_strict_lock_acquisition_order(self) -> None:
        recorded: list[str] = []
        real_cbs_get = cbs.get_process_file_lock
        real_wcp_get = wcp.get_process_file_lock

        def _track_cbs(lock_path: str, timeout: float = 15.0):
            recorded.append(Path(lock_path).name)
            return real_cbs_get(lock_path, timeout=timeout)

        def _track_wcp(lock_path: str, timeout: float = 15.0):
            recorded.append(Path(lock_path).name)
            return real_wcp_get(lock_path, timeout=timeout)

        with patch.object(cbs, "get_process_file_lock", side_effect=_track_cbs), patch.object(
            wcp, "get_process_file_lock", side_effect=_track_wcp
        ):
            recorded.clear()
            cbs.inject_bank_loan_rp(self.sovereign, 50_000, "Uji urutan bank", "cb:lk:b", now=self.t0)
            self.assertEqual(recorded, ["central_bank.json.lock", ".bank.lock"])

            recorded.clear()
            cbs.inject_work_coin_loan(self.sovereign, 500, "Uji urutan work", "cb:lk:w", now=self.t0)
            self.assertEqual(recorded[:2], ["central_bank.json.lock", "work_coin_pool.json.lock"])
            self.assertNotIn(".bank.lock", recorded)

            recorded.clear()
            cbs.run_monthly_interest(self.sovereign, "2026-12", now=self.t0, target="all")
            self.assertEqual(
                recorded[:3],
                ["central_bank.json.lock", ".bank.lock", "work_coin_pool.json.lock"],
            )

    def test_fail_closed_sovereign_authorization(self) -> None:
        unauthorized_actors = [
            None,
            "",
            "raw_admin_name",
            {"role": "work_admin", "username": "wadmin"},
            {"role": "bank_admin", "username": "badmin"},
            {"role": "hrd", "username": "hrd_user"},
            {"role": "worker", "username": "worker1"},
            {"role": "customer", "username": "cust1"},
            {"role": "user", "username": "user1"},
            {"bundle": "Observer", "actor": "obs"},
            {"bundle": "Operator", "actor": "op"},
            {"bundle": "Sovereign", "authenticated": False, "actor": "anon"},
            {"bundle": "Sovereign", "surface": "work", "actor": "wrong_surface"},
        ]

        for actor in unauthorized_actors:
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"fx actor={actor!r}"):
                cbs.update_celeste_fx_rate(actor, 1_050, "Tidak sah", now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"bps actor={actor!r}"):
                cbs.update_interest_rates(actor, bank_bps=150, now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"bl actor={actor!r}"):
                cbs.inject_bank_loan_rp(actor, 1_000, "Tidak sah", "cb:auth:bl", now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"wl actor={actor!r}"):
                cbs.inject_work_coin_loan(actor, 10, "Tidak sah", "cb:auth:wl", now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"br actor={actor!r}"):
                cbs.repay_bank_obligation_rp(actor, 100, "Tidak sah", "cb:auth:br", now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"wr actor={actor!r}"):
                cbs.repay_work_coin_obligation(actor, 10, "Tidak sah", "cb:auth:wr", now=self.t0)
            with self.assertRaises(cbs.CentralBankAuthorizationError, msg=f"mi actor={actor!r}"):
                cbs.run_monthly_interest(actor, "2026-12", now=self.t0)

        with self.assertRaises(cbs.CentralBankAuthorizationError):
            cbs.reconcile_pending_txs(actor={"role": "work_admin", "username": "wadmin"})

        # IPC Sovereign token & auth_verifier eksplisit diterima.
        bank_service.set_control_plane_client(
            _FakeControlPlaneClient(sovereign_token="SOV-TOK-VALID")
        )
        with self.assertRaises(cbs.CentralBankAuthorizationError):
            cbs.update_interest_rates("WRONG-TOK", bank_bps=120, now=self.t0)
        res_tok = cbs.update_interest_rates("SOV-TOK-VALID", bank_bps=120, now=self.t0)
        self.assertEqual(res_tok["actor"], "control_sovereign")
        self.assertNotIn("SOV-TOK-VALID", self.cb_path.read_text(encoding="utf-8"))

        with self.assertRaises(cbs.CentralBankAuthorizationError):
            cbs.update_interest_rates(
                {"username": "custom"},
                work_bps=150,
                auth_verifier=lambda _a: False,
                now=self.t0,
            )
        res_ver = cbs.update_interest_rates(
            {"username": "custom_sov"},
            work_bps=150,
            auth_verifier=lambda _a: True,
            now=self.t0,
        )
        self.assertEqual(res_ver["work_monthly_interest_bps"], 150)


if __name__ == "__main__":
    unittest.main()
