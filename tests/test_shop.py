"""Exercise real Bank and Work ledgers with temporary Shop data."""
import asyncio
from base64 import b64encode
import copy
import importlib
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

import gradio as gr


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "synthetic shop password"
INVALID = (
    True, False, 1.5, "1.5", "NaN", float("nan"), "Infinity", float("inf"),
    "-Infinity", -float("inf"), 0, -1,
)


class ShopTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enter(TemporaryDirectory(prefix="celeste-shop-")))
        self.config_path = self.data / "work_economy_v2.json"
        self.config_path.write_bytes((ROOT / self.config_path.name).read_bytes())
        config = SimpleNamespace(DATA_FOLDER=str(self.data), ENABLE_LAN=False)
        modules = self.enter(patch.dict(sys.modules, {"config": config}))
        for name in ("bank_service", "work_service", "shop_service", "work_portal"):
            modules.pop(name, None)
        self.bank = importlib.import_module("bank_service")
        self.work = importlib.import_module("work_service")
        self.shop = importlib.import_module("shop_service")
        self.journal = self.data / ".shop_transaction.json"
        self.enter(patch.object(self.work, "WORK_ECONOMY_CONFIG_PATH", str(self.config_path)))
        self.enter(patch.object(self.work, "_sync_to_dev_vault"))
        self.enter(patch.object(self.bank, "_sync_to_dev_vault"))
        self.bank_admin = self.ok(self.bank.setup_first_bank_admin("bank_admin", PASSWORD, PASSWORD))
        self.bank_token = self.ok(self.bank.register_bank_customer("alice", PASSWORD, PASSWORD))
        self.ok(self.bank.deposit_wallet(self.bank_token, 200_000))
        self.ok(self.bank.create_demo_card(self.bank_token))
        self.card = self.ok(self.bank.get_revealed_card_details(self.bank_token))
        self.token = self.login_worker()

    def enter(self, manager):
        result = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return result

    def ok(self, result):
        self.assertTrue(result[0], result[1])
        return result[2] if len(result) > 2 else None

    def login_worker(self):
        return self.ok(self.work.login_worker_with_card(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        ))

    def ledger(self):
        return json.loads(Path(self.bank.BANK_LEDGER_PATH).read_bytes())

    def profiles(self):
        return json.loads(Path(self.work.WORK_PROFILES_PATH).read_bytes())

    def balances(self):
        return (self.ledger()["accounts"]["alice"]["balance_rp"], self.profiles()["profiles"]["alice"]["celeste_coin"])

    def convert(self, kind, amount):
        quote = self.ok(self.shop.preview_shop(self.token, kind, amount))
        return self.ok(self.shop.confirm_shop(self.token, quote, amount))

    def total_rp(self):
        ledger = self.ledger()
        return sum(acc["balance_rp"] for acc in ledger["accounts"].values()) + ledger["treasury"]["balance_rp"]

    def seed_treasury(self, amount_rp, *, tx_type="SEED_MODAL"):
        ledger = self.ledger()
        self.bank._append_treasury_mutation(ledger, tx_type, "Seed likuiditas tes", amount_rp)
        Path(self.bank.BANK_LEDGER_PATH).write_text(json.dumps(ledger), encoding="utf-8")

    def set_state(self, *, balance_rp=None, coin=None, treasury_rp=None):
        ledger = self.ledger()
        if balance_rp is not None:
            ledger["accounts"]["alice"]["balance_rp"] = balance_rp
        if treasury_rp is not None:
            totals = {"SEED_MODAL": treasury_rp} if treasury_rp else {}
            ledger["treasury"] = {"balance_rp": treasury_rp, "mutations": [], "totals_by_type": totals}
        Path(self.bank.BANK_LEDGER_PATH).write_text(json.dumps(ledger), encoding="utf-8")
        if coin is not None:
            profiles = self.profiles()
            profiles["profiles"]["alice"]["celeste_coin"] = coin
            Path(self.work.WORK_PROFILES_PATH).write_text(json.dumps(profiles), encoding="utf-8")

    def write_economy_override(self, policy_version, **changes):
        base = {
            "idr_per_coin": 1000, "cashout_fee_pct": 10, "min_cashout_coin": 100,
            "daily_cap_coin": 50, "daily_cashout_cap_coin": 0, "topup_spread_pct": 0,
        }
        payload = {
            "version": 1,
            "policy_version": policy_version,
            "updated_at": f"2026-12-26T00:00:{policy_version:02d}+00:00",
            "updated_by": "Control Plane",
            **base,
            **changes,
        }
        override_path = self.data / "work_economy_overrides.json"
        override_path.write_text(json.dumps(payload), encoding="utf-8")
        return override_path

    def coverage_status(self):
        import control_plane_status as cp_status

        with patch.multiple(cp_status, DATA_FOLDER=self.data, WORK_ECONOMY_CONFIG_PATH=self.config_path):
            return cp_status.collect_work_economy_status()

    def test_round_trip_uses_exact_integer_fee_and_linked_ledger_entries(self):
        total_before = self.total_rp()
        topup = self.convert("topup", 150_000)
        self.assertEqual((topup["balance_rp"], topup["celeste_coin"]), (50_000, 175))
        self.assertEqual(self.total_rp(), total_before)
        self.assertEqual(self.ledger()["treasury"]["balance_rp"], 150_000)

        cashout = self.convert("cashout", 101)
        self.assertEqual(self.balances(), (140_900, 74))
        self.assertEqual(self.total_rp(), total_before)
        first, second = cashout["history"]
        self.assertEqual((first["gross_rp"], first["fee_rp"], first["net_rp"]), (101_000, 10_100, 90_900))
        self.assertEqual((second["gross_rp"], second["fee_rp"], second["coin_delta"]), (150_000, 0, 150))
        self.assertEqual(first["treasury_delta_rp"], -90_900)
        self.assertEqual(second["treasury_delta_rp"], 150_000)

        ledger = self.ledger()
        bank_entries = ledger["accounts"]["alice"]["mutations"][:2]
        work_entries = self.profiles()["audit_log"][:2]
        self.assertEqual([entry["amount_rp"] for entry in bank_entries], [90_900, -150_000])
        self.assertEqual([entry["net_coin"] for entry in work_entries], [-101, 150])
        self.assertEqual([entry["type"] for entry in bank_entries], ["SHOP_CASHOUT", "SHOP_TOPUP"])
        self.assertEqual([entry["category"] for entry in work_entries], ["SHOP_CASHOUT", "SHOP_TOPUP"])
        self.assertEqual(
            [entry["transaction_id"] for entry in bank_entries],
            [entry["transaction_id"] for entry in work_entries],
        )
        treasury = ledger["treasury"]
        self.assertEqual(treasury["balance_rp"], 59_100)
        self.assertEqual(treasury["totals_by_type"], {
            "SHOP_TOPUP": 150_000,
            "SHOP_CASHOUT_FEE": 10_100,
            "SHOP_CASHOUT": -101_000,
        })
        self.assertEqual(sum(treasury["totals_by_type"].values()), treasury["balance_rp"])
        report = self.bank.get_bank_treasury_report(self.bank_admin)
        self.assertEqual(report["shop_cashout_fee_total_rp"], 10_100)
        self.assertEqual(report["shop_topup_spread_total_rp"], 0)
        self.assertEqual(report["shop_fee_income_total_rp"], 10_100)
        self.assertEqual(report["earned_today_rp"], 10_100)
        self.assertEqual(json.loads(self.journal.read_bytes())["phase"], "committed")

    def test_priority_cashback_never_runs_for_shop(self):
        self.ok(self.bank.override_customer_tier(self.bank_admin, "alice", "priority", True, "Shop test"))
        before = self.ledger()
        with patch.object(self.bank, "apply_purchase_cashback", wraps=self.bank.apply_purchase_cashback) as cashback:
            self.convert("topup", 150_000)
            self.convert("cashout", 100)
        cashback.assert_not_called()
        after = self.ledger()
        self.assertEqual(after["promo_cashback_total_rp"], before["promo_cashback_total_rp"])
        self.assertEqual(after["accounts"]["alice"]["benefit_usage"], before["accounts"]["alice"]["benefit_usage"])
        self.assertFalse(any(entry["type"] == "CASHBACK" for entry in after["accounts"]["alice"]["mutations"]))
        self.assertEqual(self.balances(), (140_000, 75))

    def test_invalid_amounts_cashout_minimum_and_insufficient_balances(self):
        self.convert("topup", 150_000)
        for kind, more in (("topup", (1001, 51_000)), ("cashout", (99, 176))):
            for invalid in (*INVALID, *more):
                with self.subTest(kind=kind, invalid=invalid):
                    result = self.shop.preview_shop(self.token, kind, invalid, client=f"preview-{kind}")
                    self.assertEqual(result, (False, self.shop.SHOP_ERROR, None))
        quote = self.ok(self.shop.preview_shop(self.token, "cashout", 100))
        for invalid in (False, 1.5, 0, 176):
            self.assertFalse(self.shop.confirm_shop(self.token, quote, invalid)[0])
        self.assertEqual(self.balances(), (50_000, 175))

    def test_configuration_is_read_only_and_stale_preview_is_rejected(self):
        config = json.loads(self.config_path.read_bytes())
        config.update(idr_per_coin=1003, min_cashout_coin=120)
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        # Seed initial treasury so cashing out starter Coin alongside top-up satisfies treasury >= net_rp.
        self.seed_treasury(20_000)
        self.convert("topup", 101_303)
        self.assertFalse(self.shop.preview_shop(self.token, "cashout", 119)[0])
        quote = self.ok(self.shop.preview_shop(self.token, "cashout", 121))
        config["cashout_fee_pct"] = 11
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        expected = self.config_path.read_bytes()
        self.assertFalse(self.shop.confirm_shop(self.token, quote, 121)[0])
        receipt = self.convert("cashout", 121)["history"][0]
        self.assertEqual((receipt["gross_rp"], receipt["fee_rp"], receipt["net_rp"]), (121_363, 13_349, 108_014))
        self.assertEqual(self.balances(), (206_711, 5))
        self.assertEqual(self.config_path.read_bytes(), expected)

    def test_double_submit_is_idempotent_in_both_directions(self):
        for kind, amount in (("topup", 150_000), ("cashout", 100)):
            with self.subTest(kind=kind):
                quote = self.ok(self.shop.preview_shop(self.token, kind, amount))
                barrier = Barrier(2)

                def confirm():
                    barrier.wait(timeout=5)
                    return self.shop.confirm_shop(self.token, quote, amount)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = [pool.submit(confirm) for _ in range(2)]
                    messages = {self.ok_and_message(item.result(timeout=10)) for item in results}
                self.assertEqual(messages, {"Transaksi Shop berhasil.", "Transaksi Shop sudah tercatat."})
                self.assertFalse(self.shop.confirm_shop(self.token, quote, True)[0])
        self.assertEqual(self.balances(), (140_000, 75))
        self.assertEqual(len(self.ledger()["accounts"]["alice"]["shop_receipts"]), 2)

    def ok_and_message(self, result):
        self.ok(result)
        return result[1]

    def test_confirm_rechecks_balance_and_session_after_preview(self):
        quote = self.ok(self.shop.preview_shop(self.token, "topup", 150_000))
        self.convert("topup", 100_000)
        self.assertFalse(self.shop.confirm_shop(self.token, quote, 150_000)[0])
        self.assertEqual(self.balances(), (100_000, 125))
        quote = self.ok(self.shop.preview_shop(self.token, "cashout", 100))
        other_session = self.login_worker()
        self.assertFalse(self.shop.confirm_shop(other_session, quote, 100)[0])
        self.work.logout_work_session(self.token)
        self.assertFalse(self.shop.confirm_shop(self.token, quote, 100)[0])
        self.assertEqual(self.balances(), (100_000, 125))

    def test_process_exit_recovers_before_bank_or_work_can_use_partial_state(self):
        script = dedent("""
            import os
            import sys
            from types import SimpleNamespace

            sys.modules["config"] = SimpleNamespace(DATA_FOLDER=sys.argv[1])
            import shop_journal
            import shop_service
            import work_service

            work_service.WORK_ECONOMY_CONFIG_PATH = sys.argv[2]
            kind, value, exit_after = sys.argv[4:]
            amount = int(value)
            _, _, quote = shop_service.preview_shop(sys.argv[3], kind, amount)
            original = shop_journal.write_json_atomic

            def crash_after_write(path, data):
                original(path, data)
                if os.path.basename(path) == exit_after:
                    os._exit(41)

            shop_journal.write_json_atomic = crash_after_write
            shop_service.confirm_shop(sys.argv[3], quote, amount)
            raise SystemExit(1)
        """)
        self.convert("topup", 100_000)
        for kind, amount, exit_after, access in (
            ("topup", 50_000, "bank_ledger.json", "bank"),
            ("cashout", 100, "work_profiles.json", "work"),
        ):
            with self.subTest(kind=kind):
                before = self.balances()
                before_treasury = copy.deepcopy(self.ledger()["treasury"])
                result = subprocess.run(
                    [sys.executable, "-B", "-c", script, str(self.data), str(self.config_path),
                     self.token, kind, str(amount), exit_after],
                    cwd=ROOT, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(result.returncode, 41, result.stderr)
                journal = json.loads(self.journal.read_bytes())
                self.assertEqual(journal["phase"], "pending")
                self.assertNotEqual(self.balances(), before)
                if access == "bank":
                    self.ok(self.bank.deposit_wallet(self.bank_token, 1_000))
                    before = (before[0] + 1_000, before[1])
                else:
                    self.assertEqual(self.ok(self.work.get_worker_snapshot(self.token))["celeste_coin"], before[1])
                self.assertEqual(self.balances(), before)
                self.assertEqual(self.ledger()["treasury"], before_treasury)
                self.assertEqual(json.loads(self.journal.read_bytes())["phase"], "rolled_back")
                self.assertEqual(len(self.ok(self.shop.get_shop_snapshot(self.token))["history"]), 1)

    def test_preview_and_confirm_reject_non_worker_and_blocked_sessions(self):
        work_admin = self.ok(self.work.setup_first_work_admin("work_admin", PASSWORD, PASSWORD))
        quote = self.ok(self.shop.preview_shop(self.token, "topup", 1_000))
        for unauthorized in ("", "WRKS-invalid", work_admin, self.bank_token):
            self.assertFalse(self.shop.get_shop_snapshot(unauthorized)[0])
            self.assertFalse(self.shop.preview_shop(unauthorized, "topup", 1_000)[0])
            self.assertFalse(self.shop.confirm_shop(unauthorized, quote, 1_000)[0])
        self.ok(self.work.set_worker_suspension(work_admin, "alice", True, "Synthetic block"))
        self.assertFalse(self.shop.confirm_shop(self.token, quote, 1_000)[0])
        self.assertEqual(self.balances(), (200_000, 25))

    def test_history_is_scoped_to_the_bound_bank_account(self):
        self.convert("topup", 1_000)
        bob = self.ok(self.bank.register_bank_customer("bob", PASSWORD, PASSWORD))
        self.ok(self.bank.create_demo_card(bob))
        card = self.ok(self.bank.get_revealed_card_details(bob))
        bob_worker = self.ok(self.work.login_worker_with_card(card["card_number_raw"], card["expiry"], card["cvv"]))
        self.assertEqual(self.ok(self.shop.get_shop_snapshot(bob_worker))["history"], [])
        self.assertEqual(len(self.ok(self.shop.get_shop_snapshot(self.token))["history"]), 1)

    def test_client_limit_and_log_throttle(self):
        with patch.object(self.shop, "SHOP_REQUEST_LIMIT", 3), patch.object(self.shop, "monotonic") as clock:
            clock.return_value = 100
            with self.assertLogs("shop_service", "WARNING") as records:
                for _ in range(3):
                    self.assertEqual(self.shop.get_shop_snapshot("", client="one")[1], self.shop.SHOP_ERROR)
                for _ in range(3):
                    self.assertEqual(self.shop.get_shop_snapshot(self.token, client="one")[1], self.shop.SHOP_RATE_ERROR)
                self.ok(self.shop.get_shop_snapshot(self.token, client="two"))
                clock.return_value += self.shop.SHOP_WINDOW_SECONDS
                self.assertFalse(self.shop.get_shop_snapshot("", client="one")[0])
                self.ok(self.shop.get_shop_snapshot(self.token, client="one"))
        self.assertEqual(len(records.output), 3)
        self.assertEqual(sum("rate_limit" in message for message in records.output), 1)

    def test_per_worker_confirm_limit_applies_across_clients(self):
        with patch.object(self.shop, "SHOP_CONFIRM_LIMIT", 2), patch.object(self.shop, "monotonic") as clock:
            clock.return_value = 100
            self.convert("topup", 1_000)
            self.convert("topup", 1_000)
            quote = self.ok(self.shop.preview_shop(self.token, "topup", 1_000))
            self.assertEqual(self.shop.confirm_shop(self.token, quote, 1_000, client="two")[1], self.shop.SHOP_RATE_ERROR)
            self.assertEqual(self.balances(), (198_000, 27))
            clock.return_value += self.shop.SHOP_WINDOW_SECONDS
            self.ok(self.shop.confirm_shop(self.token, quote, 1_000, client="two"))
            self.assertEqual(self.balances(), (197_000, 28))

    def test_work_render_and_shop_gradio_callbacks_leave_transition_outputs_intact(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from gradio.state_holder import SessionState

        portal = importlib.import_module("work_portal")
        demo = portal.work_demo
        app = gr.mount_gradio_app(FastAPI(), demo, path="/work")
        with TestClient(app) as client:
            self.assertEqual(client.get("/work/").status_code, 200)
            rendered = client.get("/work/config")
        self.assertEqual(rendered.status_code, 200)
        labels = {component["props"].get("label") for component in rendered.json()["components"]}
        self.assertTrue({"Shop", "Saldo Bank", "Saldo Celeste Coin", "10 Transaksi Shop Terakhir"} <= labels)

        state = SessionState(demo)

        async def run(handler, inputs, component=None):
            event = next(
                fn for fn in demo.fns.values()
                if fn.fn is handler and (component is None or component in fn.outputs)
            )
            result = await demo.process_api(event, inputs, state=state)
            self.assertEqual(len(result["data"]), len(event.outputs))
            return dict(zip(event.outputs, result["data"]))

        async def exercise_shop():
            boot = await run(portal.handle_boot, [self.token, -9, "stale-package"])
            self.assertEqual(len(boot), portal.TRANSITION_OUTPUT_COUNT)
            self.assertIsNone(boot[portal.slot_bet_radio]["value"])
            self.assertIsNone(boot[portal.slot_multi_dropdown]["value"])
            self.assertTrue(boot[portal.work_worker_view]["visible"])
            self.assertTrue(set(boot).isdisjoint(portal.shop_refresh_outputs))

            refresh = await run(portal.handle_shop_refresh, [None])
            self.assertEqual(refresh[portal.shop_bank_balance], "Rp 200.000")
            _, topup_quote, _, _, topup_summary, topup_confirm = portal.shop_forms[0]
            preview = await run(portal.handle_shop_preview, [None, None, "150000"], topup_summary)
            self.assertTrue(preview[topup_confirm]["interactive"])
            self.assertIn("150 Coin", preview[topup_summary])
            result = await run(portal.handle_shop_confirm, [None, None, "150000"], topup_confirm)
            self.assertEqual(result[portal.shop_coin_balance], "175 Coin")
            self.assertIsNone(state[topup_quote._id])
            _, _, _, _, cashout_summary, cashout_confirm = portal.shop_forms[1]
            preview = await run(portal.handle_shop_preview, [None, None, "101"], cashout_summary)
            for text in ("Kotor", "Rp 101.000", "Potongan (10%)", "Rp 10.100", "Bersih ke Bank", "Rp 90.900"):
                self.assertIn(text, preview[cashout_summary])
            result = await run(portal.handle_shop_confirm, [None, None, "101"], cashout_confirm)
            self.assertEqual(result[portal.shop_bank_balance], "Rp 140.900")
            self.assertEqual(len(result[portal.shop_history]["data"]), 2)

        asyncio.run(exercise_shop())

    def test_topup_double_entry_conservation_and_coverage_with_zero_and_positive_spread(self):
        # Sub-case 1: initial coverage < 100% (25 starter Coin, treasury = 0 -> 0.0%).
        self.assertEqual(self.coverage_status()["coverage_ratio_pct"], 0.0)
        total_before = self.total_rp()
        self.write_economy_override(1, topup_spread_pct=0)
        self.convert("topup", 100_000)
        ledger = self.ledger()
        self.assertEqual(self.total_rp(), total_before)
        self.assertEqual(ledger["treasury"]["balance_rp"], 100_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"], {"SHOP_TOPUP": 100_000})
        self.assertNotIn("SHOP_TOPUP_SPREAD", ledger["treasury"]["totals_by_type"])
        report = self.bank.get_bank_treasury_report(self.bank_admin)
        self.assertEqual(report["earned_today_rp"], 0)
        self.assertEqual(report["shop_topup_spread_total_rp"], 0)
        zero_below = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(zero_below, 80.0)

        self.set_state(balance_rp=200_000, coin=25, treasury_rp=0)
        total_before = self.total_rp()
        self.write_economy_override(2, topup_spread_pct=5)
        self.convert("topup", 100_000)
        ledger = self.ledger()
        self.assertEqual(self.total_rp(), total_before)
        self.assertEqual(self.balances(), (95_000, 125))
        self.assertEqual(ledger["treasury"]["balance_rp"], 105_000)
        self.assertEqual(ledger["treasury"]["totals_by_type"], {
            "SHOP_TOPUP": 100_000,
            "SHOP_TOPUP_SPREAD": 5_000,
        })
        self.assertEqual(sum(ledger["treasury"]["totals_by_type"].values()), 105_000)
        report = self.bank.get_bank_treasury_report(self.bank_admin)
        self.assertEqual(report["earned_today_rp"], 5_000)
        self.assertEqual(report["shop_topup_spread_total_rp"], 5_000)
        self.assertEqual(report["shop_fee_income_total_rp"], 5_000)
        spread_below = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(spread_below, 84.0)
        self.assertGreater(spread_below, zero_below)

        # Sub-case 2: initial coverage == 100%.
        self.set_state(balance_rp=200_000, coin=100, treasury_rp=100_000)
        self.write_economy_override(3, topup_spread_pct=0)
        self.convert("topup", 100_000)
        zero_eq = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(zero_eq, 100.0)

        self.set_state(balance_rp=200_000, coin=100, treasury_rp=100_000)
        self.write_economy_override(4, topup_spread_pct=5)
        self.convert("topup", 100_000)
        spread_eq = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(spread_eq, 102.5)
        self.assertGreater(spread_eq, zero_eq)

        # Sub-case 3: initial coverage > 100% (adding equal G to numerator & denominator moves ratio toward 100%).
        self.set_state(balance_rp=200_000, coin=100, treasury_rp=120_000)
        self.assertEqual(self.coverage_status()["coverage_ratio_pct"], 120.0)
        self.write_economy_override(5, topup_spread_pct=0)
        self.convert("topup", 100_000)
        zero_above = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(zero_above, 110.0)
        self.assertGreaterEqual(zero_above, 100.0)

        self.set_state(balance_rp=200_000, coin=100, treasury_rp=120_000)
        self.write_economy_override(6, topup_spread_pct=5)
        self.convert("topup", 100_000)
        spread_above = self.coverage_status()["coverage_ratio_pct"]
        self.assertEqual(spread_above, 112.5)
        self.assertGreater(spread_above, zero_above)

    def test_cashout_double_entry_fee_income_conservation_and_coverage(self):
        # Legacy ledger compatibility: missing SHOP_* keys in totals_by_type default to 0.
        legacy_report = self.bank.get_bank_treasury_report(self.bank_admin)
        for key in (
            "shop_cashout_fee_total_rp", "shop_topup_spread_total_rp",
            "shop_fee_income_total_rp", "shop_topup_principal_total_rp", "shop_cashout_payout_total_rp",
        ):
            self.assertEqual(legacy_report[key], 0)

        # Standard 10% cashout fee from 100% coverage state.
        self.set_state(balance_rp=50_000, coin=200, treasury_rp=200_000)
        self.assertEqual(self.coverage_status()["coverage_ratio_pct"], 100.0)
        total_before = self.total_rp()
        self.convert("cashout", 100)
        self.assertEqual(self.total_rp(), total_before)
        self.assertEqual(self.balances(), (140_000, 100))

        ledger = self.ledger()
        treasury = ledger["treasury"]
        self.assertEqual(treasury["balance_rp"], 110_000)
        latest_payout, latest_fee = treasury["mutations"][:2]
        self.assertEqual((latest_payout["type"], latest_payout["amount_rp"], latest_payout["balance_after_rp"]),
                         ("SHOP_CASHOUT", -100_000, 110_000))
        self.assertEqual((latest_fee["type"], latest_fee["amount_rp"], latest_fee["balance_after_rp"]),
                         ("SHOP_CASHOUT_FEE", 10_000, 210_000))
        self.assertEqual(treasury["totals_by_type"]["SHOP_CASHOUT_FEE"], 10_000)
        self.assertEqual(treasury["totals_by_type"]["SHOP_CASHOUT"], -100_000)
        self.assertEqual(sum(treasury["totals_by_type"].values()), treasury["balance_rp"])
        report = self.bank.get_bank_treasury_report(self.bank_admin)
        self.assertEqual(report["shop_cashout_fee_total_rp"], 10_000)
        self.assertEqual(report["shop_fee_income_total_rp"], 10_000)
        self.assertEqual(report["admin_fee_income_total_rp"], 10_000)
        self.assertEqual(report["earned_today_rp"], 10_000)
        self.assertEqual(self.coverage_status()["coverage_ratio_pct"], 110.0)

        # Exact liquidity boundary: treasury == net_rp -> balance_after_rp stays non-negative for both entries.
        self.set_state(balance_rp=50_000, coin=100, treasury_rp=90_000)
        total_before = self.total_rp()
        self.convert("cashout", 100)
        self.assertEqual(self.total_rp(), total_before)
        treasury = self.ledger()["treasury"]
        self.assertEqual(treasury["balance_rp"], 0)
        latest_payout, latest_fee = treasury["mutations"][:2]
        self.assertEqual((latest_payout["type"], latest_payout["balance_after_rp"]), ("SHOP_CASHOUT", 0))
        self.assertEqual((latest_fee["type"], latest_fee["balance_after_rp"]), ("SHOP_CASHOUT_FEE", 100_000))

        # 0% cashout fee omits SHOP_CASHOUT_FEE entry and still conserves total Rp.
        self.write_economy_override(1, cashout_fee_pct=0)
        self.set_state(balance_rp=50_000, coin=100, treasury_rp=100_000)
        total_before = self.total_rp()
        self.convert("cashout", 100)
        self.assertEqual(self.total_rp(), total_before)
        treasury = self.ledger()["treasury"]
        self.assertEqual(treasury["balance_rp"], 0)
        self.assertEqual([m["type"] for m in treasury["mutations"]], ["SHOP_CASHOUT"])
        self.assertNotIn("SHOP_CASHOUT_FEE", treasury["totals_by_type"])

    def test_cashout_rejected_safely_when_treasury_insufficient(self):
        # Case 1: preview_shop fails closed when treasury < net_rp.
        self.set_state(balance_rp=50_000, coin=100, treasury_rp=89_999)
        before_bank = Path(self.bank.BANK_LEDGER_PATH).read_bytes()
        before_work = Path(self.work.WORK_PROFILES_PATH).read_bytes()
        self.assertEqual(
            self.shop.preview_shop(self.token, "cashout", 100),
            (False, self.shop.SHOP_TREASURY_ERROR, None),
        )
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), before_bank)
        self.assertEqual(Path(self.work.WORK_PROFILES_PATH).read_bytes(), before_work)

        # Case 2: confirm_shop rechecks liquidity and leaves zero partial mutations when treasury drops after preview.
        self.set_state(balance_rp=50_000, coin=100, treasury_rp=90_000)
        quote = self.ok(self.shop.preview_shop(self.token, "cashout", 100))
        self.set_state(treasury_rp=89_999)
        before_bank = Path(self.bank.BANK_LEDGER_PATH).read_bytes()
        before_work = Path(self.work.WORK_PROFILES_PATH).read_bytes()
        self.assertEqual(
            self.shop.confirm_shop(self.token, quote, 100),
            (False, self.shop.SHOP_TREASURY_ERROR, None),
        )
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), before_bank)
        self.assertEqual(Path(self.work.WORK_PROFILES_PATH).read_bytes(), before_work)
        self.assertEqual(self.balances(), (50_000, 100))
        self.assertNotIn("shop_daily_cashout", self.ledger()["accounts"]["alice"])
        self.assertNotIn("shop_receipts", self.ledger()["accounts"]["alice"])

    def test_pending_shop_journal_rollback_restores_treasury_and_profiles_via_control_plane_adapter(self):
        import control_plane_actions as cp_actions
        import dev_vault

        self.write_economy_override(1, topup_spread_pct=5)
        self.convert("topup", 100_000)
        bank_path = Path(self.bank.BANK_LEDGER_PATH)
        work_path = Path(self.work.WORK_PROFILES_PATH)
        pre_bank_bytes = bank_path.read_bytes()
        pre_work_bytes = work_path.read_bytes()
        pre_ledger = json.loads(pre_bank_bytes)
        pre_profiles = json.loads(pre_work_bytes)

        # Run a real cashout so disk holds mutated treasury, mutations, totals_by_type, user balance, and Coin.
        self.convert("cashout", 100)
        self.assertNotEqual(self.ledger()["treasury"], pre_ledger["treasury"])
        self.assertNotEqual(self.balances(), (pre_ledger["accounts"]["alice"]["balance_rp"],
                                              pre_profiles["profiles"]["alice"]["celeste_coin"]))

        tx_id = "SHOP-" + ("a" * 32)
        self.journal.write_text(json.dumps({
            "version": 1,
            "transaction_id": tx_id,
            "phase": "pending",
            "bank_before": b64encode(pre_bank_bytes).decode("ascii"),
            "work_before": b64encode(pre_work_bytes).decode("ascii"),
        }), encoding="utf-8")

        with patch.multiple(
            dev_vault,
            BANK_LEDGER_PATH=str(bank_path),
            WORK_PROFILES_PATH=str(work_path),
        ):
            summary = {}
            with cp_actions.prepare_work_shop_recover("shop_transaction", summary=summary) as (found, write):
                self.assertTrue(found)
                write()
            self.assertTrue(summary["committed"])

        self.assertEqual(bank_path.read_bytes(), pre_bank_bytes)
        self.assertEqual(work_path.read_bytes(), pre_work_bytes)
        self.assertEqual(self.ledger()["treasury"], pre_ledger["treasury"])
        self.assertEqual(self.balances(), (pre_ledger["accounts"]["alice"]["balance_rp"],
                                           pre_profiles["profiles"]["alice"]["celeste_coin"]))
        self.assertEqual(json.loads(self.journal.read_bytes()), {
            "version": 1, "transaction_id": tx_id, "phase": "rolled_back",
        })


if __name__ == "__main__":
    unittest.main()
