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
        self.state_url = "/work/api/race/state"
        self.start_url = "/work/api/race/start"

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
        return {key: value for key, value in response.json().items() if key != "csrf"}

    def configure(self, **changes):
        response = self.post(self.config_url, self.admin, {**self.config(), **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def start(self, color="marun", amount=2, *, request_id=None):
        return self.post(self.start_url, self.worker, {
            "color": color, "amount": amount, "request_id": request_id or uuid4().hex,
        })

    def test_balance_random_and_finish_payload(self):
        state = self.get(self.state_url, self.worker).json()
        self.assertEqual(state["denominations"], [2, 5, 10])
        self.assertNotIn("mode", state)
        self.assertNotIn("winner_color", state)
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
        entry = stored["profiles"]["andi"]["recent_activity"][0]
        self.assertEqual((entry["round_id"], entry["net_coin"]), (result["round_id"], -2))

    def test_denominations_and_insufficient_balance_leave_override_armed(self):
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


if __name__ == "__main__":
    unittest.main()
