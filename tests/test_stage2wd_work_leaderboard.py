"""Isolated unit tests for Tahap 2W-D: Read-Only & Privacy-Masked Worker Leaderboard in /work."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import work_service

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


_INLINE_COLOR_OR_STYLE_RE = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(|\bcolor\s*:|\bbackground(?:-color)?\s*:|\bstyle\s*=",
    re.IGNORECASE,
)
_HARDCODED_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\(", re.IGNORECASE)


def _make_profile(
    username: str,
    *,
    xp: int = 0,
    streak_days: int = 0,
    quick: int = 0,
    curate: int = 0,
    quiz: int = 0,
    batch: int = 0,
    suspended: bool = False,
    celeste_coin: int = 987654,
    total_reward_coin: int = 876543,
    account_number: str = "9001234567",
    holder_name: str = "Secret Full Name",
) -> dict:
    return {
        "bank_username": username,
        "xp": xp,
        "streak_days": streak_days,
        "quick_completed": quick,
        "curate_completed": curate,
        "quiz_completed": quiz,
        "batch_completed": batch,
        "suspended": suspended,
        "celeste_coin": celeste_coin,
        "total_reward_coin": total_reward_coin,
        "account_number": account_number,
        "holder_name": holder_name,
    }


def _tie_hash(uname: str) -> str:
    return hashlib.sha256(f"ci-lb:{uname}".encode("utf-8")).hexdigest()


class Stage2WDWorkLeaderboardTests(unittest.TestCase):
    def setUp(self) -> None:
        work_service._read_base_economy.cache_clear()
        work_service._read_economy_override.cache_clear()
        self.addCleanup(work_service._read_base_economy.cache_clear)
        self.addCleanup(work_service._read_economy_override.cache_clear)

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.data_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wd-data-")))
        self.users_dir = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-s2wd-users-")))
        self.profiles_path = self.data_dir / "work_profiles.json"
        self.sessions_path = self.data_dir / "work_sessions.json"

        self.stack.enter_context(patch_app_paths(self.data_dir, self.users_dir))
        self.stack.enter_context(patch_bank_paths(bank_service, self.data_dir))
        self.stack.enter_context(
            patch.multiple(
                work_service,
                DATA_FOLDER=str(self.data_dir),
                WORK_PROFILES_PATH=str(self.profiles_path),
                WORK_SETTINGS_PATH=str(self.data_dir / "work_settings.json"),
                WORK_USERS_PATH=str(self.data_dir / "work_users.json"),
                WORK_SESSIONS_PATH=str(self.sessions_path),
                WORK_SECRET_PATH=str(self.data_dir / ".work_browser_secret"),
                _sync_to_dev_vault=lambda *_a, **_kw: None,
            )
        )
        self.stack.enter_context(
            patch.object(bank_service, "is_bank_gateway_available", return_value=True)
        )

        # The portal opens its browser-state lock during import.
        global work_portal
        import work_portal

    def _write_profiles(self, profiles: dict) -> None:
        self.profiles_path.write_text(
            json.dumps({"version": 2, "profiles": profiles, "stats": {}, "audit_log": []}),
            encoding="utf-8",
        )

    def _write_sessions(self, sessions: dict, *, economy_version: int = work_service.ECONOMY_VERSION) -> None:
        self.sessions_path.write_text(
            json.dumps({"economy_version": economy_version, "sessions": sessions}),
            encoding="utf-8",
        )

    def test_ranking_tie_breaking_and_self_gap_all_metrics_over_top_10(self) -> None:
        # 14 pekerja aktif + 2 pekerja suspended; alice berada di luar Top-10 untuk XP
        profiles = {}
        for i in range(1, 13):
            name = f"worker_{i:02d}_secret"
            profiles[name] = _make_profile(
                name,
                xp=100 * i,
                streak_days=i,
                quick=i,
                curate=1,
                quiz=0,
                batch=0,
            )
        # Tie pada XP=500 antara tie_alpha dan tie_beta dengan missions berbeda
        profiles["tie_alpha"] = _make_profile("tie_alpha", xp=500, streak_days=2, quick=10, curate=2)
        profiles["tie_beta"] = _make_profile("tie_beta", xp=500, streak_days=2, quick=1, curate=1)
        # Tie penuh antara exact_one dan exact_two untuk memastikan tie-break hash deterministik
        profiles["exact_one"] = _make_profile("exact_one", xp=900, streak_days=9, quick=9, curate=1)
        profiles["exact_two"] = _make_profile("exact_two", xp=900, streak_days=9, quick=9, curate=1)
        # Self berada di rank rendah untuk XP, tapi tinggi untuk streak & missions
        profiles["self_worker"] = _make_profile(
            "self_worker", xp=50, streak_days=30, quick=20, curate=20, quiz=10, batch=5,
        )
        # Akun suspended harus dikecualikan walau metrik tertinggi
        profiles["banned_king"] = _make_profile(
            "banned_king", xp=99999, streak_days=999, quick=999, suspended=True,
        )
        self._write_profiles(profiles)

        # Metric: xp (self berada di luar Top-10)
        b_xp = work_service.get_worker_leaderboard_readonly("self_worker", metric="xp", limit=10)
        self.assertEqual(b_xp["metric"], "xp")
        self.assertFalse(b_xp["metric_fallback"])
        self.assertEqual(b_xp["total_ranked_workers"], 17)
        self.assertEqual(len(b_xp["entries"]), 10)
        self.assertEqual(b_xp["self_rank"], 17)
        self.assertEqual(b_xp["self_value"], 50)
        self.assertEqual(b_xp["gap_to_next_rank"], 50)  # ke worker_01_secret (xp=100)
        self.assertEqual(b_xp["entries"][0]["value"], 1200)
        # Tie pada XP=900: urutan deterministik berdasarkan tie_hash
        expected_900_first = "exact_one" if _tie_hash("exact_one") > _tie_hash("exact_two") else "exact_two"
        entry_900 = [e for e in b_xp["entries"] if e["value"] == 900]
        self.assertEqual(len(entry_900), 3)  # worker_09_secret, exact_one, exact_two
        # worker_09_secret (missions=10) == exact_* (missions=10); cek urutan deterministik
        tie_900_names = sorted(
            ("worker_09_secret", "exact_one", "exact_two"),
            key=lambda n: (900, 900, 10, 9, _tie_hash(n)),
            reverse=True,
        )
        self.assertEqual(
            [e["masked_label"] for e in entry_900],
            [work_service._mask_worker_label(n) for n in tie_900_names],
        )
        self.assertIn(work_service._mask_worker_label(expected_900_first), [e["masked_label"] for e in entry_900])

        # Metric: streak (self #1)
        b_streak = work_service.get_worker_leaderboard_readonly("self_worker", metric="streak", limit=10)
        self.assertEqual(b_streak["self_rank"], 1)
        self.assertEqual(b_streak["self_value"], 30)
        self.assertEqual(b_streak["gap_to_next_rank"], 0)
        self.assertTrue(b_streak["entries"][0]["is_self"])
        self.assertEqual(b_streak["entries"][0]["label"], "Anda")

        # Metric: missions (self #1, 55 misi)
        b_mis = work_service.get_worker_leaderboard_readonly("self_worker", metric="missions", limit=10)
        self.assertEqual(b_mis["self_rank"], 1)
        self.assertEqual(b_mis["self_value"], 55)
        self.assertEqual(b_mis["gap_to_next_rank"], 0)

        # Tie-break XP=500 -> tie_alpha (12 misi) di atas tie_beta (2 misi)
        b_all = work_service.get_worker_leaderboard_readonly("tie_beta", metric="xp", limit=20)
        pos_alpha = next(e["rank"] for e in b_all["entries"] if not e["is_self"] and e["value"] == 500 and e["missions_total"] == 12)
        pos_beta = next(e["rank"] for e in b_all["entries"] if e["is_self"])
        self.assertLess(pos_alpha, pos_beta)

    def test_strict_privacy_no_usernames_no_financial_fields_and_suspended_excluded(self) -> None:
        secret_coin = 7654321
        secret_reward = 6543210
        secret_acct = "9988776655"
        secret_holder = "Budi Rahasia Banget"
        other_user = "alice_private_name"
        self_user = "charlie_logged_in"

        self._write_profiles({
            other_user: _make_profile(
                other_user,
                xp=800,
                streak_days=5,
                quick=4,
                celeste_coin=secret_coin,
                total_reward_coin=secret_reward,
                account_number=secret_acct,
                holder_name=secret_holder,
            ),
            self_user: _make_profile(self_user, xp=400, streak_days=3, quick=2),
            "suspended_victim": _make_profile("suspended_victim", xp=9999, suspended=True),
        })

        board = work_service.get_worker_leaderboard_readonly(self_user, metric="xp", limit=10)
        html_out = work_portal._render_worker_leaderboard_html(board)
        serialized = json.dumps(board)

        for forbidden_key in (
            "username", "bank_username", "celeste_coin", "total_reward_coin",
            "account_number", "card_last4", "holder_name",
        ):
            self.assertNotIn(forbidden_key, serialized)

        for secret_val in (
            other_user, self_user, "suspended_victim",
            str(secret_coin), str(secret_reward), secret_acct, secret_holder,
        ):
            self.assertNotIn(secret_val, serialized)
            self.assertNotIn(secret_val, html_out)

        self.assertEqual(board["total_ranked_workers"], 2)
        self.assertIn(work_service._mask_worker_label(other_user), html_out)
        self.assertIn("Anda", html_out)
        self.assertIn("cw-lb-row-self", html_out)

        # Pekerja aktif berstatus suspended -> tidak masuk peringkat & melihat pesan
        b_susp = work_service.get_worker_leaderboard_readonly("suspended_victim", metric="xp", limit=10)
        self.assertTrue(b_susp["self_suspended"])
        self.assertIsNone(b_susp["self_rank"])
        h_susp = work_portal._render_worker_leaderboard_html(b_susp)
        self.assertIn("suspended", h_susp.lower())
        self.assertIn("Dikecualikan (Suspended)", h_susp)

    def test_edge_cases_missing_corrupt_single_short_names_and_invalid_metrics(self) -> None:
        # 1. File belum ada -> empty state tanpa error
        b_missing = work_service.get_worker_leaderboard_readonly("alice", metric="xp")
        self.assertFalse(b_missing["storage_error"])
        self.assertEqual(b_missing["total_ranked_workers"], 0)
        self.assertIn("Belum ada pekerja aktif", work_portal._render_worker_leaderboard_html(b_missing))

        # 2. File korup -> storage_error True
        self.profiles_path.write_text("{bad json", encoding="utf-8")
        b_corrupt = work_service.get_worker_leaderboard_readonly("alice", metric="xp")
        self.assertTrue(b_corrupt["storage_error"])
        self.assertIn("gagal dibaca atau rusak", work_portal._render_worker_leaderboard_html(b_corrupt))

        # 3. Skema tidak valid -> storage_error True
        self.profiles_path.write_text(json.dumps({"profiles": "not-a-dict"}), encoding="utf-8")
        self.assertTrue(work_service.get_worker_leaderboard_readonly("alice")["storage_error"])

        # 4. Masking username pendek (1, 2, 3+ karakter)
        self.assertEqual(work_service._mask_worker_label(""), "***")
        self.assertEqual(work_service._mask_worker_label("x"), "***")
        self.assertEqual(work_service._mask_worker_label("ab"), "a***")
        self.assertNotIn("ab", work_service._mask_worker_label("ab"))
        self.assertEqual(work_service._mask_worker_label("abc"), "a***c")

        # 5. Hanya 1 pekerja + field bool/negatif/str diabaikan aman menjadi 0
        self._write_profiles({
            "a": {
                "bank_username": "a", "xp": True, "streak_days": -5,
                "quick_completed": "9", "curate_completed": 1.5,
                "quiz_completed": 2, "batch_completed": None,
            },
        })
        b_one = work_service.get_worker_leaderboard_readonly("a", metric="missions", limit=0)
        self.assertEqual(b_one["limit"], 10)
        self.assertEqual(b_one["total_ranked_workers"], 1)
        self.assertEqual(b_one["self_rank"], 1)
        self.assertEqual(b_one["self_value"], 2)
        self.assertEqual(b_one["gap_to_next_rank"], 0)
        self.assertIn("Peringkat #1 (Tertinggi)", work_portal._render_worker_leaderboard_html(b_one))

        # 6. Metrik invalid (termasuk upaya membaca field finansial) -> fallback aman ke "xp"
        for bad_metric in ("celeste_coin", "total_reward_coin", "", None, 123):
            with self.subTest(bad_metric=bad_metric):
                b_bad = work_service.get_worker_leaderboard_readonly("a", metric=bad_metric)
                self.assertEqual(b_bad["metric"], "xp")
                self.assertTrue(b_bad["metric_fallback"])
                self.assertIn("fallback aman", work_portal._render_worker_leaderboard_html(b_bad))

        # 7. Resolusi sesi read-only
        future = (datetime.now() + timedelta(hours=2)).isoformat(timespec="seconds")
        past = (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")
        self._write_sessions({
            "WRKS-ok": {"role": "worker", "bank_username": "Alice ", "expires_at": future},
            "WRKS-exp": {"role": "worker", "bank_username": "bob", "expires_at": past},
            "WADM-adm": {"role": "work_admin", "username": "adm", "expires_at": future},
        })
        self.assertEqual(work_service.resolve_worker_username_readonly("WRKS-ok"), "alice")
        self.assertEqual(work_service.resolve_worker_username_readonly("WRKS-exp"), "")
        self.assertEqual(work_service.resolve_worker_username_readonly("WADM-adm"), "")
        self.assertEqual(work_service.resolve_worker_username_readonly(""), "")
        self._write_sessions({"WRKS-ok": {"role": "worker", "bank_username": "alice", "expires_at": future}}, economy_version=1)
        self.assertEqual(work_service.resolve_worker_username_readonly("WRKS-ok"), "")

    def test_zero_locks_zero_writes_and_empty_dir_untouched(self) -> None:
        empty_dir = self.data_dir / "empty_lb"
        empty_dir.mkdir()
        with (
            patch.object(work_service, "WORK_PROFILES_PATH", str(empty_dir / "work_profiles.json")),
            patch.object(work_service, "WORK_SESSIONS_PATH", str(empty_dir / "work_sessions.json")),
            patch.object(work_service, "_profile_state_lock", side_effect=AssertionError("profile lock forbidden")),
            patch.object(work_service, "_work_lock", side_effect=AssertionError("work lock forbidden")),
            patch.object(work_service, "_ensure_economy_v2_unlocked", side_effect=AssertionError("migration forbidden")),
            patch.object(work_service, "write_json_atomic", side_effect=AssertionError("write forbidden")),
            patch.object(work_service, "recover_shop_journal", side_effect=AssertionError("journal recovery forbidden")),
            patch.object(work_service, "gateway_check_card_binding", side_effect=AssertionError("gateway call forbidden")),
        ):
            self.assertEqual(work_service.resolve_worker_username_readonly("WRKS-any"), "")
            board = work_service.get_worker_leaderboard_readonly("", metric="xp", limit=10)
            self.assertEqual(board["total_ranked_workers"], 0)
            html_out = work_portal.handle_worker_leaderboard_refresh("WRKS-any", "xp")
            self.assertIn("Belum ada pekerja aktif", html_out)

        self.assertEqual(list(empty_dir.iterdir()), [])

    def test_theme_3d4_contracts_html_escaping_and_no_inline_colors(self) -> None:
        # Kontrak jumlah output transisi, 8 tab pekerja, suara, & aksen kabinet utuh
        self.assertEqual(len(work_portal.transition_outputs), work_portal.TRANSITION_OUTPUT_COUNT)
        self.assertEqual(len({c._id for c in work_portal.transition_outputs}), work_portal.TRANSITION_OUTPUT_COUNT)
        transition_ids = {c._id for c in work_portal.transition_outputs}
        for comp in (work_portal.lb_metric_radio, work_portal.lb_refresh_btn, work_portal.lb_result_html):
            self.assertNotIn(comp._id, transition_ids)

        tabs = work_portal.work_worker_view.children[-1]
        self.assertEqual([tab.label for tab in tabs.children], [
            "Slot Mini", "Balap Warna", "Pertahanan Benteng", "Menara Taktis",
            "Tugas Cepat", "Kurasi Prompt AI", "Kuis Kreatif",
            "Verifikasi Kode Batch", "Profil & Riwayat", "Shop", "Simulasi & Target",
        ])
        self.assertIn('const SOUND_KEY = "celeste_work_slot_sound";', work_portal.WORK_JS)
        cab = work_portal._render_slot_machine_html({**work_portal._init_settings, "slot_custom_accent": "#50a1cc"})
        self.assertIn('style="--cw-cab-accent: #50a1cc;"', cab)

        # css_template terpasang & mematuhi aturan tema 3D-4
        css = work_portal._WORK_LEADERBOARD_CSS
        self.assertIn(css, work_portal.lb_result_html.css_template or "")
        self.assertIn("--ci-", css)
        self.assertIn("font-variant-numeric: tabular-nums", css)
        self.assertIn("@media (max-width: 900px)", css)
        self.assertIn("@media (max-width: 520px)", css)
        self.assertNotIn("data:image/svg+xml", css)
        self.assertNotIn("clip-path", css)
        self.assertIsNone(_HARDCODED_COLOR_RE.search(css))

        # Uji escaping XSS ketat & nol warna inline hardcoded / style="..."
        xss = '<script>alert("xss")</script>'
        self._write_profiles({
            xss: _make_profile(xss, xp=500, streak_days=5, quick=3),
            "normal_user": _make_profile("normal_user", xp=200, streak_days=2, quick=1),
        })
        board = work_service.get_worker_leaderboard_readonly("normal_user", metric="xp")
        board["entries"][0]["rank_title"] = xss
        board["self_rank_title"] = xss

        for sample in (
            work_portal._render_leaderboard_placeholder_html(),
            work_portal._render_worker_leaderboard_html(board),
        ):
            self.assertNotIn("<script>", sample)
            self.assertNotIn("data:image/svg+xml", sample)
            self.assertNotIn("clip-path", sample)
            self.assertIsNone(_INLINE_COLOR_OR_STYLE_RE.search(sample), f"Unexpected inline color/style: {sample}")


if __name__ == "__main__":
    unittest.main()
