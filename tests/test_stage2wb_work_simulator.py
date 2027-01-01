"""Isolated unit tests for Tahap 2W-B: Tab 'Simulasi & Target' in /work."""

from __future__ import annotations

import ast
import asyncio
from contextlib import ExitStack
import copy
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gradio.state_holder import SessionState

import bank_service
import shop_service
import work_office_service
import work_service

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


_INLINE_COLOR_RE = re.compile(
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


def _clear_work_economy_caches() -> None:
    work_service._read_base_economy.cache_clear()
    work_service._read_economy_override.cache_clear()


def _base_economy_payload(**overrides) -> dict:
    payload = {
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
    payload.update(overrides)
    return payload


class Stage2WBWorkSimulatorTests(unittest.TestCase):
    def setUp(self) -> None:
        _clear_work_economy_caches()
        self.addCleanup(_clear_work_economy_caches)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.data_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wb-data-")))
        self.users_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wb-users-")))
        self.cfg_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wb-cfg-")))
        self.economy_cfg_path = self.cfg_dir / "work_economy_v2.json"
        self.economy_cfg_path.write_text(json.dumps(_base_economy_payload()), encoding="utf-8")

        self.stack.enter_context(patch_app_paths(self.data_dir, self.users_dir))
        self.stack.enter_context(patch_bank_paths(bank_service, self.data_dir))
        self.stack.enter_context(
            patch.multiple(
                work_service,
                DATA_FOLDER=str(self.data_dir),
                WORK_PROFILES_PATH=str(self.data_dir / "work_profiles.json"),
                WORK_SETTINGS_PATH=str(self.data_dir / "work_settings.json"),
                WORK_USERS_PATH=str(self.data_dir / "work_users.json"),
                WORK_SESSIONS_PATH=str(self.data_dir / "work_sessions.json"),
                WORK_SECRET_PATH=str(self.data_dir / ".work_browser_secret"),
                WORK_ECONOMY_CONFIG_PATH=str(self.economy_cfg_path),
            )
        )
        self.stack.enter_context(
            patch.multiple(
                work_office_service,
                DATA_FOLDER=str(self.data_dir),
                WORK_OFFICE_PATH=str(self.data_dir / "work_office.json"),
            )
        )

        global work_portal
        # Keep the simulator's storage empty while the portal initializes.
        with patch.multiple(
            work_service,
            WORK_PROFILES_PATH=str(self.cfg_dir / "work_profiles.json"),
            WORK_SETTINGS_PATH=str(self.cfg_dir / "work_settings.json"),
            WORK_SECRET_PATH=str(self.cfg_dir / ".work_browser_secret"),
        ):
            import work_portal

    def _write_override(self, **overrides) -> Path:
        data = {
            "version": 1,
            "policy_version": 7,
            "updated_at": "2026-12-29T02:00:00+00:00",
            "updated_by": "Control Plane",
            "idr_per_coin": 1250,
            "cashout_fee_pct": 12,
            "min_cashout_coin": 80,
            "daily_cap_coin": 30,
            "daily_cashout_cap_coin": 400,
            "topup_spread_pct": 4,
        }
        data.update(overrides)
        path = self.data_dir / "work_economy_overrides.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        _clear_work_economy_caches()
        return path

    def test_fx_converter_topup_cashout_override_and_invalid_inputs(self) -> None:
        # 1) Top-Up exact multiple + spread ceil via override
        self._write_override(idr_per_coin=1003, topup_spread_pct=3, policy_version=5)
        html_topup = work_portal.handle_sim_fx_estimate("topup", 1003.0)
        for snippet in ("Kebijakan v5", "Rp 1.003", "1 Coin", "+Rp 31", "Rp 1.034", "ke atas (ceil)"):
            self.assertIn(snippet, html_topup)
        self.assertNotIn("Penyesuaian Kelipatan Kurs", html_topup)

        # 2) Top-Up non-multiple -> remainder & nearest upper multiple
        self._write_override(idr_per_coin=1000, topup_spread_pct=2, policy_version=6)
        html_adj = work_portal.handle_sim_fx_estimate("topup", 12_750)
        for snippet in ("Penyesuaian Kelipatan Kurs", "Rp 12.750", "Rp 12.000", "Rp 750", "Rp 13.000", "12 Coin", "+Rp 240"):
            self.assertIn(snippet, html_adj)

        # 3) Cashout floor fee + below min_cashout_coin indicative warning + daily cap
        self._write_override(idr_per_coin=1003, cashout_fee_pct=11, min_cashout_coin=100, daily_cashout_cap_coin=500, policy_version=7)
        html_co = work_portal.handle_sim_fx_estimate("cashout", 121.0)
        for snippet in ("Kebijakan v7", "Rp 121.363", "-Rp 13.349", "Rp 108.014", "ke bawah (floor)", "500 Coin / rekening"):
            self.assertIn(snippet, html_co)
        self.assertNotIn("Di Bawah Minimum Cashout", html_co)

        html_co_low = work_portal.handle_sim_fx_estimate("cashout", 60)
        for snippet in ("Di Bawah Minimum Cashout", "100 Coin", "40 Coin", "indikatif"):
            self.assertIn(snippet, html_co_low)

        # 4) Coercion helper rejects bool & fractional float
        self.assertIs(type(work_portal._coerce_ui_whole_int_for_shop(2500.0)), int)
        self.assertIs(work_portal._coerce_ui_whole_int_for_shop(True), True)
        self.assertEqual(work_portal._coerce_ui_whole_int_for_shop(1.5), 1.5)

        # 5) Fail-closed invalid inputs & over cap
        bad_inputs = (0, -100, True, False, 1.5, float("nan"), float("inf"), "abc", "", None)
        for direction in ("topup", "cashout"):
            for bad in bad_inputs:
                with self.subTest(direction=direction, bad=bad):
                    out = work_portal.handle_sim_fx_estimate(direction, bad)
                    self.assertIn("cw-sim-alert-danger", out)

        self.assertIn("cw-sim-alert-danger", work_portal.handle_sim_fx_estimate("invalid", 1000))
        self.assertIn(
            "cw-sim-alert-danger",
            work_portal.handle_sim_fx_estimate("topup", (shop_service.MAX_SHOP_TOPUP_COIN + 1) * 1003),
        )
        self.assertIn(
            "cw-sim-alert-danger",
            work_portal.handle_sim_fx_estimate("cashout", shop_service.MAX_ESTIMATE_CASHOUT_COIN + 1),
        )

    def test_goal_planner_coin_and_rank_modes_edge_cases_and_invalid_inputs(self) -> None:
        base_cfg = _base_economy_payload()

        # Coin mode auto daily rate (50 Coin/hari)
        ok, msg, res = work_portal.calculate_work_goal_plan(
            "coin", 20, target_coin_raw=121, daily_rate_raw="", economy_config=base_cfg,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res["shortfall"], 101)
        self.assertEqual(res["daily_rate"], 50)
        self.assertTrue(res["used_auto_rate"])
        self.assertEqual(res["days_needed"], 3)
        self.assertFalse(res["already_reached"])

        # Coin mode with override daily_cap_coin=30 -> auto rate capped at 30
        self._write_override(daily_cap_coin=30)
        html_cap = work_portal.handle_sim_goal_plan("coin", 0, 91, None, "")
        for snippet in ("30 Coin/hari", "4 hari", "Plafon harian Coin aktif: 30 Coin", "50 Coin / hari"):
            self.assertIn(snippet, html_cap)

        # Coin mode custom rate + large exact integer ceil (zero float error)
        ok, msg, big = work_portal.calculate_work_goal_plan(
            "coin", 0, target_coin_raw=99_999_999, daily_rate_raw=3, economy_config=base_cfg,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(big["days_needed"], 33_333_333)
        self.assertFalse(big["used_auto_rate"])

        ok, msg, big2 = work_portal.calculate_work_goal_plan(
            "coin", 0, target_coin_raw=100_000_000, daily_rate_raw=3, economy_config=base_cfg,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(big2["days_needed"], 33_333_334)

        # Rank mode levels 2..6 auto XP (4*25 + 4*35 + 4*30 + 2*35 = 430 XP/hari)
        expected_xp = {2: 150, 3: 400, 4: 800, 5: 1400, 6: 2300}
        for level, req_xp in expected_xp.items():
            with self.subTest(level=level):
                ok, msg, r_res = work_portal.calculate_work_goal_plan(
                    "rank", 0, target_level_raw=level, daily_rate_raw=None, economy_config=base_cfg,
                )
                self.assertTrue(ok, msg)
                self.assertEqual(r_res["target_value"], req_xp)
                self.assertEqual(r_res["daily_rate"], 430)
                self.assertEqual(r_res["days_needed"], (req_xp + 429) // 430)
                self.assertEqual(r_res["current_rank"]["level"], 1)

        # Already reached (== and > target)
        for cur, exp_surplus in ((500, 0), (650, 150)):
            ok, msg, done = work_portal.calculate_work_goal_plan(
                "coin", cur, target_coin_raw=500, daily_rate_raw="", economy_config=base_cfg,
            )
            self.assertTrue(ok, msg)
            self.assertTrue(done["already_reached"])
            self.assertEqual(done["shortfall"], 0)
            self.assertEqual(done["surplus"], exp_surplus)
            self.assertEqual(done["days_needed"], 0)
            rendered = work_portal._render_sim_goal_plan_html(ok, msg, done)
            self.assertIn("Target sudah tercapai!", rendered)
            self.assertIn("width: 100.0%;", rendered)

        # Explicit invalid daily rate fails closed EVEN when already reached
        for bad_rate in (0, -10, True, 1.5, "abc", float("nan"), float("inf"), 10**12):
            with self.subTest(bad_rate=bad_rate):
                ok, _, res_bad = work_portal.calculate_work_goal_plan(
                    "coin", 600, target_coin_raw=500, daily_rate_raw=bad_rate, economy_config=base_cfg,
                )
                self.assertFalse(ok)
                self.assertIsNone(res_bad)

        # Invalid modes, levels, targets, currents
        self.assertFalse(work_portal.calculate_work_goal_plan("bogus", 0, 100, economy_config=base_cfg)[0])
        for bad_level in (0, 1, 7, -2, True, 2.5, ""):
            self.assertFalse(
                work_portal.calculate_work_goal_plan("rank", 0, target_level_raw=bad_level, economy_config=base_cfg)[0]
            )
        for bad_target in (0, -1, True, 10.5, float("nan"), float("inf"), "", 10**12):
            self.assertFalse(
                work_portal.calculate_work_goal_plan("coin", 0, target_coin_raw=bad_target, economy_config=base_cfg)[0]
            )
        for bad_current in (-1, False, 5.5, float("nan"), float("inf"), "xyz", 10**12):
            self.assertFalse(
                work_portal.calculate_work_goal_plan("coin", bad_current, target_coin_raw=100, economy_config=base_cfg)[0]
            )

    def test_office_payroll_simulator_default_custom_and_invalid_inputs(self) -> None:
        default_cfg = work_office_service.DEFAULT_OFFICE_CONFIG

        # All 7 default tiers & accuracy 0..3 match _calculate_payroll_estimate exactly
        for tier_id, tier_cfg in default_cfg["tiers"].items():
            for acc in (0, 1, 2, 3):
                with self.subTest(tier_id=tier_id, acc=acc):
                    ok, msg, res = work_portal.calculate_office_payroll_simulation(
                        tier_id, acc, 5, daily_salary_raw="", office_config=default_cfg,
                    )
                    self.assertTrue(ok, msg)
                    expected = work_office_service._calculate_payroll_estimate(
                        base_salary_rp=tier_cfg["daily_salary_rp"],
                        correct_count=acc,
                        total_tasks=work_office_service.DAILY_SHIFT_TASK_COUNT,
                        max_accuracy_bonus_pct=default_cfg["max_accuracy_bonus_pct"],
                        payroll_tax_pct=default_cfg["payroll_tax_pct"],
                        pay_period_mode=default_cfg["pay_period_mode"],
                    )
                    self.assertEqual(res["per_shift"], expected)
                    self.assertTrue(res["used_default_salary"])
                    self.assertEqual(res["per_shift"]["base_salary_rp"] + res["per_shift"]["bonus_rp"], res["per_shift"]["gross_rp"])
                    self.assertEqual(res["per_shift"]["gross_rp"] - res["per_shift"]["tax_rp"], res["per_shift"]["net_rp"])
                    for field in ("base_salary_rp", "bonus_rp", "gross_rp", "tax_rp", "net_rp"):
                        self.assertEqual(res["totals"][field], expected[field] * 5)

        # Valid custom salary within tier range
        ok, msg, custom = work_portal.calculate_office_payroll_simulation(
            "junior_1", 2, 30, daily_salary_raw="100000", office_config=default_cfg,
        )
        self.assertTrue(ok, msg)
        self.assertFalse(custom["used_default_salary"])
        self.assertEqual(custom["daily_salary_rp"], 100_000)
        self.assertEqual(custom["shift_count"], 30)

        # Missing file falls back to deepcopy(DEFAULT_OFFICE_CONFIG)
        cfg_missing = work_office_service.get_office_config_readonly(data_folder=self.data_dir)
        self.assertEqual(cfg_missing, default_cfg)
        cfg_missing["payroll_tax_pct"] = 99
        self.assertEqual(work_office_service.DEFAULT_OFFICE_CONFIG["payroll_tax_pct"], 10)

        # Corrupted work_office.json falls back cleanly without creating lock
        office_path = self.data_dir / "work_office.json"
        office_path.write_text("{corrupt json", encoding="utf-8")
        cfg_corrupt = work_office_service.get_office_config_readonly(data_folder=self.data_dir)
        self.assertEqual(cfg_corrupt, default_cfg)
        self.assertFalse((self.data_dir / "work_office.json.lock").exists())

        # Valid custom work_office.json is respected by handler
        custom_store = copy.deepcopy(work_office_service._default_store())
        custom_store["config"]["payroll_tax_pct"] = 15
        custom_store["config"]["max_accuracy_bonus_pct"] = 30
        custom_store["config"]["tiers"]["junior_1"]["daily_salary_rp"] = 50_000
        office_path.write_text(json.dumps(custom_store), encoding="utf-8")
        html_out = work_portal.handle_sim_office_payroll("junior_1", 3, 2, "")
        # base 50.000, bonus 30% = 15.000, gross 65.000, tax 15% = 9.750, net = 55.250; x2 = 110.500
        for snippet in ("Rp 50.000", "Rp 15.000", "Rp 65.000", "Rp 9.750", "Rp 55.250", "Rp 110.500", "Pajak 15%"):
            self.assertIn(snippet, html_out)

        # Fail-closed validation
        self.assertFalse(work_portal.calculate_office_payroll_simulation("ghost_tier", 3, 1, office_config=default_cfg)[0])
        self.assertFalse(work_portal.calculate_office_payroll_simulation("junior_1", 3, 1, daily_salary_raw=34_999, office_config=default_cfg)[0])
        self.assertFalse(work_portal.calculate_office_payroll_simulation("junior_1", 3, 1, daily_salary_raw=165_001, office_config=default_cfg)[0])
        for bad_acc in (-1, 4, True, False, 1.5, float("nan"), ""):
            self.assertFalse(work_portal.calculate_office_payroll_simulation("junior_1", bad_acc, 1, office_config=default_cfg)[0])
        for bad_shift in (0, 31, -5, True, False, 1.5, float("nan"), float("inf"), ""):
            self.assertFalse(work_portal.calculate_office_payroll_simulation("junior_1", 2, bad_shift, office_config=default_cfg)[0])

    def test_100_percent_read_only_no_locks_or_files_created(self) -> None:
        self.assertEqual(list(self.data_dir.iterdir()), [])
        with (
            patch.object(work_portal, "get_work_settings", side_effect=AssertionError("get_work_settings forbidden")),
            patch.object(work_service, "get_work_settings", side_effect=AssertionError("get_work_settings forbidden")),
            patch.object(work_service, "get_worker_snapshot", side_effect=AssertionError("get_worker_snapshot forbidden")),
            patch.object(shop_service, "get_shop_snapshot", side_effect=AssertionError("get_shop_snapshot forbidden")),
            patch.object(shop_service, "preview_shop", side_effect=AssertionError("preview_shop forbidden")),
            patch.object(work_service, "_profile_state_lock", side_effect=AssertionError("_profile_state_lock forbidden")),
            patch.object(work_office_service, "get_office_config", side_effect=AssertionError("get_office_config forbidden")),
            patch.object(work_office_service, "get_process_file_lock", side_effect=AssertionError("get_process_file_lock forbidden")),
            patch.object(work_office_service, "write_json_atomic", side_effect=AssertionError("write_json_atomic forbidden")),
        ):
            cfg = work_office_service.get_office_config_readonly(data_folder=self.data_dir)
            self.assertEqual(cfg, work_office_service.DEFAULT_OFFICE_CONFIG)
            fx_html = work_portal.handle_sim_fx_estimate("topup", 10_000)
            self.assertIn("10 Coin", fx_html)
            goal_html = work_portal.handle_sim_goal_plan("coin", 0, 200, 2, "")
            self.assertIn("4 hari", goal_html)
            off_html = work_portal.handle_sim_office_payroll("junior_1", 3, 2, "")
            self.assertIn("Rp 75.600", off_html)
            work_portal.handle_sim_office_tier_change("hrd")
            work_portal.handle_sim_office_refresh("senior_1", 2, 5, "")

        self.assertEqual(list(self.data_dir.iterdir()), [])
        self.assertFalse((self.data_dir / "work_office.json").exists())
        self.assertFalse((self.data_dir / "work_office.json.lock").exists())

    def test_tab_placement_transition_output_count_and_no_transition_leak(self) -> None:
        tabs = work_portal.work_worker_view.children[-1]
        self.assertEqual([tab.label for tab in tabs.children], [
            "Slot Mini", "Balap Warna", "Pertahanan Benteng", "Menara Taktis",
            "Tugas Cepat", "Kurasi Prompt AI", "Kuis Kreatif",
            "Verifikasi Kode Batch", "Profil & Riwayat", "Shop", "Simulasi & Target",
        ])
        self.assertEqual(len(work_portal.transition_outputs), work_portal.TRANSITION_OUTPUT_COUNT)
        self.assertEqual(len({c._id for c in work_portal.transition_outputs}), work_portal.TRANSITION_OUTPUT_COUNT)

        # Pastikan tidak ada komponen simulator masuk ke transition_outputs / worker_outputs
        sim_tab = work_portal.worker_sim_tab
        sim_ids = {id(node) for node in _iter_components(sim_tab)}
        for group_name in ("transition_outputs", "worker_outputs", "monitoring_outputs"):
            for comp in getattr(work_portal, group_name):
                self.assertNotIn(id(comp), sim_ids, f"Simulator component leaked into {group_name}")

        # AST check memastikan tidak ada variabel sim_* / worker_sim_tab di daftar transition/worker outputs
        source = Path(work_portal.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in ("transition_outputs", "worker_outputs"):
                        names = [e.id for e in ast.walk(node.value) if isinstance(e, ast.Name)]
                        for n in names:
                            self.assertFalse(n.startswith("sim_"), n)
                            self.assertNotEqual(n, "worker_sim_tab")

    def test_goal_mode_change_toggles_only_the_form_fields(self) -> None:
        portal = work_portal
        demo = portal.work_demo
        radio = portal.sim_goal_mode_radio
        coin_fields = portal.sim_goal_coin_fields
        rank_fields = portal.sim_goal_rank_fields
        self.assertEqual(radio.value, "coin")
        self.assertIs(coin_fields.visible, True)
        self.assertIs(rank_fields.visible, False)
        for group, fields in (
            (coin_fields, {portal.sim_goal_current_coin_input, portal.sim_goal_target_coin_input, portal.sim_goal_daily_coin_input}),
            (rank_fields, {portal.sim_goal_current_xp_input, portal.sim_goal_target_level_dd, portal.sim_goal_daily_xp_input}),
        ):
            self.assertEqual({field for field in _iter_components(group) if field in fields}, fields)

        event, = (fn for fn in demo.fns.values() if fn.fn is portal.handle_sim_goal_mode_change)
        self.assertEqual(event.targets, [(radio._id, "change")])
        self.assertEqual(event.inputs, [radio])
        self.assertEqual(event.outputs, [coin_fields, rank_fields])
        self.assertTrue(set(event.outputs).isdisjoint(portal.transition_outputs))
        state = SessionState(demo)
        for mode, visibility in (("rank", (False, True)), ("coin", (True, False))):
            with self.subTest(mode=mode):
                result = asyncio.run(demo.process_api(event, [mode], state=state))
                self.assertEqual(result["data"], [
                    {"visible": visible, "__type__": "update"} for visible in visibility
                ])

        submit, = (fn for fn in demo.fns.values() if fn.fn is portal.handle_sim_goal_submit)
        for inputs, expected in (
            (["coin", 17, 517, "25", -1, 7, "invalid"], ("coin", 17, 517, None, "25")),
            (["rank", -1, 0, "invalid", 100, 3, "40"], ("rank", 100, None, 3, "40")),
        ):
            with self.subTest(mode=inputs[0]), patch.object(portal, "handle_sim_goal_plan", return_value="") as plan:
                asyncio.run(demo.process_api(submit, inputs, state=state))
                plan.assert_called_once_with(*expected)

    def test_theme_3d4_slot_prefs_html_escaping_and_no_hardcoded_inline_colors(self) -> None:
        # Kontrak suara & aksen kabinet tetap utuh
        self.assertIn('const SOUND_KEY = "celeste_work_slot_sound";', work_portal.WORK_JS)
        settings = {**work_portal._init_settings, "slot_custom_accent": "#50a1cc"}
        cab_html = work_portal._render_slot_machine_html(settings, is_preview=False)
        self.assertIn('style="--cw-cab-accent: #50a1cc;"', cab_html)

        # CSS lokal terpasang via css_template pada ketiga komponen HTML simulator
        for comp in (
            work_portal.sim_fx_result_html,
            work_portal.sim_goal_result_html,
            work_portal.sim_office_result_html,
        ):
            self.assertIn(work_portal._WORK_SIM_CSS, comp.css_template or "")

        css = work_portal._WORK_SIM_CSS
        self.assertIn("--ci-", css)
        self.assertIn("font-variant-numeric: tabular-nums", css)
        self.assertIn("@media (max-width: 900px)", css)
        self.assertNotIn("data:image/svg+xml", css)
        self.assertNotIn("clip-path", css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(", css))

        # Escaping XSS ketat & nol warna inline hardcoded pada seluruh output HTML simulator
        xss = '<script>alert("xss")</script>'
        fx_err = work_portal._render_sim_fx_estimate_html(False, xss, None)
        goal_err = work_portal._render_sim_goal_plan_html(False, xss, None)
        off_err = work_portal._render_sim_office_payroll_html(False, xss, None)
        for sample in (fx_err, goal_err, off_err):
            self.assertNotIn("<script>", sample)
            self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", sample)

        ok_fx, msg_fx, est = shop_service.quote_shop_policy_estimate(
            "topup", 12_500, {**_base_economy_payload(), "topup_spread_pct": 2, "policy_version": 3, "daily_cashout_cap_coin": 500},
        )
        self.assertTrue(ok_fx)
        est["rule_notes"].append(xss)
        ok_g, msg_g, g_res = work_portal.calculate_work_goal_plan("rank", 100, target_level_raw=3, economy_config=_base_economy_payload())
        self.assertTrue(ok_g)
        ok_o, msg_o, o_res = work_portal.calculate_office_payroll_simulation("junior_1", 2, 4, office_config=work_office_service.DEFAULT_OFFICE_CONFIG)
        self.assertTrue(ok_o)
        o_res["tier_label"] = xss

        samples = [
            work_portal._render_sim_fx_placeholder_html(),
            work_portal._render_sim_goal_placeholder_html(),
            work_portal._render_sim_office_placeholder_html(),
            work_portal._render_sim_fx_estimate_html(ok_fx, msg_fx, est),
            work_portal._render_sim_goal_plan_html(ok_g, msg_g, g_res),
            work_portal._render_sim_office_payroll_html(ok_o, msg_o, o_res),
            fx_err,
            goal_err,
            off_err,
        ]
        for sample in samples:
            self.assertNotIn("<script>", sample)
            self.assertIsNone(_INLINE_COLOR_RE.search(sample), f"Unexpected inline color: {sample}")


if __name__ == "__main__":
    unittest.main()
