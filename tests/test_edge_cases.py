"""Cross-module edge cases with real services and disposable state only."""

import importlib
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import patch

import gradio as gr
from fastapi.testclient import TestClient

from vault_backup import MAX_ARCHIVE_SIZE


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "synthetic account password"
MASTER = "synthetic vault password"
ARCHIVE_PASSWORD = "synthetic archive password"
DELETE = "/vault/api/account-deletion"
BACKUP = "/vault/api/backup"
INVALID_NUMBERS = (0, -1, 1.5, "1.5", float("nan"), float("inf"), -float("inf"), True, False, "", "NaN", "Infinity")


class EdgeCaseTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="celeste-edge-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / "data"
        self.users = self.root / "users"
        # Production config creates its own directories at import time.
        config = SimpleNamespace(
            DATA_FOLDER=str(self.data),
            USERS_FOLDER=str(self.users),
            USERS_PATH=str(self.data / "users.json"),
            SETTINGS_PATH=str(self.data / "app_settings.json"),
            ENABLE_LAN=False,
            SERVER_PORT=7860,
            ASPECT_RATIOS=[],
            MODELS={},
            DEFAULT_SETTINGS={
                "allow_registration": True,
                "default_user_tier": "free",
                "size_tiers": [[1, 1]],
                "above_max_cost": 1,
                "img2img_cost_multiplier": 1,
                "model_multipliers": {},
                "tiers": {
                    "free": {"daily_quota": 10},
                    "pro": {"daily_quota": 100},
                    "ultra": {"daily_quota": 200},
                    "admin": {"daily_quota": 100},
                },
            },
        )
        demo = SimpleNamespace(queue=lambda: None)
        stubs = {
            "config": config,
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=str(self.root / "exports")),
            "ui": SimpleNamespace(demo=demo),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=demo),
        }
        modules = self.enter_patch(patch.dict(sys.modules, stubs))
        # Import fresh copies so path constants and session caches are isolated per case.
        for name in ("settings_store", "auth", "bank_service", "credit_system",
                     "work_service", "billing", "dev_vault", "main"):
            modules.pop(name, None)
        self.settings = importlib.import_module("settings_store")
        self.auth = importlib.import_module("auth")
        self.bank = importlib.import_module("bank_service")
        self.credit = importlib.import_module("credit_system")
        self.work = importlib.import_module("work_service")
        self.billing = importlib.import_module("billing")
        self.vault = importlib.import_module("dev_vault")
        with patch.object(gr, "mount_gradio_app", side_effect=lambda app, *_args, **_kwargs: app):
            self.main = importlib.import_module("main")
            app = self.main.app
        self.client = TestClient(app, client=("127.0.0.1", 8080))
        self.addCleanup(self.client.close)

    def enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def check_ok(self, result):
        self.assertTrue(result[0], result[1])
        return result[2] if len(result) >= 3 else None

    def app_accounts(self):
        admin = self.check_ok(self.auth.setup_first_admin("app_admin", PASSWORD, PASSWORD))
        alice = self.check_ok(self.auth.register_user_and_login("alice", PASSWORD, PASSWORD))
        return admin, alice

    def bank_accounts(self, balance=100_000):
        admin = self.check_ok(self.bank.setup_first_bank_admin("bank_admin", PASSWORD, PASSWORD))
        alice = self.check_ok(self.bank.register_bank_customer("alice", PASSWORD, PASSWORD))
        self.check_ok(self.bank.register_bank_customer("bob", PASSWORD, PASSWORD))
        self.check_ok(self.bank.update_bank_settings(admin, 10, 250, 5, True))
        self.check_ok(self.bank.deposit_wallet(alice, balance))
        return alice

    def issue_card(self, token):
        self.check_ok(self.bank.create_demo_card(token))
        card = self.check_ok(self.bank.get_revealed_card_details(token))
        return card["card_number_raw"], card["expiry"], card["cvv"]

    def init_vault(self):
        return self.check_ok(self.vault.initialize_vault(MASTER, MASTER))

    def read_json(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def snapshot(self, *, ignore=()):
        # Audit may legitimately grow on rejection. Capture stray staging files too.
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and path.suffix not in (".lock", ".jsonl")
            and path.name not in ignore
        }

    def assert_snapshot(self, before, *, ignore=()):
        after = self.snapshot(ignore=ignore)
        changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
        self.assertEqual(changed, [], "Files missing, changed, or left in staging")

    def assert_generic(self, message):
        self.assertTrue(message)
        for private in ("traceback", 'file "', str(self.root), str(ROOT)):
            self.assertNotIn(private.lower(), message.lower())

    def concurrent_transfers(self, alice, idempotency_key=None):
        authorize = self.bank.require_bank_session
        ready = Barrier(2)

        def authorize_both(token):
            user = authorize(token)
            ready.wait(timeout=10)
            return user

        def transfer():
            return self.bank.transfer_between_users(alice, "bob", 10_000, "double click", idempotency_key=idempotency_key)

        with patch.object(self.bank, "require_bank_session", side_effect=authorize_both):
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = [pool.submit(transfer) for _ in range(2)]
                return [call.result(timeout=20) for call in pending]

    def assert_one_transfer(self, initial_balance):
        ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["transfer_log"]), 1, "Expected one committed transfer")
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], initial_balance - 10_750)
        self.assertEqual(ledger["accounts"]["bob"]["balance_rp"], 10_000)
        self.assertEqual(ledger["treasury"]["balance_rp"], 750)

    def test_bank_duplicate_transfer_with_same_key_debits_once(self):
        alice = self.bank_accounts()
        outcomes = self.concurrent_transfers(alice, idempotency_key="test-transfer-01")
        self.assertTrue(any(ok for ok, _ in outcomes), outcomes)
        self.assert_one_transfer(100_000)

    def test_bank_double_click_from_one_confirmation_debits_once(self):
        alice = self.bank_accounts()
        with patch.dict(sys.modules):
            for name in ("bank_portal", "bank_premium_features", "bank_priority_features", "bank_admin_features"):
                sys.modules.pop(name, None)
            portal = importlib.import_module("bank_portal")
            functions = portal.bank_demo.fns.values()
            confirm = next(fn for fn in functions if fn.fn is portal.handle_confirm_transfer)
            submit = next(fn for fn in functions if fn.fn is portal.handle_transfer_p2p)
            deposit = next(fn for fn in functions if fn.fn is portal.handle_deposit)
            self.assertIs(submit.inputs[-1], confirm.outputs[-1])
            self.assertEqual(submit.inputs[2].preprocess(1.5), 1.5)
            self.assertEqual(deposit.inputs[1].preprocess(1.5), 1.5)
            _, key = confirm.fn(True)
            self.assertTrue(key)
            self.assertEqual(confirm.fn(False)[1], "")

            authorize = self.bank.require_bank_session
            ready = Barrier(2)

            def authorize_both(token):
                user = authorize(token)
                ready.wait(timeout=10)
                return user

            def transfer():
                return submit.fn(alice, "bob", 10_000, "double click", key)

            with patch.object(gr, "Info"):
                with patch.object(self.bank, "require_bank_session", side_effect=authorize_both):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        pending = [pool.submit(transfer) for _ in range(2)]
                        for call in pending:
                            self.assertIn("Berhasil", call.result(timeout=20)[0])
                self.assert_one_transfer(100_000)

                _, new_key = confirm.fn(True)
                self.assertNotEqual(key, new_key)
                self.assertIn("Berhasil", submit.fn(alice, "bob", 10_000, "double click", new_key)[0])
            ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
            self.assertEqual(len(ledger["transfer_log"]), 2)
            self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 78_500)

    def test_bank_concurrent_transfers_cannot_overdraw(self):
        alice = self.bank_accounts(balance=10_750)
        outcomes = self.concurrent_transfers(alice)
        self.assertEqual(sorted(ok for ok, _ in outcomes), [False, True], outcomes)
        self.assertIn("Saldo tidak cukup", next(message for ok, message in outcomes if not ok))
        self.assert_one_transfer(10_750)

    def test_app_concurrent_non_otp_checkout_charges_and_grants_bonus_once(self):
        _, app_token = self.app_accounts()
        card = self.issue_card(self.bank_accounts())
        self.settings.update_subscription_settings(5_000, 20_000, 10_000, 40_000, 25,
                                                   checkout_require_otp=False, merchant_bank_account="bob")
        self.assertFalse(self.settings.is_checkout_otp_required())
        arrived = Event()
        release = Event()
        settle = self.billing.gateway_initiate_payment

        def pause_gateway(**kwargs):
            arrived.set()
            if not release.wait(timeout=15):
                raise TimeoutError("Checkout test did not release the gateway")
            return settle(**kwargs)

        with patch.object(self.billing, "gateway_initiate_payment", side_effect=pause_gateway) as gateway:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.billing.initiate_subscription_checkout, app_token, "pro", 30, *card)
                try:
                    self.assertTrue(arrived.wait(timeout=10), "First checkout did not reach the gateway")
                    second = pool.submit(self.billing.initiate_subscription_checkout, app_token, "pro", 30, *card)
                    rejected = second.result(timeout=5)
                    self.assertFalse(rejected[0], rejected[1])
                    self.assertIn("checkout sebelumnya masih berlangsung", rejected[1])
                finally:
                    release.set()
                ok, message, pending, invoice = first.result(timeout=15)
            self.assertEqual(gateway.call_count, 1)

        self.assertTrue(ok, message)
        self.assertIsNone(pending)
        self.assertEqual((invoice["total_paid_rp"], invoice["bonus_credits"]), (22_000, 25))
        self.assertEqual(self.billing.list_user_invoices(app_token), [invoice])
        self.assertEqual(self.auth.get_session_user(app_token)["tier"], "pro")
        self.assertEqual(self.credit.get_balances("alice", "pro")["bonus_balance"], 25)
        ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["payments"]), 1)
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 78_000)
        self.assertEqual(ledger["accounts"]["bob"]["balance_rp"], 20_000)
        self.assertEqual(ledger["treasury"]["balance_rp"], 2_000)

    def configure_trial_checkout(self, *, otp=False):
        admin, user = self.app_accounts()
        bank = self.bank_accounts(balance=500_000)
        card = self.issue_card(bank)
        self.settings.update_subscription_settings(
            190_000, 49_000, 270_000, 99_000, 20,
            checkout_require_otp=otp, merchant_bank_account="bob",
        )
        return admin, user, bank, card

    def test_app_trial_quote_and_direct_payment_ignore_global_promo(self):
        admin, user, _, card = self.configure_trial_checkout()
        self.check_ok(self.settings.update_subscription_discount(
            "pro_all", True, "percent", 35, label="Promo", session_token=admin,
        ))
        self.assertEqual(self.settings.get_plan_quote("pro", 7)["price_rp"], 123_500)
        self.assertEqual(self.settings.get_plan_quote("pro", 30)["price_rp"], 31_850)
        quote = self.billing.get_trial_quote(user)
        self.assertEqual((quote["price_rp"], quote["duration_days"], quote["discount_badge"]),
                         (25_000, 7, "Trial User Baru"))
        ok, msg, pending, invoice = self.billing.initiate_subscription_checkout(
            user, "pro", 30, *card, trial=True, idempotency_key="trial-order",
        )
        self.assertTrue(ok, msg)
        self.assertIsNone(pending)
        self.assertEqual((invoice["base_amount_rp"], invoice["total_paid_rp"], invoice["duration_days"],
                          invoice["bonus_credits"], invoice["is_trial"]), (25_000, 27_500, 7, 0, True))
        record = self.read_json(self.auth.USERS_PATH)["users"]["alice"]
        self.assertEqual(record["tier"], "pro")
        self.assertIs(record["pro_trial_used"], True)
        self.assertEqual(datetime.fromisoformat(record["tier_expires_at"]) -
                         datetime.fromisoformat(record["pro_trial_used_at"]), timedelta(days=7))
        replay = self.billing.initiate_subscription_checkout(
            user, "pro", 7, *card, trial=True, idempotency_key="trial-order",
        )
        self.assertTrue(replay[0], replay[1])
        self.assertEqual(replay[3], invoice)
        self.assertIsNone(self.billing.get_trial_quote(user))
        self.assertFalse(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True)[0])
        self.assertEqual(self.billing.list_user_invoices(user), [invoice])
        ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 472_500)
        self.assertEqual(ledger["accounts"]["bob"]["balance_rp"], 25_000)

    def test_app_legacy_paid_invoice_blocks_trial_after_logout(self):
        _, user, _, card = self.configure_trial_checkout()
        history = {"username": "alice", "plan_tier": "ultra", "duration_days": 30,
                   "status": "LUNAS", "amount_rp": 99_000}
        with self.billing._app_billing_lock:
            data = self.billing._load_unlocked()
            data["invoices"].append(history)
            self.billing._save_unlocked(data)
        users = self.read_json(self.auth.USERS_PATH)
        account = users["users"]["alice"]
        del account["pro_trial_used"]
        del account["pro_trial_used_at"]
        self.auth._save_users_unlocked(users)
        self.auth.logout_user(user)
        user = self.check_ok(self.auth.login_user("alice", PASSWORD))
        self.assertEqual(self.auth.get_session_user(user)["tier"], "free")
        self.assertIsNone(self.billing.get_trial_quote(user))
        self.assertFalse(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True)[0])
        self.assertEqual(self.billing.list_user_invoices(user), [history])
        self.assertEqual(self.read_json(self.bank.BANK_LEDGER_PATH)["payments"], [])

    def test_app_ultra_is_regular_and_blocks_future_trial(self):
        _, user, _, card = self.configure_trial_checkout()
        self.assertFalse(self.billing.initiate_subscription_checkout(user, "ultra", 7, *card, trial=True)[0])
        ok, msg, _, invoice = self.billing.initiate_subscription_checkout(user, "ultra", 7, *card)
        self.assertTrue(ok, msg)
        self.assertEqual((invoice["base_amount_rp"], invoice["is_trial"]), (270_000, False))
        self.assertIsNone(self.billing.get_trial_quote(user))

    def test_app_trial_admin_snapshots_and_preserves_historical_data(self):
        admin, user, _, card = self.configure_trial_checkout()
        self.check_ok(self.settings.update_subscription_discount(
            "pro_30d", True, "percent", 35, label="Promo lama", session_token=admin,
        ))
        self.check_ok(self.billing.initiate_subscription_checkout(user, "pro", 30, *card))
        settings_path = Path(self.settings.SETTINGS_PATH)
        raw = self.read_json(settings_path)
        raw["retained_setting"] = {"value": 42}
        settings_path.write_text(json.dumps(raw), encoding="utf-8")
        expected_snapshot = settings_path.read_bytes()
        before_billing = Path(self.billing.APP_BILLING_PATH).read_bytes()
        before_users = Path(self.auth.USERS_PATH).read_bytes()
        saved = self.settings.update_trial_settings(False, "30000", "10", "Trial Baru", "210000", "280000",
                                                    session_token=admin)
        self.assertEqual(saved["trial_offer"], {
            "enabled": False, "trial_price": 30_000, "duration_days": 10, "label": "Trial Baru",
            "target_plan": "PRO", "stack_with_promo": False,
        })
        self.assertEqual(saved["subscription_plans"], {
            "pro": {"price_7d": 210_000, "price_30d": 49_000},
            "ultra": {"price_7d": 280_000, "price_30d": 99_000},
        })
        self.assertEqual(saved["subscription_discounts"], raw["subscription_discounts"])
        self.assertEqual(self.read_json(settings_path)["retained_setting"], raw["retained_setting"])
        backups = list(self.data.glob("app_settings.json.pre-trial-*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), expected_snapshot)
        self.assertEqual(Path(self.billing.APP_BILLING_PATH).read_bytes(), before_billing)
        self.assertEqual(Path(self.auth.USERS_PATH).read_bytes(), before_users)
        fresh = self.check_ok(self.auth.register_user_and_login("charlie", PASSWORD, PASSWORD))
        self.assertIsNone(self.billing.get_trial_quote(fresh))
        self.settings.update_trial_settings(True, 30_000, 10, "Trial Baru", 210_000, 280_000,
                                            session_token=admin)
        quote = self.billing.get_trial_quote(fresh)
        self.assertEqual((quote["price_rp"], quote["duration_days"], quote["discount_label"]),
                         (30_000, 10, "Trial Baru"))

    def test_app_trial_admin_rejects_invalid_inputs_and_non_admin(self):
        admin, user = self.app_accounts()
        valid = dict(enabled=True, trial_price=25_000, duration_days=7, label="Trial",
                     pro_price_7d=190_000, ultra_price_7d=270_000)
        before = self.snapshot()
        for operation in (lambda: self.settings.get_trial_settings(session_token=user),
                          lambda: self.settings.update_trial_settings(**valid, session_token=user)):
            with self.assertRaises(gr.Error) as error:
                operation()
            self.assertIn("khusus Admin", error.exception.message)
        for field in ("trial_price", "duration_days", "pro_price_7d", "ultra_price_7d"):
            for value in INVALID_NUMBERS:
                if field == "ultra_price_7d" and type(value) is int and value == 0:
                    continue
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.settings.update_trial_settings(**{**valid, field: value}, session_token=admin)
        for field, value in (("trial_price", 190_001), ("trial_price", 0), ("duration_days", 0),
                             ("enabled", 1), ("label", " ")):
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    self.settings.update_trial_settings(**{**valid, field: value}, session_token=admin)
        self.assert_snapshot(before)

    def test_app_legacy_settings_resolve_new_defaults_without_rewriting_config(self):
        self.data.mkdir(exist_ok=True)
        path = Path(self.settings.SETTINGS_PATH)
        raw = {"subscription_plans": {
            "pro": {"price_7d": 15_000, "price_30d": 51_000},
            "ultra": {"price_7d": 295_000, "price_30d": 101_000},
        }}
        path.write_text(json.dumps(raw), encoding="utf-8")
        settings = self.settings.get_settings()
        self.assertEqual(settings["trial_offer"], self.settings.DEFAULT_TRIAL_OFFER)
        self.assertEqual(settings["subscription_plans"], {
            "pro": {"price_7d": 190_000, "price_30d": 51_000},
            "ultra": {"price_7d": 295_000, "price_30d": 101_000},
        })
        self.assertEqual(self.read_json(path), raw)

    def test_app_trial_otp_double_submit_settles_once(self):
        _, user, bank, card = self.configure_trial_checkout(otp=True)
        pending = self.check_ok(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True))
        otp = self.bank.get_bank_snapshot(bank, is_token=True)["otp_inbox"][0]["code"]
        arrived, release = Event(), Event()
        settle = self.billing.gateway_confirm_payment

        def pause_gateway(*args):
            arrived.set()
            if not release.wait(timeout=10):
                raise TimeoutError("Checkout test did not release the gateway")
            return settle(*args)

        with patch.object(self.billing, "gateway_confirm_payment", side_effect=pause_gateway) as gateway:
            with ThreadPoolExecutor(max_workers=2) as pool:
                confirm = self.billing.confirm_subscription_checkout
                first = pool.submit(confirm, user, pending["checkout_id"], otp)
                try:
                    self.assertTrue(arrived.wait(timeout=10))
                    rejected = pool.submit(confirm, user, pending["checkout_id"], otp).result(timeout=5)
                    self.assertFalse(rejected[0], rejected[1])
                    self.assertIn("checkout sebelumnya masih berlangsung", rejected[1])
                finally:
                    release.set()
                invoice = self.check_ok(first.result(timeout=10))
            self.assertEqual(gateway.call_count, 1)
        self.assertFalse(confirm(user, pending["checkout_id"], otp)[0])
        self.assertEqual(self.billing.list_user_invoices(user), [invoice])
        ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["payments"]), 1)
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 472_500)
        self.assertEqual(self.auth.get_user_record("alice")["tier_expires_at"], invoice["expires_at"])

    def test_app_trial_otp_rechecks_price_before_debit(self):
        admin, user, bank, card = self.configure_trial_checkout(otp=True)
        pending = self.check_ok(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True))
        otp = self.bank.get_bank_snapshot(bank, is_token=True)["otp_inbox"][0]["code"]
        self.settings.update_trial_settings(True, 35_000, 9, "Trial Baru", 190_000, 270_000, session_token=admin)
        result = self.billing.confirm_subscription_checkout(user, pending["checkout_id"], otp)
        self.assertFalse(result[0], result[1])
        self.assertIn("Mulai checkout baru", result[1])
        self.assertIsNone(self.billing.get_pending_checkout("alice"))
        self.assertEqual(self.read_json(self.bank.BANK_LEDGER_PATH)["payments"], [])
        self.assertFalse(self.auth.get_user_record("alice")["pro_trial_used"])
        self.assertEqual(self.billing.get_trial_quote(user)["price_rp"], 35_000)

    def test_app_trial_failed_invoice_write_refunds_and_restores_eligibility(self):
        _, user, _, card = self.configure_trial_checkout()
        save = self.billing._save_unlocked

        def fail_invoice_write(data):
            if data["invoices"]:
                raise OSError("synthetic write failure")
            save(data)

        with patch.object(self.billing, "_save_unlocked", side_effect=fail_invoice_write):
            with self.assertLogs("billing", level="ERROR"):
                failed = self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True)
        self.assertFalse(failed[0])
        self.assertIn("dana dikembalikan", failed[1])
        self.assertEqual(self.billing.list_user_invoices(user), [])
        record = self.auth.get_user_record("alice")
        self.assertEqual((record["tier"], record["pro_trial_used"], record["pro_trial_used_at"]),
                         ("free", False, None))
        self.assertEqual(self.read_json(self.bank.BANK_LEDGER_PATH)["accounts"]["alice"]["balance_rp"], 500_000)
        self.assertEqual(self.billing.get_trial_quote(user)["price_rp"], 25_000)

    def test_app_trial_settlement_marker_survives_gateway_interruption(self):
        _, user, _, card = self.configure_trial_checkout()
        settle = self.billing.gateway_initiate_payment

        def interrupted_gateway(**kwargs):
            self.assertTrue(settle(**kwargs)[0])
            raise OSError("synthetic interruption after bank debit")

        with patch.object(self.billing, "gateway_initiate_payment", side_effect=interrupted_gateway):
            with self.assertLogs("billing", level="ERROR"):
                self.assertFalse(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True)[0])
        self.assertIsNone(self.billing.get_trial_quote(user))
        self.assertFalse(self.billing.initiate_subscription_checkout(user, "pro", 7, *card, trial=True)[0])
        data = self.read_json(self.billing.APP_BILLING_PATH)
        self.assertIn("checkout_id", data["trial_settlements"]["alice"])
        ledger = self.read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["payments"]), 1)
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 472_500)

    def test_app_admin_topup_rejects_invalid_amounts(self):
        admin, _ = self.app_accounts()
        self.credit.top_up("alice", 10, session_token=admin)
        before = self.snapshot()
        for value in (*INVALID_NUMBERS, self.credit.MAX_ADMIN_TOPUP + 1):
            with self.subTest(value=value):
                try:
                    with self.assertRaises(ValueError) as error:
                        self.credit.top_up("alice", value, session_token=admin)
                    self.assert_generic(str(error.exception))
                finally:
                    self.assert_snapshot(before)

    def test_bank_rejects_invalid_deposit_and_transfer_amounts(self):
        alice = self.bank_accounts()
        operations = (
            ("deposit", self.bank.MAX_DEPOSIT_PER_TX, lambda amount: self.bank.deposit_wallet(alice, amount)),
            ("transfer", self.bank.MAX_TRANSFER_PER_TX, lambda amount: self.bank.transfer_between_users(alice, "bob", amount)),
        )
        for operation, maximum, submit in operations:
            for value in (*INVALID_NUMBERS, maximum + 1, 1e308):
                with self.subTest(operation=operation, value=value):
                    before = self.snapshot()
                    try:
                        ok, message = submit(value)
                        self.assertFalse(ok, message)
                        self.assert_generic(message)
                    finally:
                        self.assert_snapshot(before)

    def deletion_request(self, token, action="execute"):
        body = {"username": "alice"}
        if action == "execute":
            body["confirm_username"] = "alice"
        return self.client.post(f"{DELETE}/{action}", json=body, headers={"X-Vault-Token": token})

    def deletion_fixture(self):
        self.init_vault()
        admin, _ = self.app_accounts()
        self.credit.top_up("alice", 10, session_token=admin)
        card = self.issue_card(self.bank_accounts())
        self.check_ok(self.work.setup_first_work_admin("work_admin", PASSWORD, PASSWORD))
        self.check_ok(self.work.login_worker_with_card(*card))
        vault_token = self.check_ok(self.vault.unlock_vault(MASTER))
        self.check_ok(self.vault.save_credential_note(vault_token, "app:alice", PASSWORD, "synthetic note"))
        image = self.users / "alice" / "sample.png"
        image.write_bytes(b"synthetic output contents")
        preview = self.deletion_request(vault_token, "preview")
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertTrue(preview.json()["preview"]["can_delete"])
        self.assertEqual(preview.json()["preview"]["sessions"]["total"], 3)
        return vault_token, image

    def test_permanent_deletion_rolls_back_after_partial_commit(self):
        token, image = self.deletion_fixture()
        before = self.snapshot()
        execute = self.vault.execute_permanent_account_deletion
        injected = []

        def fail_during_commit(path):
            if path == self.vault.APP_USERS_PATH:
                self.assertFalse(image.exists(), "Expected output directory in staging")
                self.assertNotIn("alice", self.read_json(self.bank.BANK_USERS_PATH)["users"])
                injected.append(path)
                raise OSError(f"Synthetic write failure at {path}")

        def execute_with_fault(*args):
            return execute(*args, _fault_hook=fail_during_commit)

        with patch.object(self.main, "execute_permanent_account_deletion", side_effect=execute_with_fault):
            with self.assertLogs("dev_vault", level="ERROR"):
                response = self.deletion_request(token)
        self.assertEqual(injected, [self.vault.APP_USERS_PATH])
        self.assertEqual(response.status_code, 500, response.text)
        self.assertEqual(response.json(), {"detail": {"message": self.vault.ACCOUNT_DELETION_ERROR}})
        self.assert_generic(response.text)
        self.assert_snapshot(before)

    def test_permanent_deletion_recovers_after_process_exit(self):
        token, _ = self.deletion_fixture()
        before = self.snapshot()
        worker = dedent("""
            import json
            import os
            import sys
            from pathlib import Path
            from types import SimpleNamespace

            data, users, master, phase = sys.argv[1:]
            sys.modules["config"] = SimpleNamespace(DATA_FOLDER=data, USERS_FOLDER=users)
            import dev_vault as vault
            import file_lock

            ok, _, token = vault.unlock_vault(master)
            if not ok:
                sys.exit(72)
            replace = file_lock.atomic_replace_with_retry

            def interrupt(source, target):
                if phase == "prepared" and target == vault.APP_USERS_PATH:
                    os._exit(73)
                replace(source, target)
                if phase == "committed" and Path(target) == vault._account_deletion_journal_path():
                    if json.loads(Path(target).read_bytes())["phase"] == "committed":
                        os._exit(73)

            file_lock.atomic_replace_with_retry = interrupt
            vault.execute_permanent_account_deletion(token, "alice", "alice")
        """)
        for phase, recover_at in (("prepared", "vault access"), ("prepared", "startup"), ("committed", "startup")):
            with self.subTest(phase=phase, recover_at=recover_at):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", worker, str(self.data), str(self.users), MASTER, phase],
                    cwd=ROOT, timeout=25, capture_output=True,
                )
                self.assertEqual(result.returncode, 73, result.stderr.decode(errors="replace"))
                journal = self.vault._account_deletion_journal_path()
                self.assertEqual(self.read_json(journal)["phase"], phase)
                self.assertTrue(list(self.users.glob(".__del_staging_alice_*")))
                if phase == "prepared":
                    self.assertTrue(list(self.data.glob("users.json.delete.*.tmp")))
                if recover_at == "vault access":
                    self.assertTrue(self.vault.is_vault_unlocked(token))
                else:
                    with TestClient(self.main.app, client=("127.0.0.1", 8080)) as server:
                        self.assertEqual(server.get("/api/bank/health").status_code, 200)
                self.assertFalse(journal.exists())
                self.assertFalse(list(self.root.rglob("*.tmp")))
                self.assertFalse(list(self.users.glob(".__del_staging_alice_*")))
                if phase == "prepared":
                    self.assert_snapshot(before)
                else:
                    self.assertNotIn("alice", self.read_json(self.vault.APP_USERS_PATH)["users"])
                    self.assertNotIn("alice", self.read_json(self.vault.BANK_USERS_PATH)["users"])
                    self.assertNotIn("alice", self.read_json(self.vault.WORK_PROFILES_PATH)["profiles"])
                    self.assertFalse((self.users / "alice").exists())

    def expire_session(self, path, token):
        store = self.read_json(path)
        now = datetime.now()
        store["sessions"][token].update(
            created_at=(now - timedelta(days=31)).isoformat(),
            expires_at=(now - timedelta(days=1)).isoformat(),
        )
        Path(path).write_text(json.dumps(store, indent=2), encoding="utf-8")

    def exercise_stale_sessions(self, *, expired):
        vault_token = self.init_vault()
        _, app_token = self.app_accounts()
        bank_token = self.bank_accounts()
        card = self.issue_card(bank_token)
        work_token = self.check_ok(self.work.login_worker_with_card(*card))
        sessions = (
            (self.auth.SESSIONS_PATH, app_token, self.auth.logout_user),
            (self.bank.BANK_SESSIONS_PATH, bank_token, self.bank.logout_bank_user),
            (self.work.WORK_SESSIONS_PATH, work_token, self.work.logout_work_session),
        )
        for path, token, logout in sessions:
            if expired:
                self.expire_session(path, token)
            else:
                logout(token)
        if expired:
            self.vault._vault_sessions[vault_token]["last_activity"] -= self.vault.AUTO_LOCK_SECONDS + 1
        else:
            self.vault.lock_vault(vault_token)

        ignore = tuple(Path(path).name for path, _, _ in sessions)
        before = self.snapshot(ignore=ignore)
        with self.subTest(portal="/app"):
            with self.assertRaises(gr.Error) as error:
                self.billing.initiate_subscription_checkout(app_token, "pro", 7, *card)
            self.assertIn("Sesi tidak valid", error.exception.message)
            self.assert_generic(error.exception.message)
        with self.subTest(portal="/bank"):
            with self.assertRaises(gr.Error) as error:
                self.bank.transfer_between_users(bank_token, "bob", 1_000)
            self.assertIn("Sesi Celeste Bank tidak valid", error.exception.message)
            self.assert_generic(error.exception.message)
        with self.subTest(portal="/work"):
            ok, message, result = self.work.spin_mini_slot(work_token, "bet", 2_000)
            self.assertFalse(ok)
            self.assertIsNone(result)
            self.assertIn("Sesi pekerja tidak valid", message)
            self.assert_generic(message)
        with self.subTest(portal="/vault"):
            response = self.deletion_request(vault_token)
            self.assertEqual(response.status_code, 401, response.text)
            self.assertEqual(response.json(), {"detail": "Brankas terkunci atau token sesi Vault tidak valid."})
            self.assert_generic(response.text)
        for path, token, _ in sessions:
            self.assertNotIn(token, self.read_json(path)["sessions"])
        self.assert_snapshot(before, ignore=ignore)

    def test_logged_out_tokens_cannot_mutate_any_portal(self):
        self.exercise_stale_sessions(expired=False)

    def test_expired_tokens_cannot_mutate_any_portal(self):
        self.exercise_stale_sessions(expired=True)

    def upload(self, action, token, archive, password=ARCHIVE_PASSWORD):
        return self.client.post(
            f"{BACKUP}/restore/{action}",
            headers={"X-Vault-Token": token, "X-Vault-Confirm-Restore": "true"},
            data={"backup_password": password},
            files={"file": ("edge.cvault", archive, "application/octet-stream")},
        )

    def test_bad_backups_share_cooldown_and_preserve_active_vault(self):
        token = self.init_vault()
        export = self.client.post(f"{BACKUP}/export", headers={"X-Vault-Token": token},
                                  json={"backup_password": ARCHIVE_PASSWORD})
        self.assertEqual(export.status_code, 200, export.text)
        archive = export.content
        self.check_ok(self.vault.save_credential_note(token, "app:alice", PASSWORD, "active vault only"))
        before = self.snapshot()

        with patch.object(self.main, "monotonic", return_value=100.0) as clock:
            failures = (
                ("preview", archive, "wrong archive password"),
                ("execute", archive[:16], ARCHIVE_PASSWORD),
                ("preview", archive[:-1], ARCHIVE_PASSWORD),
                ("execute", archive, "wrong archive password"),
                ("preview", b"corrupt backup", ARCHIVE_PASSWORD),
            )
            for action, payload, password in failures:
                response = self.upload(action, token, payload, password)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(response.json(), {"detail": "Password backup salah atau file backup rusak."})
                self.assert_generic(response.text)
                self.assert_snapshot(before)

            for action in ("execute", "preview"):
                response = self.upload(action, token, archive)
                self.assertEqual(response.status_code, 429, response.text)
                self.assertEqual(response.headers["Retry-After"], "60")
                self.assert_generic(response.text)
                self.assert_snapshot(before)

            clock.return_value = 160.0
            self.assertEqual(self.upload("preview", token, archive).status_code, 200)
        self.assert_snapshot(before)
        self.assertEqual(self.check_ok(self.vault.get_vault_entry(token, "app:alice"))["note"], "active vault only")

    def test_backup_larger_than_upload_limit_does_not_touch_active_vault(self):
        token = self.init_vault()
        before = self.snapshot()
        response = self.upload("execute", token, bytes(MAX_ARCHIVE_SIZE + 1))
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(response.json(), {"detail": "Ukuran backup melebihi batas."})
        self.assert_generic(response.text)
        self.assert_snapshot(before)


if __name__ == "__main__":
    unittest.main()
