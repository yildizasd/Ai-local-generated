"""Isolated unit tests for Tahap 2C: Customer & Kas Bank balance trend charts in /bank."""

from __future__ import annotations

import ast
from datetime import date, timedelta
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import bank_portal
import bank_service


_INLINE_COLOR_OR_STYLE_RE = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|\bcolor\s*:|\bbackground(?:-color)?\s*:|\bstyle\s*=",
    re.IGNORECASE,
)


def _sample_customer_snapshot(mutations: list, *, tier_id: str = "regular", tier_label: str = "Regular") -> dict:
    return {
        "username": "nasabah_uji",
        "balance_rp": 1_500_000,
        "earned_today_rp": 250_000,
        "card": {"last4": "4321"},
        "active_otp_count": 0,
        "tier": {
            "tier_id": tier_id,
            "tier_label": tier_label,
            "avg_balance_30d_rp": 1_500_000,
            "snapshot_days_count": 1,
            "used_current_balance_fallback": True,
            "cashback_rate_pct": 0.0 if tier_id == "regular" else (1.0 if tier_id == "premium" else 2.0),
            "cashback_total_rp": 0,
            "monthly_free_transfers_limit": 0 if tier_id == "regular" else 20,
            "monthly_free_transfers_remaining": 0 if tier_id == "regular" else 20,
            "card_badge": "DEBIT VIRTUAL",
            "amount_to_next_tier_rp": 18_500_000,
            "premium_min_balance_rp": 20_000_000,
            "priority_min_balance_rp": 75_000_000,
            "grace_period_days": 30,
        },
        "mutations": mutations,
    }


def _sample_treasury_report(mutations: list, *, balance_rp: int = 5_000_000) -> dict:
    return {
        "balance_rp": balance_rp,
        "earned_today_rp": 50_000,
        "active_customers_count": 2,
        "blocked_customers_count": 0,
        "total_customers_count": 2,
        "tier_counts": {"regular": 1, "premium": 1, "priority": 0},
        "grace_customers_count": 0,
        "override_customers_count": 0,
        "tax_income_total_rp": 50_000,
        "admin_fee_income_total_rp": 10_000,
        "tax_and_fee_income_total_rp": 60_000,
        "cashback_paid_total_rp": 0,
        "treasury_cashback_net_rp": 0,
        "treasury_cashback_total_rp": 0,
        "treasury_cashback_reversal_total_rp": 0,
        "central_bank_loan_in_total_rp": 10_000_000,
        "central_bank_interest_total_rp": -250_000,
        "central_bank_repayment_total_rp": -3_000_000,
        "net_after_cashback_rp": 60_000,
        "mutations": mutations,
    }


