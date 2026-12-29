"""Isolated UI, render helper, and AST contract tests for Term Deposit (Sub-tahap 2C-3)."""

import ast
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gradio as gr

import bank_admin_features
import bank_portal
import bank_premium_features
import bank_service
import bank_term_deposit_engine
import config


class TestBankTermDepositUI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-td-ui-")))
        self.users_dir = self.root / "users"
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

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)

        ok, msg, self.cust_token = bank_service.register_bank_customer(
            "td_alice", "UserPass123!", "UserPass123!", display_name="Alice",
        )
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.cust_token, 5_000_000, "Seed modal")
        self.assertTrue(ok, msg)

        ledger = json.loads(self.bank_ledger_path.read_text(encoding="utf-8"))
        ledger["treasury"]["balance_rp"] = 20_000_000
        self.bank_ledger_path.write_text(json.dumps(ledger), encoding="utf-8")

    def test_auth_output_count_intact_and_td_components_excluded(self):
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
        for name in names:
            self.assertFalse(name.startswith("admin_td_"), f"{name} must not be in auth_transition_outputs")
            self.assertFalse(name.startswith("cust_td_"), f"{name} must not be in auth_transition_outputs")
            self.assertNotIn(name, {"admin_td_tab", "customer_td_tab"})

    def test_bank_demo_builds_cleanly(self):
        self.assertIsInstance(bank_portal.bank_demo, gr.Blocks)

    def test_pure_render_helpers_and_html_escaping(self):
        # Audit labels & format_override_log_rows for both target_username and target
        self.assertIn("TERM_DEPOSIT_CONFIG_UPDATE", bank_admin_features._ACTION_LABELS)
        self.assertIn("TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE", bank_admin_features._ACTION_LABELS)
        log_rows = bank_admin_features.format_override_log_rows([
            {
                "time": "2026-12-27T10:00:00",
                "admin": "bank_admin",
                "target_username": "-",
                "action": "TERM_DEPOSIT_CONFIG_UPDATE",
                "old_tier": "-",
                "new_tier": "-",
                "mode": "CONFIG",
                "reason": "Update bunga",
            },
            {
                "time": "2026-12-27T10:05:00",
                "admin": "dev_vault",
                "target": "old_user",
                "action": "TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE",
                "old_tier": "-",
                "new_tier": "-",
                "mode": "ACCOUNT_DELETE",
                "reason": "Tutup otomatis",
            },
        ])
        self.assertEqual(log_rows[0][3], bank_admin_features._ACTION_LABELS["TERM_DEPOSIT_CONFIG_UPDATE"])
        self.assertEqual(log_rows[1][2], "old_user")
        self.assertEqual(log_rows[1][3], bank_admin_features._ACTION_LABELS["TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE"])

        # Admin overview: empty/None, disabled, populated
        empty_ov = bank_admin_features.render_admin_term_deposit_overview_html(None, None)
        self.assertIn("Layanan Aktif", empty_ov)
        self.assertIn("Rp\u00a0100.000", empty_ov)

        dis_cfg = dict(bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG, enabled=False)
        dis_ov = bank_admin_features.render_admin_term_deposit_overview_html(
            {
                "global_locked_principal_rp": 1_500_000,
                "global_active_interest_liability_rp": 25_000,
                "treasury_balance_rp": 10_000_000,
                "treasury_interest_budget_rp": 8_500_000,
                "treasury_remaining_interest_capacity_rp": 8_475_000,
                "active_count": 1,
                "matured_ready_count": 1,
                "settled_count": 2,
                "broken_early_count": 1,
            },
            dis_cfg,
        )
        self.assertIn("Layanan Nonaktif", dis_ov)
        self.assertIn("1.500.000", dis_ov)
        self.assertIn("8.475.000", dis_ov)

        # Customer rules & preview
        rules_html = bank_admin_features.render_customer_term_deposit_rules_html(
            bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG,
            {"locked_principal_rp": 500_000, "active_interest_liability_rp": 7_397, "open_count": 1, "matured_ready_count": 0},
        )
        self.assertIn("Rp\u00a0100.000", rules_html)
        self.assertIn("10 kontrak", rules_html)
        self.assertIn("bunga hangus 0%", rules_html)

        prev_ok = bank_admin_features.render_customer_term_deposit_preview_html(
            1_000_000, 90, bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG,
        )
        self.assertIn("Pratinjau Estimasi Hasil Deposito", prev_ok)
        self.assertIn("14.794", prev_ok)  # floor(1_000_000 * 6 * 90 / 36500)

        prev_low = bank_admin_features.render_customer_term_deposit_preview_html(
            50_000, 90, bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG,
        )
        self.assertIn("di bawah batas minimal", prev_low)

        prev_bad = bank_admin_features.render_customer_term_deposit_preview_html(
            "abc", 90, bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG,
        )
        self.assertIn("Masukkan nominal pokok bulat minimal", prev_bad)

        pen_cfg = dict(bank_term_deposit_engine.DEFAULT_TERM_DEPOSIT_CONFIG, early_break_penalty_pct=2.5)
        prev_pen = bank_admin_features.render_customer_term_deposit_preview_html(1_000_000, 30, pen_cfg)
        self.assertIn("penalti 2.5%", prev_pen)

        prev_dis = bank_admin_features.render_customer_term_deposit_preview_html(1_000_000, 30, dis_cfg)
        self.assertIn("dinonaktifkan", prev_dis)

        # Contracts HTML & rows across empty, active, matured, settled, broken_early + XSS escaping
        empty_html = bank_admin_features.render_term_deposit_contracts_html([], include_username=True)
        self.assertIn("Belum ada kontrak deposito", empty_html)

        xss_id = 'TD-<script>alert("x")</script>'
        xss_user = '<img src=x onerror=alert(1)>'
        contracts = [
            {
                "deposit_id": xss_id,
                "username": xss_user,
                "principal_rp": 1_000_000,
                "tenor_days": 30,
                "annual_rate_pct": 4.0,
                "expected_interest_rp": 3_287,
                "maturity_at": "2027-01-26T09:00:00",
                "status": "active",
                "effective_status": "active",
            },
            {
                "deposit_id": "TD-MAT",
                "username": "bob",
                "principal_rp": 500_000,
                "tenor_days": 30,
                "annual_rate_pct": 4.0,
                "expected_interest_rp": 1_643,
                "maturity_at": "2026-12-26T09:00:00",
                "status": "active",
                "effective_status": "matured",
            },
            {
                "deposit_id": "TD-SET",
                "username": "carol",
                "principal_rp": 500_000,
                "tenor_days": 30,
                "annual_rate_pct": 4.0,
                "expected_interest_rp": 1_643,
                "maturity_at": "2026-12-20T09:00:00",
                "status": "settled",
                "effective_status": "settled",
                "payout_principal_rp": 500_000,
                "payout_interest_rp": 1_643,
            },
            {
                "deposit_id": "TD-BRK",
                "username": "dave",
                "principal_rp": 500_000,
                "tenor_days": 90,
                "annual_rate_pct": 6.0,
                "expected_interest_rp": 7_397,
                "maturity_at": "2027-03-01T09:00:00",
                "status": "broken_early",
                "effective_status": "broken_early",
                "payout_principal_rp": 490_000,
                "penalty_rp": 10_000,
            },
        ]
        rows = bank_admin_features.format_term_deposit_rows(contracts, include_username=True)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0][7], "Aktif")
        self.assertEqual(rows[1][7], "Jatuh Tempo (Siap Cair)")
        self.assertEqual(rows[2][7], "Cair (Jatuh Tempo)")
        self.assertEqual(rows[2][8], "Rp 501.643")
        self.assertEqual(rows[3][7], "Cair Dini")
        self.assertIn("Penalti Rp 10.000", rows[3][8])

        contracts_html = bank_admin_features.render_term_deposit_contracts_html(contracts, include_username=True)
        self.assertNotIn("<script>", contracts_html)
        self.assertNotIn("<img ", contracts_html)
        self.assertIn("&lt;script&gt;", contracts_html)
        self.assertIn("&lt;img ", contracts_html)

    def test_premium_analytics_displays_term_deposit_categories(self):
        account = {
            "balance_rp": 1_045_000,
            "mutations": [
                {"time": "2026-12-10T10:00:00", "type": "TERM_DEPOSIT_PENALTY", "amount_rp": -10_000, "balance_after_rp": 1_045_000},
                {"time": "2026-12-09T10:00:00", "type": "TERM_DEPOSIT_BREAK_EARLY", "amount_rp": 190_000, "balance_after_rp": 1_055_000},
                {"time": "2026-12-08T10:00:00", "type": "TERM_DEPOSIT_INTEREST", "amount_rp": 15_000, "balance_after_rp": 865_000},
                {"time": "2026-12-07T10:00:00", "type": "TERM_DEPOSIT_MATURE_PRINCIPAL", "amount_rp": 300_000, "balance_after_rp": 850_000},
                {"time": "2026-12-06T10:00:00", "type": "TERM_DEPOSIT_OPEN", "amount_rp": -500_000, "balance_after_rp": 550_000},
            ],
        }
        report = bank_premium_features.compute_financial_analytics(
            account, payments=[], username="td_alice", month_key="2026-12",
        )
        rendered_html = bank_portal._render_analytics_html(report)
        self.assertIn("Penempatan Deposito Berjangka", rendered_html)
        self.assertIn("Penalti Pencairan Dini Deposito", rendered_html)
        self.assertIn("Pengembalian Pokok Deposito", rendered_html)
        self.assertIn("Bunga Deposito Berjangka", rendered_html)

        rows = bank_portal._format_analytics_table_rows(report)
        by_label = {r[1]: r[2] for r in rows}
        self.assertEqual(by_label["Pengembalian Pokok Deposito"], bank_portal.format_rupiah(490_000))
        self.assertEqual(by_label["Bunga Deposito Berjangka"], bank_portal.format_rupiah(15_000))
        self.assertEqual(by_label["Penempatan Deposito Berjangka"], bank_portal.format_rupiah(500_000))
        self.assertEqual(by_label["Penalti Pencairan Dini Deposito"], bank_portal.format_rupiah(10_000))

    def test_ui_handlers_end_to_end_and_fail_closed(self):
        # Empty/invalid session fail-closed
        res_bad_adm = bank_portal.handle_admin_td_save("", True, 4, 6, 8, 100_000, 10, 0, 1.0, "test", "all")
        self.assertIn("Sesi", res_bad_adm[0])
        res_bad_cust = bank_portal.handle_customer_td_open("", 100_000, 30)
        self.assertIn("Sesi", res_bad_cust[0])

        # Wrong role fail-closed
        res_cust_to_adm = bank_portal.handle_admin_td_save(
            self.cust_token, True, 4, 6, 8, 100_000, 10, 0, 1.0, "bypass", "all",
        )
        self.assertIn("Akses ditolak", res_cust_to_adm[0])
        res_adm_to_cust = bank_portal.handle_customer_td_open(self.admin_token, 100_000, 30)
        self.assertIn("Akses ditolak", res_adm_to_cust[0])

        # Admin invalid config rejected fail-closed (fractional min_principal_rp)
        res_inv = bank_portal.handle_admin_td_save(
            self.admin_token, True, 4.0, 6.0, 8.0, 100_000.5, 10.0, 0.0, 1.0, "bad float", "all",
        )
        self.assertIn("Gagal", res_inv[0])

        # Admin valid config succeeds (integer-valued float from gr.Number coerced cleanly)
        res_ok = bank_portal.handle_admin_td_save(
            self.admin_token, True, 4.5, 6.5, 8.5, 200_000.0, 5.0, 1.0, 0.8, "Q1 rate", "all",
        )
        self.assertIn("Berhasil", res_ok[0])
        self.assertIn("4.5% p.a.", res_ok[1])
        self.assertEqual(res_ok[5], "")  # reason cleared

        # Customer opens term deposit via UI handler
        open_res = bank_portal.handle_customer_td_open(self.cust_token, 500_000.0, 30.0)
        self.assertIn("Berhasil", open_res[0])
        contracts = bank_service.list_term_deposits("td_alice", now=datetime.now())
        self.assertEqual(len(contracts), 1)
        did = contracts[0]["deposit_id"]

        # Settle before maturity rejected fail-closed
        settle_res = bank_portal.handle_customer_td_settle(self.cust_token, did, 500_000.0, 30.0)
        self.assertIn("Gagal", settle_res[0])
        self.assertIn("jatuh tempo", settle_res[0])

        # Early break without confirmation rejected fail-closed
        brk_no_cb = bank_portal.handle_customer_td_break_early(self.cust_token, did, False, 500_000.0, 30.0)
        self.assertIn("Gagal", brk_no_cb[0])
        self.assertIn("Centang konfirmasi", brk_no_cb[0])

        # Early break with confirmation succeeds
        brk_ok = bank_portal.handle_customer_td_break_early(self.cust_token, did, True, 500_000.0, 30.0)
        self.assertIn("Berhasil", brk_ok[0])
        self.assertFalse(brk_ok[8])  # confirm checkbox reset
        contracts_after = bank_service.list_term_deposits("td_alice", now=datetime.now())
        self.assertEqual(contracts_after[0]["status"], "broken_early")
        self.assertEqual(contracts_after[0]["penalty_rp"], 5_000)


if __name__ == "__main__":
    unittest.main()
