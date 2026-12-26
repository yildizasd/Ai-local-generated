"""Tests for Wave 2 Double-Entry treasury bookkeeping (Priority FX & Investment Simulator)."""

from contextlib import ExitStack
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_priority_features
import bank_service
import bank_tier_engine


class BankWave2PriorityTreasuryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-wave2-")))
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
        ok, msg, self.prio_token = bank_service.register_bank_customer(
            "prio_user", "UserPass123!", "UserPass123!", display_name="Priority User",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.prio_token, 100_000_000, "Seed priority")
        self.assertTrue(ok, msg)
        snap = bank_service.get_bank_snapshot("prio_user", is_token=False)
        self.assertEqual(snap["tier"]["tier_id"], "priority")

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data), encoding="utf-8")

    def _set_treasury(self, balance_rp: int) -> None:
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = int(balance_rp)
        self._write_ledger(ledger)

    def _set_user_balance(self, username: str, balance_rp: int) -> None:
        ledger = self._read_ledger()
        ledger["accounts"][username]["balance_rp"] = int(balance_rp)
        self._write_ledger(ledger)

    def _total_rp(self) -> int:
        ledger = self._read_ledger()
        users_sum = sum(int(acc.get("balance_rp", 0)) for acc in ledger["accounts"].values())
        return users_sum + int(ledger["treasury"].get("balance_rp", 0))

    def _update_rates(self, fx_spread_pct=None, invest_fee_pct=None) -> None:
        cfg = bank_service.get_tier_config()
        if fx_spread_pct is not None:
            cfg["fx_spread_pct"] = fx_spread_pct
        if invest_fee_pct is not None:
            cfg["invest_fee_pct"] = invest_fee_pct
        ok, msg, _ = bank_service.update_tier_config(self.admin_token, cfg)
        self.assertTrue(ok, msg)

    def test_fx_buy_and_sell_double_entry_conservation_spread_and_idempotency(self):
        # Default 1.0% spread per side.
        total_before = self._total_rp()
        ok, msg, buy_rep = bank_priority_features.convert_currency(
            self.prio_token, "USD", "idr_to_fx", 1_000_000, idempotency_key="fx-buy-1",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["balance_rp"], 99_000_000)
        self.assertEqual(ledger["treasury"]["balance_rp"], 1_000_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"], {
            "FX_CONVERT_OUT": 990_000,
            "FX_SPREAD": 10_000,
        })
        self.assertEqual(
            sum(ledger["treasury"]["totals_by_type"].values()),
            ledger["treasury"]["balance_rp"],
        )
        self.assertEqual(buy_rep["spread_pct"], 1.0)
        usd_bought = ledger["accounts"]["prio_user"]["fx_wallets"]["USD"]
        self.assertEqual(usd_bought, round(990_000 / 16_000, 2))

        # Idempotency replay causes zero duplicate mutation.
        ok, _msg, _ = bank_priority_features.convert_currency(
            self.prio_token, "USD", "idr_to_fx", 1_000_000, idempotency_key="fx-buy-1",
        )
        self.assertTrue(ok)
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 1_000_000)
        self.assertEqual(self._read_ledger()["accounts"]["prio_user"]["balance_rp"], 99_000_000)

        # Report earned_today_rp counts FX_SPREAD only, never FX_CONVERT_OUT principal.
        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["earned_today_rp"], 10_000)
        self.assertEqual(report["fx_spread_total_rp"], 10_000)
        self.assertEqual(report["fx_buy_principal_total_rp"], 990_000)

        # Sell all USD back to IDR.
        gross_idr = int(round(usd_bought * 16_000))
        sell_spread = (gross_idr * 100 + 9_999) // 10_000
        net_payout = gross_idr - sell_spread
        total_before = self._total_rp()
        ok, msg, _ = bank_priority_features.convert_currency(
            self.prio_token, "USD", "fx_to_idr", usd_bought, idempotency_key="fx-sell-1",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["balance_rp"], 99_000_000 + net_payout)
        self.assertEqual(ledger["treasury"]["balance_rp"], 1_000_000 - net_payout)
        latest_payout, latest_spread = ledger["treasury"]["mutations"][:2]
        self.assertEqual(latest_payout["type"], "FX_CONVERT_IN")
        self.assertEqual(latest_payout["amount_rp"], -gross_idr)
        self.assertEqual(latest_spread["type"], "FX_SPREAD")
        self.assertEqual(latest_spread["amount_rp"], sell_spread)
        self.assertGreaterEqual(latest_spread["balance_after_rp"], 0)
        self.assertGreaterEqual(latest_payout["balance_after_rp"], 0)
        self.assertEqual(
            sum(ledger["treasury"]["totals_by_type"].values()),
            ledger["treasury"]["balance_rp"],
        )
        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["earned_today_rp"], 10_000 + sell_spread)
        self.assertEqual(report["fx_spread_total_rp"], 10_000 + sell_spread)
        self.assertEqual(report["fx_sell_payout_total_rp"], -gross_idr)

        # Custom 2.0% spread and 0.0% spread checks.
        self._update_rates(fx_spread_pct=2.0)
        total_before = self._total_rp()
        ok, msg, rep2 = bank_priority_features.convert_currency(
            self.prio_token, "SGD", "idr_to_fx", 500_000, idempotency_key="fx-buy-2pct",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(rep2["spread_pct"], 2.0)
        self.assertEqual(self._total_rp(), total_before)
        ledger = self._read_ledger()
        self.assertEqual(ledger["treasury"]["mutations"][0]["type"], "FX_SPREAD")
        self.assertEqual(ledger["treasury"]["mutations"][0]["amount_rp"], 10_000)

        self._update_rates(fx_spread_pct=0.0)
        spread_before = bank_service.get_bank_treasury_report(self.admin_token)["fx_spread_total_rp"]
        total_before = self._total_rp()
        ok, msg, rep0 = bank_priority_features.convert_currency(
            self.prio_token, "EUR", "idr_to_fx", 100_000, idempotency_key="fx-buy-0pct",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(rep0["spread_pct"], 0.0)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(self._read_ledger()["treasury"]["mutations"][0]["type"], "FX_CONVERT_OUT")
        self.assertEqual(bank_service.get_bank_treasury_report(self.admin_token)["fx_spread_total_rp"], spread_before)

    def test_fx_sell_treasury_guardrail_and_exact_drain_non_negative_balance_after(self):
        # Buy $100+ USD first (1_616_162 -> principal 1_600_000 -> $100.00).
        ok, msg, _ = bank_priority_features.convert_currency(
            self.prio_token, "USD", "idr_to_fx", 1_616_162, idempotency_key="fx-seed-usd",
        )
        self.assertTrue(ok, msg)
        usd_amt = 100.0
        gross_idr = 1_600_000
        spread_rp = (gross_idr * 100 + 9_999) // 10_000  # 16_000
        net_payout = gross_idr - spread_rp  # 1_584_000

        # Fail-closed when treasury < net_payout (including 0 and negative).
        for bad_bal in (net_payout - 1, 0, -5_000):
            with self.subTest(treasury_balance=bad_bal):
                self._set_treasury(bad_bal)
                before_bytes = self.ledger_path.read_bytes()
                ok, err_msg, res = bank_priority_features.convert_currency(
                    self.prio_token, "USD", "fx_to_idr", usd_amt, idempotency_key=f"fx-fail-{bad_bal}",
                )
                self.assertFalse(ok)
                self.assertEqual(err_msg, bank_priority_features.FX_TREASURY_INSUFFICIENT_MSG)
                self.assertEqual(res, {})
                self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

        # Exact boundary: treasury == net_payout drains treasury to 0 with non-negative balance_after_rp.
        self._set_treasury(net_payout)
        total_before = self._total_rp()
        ok, msg, _ = bank_priority_features.convert_currency(
            self.prio_token, "USD", "fx_to_idr", usd_amt, idempotency_key="fx-exact-drain",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        treasury = self._read_ledger()["treasury"]
        self.assertEqual(treasury["balance_rp"], 0)
        latest_payout, latest_spread = treasury["mutations"][:2]
        self.assertEqual((latest_spread["type"], latest_spread["balance_after_rp"]), ("FX_SPREAD", gross_idr))
        self.assertEqual((latest_payout["type"], latest_payout["balance_after_rp"]), ("FX_CONVERT_IN", 0))

    def test_investment_buy_and_sell_double_entry_conservation_fee_and_idempotency(self):
        # Default 0.5% fee per trade.
        total_before = self._total_rp()
        ok, msg, buy_rep = bank_priority_features.trade_investment(
            self.prio_token, "RDPU", "buy", 1_000_000, idempotency_key="inv-buy-1",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(buy_rep["fee_pct"], 0.5)
        self.assertNotIn("market_day_offset", buy_rep)
        self.assertEqual(self._total_rp(), total_before)

        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["balance_rp"], 98_995_000)
        self.assertEqual(ledger["treasury"]["balance_rp"], 1_005_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"], {
            "INVEST_BUY": 1_000_000,
            "INVEST_FEE": 5_000,
        })
        self.assertEqual(
            sum(ledger["treasury"]["totals_by_type"].values()),
            ledger["treasury"]["balance_rp"],
        )

        # Idempotency replay causes zero duplicate mutation.
        ok, _msg, replay_rep = bank_priority_features.trade_investment(
            self.prio_token, "RDPU", "buy", 1_000_000, idempotency_key="inv-buy-1",
        )
        self.assertTrue(ok)
        self.assertNotIn("market_day_offset", replay_rep)
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 1_005_000)

        # Report earned_today_rp counts INVEST_FEE only, never INVEST_BUY principal.
        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["earned_today_rp"], 5_000)
        self.assertEqual(report["invest_fee_total_rp"], 5_000)
        self.assertEqual(report["invest_buy_principal_total_rp"], 1_000_000)

        # Insufficient balance when user only has principal without fee.
        self._set_user_balance("prio_user", 100_000)
        before_bytes = self.ledger_path.read_bytes()
        ok, msg, _ = bank_priority_features.trade_investment(
            self.prio_token, "RDPU", "buy", 100_000, idempotency_key="inv-buy-no-fee-bal",
        )
        self.assertFalse(ok)
        self.assertIn("biaya", msg)
        self.assertEqual(self.ledger_path.read_bytes(), before_bytes)
        self._set_user_balance("prio_user", 98_995_000)

        # Partial sell + sell_all.
        units = float(self._read_ledger()["accounts"]["prio_user"]["investment_portfolio"]["holdings"]["RDPU"]["units"])
        nav = float(bank_priority_features.get_instrument_quote("RDPU")["nav_rp"])
        partial_units = round(units / 2.0, 6)
        gross_p = int(round(partial_units * nav))
        fee_p = (gross_p * 50 + 9_999) // 10_000
        net_p = gross_p - fee_p
        total_before = self._total_rp()
        ok, msg, _ = bank_priority_features.trade_investment(
            self.prio_token, "RDPU", "sell", partial_units, idempotency_key="inv-sell-part",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        ledger = self._read_ledger()
        latest_payout, latest_fee = ledger["treasury"]["mutations"][:2]
        self.assertEqual(latest_payout["type"], "INVEST_SELL")
        self.assertEqual(latest_payout["amount_rp"], -gross_p)
        self.assertEqual(latest_fee["type"], "INVEST_FEE")
        self.assertEqual(latest_fee["amount_rp"], fee_p)
        self.assertGreaterEqual(latest_fee["balance_after_rp"], 0)
        self.assertGreaterEqual(latest_payout["balance_after_rp"], 0)
        self.assertEqual(ledger["accounts"]["prio_user"]["balance_rp"], 98_995_000 + net_p)

        rem_units = float(ledger["accounts"]["prio_user"]["investment_portfolio"]["holdings"]["RDPU"]["units"])
        gross_a = int(round(rem_units * nav))
        fee_a = (gross_a * 50 + 9_999) // 10_000
        total_before = self._total_rp()
        ok, msg, _ = bank_priority_features.trade_investment(
            self.prio_token, "RDPU", "sell", 0, sell_all=True, idempotency_key="inv-sell-all",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["earned_today_rp"], 5_000 + fee_p + fee_a)
        self.assertEqual(report["invest_fee_total_rp"], 5_000 + fee_p + fee_a)

        # 0.0% fee omits INVEST_FEE and conserves Rp.
        self._update_rates(invest_fee_pct=0.0)
        fee_before = report["invest_fee_total_rp"]
        total_before = self._total_rp()
        ok, msg, rep0 = bank_priority_features.trade_investment(
            self.prio_token, "SBN", "buy", 100_000, idempotency_key="inv-buy-0pct",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(rep0["fee_pct"], 0.0)
        self.assertEqual(self._total_rp(), total_before)
        self.assertEqual(self._read_ledger()["treasury"]["mutations"][0]["type"], "INVEST_BUY")
        self.assertEqual(bank_service.get_bank_treasury_report(self.admin_token)["invest_fee_total_rp"], fee_before)

    def test_investment_sell_treasury_guardrail_and_exact_drain_non_negative_balance_after(self):
        ok, msg, _ = bank_priority_features.trade_investment(
            self.prio_token, "GOLD", "buy", 2_000_000, idempotency_key="inv-seed-gold",
        )
        self.assertTrue(ok, msg)
        units = float(self._read_ledger()["accounts"]["prio_user"]["investment_portfolio"]["holdings"]["GOLD"]["units"])
        nav = float(bank_priority_features.get_instrument_quote("GOLD")["nav_rp"])
        gross = int(round(units * nav))
        fee_rp = (gross * 50 + 9_999) // 10_000
        net_proceeds = gross - fee_rp

        for bad_bal in (net_proceeds - 1, 0, -1_000):
            with self.subTest(treasury_balance=bad_bal):
                self._set_treasury(bad_bal)
                before_bytes = self.ledger_path.read_bytes()
                ok, err_msg, res = bank_priority_features.trade_investment(
                    self.prio_token, "GOLD", "sell", 0, sell_all=True, idempotency_key=f"inv-fail-{bad_bal}",
                )
                self.assertFalse(ok)
                self.assertEqual(err_msg, bank_priority_features.INVEST_TREASURY_INSUFFICIENT_MSG)
                self.assertEqual(res, {})
                self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

        # Exact boundary: treasury == net_proceeds drains treasury to 0, fee recorded first.
        self._set_treasury(net_proceeds)
        total_before = self._total_rp()
        ok, msg, _ = bank_priority_features.trade_investment(
            self.prio_token, "GOLD", "sell", 0, sell_all=True, idempotency_key="inv-exact-drain",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)
        treasury = self._read_ledger()["treasury"]
        self.assertEqual(treasury["balance_rp"], 0)
        latest_payout, latest_fee = treasury["mutations"][:2]
        self.assertEqual((latest_fee["type"], latest_fee["balance_after_rp"]), ("INVEST_FEE", gross))
        self.assertEqual((latest_payout["type"], latest_payout["balance_after_rp"]), ("INVEST_SELL", 0))

    def test_treasury_report_legacy_compatibility_and_organic_earned_today(self):
        # Simulate legacy ledger lacking FX_*, INVEST_*, and SHOP_* keys.
        ledger = self._read_ledger()
        ledger["treasury"]["totals_by_type"] = {}
        ledger["treasury"]["mutations"] = []
        ledger["treasury"]["balance_rp"] = 0
        self._write_ledger(ledger)

        legacy = bank_service.get_bank_treasury_report(self.admin_token)
        for key in (
            "fx_spread_total_rp", "fx_buy_principal_total_rp", "fx_sell_payout_total_rp",
            "invest_fee_total_rp", "invest_buy_principal_total_rp", "invest_sell_payout_total_rp",
            "priority_fee_income_total_rp", "shop_cashout_fee_total_rp", "shop_topup_spread_total_rp",
            "earned_today_rp",
        ):
            self.assertEqual(legacy[key], 0)

        # Combined FX & Investment transactions.
        ok, msg, _ = bank_priority_features.convert_currency(self.prio_token, "USD", "idr_to_fx", 1_000_000)
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_priority_features.trade_investment(self.prio_token, "RDPU", "buy", 1_000_000)
        self.assertTrue(ok, msg)

        report = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(report["fx_spread_total_rp"], 10_000)
        self.assertEqual(report["invest_fee_total_rp"], 5_000)
        self.assertEqual(report["priority_fee_income_total_rp"], 15_000)
        self.assertEqual(report["admin_fee_income_total_rp"], 15_000)
        # Only spread + fee count in earned_today_rp (principals 990k + 1M excluded).
        self.assertEqual(report["earned_today_rp"], 15_000)

        # Optional tier_config validation keeps legacy callers working while rejecting invalid spreads/fees.
        legacy_cfg = bank_tier_engine.DEFAULT_TIER_CONFIG.copy()
        legacy_cfg.pop("fx_spread_pct", None)
        legacy_cfg.pop("invest_fee_pct", None)
        ok, err, clean = bank_tier_engine.validate_tier_config(legacy_cfg)
        self.assertTrue(ok, err)
        self.assertEqual(clean["fx_spread_pct"], bank_tier_engine.DEFAULT_FX_SPREAD_PCT)
        self.assertEqual(clean["invest_fee_pct"], bank_tier_engine.DEFAULT_INVEST_FEE_PCT)

        bad_cfg = dict(legacy_cfg, fx_spread_pct=15.0)
        ok, _err, _ = bank_tier_engine.validate_tier_config(bad_cfg)
        self.assertFalse(ok)
        bad_cfg2 = dict(legacy_cfg, invest_fee_pct=-0.5)
        ok, _err, _ = bank_tier_engine.validate_tier_config(bad_cfg2)
        self.assertFalse(ok)

    def test_bank_portal_wave2_labels_and_friendly_insufficient_treasury_messages(self):
        # Seed FX and Invest holdings first.
        ok, msg, _ = bank_priority_features.convert_currency(self.prio_token, "USD", "idr_to_fx", 1_616_162)
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_priority_features.trade_investment(self.prio_token, "GOLD", "buy", 1_000_000)
        self.assertTrue(ok, msg)
        self._set_treasury(0)

        with patch.dict(sys.modules):
            for name in ("bank_portal", "bank_premium_features", "bank_priority_features", "bank_admin_features"):
                sys.modules.pop(name, None)
            portal = importlib.import_module("bank_portal")
            prio_mod = sys.modules["bank_priority_features"]

            self.assertEqual(portal.AUTH_OUTPUT_COUNT, 71)
            ok, msg, fx_rep = prio_mod.get_fx_wallet_report(self.prio_token)
            self.assertTrue(ok, msg)
            fx_html = portal._render_fx_wallets_html(fx_rep)
            self.assertIn("Spread beli/jual FX aktif", fx_html)
            self.assertIn("1%", fx_html)
            self.assertIn("Kas Bank", fx_html)

            ok, msg, inv_rep = prio_mod.get_investment_portfolio_report(self.prio_token)
            self.assertTrue(ok, msg)
            inv_html = portal._render_inv_summary_html(inv_rep)
            self.assertIn("Biaya transaksi beli &amp; jual", inv_html)
            self.assertIn("0.5%", inv_html)
            self.assertIn("Kas Bank", inv_html)
            self.assertIn("Tanggal referensi pasar", inv_html)
            self.assertNotIn("Hari simulasi", inv_html)
            self.assertNotIn("market_day_offset", inv_html)

            treasury_rep = bank_service.get_bank_treasury_report(self.admin_token)
            treasury_md = portal._render_treasury_summary_md(treasury_rep)
            self.assertIn("Total Spread Multi-Currency FX", treasury_md)
            self.assertIn("Total Biaya Transaksi Investasi", treasury_md)

            with patch.object(portal.gr, "Warning"):
                fx_status, *_ = portal.handle_fx_convert(self.prio_token, "USD", "Valas → IDR", 10, "")
                self.assertIn(prio_mod.FX_TREASURY_INSUFFICIENT_MSG, fx_status)
                inv_status, *_ = portal.handle_inv_sell(self.prio_token, "GOLD", 0, sell_all=True, idem_key="")
                self.assertIn(prio_mod.INVEST_TREASURY_INSUFFICIENT_MSG, inv_status)


if __name__ == "__main__":
    unittest.main()
