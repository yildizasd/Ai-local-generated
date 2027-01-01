import json
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import work_coin_pool
import work_service as work
import work_shooter_service as shooter
from work_shooter_portal import router


class WorkShooterTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-shooter-test-")))
        self.profiles = self.data / "work_profiles.json"
        self.pool_path = self.data / "work_coin_pool.json"
        self.audit_path = self.data / shooter.AUDIT_NAME

        patch_paths = {
            "WORK_PROFILES_PATH": str(self.profiles),
            "WORK_SESSIONS_PATH": str(self.data / "work_sessions.json"),
            "WORK_USERS_PATH": str(self.data / "work_users.json"),
            "WORK_SETTINGS_PATH": str(self.data / "work_settings.json"),
            "WORK_SECRET_PATH": str(self.data / ".work_browser_secret"),
        }
        cards = {
            name: {
                "bank_username": name,
                "card_fingerprint": f"test-{name}",
                "account_number": number,
                "card_last4": number[-4:],
            }
            for name, number in (("andi", "10001"), ("budi", "10002"))
        }
        stack.enter_context(patch.multiple(
            work,
            **patch_paths,
            _sync_to_dev_vault=lambda *_: None,
            is_bank_gateway_available=lambda: True,
            is_work_portal_available=lambda: True,
            gateway_check_card_binding=lambda name, fingerprint: (True, "", cards[name]),
        ))
        stack.enter_context(patch.multiple(
            work_coin_pool,
            DATA_FOLDER=str(self.data),
            WORK_COIN_POOL_PATH=str(self.pool_path),
            WORK_COIN_POOL_LOCK_PATH=str(self.data / "work_coin_pool.json.lock"),
        ))

        workers = []
        for card in cards.values():
            with patch.object(work, "gateway_verify_debit_card", return_value=(True, "", card)):
                ok, message, token = work.login_worker_with_card("9999000000000011", "12/35", "111")
            self.assertTrue(ok, message)
            workers.append(token)
        self.worker, self.other_worker = workers
        ok, message, self.admin = work.setup_first_work_admin("admin_tes", "pw_admin_01", "pw_admin_01")
        self.assertTrue(ok, message)

        # Ensure workers have enough celeste_coin for hard difficulty runs too.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        for name in ("andi", "budi"):
            stored["profiles"][name]["celeste_coin"] = 1000
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        app = FastAPI()
        app.include_router(router)
        self.client = stack.enter_context(TestClient(app, base_url="http://testserver"))

        self.state_url = "/work/api/shooter/state"
        self.start_url = "/work/api/shooter/start"
        self.stage_clear_url = "/work/api/shooter/stage-clear"
        self.upgrade_url = "/work/api/shooter/upgrade"
        self.finish_url = "/work/api/shooter/finish"
        self.config_url = "/work/api/shooter/admin/config"
        self.topup_url = "/work/api/shooter/admin/pool/topup"
        self.withdraw_url = "/work/api/shooter/admin/pool/withdraw"

    def seed_main_pool(self, amount: int) -> None:
        work_coin_pool.admin_adjust_work_coin_pool(
            self.admin, amount, "Modal awal test", f"seed-{uuid4().hex}", data_folder=self.data
        )

    def seed_shooter_pool(self, amount: int) -> None:
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["shooter_pool_balance"] = amount
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

    def get(self, url: str, token: str):
        headers = {"X-Work-Session": token} if token else {}
        return self.client.get(url, headers=headers)

    def post(self, url: str, token: str, data: dict, *, origin: str = "http://testserver", with_csrf: bool = True):
        headers = {"Origin": origin}
        if token:
            headers["X-Work-Session"] = token
        if with_csrf and token:
            state_url = self.config_url if token == self.admin else self.state_url
            headers["X-Office-CSRF"] = self.get(state_url, token).json()["csrf"]
        return self.client.post(url, json=data, headers=headers)

    def _raw_config_payload(self, *, revision=None, difficulties=None):
        admin_state = self.get(self.config_url, self.admin).json()
        diffs = {}
        allowed = {
            "enabled", "entry_cost", "stage_count", "stage_seconds",
            "stage_reward", "boss_reward", "mobs_per_stage",
            "boss_mobs_count", "barrier_hp", "barrier_repair_amount", "boss_hp",
        }
        source = difficulties if difficulties is not None else admin_state["difficulties"]
        for key, cfg in source.items():
            diffs[key] = {k: v for k, v in cfg.items() if k in allowed}
        return {
            "revision": admin_state["revision"] if revision is None else revision,
            "difficulties": diffs,
        }

    def _audit_entries(self):
        return [
            json.loads(line)
            for line in self.audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_default_pool_zero_anti_minus_and_single_active_run(self):
        admin_state = self.get(self.config_url, self.admin).json()
        self.assertEqual(admin_state["shooter_pool_balance"], 0)
        self.assertEqual(admin_state["reserved_pool"], 0)
        self.assertEqual(admin_state["available_pool"], 0)
        self.assertEqual(admin_state["max_active_payout"], 225)
        self.assertTrue(admin_state["pool_low"])

        worker_state = self.get(self.state_url, self.worker).json()
        self.assertEqual(worker_state["pool_ready"], {"easy": False, "normal": False, "hard": False})
        self.assertEqual(worker_state["difficulties"]["easy"]["entry_cost"], 25)
        self.assertEqual(worker_state["difficulties"]["easy"]["total_max_reward"], 135)
        self.assertEqual(worker_state["difficulties"]["normal"]["entry_cost"], 50)
        self.assertEqual(worker_state["difficulties"]["normal"]["total_max_reward"], 175)
        self.assertEqual(worker_state["difficulties"]["hard"]["entry_cost"], 75)
        self.assertEqual(worker_state["difficulties"]["hard"]["total_max_reward"], 225)
        self.assertEqual(worker_state["weapon_spec"]["bullets_per_shot_formula"], "1 + double_shot_level")
        self.assertEqual(worker_state["weapon_spec"]["shots_fired_unit"], "projectiles")

        before_bytes = self.profiles.read_bytes()
        rejected = self.post(self.start_url, self.worker, {"difficulty": "easy"})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["error"], shooter.SHOOTER_POOL_INSUFFICIENT_MSG)
        self.assertEqual(self.profiles.read_bytes(), before_bytes)

        self.seed_shooter_pool(134)
        before_134 = self.profiles.read_bytes()
        rejected_134 = self.post(self.start_url, self.worker, {"difficulty": "easy"})
        self.assertEqual(rejected_134.status_code, 409)
        self.assertEqual(self.profiles.read_bytes(), before_134)

        self.seed_shooter_pool(300)
        started = self.post(self.start_url, self.worker, {"difficulty": "easy"})
        self.assertEqual(started.status_code, 200, started.text)
        run = started.json()
        self.assertEqual(run["status"], "playing")
        self.assertEqual(run["current_stage"], 1)
        self.assertEqual(run["balance_coin"], 975)

        dup = self.post(self.start_url, self.worker, {"difficulty": "easy"})
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(self.get(self.state_url, self.worker).json()["balance_coin"], 975)

    def test_concurrent_reservations_withdraw_guard_and_ttl_expiry(self):
        self.seed_main_pool(500)
        topup = self.post(self.topup_url, self.admin, {"amount": 300})
        self.assertEqual(topup.status_code, 200, topup.text)

        t0 = datetime.now(timezone.utc)
        run1 = shooter.start(self.worker, "easy", now=t0)
        # Pool: 300 + 25 = 325, reserved: 135, available: 190
        st1 = self.get(self.config_url, self.admin).json()
        self.assertEqual((st1["shooter_pool_balance"], st1["reserved_pool"], st1["available_pool"]), (325, 135, 190))

        # Second account starts normal (entry 50, max reward 175 <= 190)
        run2 = shooter.start(self.other_worker, "normal", now=t0 + timedelta(seconds=10))
        # Pool: 325 + 50 = 375, reserved: 135 + 175 = 310, available: 65
        st2 = self.get(self.config_url, self.admin).json()
        self.assertEqual((st2["shooter_pool_balance"], st2["reserved_pool"], st2["available_pool"]), (375, 310, 65))
        self.assertEqual(st2["active_runs_count"], 2)

        # Withdraw > available (65) must be rejected even though total balance is 375.
        self.assertEqual(self.post(self.withdraw_url, self.admin, {"amount": 66}).status_code, 409)
        ok_wd = self.post(self.withdraw_url, self.admin, {"amount": 65})
        self.assertEqual(ok_wd.status_code, 200, ok_wd.text)
        self.assertEqual((ok_wd.json()["shooter_pool_balance"], ok_wd.json()["available_pool"]), (310, 0))

        # Worker 1 clears stage 1 (pays partial reward 15, remaining reservation = 120).
        t1 = t0 + timedelta(seconds=20)
        cleared = shooter.stage_clear(
            self.worker,
            run1["run_id"],
            1,
            {"mobs_killed": 12, "shots_fired": 50, "mob_hits": 12, "barrier_hp_after": 100},
            now=t1,
        )
        self.assertEqual(cleared["stage_reward_coin"], 15)
        self.assertEqual(cleared["paid_partial_reward"], 15)
        self.assertEqual(cleared["remaining_reservation"], 120)
        self.assertEqual(cleared["balance_coin"], 990)

        # Advance time so run2 expires (>= 15 min since t0+10s) while run1 is still alive (14m55s since t1).
        t_expire = t0 + timedelta(minutes=15, seconds=15)
        expired_count = shooter.cleanup_expired_runs(now=t_expire)
        self.assertEqual(expired_count, 1)
        st_after_exp2 = shooter.get_state(self.admin, admin=True, now=t_expire)
        self.assertEqual(st_after_exp2["active_runs_count"], 1)
        self.assertEqual(st_after_exp2["reserved_pool"], 120)
        self.assertEqual(st_after_exp2["pool_stats"]["rounds_expired"], 1)

        # Advance time further so run1 expires too; partial reward 15 MUST remain with worker 1!
        t_expire_all = t1 + timedelta(minutes=15, seconds=1)
        self.assertEqual(shooter.cleanup_expired_runs(now=t_expire_all), 1)
        st_final = shooter.get_state(self.admin, admin=True, now=t_expire_all)
        self.assertEqual(st_final["active_runs_count"], 0)
        self.assertEqual(st_final["reserved_pool"], 0)
        self.assertEqual(st_final["pool_stats"]["rounds_expired"], 2)
        self.assertEqual(shooter.get_state(self.worker, admin=False, now=t_expire_all)["balance_coin"], 990)

        # Calling stage_clear/upgrade/finish on expired run returns 409.
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.choose_upgrade(self.worker, run1["run_id"], "double_shot", now=t_expire_all)
        self.assertEqual(ctx.exception.status, 409)
        with self.assertRaises(shooter.ShooterError) as ctx2:
            shooter.finish(self.other_worker, run2["run_id"], "abandoned", now=t_expire_all)
        self.assertEqual(ctx2.exception.status, 409)

        expire_events = [e for e in self._audit_entries() if e["category"] == "WORK_SHOOTER_EXPIRE"]
        self.assertEqual(len(expire_events), 2)
        by_run = {e["run_id"]: e for e in expire_events}
        self.assertEqual(by_run[run2["run_id"]]["released_reservation_coin"], 175)
        self.assertEqual(by_run[run1["run_id"]]["released_reservation_coin"], 120)
        self.assertEqual(by_run[run1["run_id"]]["paid_partial_reward"], 15)

    def test_full_victory_flow_and_anti_cheat_validations(self):
        self.seed_shooter_pool(500)
        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        run = shooter.start(self.worker, "easy", now=t)
        run_id = run["run_id"]

        # Reject victory before all stages cleared.
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.finish(
                self.worker, run_id, "victory",
                {"shots_fired": 30, "damage_dealt_boss": 450}, now=t + timedelta(seconds=60),
            )
        self.assertEqual(ctx.exception.status, 409)

        # Reject stage skip (stage 2 before stage 1).
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.stage_clear(
                self.worker, run_id, 2,
                {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},
                now=t + timedelta(seconds=20),
            )
        self.assertEqual(ctx.exception.status, 409)

        # Reject instant fake stage clear (< min_stage_s = 3.0s for easy stage 1).
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.stage_clear(
                self.worker, run_id, 1,
                {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},
                now=t + timedelta(seconds=1.5),
            )
        self.assertEqual(ctx.exception.status, 400)

        # Reject invalid telemetry (missing/wrong mobs_killed, bool, negative, mob_hits < mobs_killed,
        # mob_hits > shots_fired, barrier HP above hard cap, absurd shots).
        bad_telemetries = [
            {"shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},  # missing mobs_killed
            {"mobs_killed": 11, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},
            {"mobs_killed": 13, "shots_fired": 20, "mob_hits": 13, "barrier_hp_after": 100},
            {"mobs_killed": True, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},
            {"mobs_killed": 12, "shots_fired": True, "mob_hits": 12, "barrier_hp_after": 100},
            {"mobs_killed": 12, "shots_fired": -1, "mob_hits": 0, "barrier_hp_after": 100},
            {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 11, "barrier_hp_after": 100},
            {"mobs_killed": 12, "shots_fired": 12, "mob_hits": 13, "barrier_hp_after": 100},
            {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 0},
            {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 121},
            {"mobs_killed": 12, "shots_fired": 9999, "mob_hits": 12, "barrier_hp_after": 100},
        ]
        for bad in bad_telemetries:
            with self.subTest(bad=bad):
                with self.assertRaises(shooter.ShooterError) as ctx:
                    shooter.stage_clear(self.worker, run_id, 1, bad, now=t + timedelta(seconds=18))
                self.assertEqual(ctx.exception.status, 400)

        # Valid fast kill-based clear (8.0s < stage_seconds * 0.85 = 17.0s, >= min_stage_s = 3.0s).
        s1 = shooter.stage_clear(
            self.worker, run_id, 1,
            {"mobs_killed": 12, "shots_fired": 36, "mob_hits": 20, "barrier_hp_after": 100},
            now=t + timedelta(seconds=8.0),
        )
        self.assertEqual((s1["status"], s1["next_phase"], s1["stage_reward_coin"]), ("awaiting_upgrade", "stage", 15))

        # Duplicate stage clear rejected (409).
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.stage_clear(
                self.worker, run_id, 1,
                {"mobs_killed": 12, "shots_fired": 20, "mob_hits": 12, "barrier_hp_after": 100},
                now=t + timedelta(seconds=25),
            )
        self.assertEqual(ctx.exception.status, 409)

        # Invalid upgrade choice rejected (400).
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.choose_upgrade(self.worker, run_id, "god_mode", now=t + timedelta(seconds=25))
        self.assertEqual(ctx.exception.status, 400)

        # Wrong account cannot touch run.
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.choose_upgrade(self.other_worker, run_id, "double_shot", now=t + timedelta(seconds=25))
        self.assertEqual(ctx.exception.status, 403)

        # Stage 1 upgrade -> double_shot (level 1, 2 bullets/shot).
        t = t + timedelta(seconds=25)
        u1 = shooter.choose_upgrade(self.worker, run_id, "double_shot", now=t)
        self.assertEqual((u1["status"], u1["current_stage"], u1["double_shot_level"]), ("playing", 2, 1))

        # Stage 2 clear & upgrade -> repair (hard cap stays barrier_hp=120, no overheal/shield).
        t = t + timedelta(seconds=20)
        s2 = shooter.stage_clear(
            self.worker, run_id, 2,
            {"mobs_killed": 12, "shots_fired": 160, "mob_hits": 12, "barrier_hp_after": 115},
            now=t,
        )
        self.assertEqual(s2["next_phase"], "stage")
        t = t + timedelta(seconds=2)
        u2 = shooter.choose_upgrade(self.worker, run_id, "repair", now=t)
        self.assertEqual(
            (u2["status"], u2["current_stage"], u2["repair_count"], u2["max_barrier_hp"], u2["barrier_repair_amount"]),
            ("playing", 3, 1, 120, 35),
        )

        # Stage 3 clear MUST reject barrier_hp_after > barrier_hp (even after repair upgrade!).
        t = t + timedelta(seconds=20)
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.stage_clear(
                self.worker, run_id, 3,
                {"mobs_killed": 12, "shots_fired": 180, "mob_hits": 12, "barrier_hp_after": 121},
                now=t,
            )
        self.assertEqual(ctx.exception.status, 400)

        # Stage 3 clear accepts barrier_hp_after == barrier_hp (120).
        s3 = shooter.stage_clear(
            self.worker, run_id, 3,
            {"mobs_killed": 12, "shots_fired": 180, "mob_hits": 12, "barrier_hp_after": 120},
            now=t,
        )
        self.assertEqual((s3["next_phase"], s3["paid_partial_reward"]), ("boss", 45))

        # Stage 3 upgrade -> enters boss phase with double_shot_level=2 (3 bullets/shot = 225 DPS).
        t = t + timedelta(seconds=2)
        u3 = shooter.choose_upgrade(self.worker, run_id, "double_shot", now=t)
        self.assertEqual((u3["status"], u3["double_shot_level"]), ("boss", 2))

        # Boss min duration: max(3.0, (450 / 225) * 0.75) = max(3.0, 1.5) = 3.0s.
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.finish(
                self.worker, run_id, "victory",
                {"shots_fired": 30, "damage_dealt_boss": 450},
                now=t + timedelta(seconds=2.5),
            )
        self.assertEqual(ctx.exception.status, 400)

        # Bad boss damage / shots telemetry.
        for bad in (
            {"shots_fired": 30, "damage_dealt_boss": 449},  # < boss_hp
            {"shots_fired": 29, "damage_dealt_boss": 450},  # > 29 * 15 (435)
            {"shots_fired": 500, "damage_dealt_boss": 450},  # exceeds fire rate bound
            {"shots_fired": True, "damage_dealt_boss": 450},
        ):
            with self.subTest(bad_boss=bad):
                with self.assertRaises(shooter.ShooterError) as ctx:
                    shooter.finish(self.worker, run_id, "victory", bad, now=t + timedelta(seconds=4))
                self.assertEqual(ctx.exception.status, 400)

        # Valid boss victory!
        win = shooter.finish(
            self.worker, run_id, "victory",
            {"shots_fired": 35, "damage_dealt_boss": 450, "barrier_hp_after": 120},
            now=t + timedelta(seconds=5),
        )
        self.assertEqual(win["outcome"], "victory")
        self.assertEqual(win["paid_partial_reward"], 45)
        self.assertEqual(win["boss_reward_coin"], 90)
        self.assertEqual(win["total_reward_coin"], 135)
        self.assertEqual(win["balance_coin"], 1000 - 25 + 135)

        # Double claim rejected (409).
        with self.assertRaises(shooter.ShooterError) as ctx:
            shooter.finish(
                self.worker, run_id, "victory",
                {"shots_fired": 35, "damage_dealt_boss": 450},
                now=t + timedelta(seconds=6),
            )
        self.assertEqual(ctx.exception.status, 409)

        admin_after = shooter.get_state(self.admin, admin=True, now=t + timedelta(seconds=6))
        self.assertEqual(admin_after["shooter_pool_balance"], 500 + 25 - 135)
        self.assertEqual(admin_after["reserved_pool"], 0)
        stats = admin_after["pool_stats"]
        self.assertEqual((stats["total_in"], stats["total_out"], stats["net"]), (25, 135, -110))
        self.assertEqual((stats["rounds_started"], stats["rounds_victory"]), (1, 1))
        self.assertEqual((stats["total_topup"], stats["total_withdraw"]), (0, 0))

    def test_defeat_and_abandoned_allowed_from_all_active_statuses(self):
        self.seed_shooter_pool(1000)
        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)

        # 1. Defeat from 'playing'
        r1 = shooter.start(self.worker, "easy", now=t)
        f1 = shooter.finish(self.worker, r1["run_id"], "defeat", now=t + timedelta(seconds=5))
        self.assertEqual((f1["outcome"], f1["boss_reward_coin"], f1["released_reservation_coin"]), ("defeat", 0, 135))

        # 2. Abandoned from 'awaiting_upgrade' (keeps partial reward 15)
        r2 = shooter.start(self.worker, "easy", now=t + timedelta(seconds=10))
        shooter.stage_clear(
            self.worker, r2["run_id"], 1,
            {"mobs_killed": 12, "shots_fired": 40, "mob_hits": 12, "barrier_hp_after": 90},
            now=t + timedelta(seconds=30),
        )
        f2 = shooter.finish(self.worker, r2["run_id"], "abandoned", now=t + timedelta(seconds=35))
        self.assertEqual((f2["outcome"], f2["paid_partial_reward"], f2["released_reservation_coin"]), ("abandoned", 15, 120))
        self.assertEqual(f2["balance_coin"], 1000 - 25 - 25 + 15)

        # 3. Defeat from 'boss' (keeps all 3 stage rewards = 45)
        t3 = t + timedelta(seconds=40)
        r3 = shooter.start(self.worker, "easy", now=t3)
        for st_idx in (1, 2, 3):
            t3 += timedelta(seconds=20)
            shooter.stage_clear(
                self.worker, r3["run_id"], st_idx,
                {"mobs_killed": 12, "shots_fired": 40, "mob_hits": 12, "barrier_hp_after": 100},
                now=t3,
            )
            t3 += timedelta(seconds=2)
            shooter.choose_upgrade(self.worker, r3["run_id"], "double_shot", now=t3)
        f3 = shooter.finish(self.worker, r3["run_id"], "defeat", now=t3 + timedelta(seconds=5))
        self.assertEqual((f3["outcome"], f3["paid_partial_reward"], f3["boss_reward_coin"], f3["released_reservation_coin"]), ("defeat", 45, 0, 90))
        self.assertEqual(f3["balance_coin"], 1000 - 75 + 60)

        stats = shooter.get_state(self.admin, admin=True)["pool_stats"]
        self.assertEqual((stats["rounds_started"], stats["rounds_defeat"], stats["rounds_abandoned"]), (3, 2, 1))

    def test_admin_config_validation_all_disabled_and_revision_conflict(self):
        initial = self._raw_config_payload()
        self.assertEqual(initial["revision"], 0)

        # Invalid updates must be rejected with 400.
        invalid_changes = [
            ("entry_cost", 0),
            ("entry_cost", True),
            ("stage_reward", -1),
            ("boss_reward", -1),
            ("stage_count", 0),
            ("stage_count", 11),
            ("stage_seconds", 9),
            ("stage_seconds", 91),
            ("mobs_per_stage", 3),
            ("mobs_per_stage", 61),
            ("boss_mobs_count", -1),
            ("boss_mobs_count", 61),
            ("barrier_hp", 19),
            ("barrier_repair_amount", 0),
            ("barrier_repair_amount", -5),
            ("barrier_repair_amount", True),
            ("barrier_repair_amount", 12.5),
            ("barrier_repair_amount", 121),
            ("boss_hp", 49),
            ("enabled", "yes"),
            ("entry_cost", 25.5),
        ]
        for field, value in invalid_changes:
            with self.subTest(field=field, value=value):
                payload = self._raw_config_payload()
                payload["difficulties"]["easy"][field] = value
                resp = self.post(self.config_url, self.admin, payload)
                self.assertEqual(resp.status_code, 400, resp.text)

        # Disable all difficulties -> max_active_payout == 0 and pool_low == False.
        all_off = self._raw_config_payload()
        for cfg in all_off["difficulties"].values():
            cfg["enabled"] = False
        res_off = self.post(self.config_url, self.admin, all_off)
        self.assertEqual(res_off.status_code, 200, res_off.text)
        self.assertEqual(res_off.json()["max_active_payout"], 0)
        self.assertFalse(res_off.json()["pool_low"])
        self.assertEqual(res_off.json()["revision"], 1)

        # Stale revision -> 409.
        stale = self.post(self.config_url, self.admin, initial)
        self.assertEqual(stale.status_code, 409)

        # Starting a disabled difficulty -> 422.
        self.seed_shooter_pool(500)
        self.assertEqual(self.post(self.start_url, self.worker, {"difficulty": "easy"}).status_code, 422)

    def test_barrier_repair_amount_backward_compat_and_relational_validation(self):
        # Legacy shooter_config without barrier_repair_amount (including small barrier_hp < default repair).
        legacy_cfg = {
            "difficulties": {
                "easy": {
                    "enabled": True,
                    "entry_cost": 25,
                    "stage_count": 3,
                    "stage_seconds": 20,
                    "stage_reward": 15,
                    "boss_reward": 90,
                    "mobs_per_stage": 12,
                    "boss_mobs_count": 10,
                    "barrier_hp": 30,
                    "boss_hp": 450,
                },
                "normal": {
                    "enabled": True,
                    "entry_cost": 50,
                    "stage_count": 4,
                    "stage_seconds": 25,
                    "stage_reward": 20,
                    "boss_reward": 95,
                    "mobs_per_stage": 18,
                    "boss_mobs_count": 16,
                    "barrier_hp": 140,
                    "boss_hp": 750,
                },
                "hard": {
                    "enabled": True,
                    "entry_cost": 75,
                    "stage_count": 5,
                    "stage_seconds": 30,
                    "stage_reward": 25,
                    "boss_reward": 100,
                    "mobs_per_stage": 24,
                    "boss_mobs_count": 22,
                    "barrier_hp": 160,
                    "boss_hp": 1100,
                },
            },
            "revision": 3,
        }
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["shooter_config"] = legacy_cfg
        stored["shooter_pool_balance"] = 500
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        admin_state = self.get(self.config_url, self.admin).json()
        self.assertEqual(admin_state["revision"], 3)
        self.assertEqual(admin_state["difficulties"]["easy"]["barrier_repair_amount"], 30)
        self.assertEqual(admin_state["difficulties"]["normal"]["barrier_repair_amount"], 45)
        self.assertEqual(admin_state["difficulties"]["hard"]["barrier_repair_amount"], 55)

        # Save valid custom barrier_repair_amount.
        valid_payload = self._raw_config_payload()
        valid_payload["difficulties"]["normal"]["barrier_hp"] = 200
        valid_payload["difficulties"]["normal"]["barrier_repair_amount"] = 60
        ok_resp = self.post(self.config_url, self.admin, valid_payload)
        self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
        self.assertEqual(ok_resp.json()["difficulties"]["normal"]["barrier_repair_amount"], 60)

        # Lowering barrier_hp below existing barrier_repair_amount (both explicit and omitted) MUST fail 400.
        lower_explicit = self._raw_config_payload()
        lower_explicit["difficulties"]["normal"]["barrier_hp"] = 50
        bad_exp = self.post(self.config_url, self.admin, lower_explicit)
        self.assertEqual(bad_exp.status_code, 400)
        self.assertIn("barrier_repair_amount", bad_exp.json()["error"])

        lower_omitted = self._raw_config_payload()
        lower_omitted["difficulties"]["normal"]["barrier_hp"] = 50
        del lower_omitted["difficulties"]["normal"]["barrier_repair_amount"]
        bad_omit = self.post(self.config_url, self.admin, lower_omitted)
        self.assertEqual(bad_omit.status_code, 400)
        self.assertIn("barrier_repair_amount", bad_omit.json()["error"])

        # Legacy active run without barrier_repair_amount should still expose a safe fallback.
        t0 = datetime.now(timezone.utc)
        started = shooter.start(self.worker, "normal", now=t0)
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        del stored["shooter_active_runs"][started["run_id"]]["barrier_repair_amount"]
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        worker_state = self.get(self.state_url, self.worker).json()
        self.assertEqual(worker_state["active_run"]["barrier_repair_amount"], 45)
        self.assertEqual(worker_state["active_run"]["max_barrier_hp"], 200)

    def test_admin_pool_transfer_lock_order_separation_and_rollback(self):
        # topup before work_coin_pool.json exists must fail 409 and NOT create the file.
        self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 50}).status_code, 409)
        self.assertFalse(self.pool_path.exists())

        for bad in (0, -10, True, 1.5, "10", None):
            with self.subTest(bad_amount=bad):
                self.assertEqual(self.post(self.topup_url, self.admin, {"amount": bad}).status_code, 400)
                self.assertEqual(self.post(self.withdraw_url, self.admin, {"amount": bad}).status_code, 400)

        self.seed_main_pool(300)
        self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 301}).status_code, 409)

        # Verify lock order: .bank.lock -> work_coin_pool.json.lock -> .work.lock.
        lock_order = []
        orig_slot_lock = work._slot_pool_state_lock

        @contextmanager
        def tracking_slot_lock():
            data_dir = str(self.data)
            with work._bank_auth_lock:
                lock_order.append(".bank.lock")
                with work_coin_pool.work_coin_pool_lock(data_folder=data_dir):
                    lock_order.append("work_coin_pool.json.lock")
                    with work._work_lock:
                        lock_order.append(".work.lock")
                        yield data_dir

        with patch.object(work, "_slot_pool_state_lock", tracking_slot_lock):
            res_in = self.post(self.topup_url, self.admin, {"amount": 200})
        self.assertEqual(res_in.status_code, 200, res_in.text)
        self.assertEqual(lock_order, [".bank.lock", "work_coin_pool.json.lock", ".work.lock"])
        self.assertEqual((res_in.json()["shooter_pool_balance"], res_in.json()["main_pool_balance"]), (200, 100))
        self.assertEqual(res_in.json()["pool_stats"]["total_topup"], 200)
        self.assertEqual(res_in.json()["pool_stats"]["total_in"], 0)
        self.assertEqual(res_in.json()["pool_stats"]["net"], 0)

        pool_status = work_coin_pool.get_pool_status(data_folder=self.data)
        self.assertEqual((pool_status["balance_coin"], pool_status["pool_invariant_delta"]), (100, 0))

        # Withdraw part back to main pool; verify separation from round economy stats.
        res_out = self.post(self.withdraw_url, self.admin, {"amount": 40})
        self.assertEqual(res_out.status_code, 200, res_out.text)
        self.assertEqual((res_out.json()["shooter_pool_balance"], res_out.json()["main_pool_balance"]), (160, 140))
        self.assertEqual(res_out.json()["pool_stats"]["total_withdraw"], 40)
        self.assertEqual(res_out.json()["pool_stats"]["total_out"], 0)
        self.assertEqual(res_out.json()["pool_stats"]["net"], 0)

        # Rollback work_coin_pool.json bytes if _commit() fails.
        pool_bytes_before = self.pool_path.read_bytes()
        profiles_bytes_before = self.profiles.read_bytes()
        with patch.object(shooter, "write_json_atomic", side_effect=OSError("synthetic shooter commit fail")):
            fail_resp = self.post(self.topup_url, self.admin, {"amount": 25})
        self.assertEqual(fail_resp.status_code, 503)
        self.assertEqual(self.pool_path.read_bytes(), pool_bytes_before)
        self.assertEqual(self.profiles.read_bytes(), profiles_bytes_before)
        self.assertIsNotNone(orig_slot_lock)

    def test_auth_csrf_privacy_and_audit_export_categories(self):
        # 401 without session
        self.assertEqual(self.get(self.state_url, "").status_code, 401)
        self.assertEqual(self.get(self.config_url, "").status_code, 401)
        for url in (
            self.start_url, self.stage_clear_url, self.upgrade_url, self.finish_url,
            self.config_url, self.topup_url, self.withdraw_url,
        ):
            with self.subTest(unauth_url=url):
                self.assertEqual(self.post(url, "", {}, with_csrf=False).status_code, 401)

        # 403 for worker on admin endpoints
        self.assertEqual(self.get(self.config_url, self.worker).status_code, 403)
        for url in (self.config_url, self.topup_url, self.withdraw_url):
            self.assertEqual(self.post(url, self.worker, {"amount": 10}).status_code, 403)

        # 403 for bad CSRF / Origin
        self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 10}, with_csrf=False).status_code, 403)
        self.assertEqual(
            self.post(self.topup_url, self.admin, {"amount": 10}, origin="http://evil.local").status_code,
            403,
        )

        # Privacy: worker state MUST NOT leak internal pool numbers.
        worker_state = self.get(self.state_url, self.worker).json()
        for secret_key in (
            "shooter_pool_balance", "reserved_pool", "available_pool",
            "main_pool_balance", "pool_stats", "pool_low", "max_active_payout",
        ):
            self.assertNotIn(secret_key, worker_state)

        # Admin GET /state includes internal pool metrics AND personal balance_coin & active_run.
        admin_state = self.get(self.state_url, self.admin).json()
        for admin_key in (
            "shooter_pool_balance", "reserved_pool", "available_pool",
            "main_pool_balance", "pool_stats", "pool_low", "max_active_payout",
            "balance_coin", "active_run",
        ):
            self.assertIn(admin_key, admin_state)
        self.assertEqual(admin_state["balance_coin"], 0)
        self.assertIsNone(admin_state["active_run"])

        # Generate all 7 audit categories and verify work_shooter_audit.jsonl export.
        self.seed_main_pool(500)
        self.post(self.topup_url, self.admin, {"amount": 300})
        cfg = self._raw_config_payload()
        cfg["difficulties"]["easy"]["boss_reward"] = 85
        self.post(self.config_url, self.admin, cfg)

        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        r1 = shooter.start(self.worker, "easy", now=t)
        shooter.stage_clear(
            self.worker, r1["run_id"], 1,
            {"mobs_killed": 12, "shots_fired": 30, "mob_hits": 12, "barrier_hp_after": 100},
            now=t + timedelta(seconds=20),
        )
        shooter.choose_upgrade(self.worker, r1["run_id"], "repair", now=t + timedelta(seconds=21))
        shooter.finish(self.worker, r1["run_id"], "abandoned", now=t + timedelta(seconds=25))

        r2 = shooter.start(self.other_worker, "easy", now=t + timedelta(seconds=30))
        shooter.cleanup_expired_runs(now=t + timedelta(minutes=16))
        self.assertIsNotNone(r2["run_id"])

        entries = self._audit_entries()
        categories = {entry["category"] for entry in entries}
        self.assertEqual(categories, set(shooter.AUDIT_CATEGORIES))
        for entry in entries:
            self.assertIn("shooter_pool_before_coin", entry)
            self.assertIn("shooter_pool_after_coin", entry)
            self.assertIn("shooter_pool_delta_coin", entry)

    def test_update_config_requires_revision_and_sweeps_expired_runs(self):
        missing = self._raw_config_payload()
        del missing["revision"]
        self.assertEqual(self.post(self.config_url, self.admin, missing).status_code, 409)

        null_rev = self._raw_config_payload()
        null_rev["revision"] = None
        self.assertEqual(self.post(self.config_url, self.admin, null_rev).status_code, 409)

        # Active stale run must be swept when admin calls update_config (even no-op).
        self.seed_shooter_pool(500)
        old_t = datetime.now(timezone.utc) - timedelta(minutes=20)
        shooter.start(self.worker, "easy", now=old_t)
        same = self._raw_config_payload()
        resp = self.post(self.config_url, self.admin, same)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["active_runs_count"], 0)
        self.assertEqual(body["reserved_pool"], 0)


if __name__ == "__main__":
    unittest.main()
