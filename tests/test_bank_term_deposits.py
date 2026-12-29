"""Isolated unit tests for Term Deposits backend foundation (Sub-tahap 2C-1) in /bank."""

from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gradio as gr

import bank_service
import bank_term_deposit_engine as td_engine
import config


class TestBankTermDeposits(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-td-")))
        self.users_dir = self.root / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.users_path = self.root / "bank_users.json"
        self.sessions_path = self.root / "bank_sessions.json"
        self.secret_path = self.root / ".bank_browser_secret"
        self.ledger_path = self.root / "bank_ledger.json"
        self.key_path = self.root / ".billing_card_key"

        stack.enter_context(patch.multiple(
            config,
            DATA_FOLDER=str(self.root),
            USERS_FOLDER=str(self.users_dir),
        ))
        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.users_path),
            BANK_SESSIONS_PATH=str(self.sessions_path),
            BANK_SECRET_PATH=str(self.secret_path),
            BANK_LEDGER_PATH=str(self.ledger_path),
            BILLING_KEY_PATH=str(self.key_path),
        ))
        stack.enter_context(patch.object(bank_service, "_sync_to_dev_vault", return_value=None))
        bank_service.set_control_plane_client(None)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        self.t0 = datetime(2026, 12, 1, 9, 0, 0)

    def _register_and_seed(self, username: str, balance_rp: int) -> str:
        ok, msg, tok = bank_service.register_bank_customer(
            username, "UserPass123!", "UserPass123!", display_name=username.title(),
        )
        self.assertTrue(ok, msg)
        if balance_rp > 0:
            ok, msg = bank_service.deposit_wallet(tok, balance_rp, f"Seed {username}")
            self.assertTrue(ok, msg)
        return tok

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _write_ledger(self, data: dict) -> None:
        self.ledger_path.write_text(json.dumps(data), encoding="utf-8")

    def _set_treasury_balance(self, amount_rp: int) -> None:
        ledger = self._read_ledger()
        ledger["treasury"]["balance_rp"] = int(amount_rp)
        self._write_ledger(ledger)

    def _total_rp(self) -> int:
        ledger = self._read_ledger()
        return sum(int(acc.get("balance_rp", 0)) for acc in ledger["accounts"].values()) + int(
            ledger["treasury"].get("balance_rp", 0)
        )

    def test_a_default_config_legacy_fallback_and_validation(self):
        cfg = bank_service.get_term_deposit_config()
        self.assertEqual(cfg["enabled"], True)
        self.assertEqual(cfg["tenors"], {30: 4.0, 90: 6.0, 180: 8.0})
        self.assertEqual(cfg["min_principal_rp"], 100_000)
        self.assertEqual(cfg["max_active_per_account"], 10)
        self.assertEqual(cfg["early_break_penalty_pct"], 0.0)
        self.assertEqual(cfg["treasury_liquidity_buffer_ratio"], 1.0)

        # Legacy ledger without term_deposit_config or account term_deposits loads cleanly
        self._register_and_seed("legacy_user", 500_000)
        legacy = self._read_ledger()
        legacy.pop("term_deposit_config", None)
        legacy["accounts"]["legacy_user"].pop("term_deposits", None)
        self._write_ledger(legacy)

        reloaded_cfg = bank_service.get_term_deposit_config()
        self.assertEqual(reloaded_cfg, td_engine.DEFAULT_TERM_DEPOSIT_CONFIG)
        self.assertEqual(bank_service.list_term_deposits("legacy_user", now=self.t0), [])
        summary = bank_service.get_term_deposit_summary("legacy_user", now=self.t0)
        self.assertEqual(summary["total_count"], 0)
        self.assertEqual(summary["locked_principal_rp"], 0)
        self.assertEqual(summary["active_interest_liability_rp"], 0)

        # Admin-only config update + audit log
        cust_tok = self._register_and_seed("not_admin", 100_000)
        valid_update = {
            "enabled": True,
            "tenors": {30: 5.0, 90: 7.5},
            "min_principal_rp": 250_000,
            "max_active_per_account": 5,
            "early_break_penalty_pct": 2.5,
            "treasury_liquidity_buffer_ratio": 0.8,
        }
        with self.assertRaises(gr.Error):
            bank_service.update_term_deposit_config(cust_tok, valid_update)

        ok, msg, saved = bank_service.update_term_deposit_config(
            self.admin_token, valid_update, reason="Penyesuaian bunga promo",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(saved["tenors"], {30: 5.0, 90: 7.5})
        self.assertEqual(saved["min_principal_rp"], 250_000)
        self.assertEqual(saved["max_active_per_account"], 5)
        self.assertEqual(saved["early_break_penalty_pct"], 2.5)
        self.assertEqual(saved["treasury_liquidity_buffer_ratio"], 0.8)

        audit_actions = [e.get("action") for e in bank_service.list_admin_audit_log(self.admin_token)]
        self.assertIn("TERM_DEPOSIT_CONFIG_UPDATE", audit_actions)

        # Fail-closed validation rejects invalid configs
        bad_configs = [
            dict(valid_update, enabled="yes"),
            dict(valid_update, tenors={}),
            dict(valid_update, tenors={0: 4.0}),
            dict(valid_update, tenors={-30: 4.0}),
            dict(valid_update, tenors={30: -1.0}),
            dict(valid_update, tenors={30: 101.0}),
            dict(valid_update, tenors={30: float("nan")}),
            dict(valid_update, tenors={30: True}),
            dict(valid_update, tenors={30: 4.0, "30": 5.0}),
            dict(valid_update, min_principal_rp=0),
            dict(valid_update, min_principal_rp=-100_000),
            dict(valid_update, min_principal_rp=100_000.5),
            dict(valid_update, min_principal_rp=True),
            dict(valid_update, max_active_per_account=0),
            dict(valid_update, max_active_per_account=101),
            dict(valid_update, early_break_penalty_pct=-0.1),
            dict(valid_update, early_break_penalty_pct=100.1),
            dict(valid_update, early_break_penalty_pct=False),
            dict(valid_update, treasury_liquidity_buffer_ratio=0.0),
            dict(valid_update, treasury_liquidity_buffer_ratio=1.5),
        ]
        for bad in bad_configs:
            ok, _err, _ = bank_service.update_term_deposit_config(self.admin_token, bad)
            self.assertFalse(ok, f"Expected fail-closed rejection for config={bad!r}")

        # Verify persisted config unchanged after rejected updates
        self.assertEqual(bank_service.get_term_deposit_config(), saved)

        # String tenor keys in JSON ledger normalize back to ints safely
        raw = self._read_ledger()
        raw["term_deposit_config"]["tenors"] = {"60": 5.25, "30": 4.0}
        self._write_ledger(raw)
        self.assertEqual(bank_service.get_term_deposit_config()["tenors"], {30: 4.0, 60: 5.25})

    def test_b_fail_closed_open_rejections_and_treasury_guardrail(self):
        alice_tok = self._register_and_seed("alice", 5_000_000)
        self._register_and_seed("blocked_u", 1_000_000)
        ok, msg = bank_service.set_bank_account_block(self.admin_token, "blocked_u", True, "Audit")
        self.assertTrue(ok, msg)

        self._set_treasury_balance(1_000_000)

        # Below minimum principal
        ok, _msg, c = bank_service.open_term_deposit("alice", 99_999, 30, now=self.t0)
        self.assertFalse(ok)
        self.assertIsNone(c)

        # Invalid numeric inputs (negative, zero, float, bool, string garbage)
        for bad_amt in (-100_000, 0, 100_000.5, True, "abc", ""):
            ok, _msg, _ = bank_service.open_term_deposit("alice", bad_amt, 30, now=self.t0)
            self.assertFalse(ok, f"Expected rejection for principal={bad_amt!r}")

        for bad_tenor in (-30, 0, 45, 30.0, False, "45"):
            ok, _msg, _ = bank_service.open_term_deposit("alice", 100_000, bad_tenor, now=self.t0)
            self.assertFalse(ok, f"Expected rejection for tenor={bad_tenor!r}")

        # Insufficient balance
        ok, _msg, _ = bank_service.open_term_deposit("alice", 5_000_001, 30, now=self.t0)
        self.assertFalse(ok)

        # Blocked account & bank_admin
        ok, _msg, _ = bank_service.open_term_deposit("blocked_u", 100_000, 30, now=self.t0)
        self.assertFalse(ok)
        ok, _msg, _ = bank_service.open_term_deposit("bank_admin", 100_000, 30, now=self.t0)
        self.assertFalse(ok)

        # Wrong session token rejected
        bob_tok = self._register_and_seed("bob", 500_000)
        ok, _msg, _ = bank_service.open_term_deposit("alice", 100_000, 30, now=self.t0, session_token=bob_tok)
        self.assertFalse(ok)

        # Max active per account (10)
        for i in range(10):
            ok, msg, c = bank_service.open_term_deposit(
                "alice", 100_000, 30, now=self.t0 + timedelta(seconds=i), session_token=alice_tok,
            )
            self.assertTrue(ok, msg)
            self.assertIsNotNone(c)

        ok, _msg, _ = bank_service.open_term_deposit("alice", 100_000, 30, now=self.t0 + timedelta(seconds=20))
        self.assertFalse(ok)

        # Treasury liquidity guardrail: locked principals MUST NOT self-fund new interest!
        # Alice locked 10 * 100_000 = 1_000_000 with interest 10 * 328 = 3_280.
        # Set treasury so unencumbered cash is just below 3_280 + new_interest (328).
        self._register_and_seed("carol", 2_000_000)
        # Expected interest for 100_000 @ 4% 30d = 328; total existing = 3_280 -> need >= 3_608 free.
        # Setting treasury = 1_000_000 (locked) + 3_607 (free) must FAIL.
        self._set_treasury_balance(1_000_000 + 3_607)
        total_before = self._total_rp()
        ok, _msg, c = bank_service.open_term_deposit("carol", 100_000, 30, now=self.t0)
        self.assertFalse(ok)
        self.assertIsNone(c)
        self.assertEqual(self._total_rp(), total_before)

        # Setting treasury = 1_000_000 (locked) + 3_608 (exact free budget) must SUCCEED.
        self._set_treasury_balance(1_000_000 + 3_608)
        ok, msg, c = bank_service.open_term_deposit("carol", 100_000, 30, now=self.t0)
        self.assertTrue(ok, msg)
        self.assertIsNotNone(c)

        # Disabled config rejects new openings
        cur_cfg = bank_service.get_term_deposit_config()
        ok, msg, _ = bank_service.update_term_deposit_config(self.admin_token, dict(cur_cfg, enabled=False))
        self.assertTrue(ok, msg)
        ok, _msg, _ = bank_service.open_term_deposit("carol", 100_000, 30, now=self.t0)
        self.assertFalse(ok)

    def test_c_rate_and_penalty_lock_on_config_change(self):
        self._register_and_seed("alice", 2_000_000)
        self._set_treasury_balance(500_000)

        ok, msg, c1 = bank_service.open_term_deposit("alice", 1_000_000, 90, now=self.t0)
        self.assertTrue(ok, msg)
        # floor(1_000_000 * 6.0 / 100 * 90 / 365) = floor(5_400_000 / 365) = 14_794
        self.assertEqual(c1["annual_rate_pct"], 6.0)
        self.assertEqual(c1["expected_interest_rp"], 14_794)
        self.assertEqual(c1["early_break_penalty_pct"], 0.0)

        # Admin changes rate & penalty dramatically
        ok, msg, _ = bank_service.update_term_deposit_config(
            self.admin_token,
            {
                "enabled": True,
                "tenors": {30: 1.0, 90: 12.0, 180: 15.0},
                "min_principal_rp": 100_000,
                "max_active_per_account": 10,
                "early_break_penalty_pct": 10.0,
                "treasury_liquidity_buffer_ratio": 1.0,
            },
        )
        self.assertTrue(ok, msg)

        # Existing contract stays locked at original rate/interest/penalty
        items = bank_service.list_term_deposits("alice", now=self.t0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["annual_rate_pct"], 6.0)
        self.assertEqual(items[0]["expected_interest_rp"], 14_794)
        self.assertEqual(items[0]["early_break_penalty_pct"], 0.0)

        # New contract locks the new rate & penalty
        ok, msg, c2 = bank_service.open_term_deposit("alice", 1_000_000, 90, now=self.t0)
        self.assertTrue(ok, msg)
        # floor(1_000_000 * 12.0 / 100 * 90 / 365) = floor(10_800_000 / 365) = 29_589
        self.assertEqual(c2["annual_rate_pct"], 12.0)
        self.assertEqual(c2["expected_interest_rp"], 29_589)
        self.assertEqual(c2["early_break_penalty_pct"], 10.0)

    def test_d_maturity_settlement_double_entry_and_idempotency(self):
        self._register_and_seed("alice", 1_000_000)
        self._set_treasury_balance(100_000)
        total_before = self._total_rp()

        ok, msg, c = bank_service.open_term_deposit("alice", 500_000, 30, now=self.t0)
        self.assertTrue(ok, msg)
        did = c["deposit_id"]
        # floor(500_000 * 4.0 / 100 * 30 / 365) = floor(600_000 / 365) = 1_643
        self.assertEqual(c["expected_interest_rp"], 1_643)
        self.assertEqual(self._total_rp(), total_before)  # Δ = 0 on open

        ledger_after_open = self._read_ledger()
        self.assertEqual(ledger_after_open["accounts"]["alice"]["balance_rp"], 500_000)
        self.assertEqual(ledger_after_open["treasury"]["balance_rp"], 600_000)

        # Reject settlement 1 second before maturity
        before_mat = self.t0 + timedelta(days=30) - timedelta(seconds=1)
        ok, _msg, _ = bank_service.mature_or_settle_term_deposit("alice", did, now=before_mat)
        self.assertFalse(ok)
        self.assertEqual(self._read_ledger()["accounts"]["alice"]["balance_rp"], 500_000)

        # Effective status view shows matured at exact maturity_at (read-only)
        at_mat = self.t0 + timedelta(days=30)
        raw_before_view = self.ledger_path.read_text(encoding="utf-8")
        listed = bank_service.list_term_deposits("alice", now=at_mat)
        self.assertEqual(listed[0]["status"], "active")
        self.assertEqual(listed[0]["effective_status"], "matured")
        summary_mat = bank_service.get_term_deposit_summary("alice", now=at_mat)
        self.assertEqual(summary_mat["matured_ready_count"], 1)
        self.assertEqual(summary_mat["active_count"], 0)
        self.assertEqual(self.ledger_path.read_text(encoding="utf-8"), raw_before_view)

        # Early break at/after maturity is rejected
        ok, _msg, _ = bank_service.break_term_deposit_early("alice", did, now=at_mat)
        self.assertFalse(ok)

        # Fail-closed when treasury temporarily lacks cash for payout
        self._set_treasury_balance(501_642)
        ok, _msg, _ = bank_service.mature_or_settle_term_deposit("alice", did, now=at_mat)
        self.assertFalse(ok)
        self._set_treasury_balance(600_000)

        # Settle at maturity
        ok, msg, settled = bank_service.mature_or_settle_term_deposit("alice", did, now=at_mat)
        self.assertTrue(ok, msg)
        self.assertEqual(settled["status"], "settled")
        self.assertEqual(settled["payout_principal_rp"], 500_000)
        self.assertEqual(settled["payout_interest_rp"], 1_643)
        self.assertEqual(settled["penalty_rp"], 0)
        self.assertEqual(settled["settled_at"], at_mat.isoformat(timespec="seconds"))
        self.assertEqual(self._total_rp(), total_before)  # Δ = 0 on settle

        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 1_001_643)
        self.assertEqual(ledger["treasury"]["balance_rp"], 98_357)
        mut_types = [m["type"] for m in ledger["accounts"]["alice"]["mutations"]]
        self.assertIn("TERM_DEPOSIT_OPEN", mut_types)
        self.assertIn("TERM_DEPOSIT_MATURE_PRINCIPAL", mut_types)
        self.assertIn("TERM_DEPOSIT_INTEREST", mut_types)

        # Non-revenue treasury movements do NOT inflate organic revenue
        rep = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(rep["earned_today_rp"], 0)
        self.assertEqual(rep["term_deposit_open_total_rp"], 500_000)
        self.assertEqual(rep["term_deposit_mature_principal_total_rp"], -500_000)
        self.assertEqual(rep["term_deposit_interest_total_rp"], -1_643)

        # Idempotency: re-settling or early-breaking settled contract never pays twice
        ok, _msg, c_again = bank_service.mature_or_settle_term_deposit("alice", did, now=at_mat + timedelta(days=1))
        self.assertFalse(ok)
        self.assertEqual(c_again["status"], "settled")
        ok, _msg, _ = bank_service.break_term_deposit_early("alice", did, now=at_mat - timedelta(days=1))
        self.assertFalse(ok)
        self.assertEqual(self._read_ledger()["accounts"]["alice"]["balance_rp"], 1_001_643)
        self.assertEqual(self._total_rp(), total_before)

    def test_e_early_break_default_zero_penalty_and_positive_penalty(self):
        self._register_and_seed("alice", 2_000_000)
        self._set_treasury_balance(500_000)
        total_before = self._total_rp()

        # Default penalty 0%: 100% principal returned, 0 interest, 0 penalty
        ok, msg, c0 = bank_service.open_term_deposit("alice", 1_000_000, 180, now=self.t0)
        self.assertTrue(ok, msg)
        did0 = c0["deposit_id"]

        ok, msg, b0 = bank_service.break_term_deposit_early("alice", did0, now=self.t0 + timedelta(days=10))
        self.assertTrue(ok, msg)
        self.assertEqual(b0["status"], "broken_early")
        self.assertEqual(b0["payout_principal_rp"], 1_000_000)
        self.assertEqual(b0["payout_interest_rp"], 0)
        self.assertEqual(b0["penalty_rp"], 0)
        self.assertEqual(self._read_ledger()["accounts"]["alice"]["balance_rp"], 2_000_000)
        self.assertEqual(self._total_rp(), total_before)

        # Positive penalty (5%): penalty withheld in treasury as organic revenue, Δ = 0
        cfg = bank_service.get_term_deposit_config()
        ok, msg, _ = bank_service.update_term_deposit_config(
            self.admin_token, dict(cfg, early_break_penalty_pct=5.0),
        )
        self.assertTrue(ok, msg)

        ok, msg, c1 = bank_service.open_term_deposit("alice", 333_333, 90, now=self.t0)
        self.assertTrue(ok, msg)
        did1 = c1["deposit_id"]
        # floor(333_333 * 5.0 / 100) = 16_666; payout = 316_667
        ok, msg, b1 = bank_service.break_term_deposit_early("alice", did1, now=self.t0 + timedelta(days=5))
        self.assertTrue(ok, msg)
        self.assertEqual(b1["status"], "broken_early")
        self.assertEqual(b1["penalty_rp"], 16_666)
        self.assertEqual(b1["payout_principal_rp"], 316_667)
        self.assertEqual(b1["payout_interest_rp"], 0)
        self.assertEqual(self._read_ledger()["accounts"]["alice"]["balance_rp"], 2_000_000 - 16_666)
        self.assertEqual(self._read_ledger()["treasury"]["balance_rp"], 500_000 + 16_666)
        self.assertEqual(self._total_rp(), total_before)

        rep = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(rep["earned_today_rp"], 16_666)
        self.assertEqual(rep["term_deposit_penalty_total_rp"], 16_666)
        self.assertEqual(rep["admin_fee_income_total_rp"], 16_666)

        # Double early-break and settling broken contract rejected (idempotent)
        ok, _msg, _ = bank_service.break_term_deposit_early("alice", did1, now=self.t0 + timedelta(days=6))
        self.assertFalse(ok)
        ok, _msg, _ = bank_service.mature_or_settle_term_deposit("alice", did1, now=self.t0 + timedelta(days=120))
        self.assertFalse(ok)
        self.assertEqual(self._read_ledger()["accounts"]["alice"]["balance_rp"], 2_000_000 - 16_666)
        self.assertEqual(self._total_rp(), total_before)

    def test_f_mutation_trimming_resilience(self):
        tok = self._register_and_seed("alice", 1_000_000)
        self._set_treasury_balance(100_000)
        total_before = self._total_rp()

        ok, msg, c = bank_service.open_term_deposit("alice", 500_000, 30, now=self.t0)
        self.assertTrue(ok, msg)
        did = c["deposit_id"]

        # Simulate heavy mutation activity exceeding MAX_MUTATIONS (500)
        for _ in range(520):
            bank_service.deposit_wallet(tok, 1, "Noise")
        ledger = self._read_ledger()
        self.assertLessEqual(len(ledger["accounts"]["alice"]["mutations"]), bank_service.MAX_MUTATIONS)
        # Contract MUST remain completely intact
        self.assertIn(did, ledger["accounts"]["alice"]["term_deposits"])
        # Even clearing mutations completely preserves the contract
        ledger["accounts"]["alice"]["mutations"] = []
        self._write_ledger(ledger)

        items = bank_service.list_term_deposits("alice", now=self.t0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["deposit_id"], did)

        summary = bank_service.get_term_deposit_summary("alice", now=self.t0)
        self.assertEqual(summary["open_count"], 1)
        self.assertEqual(summary["locked_principal_rp"], 500_000)
        self.assertEqual(summary["active_interest_liability_rp"], c["expected_interest_rp"])

        # Can still settle cleanly with Δ = 0
        ok, msg, settled = bank_service.mature_or_settle_term_deposit(
            "alice", did, now=self.t0 + timedelta(days=30),
        )
        self.assertTrue(ok, msg)
        self.assertEqual(settled["status"], "settled")
        self.assertEqual(self._total_rp(), total_before + 520)


if __name__ == "__main__":
    unittest.main()