class Stage2CBankBalanceTrendsTests(unittest.TestCase):
    def test_chronological_order_and_ledger_tie_breaking_same_timestamp(self) -> None:
        # Ledger menyimpan mutasi terbaru di indeks 0 (newest-first).
        same_ts = "2026-12-28T10:15:00"
        mutations = [
            {"time": same_ts, "balance_after_rp": 300_000},  # newest
            {"time": same_ts, "balance_after_rp": 200_000},  # middle
            {"time": same_ts, "balance_after_rp": 100_000},  # oldest
        ]
        series = bank_portal.build_balance_trend_series(mutations)
        self.assertEqual(series["valid_count"], 3)
        self.assertFalse(series["grouped_by_date"])
        self.assertEqual(series["ordered_balances"], [100_000, 200_000, 300_000])
        self.assertEqual([p["balance_rp"] for p in series["points"]], [100_000, 200_000, 300_000])
        self.assertEqual(series["start_balance_rp"], 100_000)
        self.assertEqual(series["end_balance_rp"], 300_000)
        self.assertEqual(series["min_balance_rp"], 100_000)
        self.assertEqual(series["max_balance_rp"], 300_000)
        self.assertEqual(series["delta_rp"], 200_000)

        # Multi-hari dengan klaster timestamp identik: titik grafik ambil saldo akhir kronologis
        # tiap tanggal tercatat, sedangkan min/max ringkasan tetap mencakup puncak/lembah intraday.
        multi_day = [
            {"time": "2026-12-28T09:00:00", "balance_after_rp": 250_000},  # closing day 2
            {"time": "2026-12-28T09:00:00", "balance_after_rp": 900_000},  # intraday peak day 2
            {"time": "2026-12-27T12:00:00", "balance_after_rp": 400_000},  # closing day 1
            {"time": "2026-12-27T12:00:00", "balance_after_rp": 50_000},   # intraday low day 1
        ]
        s2 = bank_portal.build_balance_trend_series(multi_day)
        self.assertTrue(s2["grouped_by_date"])
        self.assertEqual(s2["distinct_dates_count"], 2)
        self.assertEqual(s2["start_balance_rp"], 50_000)
        self.assertEqual(s2["end_balance_rp"], 250_000)
        self.assertEqual(s2["min_balance_rp"], 50_000)
        self.assertEqual(s2["max_balance_rp"], 900_000)
        self.assertEqual([p["balance_rp"] for p in s2["points"]], [400_000, 250_000])
        self.assertEqual(s2["start_date"], "2026-12-27")
        self.assertEqual(s2["end_date"], "2026-12-28")

    def test_mixed_naive_aware_and_z_timestamps(self) -> None:
        mixed = [
            {"time": "2026-12-28T10:00:00Z", "balance_after_rp": 500_000},
            {"time": "2026-12-28T08:00:00", "balance_after_rp": 200_000},
            {"time": "2026-12-27T23:30:00+07:00", "balance_after_rp": 100_000},
        ]
        series = bank_portal.build_balance_trend_series(mixed)
        self.assertEqual(series["valid_count"], 3)
        self.assertEqual(series["ordered_balances"], [100_000, 200_000, 500_000])

        all_aware = [
            {"time": "2026-12-28T03:00:00Z", "balance_after_rp": 300_000},
            {"time": "2026-12-28T09:00:00+07:00", "balance_after_rp": 100_000},
        ]
        s_aware = bank_portal.build_balance_trend_series(all_aware)
        self.assertEqual(s_aware["ordered_balances"], [100_000, 300_000])

    def test_edge_cases_empty_single_constant_negative_and_invalid(self) -> None:
        # 0 mutasi, None, non-list, atau seluruh entri invalid
        for bad_list in ([], None, "not-a-list", ["str", {}, {"balance_after_rp": None}]):
            with self.subTest(bad_list=bad_list):
                s = bank_portal.build_balance_trend_series(bad_list)
                self.assertEqual(s["valid_count"], 0)
                self.assertEqual(s["points"], [])
                html_out = bank_portal._render_customer_balance_trend_html(
                    {"mutations": bad_list} if isinstance(bad_list, list) else None
                )
                self.assertIn("Belum ada data", html_out)
                self.assertNotIn("<svg", html_out)
                self.assertIn("tanggal tercatat", html_out.lower())
                self.assertNotIn("WIB", html_out)

        # 1 mutasi valid -> tidak ZeroDivisionError
        single = [{"time": "2026-12-28T11:00:00", "balance_after_rp": 750_000}]
        s1 = bank_portal.build_balance_trend_series(single)
        self.assertEqual(s1["valid_count"], 1)
        self.assertEqual(s1["start_balance_rp"], 750_000)
        self.assertEqual(s1["end_balance_rp"], 750_000)
        self.assertEqual(s1["min_balance_rp"], 750_000)
        self.assertEqual(s1["max_balance_rp"], 750_000)
        h1 = bank_portal._render_customer_balance_trend_html({"mutations": single})
        self.assertIn("cb-trend-line-single", h1)
        self.assertIn("Stabil (Rp 0)", h1)
        self.assertIn("Rp 750.000", h1)

        # Saldo konstan lintas hari -> garis datar tanpa ZeroDivisionError
        constant = [
            {"time": "2026-12-28T09:00:00", "balance_after_rp": 500_000},
            {"time": "2026-12-27T09:00:00", "balance_after_rp": 500_000},
            {"time": "2026-12-26T09:00:00", "balance_after_rp": 500_000},
        ]
        sc = bank_portal.build_balance_trend_series(constant)
        self.assertEqual(sc["delta_rp"], 0)
        hc = bank_portal._render_customer_balance_trend_html({"mutations": constant})
        self.assertIn("cb-trend-flat", hc)
        self.assertIn("Stabil (Rp 0)", hc)
        self.assertIn("<polyline", hc)

        # Saldo treasury negatif melintasi nol -> garis nol ter-render
        neg_muts = [
            {"time": "2026-12-28T10:00:00", "balance_after_rp": 250_000},
            {"time": "2026-12-27T10:00:00", "balance_after_rp": -150_000},
        ]
        sn = bank_portal.build_balance_trend_series(neg_muts, max_mutations=1000)
        self.assertEqual(sn["min_balance_rp"], -150_000)
        self.assertEqual(sn["max_balance_rp"], 250_000)
        hn = bank_portal._render_admin_treasury_trend_html({"mutations": neg_muts})
        self.assertIn("cb-trend-zero-line", hn)
        self.assertIn("-Rp 150.000", hn)
        self.assertIn("Rp 250.000", hn)

        # Nilai mutasi invalid/non-integer dilewati dengan aman
        mixed_invalid = [
            {"time": "2026-12-28T10:00:00", "balance_after_rp": 400_000},
            {"time": "2026-12-28T09:00:00", "balance_after_rp": True},
            {"time": "2026-12-28T08:00:00", "balance_after_rp": False},
            {"time": "2026-12-28T07:00:00", "balance_after_rp": 123.45},
            {"time": "2026-12-28T06:00:00", "balance_after_rp": "300000"},
            {"time": "2026-12-28T05:00:00", "balance_after_rp": float("nan")},
            {"time": "2026-12-28T04:00:00", "balance_after_rp": float("inf")},
            {"time": "2026-12-28T03:00:00", "balance_after_rp": None},
            {"time": "2026-12-28T02:00:00"},
            "bad-entry",
            {"time": "bukan-tanggal", "balance_after_rp": 150_000},
        ]
        si = bank_portal.build_balance_trend_series(mixed_invalid)
        self.assertEqual(si["valid_count"], 2)
        self.assertEqual(si["skipped_count"], 9)
        self.assertEqual(si["ordered_balances"], [150_000, 400_000])
        hi = bank_portal._render_customer_balance_trend_html({"mutations": mixed_invalid})
        self.assertIn("9 entri tidak valid dilewati", hi)

    def test_retention_limits_and_downsampling_preserve_extrema(self) -> None:
        # Customer retention: maks 500 mutasi terbaru (di depan list).
        cust_muts = [
            {"time": f"2026-12-28T10:{(i // 60) % 60:02d}:{i % 60:02d}", "balance_after_rp": 1000 + i}
            for i in range(520)
        ]
        sc = bank_portal.build_balance_trend_series(cust_muts, max_mutations=500)
        self.assertTrue(sc["truncated_by_retention"])
        self.assertEqual(sc["valid_count"], 500)
        self.assertEqual(sc["retention_limit"], 500)

        # Treasury retention: maks 1000 mutasi terbaru.
        tr_muts = [
            {"time": "2026-12-28T10:00:00", "balance_after_rp": 5000 + i}
            for i in range(1050)
        ]
        st = bank_portal.build_balance_trend_series(tr_muts, max_mutations=1000)
        self.assertTrue(st["truncated_by_retention"])
        self.assertEqual(st["valid_count"], 1000)
        self.assertEqual(st["retention_limit"], 1000)

        # Downsampling >60 tanggal tercatat tetap menyimpan awal, akhir, terendah, tertinggi.
        start_day = date(2026, 9, 1)
        many_days = []
        for offset in range(90):
            d = start_day + timedelta(days=offset)
            bal = 1_000_000 + offset * 1000
            if offset == 17:
                bal = 10_000  # global min
            elif offset == 63:
                bal = 9_999_999  # global max
            many_days.append({"time": f"{d.isoformat()}T12:00:00", "balance_after_rp": bal})
        # Urutan ledger newest-first.
        many_days.reverse()

        sd = bank_portal.build_balance_trend_series(many_days, max_mutations=500, max_points=60)
        self.assertTrue(sd["grouped_by_date"])
        self.assertTrue(sd["sampled"])
        self.assertEqual(len(sd["points"]), 60)
        plotted = [p["balance_rp"] for p in sd["points"]]
        self.assertEqual(plotted[0], sd["start_balance_rp"])
        self.assertEqual(plotted[-1], sd["end_balance_rp"])
        self.assertIn(10_000, plotted)
        self.assertIn(9_999_999, plotted)

    def test_zero_locks_zero_io_cross_tier_and_admin_cb_labels_preserved(self) -> None:
        cust_muts = [
            {"time": "2026-12-28T10:00:00", "balance_after_rp": 1_500_000},
            {"time": "2026-12-27T10:00:00", "balance_after_rp": 1_200_000},
        ]
        tr_muts = [
            {"time": "2026-12-28T10:30:00", "type": "CENTRAL_BANK_INTEREST", "balance_after_rp": 6_750_000},
            {"time": "2026-12-28T10:00:00", "type": "CENTRAL_BANK_LOAN_IN", "balance_after_rp": 10_000_000},
        ]
        with (
            patch.object(bank_service, "_bank_lock", side_effect=AssertionError("_bank_lock must not be used")),
            patch.object(bank_service, "_load_ledger_unlocked", side_effect=AssertionError("ledger read forbidden")),
            patch.object(bank_service, "_save_ledger_unlocked", side_effect=AssertionError("ledger write forbidden")),
            patch.object(bank_service, "get_bank_snapshot", side_effect=AssertionError("get_bank_snapshot forbidden")),
            patch.object(bank_service, "get_bank_treasury_report", side_effect=AssertionError("treasury read forbidden")),
        ):
            # Jalur tren murni (build_balance_trend_series + renderer nasabah/admin) & admin stats: 0 lock / 0 I/O.
            s_cust = bank_portal.build_balance_trend_series(cust_muts)
            self.assertEqual(s_cust["valid_count"], 2)
            cust_trend_only = bank_portal._render_customer_balance_trend_html({"mutations": cust_muts})
            self.assertIn("Tren Saldo Rupiah", cust_trend_only)
            adm_trend_only = bank_portal._render_admin_treasury_trend_html({"mutations": tr_muts})
            self.assertIn("Tren Saldo Kas Bank (Treasury)", adm_trend_only)

            # _render_tier_banner_html (eksisting) memanggil get_tier_config(); pastikan tambahan tren
            # di _render_stats_html tidak menambah lock atau baca ledger baru di seluruh tier.
            with patch.object(bank_portal, "get_tier_config", return_value=bank_portal.DEFAULT_TIER_CONFIG):
                for tier_id, tier_label in (("regular", "Regular"), ("premium", "Premium"), ("priority", "Priority")):
                    with self.subTest(tier=tier_id):
                        snap = _sample_customer_snapshot(cust_muts, tier_id=tier_id, tier_label=tier_label)
                        out = bank_portal._render_stats_html(snap)
                        self.assertIn("Tren Saldo Rupiah", out)
                        self.assertIn("tanggal tercatat", out.lower())
                        self.assertNotIn("WIB", out)
                        self.assertIn("Rp 1.200.000", out)
                        self.assertIn("Rp 1.500.000", out)

            treasury = _sample_treasury_report(tr_muts, balance_rp=6_750_000)
            adm_out = bank_portal._render_admin_stats_html(treasury)
            self.assertIn("Tren Saldo Kas Bank (Treasury)", adm_out)
            self.assertIn("Arus Bank Sentral (Non-Pendapatan Organik)", adm_out)
            self.assertIn("Pinjaman Masuk Bank Sentral", adm_out)
            self.assertIn("Bunga Bank Sentral Dibayar", adm_out)
            self.assertIn("Pelunasan Pokok Bank Sentral", adm_out)
            self.assertIn("tanggal tercatat", adm_out.lower())
            self.assertNotIn("WIB", adm_out)

    def test_auth_output_count_and_order_preserved(self) -> None:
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
        expected = """
            bank_session_state bank_auth_view bank_app_view bank_header_md bank_customer_view bank_admin_view
            bank_stats_html bank_admin_stats_html bank_card_html bank_card_info_md bank_recent_table bank_otp_html
            bank_mutations_table bank_card_status bank_deposit_status bank_otp_status bank_transfer_status
            bank_transfer_policy_md bank_vault_id_state bank_account_switcher_dd bank_logout_all_btn
            bank_add_account_panel bank_add_acc_open_state bank_tab_user_box bank_card_revealed_state
            bank_toggle_card_btn auth_accounts_table auth_target_dd auth_treasury_md auth_treasury_table
            auth_sub_tax_input auth_trf_fee_input auth_trf_tax_input auth_allow_reg_cb auth_status_md
            bank_transfer_preview_html analytics_locked_html analytics_content_group analytics_month_dd
            analytics_report_html analytics_table goals_locked_html goals_content_group goals_summary_html
            goals_cards_html goals_select_dd goals_edit_dd stmt_locked_html stmt_content_group stmt_month_dd
            stmt_summary_html stmt_table stmt_dl_html_btn stmt_dl_csv_btn stmt_status_md prio_locked_html
            prio_content_group wealth_summary_html fx_wallets_html fx_tx_table inv_summary_html inv_holdings_table
            inv_tx_table advisor_report_html adv_start_input adv_end_input adv_summary_html adv_table
            adv_dl_html_btn adv_dl_csv_btn adv_status_md
        """.split()
        self.assertEqual(names, expected)
        self.assertEqual(bank_portal.auth_transition_outputs, [getattr(bank_portal, n) for n in expected])

    def test_html_escaping_no_inline_colors_and_theme_css(self) -> None:
        xss = '<script>alert("xss")</script>'
        empty_series = bank_portal.build_balance_trend_series([])
        esc_empty = bank_portal._render_balance_trend_card_html(
            empty_series,
            title=xss,
            empty_message=xss,
            scope_label=xss,
            aria_label=xss,
        )
        self.assertNotIn("<script>", esc_empty)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", esc_empty)

        valid_series = bank_portal.build_balance_trend_series([
            {"time": "2026-12-28T10:00:00", "balance_after_rp": 200_000},
            {"time": "2026-12-27T10:00:00", "balance_after_rp": 100_000},
        ])
        with patch.object(bank_portal, "format_rupiah", return_value=xss):
            esc_valid = bank_portal._render_balance_trend_card_html(
                valid_series,
                title=xss,
                empty_message=xss,
                scope_label=xss,
                aria_label=xss,
            )
        self.assertNotIn("<script>", esc_valid)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", esc_valid)
        self.assertIn('aria-label="&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;"', esc_valid)

        samples = [
            bank_portal._render_customer_balance_trend_html({"mutations": []}),
            bank_portal._render_customer_balance_trend_html({"mutations": [{"time": "2026-12-28T09:00:00", "balance_after_rp": 100_000}]}),
            bank_portal._render_customer_balance_trend_html({"mutations": [
                {"time": "2026-12-28T09:00:00", "balance_after_rp": 100_000},
                {"time": "2026-12-27T09:00:00", "balance_after_rp": 100_000},
            ]}),
            bank_portal._render_customer_balance_trend_html({"mutations": [
                {"time": "2026-12-28T09:00:00", "balance_after_rp": 300_000},
                {"time": "2026-12-27T09:00:00", "balance_after_rp": 100_000},
            ]}),
            bank_portal._render_admin_treasury_trend_html({"mutations": [
                {"time": "2026-12-28T09:00:00", "balance_after_rp": -50_000},
                {"time": "2026-12-27T09:00:00", "balance_after_rp": 200_000},
            ]}),
        ]
        for sample in samples:
            self.assertNotIn("<script>", sample)
            self.assertNotIn("data:image/svg+xml", sample)
            self.assertNotIn("WIB", sample)
            self.assertIsNone(_INLINE_COLOR_OR_STYLE_RE.search(sample), f"Unexpected inline color/style: {sample}")

        css = bank_portal._BANK_THEME_STYLE
        start = css.find("/* Tahap 2C: Grafik Tren Saldo")
        self.assertNotEqual(start, -1)
        trend_css = css[start:css.find('html[data-bank-theme="modern"]')]
        self.assertIn("var(--ci-", trend_css)
        self.assertIn("font-variant-numeric: tabular-nums", trend_css)
        self.assertIn("@media (max-width: 900px)", trend_css)
        self.assertNotIn('not([data-bank-theme="default"])', trend_css)
        self.assertNotIn("data:image/svg+xml", trend_css)
        self.assertNotIn("clip-path", trend_css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(", trend_css))


if __name__ == "__main__":
    unittest.main()
