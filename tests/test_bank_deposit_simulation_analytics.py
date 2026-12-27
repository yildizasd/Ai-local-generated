import ast
from pathlib import Path
import unittest

import bank_portal
import bank_premium_features


class TestBankDepositSimulationAndAnalytics(unittest.TestCase):
    def _sample_account(self):
        return {
            "balance_rp": 850_000,
            "mutations": [
                {"time": "2026-12-01T10:00:00", "type": "DEPOSIT", "amount_rp": 500_000, "note": "Top up simulasi"},
                {"time": "2026-12-02T10:00:00", "type": "WORK_REWARD", "amount_rp": 100_000, "note": "Bonus misi"},
                {"time": "2026-12-03T10:00:00", "type": "SHOP_CASHOUT", "amount_rp": 150_000, "note": "Cashout coin"},
                {"time": "2026-12-04T10:00:00", "type": "SETTLEMENT", "amount_rp": 50_000, "note": "Settlement merchant"},
                {"time": "2026-12-05T10:00:00", "type": "TRANSFER_IN", "amount_rp": 40_000, "note": "Dari teman"},
                {"time": "2026-12-06T10:00:00", "type": "CASHBACK", "amount_rp": 10_000, "note": "Cashback promo"},
                {"time": "2026-12-07T10:00:00", "type": "DEPOSIT", "amount_rp": 200_000, "note": "Uji coba"},
                {"time": "2026-12-08T10:00:00", "type": "TRANSFER_OUT", "amount_rp": -100_000, "note": "Kirim"},
                {"time": "2026-12-08T10:00:00", "type": "PAJAK_TRANSFER", "amount_rp": -5_000, "note": "Pajak"},
                {"time": "2026-12-08T10:00:00", "type": "BIAYA_TRANSFER", "amount_rp": -2_500, "note": "Biaya admin"},
            ],
        }

    def test_analytics_separates_deposit_simulation_from_work_income(self):
        report = bank_premium_features.compute_financial_analytics(
            self._sample_account(),
            payments=[],
            username="alice",
            month_key="2026-12",
        )

        self.assertTrue(report["allowed"])
        self.assertEqual(report["deposit_simulation_rp"], 700_000)
        self.assertEqual(report["work_income_rp"], 250_000)
        self.assertEqual(report["deposit_and_work_rp"], 950_000)
        self.assertEqual(
            report["deposit_and_work_rp"],
            report["deposit_simulation_rp"] + report["work_income_rp"],
        )
        self.assertEqual(report["refund_and_settlement_rp"], 50_000)
        self.assertEqual(report["transfer_in_rp"], 40_000)
        self.assertEqual(report["cashback_gross_rp"], 10_000)

        # Total inflow exact match without double-counting
        self.assertEqual(report["total_inflow_rp"], 1_050_000)
        self.assertEqual(report["total_outflow_rp"], 107_500)
        self.assertEqual(report["net_cashflow_rp"], 942_500)

        cats = {c["key"]: c for c in report["inflow_categories"]}
        self.assertIn("deposit_simulation", cats)
        self.assertIn("work_income", cats)
        self.assertNotIn("deposit_work", cats)
        self.assertEqual(cats["deposit_simulation"]["amount_rp"], 700_000)
        self.assertEqual(cats["work_income"]["amount_rp"], 250_000)
        self.assertIn("Deposit Simulasi", cats["deposit_simulation"]["label"])
        self.assertIn("Pendapatan Kerja", cats["work_income"]["label"])
        self.assertEqual(sum(c["amount_rp"] for c in report["inflow_categories"]), report["total_inflow_rp"])

    def test_analytics_html_and_table_render_separate_categories_with_simulation_note(self):
        report = bank_premium_features.compute_financial_analytics(
            self._sample_account(),
            payments=[],
            username="alice",
            month_key="2026-12",
        )
        rendered_html = bank_portal._render_analytics_html(report)
        self.assertIn("Deposit Simulasi (Non-Kas Bank)", rendered_html)
        self.assertIn("Pendapatan Kerja", rendered_html)
        self.assertIn("DEPOSIT", rendered_html)
        self.assertIn("simulasi", rendered_html.lower())
        self.assertNotIn("Deposit &amp; Pendapatan Kerja", rendered_html)

        rows = bank_portal._format_analytics_table_rows(report)
        labels = [r[1] for r in rows]
        self.assertIn("Deposit Simulasi", labels)
        self.assertIn("Pendapatan Kerja", labels)
        self.assertNotIn("Deposit & Pendapatan Kerja", labels)

        sim_row = next(r for r in rows if r[1] == "Deposit Simulasi")
        work_row = next(r for r in rows if r[1] == "Pendapatan Kerja")
        self.assertIn("Mode Simulasi", sim_row[3])
        self.assertIn("Kas Bank", sim_row[3])
        self.assertEqual(sim_row[2], bank_portal.format_rupiah(700_000))
        self.assertEqual(work_row[2], bank_portal.format_rupiah(250_000))

    def test_deposit_tab_has_simulation_label_and_auth_output_count_preserved(self):
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)

        portal_path = Path(bank_portal.__file__)
        source = portal_path.read_text(encoding="utf-8")

        self.assertIn("Mode Simulasi", source)
        self.assertIn("treasury", source)
        self.assertIn("double-entry", source)
        self.assertIn("Tidak Mengurangi Kas Bank", source)

        # Verify auth_transition_outputs still contains exactly 71 entries with bank_deposit_status at index 14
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
                            list_vars[target.id] = [
                                elt.id for elt in node.value.elts if isinstance(elt, ast.Name)
                            ]

        def _flatten(expr):
            if isinstance(expr, ast.List):
                return [elt.id for elt in expr.elts if isinstance(elt, ast.Name)]
            if isinstance(expr, ast.Name):
                return list_vars[expr.id]
            if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
                return _flatten(expr.left) + _flatten(expr.right)
            raise AssertionError(f"Unexpected AST node in auth_transition_outputs: {type(expr).__name__}")

        self.assertIsNotNone(auth_expr)
        names = _flatten(auth_expr)
        self.assertEqual(len(names), 71)
        self.assertIn("bank_deposit_status", names)
        self.assertEqual(names.index("bank_deposit_status"), 14)


if __name__ == "__main__":
    unittest.main()
