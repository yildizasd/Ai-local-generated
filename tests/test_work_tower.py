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
        self.rally_url = "/work/api/tower/rally"
        self.sell_url = "/work/api/tower/sell"
        self.wave_start_url = "/work/api/tower/wave-start"
        self.wave_kills_url = "/work/api/tower/wave-kills"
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
            "mob_kill_points",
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
        self.assertNotEqual(m1["paths"], m3["paths"])

        ms1 = tower.generate_tower_map("seed-alpha")
        ms2 = tower.generate_tower_map("seed-alpha")
        ms3 = tower.generate_tower_map("seed-beta")
        self.assertEqual(ms1, ms2)
        self.assertNotEqual(ms1["paths"], ms3["paths"])

        with self.assertRaises(tower.TowerError) as ctx:
            tower.generate_tower_map(True)
        self.assertEqual(ctx.exception.status, 400)

        biome_labels = {"forest": "Hutan", "desert": "Gurun", "snow": "Salju"}
        orientations = {
            "left_to_right": (0, 0.0, 960.0, "left", "right", ["Jalur Atas", "Jalur Bawah"]),
            "right_to_left": (0, 960.0, 0.0, "right", "left", ["Jalur Atas", "Jalur Bawah"]),
            "bottom_to_top": (1, 540.0, 0.0, "bottom", "top", ["Jalur Kiri", "Jalur Kanan"]),
            "top_to_bottom": (1, 0.0, 540.0, "top", "bottom", ["Jalur Kiri", "Jalur Kanan"]),
        }
        archetype_labels = {
            "classic_merge": "Klasik Kembar",
            "asymmetric_split": "Pincang Asimetris",
            "early_merge_serpent": "Serpentin Panjang",
            "wide_flank": "Sayap Lebar",
            "organic_scurve": "Lembah Berliku",
        }
        combinations_seen = set()
        boss_lanes_seen = set()
        for seed in list(range(1, 401)) + [f"str-{i}" for i in range(20)]:
            with self.subTest(seed=seed):
                mp = tower.generate_tower_map(seed)
                self.assertEqual(mp["width"], 960)
                self.assertEqual(mp["height"], 540)
                self.assertEqual(mp["path_width"], tower.PATH_WIDTH)
                self.assertEqual(mp["slot_radius"], 24)
                self.assertEqual(len(mp["paths"]), 2)
                self.assertEqual([p["path_id"] for p in mp["paths"]], ["lane_0", "lane_1"])
                self.assertEqual(mp["biome_label"], biome_labels[mp["biome"]])
                direction = mp["direction"]
                axis, spawn, base, spawn_edge, base_edge, labels = orientations[direction]
                cross_axis = 1 - axis
                axis_size = (960.0, 540.0)[axis]
                cross_size = (960.0, 540.0)[cross_axis]
                archetype = mp["archetype"]
                self.assertEqual(mp["archetype_label"], archetype_labels[archetype])
                combinations_seen.add((archetype, direction, mp["biome"]))
                self.assertEqual((mp["spawn_edge"], mp["base_edge"]), (spawn_edge, base_edge))
                self.assertEqual([p["label"] for p in mp["paths"]], labels)
                merge = (mp["merge_point"]["x"], mp["merge_point"]["y"])
                self.assertTrue(60.0 <= merge[axis] <= axis_size - 60.0)
                self.assertTrue(40.0 <= merge[cross_axis] <= cross_size - 40.0)

                # Backward-compatible fallback matches paths[0].
                self.assertEqual(mp["path_points"], mp["paths"][0]["path_points"])
                self.assertEqual(mp["path_length"], mp["paths"][0]["path_length"])

                polylines = []
                for p in mp["paths"]:
                    pts = [(pt["x"], pt["y"]) for pt in p["path_points"]]
                    actual_length = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
                    self.assertGreaterEqual(actual_length, 920.0)
                    self.assertEqual(p["path_length"], round(actual_length, 1))
                    self.assertLessEqual(len(pts), 72)
                    self.assertTrue(any(0 < math.dist(a, b) <= 20 and a[0] != b[0] and a[1] != b[1]
                                        for a, b in zip(pts, pts[1:])))
                    self.assertEqual(pts[0][axis], spawn)
                    self.assertEqual(pts[-1][axis], base)
                    self.assertEqual(p["path_points"][-1], mp["base_point"])
                    self.assertEqual(p["spawn_x"], pts[0][0])
                    self.assertEqual(p["spawn_y"], pts[0][1])
                    self.assertIn(merge, pts[1:-1])
                    for pt in pts[1:-1]:
                        self.assertTrue(0.0 < pt[axis] < axis_size)
                    for pt in pts:
                        self.assertTrue(40.0 <= pt[cross_axis] <= cross_size - 40.0)
                    polylines.append((p["path_id"], pts))

                # Both lanes share the exact trunk starting at merge_point.
                l0_pts = polylines[0][1]
                l1_pts = polylines[1][1]
                self.assertLess(l0_pts[0][cross_axis], merge[cross_axis])
                self.assertGreater(l1_pts[0][cross_axis], merge[cross_axis])
                self.assertGreaterEqual(l1_pts[0][cross_axis] - l0_pts[0][cross_axis], tower.PATH_WIDTH)
                m0_idx = l0_pts.index(merge)
                m1_idx = l1_pts.index(merge)
                trunk = l0_pts[m0_idx:]
                self.assertEqual(trunk, l1_pts[m1_idx:])
                merge_fraction = abs(merge[axis] - spawn) / axis_size
                if archetype == "early_merge_serpent":
                    self.assertTrue(0.299 <= merge_fraction <= 0.381)
                    self.assertGreater(sum(math.dist(a, b) for a, b in zip(trunk, trunk[1:])),
                                       max(p["path_length"] for p in mp["paths"]) / 2)
                elif archetype == "wide_flank":
                    self.assertTrue(0.679 <= merge_fraction <= 0.761)
                    self.assertLess(min(pt[cross_axis] for pt in l0_pts[:m0_idx]), 0.15 * cross_size)
                    self.assertGreater(max(pt[cross_axis] for pt in l1_pts[:m1_idx]), 0.85 * cross_size)
                elif archetype == "asymmetric_split":
                    self.assertGreaterEqual(abs(mp["paths"][0]["path_length"] - mp["paths"][1]["path_length"]), 180)

                self.assertTrue(6 <= len(mp["slots"]) <= 9, f"slot count={len(mp['slots'])}")
                slots = mp["slots"]
                for i, slot in enumerate(slots):
                    sx, sy = slot["x"], slot["y"]
                    self.assertTrue(48.0 <= sx <= 912.0)
                    self.assertTrue(48.0 <= sy <= 492.0)
                    self.assertIn(slot["nearest_path_id"], ("lane_0", "lane_1"))
                    nearest = (slot["nearest_path_x"], slot["nearest_path_y"])
                    self.assertTrue(60.0 <= nearest[axis] <= axis_size - 60.0)
                    self.assertTrue(28.0 <= nearest[cross_axis] <= cross_size - 28.0)
                    best_id, best_dist, best_seg, qx, qy = tower._closest_point_on_polylines(sx, sy, polylines)
                    self.assertEqual(slot["nearest_path_id"], best_id)
                    self.assertEqual(slot["nearest_path_index"], best_seg)
                    self.assertGreaterEqual(best_dist, tower.MIN_SLOT_PATH_DIST)
                    self.assertLessEqual(best_dist, tower.MAX_SLOT_PATH_DIST)
                    self.assertAlmostEqual(slot["nearest_path_x"], round(qx, 1), places=1)
                    self.assertAlmostEqual(slot["nearest_path_y"], round(qy, 1), places=1)
                    # Verify safe clearance from BOTH lanes, not just the nearest one.
                    for _, pts in polylines:
                        lane_dist, _, _, _ = tower._closest_point_on_polyline(sx, sy, pts)
                        self.assertGreaterEqual(lane_dist, tower.MIN_SLOT_PATH_DIST)
                    for other in slots[i + 1:]:
                        self.assertGreaterEqual(
                            math.hypot(sx - other["x"], sy - other["y"]),
                            tower.MIN_SLOT_SEPARATION,
                        )

                ws = tower._build_wave_specs(tower._DEFAULT_CONFIG, map_seed=seed)
                for w in ws:
                    lane_set = {g["lane_index"] for g in w["groups"]}
                    self.assertEqual(lane_set, {0, 1})
                    for g in w["groups"]:
                        self.assertEqual(g["path_id"], f"lane_{g['lane_index']}")
                boss_lanes_seen.add(ws[2]["boss_lane_index"])
        self.assertEqual(boss_lanes_seen, {0, 1})
        self.assertEqual(combinations_seen, {
            (archetype, direction, biome)
            for archetype in archetype_labels for direction in orientations for biome in biome_labels
        })

    def test_map_retries_slots_before_using_classic_fallback(self):
        find_slots = tower._generate_map_slots
        failed_attempts = 0

        def sparse_layout(*args):
            nonlocal failed_attempts
            failed_attempts += 1
            slots = find_slots(*args)
            return slots[:5] if failed_attempts <= 5 else slots

        with patch.object(tower, "_generate_map_slots", side_effect=sparse_layout):
            fallback = tower.generate_tower_map(1)
        original = tower.generate_tower_map(1)
        self.assertEqual(original["archetype"], "organic_scurve")
        self.assertEqual(fallback["archetype"], "classic_merge")
        self.assertNotEqual(fallback["paths"], original["paths"])
        for field in ("map_seed", "biome", "direction"):
            self.assertEqual(fallback[field], original[field])
        self.assertGreaterEqual(len(fallback["slots"]), tower.MIN_SLOTS)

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
        self.assertEqual(worker_state["unit_specs"]["army"]["rally_command_range"], 150)
        self.assertEqual(worker_state["max_game_speed"], 2.0)
        self.assertEqual(worker_state["allowed_speeds"], [1.0, 1.5, 2.0])
        self.assertEqual(worker_state["mob_kill_points"], tower.DEFAULT_MOB_KILL_POINTS)
        self.assertEqual(len(worker_state["wave_specs"]), 3)
        # Uniform ~85% min_duration_s at 2x speed across waves 1, 2, 3
        for ws in worker_state["wave_specs"]:
            self.assertAlmostEqual(
                ws["min_duration_s"],
                round(((ws["spawn_span_ms"] / 1000.0) / 2.0) * 0.85, 2),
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
        self.assertTrue(6 <= len(run["map_data"]["slots"]) <= 9)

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

        # Reject instant fake clear (< min_duration_s at 2x speed).
        w1_min = run["wave_specs"][0]["min_duration_s"]
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 1, {"mobs_killed": 14, "mobs_leaked": 0}, now=t_w1 + timedelta(seconds=w1_min - 0.5)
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

        # Wave 1 valid clear at 2x speed (2 leaked -> lives = 8, reward = 20).
        c1 = tower.wave_clear(
            self.worker, run_id, 1, {"mobs_killed": 12, "mobs_leaked": 2}, now=t_w1 + timedelta(seconds=w1_min + 0.2)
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
        tower.place_unit(self.worker, run_id, slot_id, "cannon", 1, now=t_w3 + timedelta(seconds=1))
        # Wave 3 min_duration_s = round((8.5 / 2.0) * 0.85, 2) = 3.61s -> 3.0s rejected, 3.8s accepted.
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, run_id, 3, {"mobs_killed": 13, "mobs_leaked": 0}, now=t_w3 + timedelta(seconds=3.0)
            )
        self.assertEqual(ctx.exception.status, 400)

        # Wave 3 clear closes run directly as victory!
        win = tower.wave_clear(
            self.worker, run_id, 3, {"mobs_killed": 12, "mobs_leaked": 1}, now=t_w3 + timedelta(seconds=3.8)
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

        # Zero-kill leak-only wave clear uses traversal duration floor scaled by 2x speed.
        t3 = t2 + timedelta(seconds=30)
        with patch.object(tower.secrets, "randbits", return_value=0):
            r2 = tower.start(self.worker, now=t3)
        self.assertEqual(r2["map_data"]["direction"], "bottom_to_top")
        wave_started = t3 + timedelta(seconds=1)
        tower.start_wave(self.worker, r2["run_id"], 1, now=wave_started)
        # Wave 1 has 14 mobs and lives_remaining=10, so test on wave with high base_lives.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][r2["run_id"]]["lives_remaining"] = 20
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")
        wave = r2["wave_specs"][0]
        shortest, longest = sorted(p["path_length"] for p in r2["map_data"]["paths"])
        seconds_per_px = tower._LEAK_TRAVERSAL_RATIO / (wave["max_speed"] * tower.MAX_GAME_SPEED)
        shortest_floor = round(wave["min_duration_s"] + shortest * seconds_per_px, 2)
        longest_floor = round(wave["min_duration_s"] + longest * seconds_per_px, 2)
        self.assertLess(shortest_floor, longest_floor)
        with self.assertRaises(tower.TowerError) as ctx:
            tower.wave_clear(
                self.worker, r2["run_id"], 1, {"mobs_killed": 0, "mobs_leaked": 14},
                now=wave_started + timedelta(seconds=shortest_floor - 0.01),
            )
        self.assertEqual(ctx.exception.status, 400)
        ok_leak = tower.wave_clear(
            self.worker, r2["run_id"], 1, {"mobs_killed": 0, "mobs_leaked": 14},
            now=wave_started + timedelta(seconds=shortest_floor),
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
        self.assertEqual(loaded["mob_kill_points"], tower.DEFAULT_MOB_KILL_POINTS)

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
            {"mob_kill_points": "invalid"},
            {"mob_kill_points": {**tower.DEFAULT_MOB_KILL_POINTS, "standard": -1}},
            {"mob_kill_points": {**tower.DEFAULT_MOB_KILL_POINTS, "runner": True}},
            {"mob_kill_points": {**tower.DEFAULT_MOB_KILL_POINTS, "boss": 15.5}},
            {"mob_kill_points": {"standard": 2}},  # missing keys
            {"mob_kill_points": {**tower.DEFAULT_MOB_KILL_POINTS, "ghost": 5}},  # unknown key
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
            self.start_url, self.place_url, self.rally_url, self.sell_url,
            self.wave_start_url, self.wave_kills_url, self.wave_clear_url, self.finish_url,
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

    # ═══════════════════════════════════════════════════════════════
    # 7. EKONOMI POIN KILL MUSUH (SERVER-AUTHORITATIVE) & ANTI-CHEAT
    # ═══════════════════════════════════════════════════════════════

    def test_mob_kill_points_snapshot_and_legacy_fallback(self):
        expected_kp = {
            "standard": 2,
            "runner": 2,
            "swarm": 1,
            "armored": 4,
            "heavy": 5,
            "boss": 15,
        }
        for mob_type, kp in expected_kp.items():
            self.assertEqual(tower.MOB_SPECS[mob_type]["kill_points"], kp)

        ws_state = self.get(self.state_url, self.worker).json()
        admin_state = self.get(self.config_url, self.admin).json()
        self.assertEqual(ws_state["mob_kill_points"], expected_kp)
        self.assertEqual(admin_state["mob_kill_points"], expected_kp)
        for mob_type, kp in expected_kp.items():
            self.assertEqual(ws_state["mob_specs"][mob_type]["kill_points"], kp)

        self.seed_tower_pool(500)
        t0 = datetime.now(timezone.utc) - timedelta(seconds=30)
        run = tower.start(self.worker, now=t0)
        run_id = run["run_id"]
        for mob_type, kp in expected_kp.items():
            self.assertEqual(run["mob_specs"][mob_type]["kill_points"], kp)
        self.assertEqual(run["wave_kills_claimed"], {})
        self.assertEqual(run["wave_points_earned"], 0)

        # Verify wave_specs groups also carry kill_points.
        for ws in run["wave_specs"]:
            for grp in ws["groups"]:
                self.assertEqual(grp["kill_points"], expected_kp[grp["mob_type"]])

        # Admin updates mob_kill_points mid-run -> active run MUST keep snapshot values!
        new_kp = {
            "standard": 9,
            "runner": 8,
            "swarm": 5,
            "armored": 12,
            "heavy": 20,
            "boss": 50,
        }
        cfg_res = self.post(self.config_url, self.admin, self._raw_config_payload(mob_kill_points=new_kp))
        self.assertEqual(cfg_res.status_code, 200, cfg_res.text)
        self.assertEqual(self.get(self.state_url, self.worker).json()["mob_kill_points"], new_kp)

        slot_id = run["map_data"]["slots"][0]["slot_id"]
        tower.place_unit(self.worker, run_id, slot_id, "archer", 1, now=t0 + timedelta(seconds=1))
        tower.start_wave(self.worker, run_id, 1, now=t0 + timedelta(seconds=2))
        snap_claim = tower.claim_wave_kills(
            self.worker, run_id, 1, {"standard": 2}, now=t0 + timedelta(seconds=6)
        )
        # Uses snapshot standard=2 (NOT new admin standard=9) => +4 points.
        self.assertEqual(snap_claim["earned_points"], 4)
        self.assertEqual(snap_claim["game_points"], 94)

        # Legacy snapshot without mob_specs / kill_points safely falls back to 0.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][run_id].pop("mob_specs", None)
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        res_legacy = tower.claim_wave_kills(
            self.worker, run_id, 1, {"standard": 1}, now=t0 + timedelta(seconds=8)
        )
        self.assertEqual(res_legacy["earned_points"], 0)
        self.assertEqual(res_legacy["game_points"], 94)
        self.assertEqual(res_legacy["wave_kills_claimed"], {"standard": 3})

    def test_wave_kills_claim_atomic_place_and_wave_clear_reconciliation(self):
        self.seed_tower_pool(500)
        t = datetime.now(timezone.utc) - timedelta(seconds=30)
        run = tower.start(self.worker, now=t)
        run_id = run["run_id"]
        slots = [s["slot_id"] for s in run["map_data"]["slots"]]

        # Start wave 1 with 1 archer placed (100 - 10 = 90 points).
        tower.place_unit(self.worker, run_id, slots[0], "archer", 1, now=t + timedelta(seconds=1))
        t_w1 = t + timedelta(seconds=2)
        tower.start_wave(self.worker, run_id, 1, now=t_w1)

        # Periodic claim via /wave-kills at 2x speed after 3s (game time = 7s w/ +1s tol).
        k_res = tower.claim_wave_kills(
            self.worker,
            run_id,
            1,
            {"standard": 3, "runner": 1},
            now=t_w1 + timedelta(seconds=3),
        )
        # 3 * 2 + 1 * 2 = 8 points
        self.assertEqual(k_res["earned_points"], 8)
        self.assertEqual(k_res["game_points"], 98)
        self.assertEqual(k_res["wave_kills_claimed"], {"standard": 3, "runner": 1})
        self.assertEqual(k_res["wave_points_earned"], 8)

        # HTTP POST /wave-kills endpoint works and respects CSRF / auth / ownership.
        self.assertEqual(
            self.post(self.wave_kills_url, self.worker, {"run_id": run_id, "wave_index": 1, "kills": {}}, with_csrf=False).status_code,
            403,
        )
        self.assertEqual(
            self.post(self.wave_kills_url, self.other_worker, {"run_id": run_id, "wave_index": 1, "kills": {"standard": 1}}).status_code,
            403,
        )
        http_wk = self.post(
            self.wave_kills_url,
            self.worker,
            {"run_id": run_id, "wave_index": 1, "kills": {"runner": 1}},
        )
        self.assertEqual(http_wk.status_code, 200, http_wk.text)
        self.assertEqual(http_wk.json()["earned_points"], 2)
        self.assertEqual(http_wk.json()["wave_kills_claimed"], {"standard": 3, "runner": 2})

        # Atomic claim_kills inside place_unit: drain game_points to 8, buy archer (cost 10)
        # using 1 newly killed standard (+2) => 8 + 2 - 10 = 0 (no 409!).
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][run_id]["game_points"] = 8
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        placed = self.post(
            self.place_url,
            self.worker,
            {
                "run_id": run_id,
                "slot_id": slots[1],
                "unit_type": "archer",
                "tier": 1,
                "claim_kills": {"standard": 1},
            },
        )
        self.assertEqual(placed.status_code, 200, placed.text)
        placed_json = placed.json()
        self.assertEqual(placed_json["earned_points"], 2)
        self.assertEqual(placed_json["game_points"], 0)
        self.assertEqual(placed_json["wave_kills_claimed"], {"standard": 4, "runner": 2})
        self.assertEqual(placed_json["wave_points_earned"], 12)

        # Reconcile remaining kills via wave_clear with kills_by_type & leaks_by_type.
        # Wave 1 composition: 8 standard, 6 runner. Suppose 7 standard killed (1 leaked), 5 runner killed (1 leaked).
        # Already claimed: 4 standard, 2 runner => remaining delta: 3 standard (+6) + 3 runner (+6) = +12.
        cleared = self.post(
            self.wave_clear_url,
            self.worker,
            {
                "run_id": run_id,
                "wave_index": 1,
                "telemetry": {
                    "mobs_killed": 12,
                    "mobs_leaked": 2,
                    "kills_by_type": {"standard": 7, "runner": 5},
                    "leaks_by_type": {"standard": 1, "runner": 1},
                },
            },
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        cleared_json = cleared.json()
        self.assertEqual(cleared_json["game_points"], 12)
        self.assertEqual(cleared_json["wave_kills_claimed"], {"standard": 7, "runner": 5})
        self.assertEqual(cleared_json["wave_points_earned"], 24)

        # HTTP wave-kills after entering prep is rejected (409).
        http_prep_claim = self.post(
            self.wave_kills_url,
            self.worker,
            {"run_id": run_id, "wave_index": 2, "kills": {"swarm": 1}},
        )
        self.assertEqual(http_prep_claim.status_code, 409)

        # Legacy wave_clear without kills_by_type / leaks_by_type awards 0 extra kill points.
        t_w2 = datetime.now(timezone.utc) - timedelta(seconds=12)
        tower.start_wave(self.worker, run_id, 2, now=t_w2)
        cleared2 = tower.wave_clear(
            self.worker,
            run_id,
            2,
            {"mobs_killed": 18, "mobs_leaked": 0},
            now=t_w2 + timedelta(seconds=5),
        )
        self.assertEqual(cleared2["game_points"], 12)
        self.assertEqual(cleared2["wave_points_earned"], 0)

    def test_kill_point_anti_cheat_rejections(self):
        self.seed_tower_pool(500)
        t = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        run = tower.start(self.worker, now=t)
        run_id = run["run_id"]
        slots = [s["slot_id"] for s in run["map_data"]["slots"]]

        # Start wave 1 WITHOUT any unit placed.
        t_w1 = t + timedelta(seconds=1)
        tower.start_wave(self.worker, run_id, 1, now=t_w1)

        # Reject claim without had_unit_in_wave (400).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.claim_wave_kills(self.worker, run_id, 1, {"standard": 1}, now=t_w1 + timedelta(seconds=5))
        self.assertEqual(ctx.exception.status, 400)

        # Place unit mid-wave (flips had_unit_in_wave = True).
        tower.place_unit(self.worker, run_id, slots[0], "archer", 1, now=t_w1 + timedelta(seconds=0.5))

        # Reject claim before spawn schedule even at 2x speed:
        # runner start_delay_ms=4500; at elapsed=1.0s => game_ms=(1.0*2+1.0)*1000=3000 < 4500.
        with self.assertRaises(tower.TowerError) as ctx:
            tower.claim_wave_kills(self.worker, run_id, 1, {"runner": 1}, now=t_w1 + timedelta(seconds=1.0))
        self.assertEqual(ctx.exception.status, 400)

        # At elapsed=2.0s => game_ms=(2.0*2+1.0)*1000=5000 >= 4500 -> runner claim allowed!
        ok_2x = tower.claim_wave_kills(self.worker, run_id, 1, {"runner": 1}, now=t_w1 + timedelta(seconds=2.0))
        self.assertEqual(ok_2x["earned_points"], 2)

        # Reject unknown mob_type in wave 1 (400).
        with self.assertRaises(tower.TowerError) as ctx:
            tower.claim_wave_kills(self.worker, run_id, 1, {"boss": 1}, now=t_w1 + timedelta(seconds=20))
        self.assertEqual(ctx.exception.status, 400)

        # Reject non-strict int values (400).
        for bad_val in (True, -1, 1.5, "1"):
            with self.subTest(bad_kill_val=bad_val):
                with self.assertRaises(tower.TowerError) as ctx:
                    tower.claim_wave_kills(self.worker, run_id, 1, {"standard": bad_val}, now=t_w1 + timedelta(seconds=20))
                self.assertEqual(ctx.exception.status, 400)

        # Reject over-claim exceeding wave composition (standard max is 8).
        tower.claim_wave_kills(self.worker, run_id, 1, {"standard": 5}, now=t_w1 + timedelta(seconds=20))
        with self.assertRaises(tower.TowerError) as ctx:
            tower.claim_wave_kills(self.worker, run_id, 1, {"standard": 4}, now=t_w1 + timedelta(seconds=22))
        self.assertEqual(ctx.exception.status, 400)

        # Reject atomic claim_kills rollback if points still insufficient (does NOT mutate wave_kills_claimed).
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][run_id]["game_points"] = 0
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")
        with self.assertRaises(tower.TowerError) as ctx:
            tower.place_unit(
                self.worker,
                run_id,
                slots[1],
                "cannon",
                1,
                claim_kills={"standard": 1},
                now=t_w1 + timedelta(seconds=23),
            )
        self.assertEqual(ctx.exception.status, 409)
        state_after_fail = tower.get_state(self.worker, admin=False, now=t_w1 + timedelta(seconds=23))
        self.assertEqual(state_after_fail["active_run"]["wave_kills_claimed"], {"runner": 1, "standard": 5})
        self.assertEqual(state_after_fail["active_run"]["game_points"], 0)

        # Reject wave_clear with mismatched kills_by_type + leaks_by_type or claimed > kills_by_type.
        bad_clears = (
            {"mobs_killed": 14, "mobs_leaked": 0, "kills_by_type": {"standard": 8, "runner": 6}},  # missing leaks
            {"mobs_killed": 14, "mobs_leaked": 0, "kills_by_type": {"standard": 7, "runner": 7}, "leaks_by_type": {"standard": 1, "runner": 0}},
            {"mobs_killed": 10, "mobs_leaked": 4, "kills_by_type": {"standard": 4, "runner": 6}, "leaks_by_type": {"standard": 4, "runner": 0}},  # claimed standard=5 > 4
            {"mobs_killed": 13, "mobs_leaked": 1, "kills_by_type": {"standard": 8, "runner": 6}, "leaks_by_type": {"standard": 0, "runner": 0}},  # sum mismatch
        )
        for bad_tel in bad_clears:
            with self.subTest(bad_clear=bad_tel):
                with self.assertRaises(tower.TowerError) as ctx:
                    tower.wave_clear(self.worker, run_id, 1, bad_tel, now=t_w1 + timedelta(seconds=25))
                self.assertEqual(ctx.exception.status, 400)

    # ═══════════════════════════════════════════════════════════════
    # 8. RALLY POINT KUSTOM ARMY (PLACE & POST /rally) + LEGACY COMPAT
    # ═══════════════════════════════════════════════════════════════

    def _find_valid_rally_target(self, map_data: dict, slot: dict, *, min_shift: float = 10.0):
        sx, sy = float(slot["x"]), float(slot["y"])
        best = None
        for p in map_data["paths"]:
            pts = [(float(pt["x"]), float(pt["y"])) for pt in p["path_points"]]
            for i in range(len(pts) - 1):
                ax, ay = pts[i]
                bx, by = pts[i + 1]
                for step in range(0, 11):
                    frac = step / 10.0
                    qx = round(ax + (bx - ax) * frac, 1)
                    qy = round(ay + (by - ay) * frac, 1)
                    if not tower._is_safe_rally_point(qx, qy, map_data["direction"]):
                        continue
                    d_slot = math.hypot(qx - sx, qy - sy)
                    d_def = math.hypot(qx - float(slot["nearest_path_x"]), qy - float(slot["nearest_path_y"]))
                    if d_slot <= tower.ARMY_RALLY_COMMAND_RANGE - 4.0 and d_def >= min_shift:
                        if best is None or d_def > best[0]:
                            best = (d_def, qx, qy, p["path_id"])
        self.assertIsNotNone(best)
        return best[1], best[2], best[3]

    def test_army_custom_rally_on_place_and_reposition(self):
        self.seed_tower_pool(500)
        with patch.object(tower.secrets, "randbits", return_value=4):
            run = self.post(self.start_url, self.worker, {}).json()
        self.assertEqual(run["map_data"]["direction"], "left_to_right")
        self.assertEqual(run["map_data"]["biome"], "snow")
        run_id = run["run_id"]
        slots = run["map_data"]["slots"]
        slot0, slot1, slot2 = slots[0], slots[1], slots[2]

        # Non-army unit rejects rally params (400).
        bad_archer = self.post(
            self.place_url,
            self.worker,
            {
                "run_id": run_id,
                "slot_id": slot0["slot_id"],
                "unit_type": "archer",
                "rally_x": slot0["nearest_path_x"],
                "rally_y": slot0["nearest_path_y"],
            },
        )
        self.assertEqual(bad_archer.status_code, 400)

        # Default rally when omitted on army placement.
        p_def = self.post(
            self.place_url,
            self.worker,
            {"run_id": run_id, "slot_id": slot0["slot_id"], "unit_type": "army", "tier": 1},
        )
        self.assertEqual(p_def.status_code, 200, p_def.text)
        placed0 = p_def.json()["placed_unit"]
        self.assertEqual(placed0["rally_x"], slot0["nearest_path_x"])
        self.assertEqual(placed0["rally_y"], slot0["nearest_path_y"])
        self.assertEqual(placed0["rally_path_id"], slot0["nearest_path_id"])

        # Custom rally point on place within command range.
        tx1, ty1, pid1 = self._find_valid_rally_target(run["map_data"], slot1)
        p_custom = self.post(
            self.place_url,
            self.worker,
            {
                "run_id": run_id,
                "slot_id": slot1["slot_id"],
                "unit_type": "army",
                "tier": 1,
                "rally_x": tx1,
                "rally_y": ty1,
                "rally_path_id": pid1,
            },
        )
        self.assertEqual(p_custom.status_code, 200, p_custom.text)
        self.assertEqual(p_custom.json()["placed_unit"]["rally_x"], tx1)
        self.assertEqual(p_custom.json()["placed_unit"]["rally_y"], ty1)
        self.assertEqual(p_custom.json()["placed_unit"]["rally_path_id"], pid1)

        # Place archer on slot2 to verify POST /rally rejects non-army units (400).
        self.assertEqual(
            self.post(
                self.place_url,
                self.worker,
                {"run_id": run_id, "slot_id": slot2["slot_id"], "unit_type": "archer"},
            ).status_code,
            200,
        )

        # Invalid rally updates (off-path, out-of-range, out of safe x bounds, bool/non-finite, wrong path_id).
        invalid_rallies = [
            {"rally_x": slot0["x"], "rally_y": slot0["y"]},  # on slot, off road
            {"rally_x": 950.0, "rally_y": run["map_data"]["paths"][0]["path_points"][-1]["y"]},  # x > 900
            {"rally_x": 20.0, "rally_y": run["map_data"]["paths"][0]["spawn_y"]},  # x < 60
            {"rally_x": True, "rally_y": slot0["nearest_path_y"]},
            {"rally_x": slot0["nearest_path_x"], "rally_y": "bad"},
            {"rally_x": slot0["nearest_path_x"]},  # missing rally_y
            {"rally_x": slot0["nearest_path_x"], "rally_y": slot0["nearest_path_y"], "rally_path_id": "lane_99"},
        ]
        # Also test an actual on-road point definitely beyond ARMY_RALLY_COMMAND_RANGE.
        far_pt = None
        for p in run["map_data"]["paths"]:
            pts = [(float(pt["x"]), float(pt["y"])) for pt in p["path_points"]]
            for i in range(len(pts) - 1):
                ax, ay = pts[i]
                bx, by = pts[i + 1]
                for step in range(0, 11):
                    frac = step / 10.0
                    qx = round(ax + (bx - ax) * frac, 1)
                    qy = round(ay + (by - ay) * frac, 1)
                    if 60.0 <= qx <= 900.0 and math.hypot(qx - slot0["x"], qy - slot0["y"]) > tower.ARMY_RALLY_COMMAND_RANGE + 20.0:
                        far_pt = (qx, qy)
                        break
                if far_pt is not None:
                    break
            if far_pt is not None:
                break
        self.assertIsNotNone(far_pt)
        invalid_rallies.append({"rally_x": far_pt[0], "rally_y": far_pt[1]})

        for bad in invalid_rallies:
            with self.subTest(bad_rally=bad):
                resp = self.post(
                    self.rally_url,
                    self.worker,
                    {"run_id": run_id, "slot_id": slot0["slot_id"], **bad},
                )
                self.assertEqual(resp.status_code, 400, resp.text)

        # Non-army unit / empty slot / wrong owner.
        self.assertEqual(
            self.post(
                self.rally_url,
                self.worker,
                {
                    "run_id": run_id,
                    "slot_id": slot2["slot_id"],
                    "rally_x": slot2["nearest_path_x"],
                    "rally_y": slot2["nearest_path_y"],
                },
            ).status_code,
            400,
        )
        if len(slots) > 3:
            self.assertEqual(
                self.post(
                    self.rally_url,
                    self.worker,
                    {
                        "run_id": run_id,
                        "slot_id": slots[3]["slot_id"],
                        "rally_x": slots[3]["nearest_path_x"],
                        "rally_y": slots[3]["nearest_path_y"],
                    },
                ).status_code,
                409,
            )
        tx0, ty0, pid0 = self._find_valid_rally_target(run["map_data"], slot0)
        self.assertEqual(
            self.post(
                self.rally_url,
                self.other_worker,
                {"run_id": run_id, "slot_id": slot0["slot_id"], "rally_x": tx0, "rally_y": ty0},
            ).status_code,
            403,
        )

        # Valid reposition in prep phase.
        moved_prep = self.post(
            self.rally_url,
            self.worker,
            {"run_id": run_id, "slot_id": slot0["slot_id"], "rally_x": tx0, "rally_y": ty0, "rally_path_id": pid0},
        )
        self.assertEqual(moved_prep.status_code, 200, moved_prep.text)
        self.assertEqual(moved_prep.json()["updated_unit"]["rally_x"], tx0)
        self.assertEqual(moved_prep.json()["updated_unit"]["rally_y"], ty0)
        self.assertEqual(moved_prep.json()["updated_unit"]["rally_path_id"], pid0)

        # Valid reposition in wave phase.
        self.assertEqual(self.post(self.wave_start_url, self.worker, {"run_id": run_id, "wave_index": 1}).status_code, 200)
        moved_wave = self.post(
            self.rally_url,
            self.worker,
            {
                "run_id": run_id,
                "slot_id": slot0["slot_id"],
                "rally_x": slot0["nearest_path_x"],
                "rally_y": slot0["nearest_path_y"],
            },
        )
        self.assertEqual(moved_wave.status_code, 200, moved_wave.text)
        self.assertEqual(moved_wave.json()["updated_unit"]["rally_x"], slot0["nearest_path_x"])
        self.assertEqual(moved_wave.json()["updated_unit"]["rally_y"], slot0["nearest_path_y"])

        # Legacy active_run with 1-lane path_points (no 'paths') & army placement without rally_x/y.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        legacy_run = stored["tower_active_runs"][run_id]
        matching_path = next(
            p for p in legacy_run["map_data"]["paths"] if p["path_id"] == slot0["nearest_path_id"]
        )
        legacy_run["map_data"]["path_points"] = matching_path["path_points"]
        legacy_run["map_data"]["path_length"] = matching_path["path_length"]
        legacy_run["map_data"].pop("paths", None)
        for field in ("biome", "biome_label", "archetype", "archetype_label",
                      "direction", "spawn_edge", "base_edge", "base_point"):
            del legacy_run["map_data"][field]
        legacy_run["map_data"]["slots"][0].pop("nearest_path_id", None)
        legacy_run["placements"][slot0["slot_id"]].pop("rally_x", None)
        legacy_run["placements"][slot0["slot_id"]].pop("rally_y", None)
        legacy_run["placements"][slot0["slot_id"]].pop("rally_path_id", None)
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        legacy_map = self.get(self.state_url, self.worker).json()["active_run"]["map_data"]
        self.assertEqual(legacy_map["biome"], "forest")
        self.assertEqual(legacy_map["biome_label"], "Hutan")
        self.assertEqual(legacy_map["archetype"], "classic_merge")
        self.assertEqual(legacy_map["archetype_label"], "Klasik Kembar")
        self.assertEqual(legacy_map["direction"], "left_to_right")
        self.assertEqual(legacy_map["path_points"], matching_path["path_points"])
        legacy_moved = self.post(
            self.rally_url,
            self.worker,
            {
                "run_id": run_id,
                "slot_id": slot0["slot_id"],
                "rally_x": slot0["nearest_path_x"],
                "rally_y": slot0["nearest_path_y"],
            },
        )
        self.assertEqual(legacy_moved.status_code, 200, legacy_moved.text)
        self.assertEqual(legacy_moved.json()["updated_unit"]["rally_path_id"], "lane_0")

    def test_army_place_and_rally_snap_to_curved_maps(self):
        self.seed_tower_pool(500)
        for seed, archetype in ((1, "organic_scurve"), (7, "early_merge_serpent")):
            with self.subTest(archetype=archetype):
                with patch.object(tower.secrets, "randbits", return_value=seed):
                    started = self.post(self.start_url, self.worker, {})
                self.assertEqual(started.status_code, 200, started.text)
                run = started.json()
                mp = run["map_data"]
                self.assertEqual(mp["archetype"], archetype)
                chosen = None
                for path in mp["paths"]:
                    points = path["path_points"]
                    if archetype == "early_merge_serpent":
                        points = points[points.index(mp["merge_point"]):]
                    for a, b in zip(points, points[1:]):
                        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                        length = math.hypot(dx, dy)
                        if min(abs(dx), abs(dy)) < 5:
                            continue
                        targets = []
                        for fraction in (0.25, 0.75):
                            x, y = a["x"] + fraction * dx, a["y"] + fraction * dy
                            tap = (x - 3 * dy / length, y + 3 * dx / length)
                            if all(tower._is_safe_rally_point(*point, mp["direction"]) for point in ((x, y), tap)):
                                targets.append(((x, y), tap))
                        if len(targets) != 2:
                            continue
                        for slot in mp["slots"]:
                            if all(math.dist((slot["x"], slot["y"]), pos) <= tower.ARMY_RALLY_COMMAND_RANGE
                                   for pos, _ in targets):
                                chosen = (slot, path["path_id"], targets)
                                break
                        if chosen:
                            break
                    if chosen:
                        break
                self.assertIsNotNone(chosen, "No diagonal segment with two safe taps near the same slot")
                slot, path_id, targets = chosen
                identifiers = {"run_id": run["run_id"], "slot_id": slot["slot_id"], "rally_path_id": path_id}
                actions = (
                    (self.place_url, {"unit_type": "army", "tier": 1}, "placed_unit"),
                    (self.rally_url, {}, "updated_unit"),
                )
                for (url, extra, key), ((x, y), (tap_x, tap_y)) in zip(actions, targets):
                    response = self.post(url, self.worker, {
                        **identifiers, **extra, "rally_x": tap_x, "rally_y": tap_y,
                    })
                    self.assertEqual(response.status_code, 200, response.text)
                    unit = response.json()[key]
                    self.assertEqual(unit["rally_path_id"], path_id)
                    self.assertAlmostEqual(unit["rally_x"], x, delta=0.1)
                    self.assertAlmostEqual(unit["rally_y"], y, delta=0.1)
                finished = self.post(self.finish_url, self.worker, {"run_id": run["run_id"], "outcome": "abandoned"})
                self.assertEqual(finished.status_code, 200, finished.text)

    def test_army_place_and_rally_follow_map_orientation(self):
        self.seed_tower_pool(500)
        scenarios = (
            (6, "right_to_left", "x", 915.0, 45.0),
            (0, "bottom_to_top", "y", 495.0, 45.0),
            (1, "top_to_bottom", "y", 45.0, 495.0),
        )
        for seed, direction, axis, near_spawn, near_base in scenarios:
            with self.subTest(direction=direction):
                with patch.object(tower.secrets, "randbits", return_value=seed):
                    started = self.post(self.start_url, self.worker, {})
                self.assertEqual(started.status_code, 200, started.text)
                run = started.json()
                mp = run["map_data"]
                self.assertEqual(mp["direction"], direction)
                slot = mp["slots"][0]
                identifiers = {"run_id": run["run_id"], "slot_id": slot["slot_id"]}
                unit = {"unit_type": "army", "tier": 1}
                path = mp["paths"][0]
                near_edges = []
                for point, edge_coordinate in ((path["path_points"][0], near_spawn), (mp["base_point"], near_base)):
                    edge_point = {**point, axis: edge_coordinate}
                    near_edges.append({
                        "rally_x": edge_point["x"], "rally_y": edge_point["y"], "rally_path_id": path["path_id"],
                    })
                for target in near_edges:
                    denied = self.post(self.place_url, self.worker, {**identifiers, **unit, **target})
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertIn("rentang aman jalur", denied.json()["error"])

                safe_target = {
                    "rally_x": slot["nearest_path_x"], "rally_y": slot["nearest_path_y"],
                    "rally_path_id": slot["nearest_path_id"],
                }
                placed = self.post(self.place_url, self.worker, {**identifiers, **unit, **safe_target})
                self.assertEqual(placed.status_code, 200, placed.text)
                for key, value in safe_target.items():
                    self.assertEqual(placed.json()["placed_unit"][key], value)

                for target in near_edges:
                    denied = self.post(self.rally_url, self.worker, {**identifiers, **target})
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertIn("rentang aman jalur", denied.json()["error"])

                x, y, path_id = self._find_valid_rally_target(mp, slot)
                moved = self.post(
                    self.rally_url, self.worker,
                    {**identifiers, "rally_x": x, "rally_y": y, "rally_path_id": path_id},
                )
                self.assertEqual(moved.status_code, 200, moved.text)
                updated = moved.json()["updated_unit"]
                self.assertEqual((updated["rally_x"], updated["rally_y"], updated["rally_path_id"]), (x, y, path_id))
                finished = self.post(self.finish_url, self.worker, {"run_id": run["run_id"], "outcome": "abandoned"})
                self.assertEqual(finished.status_code, 200, finished.text)

    def test_update_config_requires_revision_and_sweeps_expired_runs(self):
        missing = self._raw_config_payload()
        del missing["revision"]
        self.assertEqual(self.post(self.config_url, self.admin, missing).status_code, 409)

        null_rev = self._raw_config_payload()
        null_rev["revision"] = None
        self.assertEqual(self.post(self.config_url, self.admin, null_rev).status_code, 409)

        self.seed_tower_pool(500)
        old_t = datetime.now(timezone.utc) - timedelta(minutes=20)
        tower.start(self.worker, now=old_t)
        resp = self.post(self.config_url, self.admin, self._raw_config_payload())
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["active_runs_count"], 0)
        self.assertEqual(body["reserved_pool"], 0)

    def test_tactical_actions_skip_audit_export_and_place_unit_no_partial_claim(self):
        self.seed_tower_pool(500)
        t0 = datetime.now(timezone.utc) - timedelta(seconds=30)
        run = tower.start(self.worker, now=t0)
        run_id = run["run_id"]
        slot_0 = run["map_data"]["slots"][0]["slot_id"]
        slot_1 = run["map_data"]["slots"][1]["slot_id"]

        with patch.object(tower, "write_text_atomic", wraps=tower.write_text_atomic) as export_mock:
            tower.place_unit(self.worker, run_id, slot_0, "army", 1, now=t0 + timedelta(seconds=1))
            self.assertEqual(export_mock.call_count, 0)
            s0 = run["map_data"]["slots"][0]
            tower.set_army_rally(
                self.worker, run_id, slot_0, s0["nearest_path_x"], s0["nearest_path_y"],
                rally_path_id=s0["nearest_path_id"], now=t0 + timedelta(seconds=2),
            )
            self.assertEqual(export_mock.call_count, 0)
            tower.start_wave(self.worker, run_id, 1, now=t0 + timedelta(seconds=3))
            self.assertEqual(export_mock.call_count, 0)
            tower.claim_wave_kills(self.worker, run_id, 1, {"standard": 1}, now=t0 + timedelta(seconds=10))
            self.assertEqual(export_mock.call_count, 0)
            tower.sell_unit(self.worker, run_id, slot_0, now=t0 + timedelta(seconds=11))
            self.assertEqual(export_mock.call_count, 0)

        # Create another player's stale run that will expire during the failing place_unit call.
        stale_other = tower.start(self.other_worker, now=t0 - timedelta(minutes=20))
        self.assertIsNotNone(stale_other["run_id"])
        # Drain alice's points so even with claim_kills={"standard": 1} (+2 pts) cannon costs too much.
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["tower_active_runs"][run_id]["game_points"] = 5
        stored["tower_active_runs"][run_id]["wave_kills_claimed"] = {}
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

        with self.assertRaises(tower.TowerError) as ctx:
            tower.place_unit(
                self.worker, run_id, slot_1, "cannon", 1,
                claim_kills={"standard": 1}, now=t0 + timedelta(seconds=12),
            )
        self.assertEqual(ctx.exception.status, 409)

        stored_after = json.loads(self.profiles.read_text(encoding="utf-8"))
        # Stale other run was swept, but alice's failed claim_kills MUST NOT have been persisted.
        self.assertNotIn(stale_other["run_id"], stored_after["tower_active_runs"])
        alice_run = stored_after["tower_active_runs"][run_id]
        self.assertEqual(alice_run["game_points"], 5)
        self.assertEqual(alice_run["wave_kills_claimed"], {})
        self.assertNotIn(slot_1, alice_run["placements"])


if __name__ == "__main__":
    unittest.main()
