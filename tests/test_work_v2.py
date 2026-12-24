"""Synthetic coverage for the Celeste Coin backend and its disk contracts."""
import copy
import importlib
import itertools
import json
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import file_lock
from numeric_input import parse_whole_number


ROOT = Path(__file__).resolve().parents[1]
CARD = {
    "bank_username": "alice", "account_number": "1234", "holder_name": "ALICE",
    "card_last4": "1234", "card_expiry": "12/35", "card_fingerprint": "synthetic-fingerprint",
    "balance_rp": 100_000,
}
PASSWORD = "synthetic work password"
JOBS = ("review_prompt", "kurasi_gambar", "desain_mini", "shift_malam")
INVALID = (True, False, 1.5, "1.5", "NaN", float("nan"), "Infinity", float("inf"), "-Infinity", -float("inf"), -1)


class WorkV2Tests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="celeste-work-v2-")
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.config_path = self.data / "work_economy_v2.json"
        self.config_path.write_bytes((ROOT / self.config_path.name).read_bytes())
        bank = SimpleNamespace(
            WORK_JOBS=[
                {"id": job, "title": job, "desc": "Synthetic quick job", "badge": "TEST", "reward": 5000}
                for job in JOBS
            ],
            gateway_verify_debit_card=Mock(return_value=(True, "", CARD)),
            gateway_check_card_binding=Mock(return_value=(True, "", CARD)),
            gateway_credit_work_reward=Mock(side_effect=AssertionError("Bank settlement called")),
            gateway_execute_slot_wager=Mock(side_effect=AssertionError("Bank wager called")),
        )
        config = SimpleNamespace(DATA_FOLDER=str(self.data), USERS_FOLDER=str(self.data / "users"))
        modules = self.enter(patch.dict(sys.modules, {"config": config, "bank_service": bank}))
        modules.pop("work_service", None)
        modules.pop("dev_vault", None)
        self.work = importlib.import_module("work_service")
        self.enter(patch.object(self.work, "WORK_ECONOMY_CONFIG_PATH", str(self.config_path)))
        self.enter(patch.object(self.work, "_sync_to_dev_vault"))
        self.bank = bank
        self.profiles = self.data / "work_profiles.json"
        self.sessions = self.data / "work_sessions.json"
        self.now = 1000
        self.enter(patch.object(self.work, "time", SimpleNamespace(time=lambda: self.now)))

    def enter(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def check_ok(self, result):
        self.assertTrue(result[0], result[1])
        return result[2] if len(result) == 3 else None

    def worker(self):
        return self.check_ok(self.work.login_worker_with_card("9999000000001234", "12/35", "000"))

    def admin(self):
        return self.check_ok(self.work.setup_first_work_admin("work_admin", PASSWORD, PASSWORD))

    def profile(self):
        return self.read(self.profiles)["profiles"]["alice"]

    def legacy(self):
        self.write(self.profiles, {
            "version": 1,
            "profiles": {"alice": {
                "bank_username": "alice", "free_tickets": 42, "last_ticket_refill": "old",
                "earned_today_rp": 8000, "slot_spins_today": 13, "total_earned_rp": 50000,
                "celeste_coin": 999, "xp": 2400, "streak_days": 4, "quick_completed": 8,
            }},
            "stats": {"total_paid_rp": 50000, "total_slot_spins": 15}, "audit_log": [],
        })
        created = datetime.now().isoformat()
        self.write(self.sessions, {"session_epoch": 7, "sessions": {
            "WRKS-old": {"created_at": created, "role": "worker", "bank_username": "alice"},
            "WADM-old": {"created_at": created, "role": "work_admin", "username": "work_admin"},
        }})

    def test_config_strict_without_fallback_on_corruption(self):
        defaults = self.work.get_work_economy_config()
        self.assertEqual(defaults, self.work.DEFAULT_WORK_ECONOMY)
        self.config_path.unlink()
        self.assertEqual(self.work.get_work_economy_config(), defaults)
        for key, value in (
            *(("starter_coin", candidate) for candidate in INVALID),
            ("starter_coin", "25"), ("cashout_fee_pct", 101),
            ("economy_version", 1), ("daily_cap_coin", 0), ("tab_rules", {}),
            ("slot_mini", {"min_bet_coin": 0}), ("unknown", 1),
        ):
            with self.subTest(key=key, value=value):
                self.write(self.config_path, {**defaults, key: value})
                with self.assertLogs("work_service", level="ERROR") as records:
                    with self.assertRaisesRegex(self.work.WorkServiceError, "^Konfigurasi ekonomi Work Hub tidak valid[.]$"):
                        self.work.get_work_economy_config()
                self.assertNotIn(str(self.config_path), "\n".join(records.output))
        for contents in ("{", "[]", '{"economy_version":2,"economy_version":2}'):
            self.config_path.write_text(contents, encoding="utf-8")
            with self.assertLogs("work_service", level="ERROR"), self.assertRaises(self.work.WorkServiceError):
                self.work.get_work_economy_config()
        self.assertFalse(self.worker_result_without_config()[0])
        self.bank.gateway_verify_debit_card.assert_not_called()

    def worker_result_without_config(self):
        with self.assertLogs("work_service", level="ERROR"):
            return self.work.login_worker_with_card("9999000000001234", "12/35", "000")

    def test_whole_number_validation_at_slot_boundary(self):
        worker = self.worker()
        admin = self.admin()
        for value in (*INVALID, 0):
            with self.subTest(value=value):
                if type(value) is not int or value not in (0, -1):
                    with self.assertRaises(ValueError):
                        parse_whole_number(value)
                self.assertFalse(self.work.spin_mini_slot(worker, bet_amount_coin=value)[0])
                self.assertFalse(self.work.admin_add_bet_option(admin, value)[0])
                self.assertFalse(self.work.admin_add_multi_package(admin, value, 15)[0])
        self.assertFalse(self.work.spin_mini_slot(worker, bet_amount_coin=True)[0])
        self.assertEqual(parse_whole_number("9007199254740993"), 9007199254740993)
        self.assertEqual(self.profile()["celeste_coin"], 25)

    def test_migration_is_idempotent_and_preserves_vault_binding_and_bank(self):
        self.legacy()
        bank_file = self.data / "bank_ledger.json"
        app_file = self.data / "app_billing.json"
        untouched = {bank_file: b'{"accounts":{"alice":{"balance_rp":100000}}}', app_file: b'{"invoices":[]}'}
        for path, data in untouched.items():
            path.write_bytes(data)
        originals = {path: path.read_bytes() for path in (self.sessions, self.profiles)}
        self.assertIsNone(self.work.resolve_work_session("WRKS-old")[0])
        self.assertIsNone(self.work.resolve_work_session("WADM-old")[0])
        self.assertEqual(self.read(self.sessions)["session_epoch"], 8)
        self.assertEqual(self.read(self.sessions)["sessions"], {})
        for path, data in originals.items():
            self.assertEqual(Path(f"{path}.pre-v2.bak").read_bytes(), data)
        alice = self.profile()
        self.assertEqual(alice["celeste_coin"], 25)
        self.assertEqual(alice["bank_username"], "alice")
        self.assertEqual(alice["xp"], 2400)
        self.assertEqual(alice["streak_days"], 4)
        self.assertEqual(alice["daily"]["reward_coin"], 0)
        self.assertEqual(alice["daily"]["slot_spins"], 0)
        self.assertNotIn("free_tickets", alice)
        self.assertNotIn("earned_today_rp", alice)
        self.assertNotIn("total_paid_rp", self.read(self.profiles)["stats"])
        token = self.worker()
        self.check_ok(self.work.claim_quick_job(token, JOBS[0]))
        before = self.profiles.read_bytes()
        self.check_ok(self.work.migrate_work_economy())
        self.assertEqual(self.profiles.read_bytes(), before)
        self.assertEqual(self.profile()["celeste_coin"], 26)
        self.assertEqual(self.work.resolve_work_session(token)[0], "worker")
        self.bank.gateway_verify_debit_card.assert_called_once()
        self.bank.gateway_check_card_binding.assert_called_with("alice", CARD["card_fingerprint"])
        self.bank.gateway_check_card_binding.return_value = (False, "Kartu tidak lagi valid.", None)
        self.assertIsNone(self.work.resolve_work_session(token)[0])
        self.assertNotIn(token, self.read(self.sessions)["sessions"])
        audits = self.read(self.profiles)["audit_log"]
        self.assertEqual(sum(item["category"] == "WORK_V2_MIGRATION" for item in audits), 1)
        event = next(item for item in audits if item["category"] == "WORK_V2_SESSION_INVALIDATION")
        self.assertEqual(event["revoked_count"], 2)
        for path, data in untouched.items():
            self.assertEqual(path.read_bytes(), data)
        self.bank.gateway_credit_work_reward.assert_not_called()
        self.bank.gateway_execute_slot_wager.assert_not_called()

    def test_migration_retries_after_sessions_commit_with_original_backups(self):
        self.legacy()
        old_profiles = self.profiles.read_bytes()
        old_sessions = self.sessions.read_bytes()
        actual = file_lock.write_json_atomic

        def simulate_interruption(path, data):
            if path == str(self.profiles):
                raise OSError("synthetic private path")
            actual(path, data)

        with patch.object(self.work, "write_json_atomic", side_effect=simulate_interruption):
            with self.assertLogs("work_service", level="ERROR"):
                self.assertEqual(self.work.migrate_work_economy(), (False, "Work Hub sementara tidak tersedia."))
        self.assertEqual(self.read(self.sessions)["session_epoch"], 8)
        self.assertEqual(self.profiles.read_bytes(), old_profiles)
        self.check_ok(self.work.migrate_work_economy())
        self.assertEqual(self.profile()["celeste_coin"], 25)
        self.assertEqual(self.read(self.sessions)["session_epoch"], 8)
        self.assertEqual(Path(f"{self.sessions}.pre-v2.bak").read_bytes(), old_sessions)
        self.assertEqual(Path(f"{self.profiles}.pre-v2.bak").read_bytes(), old_profiles)

    def test_daily_tab_caps_skip_cooldown_batch_timing_and_no_multiplier(self):
        self.legacy()
        token = self.worker()
        admin = self.admin()
        self.assertFalse(self.work.update_work_settings(admin, {"event_multiplier": 1.5})[0])
        self.assertTrue(all(rank[3] == 1 for rank in self.work.CAREER_RANKS))
        self.assertEqual(self.work.get_work_settings()["event_multiplier"], 1)
        for refresh in (self.work.refresh_curate_challenge, self.work.refresh_quiz_challenge):
            for _ in range(2):
                self.check_ok(refresh(token))
            self.assertFalse(refresh(token)[0])

        totals = []
        with patch.object(self.work, "CAREER_RANKS", [(1, "Test", 0, 9.5)]):
            for index in range(4):
                totals.append(self.check_ok(self.work.claim_quick_job(token, JOBS[index]))["reward_coin"])
                if index == 0:
                    self.assertFalse(self.work.claim_quick_job(token, JOBS[index])[0])
                self.now += 15
            self.assertFalse(self.work.claim_quick_job(token, JOBS[0])[0])
            for key, submit in (
                ("curate", self.work.submit_curate_answer), ("quiz", self.work.submit_quiz_answer),
            ):
                challenge = self.profile()["active_challenges"][key]
                wrong = "B" if challenge["correct_label"] == "A" else "A"
                self.assertFalse(submit(token, wrong)[0])
                for _ in range(4):
                    challenge = self.profile()["active_challenges"][key]
                    totals.append(self.check_ok(submit(token, challenge["correct_label"]))["reward_coin"])
                self.assertFalse(submit(token, self.profile()["active_challenges"][key]["correct_label"])[0])

            self.check_ok(self.work.refresh_batch_challenge(token))
            self.assertFalse(self.work.refresh_batch_challenge(token)[0])
            self.now += 2
            code = self.profile()["active_challenges"]["batch"]["code"]
            early = self.work.submit_batch_code(token, code)
            self.assertIn("minimum", early[1])
            self.now += 5
            self.assertFalse(self.work.submit_batch_code(token, "WRONG")[0])
            self.assertIn("Tunggu", self.work.submit_batch_code(token, code)[1])
            for _ in range(2):
                self.now += 5
                code = self.profile()["active_challenges"]["batch"]["code"]
                totals.append(self.check_ok(self.work.submit_batch_code(token, code))["reward_coin"])
            self.now += 5
            self.assertFalse(self.work.submit_batch_code(token, self.profile()["active_challenges"]["batch"]["code"])[0])

        self.assertEqual(totals, [1]*4 + [5]*4 + [4]*4 + [5]*2)
        self.assertEqual(sum(totals), 50)
        self.assertEqual(self.profile()["celeste_coin"], 75)
        daily = self.profile()["daily"]
        self.assertEqual(daily["reward_coin"], 50)
        self.assertEqual(daily["completed"], {"tugas_cepat": 4, "kurasi_prompt": 4, "kuis_kreatif": 4, "verifikasi_batch": 2})
        self.assertEqual(daily["skips"], {"kurasi_prompt": 2, "kuis_kreatif": 2})

    def test_global_daily_cap_and_rollover(self):
        config = copy.deepcopy(self.work.DEFAULT_WORK_ECONOMY)
        config["daily_cap_coin"] = 1
        self.write(self.config_path, config)
        token = self.worker()
        self.check_ok(self.work.claim_quick_job(token, JOBS[0]))
        self.now += 15
        self.assertIn("Plafon", self.work.claim_quick_job(token, JOBS[0])[1])
        data = self.read(self.profiles)
        data["profiles"]["alice"]["daily"]["date"] = "2000-01-01"
        self.write(self.profiles, data)
        self.check_ok(self.work.claim_quick_job(token, JOBS[0]))
        self.assertEqual(self.profile()["celeste_coin"], 27)
        self.assertEqual(self.profile()["daily"]["reward_coin"], 1)

    def test_exact_rtp_default_fair_and_all_presets_and_reject_outside(self):
        expected_basis_points = {"fair": 8750, "generous": 8880, "balanced": 8750, "strict": 8525}
        table_returns = {"mega_jackpot": 27, "jackpot": 20, "straight": 8, "double": 2, "miss": 0}
        all_reels = itertools.product(range(10), repeat=3)
        total_fair_payout = sum(table_returns[self.work._classify_fair_digits(list(digits))] for digits in all_reels)
        self.assertEqual(total_fair_payout * 10, expected_basis_points["fair"])
        self.assertEqual(self.work.compute_slot_rtp_stats()["rtp_basis_points"], expected_basis_points["fair"])
        admin = self.admin()
        for name, basis_points in expected_basis_points.items():
            with self.subTest(preset=name):
                preset = self.work.SLOT_RNG_PRESETS[name]
                settings = self.check_ok(self.work.update_work_settings(admin, preset))
                rtp = self.work.compute_slot_rtp_stats(settings)
                self.assertEqual(rtp["rtp_basis_points"], basis_points)
                self.assertTrue(rtp["rtp_valid"])
                if name != "fair":
                    total_custom_payout = 0
                    weights = self.work._rng_metrics(settings)["probabilities"]
                    with patch.object(self.work, "_draw_digits_for_tier", return_value=[]):
                        with patch.object(self.work.secrets, "randbelow", side_effect=range(10_000)):
                            for _ in range(10_000):
                                tier, _ = self.work._draw_slot_round("custom", weights)
                                total_custom_payout += table_returns[tier]
                    self.assertEqual(total_custom_payout, basis_points)
        path = Path(self.work.WORK_SETTINGS_PATH)
        before = path.read_bytes()
        for values in (
            {"slot_rng_mode": "custom", "slot_prob_mega_pct": 50},
            {"slot_rng_mode": "custom", "slot_prob_double_pct": 0},
            {"slot_rng_mode": "custom", "slot_prob_double_pct": 99, "slot_prob_triple_pct": 15},
            {"slot_rng_mode": "custom", "slot_prob_mega_pct": float("nan")},
            {"slot_bet_mega_mult": 0.5}, {"slot_bet_double_mult": 0}, {"slot_pity_threshold": 2},
        ):
            self.assertFalse(self.work.update_work_settings(admin, values)[0], values)
            self.assertEqual(path.read_bytes(), before)

    def test_legacy_rng_is_recalibrated_and_corrupt_v2_rng_fails_closed(self):
        path = Path(self.work.WORK_SETTINGS_PATH)
        self.write(path, {
            "event_banner": "Synthetic event", "event_multiplier": 5, "slot_rng_mode": "custom",
            "slot_prob_mega_pct": 50, "slot_pity_threshold": 4,
        })
        settings = self.work.get_work_settings()
        self.assertEqual(settings["event_banner"], "Synthetic event")
        self.assertEqual(settings["event_multiplier"], 1)
        self.assertEqual(settings["slot_rng_mode"], "fair")
        self.assertEqual(self.work.compute_slot_rtp_stats(settings)["rtp_basis_points"], 8750)
        token = self.worker()
        self.write(path, {**self.work.DEFAULT_WORK_SETTINGS, "slot_rng_mode": "custom", "slot_prob_mega_pct": 50})
        with self.assertLogs("work_service", level="ERROR"):
            self.assertEqual(self.work.spin_mini_slot(token), (False, "Pengaturan Work Hub tidak valid.", None))
        self.assertEqual(self.profile()["celeste_coin"], 25)

    def test_package_identity_and_exact_integer_coin_settlement(self):
        token, admin = self.worker(), self.admin()
        packages = [
            {"id": "pkg_keep", "count": 2, "price_coin": 3, "enabled": True},
            {"id": "pkg_first", "count": 2, "price_coin": 4, "enabled": True},
        ]
        saved = self.check_ok(self.work.update_work_settings(admin, {"slot_multi_packages": packages}))
        self.assertEqual(saved["slot_multi_packages"][0]["id"], "pkg_keep")
        for invalid in (1, "1", True, "missing"):
            self.assertFalse(self.work.spin_mini_slot(token, package_id=invalid)[0])
            self.assertFalse(self.work.admin_update_multi_package(admin, invalid, 2, 4)[0])
            self.assertFalse(self.work.admin_remove_multi_package(admin, invalid)[0])
        self.assertFalse(self.work.update_work_settings(admin, {"slot_multi_packages": [packages[0]] * 2})[0])
        self.check_ok(self.work.update_work_settings(admin, {"slot_multi_packages": packages[::-1]}))
        with patch.object(self.work, "_draw_slot_round", return_value=("double", [4, 4, 0])):
            result = self.check_ok(self.work.spin_mini_slot(token, package_id="pkg_keep"))
        self.assertEqual(result["package_id"], "pkg_keep")
        self.assertEqual([item["bet_coin"] for item in result["rounds"]], [2, 1])
        self.assertEqual(result["payout_coin"], 6)
        self.assertEqual(self.profile()["celeste_coin"], 28)
        self.check_ok(self.work.admin_update_multi_package(admin, "pkg_keep", 2, 3, False))
        self.assertFalse(self.work.spin_mini_slot(token, package_id="pkg_keep")[0])
        self.check_ok(self.work.admin_remove_multi_package(admin, "pkg_first"))
        self.assertFalse(self.work.spin_mini_slot(token, "ticket", None, multi_pkg=1)[0])
        self.bank.gateway_execute_slot_wager.assert_not_called()

    def test_real_process_lock_and_random_atomic_temp_file(self):
        worker_script = """
import sys
from file_lock import get_process_file_lock
try:
    with get_process_file_lock(sys.argv[1], timeout=0.2):
        print("acquired")
except TimeoutError:
    print("blocked")
"""
        lock_path = self.data / ".work.lock"
        command = [sys.executable, "-B", "-c", worker_script, str(lock_path)]
        with self.work._work_lock:
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True, timeout=5)
            self.assertEqual(result.stdout.strip(), "blocked")
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True, timeout=5)
        self.assertEqual(result.stdout.strip(), "acquired")
        with patch.object(file_lock, "atomic_replace_with_retry", wraps=file_lock.atomic_replace_with_retry) as replace:
            self.check_ok(self.work.migrate_work_economy())
            self.work.get_work_browser_state_secret()
        names = [args[0] for args, _ in replace.call_args_list]
        self.assertGreaterEqual(len(names), 5)
        self.assertEqual(len(set(names)), len(names))
        for name in names:
            self.assertRegex(name, r"[.]\d+[.][0-9a-f]{12}[.]tmp$")
            self.assertFalse(Path(name).exists())

    def test_vault_force_logout_reads_v2_sessions(self):
        token = self.worker()
        vault = importlib.import_module("dev_vault")
        self.check_ok(vault.initialize_vault("synthetic master", "synthetic master"))
        vault_token = self.check_ok(vault.unlock_vault("synthetic master"))
        listing = self.check_ok(vault.list_active_sessions(vault_token, "work"))
        self.assertEqual(listing["work_count"], 1)
        row = next(item for item in listing["items"] if item["portal"] == "work")
        self.check_ok(vault.revoke_active_session(vault_token, row["session_id"]))
        self.assertIsNone(self.work.resolve_work_session(token)[0])
        self.assertEqual(self.read(self.sessions)["session_epoch"], 1)


if __name__ == "__main__":
    unittest.main()
