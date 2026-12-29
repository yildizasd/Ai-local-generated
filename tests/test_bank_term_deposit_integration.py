"""Isolated integration tests for Term Deposit backend integration (Sub-tahap 2C-2)."""

from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_premium_features
import bank_service
import config
import dev_vault


class TestBankTermDepositIntegration(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-td-int-")))
        self.users_dir = self.root / "outputs"
        self.users_dir.mkdir(parents=True, exist_ok=True)

        self.bank_users_path = self.root / "bank_users.json"
        self.bank_sessions_path = self.root / "bank_sessions.json"
        self.bank_secret_path = self.root / ".bank_browser_secret"
        self.bank_ledger_path = self.root / "bank_ledger.json"
        self.billing_key_path = self.root / ".billing_card_key"

        stack.enter_context(patch.multiple(
            config,
            DATA_FOLDER=str(self.root),
            USERS_FOLDER=str(self.users_dir),
        ))
        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.bank_users_path),
            BANK_SESSIONS_PATH=str(self.bank_sessions_path),
            BANK_SECRET_PATH=str(self.bank_secret_path),
            BANK_LEDGER_PATH=str(self.bank_ledger_path),
            BILLING_KEY_PATH=str(self.billing_key_path),
        ))
        stack.enter_context(patch.object(bank_service, "_sync_to_dev_vault", return_value=None))
        bank_service.set_control_plane_client(None)

        stack.enter_context(patch.multiple(
            dev_vault,
            DATA_FOLDER=str(self.root),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_INBOX_PATH=str(self.root / "dev_vault_inbox.enc.json"),
            VAULT_INBOX_PUBKEY_PATH=str(self.root / "dev_vault_inbox.pub.json"),
            VAULT_INBOX_KEY_PATH=str(self.root / ".dev_vault_inbox.key"),
            VAULT_AUDIT_LOG_PATH=str(self.root / "dev_vault_audit.jsonl"),
            VAULT_RESET_TOKEN_PATH=str(self.root / ".vault-reset-token"),
            APP_USERS_PATH=str(self.root / "users.json"),
            APP_SESSIONS_PATH=str(self.root / "sessions.json"),
            APP_CREDIT_LEDGER_PATH=str(self.root / "credit_ledger.json"),
            APP_BILLING_PATH=str(self.root / "app_billing.json"),
            APP_SETTINGS_PATH=str(self.root / "app_settings.json"),
            APP_USERS_OUTPUT_DIR=str(self.users_dir),
            BANK_USERS_PATH=str(self.bank_users_path),
            BANK_SESSIONS_PATH=str(self.bank_sessions_path),
            BANK_LEDGER_PATH=str(self.bank_ledger_path),
            WORK_USERS_PATH=str(self.root / "work_users.json"),
            WORK_SESSIONS_PATH=str(self.root / "work_sessions.json"),
            WORK_PROFILES_PATH=str(self.root / "work_profiles.json"),
        ))

        dev_vault._vault_sessions.clear()
        self.addCleanup(dev_vault._vault_sessions.clear)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.vault_token, _ = dev_vault.initialize_vault("MasterPass123!", "MasterPass123!")
        self.assertTrue(ok, msg)

        self.t0 = datetime(2026, 12, 1, 9, 0, 0)

    def _read_ledger(self) -> dict:
        return json.loads(self.bank_ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.bank_ledger_path.write_text(json.dumps(data), encoding="utf-8")

    def _total_rp(self, ledger: dict | None = None) -> int:
        data = ledger if ledger is not None else self._read_ledger()
        users_sum = sum(int(acc.get("balance_rp", 0)) for acc in data["accounts"].values())
        return users_sum + int(data["treasury"].get("balance_rp", 0))

    def _register_and_seed(self, username: str, balance_rp: int) -> str:
        ok, msg, tok = bank_service.register_bank_customer(
            username, "UserPass123!", "UserPass123!", display_name=username.title(),
        )
        self.assertTrue(ok, msg)
        if balance_rp > 0:
            ok, msg = bank_service.deposit_wallet(tok, balance_rp, f"Seed {username}")
            self.assertTrue(ok, msg)
        return tok

    def _set_treasury_balance(self, amount_rp: int) -> None:
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = int(amount_rp)
        self._write_ledger(ledger)

    def test_delete_account_with_active_and_matured_term_deposits(self):
        self._set_treasury_balance(50_000_000)

        tok_del = self._register_and_seed("td_del_user", 3_000_000)
        tok_keep = self._register_and_seed("td_keep_user", 2_000_000)

        ok, msg, c_active = bank_service.open_term_deposit(
            "td_del_user", 1_000_000, 90, now=self.t0, session_token=tok_del,
        )
        self.assertTrue(ok, msg)
        ok, msg, c_matured = bank_service.open_term_deposit(
            "td_del_user", 500_000, 30, now=self.t0, session_token=tok_del,
        )
        self.assertTrue(ok, msg)
        ok, msg, c_keep = bank_service.open_term_deposit(
            "td_keep_user", 800_000, 90, now=self.t0, session_token=tok_keep,
        )
        self.assertTrue(ok, msg)

        # Mark second contract of deleted user explicitly as "matured" to verify both open statuses.
        ledger = self._read_ledger()
        ledger["accounts"]["td_del_user"]["term_deposits"][c_matured["deposit_id"]]["status"] = "matured"
        self._write_ledger(ledger)

        ledger_before = self._read_ledger()
        idr_bal_before = int(ledger_before["accounts"]["td_del_user"]["balance_rp"])
        treasury_before = int(ledger_before["treasury"]["balance_rp"])
        total_rp_before = self._total_rp(ledger_before)
        del_principal = int(c_active["principal_rp"]) + int(c_matured["principal_rp"])
        del_interest = int(c_active["expected_interest_rp"]) + int(c_matured["expected_interest_rp"])
        keep_principal = int(c_keep["principal_rp"])
        keep_interest = int(c_keep["expected_interest_rp"])

        summary_before = bank_service.get_term_deposit_summary("td_keep_user", now=self.t0)
        self.assertEqual(summary_before["global_locked_principal_rp"], del_principal + keep_principal)
        self.assertEqual(summary_before["global_active_interest_liability_rp"], del_interest + keep_interest)

        # Preview exposes open term deposit context while total_transfer_rp remains strictly IDR only.
        ok, err, preview = dev_vault.preview_permanent_account_deletion(self.vault_token, "td_del_user")
        self.assertTrue(ok, err)
        bank_prev = preview["bank"]
        assets = bank_prev["assets"]
        self.assertEqual(assets["idr_balance_rp"], idr_bal_before)
        self.assertEqual(assets["total_transfer_rp"], idr_bal_before)
        self.assertEqual(assets["term_deposit_open_count"], 2)
        self.assertEqual(assets["term_deposit_principal_rp"], del_principal)
        self.assertEqual(assets["term_deposit_expected_interest_rp"], del_interest)
        self.assertEqual(len(assets["term_deposit_breakdown"]), 2)
        self.assertEqual(bank_prev["open_term_deposits_count"], 2)
        self.assertEqual(bank_prev["open_term_deposits_principal_rp"], del_principal)
        self.assertEqual(bank_prev["open_term_deposits_expected_interest_rp"], del_interest)
        self.assertIn("deposito terbuka: 2 kontrak", preview["summary_text"])

        ok, msg, details = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "td_del_user", "td_del_user", "Close account with deposits",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details["bank_transfer_rp"], idr_bal_before)
        self.assertEqual(details["bank_term_deposits_closed_count"], 2)
        self.assertCountEqual(
            details["bank_term_deposits_closed_ids"],
            [c_active["deposit_id"], c_matured["deposit_id"]],
        )
        self.assertEqual(details["bank_term_deposits_released_principal_rp"], del_principal)
        self.assertEqual(details["bank_term_deposits_released_interest_liability_rp"], del_interest)
        self.assertIn("2 kontrak deposito berjangka ditutup otomatis", msg)

        ledger_after = self._read_ledger()
        self.assertNotIn("td_del_user", ledger_after["accounts"])
        self.assertEqual(ledger_after["treasury"]["balance_rp"] - treasury_before, idr_bal_before)
        self.assertEqual(self._total_rp(ledger_after), total_rp_before)

        audit_entries = [
            e for e in ledger_after.get("admin_audit_log", [])
            if e.get("action") == "TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE"
        ]
        self.assertEqual(len(audit_entries), 1)
        self.assertEqual(audit_entries[0]["target"], "td_del_user")
        self.assertEqual(audit_entries[0]["closed_count"], 2)
        self.assertEqual(audit_entries[0]["released_principal_rp"], del_principal)
        self.assertEqual(audit_entries[0]["released_interest_liability_rp"], del_interest)

        # Global exposure retains only td_keep_user's contract.
        summary_after = bank_service.get_term_deposit_summary("td_keep_user", now=self.t0)
        self.assertEqual(summary_after["global_locked_principal_rp"], keep_principal)
        self.assertEqual(summary_after["global_active_interest_liability_rp"], keep_interest)
        self.assertEqual(summary_after["active_interest_liability_rp"], keep_interest)

    def test_delete_account_zero_idr_with_active_term_deposit(self):
        self._set_treasury_balance(20_000_000)
        tok = self._register_and_seed("td_zero_idr", 1_000_000)
        ok, msg, contract = bank_service.open_term_deposit(
            "td_zero_idr", 1_000_000, 90, now=self.t0, session_token=tok,
        )
        self.assertTrue(ok, msg)

        ledger_before = self._read_ledger()
        self.assertEqual(int(ledger_before["accounts"]["td_zero_idr"]["balance_rp"]), 0)
        treasury_before = int(ledger_before["treasury"]["balance_rp"])
        total_rp_before = self._total_rp(ledger_before)

        ok, msg, details = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "td_zero_idr", "td_zero_idr", "Zero IDR with TD",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details["bank_transfer_rp"], 0)
        self.assertIsNone(details["bank_transfer_id"])
        self.assertEqual(details["bank_term_deposits_closed_count"], 1)

        ledger_after = self._read_ledger()
        self.assertEqual(ledger_after["treasury"]["balance_rp"], treasury_before)
        self.assertEqual(self._total_rp(ledger_after), total_rp_before)
        self.assertFalse(
            any(m.get("type") == "TRANSFER_PENUTUPAN_AKUN" for m in ledger_after["treasury"]["mutations"])
        )
        summary_after = bank_service.get_term_deposit_summary("td_zero_idr", now=self.t0)
        self.assertEqual(summary_after["global_locked_principal_rp"], 0)
        self.assertEqual(summary_after["global_active_interest_liability_rp"], 0)
        self.assertEqual(details["bank_term_deposits_closed_ids"], [contract["deposit_id"]])

    def test_delete_legacy_account_without_term_deposits_field(self):
        self._register_and_seed("legacy_no_td", 450_000)
        ledger = self._read_ledger()
        ledger.pop("term_deposit_config", None)
        ledger["accounts"]["legacy_no_td"].pop("term_deposits", None)
        self._write_ledger(ledger)

        total_rp_before = self._total_rp(ledger)
        treasury_before = int(ledger["treasury"]["balance_rp"])

        ok, err, preview = dev_vault.preview_permanent_account_deletion(self.vault_token, "legacy_no_td")
        self.assertTrue(ok, err)
        assets = preview["bank"]["assets"]
        self.assertEqual(assets["term_deposit_open_count"], 0)
        self.assertEqual(assets["term_deposit_principal_rp"], 0)
        self.assertEqual(assets["term_deposit_expected_interest_rp"], 0)
        self.assertEqual(assets["term_deposit_breakdown"], [])
        self.assertEqual(assets["total_transfer_rp"], 450_000)

        ok, msg, details = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "legacy_no_td", "legacy_no_td", "Delete legacy user",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details["bank_transfer_rp"], 450_000)
        self.assertEqual(details["bank_term_deposits_closed_count"], 0)

        ledger_after = self._read_ledger()
        self.assertNotIn("legacy_no_td", ledger_after["accounts"])
        self.assertEqual(ledger_after["treasury"]["balance_rp"] - treasury_before, 450_000)
        self.assertEqual(self._total_rp(ledger_after), total_rp_before)
        self.assertFalse(
            any(e.get("action") == "TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE" for e in ledger_after.get("admin_audit_log", []))
        )

    def test_analytics_and_monthly_statement_separate_term_deposit_mutations(self):
        account = {
            "balance_rp": 1_045_000,
            "mutations": [
                {"time": "2026-12-10T10:00:00", "type": "TERM_DEPOSIT_PENALTY", "amount_rp": -10_000, "balance_after_rp": 1_045_000},
                {"time": "2026-12-09T10:00:00", "type": "TERM_DEPOSIT_BREAK_EARLY", "amount_rp": 190_000, "balance_after_rp": 1_055_000},
                {"time": "2026-12-08T10:00:00", "type": "TERM_DEPOSIT_INTEREST", "amount_rp": 15_000, "balance_after_rp": 865_000},
                {"time": "2026-12-07T10:00:00", "type": "TERM_DEPOSIT_MATURE_PRINCIPAL", "amount_rp": 300_000, "balance_after_rp": 850_000},
                {"time": "2026-12-06T10:00:00", "type": "TERM_DEPOSIT_OPEN", "amount_rp": -500_000, "balance_after_rp": 550_000},
                {"time": "2026-12-05T10:00:00", "type": "BIAYA_TRANSFER", "amount_rp": -2_500, "balance_after_rp": 1_050_000},
                {"time": "2026-12-04T10:00:00", "type": "MONTHLY_ADMIN_FEE", "amount_rp": -5_000, "balance_after_rp": 1_052_500},
                {"time": "2026-12-03T10:00:00", "type": "WORK_REWARD", "amount_rp": 250_000, "balance_after_rp": 1_057_500},
                {"time": "2026-12-02T10:00:00", "type": "DEPOSIT", "amount_rp": 807_500, "balance_after_rp": 807_500},
            ],
        }

        report = bank_premium_features.compute_financial_analytics(
            account, payments=[], username="alice", month_key="2026-12",
        )
        self.assertTrue(report["allowed"])
        self.assertEqual(report["deposit_simulation_rp"], 807_500)
        self.assertEqual(report["work_income_rp"], 250_000)
        self.assertEqual(report["term_deposit_open_rp"], 500_000)
        self.assertEqual(report["term_deposit_mature_principal_rp"], 300_000)
        self.assertEqual(report["term_deposit_break_early_rp"], 190_000)
        self.assertEqual(report["term_deposit_principal_return_rp"], 490_000)
        self.assertEqual(report["term_deposit_interest_rp"], 15_000)
        self.assertEqual(report["term_deposit_penalty_rp"], 10_000)
        self.assertEqual(report["monthly_admin_fee_rp"], 5_000)
        self.assertEqual(report["transfer_admin_fee_rp"], 2_500)
        self.assertEqual(report["other_outflow_rp"], 0)

        self.assertEqual(report["total_inflow_rp"], 1_562_500)
        self.assertEqual(report["total_outflow_rp"], 517_500)
        self.assertEqual(report["net_cashflow_rp"], 1_045_000)

        in_cats = {c["key"]: c for c in report["inflow_categories"]}
        out_cats = {c["key"]: c for c in report["outflow_categories"]}
        self.assertEqual(in_cats["term_deposit_principal_return"]["amount_rp"], 490_000)
        self.assertEqual(in_cats["term_deposit_interest"]["amount_rp"], 15_000)
        self.assertEqual(in_cats["deposit_simulation"]["amount_rp"], 807_500)
        self.assertEqual(in_cats["work_income"]["amount_rp"], 250_000)
        self.assertEqual(out_cats["term_deposit_open"]["amount_rp"], 500_000)
        self.assertEqual(out_cats["term_deposit_penalty"]["amount_rp"], 10_000)
        self.assertEqual(out_cats["bank_service_fees"]["amount_rp"], 5_000)
        self.assertEqual(out_cats["admin_fee"]["amount_rp"], 2_500)
        self.assertEqual(sum(c["amount_rp"] for c in report["inflow_categories"]), report["total_inflow_rp"])
        self.assertEqual(sum(c["amount_rp"] for c in report["outflow_categories"]), report["total_outflow_rp"])

        stmt = bank_premium_features.compute_monthly_statement(
            account,
            payments=[],
            user_info={"username": "alice"},
            tier_info={"tier_label": "Premium"},
            month_key="2026-12",
        )
        self.assertEqual(stmt["total_inflow_rp"], 1_562_500)
        self.assertEqual(stmt["total_outflow_rp"], 517_500)
        self.assertEqual(stmt["closing_balance_rp"], 1_045_000)
        self.assertEqual(stmt["term_deposit_open_rp"], 500_000)
        self.assertEqual(stmt["term_deposit_mature_principal_rp"], 300_000)
        self.assertEqual(stmt["term_deposit_break_early_rp"], 190_000)
        self.assertEqual(stmt["term_deposit_principal_return_rp"], 490_000)
        self.assertEqual(stmt["term_deposit_interest_rp"], 15_000)
        self.assertEqual(stmt["term_deposit_penalty_rp"], 10_000)
        # Penalty stays strictly separate from transfer & monthly admin fees.
        self.assertEqual(stmt["total_admin_fee_rp"], 7_500)


if __name__ == "__main__":
    unittest.main()
