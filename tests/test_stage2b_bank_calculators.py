"""Isolated unit tests for Tahap 2B: Tab 'Simulasi & Kalkulator' in /bank."""

from __future__ import annotations

import ast
from contextlib import ExitStack
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_portal
import shop_service
import work_service


_COLOR_PATTERN = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|\bcolor\s*:|\bbackground(?:-color)?\s*:",
    re.IGNORECASE,
)


def _iter_components(root):
    stack = [root]
    seen = set()
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for child in getattr(node, "children", ()) or ():
            stack.append(child)


def _clear_work_economy_caches():
    work_service._read_base_economy.cache_clear()
    work_service._read_economy_override.cache_clear()


class Stage2BBankCalculatorsTests(unittest.TestCase):
    def setUp(self) -> None:
        _clear_work_economy_caches()
        self.addCleanup(_clear_work_economy_caches)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.data_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2b-data-")))
        self.cfg_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2b-cfg-")))
        self.economy_cfg_path = self.cfg_dir / "work_economy_v2.json"
        self.economy_cfg_path.write_text(
            json.dumps(
                {
                    "economy_version": 2,
                    "idr_per_coin": 1000,
                    "cashout_fee_pct": 10,
                    "min_cashout_coin": 100,
                    "starter_coin": 25,
                    "daily_cap_coin": 50,
                    "tab_rules": {
                        "tugas_cepat": {"reward_coin": 1, "cost_coin": 0, "max_per_day": 4, "cooldown_seconds": 15},
                        "kurasi_prompt": {"reward_coin": 5, "cost_coin": 0, "max_per_day": 4, "max_skips_per_day": 2},
                        "kuis_kreatif": {"reward_coin": 4, "cost_coin": 0, "max_per_day": 4, "max_skips_per_day": 2},
                        "verifikasi_batch": {"reward_coin": 5, "cost_coin": 0, "max_per_day": 2, "min_completion_seconds": 5, "rate_limit_seconds": 2},
                    },
                    "slot_mini": {"min_bet_coin": 1},
                }
            ),
            encoding="utf-8",
        )
        self.stack.enter_context(
            patch.multiple(
                work_service,
                WORK_PROFILES_PATH=str(self.data_dir / "work_profiles.json"),
                WORK_ECONOMY_CONFIG_PATH=str(self.economy_cfg_path),
            )
        )

    def _base_config(self, **overrides) -> dict:
        cfg = {
            "idr_per_coin": 1000,
            "topup_spread_pct": 0,
            "cashout_fee_pct": 10,
            "min_cashout_coin": 100,
            "daily_cashout_cap_coin": 0,
            "policy_version": 0,
            "updated_at": None,
        }
        cfg.update(overrides)
        return cfg

    def test_periodic_deposit_target_period_mode(self) -> None:
        # Bulan, pembagian tidak habis -> pembulatan ke atas menjamin kecukupan
        ok, msg, res = bank_portal.calculate_periodic_deposit_plan(
            200_000, 1_200_001, "target_period", "bulan", period_count_raw=3,
        )
        self.assertTrue(ok, msg)
        self.assertFalse(res["already_reached"])
        self.assertEqual(res["shortfall_rp"], 1_000_001)
        self.assertEqual(res["monthly_deposit_rp"], 333_334)
        self.assertEqual(res["weekly_deposit_rp"], 83_334)
        self.assertGreaterEqual(res["monthly_deposit_rp"] * 3, res["shortfall_rp"])
        self.assertGreaterEqual(res["weekly_deposit_rp"] * 12, res["shortfall_rp"])
        self.assertEqual(res["estimated_weeks"], 12)
        self.assertEqual(res["estimated_months_ceil"], 3)

        # Minggu (< 4 minggu): setoran bulanan tidak melebihi kekurangan
        ok, msg, res_w = bank_portal.calculate_periodic_deposit_plan(
            0, 100_000, "target_period", "minggu", period_count_raw=2,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res_w["weekly_deposit_rp"], 50_000)
        self.assertEqual(res_w["monthly_deposit_rp"], 100_000)
        self.assertEqual(res_w["estimated_weeks"], 2)
        self.assertEqual(res_w["estimated_months_exact"], 0.5)
        self.assertEqual(res_w["estimated_months_ceil"], 1)

        # Saldo awal kosong/None dianggap 0
        for empty_init in (None, "", "   "):
            ok, msg, res_e = bank_portal.calculate_periodic_deposit_plan(
                empty_init, 400_000, "target_period", "bulan", period_count_raw=4,
            )
            self.assertTrue(ok, msg)
            self.assertEqual(res_e["initial_rp"], 0)
            self.assertEqual(res_e["monthly_deposit_rp"], 100_000)

    def test_periodic_deposit_estimate_time_mode(self) -> None:
        # Satuan minggu (pembulatan ke atas)
        ok, msg, res_w = bank_portal.calculate_periodic_deposit_plan(
            100_000, 1_000_000, "estimate_time", "minggu", routine_amount_raw=200_000,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res_w["shortfall_rp"], 900_000)
        self.assertEqual(res_w["estimated_weeks"], 5)
        self.assertEqual(res_w["estimated_months_exact"], 1.25)
        self.assertEqual(res_w["estimated_months_ceil"], 2)
        self.assertEqual(res_w["monthly_deposit_rp"], 800_000)

        # Satuan bulan (>= 12 bulan untuk cek format tahun di HTML)
        ok, msg, res_m = bank_portal.calculate_periodic_deposit_plan(
            0, 1_400_000, "estimate_time", "bulan", routine_amount_raw=100_000,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res_m["estimated_months_ceil"], 14)
        self.assertEqual(res_m["estimated_weeks"], 56)
        rendered = bank_portal._render_periodic_deposit_html(ok, msg, res_m)
        self.assertIn("1 thn 2 bln", rendered)
        self.assertIn("14 bulan", rendered)

    def test_periodic_deposit_already_reached_and_invalid_inputs(self) -> None:
        for init_val, expected_surplus in ((500_000, 0), (750_000, 250_000)):
            ok, msg, res = bank_portal.calculate_periodic_deposit_plan(
                init_val, 500_000, "target_period", "bulan", period_count_raw=6,
            )
            self.assertTrue(ok, msg)
            self.assertTrue(res["already_reached"])
            self.assertEqual(res["shortfall_rp"], 0)
            self.assertEqual(res["surplus_rp"], expected_surplus)
            self.assertEqual(res["progress_pct"], 100.0)
            html_out = bank_portal._render_periodic_deposit_html(ok, msg, res)
            self.assertIn("Target sudah tercapai!", html_out)
            self.assertIn("width: 100.0%;", html_out)

        invalid_targets = (
            None, "", "   ", "abc", "1e3", -100, 0, True, False, 1.5,
            float("nan"), float("inf"), -float("inf"), 10**18,
        )
        for bad in invalid_targets:
            with self.subTest(bad_target=bad):
                ok, msg, res = bank_portal.calculate_periodic_deposit_plan(
                    0, bad, "target_period", "bulan", period_count_raw=6,
                )
                self.assertFalse(ok)
                self.assertTrue(msg)
                self.assertIsNone(res)

        for bad_init in (-1, True, False, 1.5, "abc", float("nan"), float("inf"), 10**18):
            with self.subTest(bad_init=bad_init):
                ok, msg, _ = bank_portal.calculate_periodic_deposit_plan(
                    bad_init, 1_000_000, "target_period", "bulan", period_count_raw=6,
                )
                self.assertFalse(ok)
                self.assertTrue(msg)

        for bad_period in (0, -3, 1201, True, 2.5, ""):
            with self.subTest(bad_period=bad_period):
                ok, _, _ = bank_portal.calculate_periodic_deposit_plan(
                    0, 1_000_000, "target_period", "bulan", period_count_raw=bad_period,
                )
                self.assertFalse(ok)

        for bad_routine in (0, -50_000, False, 100.5, "", 10**18):
            with self.subTest(bad_routine=bad_routine):
                ok, _, _ = bank_portal.calculate_periodic_deposit_plan(
                    0, 1_000_000, "estimate_time", "bulan", routine_amount_raw=bad_routine,
                )
                self.assertFalse(ok)

        self.assertFalse(bank_portal.calculate_periodic_deposit_plan(0, 1000, "bogus", "bulan", 2)[0])
        self.assertFalse(bank_portal.calculate_periodic_deposit_plan(0, 1000, "target_period", "tahun", 2)[0])

    def test_shop_quote_estimate_topup_and_cashout_rules(self) -> None:
        # Top-up kelipatan tepat + spread dibulatkan ke atas (ceil): ceil(1003 * 3 / 100) = 31
        cfg_topup = self._base_config(idr_per_coin=1003, topup_spread_pct=3, policy_version=4)
        ok, msg, est = shop_service.quote_shop_policy_estimate("topup", 1003, cfg_topup)
        self.assertTrue(ok, msg)
        self.assertEqual(est["coin"], 1)
        self.assertEqual(est["gross_rp"], 1003)
        self.assertEqual(est["fee_rp"], 31)
        self.assertEqual(est["net_rp"], 1034)
        self.assertEqual(est["rounding_mode"], "ceil")
        self.assertFalse(est["rate_adjusted"])
        self.assertTrue(est["eligible_in_shop"])
        self.assertEqual(est["policy_version"], 4)
        self.assertAlmostEqual(est["effective_rate_rp_per_coin"], 1034.0)

        # Top-up bukan kelipatan kurs -> penyesuaian kelipatan bawah & info sisa/atas
        ok, msg, adj = shop_service.quote_shop_policy_estimate(
            "topup", 12_750, self._base_config(idr_per_coin=1000, topup_spread_pct=2, policy_version=2),
        )
        self.assertTrue(ok, msg)
        self.assertTrue(adj["rate_adjusted"])
        self.assertFalse(adj["eligible_in_shop"])
        self.assertEqual(adj["adjusted_amount"], 12_000)
        self.assertEqual(adj["remainder_rp"], 750)
        self.assertEqual(adj["nearest_upper_rp"], 13_000)
        self.assertEqual(adj["coin"], 12)
        self.assertEqual(adj["fee_rp"], 240)
        self.assertEqual(adj["net_rp"], 12_240)

        # Top-up < kurs dan > MAX_SHOP_TOPUP_COIN * kurs -> fail-closed
        self.assertFalse(shop_service.quote_shop_policy_estimate("topup", 999, self._base_config())[0])
        over_cap = (shop_service.MAX_SHOP_TOPUP_COIN + 1) * 1000
        ok, msg, res = shop_service.quote_shop_policy_estimate("topup", over_cap, self._base_config())
        self.assertFalse(ok)
        self.assertEqual(msg, shop_service.SHOP_TOPUP_CAP_ERROR)
        self.assertIsNone(res)

        # Cashout pembulatan biaya ke bawah (floor): 121 * 1003 = 121363; floor(121363 * 11 / 100) = 13349
        cfg_co = self._base_config(idr_per_coin=1003, cashout_fee_pct=11, min_cashout_coin=100, policy_version=5)
        ok, msg, co = shop_service.quote_shop_policy_estimate("cashout", 121, cfg_co)
        self.assertTrue(ok, msg)
        self.assertEqual(co["gross_rp"], 121_363)
        self.assertEqual(co["fee_rp"], 13_349)
        self.assertEqual(co["net_rp"], 108_014)
        self.assertEqual(co["rounding_mode"], "floor")
        self.assertTrue(co["meets_min_cashout"])
        self.assertTrue(co["eligible_in_shop"])
        self.assertEqual(co["shortfall_coin"], 0)

        # Cashout di bawah min_cashout_coin -> indikatif, eligible_in_shop=False
        ok, msg, co_low = shop_service.quote_shop_policy_estimate(
            "cashout", 50, self._base_config(min_cashout_coin=100, daily_cashout_cap_coin=500),
        )
        self.assertTrue(ok, msg)
        self.assertFalse(co_low["meets_min_cashout"])
        self.assertFalse(co_low["eligible_in_shop"])
        self.assertEqual(co_low["shortfall_coin"], 50)
        self.assertEqual(co_low["gross_rp"], 50_000)
        self.assertEqual(co_low["fee_rp"], 5_000)
        self.assertEqual(co_low["net_rp"], 45_000)
        self.assertTrue(any("500" in note for note in co_low["rule_notes"]))

        # Cashout > MAX_ESTIMATE_CASHOUT_COIN -> fail-closed
        self.assertFalse(
            shop_service.quote_shop_policy_estimate(
                "cashout", shop_service.MAX_ESTIMATE_CASHOUT_COIN + 1, self._base_config(),
            )[0]
        )

    def test_shop_quote_estimate_fail_closed_invalid_inputs_and_configs(self) -> None:
        cfg = self._base_config()
        invalid_amounts = (
            True, False, 0, -1, 1.5, 1000.0, "1.5", float("nan"), "NaN",
            float("inf"), "-Infinity", "1e3", "abc", None, "", "9" * 65,
        )
        for kind in ("topup", "cashout"):
            for bad in invalid_amounts:
                with self.subTest(kind=kind, bad=bad):
                    ok, msg, res = shop_service.quote_shop_policy_estimate(kind, bad, cfg)
                    self.assertFalse(ok)
                    self.assertTrue(msg)
                    self.assertIsNone(res)

        for bad_kind in ("", "swap", None, 123):
            self.assertFalse(shop_service.quote_shop_policy_estimate(bad_kind, 1000, cfg)[0])

        bad_configs = (
            None,
            [],
            self._base_config(idr_per_coin=0),
            self._base_config(idr_per_coin=True),
            self._base_config(idr_per_coin=1000.0),
            self._base_config(topup_spread_pct=101),
            self._base_config(cashout_fee_pct=-1),
            self._base_config(min_cashout_coin=0),
            self._base_config(policy_version=-1),
            self._base_config(daily_cashout_cap_coin=-5),
            self._base_config(updated_at=123),
        )
        for bad_cfg in bad_configs:
            with self.subTest(bad_cfg=bad_cfg):
                ok, msg, res = shop_service.quote_shop_policy_estimate("topup", 1000, bad_cfg)
                self.assertFalse(ok)
                self.assertTrue(msg)
                self.assertIsNone(res)

        # Helper koersi gr.Number hanya mengubah float bulat terbatas
        self.assertEqual(bank_portal._coerce_ui_whole_int_for_shop(100_000.0), 100_000)
        self.assertIs(type(bank_portal._coerce_ui_whole_int_for_shop(100_000.0)), int)
        self.assertIs(bank_portal._coerce_ui_whole_int_for_shop(True), True)
        self.assertEqual(bank_portal._coerce_ui_whole_int_for_shop(1.5), 1.5)
        self.assertEqual(bank_portal._coerce_ui_whole_int_for_shop("1000"), "1000")

    def test_handler_reads_active_override_policy(self) -> None:
        override_path = self.data_dir / "work_economy_overrides.json"
        override_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "policy_version": 7,
                    "updated_at": "2026-12-29T01:00:00+00:00",
                    "updated_by": "Control Plane",
                    "idr_per_coin": 1250,
                    "cashout_fee_pct": 12,
                    "min_cashout_coin": 80,
                    "daily_cap_coin": 50,
                    "daily_cashout_cap_coin": 400,
                    "topup_spread_pct": 4,
                }
            ),
            encoding="utf-8",
        )
        _clear_work_economy_caches()
        html_out = bank_portal.handle_calc_shop_fx_estimate("topup", 2500.0)
        self.assertIn("Kebijakan v7", html_out)
        self.assertIn("Rp 1.250", html_out)
        self.assertIn("2 Coin", html_out)
        self.assertIn("Rp 100", html_out)
        self.assertIn("Rp 2.600", html_out)

    def test_100_percent_read_only_no_locks_or_files_created(self) -> None:
        self.assertEqual(list(self.data_dir.iterdir()), [])
        with (
            patch.object(shop_service, "preview_shop", side_effect=AssertionError("preview_shop must not be called")),
            patch.object(shop_service, "get_shop_snapshot", side_effect=AssertionError("get_shop_snapshot must not be called")),
            patch.object(work_service, "_profile_state_lock", side_effect=AssertionError("_profile_state_lock must not be called")),
        ):
            ok, _, _ = shop_service.quote_shop_policy_estimate("topup", 10_000, self._base_config())
            self.assertTrue(ok)
            dep_html = bank_portal.handle_calc_periodic_deposit(100_000, 500_000, "target_period", "bulan", 4, 0)
            self.assertIn("Rp 100.000", dep_html)
            fx_html = bank_portal.handle_calc_shop_fx_estimate("cashout", 100.0)
            self.assertIn("Rp 90.000", fx_html)
        self.assertEqual(list(self.data_dir.iterdir()), [])

    def test_auth_output_count_and_tab_placement(self) -> None:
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
        for n in names:
            self.assertFalse(n.startswith("calc_"), n)
            self.assertNotEqual(n, "customer_calc_tab")

        # Pastikan tab "Simulasi & Kalkulator" berada di dalam bank_customer_view (bukan locked/admin)
        customer_nodes = list(_iter_components(bank_portal.bank_customer_view))
        calc_tabs = [c for c in customer_nodes if getattr(c, "label", None) == "Simulasi & Kalkulator"]
        self.assertEqual(len(calc_tabs), 1)
        calc_tab = calc_tabs[0]
        self.assertTrue(getattr(calc_tab, "visible", True))

        locked_ids = set()
        for locked_name in ("analytics_content_group", "goals_content_group", "stmt_content_group", "prio_content_group"):
            locked_root = getattr(bank_portal, locked_name, None)
            if locked_root is not None:
                for node in _iter_components(locked_root):
                    locked_ids.add(id(node))
        self.assertNotIn(id(calc_tab), locked_ids)

        tab_values = " ".join(str(getattr(c, "value", "")) for c in _iter_components(calc_tab))
        for forbidden in ("Simulasikan Hari Pasar", "Reset Hari Pasar", "Reset Hari Ini", "+1 Hari", "+7 Hari", "+N Hari (Kustom)"):
            self.assertNotIn(forbidden, tab_values)

    def test_html_escaping_no_inline_colors_and_theme_css(self) -> None:
        xss = '<script>alert("xss")</script>'
        dep_err = bank_portal._render_periodic_deposit_html(False, xss, None)
        self.assertNotIn("<script>", dep_err)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", dep_err)

        fx_err = bank_portal._render_shop_fx_estimate_html(False, xss, None)
        self.assertNotIn("<script>", fx_err)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", fx_err)

        ok, msg, res_ok = bank_portal.calculate_periodic_deposit_plan(200_000, 1_000_000, "target_period", "bulan", 4)
        _, _, est_topup = shop_service.quote_shop_policy_estimate(
            "topup", 12_500, self._base_config(topup_spread_pct=3, policy_version=2),
        )
        est_topup["rule_notes"].append(xss)
        _, _, est_cashout = shop_service.quote_shop_policy_estimate(
            "cashout", 50, self._base_config(min_cashout_coin=100, policy_version=2),
        )
        samples = [
            dep_err,
            fx_err,
            bank_portal._render_periodic_deposit_html(ok, msg, res_ok),
            bank_portal._render_shop_fx_placeholder_html(),
            bank_portal._render_shop_fx_estimate_html(True, "", est_topup),
            bank_portal._render_shop_fx_estimate_html(True, "", est_cashout),
        ]
        for sample in samples:
            self.assertNotIn("<script>", sample)
            self.assertIsNone(_COLOR_PATTERN.search(sample), f"Unexpected inline color in HTML: {sample}")

        css = bank_portal._BANK_THEME_STYLE
        start = css.find("/* Tahap 2B: Simulasi & Kalkulator")
        self.assertNotEqual(start, -1)
        calc_css = css[start:css.find('html[data-bank-theme="modern"]')]
        self.assertIn("var(--ci-", calc_css)
        self.assertIn("font-variant-numeric: tabular-nums", calc_css)
        self.assertIn("@media (max-width: 900px)", calc_css)
        self.assertNotIn('not([data-bank-theme="default"])', calc_css)
        self.assertNotIn("data:image/svg+xml", calc_css)
        self.assertNotIn("clip-path", calc_css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(", calc_css))


if __name__ == "__main__":
    unittest.main()
