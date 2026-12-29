"""Unit tests Tahap 5D-1 untuk label, ringkasan, dan filter `CENTRAL_BANK_*` di UI `/bank`.

Seluruh pengujian berjalan terisolasi pada `TemporaryDirectory` tanpa menyentuh
`D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
from datetime import date, datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_admin_features
import bank_service
import config


_WIB = timezone(timedelta(hours=7))
_CB_TYPES = (
    "CENTRAL_BANK_LOAN_IN",
    "CENTRAL_BANK_INTEREST",
    "CENTRAL_BANK_REPAYMENT",
)


class Stage5D1BankCentralBankUiTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-5d1-bank-cb-ui-")))
        self.users_dir = self.root / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.users_path = self.root / "bank_users.json"
        self.sessions_path = self.root / "bank_sessions.json"
        self.secret_path = self.root / ".bank_browser_secret"
        self.ledger_path = self.root / "bank_ledger.json"
        self.key_path = self.root / ".billing_card_key"

        stack.enter_context(
            patch.multiple(
                config,
                DATA_FOLDER=str(self.root),
                USERS_FOLDER=str(self.users_dir),
            )
        )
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
        stack.enter_context(patch.object(bank_service, "_sync_to_dev_vault", return_value=None))
        bank_service.set_control_plane_client(None)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin",
            "AdminPass123!",
            "AdminPass123!",
            display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.user_token = bank_service.register_bank_customer(
            "nasabah_cb_ui",
            "UserPass123!",
            "UserPass123!",
            display_name="Nasabah UI",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.user_token, 2_000_000, "Deposit awal")
        self.assertTrue(ok, msg)

        ledger = self._read_ledger()
        ledger["system_accounts"]["company_cash"]["balance_rp"] = 5_000_000
        ledger["system_accounts"]["issuance_account"]["balance_rp"] = -5_000_000
        self._write_ledger(ledger)

        self.portal = self._import_bank_portal()

    def _import_bank_portal(self):
        if "bank_portal" in sys.modules:
            return sys.modules["bank_portal"]
        return importlib.import_module("bank_portal")

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _today_wib_iso(self, hour: int = 11, minute: int = 0) -> str:
        return datetime.combine(date.today(), datetime.min.time(), tzinfo=_WIB).replace(
            hour=hour, minute=minute, second=0
        ).isoformat(timespec="seconds")

    def _seed_cb_mutations(self) -> dict:
        bank_service.apply_cb_treasury_loan(
            tx_id="CB-LOAN-001",
            idempotency_key="idem-cb-ui-loan-1",
            amount_rp=10_000_000,
            reason="Suntikan likuiditas uji UI",
            actor="sovereign_admin",
            executed_at_wib=self._today_wib_iso(10, 0),
        )
        bank_service.apply_cb_treasury_debit(
            tx_id="CB-DEBIT-001",
            idempotency_key="idem-cb-ui-debit-1",
            interest_paid_rp=250_000,
            principal_repaid_rp=3_000_000,
            reason="Pembayaran bunga & cicilan pokok uji UI",
            actor="sovereign_admin",
            executed_at_wib=self._today_wib_iso(10, 30),
        )
        return bank_service.get_bank_treasury_report(self.admin_token)

    def test_labels_and_auth_output_count_preserved(self) -> None:
        self.assertEqual(self.portal.AUTH_OUTPUT_COUNT, 71)

        mut_labels = self.portal._MUTATION_TYPE_LABELS
        self.assertIn("PAYROLL_SALARY", mut_labels)
        self.assertIn("PAYROLL_TAX", mut_labels)
        for tx_type in _CB_TYPES:
            self.assertIn(tx_type, mut_labels)
            self.assertIn(tx_type, mut_labels[tx_type])
        self.assertIn("Pinjaman Bank Sentral", mut_labels["CENTRAL_BANK_LOAN_IN"])
        self.assertIn("Bunga Bank Sentral", mut_labels["CENTRAL_BANK_INTEREST"])
        self.assertIn("Pelunasan Pokok Bank Sentral", mut_labels["CENTRAL_BANK_REPAYMENT"])

        act_labels = bank_admin_features._ACTION_LABELS
        self.assertIn("PAYROLL_SALARY", act_labels)
        self.assertIn("PAYROLL_TAX", act_labels)
        self.assertEqual(act_labels["CENTRAL_BANK_LOAN_IN"], "Pinjaman Bank Sentral")
        self.assertEqual(act_labels["CENTRAL_BANK_INTEREST"], "Bunga Bank Sentral")
        self.assertEqual(act_labels["CENTRAL_BANK_REPAYMENT"], "Pelunasan Pokok Bank Sentral")

    def test_treasury_summary_shows_cb_totals_without_polluting_revenue_or_company_cash(self) -> None:
        before_sys = copy.deepcopy(self._read_ledger()["system_accounts"])
        report = self._seed_cb_mutations()
        after_sys = self._read_ledger()["system_accounts"]

        self.assertEqual(report["earned_today_rp"], 0)
        self.assertEqual(report["tax_and_fee_income_total_rp"], 0)
        self.assertEqual(report["central_bank_loan_in_total_rp"], 10_000_000)
        self.assertEqual(report["central_bank_interest_total_rp"], -250_000)
        self.assertEqual(report["central_bank_repayment_total_rp"], -3_000_000)
        self.assertEqual(after_sys, before_sys)

        md = self.portal._render_treasury_summary_md(report)
        self.assertIn("Arus Bank Sentral", md)
        self.assertIn("non-pendapatan organik", md)
        self.assertIn("Pinjaman Masuk **Rp 10.000.000**", md)
        self.assertIn("Bunga Dibayar **Rp 250.000**", md)
        self.assertIn("Pelunasan Pokok **Rp 3.000.000**", md)
        self.assertNotIn("-Rp 250.000", md)
        self.assertNotIn("-Rp 3.000.000", md)

    def test_treasury_filter_matches_cb_codes_and_human_labels_and_placeholder_updated(self) -> None:
        report = self._seed_cb_mutations()
        mutations = report["mutations"]

        for kw, expected_type in (
            ("CENTRAL_BANK_LOAN_IN", "CENTRAL_BANK_LOAN_IN · Pinjaman Bank Sentral"),
            ("CENTRAL_BANK_INTEREST", "CENTRAL_BANK_INTEREST · Bunga Bank Sentral"),
            ("CENTRAL_BANK_REPAYMENT", "CENTRAL_BANK_REPAYMENT · Pelunasan Pokok Bank Sentral"),
            ("· Pinjaman Bank Sentral", "CENTRAL_BANK_LOAN_IN · Pinjaman Bank Sentral"),
            ("Bunga Bank Sentral", "CENTRAL_BANK_INTEREST · Bunga Bank Sentral"),
            ("Pelunasan Pokok", "CENTRAL_BANK_REPAYMENT · Pelunasan Pokok Bank Sentral"),
        ):
            rows = self.portal._format_mutations(mutations, keyword=kw)
            self.assertEqual(len(rows), 1, f"Keyword {kw!r} harus mengembalikan tepat 1 baris")
            self.assertEqual(rows[0][1], expected_type)

        # Frasa "Pinjaman Bank Sentral" juga muncul pada deskripsi pelunasan pokok.
        loan_phrase_rows = self.portal._format_mutations(mutations, keyword="Pinjaman Bank Sentral")
        self.assertEqual(
            {r[1] for r in loan_phrase_rows},
            {
                "CENTRAL_BANK_LOAN_IN · Pinjaman Bank Sentral",
                "CENTRAL_BANK_REPAYMENT · Pelunasan Pokok Bank Sentral",
            },
        )

        all_cb_rows = self.portal._format_mutations(mutations, keyword="CENTRAL_BANK")
        self.assertEqual(len(all_cb_rows), 3)

        admin_html, summary_md, filtered_rows = self.portal.handle_treasury_filter(
            self.admin_token, "CENTRAL_BANK_INTEREST"
        )
        self.assertIn("Arus Bank Sentral (Non-Pendapatan Organik)", admin_html)
        self.assertIn("Bunga Dibayar **Rp 250.000**", summary_md)
        self.assertEqual(len(filtered_rows), 1)
        self.assertEqual(filtered_rows[0][1], "CENTRAL_BANK_INTEREST · Bunga Bank Sentral")
        self.assertEqual(filtered_rows[0][3], "-Rp 250.000")

        src = Path(self.portal.__file__).read_text(encoding="utf-8")
        marker = 'label="Filter Keterangan, Tipe, atau Tanggal Mutasi Kas",'
        idx = src.find(marker)
        self.assertNotEqual(idx, -1)
        placeholder_snippet = src[idx : idx + 600]
        for tx_type in _CB_TYPES:
            self.assertIn(tx_type, placeholder_snippet)

    def test_admin_overview_html_and_override_log_escape_strictly(self) -> None:
        report = self._seed_cb_mutations()
        overview_html = bank_admin_features.render_admin_tier_overview_html(report)
        self.assertIn("Arus Bank Sentral (Non-Pendapatan Organik)", overview_html)
        self.assertIn("Pinjaman Masuk Bank Sentral", overview_html)
        self.assertIn("Rp 10.000.000", overview_html)
        self.assertIn("Bunga Bank Sentral Dibayar", overview_html)
        self.assertIn("Rp 250.000", overview_html)
        self.assertIn("Pelunasan Pokok Bank Sentral", overview_html)
        self.assertIn("Rp 3.000.000", overview_html)
        self.assertNotIn("-Rp 250.000", overview_html)
        self.assertNotIn("-Rp 3.000.000", overview_html)
        self.assertNotIn("http://", overview_html)
        self.assertNotIn("https://", overview_html)

        # Pastikan HTML escaping ketat pada helper _rp & render_admin_tier_overview_html
        malicious_report = dict(report)
        malicious_report["tier_counts"] = {"regular": 1, "premium": 0, "priority": 0}
        with patch.object(
            bank_admin_features,
            "_rp",
            side_effect=lambda v: f'<script>alert("{v}")</script>',
        ):
            escaped_html = bank_admin_features.render_admin_tier_overview_html(malicious_report)
        self.assertNotIn("<script>", escaped_html)
        self.assertIn("&lt;script&gt;alert(&quot;10000000&quot;)&lt;/script&gt;", escaped_html)
        self.assertIn("&lt;script&gt;alert(&quot;250000&quot;)&lt;/script&gt;", escaped_html)
        self.assertIn("&lt;script&gt;alert(&quot;3000000&quot;)&lt;/script&gt;", escaped_html)

        log_rows = bank_admin_features.format_override_log_rows(
            [
                {"time": self._today_wib_iso(), "admin": "sovereign", "target": "treasury", "action": t}
                for t in _CB_TYPES
            ]
        )
        self.assertEqual(
            [r[3] for r in log_rows],
            ["Pinjaman Bank Sentral", "Bunga Bank Sentral", "Pelunasan Pokok Bank Sentral"],
        )

    def test_backward_compatibility_with_legacy_ledger_without_cb_fields(self) -> None:
        ledger = self._read_ledger()
        ledger["treasury"].pop("cb_processed_tx_keys", None)
        totals = ledger["treasury"].setdefault("totals_by_type", {})
        for tx_type in _CB_TYPES:
            totals.pop(tx_type, None)
        ledger["treasury"]["mutations"] = [
            m for m in ledger["treasury"].get("mutations", [])
            if m.get("type") not in _CB_TYPES
        ]
        self._write_ledger(ledger)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["central_bank_loan_in_total_rp"], 0)
        self.assertEqual(report["central_bank_interest_total_rp"], 0)
        self.assertEqual(report["central_bank_repayment_total_rp"], 0)

        md = self.portal._render_treasury_summary_md(report)
        self.assertIn("Pinjaman Masuk **Rp 0**", md)
        self.assertIn("Bunga Dibayar **Rp 0**", md)
        self.assertIn("Pelunasan Pokok **Rp 0**", md)

        overview_html = bank_admin_features.render_admin_tier_overview_html(report)
        cb_section = overview_html.split("Arus Bank Sentral (Non-Pendapatan Organik)", 1)[1]
        self.assertEqual(cb_section.count("Rp 0"), 3)

        self.assertEqual(self.portal._format_mutations(report["mutations"], keyword="CENTRAL_BANK"), [])


if __name__ == "__main__":
    unittest.main()
