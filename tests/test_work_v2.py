"""Synthetic coverage for the Celeste Coin backend and its disk contracts."""
import copy
import importlib
import itertools
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
import file_lock
from numeric_input import parse_whole_number
from tests.work_storage_fixture import patch_app_paths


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
            BANK_GATEWAY_UNAVAILABLE_MSG="Layanan transaksi Celeste Bank sedang tidak tersedia sementara. Silakan coba lagi nanti.",
            is_bank_gateway_available=Mock(return_value=True),
            get_control_plane_client=Mock(return_value=None),
            gateway_verify_debit_card=Mock(return_value=(True, "", CARD)),
            gateway_check_card_binding=Mock(return_value=(True, "", CARD)),
            gateway_credit_work_reward=Mock(side_effect=AssertionError("Bank settlement called")),
            gateway_execute_slot_wager=Mock(side_effect=AssertionError("Bank wager called")),
            _sync_to_dev_vault=Mock(),
        )
        self.enter(patch_app_paths(self.data))
        self.enter(patch.object(config, "ENABLE_LAN", False))
        modules = self.enter(patch.dict(sys.modules, {"bank_service": bank}))
        for name in (
            "dev_vault", "work_service", "shop_service", "work_coin_pool",
            "central_bank_service", "work_office_service",
        ):
            modules.pop(name, None)
        self.work = importlib.import_module("work_service")
        self.enter(patch.object(self.work, "WORK_ECONOMY_CONFIG_PATH", str(self.config_path)))
        self.enter(patch.object(self.work, "_sync_to_dev_vault"))
        self.bank = bank
        self.profiles = self.data / "work_profiles.json"
        self.sessions = self.data / "work_sessions.json"
        self.now = 1000
        self.enter(patch.object(self.work, "time", SimpleNamespace(time=lambda: self.now)))

    def enter(self, manager):
        result = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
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

    def test_configurable_coin_emission_limits_fail_closed(self):
        worker = self.worker()
        current = self.profiles.read_bytes()
        baseline = copy.deepcopy(self.work.DEFAULT_WORK_ECONOMY)
        for field, invalid in (
            ("starter_coin", (-1, True, 25.0, self.work.MAX_STARTER_COIN + 1)),
            ("daily_cap_coin", (0, True, self.work.MAX_DAILY_MISSION_COIN + 1)),
            ("reward_coin", (0, -1, True, self.work.MAX_DAILY_MISSION_COIN + 1)),
            ("max_per_day", (0, -1, True, self.work.MAX_DAILY_MISSION_COIN + 1)),
        ):
            for value in invalid:
                with self.subTest(field=field, value=value):
                    config = copy.deepcopy(baseline)
                    target = config if field in config else config["tab_rules"]["tugas_cepat"]
                    target[field] = value
                    self.write(self.config_path, config)
                    self.assertFalse(self.work.claim_quick_job(worker, JOBS[0])[0])
                    self.assertEqual(self.profiles.read_bytes(), current)
        self.write(self.config_path, baseline)
        settings = Path(self.work.WORK_SETTINGS_PATH)
        for value in (0, -1, True, 1.0, self.work.MAX_DAILY_MISSION_COIN + 1):
            with self.subTest(stored_reward=value):
                self.write(settings, {"economy_version": 2, "mission_rewards_coin": {"tugas_cepat": value}})
                self.assertFalse(self.work.claim_quick_job(worker, JOBS[0])[0])
                self.assertEqual(self.profiles.read_bytes(), current)

    def test_manual_coin_adjustment_enforces_same_bound_in_preview_and_commit(self):
        self.worker()
        admin = self.admin()
        cap = self.work.MAX_WORK_COIN_ADJUST_AMOUNT
        original = self.profiles.read_bytes()
        for amount in (cap + 1, 10**200, "1e9", True, 1.0, -1, 0):
            for action in ("Tambah", "Kurang"):
                with self.subTest(amount=amount, action=action):
                    self.assertIsNone(self.work.preview_admin_coin_adjustment(admin, action, "alice", amount)[2])
                    self.assertFalse(self.work.admin_adjust_coin_balance(admin, "alice", action, amount, "Audit")[0])
                    self.assertEqual(self.profiles.read_bytes(), original)
        self.assertEqual(self.work.preview_admin_coin_adjustment(admin, "Tambah", "alice", str(cap))[2]["delta"], cap)
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", str(cap), "Audit"))
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", cap, "Audit"))
        self.assertEqual(self.profile()["celeste_coin"], 25)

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

    def test_monetary_preview_expansion_thresholds_and_snapshot(self):
        self.inbox_workers()
        admin = self.admin()
        store = self.read(self.profiles)
        store["profiles"]["bob"].update(celeste_coin=175, suspended=True)
        self.write(self.profiles, store)
        sessions = self.read(self.sessions)
        sessions["sessions"][admin]["last_seen"] = "2000-01-01T00:00:00"
        self.write(self.sessions, sessions)
        original = {path: path.read_bytes() for path in (self.profiles, self.sessions)}

        for amount, risk in (
            (3, "RENDAH"), (4, "MODERAT"), (19, "MODERAT"), (20, "TINGGI"), (49, "TINGGI"), (50, "KRITIS"),
        ):
            with self.subTest(amount=amount):
                preview = self.check_ok(self.work.preview_admin_coin_adjustment(admin, "Tambah", " ALICE ", str(amount)))
                self.assertEqual(preview["risk_level"], risk)
                self.assertTrue(preview["risk_message"])
                self.assertEqual(preview["total_supply_before"], 200)
                self.assertEqual(preview["total_supply_after"], 200 + amount)
                self.assertEqual(preview["delta"], amount)
                self.assertEqual(preview["pct_change"], amount / 2)
                self.assertEqual(preview["book_value_delta_rp"], amount * 1000)
                self.assertEqual(preview["target_balance_before"], 25)
                self.assertEqual(preview["target_balance_after"], 25 + amount)
                self.assertEqual(preview["target_share_before_pct"], 12.5)
                self.assertAlmostEqual(float(preview["target_share_after_pct"]), (25 + amount) * 100 / (200 + amount))

        self.assertEqual({path: path.read_bytes() for path in original}, original)

    def test_monetary_preview_contraction_can_reduce_supply_to_zero(self):
        self.worker()
        admin = self.admin()
        preview = self.check_ok(self.work.preview_admin_coin_adjustment(admin, "Kurang", "alice", "25"))
        self.assertEqual(preview["risk_level"], "NETRAL")
        self.assertEqual(preview["total_supply_before"], 25)
        self.assertEqual(preview["total_supply_after"], 0)
        self.assertEqual(preview["delta"], -25)
        self.assertEqual(preview["pct_change"], -100)
        self.assertEqual(preview["book_value_delta_rp"], -25000)
        self.assertEqual(preview["target_balance_after"], 0)
        self.assertEqual(preview["target_share_before_pct"], 100)
        self.assertEqual(preview["target_share_after_pct"], 0)
        self.assertEqual(self.profile()["celeste_coin"], 25)

    def test_monetary_preview_expansion_from_zero_supply(self):
        self.worker()
        admin = self.admin()
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", 25, "Koreksi"))
        preview = self.check_ok(self.work.preview_admin_coin_adjustment(admin, "Tambah", "alice", 8))
        self.assertEqual(preview["total_supply_before"], 0)
        self.assertEqual(preview["total_supply_after"], 8)
        self.assertIsNone(preview["pct_change"])
        self.assertEqual(preview["risk_level"], "KRITIS")
        self.assertEqual(preview["target_share_before_pct"], 0)
        self.assertEqual(preview["target_share_after_pct"], 100)
        self.assertEqual(self.profile()["celeste_coin"], 0)

    def test_monetary_preview_unready_input_and_overdraw_are_neutral(self):
        self.worker()
        admin = self.admin()
        for mode, target, amount in (
            *(("Tambah", "alice", value) for value in (*INVALID, None, "", " ", "abc", 0)),
            ("Tambah", None, 1),
            ("Tambah", "ghost", 1),
            ("Ganti", "alice", 1),
            ("Kurang", "alice", 26),
        ):
            with self.subTest(mode=mode, target=target, amount=amount):
                ok, message, preview = self.work.preview_admin_coin_adjustment(admin, mode, target, amount)
                self.assertTrue(ok)
                self.assertTrue(message)
                self.assertIsNone(preview)

    def test_monetary_preview_requires_an_active_admin_session(self):
        worker, admin = self.worker(), self.admin()
        sessions = self.read(self.sessions)
        sessions["sessions"][admin]["expires_at"] = "2000-01-01T00:00:00"
        self.write(self.sessions, sessions)
        original = self.sessions.read_bytes()
        for token in ("", worker, admin):
            self.assertEqual(
                self.work.preview_admin_coin_adjustment(token, "Tambah", "alice", 10),
                (False, "Akses khusus Admin Work Hub.", None),
            )
        self.assertEqual(self.sessions.read_bytes(), original)

    def test_admin_coin_adjustments_update_balance_and_history_without_work_rewards(self):
        worker, admin = self.worker(), self.admin()
        store = self.read(self.profiles)
        store["profiles"]["alice"]["daily"]["reward_coin"] = 49
        self.write(self.profiles, store)
        bank_ledger = self.data / "bank_ledger.json"
        bank_before = b'{"accounts":{"alice":{"benefit_usage":{"cashback_today_rp":1000}}}}'
        bank_ledger.write_bytes(bank_before)

        for action, amount, reason, before, after in (
            ("Tambah", "30", "  Bonus  ", 25, 55),
            ("Kurang", 12, "Koreksi", 55, 43),
        ):
            balances = self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", action, amount, reason))
            self.assertEqual(balances, {"balance_before_coin": before, "balance_after_coin": after})
            updated = self.read(self.profiles)
            profile = updated["profiles"]["alice"]
            self.assertEqual(profile["celeste_coin"], after)
            entry = profile["recent_activity"][0]
            expected = {
                "category": "admin_adjust", "admin_username": "work_admin", "net_coin": after - before,
                "reason": reason.strip(), "xp": 0, **balances,
            }
            self.assertEqual({key: entry[key] for key in expected}, expected)
            self.assertEqual(updated["audit_log"][0], {**entry, "worker": "alice"})
            self.assertEqual(updated["stats"], store["stats"])
            for key in ("daily", "total_reward_coin", "xp", "last_seen"):
                self.assertEqual(profile[key], store["profiles"]["alice"][key])

        self.assertEqual(bank_ledger.read_bytes(), bank_before)
        self.assertEqual(self.check_ok(self.work.get_worker_snapshot(worker))["celeste_coin"], 43)
        self.check_ok(self.work.claim_quick_job(worker, JOBS[0]))
        self.assertEqual(self.profile()["daily"]["reward_coin"], 50)
        self.now += 15
        self.assertIn("Plafon", self.work.claim_quick_job(worker, JOBS[0])[1])

    def test_admin_coin_subtraction_rejects_overdraw_and_allows_zero_balance(self):
        self.worker()
        admin = self.admin()
        original = self.profiles.read_bytes()
        result = self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", 26, "Koreksi")
        self.assertEqual(result, (False, "Saldo Celeste Coin tidak cukup.", None))
        self.assertEqual(self.profiles.read_bytes(), original)
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", 25, "Koreksi"))
        self.assertEqual(self.profile()["celeste_coin"], 0)

    def test_admin_coin_adjustment_rejects_non_admin_and_revoked_session(self):
        worker, admin = self.worker(), self.admin()
        self.work.logout_work_session(admin)
        original = self.profiles.read_bytes()
        for token in ("", worker, admin):
            with self.subTest(token_type=token.split("-")[0]):
                result = self.work.admin_adjust_coin_balance(token, "alice", "Tambah", 10, "Bonus")
                self.assertEqual(result, (False, "Akses khusus Admin Work Hub.", None))
        self.assertEqual(self.profiles.read_bytes(), original)

    def test_admin_coin_adjustment_rejects_invalid_input(self):
        self.worker()
        admin = self.admin()
        original = self.profiles.read_bytes()
        for target, action, amount, reason in (
            *(("alice", "Tambah", value, "Bonus") for value in (*INVALID, 0, "0")),
            ("alice", "Tambah", 1, ""),
            ("alice", "Tambah", 1, " \t\n"),
            ("alice", "Tambah", 1, True),
            ("ghost", "Tambah", 1, "Bonus"),
            ("alice", "Ganti", 1, "Bonus"),
        ):
            with self.subTest(target=target, action=action, amount=amount, reason=reason):
                result = self.work.admin_adjust_coin_balance(admin, target, action, amount, reason)
                self.assertFalse(result[0])
                self.assertIsNone(result[2])
        self.assertEqual(self.profiles.read_bytes(), original)

    def test_admin_coin_adjustment_failed_commit_preserves_balance_and_audit(self):
        self.worker()
        admin = self.admin()
        original = self.profiles.read_bytes()
        write_json = self.work.write_json_atomic

        def fail_profile_write(path, data):
            if Path(path) == self.profiles:
                raise OSError("synthetic write failure")
            return write_json(path, data)

        with patch.object(self.work, "write_json_atomic", side_effect=fail_profile_write):
            with self.assertLogs("work_service", level="ERROR"):
                result = self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", 10, "Bonus")
        self.assertEqual(result, (False, "Work Hub sementara tidak tersedia.", None))
        self.assertEqual(self.profiles.read_bytes(), original)

    def inbox_workers(self):
        alice = self.worker()
        bob_card = {**CARD, "bank_username": "bob", "holder_name": "BOB", "account_number": "5678"}
        with patch.object(self.bank.gateway_verify_debit_card, "return_value", (True, "", bob_card)):
            bob = self.worker()
        cards = {"alice": CARD, "bob": bob_card}
        self.bank.gateway_check_card_binding.side_effect = lambda username, _: (True, "", cards[username])
        return alice, bob

    def use_ordered_inbox_timestamps(self):
        # Windows may return the same timestamp for consecutive messages.
        start = datetime.now(timezone.utc)
        ticks = itertools.count()

        class OrderedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                current = start + timedelta(microseconds=next(ticks))
                return current.astimezone(tz) if tz is not None else current.astimezone().replace(tzinfo=None)

        self.enter(patch.object(self.work, "datetime", OrderedDatetime))

    def test_inbox_delivery_privacy_and_recent_admin_history(self):
        self.use_ordered_inbox_timestamps()
        alice, bob = self.inbox_workers()
        admin = self.admin()
        for index in range(11):
            self.check_ok(self.work.admin_send_work_inbox(admin, "global", "bob", f"Global {index}", "Isi"))
        self.check_ok(self.work.admin_send_work_inbox(admin, "private", " ALICE ", "Privat", "Isi privat"))

        alice_messages = self.check_ok(self.work.get_worker_work_inbox(alice))
        bob_messages = self.check_ok(self.work.get_worker_work_inbox(bob))
        self.assertEqual(alice_messages["unread_count"], 12)
        self.assertEqual(bob_messages["unread_count"], 11)
        private = alice_messages["messages"][0]
        self.assertEqual(
            {key: private[key] for key in ("target_type", "target_username", "title", "body", "category", "sender_admin")},
            {"target_type": "private", "target_username": "alice", "title": "Privat", "body": "Isi privat",
             "category": "announcement", "sender_admin": "work_admin"},
        )
        self.assertIsNotNone(datetime.fromisoformat(private["created_at"]).tzinfo)
        self.assertEqual([row["title"] for row in bob_messages["messages"]], [f"Global {i}" for i in range(10, -1, -1)])
        self.assertTrue(all(row["target_type"] == "global" and row["target_username"] is None
                            for row in bob_messages["messages"]))
        self.assertFalse(self.work.mark_work_inbox_read(bob, private["id"])[0])

        sent = self.check_ok(self.work.get_admin_work_inbox(admin))["messages"]
        self.assertEqual([row["id"] for row in sent], [row["id"] for row in alice_messages["messages"][:10]])

    def test_inbox_read_status_is_per_worker_and_bulk_marks_only_current_messages(self):
        alice, bob = self.inbox_workers()
        admin = self.admin()
        self.check_ok(self.work.admin_send_work_inbox(admin, "global", None, "Pengumuman", "Isi"))
        self.check_ok(self.work.admin_send_work_inbox(admin, "private", "alice", "Privat", "Isi"))
        messages = self.check_ok(self.work.get_worker_work_inbox(alice))["messages"]
        global_id = next(message["id"] for message in messages if message["target_type"] == "global")
        self.assertFalse(self.work.mark_work_inbox_read(alice)[0])
        for _ in range(2):
            marked = self.check_ok(self.work.mark_work_inbox_read(alice, global_id))
            self.assertEqual(marked["unread_count"], 1)
            global_message = next(message for message in marked["messages"] if message["id"] == global_id)
            self.assertFalse(global_message["unread"])
        bulk = self.check_ok(self.work.mark_work_inbox_read(alice, all_messages=True))
        self.assertEqual(bulk["unread_count"], 0)
        self.assertEqual(self.check_ok(self.work.get_worker_work_inbox(bob))["unread_count"], 1)

        self.check_ok(self.work.admin_send_work_inbox(admin, "global", None, "Baru", "Isi"))
        self.assertEqual(self.check_ok(self.work.get_worker_work_inbox(alice))["unread_count"], 1)
        self.assertEqual(self.check_ok(self.work.get_worker_work_inbox(bob))["unread_count"], 2)

    def test_inbox_retention_on_reads_and_writes_preserves_adjustment_audit(self):
        alice, bob = self.inbox_workers()
        admin = self.admin()
        for title in ("Global lama", "Batas global"):
            self.check_ok(self.work.admin_send_work_inbox(admin, "global", None, title, "Isi"))
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", 3, "Bonus"))
        self.check_ok(self.work.admin_send_work_inbox(admin, "private", "alice", "Privat baru", "Isi"))

        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=30)

        class FrozenInboxDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz is not None else now.astimezone().replace(tzinfo=None)

        self.enter(patch.object(self.work, "datetime", FrozenInboxDatetime))
        original = self.read(self.profiles)
        profile = original["profiles"]["alice"]
        expired_global, cutoff_global = original["inbox_messages"]
        expired_adjustment, fresh_private = profile["inbox_messages"]
        expired_at = (cutoff - timedelta(microseconds=1)).isoformat()
        expired_global["created_at"] = expired_adjustment["created_at"] = expired_at
        cutoff_global["created_at"] = cutoff.astimezone(timezone(timedelta(hours=7))).isoformat()
        fresh_private["created_at"] = (cutoff + timedelta(seconds=1)).isoformat()
        profile["inbox_read_ids"] = [expired_global["id"], expired_adjustment["id"], cutoff_global["id"]]
        original["profiles"]["bob"]["inbox_read_ids"] = [expired_global["id"], cutoff_global["id"]]

        for operation, run in (
            ("worker read", lambda: self.work.get_worker_work_inbox(alice)),
            ("admin read", lambda: self.work.get_admin_work_inbox(admin)),
            ("manual send", lambda: self.work.admin_send_work_inbox(admin, "global", None, "Baru", "Isi")),
            ("adjustment", lambda: self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", 1, "Bonus")),
            ("delete", lambda: self.work.delete_work_inbox_message(alice, fresh_private["id"])),
            ("mark read", lambda: self.work.mark_work_inbox_read(alice, cutoff_global["id"])),
        ):
            with self.subTest(operation=operation):
                self.write(self.profiles, original)
                result = self.check_ok(run())
                updated = self.read(self.profiles)
                stored_alice = updated["profiles"]["alice"]
                self.assertEqual(updated["inbox_messages"][0], cutoff_global)
                self.assertEqual(len(updated["inbox_messages"]), 2 if operation == "manual send" else 1)
                expected_private = [] if operation == "delete" else [fresh_private]
                if operation == "adjustment":
                    self.assertEqual(stored_alice["inbox_messages"][-1]["category"], "coin_adjust")
                    self.assertEqual(stored_alice["inbox_messages"][:-1], expected_private)
                else:
                    self.assertEqual(stored_alice["inbox_messages"], expected_private)
                for username in ("alice", "bob"):
                    self.assertEqual(updated["profiles"][username]["inbox_read_ids"], [cutoff_global["id"]])
                offset = 1 if operation == "adjustment" else 0
                self.assertEqual(updated["audit_log"][offset:], original["audit_log"])
                self.assertEqual(stored_alice["recent_activity"][offset:], profile["recent_activity"])
                if operation in ("worker read", "admin read"):
                    self.assertEqual({row["id"] for row in result["messages"]}, {cutoff_global["id"], fresh_private["id"]})
                self.assertEqual(self.check_ok(self.work.get_worker_work_inbox(bob))["unread_count"],
                                 1 if operation == "manual send" else 0)

    def test_worker_deletes_own_private_messages_and_clears_read_status(self):
        alice = self.worker()
        admin = self.admin()
        self.check_ok(self.work.admin_send_work_inbox(admin, "global", None, "Global", "Isi"))
        self.check_ok(self.work.admin_send_work_inbox(admin, "private", "alice", "Privat", "Isi"))
        self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", 3, "Bonus"))

        original = self.read(self.profiles)
        global_id = original["inbox_messages"][0]["id"]
        unread_id, read_id = [message["id"] for message in self.profile()["inbox_messages"]]
        self.check_ok(self.work.mark_work_inbox_read(alice, read_id))
        self.assertIn(read_id, self.profile()["inbox_read_ids"])

        result = self.check_ok(self.work.delete_work_inbox_message(alice, unread_id))
        self.assertEqual(result["unread_count"], 1)
        self.assertEqual({message["id"] for message in result["messages"]}, {global_id, read_id})
        self.assertEqual(self.check_ok(self.work.delete_work_inbox_message(alice, read_id))["unread_count"], 1)
        self.assertEqual(self.profile()["inbox_read_ids"], [])
        result = self.check_ok(self.work.get_worker_work_inbox(alice))
        self.assertEqual([message["id"] for message in result["messages"]], [global_id])
        self.assertEqual(self.read(self.profiles)["audit_log"], original["audit_log"])
        self.assertEqual(self.profile()["recent_activity"], original["profiles"]["alice"]["recent_activity"])

    def test_worker_cannot_delete_global_other_workers_or_missing_messages(self):
        alice, bob = self.inbox_workers()
        admin = self.admin()
        self.check_ok(self.work.admin_send_work_inbox(admin, "global", None, "Global", "Isi"))
        self.check_ok(self.work.admin_send_work_inbox(admin, "private", "alice", "Privat", "Isi"))
        original = self.profiles.read_bytes()
        global_id = self.read(self.profiles)["inbox_messages"][0]["id"]
        private_id = self.profile()["inbox_messages"][0]["id"]
        for token, message_id in ((alice, global_id), (bob, private_id), (alice, "missing")):
            with self.subTest(message_id=message_id):
                ok, error, data = self.work.delete_work_inbox_message(token, message_id)
                self.assertFalse(ok)
                self.assertEqual(error, "Pesan Inbox tidak tersedia atau tidak dapat dihapus.")
                self.assertIsNone(data)
        for token in (admin, "", "WRKS-invalid"):
            self.assertFalse(self.work.delete_work_inbox_message(token, private_id)[0])
        self.assertEqual(self.profiles.read_bytes(), original)

    def test_inbox_rejects_unauthorized_and_invalid_requests(self):
        worker, admin = self.worker(), self.admin()
        original = self.profiles.read_bytes()
        for token in ("", worker):
            self.assertFalse(self.work.admin_send_work_inbox(token, "global", None, "Judul", "Isi")[0])
            self.assertFalse(self.work.get_admin_work_inbox(token)[0])
        self.assertFalse(self.work.get_worker_work_inbox(admin)[0])
        self.assertFalse(self.work.mark_work_inbox_read(admin, all_messages=True)[0])
        for scope, worker_name, title, body in (
            ("group", None, "Judul", "Isi"),
            ("private", "", "Judul", "Isi"),
            ("private", "tidak_ada", "Judul", "Isi"),
            ("global", None, "  ", "Isi"),
            ("global", None, "Judul", None),
        ):
            self.assertFalse(self.work.admin_send_work_inbox(admin, scope, worker_name, title, body)[0])
        self.work.logout_work_session(admin)
        self.assertFalse(self.work.admin_send_work_inbox(admin, "global", None, "Judul", "Isi")[0])
        self.assertEqual(self.profiles.read_bytes(), original)

    def test_coin_adjust_creates_one_private_inbox_message_per_success(self):
        self.use_ordered_inbox_timestamps()
        alice, bob = self.inbox_workers()
        admin = self.admin()
        store = self.read(self.profiles)
        store["profiles"]["alice"]["celeste_coin"] = 1_108
        self.write(self.profiles, store)
        for action, amount, reason in (("Tambah", 25, "Bonus"), ("Kurang", 3, "Koreksi")):
            self.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", action, amount, reason))
        self.assertFalse(self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", 1_131, "Gagal")[0])

        inbox = self.check_ok(self.work.get_worker_work_inbox(alice))
        self.assertEqual(inbox["unread_count"], 2)
        for row, change, reason, before, after in zip(
            inbox["messages"], ("-3 Coin", "+25 Coin"), ("Koreksi", "Bonus"), ("1.133", "1.108"), ("1.130", "1.133"),
        ):
            self.assertEqual(row["category"], "coin_adjust")
            self.assertEqual(row["target_type"], "private")
            self.assertEqual(row["target_username"], "alice")
            self.assertEqual(row["sender_admin"], "work_admin")
            self.assertEqual(row["body"].splitlines(), [
                change, f"Alasan: {reason}", f"Saldo: {before} → {after} Coin",
            ])
        self.assertEqual(self.check_ok(self.work.get_worker_work_inbox(bob))["messages"], [])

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
        import work_coin_pool
        work_coin_pool.admin_adjust_work_coin_pool(
            admin, 1_000, "Seed pool tes paket slot", "seed-test-pkg-keep", data_folder=self.data
        )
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

    def test_snapshot_skips_unchanged_profile_write_and_throttles_last_seen(self):
        token = self.worker()
        # First snapshot ensures challenges & profile exist.
        self.check_ok(self.work.get_worker_snapshot(token))
        before_profiles = self.profiles.read_bytes()
        before_sessions = self.sessions.read_bytes()

        with patch.object(self.work, "write_json_atomic", wraps=self.work.write_json_atomic) as writer:
            self.check_ok(self.work.get_worker_snapshot(token))
        written_paths = [str(args[0]) for args, _ in writer.call_args_list]
        self.assertNotIn(str(self.profiles), written_paths)
        self.assertNotIn(str(self.sessions), written_paths)
        self.assertEqual(self.profiles.read_bytes(), before_profiles)
        self.assertEqual(self.sessions.read_bytes(), before_sessions)

        # Backdate last_seen beyond 60s throttle -> session write happens.
        sessions_data = self.read(self.sessions)
        sessions_data["sessions"][token]["last_seen"] = (
            datetime.now() - timedelta(seconds=120)
        ).isoformat(timespec="seconds")
        self.write(self.sessions, sessions_data)
        with patch.object(self.work, "write_json_atomic", wraps=self.work.write_json_atomic) as writer:
            self.check_ok(self.work.get_worker_snapshot(token))
        written_paths = [str(args[0]) for args, _ in writer.call_args_list]
        self.assertIn(str(self.sessions), written_paths)
        self.assertNotIn(str(self.profiles), written_paths)

    def test_read_json_retries_transient_permission_error(self):
        target = self.data / "retry_read.json"
        target.write_text(json.dumps({"ok": True}), encoding="utf-8")
        real_open = open
        attempts = {"n": 0}

        def flaky_open(path, mode="r", *args, **kwargs):
            if str(path) == str(target) and "r" in mode and attempts["n"] < 2:
                attempts["n"] += 1
                raise PermissionError("transient lock")
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=flaky_open), patch.object(self.work, "_retry_sleep"):
            data = self.work._read_json(str(target), {})
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(data, {"ok": True})


if __name__ == "__main__":
    unittest.main()
