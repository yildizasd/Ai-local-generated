import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import work_coin_pool
import work_race_service as race
import work_service as work
from work_race_portal import router


class WorkRaceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-race-test-")))
        self.profiles = self.data / "work_profiles.json"
        patch_paths = {
            "WORK_PROFILES_PATH": str(self.profiles),
            "WORK_SESSIONS_PATH": str(self.data / "work_sessions.json"),
            "WORK_USERS_PATH": str(self.data / "work_users.json"),
            "WORK_SETTINGS_PATH": str(self.data / "work_settings.json"),
            "WORK_SECRET_PATH": str(self.data / ".work_browser_secret"),
        }
        cards = {
            name: {
                "bank_username": name, "card_fingerprint": f"test-{name}",
                "account_number": number, "card_last4": number[-4:],
            }
            for name, number in (("andi", "10001"), ("budi", "10002"))
        }
        stack.enter_context(patch.multiple(
            work, **patch_paths,
            _sync_to_dev_vault=lambda *_: None,
            is_bank_gateway_available=lambda: True,
            is_work_portal_available=lambda: True,
            gateway_check_card_binding=lambda name, fingerprint: (True, "", cards[name]),
        ))
        stack.enter_context(patch.multiple(
            work_coin_pool,
            DATA_FOLDER=str(self.data),
            WORK_COIN_POOL_PATH=str(self.data / "work_coin_pool.json"),
            WORK_COIN_POOL_LOCK_PATH=str(self.data / "work_coin_pool.json.lock"),
        ))
        self.pool_path = self.data / "work_coin_pool.json"
        workers = []
        for card in cards.values():
            with patch.object(work, "gateway_verify_debit_card", return_value=(True, "", card)):
                ok, message, token = work.login_worker_with_card("9999000000000011", "12/35", "111")
            self.assertTrue(ok, message)
            workers.append(token)
        self.worker, self.other_worker = workers
        ok, message, self.admin = work.setup_first_work_admin("admin_tes", "pw_admin_01", "pw_admin_01")
        self.assertTrue(ok, message)
        app = FastAPI()
        app.include_router(router)
        self.client = stack.enter_context(TestClient(app, base_url="http://testserver"))
        self.config_url = "/work/api/race/admin/config"
        self.topup_url = "/work/api/race/admin/pool/topup"
        self.withdraw_url = "/work/api/race/admin/pool/withdraw"
        self.state_url = "/work/api/race/state"
        self.start_url = "/work/api/race/start"

    def seed_main_pool(self, amount):
        work_coin_pool.admin_adjust_work_coin_pool(
            self.admin, amount, "Modal awal test", f"seed-{uuid4().hex}", data_folder=self.data
        )

    def seed_race_pool(self, amount):
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        stored["race_pool_balance"] = amount
        self.profiles.write_text(json.dumps(stored), encoding="utf-8")

    def get(self, url, token):
        return self.client.get(url, headers={"X-Work-Session": token})

    def post(self, url, token, data, *, origin="http://testserver", with_csrf=True):
        state_url = self.config_url if token == self.admin else self.state_url
        headers = {"X-Work-Session": token, "Origin": origin}
        if with_csrf:
            headers["X-Office-CSRF"] = self.get(state_url, token).json()["csrf"]
        return self.client.post(url, json=data, headers=headers)

    def config(self):
        response = self.get(self.config_url, self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        return {
            key: value for key, value in response.json().items()
            if key in ("denominations", "payout_multiplier", "mode", "winner_color", "revision")
        }

    def configure(self, **changes):
        response = self.post(self.config_url, self.admin, {**self.config(), **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return {
            key: value for key, value in response.json().items()
            if key in ("denominations", "payout_multiplier", "mode", "winner_color", "revision")
        }

    def start(self, color="marun", amount=2, *, request_id=None):
        return self.post(self.start_url, self.worker, {
            "color": color, "amount": amount, "request_id": request_id or uuid4().hex,
        })

    def test_balance_random_and_finish_payload(self):
        self.seed_race_pool(100)
        state = self.get(self.state_url, self.worker).json()
        self.assertEqual(state["denominations"], [2, 5, 10])
        self.assertNotIn("mode", state)
        self.assertNotIn("winner_color", state)
        self.assertNotIn("race_pool_balance", state)
        with patch.object(race.secrets, "choice", return_value="biru_muda") as choose:
            response = self.start()
        self.assertEqual(response.status_code, 200, response.text)
        choose.assert_called_once_with(tuple(race.LANES))
        result = response.json()
        self.assertFalse(result["won"])
        self.assertEqual(result["balance_coin"], state["balance_coin"] - 2)
        self.assertEqual(result["payout_coin"], 0)
        order = result["finish_order"]
        self.assertEqual(order[0]["color"], "biru_muda")
        self.assertEqual({lane["color"] for lane in order}, set(race.LANES))
        times = [lane["finish_ms"] for lane in order]
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(all(4000 <= ms <= 6000 for ms in times))
        self.assertTrue(all(lane["progress"] == sorted(lane["progress"]) for lane in order))
        self.assertEqual(
            sorted(range(6), key=lambda index: order[index]["progress"][0]),
            sorted(range(6), key=lambda index: order[index]["progress"][1], reverse=True),
        )
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        self.assertEqual(stored["race_pool_balance"], 102)
        entry = stored["profiles"]["andi"]["recent_activity"][0]
        self.assertEqual((entry["round_id"], entry["net_coin"]), (result["round_id"], -2))
        self.assertEqual((entry["race_pool_before_coin"], entry["race_pool_after_coin"]), (100, 102))

    def test_denominations_and_insufficient_balance_leave_override_armed(self):
        self.seed_race_pool(500)
        self.configure(
            mode="override_once", winner_color="merah",
            denominations=[{"amount": 10, "enabled": False}, {"amount": 50, "enabled": True}],
        )
        before = self.profiles.read_bytes()
        for amount in (10, 3, 0, -2, True, 2.0, "50"):
            with self.subTest(amount=amount):
                self.assertIn(self.start(amount=amount).status_code, (400, 422))
        self.assertEqual(self.start(color="ungu", amount=50).status_code, 400)
        self.assertEqual(self.start(amount=50).status_code, 409)
        self.assertEqual(self.profiles.read_bytes(), before)
        self.assertEqual(self.config()["mode"], "override_once")

    def test_override_once_concurrent_rounds_and_stale_admin_form(self):
        self.seed_race_pool(100)
        armed = self.configure(mode="override_once", winner_color="kuning", payout_multiplier=7)
        barrier = Barrier(2)

        def start(token):
            barrier.wait(timeout=5)
            return race.start_race(token, "kuning", 2, uuid4().hex)

        with patch.object(race.secrets, "choice", return_value="hijau") as choose:
            with ThreadPoolExecutor(max_workers=2) as workers:
                rounds = list(workers.map(start, (self.worker, self.other_worker)))
        choose.assert_called_once()
        self.assertEqual({item["winner_color"] for item in rounds}, {"kuning", "hijau"})
        self.assertEqual(sorted(item["payout_coin"] for item in rounds), [0, 14])
        stored = json.loads(self.profiles.read_text(encoding="utf-8"))
        self.assertEqual(stored["race_pool_balance"], 100 + 2 + 2 - 14)
        current = self.config()
        self.assertEqual((current["mode"], current["winner_color"], current["revision"]), ("random", None, armed["revision"] + 1))
        self.assertEqual(self.post(self.config_url, self.admin, armed).status_code, 409)
        audit = [
            json.loads(line)
            for line in (self.data / race.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual([entry["category"] for entry in audit], ["WORK_RACE_CONFIG", "WORK_RACE_ROUND", "WORK_RACE_ROUND"])
        self.assertEqual(audit[0]["after"]["payout_multiplier"], 7)
        self.assertEqual(sum(entry.get("override_consumed", False) for entry in audit), 1)

    def test_override_locked_payout_update_and_idempotent_replay(self):
        self.seed_race_pool(100)
        state = self.get(self.state_url, self.worker).json()
        armed = self.configure(mode="override_locked", winner_color="marun", payout_multiplier=8)
        key = uuid4().hex
        first = self.start(request_id=key).json()
        self.assertEqual(first["balance_coin"], state["balance_coin"] - 2 + 16)
        self.assertEqual(self.start(request_id=key).json(), first)
        self.assertEqual(self.start(color="merah", request_id=key).status_code, 409)
        second = self.start().json()
        self.assertEqual(second["balance_coin"], first["balance_coin"] + 14)
        self.assertEqual(self.config(), armed)
        self.configure(mode="random", winner_color=None)
        with patch.object(race.secrets, "choice", return_value="hijau"):
            self.assertEqual(self.start().json()["winner_color"], "hijau")

    def test_config_validation_and_role_csrf_checks(self):
        current = self.config()
        self.assertEqual(self.get(self.config_url, self.worker).status_code, 403)
        self.assertEqual(self.get(self.config_url, "").status_code, 401)
        self.assertEqual(self.post(self.config_url, self.worker, current).status_code, 403)
        for kwargs in ({"with_csrf": False}, {"origin": "http://different-origin"}):
            self.assertEqual(self.post(self.config_url, self.admin, current, **kwargs).status_code, 403)
        for changes in (
            {"denominations": [{"amount": 2, "enabled": False}]},
            {"denominations": [{"amount": 2, "enabled": True}] * 2},
            {"denominations": [{"amount": True, "enabled": True}]},
            {"payout_multiplier": 0}, {"payout_multiplier": 21}, {"payout_multiplier": 2.5},
            {"mode": "override_once", "winner_color": "ungu"}, {"mode": "unknown"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(self.config_url, self.admin, {**current, **changes}).status_code, 400)
        self.assertEqual(self.config(), current)

    def test_write_failure_keeps_balance_and_override_unchanged(self):
        self.seed_race_pool(100)
        armed = self.configure(mode="override_once", winner_color="marun")
        before = self.profiles.read_bytes()
        audit = self.data / race.AUDIT_NAME
        prior_audit = audit.read_bytes()
        key = uuid4().hex
        with patch.object(race, "write_json_atomic", side_effect=OSError("synthetic commit failure")):
            self.assertEqual(self.start(request_id=key).status_code, 503)
        self.assertEqual(self.profiles.read_bytes(), before)
        self.assertEqual(audit.read_bytes(), prior_audit)
        self.assertEqual(self.config(), armed)
        self.assertTrue(self.start(request_id=key).json()["won"])

    def test_default_pool_zero_and_anti_minus_leaves_override_armed(self):
        admin_state = self.get(self.config_url, self.admin).json()
        self.assertEqual(admin_state["race_pool_balance"], 0)
        self.assertEqual(admin_state["max_active_payout"], 50)
        self.assertTrue(admin_state["pool_low"])

        worker_state = self.get(self.state_url, self.worker).json()
        self.assertEqual(worker_state["pool_ready_denominations"], [])
        self.assertNotIn("race_pool_balance", worker_state)

        self.configure(mode="override_once", winner_color="marun")
        before = self.profiles.read_bytes()
        rejected = self.start(color="marun", amount=2)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["error"], race.RACE_POOL_INSUFFICIENT_MSG)
        self.assertEqual(self.profiles.read_bytes(), before)
        self.assertEqual(self.config()["mode"], "override_once")

        self.seed_race_pool(9)
        before_nine = self.profiles.read_bytes()
        rejected_nine = self.start(color="marun", amount=2)
        self.assertEqual(rejected_nine.status_code, 409)
        self.assertEqual(self.profiles.read_bytes(), before_nine)
        self.assertEqual(self.config()["mode"], "override_once")

    def test_win_and_loss_update_race_pool_and_audit(self):
        self.seed_main_pool(100)
        topup = self.post(self.topup_url, self.admin, {"amount": 50})
        self.assertEqual(topup.status_code, 200, topup.text)
        self.assertEqual(topup.json()["race_pool_balance"], 50)
        self.assertFalse(topup.json()["pool_low"])

        worker_before = self.get(self.state_url, self.worker).json()["balance_coin"]
        with patch.object(race.secrets, "choice", return_value="hitam"):
            loss = self.start(color="marun", amount=2)
        self.assertEqual(loss.status_code, 200, loss.text)
        self.assertEqual(loss.json()["balance_coin"], worker_before - 2)
        self.assertEqual(self.get(self.config_url, self.admin).json()["race_pool_balance"], 52)

        with patch.object(race.secrets, "choice", return_value="marun"):
            win = self.start(color="marun", amount=5)
        self.assertEqual(win.status_code, 200, win.text)
        self.assertEqual(win.json()["payout_coin"], 25)
        self.assertEqual(win.json()["balance_coin"], worker_before - 2 - 5 + 25)

        admin_after = self.get(self.config_url, self.admin).json()
        self.assertEqual(admin_after["race_pool_balance"], 32)
        self.assertTrue(admin_after["pool_low"])
        self.assertEqual(admin_after["pool_stats"]["total_bet_in_coin"], 7)
        self.assertEqual(admin_after["pool_stats"]["total_payout_out_coin"], 25)
        self.assertEqual(admin_after["pool_stats"]["net_round_coin"], -18)

        audit = [
            json.loads(line)
            for line in (self.data / race.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        ]
        rounds = [entry for entry in audit if entry["category"] == "WORK_RACE_ROUND"]
        self.assertEqual(
            [(r["race_pool_before_coin"], r["race_pool_after_coin"], r["race_pool_delta_coin"]) for r in rounds],
            [(50, 52, 2), (52, 32, -20)],
        )

    def test_admin_pool_topup_withdraw_validation_and_rollback(self):
        self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 10}).status_code, 409)
        self.assertFalse(self.pool_path.exists())

        for bad in (0, -5, True, 1.5, "10", None):
            with self.subTest(amount=bad):
                self.assertEqual(self.post(self.topup_url, self.admin, {"amount": bad}).status_code, 400)
                self.assertEqual(self.post(self.withdraw_url, self.admin, {"amount": bad}).status_code, 400)

        self.seed_main_pool(40)
        self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 41}).status_code, 409)
        self.assertEqual(work_coin_pool.get_pool_status(data_folder=self.data)["balance_coin"], 40)

        res_in = self.post(self.topup_url, self.admin, {"amount": 30})
        self.assertEqual(res_in.status_code, 200, res_in.text)
        self.assertEqual((res_in.json()["race_pool_balance"], res_in.json()["main_pool_balance"]), (30, 10))
        pool_status = work_coin_pool.get_pool_status(data_folder=self.data)
        self.assertEqual((pool_status["balance_coin"], pool_status["pool_invariant_delta"]), (10, 0))

        self.assertEqual(self.post(self.withdraw_url, self.admin, {"amount": 31}).status_code, 409)
        res_out = self.post(self.withdraw_url, self.admin, {"amount": 12})
        self.assertEqual(res_out.status_code, 200, res_out.text)
        self.assertEqual((res_out.json()["race_pool_balance"], res_out.json()["main_pool_balance"]), (18, 22))
        pool_status = work_coin_pool.get_pool_status(data_folder=self.data)
        self.assertEqual((pool_status["balance_coin"], pool_status["pool_invariant_delta"]), (22, 0))

        audit = [
            json.loads(line)
            for line in (self.data / race.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        ]
        pool_audit = [entry for entry in audit if entry["category"] == "WORK_RACE_POOL"]
        self.assertEqual(len(pool_audit), 2)
        self.assertEqual(pool_audit[0]["action"], "top_up")
        self.assertEqual((pool_audit[0]["race_pool_before_coin"], pool_audit[0]["race_pool_after_coin"]), (0, 30))
        self.assertEqual((pool_audit[0]["main_pool_before_coin"], pool_audit[0]["main_pool_after_coin"]), (40, 10))
        self.assertEqual(pool_audit[0]["admin_username"], "admin_tes")
        self.assertEqual(pool_audit[1]["action"], "withdraw")
        self.assertEqual((pool_audit[1]["race_pool_before_coin"], pool_audit[1]["race_pool_after_coin"]), (30, 18))
        self.assertEqual((pool_audit[1]["main_pool_before_coin"], pool_audit[1]["main_pool_after_coin"]), (10, 22))

        pool_bytes_before = self.pool_path.read_bytes()
        profiles_bytes_before = self.profiles.read_bytes()
        with patch.object(race, "write_json_atomic", side_effect=OSError("synthetic topup failure")):
            self.assertEqual(self.post(self.topup_url, self.admin, {"amount": 5}).status_code, 503)
        self.assertEqual(self.pool_path.read_bytes(), pool_bytes_before)
        self.assertEqual(self.profiles.read_bytes(), profiles_bytes_before)

    def test_pool_endpoints_require_admin_role_and_csrf(self):
        for url in (self.topup_url, self.withdraw_url):
            with self.subTest(url=url):
                self.assertEqual(self.post(url, "", {"amount": 5}, with_csrf=False).status_code, 401)
                self.assertEqual(self.post(url, self.worker, {"amount": 5}).status_code, 403)
                self.assertEqual(self.post(url, self.admin, {"amount": 5}, with_csrf=False).status_code, 403)
                self.assertEqual(
                    self.post(url, self.admin, {"amount": 5}, origin="http://different-origin").status_code,
                    403,
                )

    def test_authorize_mutation_does_not_read_main_pool(self):
        self.seed_main_pool(100)
        with patch.object(work_coin_pool, "get_pool_status", side_effect=AssertionError("pool must not be read")):
            denied = self.post(self.config_url, self.admin, {"revision": 0}, with_csrf=False)
            self.assertEqual(denied.status_code, 403)
            denied_worker = self.post(self.start_url, self.worker, {"color": "marun", "amount": 2}, with_csrf=False)
            self.assertEqual(denied_worker.status_code, 403)


if __name__ == "__main__":
    unittest.main()
