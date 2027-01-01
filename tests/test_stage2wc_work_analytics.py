"""Isolated unit tests for Tahap 2W-C: Worker Personal Analytics & Admin Macro Economy Trend in /work."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import date, timedelta
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import work_coin_pool
import work_economy_history
import work_service

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


_INLINE_COLOR_OR_STYLE_RE = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|\bcolor\s*:|\bbackground(?:-color)?\s*:|\bstyle\s*=",
    re.IGNORECASE,
)
_HARDCODED_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(", re.IGNORECASE)


def _base_economy_payload() -> dict:
    return {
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


def _make_history_records(count: int, *, start: date = date(2026, 10, 1)) -> list:
    records = []
    risks = ("Rendah", "Moderat", "Tinggi", "Kritis")
    for idx in range(count):
        day = start + timedelta(days=idx)
        supply = 100 + idx * 5
        liab = supply * 1000
        treasury = 50_000 + idx * 2000
        cov = round(100.0 * treasury / liab, 2) if liab > 0 else None
        records.append({
            "date": day.isoformat(),
            "updated_at": f"{day.isoformat()}T12:00:00+00:00",
            "formula_version": 1,
            "policy_version": 1,
            "idr_per_coin": 1000,
            "treasury_rp": treasury,
            "coin_supply": supply,
            "liability_rp": liab,
            "coverage_ratio_pct": cov,
            "risk_level": risks[idx % len(risks)],
        })
    return records


class Stage2WCWorkAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        work_service._read_base_economy.cache_clear()
        work_service._read_economy_override.cache_clear()
        self.addCleanup(work_service._read_base_economy.cache_clear)
        self.addCleanup(work_service._read_economy_override.cache_clear)

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.data_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wc-data-")))
        self.users_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wc-users-")))
        self.cfg_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wc-cfg-")))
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
                _sync_to_dev_vault=lambda *_a, **_kw: None,
            )
        )
        self.stack.enter_context(
            patch.object(bank_service, "is_bank_gateway_available", return_value=True)
        )
        self.card_info = {
            "bank_username": "alice",
            "holder_name": "Alice Worker",
            "account_number": "1000000001",
            "card_last4": "4321",
            "card_fingerprint": "fp-alice-2wc",
        }
        self.stack.enter_context(
            patch.object(
                work_service,
                "gateway_verify_debit_card",
                return_value=(True, "ok", self.card_info),
            )
        )
        self.stack.enter_context(
            patch.object(
                work_service,
                "gateway_check_card_binding",
                return_value=(True, "", self.card_info),
            )
        )

        # The portal opens its browser-state lock during import.
        global work_portal
        import work_portal

    def _create_worker_and_admin(self) -> tuple[str, str]:
        ok_a, msg_a, admin_tok = work_service.setup_first_work_admin("adm2wc", "secret123", "secret123")
        self.assertTrue(ok_a, msg_a)
        ok_w, msg_w, worker_tok = work_service.login_worker_with_card("9999111122224321", "12/29", "123")
        self.assertTrue(ok_w, msg_w)
        return worker_tok, admin_tok

    def test_snapshot_exposes_slot_totals_defaults_and_net_win_loss(self) -> None:
        worker_tok, admin_tok = self._create_worker_and_admin()

        # Default 0 pada profil baru
        ok, err, snap0 = work_service.get_worker_snapshot(worker_tok)
        self.assertTrue(ok, err)
        self.assertIn("slot_bet_total_coin", snap0)
        self.assertIn("slot_payout_total_coin", snap0)
        self.assertEqual(snap0["slot_bet_total_coin"], 0)
        self.assertEqual(snap0["slot_payout_total_coin"], 0)

        # Legacy profil tanpa kedua field tetap default 0 di get_worker_snapshot()
        profiles_path = self.data_dir / "work_profiles.json"
        store = json.loads(profiles_path.read_text(encoding="utf-8"))
        store["profiles"]["alice"].pop("slot_bet_total_coin", None)
        store["profiles"]["alice"].pop("slot_payout_total_coin", None)
        profiles_path.write_text(json.dumps(store), encoding="utf-8")

        ok, err, snap_legacy = work_service.get_worker_snapshot(worker_tok)
        self.assertTrue(ok, err)
        self.assertEqual(snap_legacy["slot_bet_total_coin"], 0)
        self.assertEqual(snap_legacy["slot_payout_total_coin"], 0)

        # Kembalikan field skema v2 sebelum menjalankan putaran Slot Mini
        store["profiles"]["alice"]["slot_bet_total_coin"] = 0
        store["profiles"]["alice"]["slot_payout_total_coin"] = 0
        profiles_path.write_text(json.dumps(store), encoding="utf-8")

        # Jalankan 1 tugas cepat & 2 spin Slot Mini (1 kalah, 1 double menang)
        ok_j, msg_j, _ = work_service.claim_quick_job(worker_tok, "review_prompt")
        self.assertTrue(ok_j, msg_j)
        work_coin_pool.admin_adjust_work_coin_pool(
            admin_tok, 1_000, "Seed kas uji 2W-C", "seed-2wc-slot", data_folder=self.data_dir,
        )
        with patch.object(work_service, "_draw_slot_round", return_value=("miss", [0, 4, 9])):
            ok_s1, msg_s1, r1 = work_service.spin_mini_slot(worker_tok, mode="coin", bet_amount_coin=2)
        self.assertTrue(ok_s1, msg_s1)
        self.assertEqual(r1["payout_coin"], 0)

        with patch.object(work_service, "_draw_slot_round", return_value=("double", [3, 3, 8])):
            ok_s2, msg_s2, r2 = work_service.spin_mini_slot(worker_tok, mode="coin", bet_amount_coin=5)
        self.assertTrue(ok_s2, msg_s2)
        self.assertEqual(r2["payout_coin"], 10)  # default double mult = 2x

        ok, err, snap = work_service.get_worker_snapshot(worker_tok)
        self.assertTrue(ok, err)
        self.assertEqual(snap["slot_bet_total_coin"], 7)
        self.assertEqual(snap["slot_payout_total_coin"], 10)
        self.assertEqual(snap["slot_spins"], 2)
        self.assertEqual(snap["quick_completed"], 1)

        summary = work_portal.compute_worker_analytics_summary(snap)
        self.assertEqual(summary["slot_bet_total_coin"], 7)
        self.assertEqual(summary["slot_payout_total_coin"], 10)
        self.assertIs(type(summary["slot_net_coin"]), int)
        self.assertEqual(summary["slot_net_coin"], 3)
        self.assertEqual(summary["total_missions_completed"], 1)

        perf_html = work_portal._render_worker_performance_html(snap)
        for expected in (
            "Tugas Cepat", "Kurasi Prompt AI", "Kuis Kreatif", "Verifikasi Kode Batch",
            "Total Spin", "Jackpot", "Total Taruhan", "Total Hadiah", "Net Win/Loss",
            "7 Coin", "10 Coin", "+3 Coin", "Total Misi: 1",
        ):
            self.assertIn(expected, perf_html)

    def test_worker_coin_flow_chronological_tie_break_and_edge_cases(self) -> None:
        # Tie-breaking saat timestamp identik (recent_activity disimpan newest-first)
        same_ts = "2026-12-28T10:00:00"
        activities = [
            {"time": same_ts, "category": "Slot Mini", "title": "Spin 2", "net_coin": -5},  # newest (idx 0)
            {"time": same_ts, "category": "Kurasi", "title": "Curate", "net_coin": 10},    # middle (idx 1)
            {"time": same_ts, "category": "Tugas Cepat", "title": "Job", "net_coin": 2},   # oldest (idx 2)
        ]
        series = work_portal.build_worker_coin_flow_series(activities)
        self.assertEqual(series["valid_count"], 3)
        self.assertEqual([p["net_coin"] for p in series["points"]], [2, 10, -5])
        self.assertEqual([p["cumulative_coin"] for p in series["points"]], [2, 12, 7])
        self.assertEqual(series["total_net_coin"], 7)
        self.assertEqual(series["total_inflow_coin"], 12)
        self.assertEqual(series["total_outflow_coin"], 5)

        # Timestamp campuran naive/aware/'Z' dan batas 30 aktivitas
        mixed = [
            {"time": "2026-12-28T10:00:00Z", "category": "A", "net_coin": 4},
            {"time": "2026-12-28T08:00:00", "category": "B", "net_coin": 3},
            {"time": "2026-12-27T23:00:00+07:00", "category": "C", "net_coin": 1},
        ]
        s_mixed = work_portal.build_worker_coin_flow_series(mixed)
        self.assertEqual([p["category"] for p in s_mixed["points"]], ["C", "B", "A"])

        many = [{"time": f"2026-12-28T10:{i % 60:02d}:00", "category": "X", "net_coin": 1} for i in range(45)]
        self.assertEqual(work_portal.build_worker_coin_flow_series(many, max_items=30)["valid_count"], 30)

        # 0 aktivitas / None / non-list / seluruh invalid -> empty state tanpa <svg>
        for bad in ([], None, "not-a-list", ["bad", {}, {"net_coin": True}, {"net_coin": 1.5}, {"net_coin": "3"}]):
            with self.subTest(bad=bad):
                out = work_portal._render_worker_coin_flow_html({"recent_activity": bad})
                self.assertIn("Belum ada aktivitas Coin", out)
                self.assertNotIn("<svg", out)

        # 1 aktivitas -> tanpa ZeroDivisionError
        single_html = work_portal._render_worker_coin_flow_html({
            "recent_activity": [{"time": "2026-12-28T09:00:00", "category": "Tugas Cepat", "net_coin": 5}],
        })
        self.assertIn("<svg", single_html)
        self.assertIn("cw-flow-line-single", single_html)
        self.assertIn("Surplus +5 Coin", single_html)

        # Semua nilai 0 / konstan -> garis datar tanpa ZeroDivisionError
        zero_html = work_portal._render_worker_coin_flow_html({
            "recent_activity": [
                {"time": "2026-12-28T09:01:00", "category": "Slot Mini", "net_coin": 0},
                {"time": "2026-12-28T09:00:00", "category": "Slot Mini", "net_coin": 0},
            ],
        })
        self.assertIn("<svg", zero_html)
        self.assertIn("cw-flow-flat", zero_html)
        self.assertIn("Imbang (0 Coin)", zero_html)

        # Melintasi nol -> garis nol tampil
        cross_html = work_portal._render_worker_coin_flow_html({
            "recent_activity": [
                {"time": "2026-12-28T09:02:00", "category": "Slot Mini", "net_coin": -15},
                {"time": "2026-12-28T09:01:00", "category": "Kurasi", "net_coin": 5},
            ],
        })
        self.assertIn("cw-flow-zero-line", cross_html)
        self.assertIn("Defisit -10 Coin", cross_html)

    def test_badge_quantitative_progress_all_8_badges_and_edge_cases(self) -> None:
        snap = {
            "quick_completed": 1,
            "curate_completed": 2,
            "quiz_completed": 3,
            "batch_completed": 4,
            "slot_spins": 6,
            "slot_jackpots": 0,
            "streak_days": 2,
            "rank": {"level": 3, "title": "Creative Specialist"},
            "badges": [
                {**badge, "unlocked": badge["id"] == "first_paycheck"}
                for badge in work_service.BADGE_CATALOG
            ],
        }
        expected = {
            "first_paycheck": ("1/1 Aktivitas", 100.0),
            "curate_pro": ("2/5 Kurasi", 40.0),
            "quiz_whiz": ("3/5 Kuis", 60.0),
            "batch_sniper": ("4/5 Batch", 80.0),
            "slot_enthusiast": ("6/10 Spin", 60.0),
            "jackpot_hunter": ("0/1 Jackpot", 0.0),
            "streak_3": ("2/3 Hari Streak", 66.6),
            "senior_rank": ("3/4 Level", 75.0),
        }
        self.assertEqual(len(work_service.BADGE_CATALOG), 8)
        for bid, (label, pct) in expected.items():
            with self.subTest(badge_id=bid):
                prog = work_portal.compute_badge_progress(bid, snap, unlocked=(bid == "first_paycheck"))
                self.assertIsNotNone(prog)
                self.assertEqual(prog["label"], label)
                self.assertEqual(prog["pct"], pct)

        badges_html = work_portal._render_badges_html(snap)
        self.assertIn("Terbuka: 1 / 8 Lencana", badges_html)
        self.assertEqual(badges_html.count('role="progressbar"'), 8)
        self.assertIn("Tercapai · 1/1 Aktivitas", badges_html)
        for bid, (label, _pct) in expected.items():
            if bid != "first_paycheck":
                self.assertIn(label, badges_html)

        # Edge cases: melebihi target, badge id tak dikenal, field hilang/non-int
        self.assertIsNone(work_portal.compute_badge_progress("unknown_badge", snap))
        over = work_portal.compute_badge_progress("curate_pro", {"curate_completed": 99}, unlocked=False)
        self.assertEqual(over["label"], "5/5 Kurasi")
        self.assertEqual(over["pct"], 100.0)
        bad_snap = work_portal.compute_badge_progress(
            "senior_rank", {"rank": {"level": True}, "streak_days": "3"}, unlocked=False,
        )
        self.assertEqual(bad_snap["label"], "1/4 Level")

    def test_admin_macro_economy_trend_states_and_windowing(self) -> None:
        # [] -> empty state tanpa <svg>
        h_empty = work_portal._render_admin_economy_trend_html([])
        self.assertIn("Belum ada snapshot riwayat ekonomi harian", h_empty)
        self.assertNotIn("<svg", h_empty)

        # None / corrupt -> fallback tanpa <svg>
        for bad in (None, "invalid", [{"bad": 1}]):
            with self.subTest(bad=bad):
                h_corrupt = work_portal._render_admin_economy_trend_html(bad)
                self.assertIn("tidak tersedia atau rusak", h_corrupt)
                self.assertNotIn("<svg", h_corrupt)

        # 1 record -> tanpa ZeroDivisionError
        h_one = work_portal._render_admin_economy_trend_html(_make_history_records(1))
        self.assertIn("cw-macro-line-single", h_one)
        self.assertIn("1 hari snapshot · Read-Only", h_one)

        # Nilai konstan & coverage_ratio_pct = None (semua None) -> diamond N/A tanpa ZeroDivisionError
        all_none = [
            {
                "date": f"2026-12-0{i}",
                "coin_supply": 0,
                "liability_rp": 0,
                "coverage_ratio_pct": None,
                "risk_level": "Rendah",
                "idr_per_coin": 1000,
                "treasury_rp": 50_000,
            }
            for i in (1, 2, 3)
        ]
        h_none = work_portal._render_admin_economy_trend_html(all_none)
        self.assertIn("cw-macro-na-marker", h_none)
        self.assertIn("N/A (Liabilitas 0)", h_none)
        self.assertIn("cw-macro-flat", h_none)

        # Campuran valid & None (garis cakupan terputus)
        mixed = _make_history_records(4)
        mixed[1]["liability_rp"] = 0
        mixed[1]["coverage_ratio_pct"] = None
        h_mixed = work_portal._render_admin_economy_trend_html(mixed)
        self.assertIn("cw-macro-na-marker", h_mixed)
        self.assertIn("cw-macro-cov-line", h_mixed)

        # 45 record -> default 30 hari terakhir + <details> seluruh 45 hari tersimpan
        rec_45 = _make_history_records(45)
        h_45 = work_portal._render_admin_economy_trend_html(rec_45)
        self.assertIn("30 hari terakhir dari 45 tersimpan · Read-Only", h_45)
        self.assertIn("Lihat seluruh riwayat tersimpan (45 hari, maks. 365 hari)", h_45)

        # Direct days=None / 365 pada > 365 record dipangkas ke 365 hari
        rec_380 = _make_history_records(380, start=date(2025, 11, 1))
        s_380 = work_portal.build_work_economy_trend_series(rec_380, days=None)
        self.assertEqual(s_380["total_available"], 365)
        self.assertEqual(s_380["shown_count"], 365)

    def test_zero_locks_and_zero_file_writes_for_analytics_and_macro_helpers(self) -> None:
        empty_dir = self.data_dir / "empty_ro"
        empty_dir.mkdir()
        snap = {
            "quick_completed": 1, "curate_completed": 2, "quiz_completed": 3, "batch_completed": 4,
            "slot_spins": 5, "slot_jackpots": 1, "slot_bet_total_coin": 12, "slot_payout_total_coin": 20,
            "streak_days": 2, "rank": {"level": 2, "title": "Junior Creator"},
            "badges": [{**b, "unlocked": False} for b in work_service.BADGE_CATALOG],
            "recent_activity": [{"time": "2026-12-28T09:00:00", "category": "Kurasi", "net_coin": 5}],
        }
        with (
            patch.object(work_service, "_profile_state_lock", side_effect=AssertionError("profile lock forbidden")),
            patch.object(work_service, "_work_lock", side_effect=AssertionError("work lock forbidden")),
            patch.object(work_economy_history, "get_process_file_lock", side_effect=AssertionError("history lock forbidden")),
            patch.object(work_economy_history, "write_json_atomic", side_effect=AssertionError("history write forbidden")),
            patch.object(work_economy_history, "upsert_work_economy_snapshot", side_effect=AssertionError("history upsert forbidden")),
        ):
            work_portal.compute_worker_analytics_summary(snap)
            work_portal._render_worker_performance_html(snap)
            work_portal._render_worker_coin_flow_html(snap)
            work_portal._render_badges_html(snap)
            history = work_portal._load_work_economy_history_readonly(str(empty_dir))
            self.assertEqual(history, [])
            rendered_macro = work_portal._render_admin_economy_trend_html(history)
            self.assertIn("Belum ada snapshot", rendered_macro)

        self.assertEqual(list(empty_dir.iterdir()), [])
        self.assertFalse((self.data_dir / "work_economy_history.json").exists())
        self.assertFalse((self.data_dir / "work_economy_history.json.lock").exists())

    def test_theme_3d4_contracts_html_escaping_and_no_hardcoded_inline_colors(self) -> None:
        # Kontrak jumlah output transisi, 8 tab pekerja, suara, & aksen kabinet utuh
        self.assertEqual(len(work_portal.transition_outputs), work_portal.TRANSITION_OUTPUT_COUNT)
        self.assertEqual(len({c._id for c in work_portal.transition_outputs}), work_portal.TRANSITION_OUTPUT_COUNT)
        tabs = work_portal.work_worker_view.children[-1]
        self.assertEqual([tab.label for tab in tabs.children], [
            "Slot Mini", "Balap Warna", "Pertahanan Benteng", "Menara Taktis",
            "Tugas Cepat", "Kurasi Prompt AI", "Kuis Kreatif",
            "Verifikasi Kode Batch", "Profil & Riwayat", "Shop", "Simulasi & Target",
        ])
        self.assertIn('const SOUND_KEY = "celeste_work_slot_sound";', work_portal.WORK_JS)
        cab = work_portal._render_slot_machine_html({**work_portal._init_settings, "slot_custom_accent": "#50a1cc"})
        self.assertIn('style="--cw-cab-accent: #50a1cc;"', cab)

        # css_template terpasang pada ketiga slot HTML existing
        self.assertIn(work_portal._WORK_ANALYTICS_CSS, work_portal.work_quotas_html.css_template or "")
        self.assertIn(work_portal._WORK_ANALYTICS_CSS, work_portal.work_badges_html.css_template or "")
        self.assertIn(work_portal._WORK_MACRO_TREND_CSS, work_portal.work_admin_stats_html.css_template or "")

        for css_name in ("_WORK_ANALYTICS_CSS", "_WORK_MACRO_TREND_CSS"):
            css = getattr(work_portal, css_name)
            with self.subTest(css=css_name):
                self.assertIn("--ci-", css)
                self.assertIn("font-variant-numeric: tabular-nums", css)
                self.assertIn("@media (max-width: 900px)", css)
                self.assertIn("@media (max-width: 520px)", css)
                self.assertNotIn("data:image/svg+xml", css)
                self.assertNotIn("clip-path", css)
                self.assertIsNone(_HARDCODED_COLOR_RE.search(css), f"Hardcoded color in {css_name}")

        # Uji escaping XSS ketat & nol warna inline hardcoded / style="..."
        xss = '<script>alert("xss")</script>'
        xss_snap = {
            "quick_completed": 1, "curate_completed": 1, "quiz_completed": 1, "batch_completed": 1,
            "slot_spins": 2, "slot_jackpots": 0, "slot_bet_total_coin": 4, "slot_payout_total_coin": 1,
            "streak_days": 1, "rank": {"level": 1, "title": xss},
            "badges": [{"id": "curate_pro", "title": xss, "desc": xss, "unlocked": False}],
            "recent_activity": [
                {"time": "2026-12-28T09:00:00", "category": xss, "title": xss, "net_coin": -3},
                {"time": "2026-12-28T09:05:00", "category": xss, "title": xss, "net_coin": 8},
            ],
        }
        xss_records = _make_history_records(3)
        xss_records[-1]["risk_level"] = xss

        samples = [
            work_portal._render_worker_performance_html(xss_snap),
            work_portal._render_worker_coin_flow_html(xss_snap),
            work_portal._render_badges_html(xss_snap),
            work_portal._render_admin_economy_trend_html([]),
            work_portal._render_admin_economy_trend_html(None),
            work_portal._render_admin_economy_trend_html(xss_records),
        ]
        for sample in samples:
            self.assertNotIn("<script>", sample)
            self.assertNotIn("data:image/svg+xml", sample)
            self.assertNotIn("clip-path", sample)
            self.assertIsNone(_INLINE_COLOR_OR_STYLE_RE.search(sample), f"Unexpected inline color/style: {sample}")

        # Kontrak test_stage5d2_work_pool_ui: jangan memunculkan frasa terlarang di work_admin_stats_html
        adm_html = work_portal._render_admin_stats_html(
            {
                "stats": {
                    "worker_count": 1, "suspended_count": 0, "slot_net_house_coin": 0,
                    "total_slot_spins": 0, "total_slot_jackpots": 0,
                },
                "workers": [{"celeste_coin": 25, "earned_today_coin": 0}],
                "settings": work_portal._init_settings,
            },
            pool_snap={"available": False},
            economy_history=_make_history_records(2),
        )
        self.assertNotIn("Hasil Bersih Slot Mini", adm_html)
        self.assertIn("Tren Ekonomi Makro /work (Read-Only)", adm_html)


if __name__ == "__main__":
    unittest.main()
