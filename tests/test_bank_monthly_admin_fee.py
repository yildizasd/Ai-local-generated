"""Isolated tests for Monthly Admin Fee (Pilihan 2B) in /bank."""

import ast
from contextlib import ExitStack
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_admin_features
import bank_portal
import bank_premium_features
import bank_service
import bank_tier_engine


class TestBankMonthlyAdminFee(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-mfee-")))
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

    def _total_rp(self) -> int:
        ledger = self._read_ledger()
        return sum(int(acc.get("balance_rp", 0)) for acc in ledger["accounts"].values()) + int(
            ledger["treasury"].get("balance_rp", 0)
        )

    def test_a_defaults_legacy_fallback_and_fail_closed_validation(self):
        cfg = bank_service.get_tier_config()
        self.assertEqual(cfg["monthly_admin_fee_rp"], {"regular": 5_000, "premium": 0, "priority": 0})
        self.assertEqual(cfg["max_arrears_months"], 3)

        # Legacy ledger without new fields loads cleanly with safe defaults
        legacy = self._read_ledger()
        legacy["tier_config"].pop("monthly_admin_fee_rp", None)
        legacy["tier_config"].pop("max_arrears_months", None)
        self._write_ledger(legacy)
        reloaded = bank_service.get_tier_config()
        self.assertEqual(reloaded["monthly_admin_fee_rp"], {"regular": 5_000, "premium": 0, "priority": 0})
        self.assertEqual(reloaded["max_arrears_months"], 3)

        # validate_tier_config keeps backward compatibility when optional keys omitted
        legacy_cfg = dict(bank_tier_engine.DEFAULT_TIER_CONFIG)
        legacy_cfg.pop("monthly_admin_fee_rp", None)
        legacy_cfg.pop("max_arrears_months", None)
        ok, err, clean = bank_tier_engine.validate_tier_config(legacy_cfg)
        self.assertTrue(ok, err)
        self.assertEqual(clean["monthly_admin_fee_rp"]["regular"], 5_000)
        self.assertEqual(clean["max_arrears_months"], 3)

        # Fail-closed rejection for negative, float, bool, overflow, or out-of-range values
        for bad_reg in (-1, -5000, 100.5, True, bank_tier_engine.MAX_MONTHLY_ADMIN_FEE_RP + 1, "abc", ""):
            ok, _err, _ = bank_service.update_monthly_admin_fee_config(
                self.admin_token, bad_reg, 0, 0, 3,
            )
            self.assertFalse(ok, f"Expected rejection for regular_fee={bad_reg!r}")

        for bad_max in (-1, 1_201, 9_999, 3.5, False, "xyz"):
            ok, _err, _ = bank_service.update_monthly_admin_fee_config(
                self.admin_token, 5_000, 0, 0, bad_max, confirm_checked=True,
                confirm_phrase=bank_tier_engine.ARREARS_CONFIRM_PHRASE,
            )
            self.assertFalse(ok, f"Expected rejection for max_arrears={bad_max!r}")

        # Verify validate_tier_config also fails closed on invalid new keys
        ok, _err, _ = bank_tier_engine.validate_tier_config(dict(legacy_cfg, max_arrears_months=1201))
        self.assertFalse(ok)
        ok, _err, _ = bank_tier_engine.validate_tier_config(
            dict(legacy_cfg, monthly_admin_fee_rp={"regular": -10, "premium": 0, "priority": 0})
        )
        self.assertFalse(ok)

    def test_b_tiered_confirmation_and_extreme_phrase_backend_enforcement(self):
        # 0-3 normal: succeeds without confirmation
        ok, msg, saved = bank_service.update_monthly_admin_fee_config(self.admin_token, 6_000, 1_000, 0, 3)
        self.assertTrue(ok, msg)
        self.assertEqual(saved["max_arrears_months"], 3)

        # 4-12 warn: requires confirm_checked=True
        ok, _msg, _ = bank_service.update_monthly_admin_fee_config(self.admin_token, 6_000, 1_000, 0, 6, confirm_checked=False)
        self.assertFalse(ok)
        ok, msg, saved = bank_service.update_monthly_admin_fee_config(self.admin_token, 6_000, 1_000, 0, 6, confirm_checked=True)
        self.assertTrue(ok, msg)
        self.assertEqual(saved["max_arrears_months"], 6)

        # 13-60 danger: requires confirm_checked=True
        ok, _msg, _ = bank_service.update_monthly_admin_fee_config(self.admin_token, 6_000, 1_000, 0, 24, confirm_checked=False)
        self.assertFalse(ok)
        ok, msg, saved = bank_service.update_monthly_admin_fee_config(self.admin_token, 6_000, 1_000, 0, 24, confirm_checked=True)
        self.assertTrue(ok, msg)
        self.assertEqual(saved["max_arrears_months"], 24)

        # 61-1200 critical: rejected unless exact phrase matches
        for bad_phrase in ("", "setujui batas ekstrem", "SETUJUI BATAS", "OK"):
            ok, _msg, _ = bank_service.update_monthly_admin_fee_config(
                self.admin_token, 6_000, 1_000, 0, 120, confirm_checked=True, confirm_phrase=bad_phrase,
            )
            self.assertFalse(ok, f"Expected rejection for phrase={bad_phrase!r}")

        ok, msg, saved = bank_service.update_monthly_admin_fee_config(
            self.admin_token, 6_000, 1_000, 0, 120,
            confirm_phrase=bank_tier_engine.ARREARS_CONFIRM_PHRASE,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(saved["max_arrears_months"], 120)

        # Re-saving >60 without phrase is also rejected
        ok, _msg, _ = bank_service.update_monthly_admin_fee_config(
            self.admin_token, 7_000, 1_000, 0, 120, confirm_checked=True, confirm_phrase="",
        )
        self.assertFalse(ok)

        # Changing max_arrears_months via update_tier_config also enforces exact phrase
        bad_tc = dict(saved, max_arrears_months=200)
        ok, _msg, _ = bank_service.update_tier_config(self.admin_token, bad_tc, confirm_checked=True, confirm_phrase="SALAH")
        self.assertFalse(ok)
        ok, msg, saved2 = bank_service.update_tier_config(
            self.admin_token, bad_tc, confirm_phrase=bank_tier_engine.ARREARS_CONFIRM_PHRASE,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(saved2["max_arrears_months"], 200)

        # Audit log records MONTHLY_ADMIN_FEE_CONFIG
        audit_actions = [e.get("action") for e in bank_service.list_admin_audit_log(self.admin_token)]
        self.assertIn("MONTHLY_ADMIN_FEE_CONFIG", audit_actions)

    def test_c_double_entry_organic_revenue_tier_before_charge_and_re_eval_after(self):
        self._register_and_seed("reg_alice", 50_000)
        self._register_and_seed("prem_drop", 20_000_000)
        self._register_and_seed("grace_bob", 20_000_000)
        self._register_and_seed("ovr_carol", 50_000)

        # Put grace_bob into active downgrade grace period (still effectively Premium)
        ledger = self._read_ledger()
        ledger["accounts"]["grace_bob"]["balance_rp"] = 500_000
        ledger["accounts"]["grace_bob"]["daily_balance_snapshots"] = {}
        ledger["accounts"]["grace_bob"]["tier_state"]["downgrade_pending_tier"] = "regular"
        ledger["accounts"]["grace_bob"]["tier_state"]["downgrade_grace_started_at"] = date.today().isoformat()
        ledger["accounts"]["grace_bob"]["tier_state"]["downgrade_grace_expires_at"] = (
            date.today() + timedelta(days=20)
        ).isoformat()
        self._write_ledger(ledger)

        # Override ovr_carol to Premium (locked)
        ok, msg = bank_service.override_customer_tier(
            self.admin_token, "ovr_carol", "premium", lock=True, reason="Test override", lock_days=30,
        )
        self.assertTrue(ok, msg)

        # Set fees: Regular=5000, Premium=2000, Priority=0
        ok, msg, _ = bank_service.update_monthly_admin_fee_config(self.admin_token, 5_000, 2_000, 0, 3)
        self.assertTrue(ok, msg)

        total_before = self._total_rp()
        ok, msg, res = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-12")
        self.assertTrue(ok, msg)
        self.assertEqual(self._total_rp(), total_before)  # Double-entry Δ = 0

        ledger = self._read_ledger()
        expected_treasury = 5_000 + 2_000 + 2_000 + 2_000  # reg_alice + prem_drop + grace_bob + ovr_carol
        self.assertEqual(ledger["treasury"]["balance_rp"], expected_treasury)
        self.assertEqual(ledger["treasury"]["totals_by_type"]["MONTHLY_ADMIN_FEE"], expected_treasury)
        self.assertNotIn("MONTHLY_ADMIN_FEE", bank_service._TREASURY_NON_REVENUE_TYPES)

        # Organic revenue increases earned_today_rp
        treas_rep = bank_service.get_bank_treasury_report(self.admin_token)
        self.assertEqual(treas_rep["earned_today_rp"], expected_treasury)
        self.assertEqual(treas_rep["monthly_admin_fee_total_rp"], expected_treasury)
        self.assertEqual(treas_rep["admin_fee_income_total_rp"], expected_treasury)

        # tier_at_charge recorded BEFORE deduction
        self.assertEqual(ledger["accounts"]["reg_alice"]["monthly_fee_history"]["2026-12"]["tier_at_charge"], "regular")
        self.assertEqual(ledger["accounts"]["prem_drop"]["monthly_fee_history"]["2026-12"]["tier_at_charge"], "premium")
        self.assertEqual(ledger["accounts"]["grace_bob"]["monthly_fee_history"]["2026-12"]["tier_at_charge"], "premium")
        self.assertEqual(ledger["accounts"]["ovr_carol"]["monthly_fee_history"]["2026-12"]["tier_at_charge"], "premium")
        self.assertEqual(ledger["accounts"]["prem_drop"]["monthly_fee_history"]["2026-12"]["amount_rp"], 2_000)

        # prem_drop dropped below 20M -> re-evaluation AFTER charge starts downgrade grace
        self.assertEqual(ledger["accounts"]["prem_drop"]["balance_rp"], 19_998_000)
        self.assertEqual(ledger["accounts"]["prem_drop"]["tier_state"]["downgrade_pending_tier"], "regular")
        self.assertIsNotNone(ledger["accounts"]["prem_drop"]["tier_state"]["downgrade_grace_expires_at"])

        # Audit log records MONTHLY_ADMIN_FEE_RUN
        audit_actions = [e.get("action") for e in bank_service.list_admin_audit_log(self.admin_token)]
        self.assertIn("MONTHLY_ADMIN_FEE_RUN", audit_actions)

        # History persists independently even when mutations list is emptied/trimmed
        ledger["accounts"]["reg_alice"]["mutations"] = []
        self._write_ledger(ledger)
        ok, _msg, res2 = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-12")
        self.assertTrue(ok)
        self.assertEqual(res2["counts"]["charged"], 0)
        self.assertEqual(res2["counts"]["already_processed"], 4)
        self.assertEqual(self._read_ledger()["accounts"]["reg_alice"]["balance_rp"], 45_000)

    def test_d_fail_closed_arrears_and_cap_including_zero_cap(self):
        self._register_and_seed("poor_user", 1_000)
        ok, msg, _ = bank_service.update_monthly_admin_fee_config(self.admin_token, 5_000, 0, 0, 2)
        self.assertTrue(ok, msg)

        for period, exp_status, exp_months, exp_rp in (
            ("2026-01", "arrears", 1, 5_000),
            ("2026-02", "arrears", 2, 10_000),
            ("2026-03", "arrears_capped", 2, 10_000),
        ):
            ok, msg, _ = bank_service.execute_monthly_admin_fee(self.admin_token, period)
            self.assertTrue(ok, msg)
            ledger = self._read_ledger()
            acc = ledger["accounts"]["poor_user"]
            # Balance untouched, never negative, no partial debit
            self.assertEqual(acc["balance_rp"], 1_000)
            # Treasury never counts unpaid arrears
            self.assertEqual(ledger["treasury"]["balance_rp"], 0)
            self.assertEqual(acc["monthly_fee_history"][period]["status"], exp_status)
            self.assertEqual(acc["active_arrears_months"], exp_months)
            self.assertEqual(acc["total_arrears_rp"], exp_rp)

        # max_arrears_months = 0 -> immediate arrears_capped
        self._register_and_seed("zero_cap_user", 0)
        ok, msg, _ = bank_service.update_monthly_admin_fee_config(self.admin_token, 5_000, 0, 0, 0)
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-04")
        self.assertTrue(ok, msg)
        zc_acc = self._read_ledger()["accounts"]["zero_cap_user"]
        self.assertEqual(zc_acc["monthly_fee_history"]["2026-04"]["status"], "arrears_capped")
        self.assertEqual(zc_acc["total_arrears_rp"], 0)
        self.assertEqual(zc_acc["active_arrears_months"], 0)

    def test_e_idempotency_for_charged_and_arrears_and_preview_is_read_only(self):
        self._register_and_seed("rich_u", 20_000)
        self._register_and_seed("low_u", 1_000)

        before_raw = self.ledger_path.read_text(encoding="utf-8")
        ok, msg, prev = bank_service.preview_monthly_admin_fee(self.admin_token, "2026-10")
        self.assertTrue(ok, msg)
        self.assertEqual(prev["counts"]["charged"], 1)
        self.assertEqual(prev["counts"]["arrears"], 1)
        self.assertEqual(self.ledger_path.read_text(encoding="utf-8"), before_raw)

        ok, msg, r1 = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-10")
        self.assertTrue(ok, msg)
        self.assertEqual(r1["counts"]["charged"], 1)
        self.assertEqual(r1["counts"]["arrears"], 1)

        # Re-preview sees already_processed
        ok, _msg, prev2 = bank_service.preview_monthly_admin_fee(self.admin_token, "2026-10")
        self.assertTrue(ok)
        self.assertEqual(prev2["counts"]["already_processed"], 2)

        # Re-execute is strictly idempotent
        ok, _msg, r2 = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-10")
        self.assertTrue(ok)
        self.assertEqual(r2["counts"]["charged"], 0)
        self.assertEqual(r2["counts"]["arrears"], 0)
        self.assertEqual(r2["counts"]["already_processed"], 2)

        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["rich_u"]["balance_rp"], 15_000)
        self.assertEqual(ledger["accounts"]["low_u"]["total_arrears_rp"], 5_000)
        self.assertEqual(ledger["accounts"]["low_u"]["active_arrears_months"], 1)
        self.assertEqual(ledger["treasury"]["balance_rp"], 5_000)

    def test_f_blocked_admin_free_tier_and_access_control(self):
        self._register_and_seed("blk_user", 50_000)
        free_tok = self._register_and_seed("prem_free", 25_000_000)
        ok, msg = bank_service.set_bank_account_block(self.admin_token, "blk_user", True, "Compliance")
        self.assertTrue(ok, msg)

        # Non-admin denied fail-closed
        with self.assertRaises(Exception):
            bank_service.execute_monthly_admin_fee(free_tok, "2026-11")
        with self.assertRaises(Exception):
            bank_service.preview_monthly_admin_fee(free_tok, "2026-11")
        with self.assertRaises(Exception):
            bank_service.update_monthly_admin_fee_config(free_tok, 1_000, 0, 0, 3)

        # Invalid period denied fail-closed
        for bad_p in ("2026-13", "2026-00", "26-11", "2026/11", ""):
            ok, _msg, _ = bank_service.preview_monthly_admin_fee(self.admin_token, bad_p)
            self.assertFalse(ok)
            ok, _msg, _ = bank_service.execute_monthly_admin_fee(self.admin_token, bad_p)
            self.assertFalse(ok)

        ok, msg, res = bank_service.execute_monthly_admin_fee(self.admin_token, "2026-11")
        self.assertTrue(ok, msg)
        self.assertEqual(res["counts"]["skipped_blocked"], 1)
        self.assertEqual(res["counts"]["free"], 1)
        self.assertEqual(res["counts"]["excluded_admin"], 1)

        ledger = self._read_ledger()
        admin_acc = ledger["accounts"].get("bank_admin", {})
        self.assertEqual(admin_acc.get("monthly_fee_history", {}), {})
        self.assertEqual(admin_acc.get("mutations", []), [])
        self.assertEqual(admin_acc.get("total_arrears_rp", 0), 0)
        self.assertEqual(admin_acc.get("active_arrears_months", 0), 0)
        self.assertEqual(admin_acc.get("balance_rp", 0), 0)
        self.assertFalse(any(it.get("username") == "bank_admin" for it in res["items"]))
        self.assertEqual(ledger["accounts"]["blk_user"]["balance_rp"], 50_000)
        self.assertEqual(ledger["accounts"]["blk_user"]["monthly_fee_history"]["2026-11"]["status"], "skipped_blocked")

        # fee_rp == 0 writes free history with NO Rp 0 mutation
        prem_acc = ledger["accounts"]["prem_free"]
        self.assertEqual(prem_acc["monthly_fee_history"]["2026-11"]["status"], "free")
        self.assertFalse(any(m.get("type") == "MONTHLY_ADMIN_FEE" for m in prem_acc["mutations"]))
        self.assertFalse(any(int(m.get("amount_rp", 0)) == 0 for m in prem_acc["mutations"]))

    def test_g_premium_analytics_separates_monthly_admin_fee_without_double_counting(self):
        account = {
            "balance_rp": 900_000,
            "mutations": [
                {"time": "2026-12-01T10:00:00", "type": "DEPOSIT", "amount_rp": 500_000, "description": "Top up simulasi"},
                {"time": "2026-12-02T10:00:00", "type": "WORK_REWARD", "amount_rp": 200_000, "description": "Bonus"},
                {"time": "2026-12-03T10:00:00", "type": "BIAYA_TRANSFER", "amount_rp": -2_500, "description": "Biaya transfer"},
                {"time": "2026-12-04T10:00:00", "type": "MONTHLY_ADMIN_FEE", "amount_rp": -5_000, "description": "Biaya Admin Bulanan 2026-12"},
                {"time": "2026-12-05T10:00:00", "type": "PAJAK_TRANSFER", "amount_rp": -1_000, "description": "Pajak"},
            ],
        }
        report = bank_premium_features.compute_financial_analytics(account, payments=[], username="alice", month_key="2026-12")
        self.assertEqual(report["deposit_simulation_rp"], 500_000)
        self.assertEqual(report["work_income_rp"], 200_000)
        self.assertEqual(report["transfer_admin_fee_rp"], 2_500)
        self.assertEqual(report["monthly_admin_fee_rp"], 5_000)
        self.assertEqual(report["bank_service_fees_rp"], 5_000)
        self.assertEqual(report["other_outflow_rp"], 0)
        self.assertEqual(report["total_outflow_rp"], 8_500)
        self.assertEqual(report["total_inflow_rp"], 700_000)

        out_cats = {c["key"]: c for c in report["outflow_categories"]}
        self.assertIn("bank_service_fees", out_cats)
        self.assertEqual(out_cats["bank_service_fees"]["label"], "Biaya Admin & Layanan Bank")
        self.assertEqual(out_cats["bank_service_fees"]["amount_rp"], 5_000)
        self.assertEqual(sum(c["amount_rp"] for c in report["outflow_categories"]), report["total_outflow_rp"])
        self.assertEqual(sum(c["amount_rp"] for c in report["inflow_categories"]), report["total_inflow_rp"])

        rendered_html = bank_portal._render_analytics_html(report)
        self.assertIn("Biaya Admin &amp; Layanan Bank", rendered_html)
        rows = bank_portal._format_analytics_table_rows(report)
        svc_row = next(r for r in rows if r[1] == "Biaya Admin & Layanan Bank")
        self.assertEqual(svc_row[2], bank_portal.format_rupiah(5_000))
        self.assertIn("MONTHLY_ADMIN_FEE", svc_row[3])

        # Monthly statement also tracks monthly_admin_fee_rp cleanly
        stmt = bank_premium_features.compute_monthly_statement(
            account, payments=[], user_info={"username": "alice"}, tier_info={"tier_label": "Premium"}, month_key="2026-12",
        )
        self.assertEqual(stmt["transfer_admin_fee_rp"], 2_500)
        self.assertEqual(stmt["monthly_admin_fee_rp"], 5_000)
        self.assertEqual(stmt["total_admin_fee_rp"], 7_500)

    def test_h_auth_output_count_and_ui_renderers(self):
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)
        source = Path(bank_portal.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        list_vars = {}
        auth_expr = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        if target.id == "auth_transition_outputs":
                            auth_expr = node.value
                        elif isinstance(node.value, ast.List):
                            list_vars[target.id] = [e.id for e in node.value.elts if isinstance(e, ast.Name)]

        def _flatten(expr):
            if isinstance(expr, ast.List):
                return [e.id for e in expr.elts if isinstance(e, ast.Name)]
            if isinstance(expr, ast.Name):
                return list_vars[expr.id]
            if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
                return _flatten(expr.left) + _flatten(expr.right)
            raise AssertionError(f"Unexpected AST node: {type(expr).__name__}")

        names = _flatten(auth_expr)
        self.assertEqual(len(names), 71)
        self.assertEqual(names.index("bank_deposit_status"), 14)

        # Tiered friction HTML covers all 4 zones
        self.assertIn("IDEAL / NORMAL", bank_admin_features.render_arrears_friction_html(3))
        self.assertIn("KETAT / WASPADA", bank_admin_features.render_arrears_friction_html(12))
        self.assertIn("EKSTREM / BERBAHAYA", bank_admin_features.render_arrears_friction_html(60))
        crit_html = bank_admin_features.render_arrears_friction_html(120)
        self.assertIn("ABSURD / KRITIS", crit_html)
        self.assertIn(bank_tier_engine.ARREARS_CONFIRM_PHRASE, crit_html)
        self.assertIn("Tidak Valid", bank_admin_features.render_arrears_friction_html(1201))

        # Dynamic live simulation table for 3, 12, 120, 1.200 months
        sim_html = bank_admin_features.render_arrears_simulation_table_html(10_000, 12)
        self.assertIn("3 bln", sim_html)
        self.assertIn("12 bln", sim_html)
        self.assertIn("120 bln", sim_html)
        self.assertIn("1.200 bln", sim_html)
        self.assertIn("30.000", sim_html)        # 10k * 3
        self.assertIn("12.000.000", sim_html)    # 10k * 1200
        self.assertIn("1.200.000.000", sim_html) # 10k * 1200 * 100
        self.assertIn("treasury", sim_html)

        # Live impact HTML shows warnings above ideal reference
        imp_html = bank_admin_features.render_monthly_fee_impact_html(
            20_000, 10_000, 5_000,
            stats={"active_tier_counts": {"regular": 2, "premium": 1, "priority": 1}, "active_balances_by_tier": {"regular": [5_000, 30_000], "premium": [25_000_000], "priority": [100_000_000]}},
        )
        self.assertIn("melebihi referensi ideal", imp_html)
        self.assertIn("1 nasabah masuk tunggakan", imp_html)


if __name__ == "__main__":
    unittest.main()
