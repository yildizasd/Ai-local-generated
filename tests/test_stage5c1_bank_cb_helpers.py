"""Unit tests Tahap 5C-1 untuk helper `ledger["treasury"]` Bank Sentral di `bank_service.py`.

Seluruh pengujian berjalan terisolasi pada `TemporaryDirectory` tanpa menyentuh
`D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import file_lock


_WIB = timezone(timedelta(hours=7))


class Stage5C1BankCentralBankHelpersTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-5c1-cb-")))
        self.users_path = self.root / "bank_users.json"
        self.sessions_path = self.root / "bank_sessions.json"
        self.secret_path = self.root / ".bank_browser_secret"
        self.ledger_path = self.root / "bank_ledger.json"
        self.key_path = self.root / ".billing_card_key"

        stack.enter_context(
            patch.multiple(
                bank_service,
                DATA_FOLDER=str(self.root),
                BANK_USERS_PATH=str(self.users_path),
                BANK_SESSIONS_PATH=str(self.sessions_path),
                BANK_SECRET_PATH=str(self.secret_path),
                BANK_LEDGER_PATH=str(self.ledger_path),
                BILLING_KEY_PATH=str(self.key_path),
            )
        )
        bank_service.set_control_plane_client(None)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin",
            "AdminPass123!",
            "AdminPass123!",
            display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.user_token = bank_service.register_bank_customer(
            "nasabah_cb",
            "UserPass123!",
            "UserPass123!",
            display_name="Nasabah Uji",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.user_token, 5_000_000, "Deposit awal")
        self.assertTrue(ok, msg)

        # Seed system_accounts agar bisa membuktikan helper CB tidak pernah menyentuhnya.
        ledger = self._read_ledger()
        ledger["system_accounts"]["company_cash"]["balance_rp"] = 2_500_000
        ledger["system_accounts"]["issuance_account"]["balance_rp"] = -2_500_000
        self._write_ledger(ledger)

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _today_wib_iso(self) -> str:
        return datetime.combine(date.today(), datetime.min.time(), tzinfo=_WIB).replace(
            hour=10, minute=15, second=30
        ).isoformat(timespec="seconds")

    # ═══════════════════════════════════════════════════════════════
    # 1. PINJAMAN BANK SENTRAL (CENTRAL_BANK_LOAN_IN)
    # ═══════════════════════════════════════════════════════════════

    def test_apply_cb_treasury_loan_credits_treasury_only_and_not_organic_revenue(self) -> None:
        before = self._read_ledger()
        system_accounts_before = copy.deepcopy(before["system_accounts"])
        accounts_before = copy.deepcopy(before["accounts"])
        treasury_before = int(before["treasury"]["balance_rp"])

        # Tambahkan 1 pendapatan organik hari ini sebagai kontrol.
        with bank_service._bank_lock:
            l_org = bank_service._load_ledger_unlocked(strict=True)
            bank_service._append_treasury_mutation(
                l_org,
                "MONTHLY_ADMIN_FEE",
                "Biaya admin kontrol",
                5_000,
                timestamp_iso=self._today_wib_iso(),
            )
            bank_service._save_ledger_unlocked(l_org)

        # Panggilan normal (mengambil _bank_lock internal).
        ts_wib = self._today_wib_iso()
        receipt = bank_service.apply_cb_treasury_loan(
            tx_id="CB-LOAN-001",
            idempotency_key="cb:loan:001",
            amount_rp=1_000_000,
            reason="Injeksi likuiditas tahap 5C-1",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertFalse(receipt["idempotent_replay"])
        self.assertEqual(receipt["op"], "cb_treasury_loan")
        self.assertEqual(receipt["tx_type"], "CENTRAL_BANK_LOAN_IN")
        self.assertEqual(receipt["amount_rp"], 1_000_000)
        self.assertEqual(receipt["balance_before_rp"], treasury_before + 5_000)
        self.assertEqual(receipt["balance_after_rp"], treasury_before + 1_005_000)
        self.assertEqual(receipt["executed_at_wib"], ts_wib)
        self.assertEqual(len(receipt["mutation_ids"]), 1)

        # Panggilan saat _bank_lock sudah dipegang (re-entrant lock_held=False & lock_held=True).
        with bank_service._bank_lock:
            r2 = bank_service.apply_cb_treasury_loan(
                tx_id="CB-LOAN-002",
                idempotency_key="cb:loan:002",
                amount_rp=250_000,
                reason="Uji re-entrant lock",
                actor="central_bank",
                executed_at_wib=ts_wib,
                lock_held=False,
            )
            r3 = bank_service.apply_cb_treasury_loan(
                tx_id="CB-LOAN-003",
                idempotency_key="cb:loan:003",
                amount_rp=150_000,
                reason="Uji lock_held=True",
                actor="central_bank",
                executed_at_wib=ts_wib,
                lock_held=True,
            )
        self.assertFalse(r2["idempotent_replay"])
        self.assertFalse(r3["idempotent_replay"])

        after = self._read_ledger()
        self.assertEqual(after["treasury"]["balance_rp"], treasury_before + 1_405_000)
        self.assertEqual(after["treasury"]["totals_by_type"]["CENTRAL_BANK_LOAN_IN"], 1_400_000)
        self.assertEqual(after["treasury"]["mutations"][0]["type"], "CENTRAL_BANK_LOAN_IN")
        self.assertEqual(after["system_accounts"], system_accounts_before)
        self.assertEqual(after["accounts"]["nasabah_cb"]["balance_rp"], accounts_before["nasabah_cb"]["balance_rp"])
        self.assertIn("CENTRAL_BANK_LOAN_IN", bank_service._TREASURY_NON_REVENUE_TYPES)
        self.assertIn("CENTRAL_BANK_INTEREST", bank_service._TREASURY_NON_REVENUE_TYPES)
        self.assertIn("CENTRAL_BANK_REPAYMENT", bank_service._TREASURY_NON_REVENUE_TYPES)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        # Hanya MONTHLY_ADMIN_FEE (5.000) yang dihitung sebagai earned_today_rp.
        self.assertEqual(report["earned_today_rp"], 5_000)
        self.assertEqual(report["central_bank_loan_in_total_rp"], 1_400_000)
        self.assertEqual(report["central_bank_interest_total_rp"], 0)
        self.assertEqual(report["central_bank_repayment_total_rp"], 0)
        self.assertEqual(report["tax_and_fee_income_total_rp"], 5_000)

    # ═══════════════════════════════════════════════════════════════
    # 2. IDEMPOTENSI cb_processed_tx_keys & has_cb_treasury_tx_key
    # ═══════════════════════════════════════════════════════════════

    def test_idempotency_cb_processed_tx_keys_and_has_key_read_only(self) -> None:
        # Kasus 1: file belum ada -> read-only, tidak membuat file atau .bank.lock.
        missing_dir = self.root / "empty_bank"
        missing_dir.mkdir()
        missing_ledger = missing_dir / "bank_ledger.json"
        missing_lock = missing_dir / ".bank.lock"
        self.assertIsNone(
            bank_service.has_cb_treasury_tx_key("cb:missing", ledger_path=str(missing_ledger))
        )
        self.assertFalse(missing_ledger.exists())
        self.assertFalse(missing_lock.exists())

        # Kasus 2: file legacy tanpa cb_processed_tx_keys -> read-only, byte tidak berubah.
        legacy = self._read_ledger()
        legacy["treasury"].pop("cb_processed_tx_keys", None)
        self._write_ledger(legacy)
        raw_before = self.ledger_path.read_bytes()
        self.assertIsNone(bank_service.has_cb_treasury_tx_key("cb:not-found"))
        self.assertEqual(self.ledger_path.read_bytes(), raw_before)

        # Loan pertama + lookup + replay.
        ts_wib = self._today_wib_iso()
        loan1 = bank_service.apply_cb_treasury_loan(
            tx_id="CB-L-10",
            idempotency_key="cb:idem:loan-10",
            amount_rp=500_000,
            reason="Pinjaman awal idempoten",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertFalse(loan1["idempotent_replay"])
        stored_loan = bank_service.has_cb_treasury_tx_key("cb:idem:loan-10")
        self.assertIsInstance(stored_loan, dict)
        self.assertEqual(stored_loan["tx_id"], "CB-L-10")
        self.assertEqual(stored_loan["amount_rp"], 500_000)

        ledger_after_loan = self._read_ledger()
        loan_replay = bank_service.apply_cb_treasury_loan(
            tx_id="CB-L-10",
            idempotency_key="cb:idem:loan-10",
            amount_rp=500_000,
            reason="Pinjaman awal idempoten",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertTrue(loan_replay["idempotent_replay"])
        self.assertEqual(loan_replay["mutation_ids"], loan1["mutation_ids"])
        self.assertEqual(self._read_ledger(), ledger_after_loan)

        # Debit menghabiskan seluruh saldo -> replay tetap mengembalikan receipt lama meski saldo sekarang 0.
        debit1 = bank_service.apply_cb_treasury_debit(
            tx_id="CB-D-10",
            idempotency_key="cb:idem:debit-10",
            interest_paid_rp=100_000,
            principal_repaid_rp=400_000,
            reason="Pelunasan penuh",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertFalse(debit1["idempotent_replay"])
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 0)
        stored_debit = bank_service.has_cb_treasury_tx_key("cb:idem:debit-10")
        self.assertIsInstance(stored_debit, dict)
        self.assertEqual(stored_debit["total_debit_rp"], 500_000)

        ledger_after_debit = self._read_ledger()
        debit_replay = bank_service.apply_cb_treasury_debit(
            tx_id="CB-D-10",
            idempotency_key="cb:idem:debit-10",
            interest_paid_rp=100_000,
            principal_repaid_rp=400_000,
            reason="Pelunasan penuh",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertTrue(debit_replay["idempotent_replay"])
        self.assertEqual(debit_replay["mutation_ids"], debit1["mutation_ids"])
        self.assertEqual(self._read_ledger(), ledger_after_debit)

        # Konflik payload pada idempotency_key yang sama wajib ditolak.
        with self.assertRaises(ValueError):
            bank_service.apply_cb_treasury_loan(
                tx_id="CB-L-10",
                idempotency_key="cb:idem:loan-10",
                amount_rp=600_000,
                reason="Nominal berbeda",
                actor="central_bank",
                executed_at_wib=ts_wib,
            )
        with self.assertRaises(ValueError):
            bank_service.apply_cb_treasury_debit(
                tx_id="CB-L-10",
                idempotency_key="cb:idem:loan-10",
                interest_paid_rp=100_000,
                principal_repaid_rp=0,
                reason="Jenis operasi berbeda",
                actor="central_bank",
                executed_at_wib=ts_wib,
            )
        with self.assertRaises(ValueError):
            bank_service.apply_cb_treasury_debit(
                tx_id="CB-D-10",
                idempotency_key="cb:idem:debit-10",
                interest_paid_rp=200_000,
                principal_repaid_rp=300_000,
                reason="Komposisi berbeda",
                actor="central_bank",
                executed_at_wib=ts_wib,
            )
        self.assertEqual(self._read_ledger(), ledger_after_debit)

    # ═══════════════════════════════════════════════════════════════
    # 3. DEBIT BUNGA, POKOK, CAMPURAN (2 MUTASI / 1 ATOMIC WRITE), & KURANG SALDO
    # ═══════════════════════════════════════════════════════════════

    def test_apply_cb_treasury_debit_interest_principal_mixed_and_insufficient(self) -> None:
        ts_wib = self._today_wib_iso()
        ledger = self._read_ledger()
        system_accounts_before = copy.deepcopy(ledger["system_accounts"])
        accounts_before = copy.deepcopy(ledger["accounts"])
        ledger["treasury"]["balance_rp"] = 1_000_000
        self._write_ledger(ledger)

        # A. Hanya bunga (100.000).
        r_int = bank_service.apply_cb_treasury_debit(
            tx_id="CB-D-INT",
            idempotency_key="cb:debit:int",
            interest_paid_rp=100_000,
            principal_repaid_rp=0,
            reason="Bunga saja",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertEqual(r_int["tx_types"], ["CENTRAL_BANK_INTEREST"])
        self.assertEqual(len(r_int["mutation_ids"]), 1)
        self.assertEqual(r_int["balance_after_rp"], 900_000)

        # B. Hanya pokok (200.000).
        r_prin = bank_service.apply_cb_treasury_debit(
            tx_id="CB-D-PRIN",
            idempotency_key="cb:debit:prin",
            interest_paid_rp=0,
            principal_repaid_rp=200_000,
            reason="Pokok saja",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        self.assertEqual(r_prin["tx_types"], ["CENTRAL_BANK_REPAYMENT"])
        self.assertEqual(len(r_prin["mutation_ids"]), 1)
        self.assertEqual(r_prin["balance_after_rp"], 700_000)

        # C. Saldo kurang (cukup untuk bunga 500k, kurang untuk total 750k) -> fail-closed.
        raw_before_fail = self.ledger_path.read_bytes()
        with self.assertRaises(ValueError):
            bank_service.apply_cb_treasury_debit(
                tx_id="CB-D-FAIL",
                idempotency_key="cb:debit:fail",
                interest_paid_rp=500_000,
                principal_repaid_rp=250_000,
                reason="Melebihi saldo treasury",
                actor="central_bank",
                executed_at_wib=ts_wib,
            )
        self.assertEqual(self.ledger_path.read_bytes(), raw_before_fail)
        self.assertIsNone(bank_service.has_cb_treasury_tx_key("cb:debit:fail"))

        # D. Pelunasan campuran menghabiskan kas tepat ke 0 -> tepat 2 mutasi dalam 1 atomic write.
        real_write_json_atomic = file_lock.write_json_atomic
        with patch.object(
            bank_service, "_write_json_atomic", wraps=real_write_json_atomic
        ) as mock_write:
            r_mix = bank_service.apply_cb_treasury_debit(
                tx_id="CB-D-MIX",
                idempotency_key="cb:debit:mix",
                interest_paid_rp=150_000,
                principal_repaid_rp=550_000,
                reason="Pelunasan campuran",
                actor="central_bank",
                executed_at_wib=ts_wib,
            )
        self.assertEqual(mock_write.call_count, 1)
        self.assertEqual(
            r_mix["tx_types"], ["CENTRAL_BANK_INTEREST", "CENTRAL_BANK_REPAYMENT"]
        )
        self.assertEqual(len(r_mix["mutation_ids"]), 2)
        self.assertEqual(r_mix["balance_before_rp"], 700_000)
        self.assertEqual(r_mix["balance_after_rp"], 0)

        after = self._read_ledger()
        # mutations[0] adalah yang terbaru (pokok), mutations[1] adalah bunga.
        mut_prin, mut_int = after["treasury"]["mutations"][:2]
        self.assertEqual(mut_int["type"], "CENTRAL_BANK_INTEREST")
        self.assertEqual(mut_int["amount_rp"], -150_000)
        self.assertEqual(mut_int["balance_after_rp"], 550_000)
        self.assertEqual(mut_prin["type"], "CENTRAL_BANK_REPAYMENT")
        self.assertEqual(mut_prin["amount_rp"], -550_000)
        self.assertEqual(mut_prin["balance_after_rp"], 0)
        self.assertEqual(after["treasury"]["balance_rp"], 0)
        self.assertEqual(after["treasury"]["totals_by_type"]["CENTRAL_BANK_INTEREST"], -250_000)
        self.assertEqual(after["treasury"]["totals_by_type"]["CENTRAL_BANK_REPAYMENT"], -750_000)
        self.assertEqual(after["system_accounts"], system_accounts_before)
        self.assertEqual(after["accounts"]["nasabah_cb"]["balance_rp"], accounts_before["nasabah_cb"]["balance_rp"])

    # ═══════════════════════════════════════════════════════════════
    # 4. VALIDASI INPUT FAIL-CLOSED
    # ═══════════════════════════════════════════════════════════════

    def test_fail_closed_input_validation(self) -> None:
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = 500_000
        self._write_ledger(ledger)
        raw_before = self.ledger_path.read_bytes()
        ts_wib = self._today_wib_iso()

        bad_amounts = [True, False, 1000.0, 12.5, 0, -1, -50_000, None, "1000"]
        for bad in bad_amounts:
            with self.assertRaises(ValueError, msg=f"loan amount={bad!r}"):
                bank_service.apply_cb_treasury_loan(
                    "CB-BAD", "cb:bad:loan", bad, "Alasan valid", "central_bank", ts_wib
                )

        bad_debit_parts = [True, False, 100.0, 0.5, -1, -100, None, "100"]
        for bad in bad_debit_parts:
            with self.assertRaises(ValueError, msg=f"debit interest={bad!r}"):
                bank_service.apply_cb_treasury_debit(
                    "CB-BAD", "cb:bad:int", bad, 0, "Alasan valid", "central_bank", ts_wib
                )
            with self.assertRaises(ValueError, msg=f"debit principal={bad!r}"):
                bank_service.apply_cb_treasury_debit(
                    "CB-BAD", "cb:bad:prin", 0, bad, "Alasan valid", "central_bank", ts_wib
                )

        # Total debit == 0 wajib ditolak.
        with self.assertRaises(ValueError):
            bank_service.apply_cb_treasury_debit(
                "CB-BAD", "cb:bad:zero", 0, 0, "Alasan valid", "central_bank", ts_wib
            )

        # Text & idempotency key kosong / whitespace / non-str / control char.
        for bad_text in ["", "   ", None, 123, "abc\nxyz", "abc\x00xyz"]:
            with self.assertRaises(ValueError):
                bank_service.has_cb_treasury_tx_key(bad_text)
            with self.assertRaises(ValueError):
                bank_service.apply_cb_treasury_loan(
                    "CB-BAD", bad_text, 1000, "Alasan valid", "central_bank", ts_wib
                )
            with self.assertRaises(ValueError):
                bank_service.apply_cb_treasury_loan(
                    bad_text, "cb:bad:txid", 1000, "Alasan valid", "central_bank", ts_wib
                )
            with self.assertRaises(ValueError):
                bank_service.apply_cb_treasury_loan(
                    "CB-BAD", "cb:bad:reason", 1000, bad_text, "central_bank", ts_wib
                )
            with self.assertRaises(ValueError):
                bank_service.apply_cb_treasury_loan(
                    "CB-BAD", "cb:bad:actor", 1000, "Alasan valid", bad_text, ts_wib
                )

        # executed_at_wib tidak valid.
        for bad_ts in ["", "   ", "bukan-tanggal", 12345]:
            with self.assertRaises(ValueError):
                bank_service.apply_cb_treasury_loan(
                    "CB-BAD", "cb:bad:ts", 1000, "Alasan valid", "central_bank", bad_ts
                )

        self.assertEqual(self.ledger_path.read_bytes(), raw_before)

    # ═══════════════════════════════════════════════════════════════
    # 5. BACKWARD-COMPATIBILITY get_bank_treasury_report()
    # ═══════════════════════════════════════════════════════════════

    def test_get_bank_treasury_report_backward_compatible_legacy_ledger(self) -> None:
        ts_wib = self._today_wib_iso()
        legacy = self._read_ledger()
        legacy["treasury"] = {
            "balance_rp": 25_000,
            "mutations": [
                {
                    "id": "TR-LEGACY-1",
                    "time": ts_wib,
                    "type": "BIAYA_TRANSFER",
                    "description": "Biaya transfer legacy",
                    "amount_rp": 25_000,
                    "balance_after_rp": 25_000,
                }
            ],
            "totals_by_type": {"BIAYA_TRANSFER": 25_000},
            # Sengaja tanpa cb_processed_tx_keys dan tanpa CENTRAL_BANK_*
        }
        self._write_ledger(legacy)

        rep_legacy = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(rep_legacy["balance_rp"], 25_000)
        self.assertEqual(rep_legacy["earned_today_rp"], 25_000)
        self.assertEqual(rep_legacy["transfer_fee_total_rp"], 25_000)
        self.assertEqual(rep_legacy["central_bank_loan_in_total_rp"], 0)
        self.assertEqual(rep_legacy["central_bank_interest_total_rp"], 0)
        self.assertEqual(rep_legacy["central_bank_repayment_total_rp"], 0)

        # Lanjutkan dengan mutasi loan + debit campuran pada ledger legacy.
        bank_service.apply_cb_treasury_loan(
            tx_id="CB-LEG-LOAN",
            idempotency_key="cb:leg:loan",
            amount_rp=300_000,
            reason="Uji kompatibilitas legacy",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )
        bank_service.apply_cb_treasury_debit(
            tx_id="CB-LEG-DEBIT",
            idempotency_key="cb:leg:debit",
            interest_paid_rp=20_000,
            principal_repaid_rp=80_000,
            reason="Pelunasan legacy",
            actor="central_bank",
            executed_at_wib=ts_wib,
        )

        rep_after = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(rep_after["balance_rp"], 225_000)
        self.assertEqual(rep_after["earned_today_rp"], 25_000)
        self.assertEqual(rep_after["tax_and_fee_income_total_rp"], 25_000)
        self.assertEqual(rep_after["central_bank_loan_in_total_rp"], 300_000)
        self.assertEqual(rep_after["central_bank_interest_total_rp"], -20_000)
        self.assertEqual(rep_after["central_bank_repayment_total_rp"], -80_000)


if __name__ == "__main__":
    unittest.main()
