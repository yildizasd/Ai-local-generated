"""Tests for Double-Entry CASHBACK and CASHBACK_REVERSAL treasury integration."""

from contextlib import ExitStack
from datetime import date, timedelta
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_admin_features
import bank_service
import control_plane_actions as actions


class BankCashbackTreasuryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-cashback-treasury-")))
        self.users_path = self.root / "bank_users.json"
        self.sessions_path = self.root / "bank_sessions.json"
        self.secret_path = self.root / ".bank_browser_secret"
        self.ledger_path = self.root / "bank_ledger.json"
        self.key_path = self.root / ".billing_card_key"

        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.users_path),
            BANK_SESSIONS_PATH=str(self.sessions_path),
            BANK_SECRET_PATH=str(self.secret_path),
            BANK_LEDGER_PATH=str(self.ledger_path),
            BILLING_KEY_PATH=str(self.key_path),
        ))
        bank_service.set_control_plane_client(None)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.merchant_token = bank_service.register_bank_customer(
            "merchant", "MerchPass123!", "MerchPass123!", display_name="Merchant App",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.prem_token = bank_service.register_bank_customer(
            "prem_user", "UserPass123!", "UserPass123!", display_name="Premium User",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.prem_token, 30_000_000, "Seed premium")
        self.assertTrue(ok, msg)
        self.assertEqual(bank_service.get_bank_snapshot("prem_user", is_token=False)["tier"]["tier_id"], "premium")
        self.prem_card = self._issue_card(self.prem_token)

        ok, msg, self.prio_token = bank_service.register_bank_customer(
            "prio_user", "UserPass123!", "UserPass123!", display_name="Priority User",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.prio_token, 100_000_000, "Seed priority")
        self.assertTrue(ok, msg)
        self.assertEqual(bank_service.get_bank_snapshot("prio_user", is_token=False)["tier"]["tier_id"], "priority")
        self.prio_card = self._issue_card(self.prio_token)

    def _issue_card(self, token: str) -> dict:
        ok, msg, _ = bank_service.create_demo_card(token)
        self.assertTrue(ok, msg)
        ok, msg, card = bank_service.get_revealed_card_details(token)
        self.assertTrue(ok, msg)
        return card

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data), encoding="utf-8")

    def _set_treasury(self, balance_rp: int) -> None:
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = int(balance_rp)
        self._write_ledger(ledger)

    def _set_settings(self, *, subscription_tax_pct: float) -> None:
        ledger = self._read_ledger()
        ledger["settings"]["subscription_tax_pct"] = float(subscription_tax_pct)
        self._write_ledger(ledger)

    def _latest_otp(self, username: str) -> str:
        ledger = self._read_ledger()
        return ledger["accounts"][username]["otp_inbox"][0]["code"]

    def _total_rp(self, ledger: dict | None = None) -> int:
        data = ledger if ledger is not None else self._read_ledger()
        return sum(int(acc.get("balance_rp", 0)) for acc in data["accounts"].values()) + int(
            data["treasury"].get("balance_rp", 0)
        )

    def test_checkout_premium_and_priority_double_entry_conservation_and_order(self):
        # Start from empty treasury so PAJAK_LANGGANAN must precede CASHBACK to stay non-negative.
        self._set_settings(subscription_tax_pct=11.0)
        self._set_treasury(0)

        # 1. Premium (1%) direct checkout: base 200_000, tax 22_000, cb 2_000.
        total_before = self._total_rp()
        ok, msg, intent, rec = bank_service.gateway_initiate_payment(
            self.prem_card["card_number_raw"], self.prem_card["expiry"], self.prem_card["cvv"],
            200_000, "merchant", "Langganan PRO Premium", require_otp=False,
        )
        self.assertTrue(ok, msg)
        self.assertIsNone(intent)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(rec["tax_rp"], 22_000)
        self.assertEqual(rec["cashback_rp"], 2_000)
        self.assertIsNone(rec["cashback_skipped_reason"])
        self.assertIsNone(rec["cashback_note"])

        ledger = self._read_ledger()
        # mutations[0] is newest -> CASHBACK after PAJAK_LANGGANAN.
        cb_mut, tax_mut = ledger["treasury"]["mutations"][:2]
        self.assertEqual((tax_mut["type"], tax_mut["amount_rp"], tax_mut["balance_after_rp"]), ("PAJAK_LANGGANAN", 22_000, 22_000))
        self.assertEqual((cb_mut["type"], cb_mut["amount_rp"], cb_mut["balance_after_rp"]), ("CASHBACK", -2_000, 20_000))
        self.assertEqual(ledger["treasury"]["balance_rp"], 20_000)
        self.assertEqual(ledger["promo_cashback_total_rp"], 2_000)

        # 2. Priority (2%) OTP checkout: base 300_000, tax 33_000, cb 6_000.
        total_before = self._total_rp()
        ok, msg, intent, _ = bank_service.gateway_initiate_payment(
            self.prio_card["card_number_raw"], self.prio_card["expiry"], self.prio_card["cvv"],
            300_000, "merchant", "Langganan ULTRA Priority", require_otp=True,
        )
        self.assertTrue(ok, msg)
        ok, msg, rec2 = bank_service.gateway_confirm_payment(intent["intent_id"], self._latest_otp("prio_user"))
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(rec2["tax_rp"], 33_000)
        self.assertEqual(rec2["cashback_rp"], 6_000)
        self.assertIsNone(rec2["cashback_skipped_reason"])

        ledger = self._read_ledger()
        cb_mut2, tax_mut2 = ledger["treasury"]["mutations"][:2]
        self.assertEqual((tax_mut2["type"], tax_mut2["amount_rp"], tax_mut2["balance_after_rp"]), ("PAJAK_LANGGANAN", 33_000, 53_000))
        self.assertEqual((cb_mut2["type"], cb_mut2["amount_rp"], cb_mut2["balance_after_rp"]), ("CASHBACK", -6_000, 47_000))
        self.assertEqual(ledger["promo_cashback_total_rp"], 8_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"]["CASHBACK"], -8_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"]["PAJAK_LANGGANAN"], 55_000)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["earned_today_rp"], 55_000)
        self.assertEqual(report["treasury_cashback_total_rp"], -8_000)
        self.assertEqual(report["treasury_cashback_reversal_total_rp"], 0)
        self.assertEqual(report["treasury_cashback_net_rp"], 8_000)
        self.assertEqual(report["promo_cashback_total_rp"], 8_000)

    def test_checkout_skips_cashback_safely_when_treasury_plus_tax_lt_cashback(self):
        # Case A: tax = 0%, treasury = 0 -> treasury + tax (0) < cb (2_000).
        self._set_settings(subscription_tax_pct=0.0)
        self._set_treasury(0)
        total_before = self._total_rp()
        ok, msg, _, rec_a = bank_service.gateway_initiate_payment(
            self.prem_card["card_number_raw"], self.prem_card["expiry"], self.prem_card["cvv"],
            200_000, "merchant", "Checkout tax 0", require_otp=False,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(rec_a["cashback_rp"], 0)
        self.assertEqual(rec_a["cashback_rate_pct"], 0.0)
        self.assertEqual(rec_a["cashback_skipped_reason"], "treasury_insufficient")
        self.assertTrue(rec_a["cashback_note"])
        ledger = self._read_ledger()
        self.assertEqual(ledger["treasury"]["balance_rp"], 0)
        self.assertEqual(ledger["promo_cashback_total_rp"], 0)
        self.assertNotIn(
            f"cashback:{rec_a['payment_id']}",
            ledger["accounts"]["prem_user"].get("benefit_usage", {}).get("applied_benefits", {}),
        )
        self.assertEqual(ledger["treasury"]["mutations"], [])

        # Refund of skipped-cashback payment succeeds cleanly without cashback reversal.
        ok, msg = bank_service.gateway_refund_payment(rec_a["payment_id"], "Refund no cb")
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 0)

        # Case B: Priority (2% = 4_000), tax 1% (= 2_000), treasury seeded = 1_999 -> after tax = 3_999 < 4_000.
        self._set_settings(subscription_tax_pct=1.0)
        self._set_treasury(1_999)
        total_before = self._total_rp()
        ok, msg, _, rec_b = bank_service.gateway_initiate_payment(
            self.prio_card["card_number_raw"], self.prio_card["expiry"], self.prio_card["cvv"],
            200_000, "merchant", "Checkout tipis", require_otp=False,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(rec_b["tax_rp"], 2_000)
        self.assertEqual(rec_b["cashback_rp"], 0)
        self.assertEqual(rec_b["cashback_skipped_reason"], "treasury_insufficient")
        self.assertIn("Rp 3.999", rec_b["cashback_note"])
        ledger = self._read_ledger()
        self.assertEqual(ledger["treasury"]["balance_rp"], 3_999)
        self.assertEqual(ledger["promo_cashback_total_rp"], 0)
        self.assertEqual([m["type"] for m in ledger["treasury"]["mutations"]], ["PAJAK_LANGGANAN"])
        self.assertEqual(
            ledger["accounts"]["prio_user"]["benefit_usage"]["applied_benefits"].get(f"cashback:{rec_b['payment_id']}"),
            None,
        )

    def test_refund_gateway_and_reconcile_double_entry_and_non_revenue_reversal(self):
        self._set_settings(subscription_tax_pct=11.0)
        self._set_treasury(0)

        # Checkout Priority: base 200_000, tax 22_000, cb 4_000 -> treasury 18_000.
        total_before = self._total_rp()
        ok, msg, _, rec = bank_service.gateway_initiate_payment(
            self.prio_card["card_number_raw"], self.prio_card["expiry"], self.prio_card["cvv"],
            200_000, "merchant", "Langganan Refund Gateway", require_otp=False,
        )
        self.assertTrue(ok, msg)
        pid = rec["payment_id"]
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 18_000)
        self.assertEqual(self._total_rp(), total_before)

        # Immediate refund via gateway_refund_payment (exact boundary: 18_000 + 4_000 == 22_000).
        ok, msg = bank_service.gateway_refund_payment(pid, "Aktivasi gagal")
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        ledger = self._read_ledger()
        self.assertEqual(ledger["treasury"]["balance_rp"], 0)
        rev_tax, rev_cb = ledger["treasury"]["mutations"][:2]
        self.assertEqual((rev_cb["type"], rev_cb["amount_rp"], rev_cb["balance_after_rp"]), ("CASHBACK_REVERSAL", 4_000, 22_000))
        self.assertEqual((rev_tax["type"], rev_tax["amount_rp"], rev_tax["balance_after_rp"]), ("REFUND_PAJAK", -22_000, 0))
        self.assertEqual(ledger["promo_cashback_total_rp"], 0)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        # CASHBACK_REVERSAL must NOT inflate earned_today_rp (only PAJAK_LANGGANAN 22_000 counts).
        self.assertEqual(report["earned_today_rp"], 22_000)
        self.assertEqual(report["treasury_cashback_total_rp"], -4_000)
        self.assertEqual(report["treasury_cashback_reversal_total_rp"], 4_000)
        self.assertEqual(report["treasury_cashback_net_rp"], 0)

        # Second checkout for Control Plane reconciliation path + backdated checkout mutation to prove
        # CASHBACK_REVERSAL alone produces earned_today_rp == 0 on refund day.
        self._set_treasury(0)
        total_before = self._total_rp()
        ok, msg, _, rec2 = bank_service.gateway_initiate_payment(
            self.prio_card["card_number_raw"], self.prio_card["expiry"], self.prio_card["cvv"],
            200_000, "merchant", "Langganan Reconcile", require_otp=False,
        )
        self.assertTrue(ok, msg)
        pid2 = rec2["payment_id"]
        yesterday = (date.today() - timedelta(days=1)).isoformat() + "T12:00:00"
        ledger = self._read_ledger()
        for m in ledger["treasury"]["mutations"]:
            m["time"] = yesterday
        # Drain 1 Rp below required (tax 22_000 - cb 4_000 = 18_000 -> 17_999 fails closed).
        ledger["treasury"]["balance_rp"] = 17_999
        self._write_ledger(ledger)

        before_fail = self.ledger_path.read_bytes()
        ok, err_msg = bank_service.gateway_refund_payment(pid2, "Kas kurang")
        self.assertFalse(ok)
        self.assertIn("reversal cashback", err_msg)
        failed_ledger = self._read_ledger()
        target_p = next(p for p in failed_ledger["payments"] if p["payment_id"] == pid2)
        self.assertTrue(target_p["needs_reconciliation"])
        self.assertEqual(target_p["refund_reconciliation"]["treasury_after_cashback_reversal_rp"], 21_999)
        self.assertEqual(failed_ledger["treasury"]["balance_rp"], 17_999)
        self.assertEqual(failed_ledger["promo_cashback_total_rp"], 4_000)

        # Control Plane reconciliation adapter also fails closed when treasury + cb < tax.
        reconcile_before = self.ledger_path.read_bytes()
        with actions.prepare_bank_payment_reconcile("resolve_refund", pid2) as (found, write):
            self.assertFalse(found)
            self.assertIsNone(write)
        self.assertEqual(self.ledger_path.read_bytes(), reconcile_before)
        self.assertNotEqual(before_fail, reconcile_before)

        # Restore treasury to exact boundary 18_000 -> prepare_bank_payment_reconcile succeeds.
        self._set_treasury(18_000)
        total_before_reconcile = self._total_rp()
        with actions.prepare_bank_payment_reconcile("resolve_refund", pid2) as (found, write):
            self.assertTrue(found)
            self.assertIsNotNone(write)
            write()
        self.assertEqual(self._total_rp(), total_before_reconcile)
        reconciled = self._read_ledger()
        self.assertEqual(reconciled["treasury"]["balance_rp"], 0)
        rc_tax, rc_cb = reconciled["treasury"]["mutations"][:2]
        self.assertEqual((rc_cb["type"], rc_cb["amount_rp"], rc_cb["balance_after_rp"]), ("CASHBACK_REVERSAL", 4_000, 22_000))
        self.assertEqual((rc_tax["type"], rc_tax["amount_rp"], rc_tax["balance_after_rp"]), ("REFUND_PAJAK", -22_000, 0))
        self.assertEqual(reconciled["promo_cashback_total_rp"], 0)

        today_report = bank_service.get_bank_treasury_report(self.admin_token)
        # Only CASHBACK_REVERSAL (+4_000) and REFUND_PAJAK (-22_000) happened today -> earned_today_rp == 0.
        self.assertEqual(today_report["earned_today_rp"], 0)
        self.assertEqual(today_report["treasury_cashback_net_rp"], 0)

    def test_legacy_ledger_without_cashback_keys_and_admin_summary_rendering(self):
        ledger = self._read_ledger()
        ledger["treasury"]["totals_by_type"] = {"PAJAK_LANGGANAN": 50_000}
        ledger["treasury"]["balance_rp"] = 50_000
        ledger["treasury"]["mutations"] = []
        ledger["promo_cashback_total_rp"] = 15_000
        self._write_ledger(ledger)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["treasury_cashback_total_rp"], 0)
        self.assertEqual(report["treasury_cashback_reversal_total_rp"], 0)
        self.assertEqual(report["treasury_cashback_net_rp"], 0)
        self.assertEqual(report["promo_cashback_total_rp"], 15_000)
        self.assertEqual(report["subscription_tax_total_rp"], 50_000)

        overview_html = bank_admin_features.render_admin_tier_overview_html(report)
        self.assertIn("Kas Bank bersih:", overview_html)
        self.assertIn("Rp 0", overview_html)
        self.assertIn("promo_cashback_total_rp", overview_html)
        self.assertIn("sebelum integrasi Kas Bank", overview_html)

        with patch.dict(sys.modules):
            for name in ("bank_portal", "bank_premium_features", "bank_priority_features", "bank_admin_features"):
                sys.modules.pop(name, None)
            portal = importlib.import_module("bank_portal")
            self.assertEqual(portal.AUTH_OUTPUT_COUNT, 71)
            treasury_md = portal._render_treasury_summary_md(report)
            self.assertIn("Cashback Promo Keluar dari Kas Bank (Bersih)", treasury_md)
            self.assertIn("Akumulasi Promo Cashback Historis (`promo_cashback_total_rp`)", treasury_md)
            self.assertIn("dapat memuat promo sebelum integrasi Kas Bank", treasury_md)


if __name__ == "__main__":
    unittest.main()
