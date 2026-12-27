"""Tests for TRANSFER_PENUTUPAN_AKUN double-entry fix and earned_today_rp exclusion."""

from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_priority_features
import bank_service
import dev_vault


class VaultAccountDeletionTreasuryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-del-treasury-")))
        self.users_dir = self.root / "outputs"
        self.users_dir.mkdir(parents=True, exist_ok=True)

        self.bank_users_path = self.root / "bank_users.json"
        self.bank_sessions_path = self.root / "bank_sessions.json"
        self.bank_secret_path = self.root / ".bank_browser_secret"
        self.bank_ledger_path = self.root / "bank_ledger.json"
        self.billing_key_path = self.root / ".billing_card_key"

        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.bank_users_path),
            BANK_SESSIONS_PATH=str(self.bank_sessions_path),
            BANK_SECRET_PATH=str(self.bank_secret_path),
            BANK_LEDGER_PATH=str(self.bank_ledger_path),
            BILLING_KEY_PATH=str(self.billing_key_path),
        ))
        bank_service.set_control_plane_client(None)

        stack.enter_context(patch.multiple(
            dev_vault,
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

    def _read_ledger(self) -> dict:
        return json.loads(self.bank_ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.bank_ledger_path.write_text(json.dumps(data), encoding="utf-8")

    def _total_rp(self, ledger: dict | None = None) -> int:
        data = ledger if ledger is not None else self._read_ledger()
        users_sum = sum(int(acc.get("balance_rp", 0)) for acc in data["accounts"].values())
        return users_sum + int(data["treasury"].get("balance_rp", 0))

    def _seed_priority_user_with_fx_and_invest(self, username: str) -> str:
        ok, msg, token = bank_service.register_bank_customer(
            username, "UserPass123!", "UserPass123!", display_name="Priority User",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(token, 100_000_000, "Seed priority")
        self.assertTrue(ok, msg)
        snap = bank_service.get_bank_snapshot(username, is_token=False)
        self.assertEqual(snap["tier"]["tier_id"], "priority")

        ok, msg, _ = bank_priority_features.convert_currency(
            token, "USD", "idr_to_fx", 1_000_000, idempotency_key=f"fx-{username}",
        )
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_priority_features.trade_investment(
            token, "RDPU", "buy", 2_000_000, idempotency_key=f"inv-{username}",
        )
        self.assertTrue(ok, msg)
        return token

    def test_delete_idr_fx_invest_transfers_only_idr_and_keeps_preview_fields(self):
        self._seed_priority_user_with_fx_and_invest("prio_del")

        ledger_before = self._read_ledger()
        idr_bal = int(ledger_before["accounts"]["prio_del"]["balance_rp"])
        treasury_before = int(ledger_before["treasury"]["balance_rp"])
        total_rp_before = self._total_rp(ledger_before)
        earned_before = bank_service.get_bank_treasury_report(self.admin_token)["earned_today_rp"]

        ok, err, preview = dev_vault.preview_permanent_account_deletion(self.vault_token, "prio_del")
        self.assertTrue(ok, err)
        assets = preview["bank"]["assets"]
        self.assertEqual(assets["idr_balance_rp"], idr_bal)
        self.assertGreater(assets["fx_value_idr"], 0)
        self.assertTrue(assets["fx_breakdown"])
        self.assertGreater(assets["investment_value_idr"], 0)
        self.assertTrue(assets["investment_breakdown"])
        # Read-only preview fields remain intact, while total_transfer_rp is strictly IDR only.
        self.assertEqual(assets["total_transfer_rp"], idr_bal)

        ok, msg, details = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "prio_del", "prio_del", "Test closure",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details["bank_transfer_rp"], idr_bal)

        ledger_after = self._read_ledger()
        self.assertNotIn("prio_del", ledger_after["accounts"])
        self.assertEqual(ledger_after["treasury"]["balance_rp"] - treasury_before, idr_bal)
        self.assertEqual(self._total_rp(ledger_after), total_rp_before)
        self.assertEqual(
            ledger_after["treasury"]["totals_by_type"]["TRANSFER_PENUTUPAN_AKUN"],
            idr_bal,
        )
        top_mut = ledger_after["treasury"]["mutations"][0]
        self.assertEqual(top_mut["type"], "TRANSFER_PENUTUPAN_AKUN")
        self.assertEqual(top_mut["amount_rp"], idr_bal)
        self.assertIn("IDR", top_mut["description"])
        self.assertNotIn("FX ", top_mut["description"])
        self.assertNotIn("Invest ", top_mut["description"])

        # earned_today_rp must not increase due to TRANSFER_PENUTUPAN_AKUN.
        earned_after = bank_service.get_bank_treasury_report(self.admin_token)["earned_today_rp"]
        self.assertEqual(earned_after, earned_before)

    def test_delete_zero_idr_writes_no_zero_transfer_mutation(self):
        # Case 2a: idr_bal == 0 with FX and Investment holdings.
        self._seed_priority_user_with_fx_and_invest("zero_with_assets")
        ledger = self._read_ledger()
        ledger["accounts"]["zero_with_assets"]["balance_rp"] = 0
        treasury_before_a = int(ledger["treasury"]["balance_rp"])
        self._write_ledger(ledger)

        ok, err, preview_a = dev_vault.preview_permanent_account_deletion(self.vault_token, "zero_with_assets")
        self.assertTrue(ok, err)
        assets_a = preview_a["bank"]["assets"]
        self.assertEqual(assets_a["idr_balance_rp"], 0)
        self.assertGreater(assets_a["fx_value_idr"], 0)
        self.assertGreater(assets_a["investment_value_idr"], 0)
        self.assertEqual(assets_a["total_transfer_rp"], 0)

        ok, msg, details_a = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "zero_with_assets", "zero_with_assets", "Zero IDR with assets",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details_a["bank_transfer_rp"], 0)
        self.assertIsNone(details_a["bank_transfer_id"])

        ledger_after_a = self._read_ledger()
        self.assertEqual(ledger_after_a["treasury"]["balance_rp"], treasury_before_a)
        self.assertFalse(
            any(m.get("type") == "TRANSFER_PENUTUPAN_AKUN" for m in ledger_after_a["treasury"]["mutations"])
        )
        self.assertNotIn("TRANSFER_PENUTUPAN_AKUN", ledger_after_a["treasury"].get("totals_by_type", {}))
        self.assertFalse(
            any(e.get("transfer_kind") == "ACCOUNT_CLOSURE" for e in ledger_after_a.get("transfer_log", []))
        )

        # Case 2b: idr_bal == 0 without FX or Investment holdings.
        ok, msg, _ = bank_service.register_bank_customer(
            "zero_plain", "UserPass123!", "UserPass123!", display_name="Zero Plain",
        )
        self.assertTrue(ok, msg)

        ok, err, preview_b = dev_vault.preview_permanent_account_deletion(self.vault_token, "zero_plain")
        self.assertTrue(ok, err)
        self.assertEqual(preview_b["bank"]["assets"]["idr_balance_rp"], 0)
        self.assertEqual(preview_b["bank"]["assets"]["fx_value_idr"], 0)
        self.assertEqual(preview_b["bank"]["assets"]["investment_value_idr"], 0)
        self.assertEqual(preview_b["bank"]["assets"]["total_transfer_rp"], 0)

        ok, msg, details_b = dev_vault.execute_permanent_account_deletion(
            self.vault_token, "zero_plain", "zero_plain", "Zero IDR plain",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(details_b["bank_transfer_rp"], 0)
        self.assertIsNone(details_b["bank_transfer_id"])

        ledger_after_b = self._read_ledger()
        self.assertEqual(ledger_after_b["treasury"]["balance_rp"], treasury_before_a)
        self.assertFalse(
            any(m.get("type") == "TRANSFER_PENUTUPAN_AKUN" for m in ledger_after_b["treasury"]["mutations"])
        )
        self.assertNotIn("TRANSFER_PENUTUPAN_AKUN", ledger_after_b["treasury"].get("totals_by_type", {}))
        self.assertFalse(
            any(e.get("transfer_kind") == "ACCOUNT_CLOSURE" for e in ledger_after_b.get("transfer_log", []))
        )

    def test_earned_today_rp_excludes_transfer_penutupan_akun(self):
        self.assertIn("TRANSFER_PENUTUPAN_AKUN", bank_service._TREASURY_NON_REVENUE_TYPES)

        today_iso = datetime.now().isoformat(timespec="seconds")
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = 500_000
        ledger["treasury"]["totals_by_type"] = {"TRANSFER_PENUTUPAN_AKUN": 500_000}
        ledger["treasury"]["mutations"] = [{
            "id": "TR-TEST-CLOSURE",
            "time": today_iso,
            "type": "TRANSFER_PENUTUPAN_AKUN",
            "description": "Pengalihan penutupan akun permanen demo (IDR Rp 500.000)",
            "amount_rp": 500_000,
            "balance_after_rp": 500_000,
        }]
        self._write_ledger(ledger)

        report_only_closure = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report_only_closure["balance_rp"], 500_000)
        self.assertEqual(report_only_closure["earned_today_rp"], 0)
        self.assertEqual(self._read_ledger()["treasury"]["totals_by_type"]["TRANSFER_PENUTUPAN_AKUN"], 500_000)

        # Adding an organic fee mutation increases earned_today_rp only by that organic fee.
        ledger["treasury"]["balance_rp"] = 512_500
        ledger["treasury"]["totals_by_type"]["FX_SPREAD"] = 12_500
        ledger["treasury"]["mutations"].insert(0, {
            "id": "TR-TEST-SPREAD",
            "time": today_iso,
            "type": "FX_SPREAD",
            "description": "Spread FX organik",
            "amount_rp": 12_500,
            "balance_after_rp": 512_500,
        })
        self._write_ledger(ledger)

        report_mixed = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report_mixed["earned_today_rp"], 12_500)


if __name__ == "__main__":
    unittest.main()
