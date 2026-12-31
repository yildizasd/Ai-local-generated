import json
import math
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
import work_tower_service as tower
from work_tower_portal import router


class WorkTowerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-tower-test-")))
        self.profiles = self.data / "work_profiles.json"
        self.pool_path = self.data / "work_coin_pool.json"
        self.audit_path = self.data / tower.AUDIT_NAME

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
            for name, number in (("andi", "20001"), ("budi", "20002"))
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
                ok, message, token = work.login_worker_with_card("9999000000000022", "12/35", "222")
            self.assertTrue(ok, message)
            workers.append(token)
        self.worker, self.other_worker = workers
        ok, message, self.admin = work.setup_first_work_admin("admin_tes", "pw_admin_01", "pw_admin_01")
        self.assertTrue(ok, message)

        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        for name in ("andi", "budi"):
            stored["profiles"][name]["celeste_coin"] = 1000
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        app = FastAPI()
        app.include_router(router)
        self.client = stack.enter_context(TestClient(app, base_url="http://testserver"))

        self.state_url = "/work/api/tower/state"
        self.start_url = "/work/api/tower/start"
        self.place_url = "/work/api/tower/place"
        self.sell_url = "/work/api/tower/sell"
        self.wave_start_url = "/work/api/tower/wave-start"
        self.wave_clear_url = "/work/api/tower/wave-clear"
        self.finish_url = "/work/api/tower/finish"
        self.config_url = "/work/api/tower/admin/config"
        self.topup_url = "/work/api/tower/admin/pool/topup"
        self.withdraw_url = "/work/api/tower/admin/pool/withdraw"

    def seed_main_pool(self, amount: int) -> None:
        work_coin_pool.admin_adjust_work_coin_pool(
            self.admin, amount, "Modal awal test tower", f"seed-{uuid4().hex}", data_folder=self.data
        )

    def seed_tower_pool(self, amount: int) -> None:
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_pool_balance"] = amount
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

    def _raw_config_payload(self, *, revision=None, **overrides):
        admin_state = self.get(self.config_url, self.admin).json()
        keys = (
            "enabled",
            "entry_cost",
            "starting_points",
            "base_lives",
            "sell_refund_percent",
            "wave_rewards",
            "archer_cost",
            "mage_tier_costs",
            "cannon_cost",
            "army_tier_costs",
        )
        payload = {k: admin_state[k] for k in keys}
        payload["revision"] = admin_state["revision"] if revision is None else revision
        payload.update(overrides)
        return payload

    def _audit_entries(self):
        return [
            json.loads(line)
            for line in self.audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # ═══════════════════════════════════════════════════════════════
    # 1. GENERATOR PETA PROSEDURAL DETERMINISTIK
    # ═══════════════════════════════════════════════════════════════

    def test_procedural_map_generator_determinism_and_geometry(self):
        m1 = tower.generate_tower_map(123456)
        m2 = tower.generate_tower_map(123456)
        m3 = tower.generate_tower_map(654321)
        self.assertEqual(m1, m2)
        self.assertNotEqual(m1["path_points"], m3["path_points"])

        ms1 = tower.generate_tower_map("seed-alpha")
        ms2 = tower.generate_tower_map("seed-alpha")
        ms3 = tower.generate_tower_map("seed-beta")
        self.assertEqual(ms1, ms2)
        self.assertNotEqual(ms1["path_points"], ms3["path_points"])

        with self.assertRaises(tower.TowerError) as ctx:
            tower.generate_tower_map(True)
        self.assertEqual(ctx.exception.status, 400)

        for seed in list(range(1, 51)) + [f"str-{i}" for i in range(15)]:
            with self.subTest(seed=seed):
                mp = tower.generate_tower_map(seed)
                self.assertEqual(mp["width"], 960)
                self.assertEqual(mp["height"], 540)
                self.assertEqual(mp["path_width"], 56)
                self.assertEqual(mp["slot_radius"], 24)
                self.assertGreaterEqual(mp["path_length"], 1080.0)
                self.assertTrue(5 <= len(mp["slots"]) <= 8, f"slot count={len(mp['slots'])}")

                pts = [(p["x"], p["y"]) for p in mp["path_points"]]
                self.assertEqual(pts[0][0], 0.0)
                self.assertEqual(pts[-1][0], 960.0)
                for px, py in pts:
                    self.assertTrue(0.0 <= px <= 960.0)
                    self.assertTrue(40.0 <= py <= 500.0)

                slots = mp["slots"]
                for i, slot in enumerate(slots):
                    sx, sy = slot["x"], slot["y"]
                    self.assertTrue(48.0 <= sx <= 912.0)
                    self.assertTrue(48.0 <= sy <= 492.0)
                    self.assertTrue(60.0 <= slot["nearest_path_x"] <= 900.0)
                    self.assertTrue(0 <= slot["nearest_path_index"] < len(pts) - 1)
                    dist, _, qx, qy = tower._closest_point_on_polyline(sx, sy, pts)
                    self.assertGreaterEqual(dist, 66.0 - 0.2)
                    self.assertLessEqual(dist, 115.0 + 0.2)
                    self.assertAlmostEqual(slot["nearest_path_x"], round(qx, 1), places=1)
                    self.assertAlmostEqual(slot["nearest_path_y"], round(qy, 1), places=1)
                    for other in slots[i + 1:]:
                        self.assertGreaterEqual(
                            math.hypot(sx - other["x"], sy - other["y"]),
                            82.0 - 0.2,
                        )

    # ═══════════════════════════════════════════════════════════════
    # 2. KAS DEFAULT 0, ANTI-MINUS & 1 RONDE AKTIF
    # ═══════════════════════════════════════════════════════════════

    def test_default_pool_zero_anti_minus_and_single_active_run(self):
        admin_state = self.get(self.config_url, self.admin).json()
        self.assertEqual(admin_state["tower_pool_balance"], 0)
        self.assertEqual(admin_state["reserved_pool"], 0)
        self.assertEqual(admin_state["available_pool"], 0)
        self.assertEqual(admin_state["max_active_payout"], 120)
        self.assertTrue(admin_state["pool_low"])

        worker_state = self.get(self.state_url, self.worker).json()
        self.assertFalse(worker_state["pool_ready"])
        self.assertEqual(worker_state["entry_cost"], 40)
        self.assertEqual(worker_state["starting_points"], 100)
        self.assertEqual(worker_state["base_lives"], 10)
        self.assertEqual(worker_state["sell_refund_percent"], 75)
        self.assertEqual(worker_state["wave_rewards"], [20, 30, 70])
        self.assertEqual(worker_state["total_max_reward"], 120)
        self.assertEqual(worker_state["unit_specs"]["army"]["soldier_count"], 4)
        self.assertEqual(len(worker_state["wave_specs"]), 3)
        # Uniform ~85% min_duration_s across waves 1, 2, 3
        for ws in worker_state["wave_specs"]:
            self.assertAlmostEqual(
                ws["min_duration_s"],
                round((ws["spawn_span_ms"] / 1000.0) * 0.85, 2),
                places=2,
            )

        before_bytes = self.profiles.read_bytes()
        rejected = self.post(self.start_url, self.worker, {})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["error"], tower.TOWER_POOL_INSUFFICIENT_MSG)
        self.assertEqual(self.profiles.read_bytes(), before_bytes)

        self.seed_tower_pool(119)
        before_119 = self.profiles.read_bytes()
        self.assertEqual(self.post(self.start_url, self.worker, {}).status_code, 409)
        self.assertEqual(self.profiles.read_bytes(), before_119)

        self.seed_tower_pool(120)
        started = self.post(self.start_url, self.worker, {})
        self.assertEqual(started.status_code, 200, started.text)
        run = started.json()
        self.assertEqual(run["status"], "prep")
        self.assertEqual(run["current_wave"], 1)
        self.assertEqual(run["game_points"], 100)
        self.assertEqual(run["lives_remaining"], 10)
        self.assertEqual(run["balance_coin"], 960)
        self.assertTrue(5 <= len(run["map_data"]["slots"]) <= 8)

        # Single active run per account.
        dup = self.post(self.start_url, self.worker, {})
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(self.get(self.state_url, self.worker).json()["balance_coin"], 960)

    # ═══════════════════════════════════════════════════════════════
    # 3. RESERVASI 2 AKUN, WITHDRAW GUARD & TTL EXPIRE
    # ═══════════════════════════════════════════════════════════════

    def test_concurrent_reservations_withdraw_guard_and_ttl_expiry(self):
        self.seed_main_pool(500)
        topup = self.post(self.topup_url, self.admin, {"amount": 250})
        self.assertEqual(topup.status_code, 200, topup.text)

        t0 = datetime.now(timezone.utc)
        run1 = tower.start(self.worker, now=t0)
        # Pool: 250 + 40 = 290, reserved: 120, available: 170
        st1 = self.get(self.config_url, self.admin).json()
        self.assertEqual((st1["tower_pool_balance"], st1["reserved_pool"], st1["available_pool"]), (290, 120, 170))

        run2 = tower.start(self.other_worker, now=t0 + timedelta(seconds=10))
        # Pool: 290 + 40 = 330, reserved: 240, available: 90
        st2 = self.get(self.config_url, self.admin).json()
        self.assertEqual((st2["tower_pool_balance"], st2["reserved_pool"], st2["available_pool"]), (330, 240, 90))
        self.assertEqual(st2["active_runs_count"], 2)

        # Withdraw > available (90) rejected even though total balance is 330.
        self.assertEqual(self.post(self.withdraw_url, self.admin, {"amount": 91}).status_code, 409)
        ok_wd = self.post(self.withdraw_url, self.admin, {"amount": 90})
        self.assertEqual(ok_wd.status_code, 200, ok_wd.text)
        self.assertEqual((ok_wd.json()["tower_pool_balance"], ok_wd.json()["available_pool"]), (240, 0))

        # Worker 1 places unit, starts wave 1, clears wave 1 (pays partial 20, remaining reservation = 100).
        slot_id = run1["map_data"]["slots"][0]["slot_id"]
        tower.place_unit(self.worker, run1["run_id"], slot_id, "archer", 1, now=t0 + timedelta(seconds=20))
        tower.start_wave(self.worker, run1["run_id"], 1, now=t0 + timedelta(seconds=22))
        cleared = tower.wave_clear(
            self.worker,
            run1["run_id"],
            1,
            {"mobs_killed": 14, "mobs_leaked": 0},
            now=t0 + timedelta(seconds=32),
        )
        self.assertEqual(cleared["wave_reward_coin"], 20)
        self.assertEqual(cleared["paid_partial_reward"], 20)
        self.assertEqual(cleared["remaining_reservation"], 100)
        self.assertEqual(cleared["balance_coin"], 980)

        # Expire run2 while run1 is still alive.
        t_exp2 = t0 + timedelta(seconds=915)
        self.assertEqual(tower.cleanup_expired_runs(now=t_exp2), 1)
        st_exp2 = tower.get_state(self.admin, admin=True, now=t_exp2)
        self.assertEqual(st_exp2["active_runs_count"], 1)
        self.assertEqual(st_exp2["reserved_pool"], 100)
        self.assertEqual(st_exp2["pool_stats"]["rounds_expired"], 1)

        # Expire run1; partial reward 20 MUST remain with worker 1!
        t_exp1 = t0 + timedelta(seconds=32 + 901)
        self.assertEqual(tower.cleanup_expired_runs(now=t_exp1), 1)
        st_final = tower.get_state(self.admin, admin=True, now=t_exp1)
        self.assertEqual(st_final["active_runs_count"], 0)
        self.assertEqual(st_final["reserved_pool"], 0)
        self.assertEqual(st_final["pool_stats"]["rounds_expired"], 2)
        self.assertEqual(tower.get_state(self.worker, admin=False, now=t_exp1)["balance_coin"], 980)

        with self.assertRaises(tower.TowerError) as ctx:
            tower.start_wave(self.worker, run1["run_id"], 2, now=t_exp1)
        self.assertEqual(ctx.exception.status, 409)
        with self.assertRaises(tower.TowerError) as ctx2:
            tower.finish(self.other_worker, run2["run_id"], "abandoned", now=t_exp1)
        self.assertEqual(ctx2.exception.status, 409)

        expire_events = [e for e in self._audit_entries() if e["category"] == "WORK_TOWER_EXPIRE"]
        self.assertEqual(len(expire_events), 2)
        by_run = {e["run_id"]: e for e in expire_events}
        self.assertEqual(by_run[run2["run_id"]]["released_reservation_coin"], 120)
        self.assertEqual(by_run[run1["run_id"]]["released_reservation_coin"], 100)
        self.assertEqual(by_run[run1["run_id"]]["paid_partial_reward"], 20)

    # ═══════════════════════════════════════════════════════════════
    # 4. TRANSAKSI PLACE & SELL + IMUNITAS PERUBAHAN HARGA ADMIN
    # ═══════════════════════════════════════════════════════════════

    def test_place_sell_all_units_floor_refund_and_config_snapshot_immunity(self):
        self.seed_tower_pool(500)
        # Increase starting_points via admin so we can test all units & tiers in one run.
        cfg_up = self._raw_config_payload(starting_points=200)
        self.assertEqual(self.post(self.config_url, self.admin, cfg_up).status_code, 200)

        started = self.post(self.start_url, self.worker, {})
        self.assertEqual(started.status_code, 200, started.text)
        run = started.json()
        run_id = run["run_id"]
        slots = [s["slot_id"] for s in run["map_data"]["slots"]]

        # Invalid placements via HTTP (including explicit tier: true / tier: null / tier: 2 on 1-tier units).
        bad_places = [
            {"run_id": run_id, "slot_id": "slot_invalid", "unit_type": "archer", "tier": 1},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "laser", "tier": 1},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer", "tier": 2},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "cannon", "tier": 2},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "mage", "tier": 3},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "army", "tier": 5},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer", "tier": True},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer", "tier": None},
            {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer", "tier": 0},
        ]
        for body in bad_places:
            with self.subTest(bad_place=body):
                self.assertEqual(self.post(self.place_url, self.worker, body).status_code, 400)

        # Place archer (10), mage T1 (15), mage T2 (20), cannon (25), army T1..T4 (15, 20, 25, 30)
        p_archer = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer"})
        self.assertEqual(p_archer.status_code, 200, p_archer.text)
        self.assertEqual((p_archer.json()["cost_points"], p_archer.json()["game_points"]), (10, 190))

        # Occupied slot rejected (409).
        self.assertEqual(
            self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[0], "unit_type": "cannon"}).status_code,
            409,
        )

        # Wrong account cannot place/sell (403).
        self.assertEqual(
            self.post(self.place_url, self.other_worker, {"run_id": run_id, "slot_id": slots[1], "unit_type": "archer"}).status_code,
            403,
        )
        self.assertEqual(
            self.post(self.sell_url, self.other_worker, {"run_id": run_id, "slot_id": slots[0]}).status_code,
            403,
        )

        # Test cannon (25) and mage T2 (20)
        p_cannon = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[1], "unit_type": "cannon"})
        self.assertEqual((p_cannon.status_code, p_cannon.json()["cost_points"], p_cannon.json()["game_points"]), (200, 25, 165))
        p_mage1 = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[2], "unit_type": "mage", "tier": 1})
        self.assertEqual((p_mage1.status_code, p_mage1.json()["cost_points"]), (200, 15))
        p_mage2 = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[3], "unit_type": "mage", "tier": 2})
        self.assertEqual((p_mage2.status_code, p_mage2.json()["cost_points"]), (200, 20))
        p_army4 = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[4], "unit_type": "army", "tier": 4})
        self.assertEqual((p_army4.status_code, p_army4.json()["cost_points"]), (200, 30))
        self.assertEqual(p_army4.json()["game_points"], 100)

        # Admin drastically changes unit prices and sell_refund_percent mid-run!
        changed = self._raw_config_payload(
            archer_cost=99,
            cannon_cost=99,
            sell_refund_percent=10,
            army_tier_costs=[50, 60, 70, 80],
        )
        self.assertEqual(self.post(self.config_url, self.admin, changed).status_code, 200)

        # Selling archer (cost 10) MUST refund floor(10 * 75 / 100) == 7 (snapshot immunity!).
        s_archer = self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[0]})
        self.assertEqual(s_archer.status_code, 200, s_archer.text)
        self.assertEqual((s_archer.json()["refund_points"], s_archer.json()["game_points"]), (7, 107))

        # Selling empty slot rejected (409).
        self.assertEqual(self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[0]}).status_code, 409)

        # Selling cannon (cost 25) MUST refund floor(25 * 75 / 100) == 18 (snapshot immunity!).
        s_cannon = self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[1]})
        self.assertEqual(s_cannon.status_code, 200, s_cannon.text)
        self.assertEqual((s_cannon.json()["refund_points"], s_cannon.json()["game_points"]), (18, 125))

        # Re-placing archer in active run still uses snapshot cost 10, not 99.
        p_archer2 = self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[0], "unit_type": "archer"})
        self.assertEqual((p_archer2.status_code, p_archer2.json()["cost_points"], p_archer2.json()["game_points"]), (200, 10, 115))

        # Test army tiers 1, 2, 3 and insufficient Game Points.
        self.assertEqual(self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[4]}).status_code, 200)
        # game_points = 115 + 22 = 137
        self.assertEqual(
            self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[4], "unit_type": "army", "tier": 1}).json()["cost_points"],
            15,
        )
        self.assertEqual(self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[4]}).status_code, 200)
        self.assertEqual(
            self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[4], "unit_type": "army", "tier": 2}).json()["cost_points"],
            20,
        )
        self.assertEqual(self.post(self.sell_url, self.worker, {"run_id": run_id, "slot_id": slots[4]}).status_code, 200)
        self.assertEqual(
            self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[4], "unit_type": "army", "tier": 3}).json()["cost_points"],
            25,
        )

        # Drain remaining points and verify insufficient Game Points returns 409.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][run_id]["game_points"] = 5
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")
        self.assertEqual(
            self.post(self.place_url, self.worker, {"run_id": run_id, "slot_id": slots[1], "unit_type": "archer"}).status_code,
            409,
        )

    # ═══════════════════════════════════════════════════════════════
    # 5. ALUR 3 GELOMBANG, ANTI-CHEAT, had_unit_in_wave, DEFEAT & ABANDONED
    # ═══════════════════════════════════════════════════════════════

    def test_full_victory_flow_and_anti_cheat_validations(self):
        self.seed_tower_pool(500)
        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        run = tower.start(self.worker, now=t)
        run_id = run["run_id"]
        slot_id = run["map_data"]["slots"][0]["slot_id"]

        # Reject wave_clear while still in prep (409).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(self.worker, run_id, 1, {"mobs_killed": 14, "mobs_leaked": 0}, now=t + timedelta(seconds=10))
        self.assertEqual(ctx.exception.status, 409)

        # Reject wave skip (wave 2 before wave 1).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.start_wave(self.worker, run_id, 2, now=t + timedelta(seconds=1))
        self.assertEqual(ctx.exception.status, 409)

        # Place unit, start wave 1.
        tower.place_unit(self.worker, run_id, slot_id, "archer", 1, now=t + timedelta(seconds=1))
        t_w1 = t + timedelta(seconds=2)
        w1_start = tower.start_wave(self.worker, run_id, 1, now=t_w1)
        self.assertEqual(w1_start["status"], "wave")
        self.assertTrue(w1_start["had_unit_in_wave"])

        # Reject duplicate start_wave (409).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.start_wave(self.worker, run_id, 1, now=t_w1 + timedelta(seconds=1))
        self.assertEqual(ctx.exception.status, 409)

        # Reject instant fake clear (< min_duration_s = 6.8s).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 1, {"mobs_killed": 14, "mobs_leaked": 0}, now=t_w1 + timedelta(seconds=6.0)
            )
        self.assertEqual(ctx.exception.status, 400)

        # Reject bad telemetry sums, types, and fatal leaks.
        for bad in (
            {"mobs_killed": 13, "mobs_leaked": 0},
            {"mobs_killed": 15, "mobs_leaked": 0},
            {"mobs_killed": True, "mobs_leaked": 0},
            {"mobs_killed": -1, "mobs_leaked": 15},
            {"mobs_killed": 4, "mobs_leaked": 10},  # == lives_remaining (10)
            {"mobs_killed": 2, "mobs_leaked": 12},  # > lives_remaining
        ):
            with self.subTest(bad_tel=bad):
                with self.assertRaises(tower.TowerError) as ctx:
                    tower.wave_clear(self.worker, run_id, 1, bad, now=t_w1 + timedelta(seconds=12))
                self.assertEqual(ctx.exception.status, 400)

        # Wave 1 valid clear (2 leaked -> lives = 8, reward = 20).
        c1 = tower.wave_clear(
            self.worker, run_id, 1, {"mobs_killed": 12, "mobs_leaked": 2}, now=t_w1 + timedelta(seconds=8)
        )
        self.assertEqual((c1["status"], c1["next_phase"], c1["current_wave"], c1["lives_remaining"]), ("prep", "prep", 2, 8))
        self.assertEqual((c1["wave_reward_coin"], c1["paid_partial_reward"], c1["balance_coin"]), (20, 20, 980))
        self.assertFalse(c1["had_unit_in_wave"])

        # Wave 2: sell all units mid-wave after starting wave -> wave_clear MUST STILL PASS!
        t_w2 = t_w1 + timedelta(seconds=10)
        tower.start_wave(self.worker, run_id, 2, now=t_w2)
        sold = tower.sell_unit(self.worker, run_id, slot_id, now=t_w2 + timedelta(seconds=3))
        self.assertEqual(sold["placements"], {})
        self.assertTrue(sold["had_unit_in_wave"])
        c2 = tower.wave_clear(
            self.worker, run_id, 2, {"mobs_killed": 18, "mobs_leaked": 0}, now=t_w2 + timedelta(seconds=9)
        )
        self.assertEqual((c2["status"], c2["current_wave"], c2["paid_partial_reward"]), ("prep", 3, 50))
        self.assertFalse(c2["had_unit_in_wave"])

        # Wave 3: NO units at all throughout wave -> mobs_killed > 0 MUST be rejected 400.
        t_w3 = t_w2 + timedelta(seconds=12)
        tower.start_wave(self.worker, run_id, 3, now=t_w3)
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 3, {"mobs_killed": 13, "mobs_leaked": 0}, now=t_w3 + timedelta(seconds=12)
            )
        self.assertEqual(ctx.exception.status, 400)

        # Placing a unit during wave 3 flips had_unit_in_wave = True.
        tower.place_unit(self.worker, run_id, slot_id, "cannon", 1, now=t_w3 + timedelta(seconds=2))
        # Wave 3 min_duration_s = round(8.5 * 0.85, 2) = 7.23s -> 6.5s rejected, 7.5s accepted.
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 3, {"mobs_killed": 13, "mobs_leaked": 0}, now=t_w3 + timedelta(seconds=6.5)
            )
        self.assertEqual(ctx.exception.status, 400)

        # Wave 3 clear closes run directly as victory!
        win = tower.wave_clear(
            self.worker, run_id, 3, {"mobs_killed": 12, "mobs_leaked": 1}, now=t_w3 + timedelta(seconds=7.5)
        )
        self.assertEqual(win["outcome"], "victory")
        self.assertEqual(win["next_phase"], "victory")
        self.assertEqual(win["lives_remaining"], 7)
        self.assertEqual([w["reward_coin"] for w in win["wave_payouts"]], [20, 30, 70])
        self.assertEqual((win["total_reward"], win["entry_cost"], win["net_coin"]), (120, 40, 80))
        self.assertEqual(win["balance_coin"], 1080)
        self.assertEqual(win["released_reservation_coin"], 0)

        # Double claim rejected (409).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 3, {"mobs_killed": 13, "mobs_leaked": 0}, now=t_w3 + timedelta(seconds=10)
            )
        self.assertEqual(ctx.exception.status, 409)
        with self.assertRaises(tower.TowerError) as ctx2:
            tower.finish(self.worker, run_id, "abandoned", now=t_w3 + timedelta(seconds=11))
        self.assertEqual(ctx2.exception.status, 409)

        admin_after = tower.get_state(self.admin, admin=True, now=t_w3 + timedelta(seconds=12))
        self.assertEqual(admin_after["tower_pool_balance"], 500 + 40 - 120)
        self.assertEqual(admin_after["reserved_pool"], 0)
        stats = admin_after["pool_stats"]
        self.assertEqual((stats["total_in"], stats["total_out"], stats["net"]), (40, 120, -80))
        self.assertEqual((stats["rounds_started"], stats["rounds_victory"]), (1, 1))
        self.assertEqual((stats["total_topup"], stats["total_withdraw"]), (0, 0))

    def test_defeat_abandoned_and_zero_kill_leak_duration_guard(self):
        self.seed_tower_pool(1000)
        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)

        # Invalid finish outcome -> 400 (victory is automatic via wave_clear 3).
        r0 = tower.start(self.worker, now=t)
        with self.assertRaises(tower.TowerError) as ctx:
            tower.finish(self.worker, r0["run_id"], "victory", now=t + timedelta(seconds=5))
        self.assertEqual(ctx.exception.status, 400)

        # Abandoned from 'prep' keeps zero partial reward.
        f0 = tower.finish(self.worker, r0["run_id"], "abandoned", now=t + timedelta(seconds=5))
        self.assertEqual((f0["outcome"], f0["paid_partial_reward"], f0["released_reservation_coin"]), ("abandoned", 0, 120))
        self.assertEqual(f0["net_coin"], -40)

        # Defeat from 'wave' after clearing wave 1 keeps partial reward 20.
        t2 = t + timedelta(seconds=10)
        r1 = tower.start(self.worker, now=t2)
        slot_id = r1["map_data"]["slots"][0]["slot_id"]
        tower.place_unit(self.worker, r1["run_id"], slot_id, "archer", 1, now=t2 + timedelta(seconds=1))
        tower.start_wave(self.worker, r1["run_id"], 1, now=t2 + timedelta(seconds=2))
        tower.wave_clear(self.worker, r1["run_id"], 1, {"mobs_killed": 14, "mobs_leaked": 0}, now=t2 + timedelta(seconds=12))
        tower.start_wave(self.worker, r1["run_id"], 2, now=t2 + timedelta(seconds=14))
        f1 = tower.finish(self.worker, r1["run_id"], "defeat", now=t2 + timedelta(seconds=20))
        self.assertEqual((f1["outcome"], f1["paid_partial_reward"], f1["released_reservation_coin"]), ("defeat", 20, 100))
        self.assertEqual(f1["net_coin"], -20)
        self.assertEqual(f1["balance_coin"], 1000 - 40 - 40 + 20)

        # Zero-kill leak-only wave clear uses traversal duration floor.
        t3 = t2 + timedelta(seconds=30)
        r2 = tower.start(self.worker, now=t3)
        tower.start_wave(self.worker, r2["run_id"], 1, now=t3 + timedelta(seconds=1))
        # Wave 1 has 14 mobs and lives_remaining=10, so test on wave with high base_lives.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][r2["run_id"]]["lives_remaining"] = 20
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")
        # 8.0s passes base_min (6.8s) but fails zero-kill traversal floor.
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, r2["run_id"], 1, {"mobs_killed": 0, "mobs_leaked": 14}, now=t3 + timedelta(seconds=9)
            )
        self.assertEqual(ctx.exception.status, 400)
        ok_leak = tower.wave_clear(
            self.worker, r2["run_id"], 1, {"mobs_killed": 0, "mobs_leaked": 14}, now=t3 + timedelta(seconds=35)
        )
        self.assertEqual(ok_leak["lives_remaining"], 6)

    # ═══════════════════════════════════════════════════════════════
    # 6. ADMIN CONFIG, TRANSFER KAS, ROLLBACK, AUTH, PRIVASI & AUDIT
    # ═══════════════════════════════════════════════════════════════

    def test_admin_config_validation_backward_compat_and_revision_conflict(self):
        # Partial legacy config without new unit cost keys loads with defaults.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_config"] = {"entry_cost": 55, "revision": 2}
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")
        loaded = self.get(self.config_url, self.admin).json()
        self.assertEqual(loaded["revision"], 2)
        self.assertEqual(loaded["entry_cost"], 55)
        self.assertEqual(loaded["archer_cost"], 10)
        self.assertEqual(loaded["mage_tier_costs"], [15, 20])
        self.assertEqual(loaded["army_tier_costs"], [15, 20, 25, 30])

        invalid_updates = [
            {"enabled": "yes"},
            {"entry_cost": 0},
            {"entry_cost": True},
            {"entry_cost": 40.5},
            {"starting_points": 9},
            {"base_lives": 0},
            {"base_lives": 51},
            {"sell_refund_percent": 9},
            {"sell_refund_percent": 101},
            {"wave_rewards": [10, 20]},
            {"wave_rewards": [10, 20, -1]},
            {"wave_rewards": [10, True, 30]},
            {"archer_cost": 0},
            {"cannon_cost": -5},
            {"mage_tier_costs": [20, 15]},  # decreasing
            {"mage_tier_costs": [15]},
            {"army_tier_costs": [15, 25, 20, 30]},  # decreasing
            {"army_tier_costs": [15, 20, 25]},
            {"unknown_field": 1},
        ]
        for bad in invalid_updates:
            with self.subTest(bad_cfg=bad):
                resp = self.post(self.config_url, self.admin, self._raw_config_payload(**bad))
                self.assertEqual(resp.status_code, 400, resp.text)

        valid = self._raw_config_payload(
            enabled=False,
            entry_cost=30,
            starting_points=120,
            base_lives=15,
            sell_refund_percent=80,
            wave_rewards=[15, 25, 60],
            archer_cost=12,
            mage_tier_costs=[18, 24],
            cannon_cost=28,
            army_tier_costs=[16, 22, 28, 34],
        )
        res = self.post(self.config_url, self.admin, valid)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["revision"], 3)
        self.assertEqual(res.json()["max_active_payout"], 0)
        self.assertFalse(res.json()["pool_low"])
        self.assertEqual(res.json()["total_max_reward"], 100)

        # Stale revision -> 409.
        stale = self.post(self.config_url, self.admin, self._raw_config_payload(revision=2, entry_cost=25))
        self.assertEqual(stale.status_code, 409)

        # Starting while disabled -> 422.
        self.seed_tower_pool(500)
        self.assertEqual(self.post(self.start_url, self.worker, {}).status_code, 422)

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
        self.assertEqual((res_in.json()["tower_pool_balance"], res_in.json()["main_pool_balance"]), (200, 100))
        self.assertEqual(res_in.json()["pool_stats"]["total_topup"], 200)
        self.assertEqual(res_in.json()["pool_stats"]["total_in"], 0)
        self.assertEqual(res_in.json()["pool_stats"]["net"], 0)

        pool_status = work_coin_pool.get_pool_status(data_folder=self.data)
        self.assertEqual((pool_status["balance_coin"], pool_status["pool_invariant_delta"]), (100, 0))

        # Withdraw part back; verify separation from round economy stats.
        res_out = self.post(self.withdraw_url, self.admin, {"amount": 40})
        self.assertEqual(res_out.status_code, 200, res_out.text)
        self.assertEqual((res_out.json()["tower_pool_balance"], res_out.json()["main_pool_balance"]), (160, 140))
        self.assertEqual(res_out.json()["pool_stats"]["total_withdraw"], 40)
        self.assertEqual(res_out.json()["pool_stats"]["total_out"], 0)
        self.assertEqual(res_out.json()["pool_stats"]["net"], 0)

        # Rollback work_coin_pool.json bytes if _commit() fails.
        pool_bytes_before = self.pool_path.read_bytes()
        profiles_bytes_before = self.profiles.read_bytes()
        with patch.object(tower, "write_json_atomic", side_effect=OSError("synthetic tower commit fail")):
            fail_resp = self.post(self.topup_url, self.admin, {"amount": 25})
        self.assertEqual(fail_resp.status_code, 503)
        self.assertEqual(self.pool_path.read_bytes(), pool_bytes_before)
        self.assertEqual(self.profiles.read_bytes(), profiles_bytes_before)

        # Validate strict int check on tower_pool_transfer_net_coin in work_coin_pool.
        raw_pool = json.loads(self.pool_path.read_text(encoding="utf-8"))
        for bad_net in (True, 1.5, "10"):
            broken = {**raw_pool, "tower_pool_transfer_net_coin": bad_net}
            with self.assertRaises(work_coin_pool.WorkCoinPoolStorageError):
                work_coin_pool._validate_loaded_state(broken)

    def test_auth_csrf_privacy_and_audit_export_categories(self):
        # 401 without session
        self.assertEqual(self.get(self.state_url, "").status_code, 401)
        self.assertEqual(self.get(self.config_url, "").status_code, 401)
        for url in (
            self.start_url, self.place_url, self.sell_url,
            self.wave_start_url, self.wave_clear_url, self.finish_url,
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
            "tower_pool_balance", "reserved_pool", "available_pool",
            "main_pool_balance", "pool_stats", "pool_low", "max_active_payout",
            "active_runs_count", "revision",
        ):
            self.assertNotIn(secret_key, worker_state)

        # Admin GET /state includes internal pool metrics without creating a new worker profile.
        profiles_before = set(json.loads(self.profiles.read_text(encoding="utf-8"))["profiles"].keys())
        admin_state = self.get(self.state_url, self.admin).json()
        profiles_after = set(json.loads(self.profiles.read_text(encoding="utf-8"))["profiles"].keys())
        self.assertEqual(profiles_before, profiles_after)
        self.assertNotIn("admin_tes", profiles_after)
        for admin_key in (
            "tower_pool_balance", "reserved_pool", "available_pool",
            "main_pool_balance", "pool_stats", "pool_low", "max_active_payout",
            "active_runs_count", "revision", "balance_coin", "active_run",
        ):
            self.assertIn(admin_key, admin_state)
        self.assertEqual(admin_state["balance_coin"], 0)
        self.assertIsNone(admin_state["active_run"])

        # Generate all 6 audit categories and verify work_tower_audit.jsonl export.
        self.seed_main_pool(500)
        self.post(self.topup_url, self.admin, {"amount": 300})
        cfg = self._raw_config_payload(entry_cost=35)
        self.post(self.config_url, self.admin, cfg)

        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        r1 = tower.start(self.worker, now=t)
        slot_id = r1["map_data"]["slots"][0]["slot_id"]
        tower.place_unit(self.worker, r1["run_id"], slot_id, "archer", 1, now=t + timedelta(seconds=1))
        tower.start_wave(self.worker, r1["run_id"], 1, now=t + timedelta(seconds=2))
        tower.wave_clear(self.worker, r1["run_id"], 1, {"mobs_killed": 14, "mobs_leaked": 0}, now=t + timedelta(seconds=12))
        tower.finish(self.worker, r1["run_id"], "abandoned", now=t + timedelta(seconds=15))

        r2 = tower.start(self.other_worker, now=t + timedelta(seconds=20))
        tower.cleanup_expired_runs(now=t + timedelta(seconds=930))
        self.assertIsNotNone(r2["run_id"])

        entries = self._audit_entries()
        categories = {entry["category"] for entry in entries}
        self.assertEqual(categories, set(tower.AUDIT_CATEGORIES))
        for entry in entries:
            self.assertIn("tower_pool_before_coin", entry)
            self.assertIn("tower_pool_after_coin", entry)
            self.assertIn("tower_pool_delta_coin", entry)


if __name__ == "__main__":
    unittest.main()
