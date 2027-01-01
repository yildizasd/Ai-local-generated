"""Unit & integration tests Tahap 5B untuk `work_coin_pool.py` dan `spin_mini_slot()`.

Seluruh pengujian berjalan terisolasi pada `TemporaryDirectory` tanpa menyentuh
`D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_service
import file_lock
import work_coin_pool as wcp
import work_service

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


class _FakeFreezeClient:
    """Stub klien IPC Control Plane untuk pengujian fail-closed freeze gate."""

    def __init__(
        self,
        *,
        work_allowed: bool = True,
        bank_gateway_allowed: bool = True,
        exc: Exception | None = None,
    ) -> None:
        self._work_allowed = work_allowed
        self._bank_gateway_allowed = bank_gateway_allowed
        self._exc = exc

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if self._exc is not None:
            raise self._exc
        if scope == "/work":
            return self._work_allowed
        return self._work_allowed

    def bank_requests_allowed(self, *, surface: str = "gateway") -> bool:
        if self._exc is not None:
            raise self._exc
        if surface == "gateway":
            return self._bank_gateway_allowed
        return self._bank_gateway_allowed


class Stage5BWorkCoinPoolTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="celeste-work-coin-pool-")
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.pool_path = self.data_dir / "work_coin_pool.json"
        self.lock_path = self.data_dir / "work_coin_pool.json.lock"
        self.profiles_path = self.data_dir / "work_profiles.json"

        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch_app_paths(self.data_dir))
        stack.enter_context(patch_bank_paths(bank_service, self.data_dir))
        pool_patch = patch.multiple(
            wcp,
            DATA_FOLDER=str(self.data_dir),
            WORK_COIN_POOL_PATH=str(self.pool_path),
            WORK_COIN_POOL_LOCK_PATH=str(self.lock_path),
        )
        pool_patch.start()
        self.addCleanup(pool_patch.stop)

        work_patch = patch.multiple(
            work_service,
            DATA_FOLDER=str(self.data_dir),
            _sync_to_dev_vault=lambda *_args: None,
            WORK_USERS_PATH=str(self.data_dir / "work_users.json"),
            WORK_SESSIONS_PATH=str(self.data_dir / "work_sessions.json"),
            WORK_PROFILES_PATH=str(self.profiles_path),
            WORK_SETTINGS_PATH=str(self.data_dir / "work_settings.json"),
            WORK_SECRET_PATH=str(self.data_dir / ".work_browser_secret"),
        )
        work_patch.start()
        self.addCleanup(work_patch.stop)

        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        self.admin_actor = {"role": "work_admin", "username": "admin_work"}
        self.t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=wcp.WIB_TZ)

    def _read_raw_pool(self) -> dict:
        return json.loads(self.pool_path.read_text(encoding="utf-8"))

    # ═══════════════════════════════════════════════════════════════
    # 1. MIGRASI S_0 SEKALI SEUMUR HIDUP & BACKWARD-COMPATIBILITY
    # ═══════════════════════════════════════════════════════════════

    def test_read_only_status_and_cb_key_before_file_exists(self) -> None:
        self.assertFalse(self.pool_path.exists())
        self.assertFalse(self.lock_path.exists())

        status = wcp.get_pool_status()
        self.assertFalse(status["pool_exists"])
        self.assertFalse(status["migration_initialized"])
        self.assertEqual(status["schema_version"], 1)
        self.assertEqual(status["balance_coin"], 0)
        self.assertEqual(status["max_allowed_bet"], 0)
        self.assertEqual(status["max_manual_adjust_coin"], 100_000)
        self.assertEqual(status["pool_invariant_delta"], 0)
        self.assertTrue(status["invariant_ok"])

        self.assertFalse(wcp.has_cb_processed_tx_key("cb-init-001"))
        # Read-only tidak boleh membuat file data maupun lock file
        self.assertFalse(self.pool_path.exists())
        self.assertFalse(self.lock_path.exists())

    def test_s0_migration_runs_once_and_never_overwrites(self) -> None:
        snap_first = {
            "profiles": {
                "andi": {"celeste_coin": 150},
                "budi": {"celeste_coin": 350},
            }
        }
        with wcp.work_coin_pool_lock():
            st1 = wcp.ensure_pool_initialized_locked(profiles_snapshot=snap_first, now=self.t0)

        self.assertTrue(self.pool_path.exists())
        self.assertEqual(st1["opening_migration_net_coin"], 500)
        self.assertEqual(st1["opening_migration_contra_coin"], -500)
        self.assertTrue(st1["migration_initialized"])
        self.assertEqual(wcp.compute_pool_invariant_delta(st1), 0)
        self.assertTrue(st1["audit_log"][0]["timestamp_wib"].endswith("+07:00"))
        self.assertEqual(list(self.data_dir.glob("*.tmp")), [])

        # Inisialisasi ulang dengan saldo user berbeda TIDAK boleh menimpa S_0
        snap_second = {
            "profiles": {
                "andi": {"celeste_coin": 9_999},
                "citra": {"celeste_coin": 1_000},
            }
        }
        with wcp.work_coin_pool_lock():
            st2 = wcp.ensure_pool_initialized_locked(
                profiles_snapshot=snap_second,
                now=self.t0 + timedelta(days=1),
            )

        self.assertEqual(st2["opening_migration_net_coin"], 500)
        self.assertEqual(st2["opening_migration_contra_coin"], -500)
        self.assertEqual(len(st2["audit_log"]), 1)

    def test_s0_migration_reads_work_profiles_json_when_snapshot_none(self) -> None:
        # Jika work_profiles.json belum ada -> S_0 = 0
        with wcp.work_coin_pool_lock():
            st = wcp.ensure_pool_initialized_locked(profiles_snapshot=None, now=self.t0)
        self.assertEqual(st["opening_migration_net_coin"], 0)
        self.assertEqual(st["opening_migration_contra_coin"], 0)
        self.assertTrue(st["migration_initialized"])

        # Pool baru di subfolder dengan work_profiles.json nyata
        sub = self.data_dir / "with_profiles"
        sub.mkdir()
        (sub / "work_profiles.json").write_text(
            json.dumps(
                {
                    "profiles": {
                        "worker_a": {"celeste_coin": 25},
                        "worker_b": {"celeste_coin": 75},
                    }
                }
            ),
            encoding="utf-8",
        )
        with wcp.work_coin_pool_lock(data_folder=sub):
            st_sub = wcp.ensure_pool_initialized_locked(data_folder=sub, now=self.t0)
        self.assertEqual(st_sub["opening_migration_net_coin"], 100)
        self.assertEqual(st_sub["opening_migration_contra_coin"], -100)
        self.assertEqual(wcp.compute_pool_invariant_delta(st_sub), 0)

    # ═══════════════════════════════════════════════════════════════
    # 2. INVARIAN Δ = 0 DI SELURUH OPERASI MUTASI
    # ═══════════════════════════════════════════════════════════════

    def test_invariant_delta_zero_across_all_flows(self) -> None:
        # 1. Admin manual adjust (+)
        adj_in = wcp.admin_adjust_work_coin_pool(
            self.admin_actor,
            1_000,
            "Modal awal operasional slot",
            "adj-001",
            profiles_snapshot={"u1": {"celeste_coin": 200}},
            now=self.t0,
        )
        self.assertFalse(adj_in["idempotent_replay"])
        self.assertEqual(adj_in["balance_before_coin"], 0)
        self.assertEqual(adj_in["balance_after_coin"], 1_000)
        self.assertEqual(adj_in["pool_invariant_delta"], 0)
        self.assertTrue(adj_in["executed_at_wib"].endswith("+07:00"))

        # Replay idempoten admin adjust (+)
        adj_in_replay = wcp.admin_adjust_work_coin_pool(
            self.admin_actor, 1_000, "Modal awal operasional slot", "adj-001", now=self.t0
        )
        self.assertTrue(adj_in_replay["idempotent_replay"])
        self.assertEqual(wcp.get_pool_status()["balance_coin"], 1_000)

        # Konflik payload pada idempotency key sama wajib ditolak
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.admin_adjust_work_coin_pool(
                self.admin_actor, 500, "Beda nominal", "adj-001", now=self.t0
            )

        # 2. Admin manual adjust (-)
        adj_out = wcp.admin_adjust_work_coin_pool(
            self.admin_actor, -200, "Koreksi alokasi cadangan", "adj-002", now=self.t0
        )
        self.assertEqual(adj_out["balance_after_coin"], 800)
        self.assertEqual(adj_out["pool_invariant_delta"], 0)

        # 3. CB Coin Loan
        loan = wcp.apply_cb_coin_loan(
            tx_id="CB-LOAN-1",
            idempotency_key="cb-loan-key-1",
            amount_coin=500,
            fx_rate_used=1_000,
            reason="Likuiditas pinjaman CB",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertFalse(loan["idempotent_replay"])
        self.assertEqual(loan["balance_after_coin"], 1_300)
        self.assertEqual(loan["pool_invariant_delta"], 0)
        self.assertTrue(wcp.has_cb_processed_tx_key("cb-loan-key-1"))

        loan_replay = wcp.apply_cb_coin_loan(
            tx_id="CB-LOAN-1",
            idempotency_key="cb-loan-key-1",
            amount_coin=500,
            fx_rate_used=1_000,
            reason="Likuiditas pinjaman CB",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertTrue(loan_replay["idempotent_replay"])
        self.assertEqual(wcp.get_pool_status()["balance_coin"], 1_300)

        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_loan(
                tx_id="CB-LOAN-1B",
                idempotency_key="cb-loan-key-1",
                amount_coin=600,
                fx_rate_used=1_000,
                reason="Konflik nominal",
                actor="central_bank",
                executed_at_wib=self.t0,
            )

        # 4. CB Coin Debit (pokok + bunga, pokok saja, bunga saja)
        deb1 = wcp.apply_cb_coin_debit(
            tx_id="CB-DEB-1",
            idempotency_key="cb-deb-key-1",
            interest_paid_coin=50,
            principal_repaid_coin=200,
            fx_rate_used=1_000,
            reason="Cicilan pokok dan bunga",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertEqual(deb1["balance_after_coin"], 1_050)
        self.assertEqual(deb1["pool_invariant_delta"], 0)
        self.assertTrue(wcp.has_cb_processed_tx_key("cb-deb-key-1"))

        deb1_replay = wcp.apply_cb_coin_debit(
            tx_id="CB-DEB-1",
            idempotency_key="cb-deb-key-1",
            interest_paid_coin=50,
            principal_repaid_coin=200,
            fx_rate_used=1_000,
            reason="Cicilan pokok dan bunga",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertTrue(deb1_replay["idempotent_replay"])

        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_debit(
                tx_id="CB-DEB-1B",
                idempotency_key="cb-deb-key-1",
                interest_paid_coin=60,
                principal_repaid_coin=200,
                fx_rate_used=1_000,
                reason="Konflik debit",
                actor="central_bank",
                executed_at_wib=self.t0,
            )

        deb2 = wcp.apply_cb_coin_debit(
            tx_id="CB-DEB-2",
            idempotency_key="cb-deb-key-2",
            interest_paid_coin=0,
            principal_repaid_coin=50,
            fx_rate_used=1_000,
            reason="Pelunasan pokok saja",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertEqual(deb2["balance_after_coin"], 1_000)

        deb3 = wcp.apply_cb_coin_debit(
            tx_id="CB-DEB-3",
            idempotency_key="cb-deb-key-3",
            interest_paid_coin=25,
            principal_repaid_coin=0,
            fx_rate_used=1_000,
            reason="Pembayaran bunga saja",
            actor="central_bank",
            executed_at_wib=self.t0,
        )
        self.assertEqual(deb3["balance_after_coin"], 975)

        # 5. Slot rounds (kalah, menang, batas tepat 0, overflow ditolak, replay)
        with wcp.work_coin_pool_lock():
            state = wcp.ensure_pool_initialized_locked(now=self.t0)

            loss = wcp.apply_slot_round_to_pool_state(
                state,
                wager_coin=25,
                payout_coin=0,
                idempotency_key="slot-001",
                receipt_meta={"worker": "andi", "tier": "miss"},
                now=self.t0,
            )
            self.assertFalse(loss["idempotent_replay"])
            self.assertEqual(loss["balance_after_coin"], 1_000)
            self.assertEqual(loss["pool_invariant_delta"], 0)

            win = wcp.apply_slot_round_to_pool_state(
                state,
                wager_coin=10,
                payout_coin=270,
                idempotency_key="slot-002",
                receipt_meta={"worker": "andi", "tier": "mega_jackpot"},
                now=self.t0,
            )
            self.assertEqual(win["balance_after_coin"], 740)
            self.assertEqual(win["pool_invariant_delta"], 0)

            # Receipt replay via get_slot_idempotency_receipt + apply
            found = wcp.get_slot_idempotency_receipt(state, "slot-002", now=self.t0)
            self.assertIsNotNone(found)
            self.assertEqual(found["payout_coin"], 270)
            replay = wcp.apply_slot_round_to_pool_state(
                state,
                wager_coin=10,
                payout_coin=270,
                idempotency_key="slot-002",
                now=self.t0,
            )
            self.assertTrue(replay["idempotent_replay"])
            self.assertEqual(state["balance_coin"], 740)

            # Overflow payout (balance + wager - payout == -1) ditolak tanpa ubah state
            before_wagers = state["total_wagers_in_coin"]
            before_payouts = state["total_payouts_out_coin"]
            with self.assertRaises(wcp.WorkCoinPoolInsufficientBalanceError):
                wcp.apply_slot_round_to_pool_state(
                    state,
                    wager_coin=10,
                    payout_coin=751,
                    idempotency_key="slot-overflow",
                    now=self.t0,
                )
            self.assertEqual(state["balance_coin"], 740)
            self.assertEqual(state["total_wagers_in_coin"], before_wagers)
            self.assertEqual(state["total_payouts_out_coin"], before_payouts)
            self.assertIsNone(wcp.get_slot_idempotency_receipt(state, "slot-overflow", now=self.t0))

            # Batas persis 0 (740 + 10 - 750 == 0) diizinkan
            exact_zero = wcp.apply_slot_round_to_pool_state(
                state,
                wager_coin=10,
                payout_coin=750,
                idempotency_key="slot-exact-zero",
                now=self.t0,
            )
            self.assertEqual(exact_zero["balance_after_coin"], 0)
            self.assertEqual(exact_zero["pool_invariant_delta"], 0)
            wcp.save_pool_state_locked(state)

        status = wcp.get_pool_status()
        self.assertEqual(status["balance_coin"], 0)
        self.assertEqual(status["manual_adjustment_net_coin"], 800)
        self.assertEqual(status["manual_adjustment_contra_coin"], -800)
        self.assertEqual(status["cb_issued_in_coin"], 500)
        self.assertEqual(status["cb_repaid_out_coin"], 250)
        self.assertEqual(status["cb_interest_burned_out_coin"], 75)
        self.assertEqual(status["cb_coin_issuance_contra"], -500)
        self.assertEqual(status["cb_coin_burn_sink"], 325)
        self.assertEqual(status["total_wagers_in_coin"], 45)
        self.assertEqual(status["total_payouts_out_coin"], 1_020)
        self.assertEqual(status["pool_invariant_delta"], 0)
        self.assertTrue(status["invariant_ok"])

    def test_recent_spins_and_audit_log_caps(self) -> None:
        wcp.admin_adjust_work_coin_pool(
            self.admin_actor, 50_000, "Isi modal uji cap", "cap-init", now=self.t0
        )
        # Audit log cap 500
        for i in range(520):
            wcp.admin_adjust_work_coin_pool(
                self.admin_actor,
                1,
                f"Audit uji {i}",
                f"cap-aud-{i}",
                now=self.t0 + timedelta(seconds=i),
            )
        raw = self._read_raw_pool()
        self.assertEqual(len(raw["audit_log"]), 500)

        # Recent spins cap 200
        with wcp.work_coin_pool_lock():
            state = wcp.ensure_pool_initialized_locked(now=self.t0)
            for i in range(230):
                wcp.apply_slot_round_to_pool_state(
                    state,
                    wager_coin=1,
                    payout_coin=0,
                    idempotency_key=f"cap-spin-{i}",
                    now=self.t0 + timedelta(seconds=i),
                )
            wcp.save_pool_state_locked(state)
        raw = self._read_raw_pool()
        self.assertEqual(len(raw["recent_spins"]), 200)
        self.assertEqual(raw["recent_spins"][-1]["idempotency_key"], "cap-spin-229")

    # ═══════════════════════════════════════════════════════════════
    # 3. VALIDASI FAIL-CLOSED, OTORISASI, & FREEZE GATE
    # ═══════════════════════════════════════════════════════════════

    def test_invalid_stored_manual_limit_cannot_authorize_a_credit(self) -> None:
        wcp.admin_adjust_work_coin_pool(self.admin_actor, 100, "Saldo awal tes", "init", now=self.t0)
        state = json.loads(self.pool_path.read_text(encoding="utf-8"))
        for invalid in (100_001, True, -1, 1.0):
            with self.subTest(invalid=invalid):
                self.pool_path.write_text(json.dumps({**state, "max_manual_adjust_coin": invalid}), encoding="utf-8")
                before = self.pool_path.read_bytes()
                if invalid == 100_001:
                    self.assertEqual(wcp.get_pool_status()["pool_invariant_delta"], 0)
                with self.assertRaises((wcp.WorkCoinPoolStorageError, wcp.WorkCoinPoolValidationError)):
                    wcp.admin_adjust_work_coin_pool(self.admin_actor, 1, "Kredit tes", "invalid", now=self.t0)
                self.assertEqual(self.pool_path.read_bytes(), before)

    def test_fail_closed_validation_admin_cb_and_slot(self) -> None:
        wcp.admin_adjust_work_coin_pool(
            self.admin_actor, 100, "Saldo awal tes", "val-init", now=self.t0
        )

        # delta_coin tidak valid (0, bool, float, string, None, > max)
        bad_deltas = [0, True, False, 1.5, 1.0, "10", None, 100_001, -100_001]
        for idx, bad in enumerate(bad_deltas):
            with self.subTest(bad_delta=bad):
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.admin_adjust_work_coin_pool(
                        self.admin_actor, bad, "Alasan valid", f"bad-d-{idx}", now=self.t0
                    )

        # Alasan pendek / spasi / control char
        for idx, bad_reason in enumerate(["", "   ", "ab", "a b", "ok\x00test", 123]):
            with self.subTest(bad_reason=bad_reason):
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.admin_adjust_work_coin_pool(
                        self.admin_actor, 10, bad_reason, f"bad-r-{idx}", now=self.t0
                    )

        # idempotency_key kosong
        for bad_key in ("", "   ", None, 999):
            with self.subTest(bad_key=bad_key):
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.admin_adjust_work_coin_pool(
                        self.admin_actor, 10, "Alasan valid", bad_key, now=self.t0
                    )

        # Saldo negatif ditolak
        with self.assertRaises(wcp.WorkCoinPoolInsufficientBalanceError):
            wcp.admin_adjust_work_coin_pool(
                self.admin_actor, -101, "Tarik berlebih", "neg-adj", now=self.t0
            )
        with self.assertRaises(wcp.WorkCoinPoolInsufficientBalanceError):
            wcp.apply_cb_coin_debit(
                "TX-NEG", "cb-neg", 50, 51, 1_000, "Debit berlebih", "cb", self.t0
            )

        # Strict bool/float pada CB helpers
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_loan("TX1", "cb-bool", True, 1_000, "Valid reason", "cb", self.t0)
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_loan("TX2", "cb-float", 10.0, 1_000, "Valid reason", "cb", self.t0)
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_loan("TX3", "cb-fx-float", 10, 1000.0, "Valid reason", "cb", self.t0)
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_debit("TX4", "cb-zero", 0, 0, 1_000, "Zero debit", "cb", self.t0)
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.apply_cb_coin_debit("TX5", "cb-b-deb", False, 10, 1_000, "Bool debit", "cb", self.t0)

        # Strict bool/float pada slot helpers
        with wcp.work_coin_pool_lock():
            st = wcp.ensure_pool_initialized_locked(now=self.t0)
            with self.assertRaises(wcp.WorkCoinPoolValidationError):
                wcp.apply_slot_round_to_pool_state(st, True, 0, "sl-bool", now=self.t0)
            with self.assertRaises(wcp.WorkCoinPoolValidationError):
                wcp.apply_slot_round_to_pool_state(st, 10, 1.0, "sl-float", now=self.t0)
            with self.assertRaises(wcp.WorkCoinPoolValidationError):
                wcp.apply_slot_round_to_pool_state(st, 0, 0, "sl-zero", now=self.t0)

        self.assertEqual(wcp.get_pool_status()["balance_coin"], 100)
        self.assertEqual(wcp.get_pool_status()["pool_invariant_delta"], 0)

    def test_authorization_requires_work_admin_rejects_worker_and_hrd(self) -> None:
        # Buat akun & sesi admin /work sungguhan (token WADM-...)
        ok, msg, admin_token = work_service.setup_first_work_admin(
            "admin_real", "StrongPass123!", "StrongPass123!", display_name="Admin Real"
        )
        self.assertTrue(ok, msg)
        self.assertTrue(admin_token.startswith("WADM-"))

        # Buat token sesi pekerja biasa di work_sessions.json
        sessions = json.loads((self.data_dir / "work_sessions.json").read_text(encoding="utf-8"))
        worker_token = "WRKS-fake-worker-session-token"
        sessions["sessions"][worker_token] = {
            "role": "worker",
            "bank_username": "andi",
            "card_fingerprint": "fp-andi",
            "created_at": "2026-12-28T10:00:00",
            "last_seen": "2026-12-28T10:00:00",
            "expires_at": "2027-01-28T10:00:00",
        }
        (self.data_dir / "work_sessions.json").write_text(json.dumps(sessions), encoding="utf-8")

        unauthorized_actors = [
            worker_token,
            "",
            "   ",
            "WADM-nonexistent-token",
            {"role": "worker", "username": "andi"},
            {"role": "worker", "username": "hrd_user", "tier_id": "hrd"},
            {"role": "hrd", "username": "hrd_user"},
            {"role": "bank_admin", "username": "bank_adm"},
            None,
            12345,
        ]
        for idx, actor in enumerate(unauthorized_actors):
            with self.subTest(actor=actor):
                with self.assertRaises(wcp.WorkCoinPoolAuthorizationError):
                    wcp.admin_adjust_work_coin_pool(
                        actor, 10, "Percobaan ilegal", f"unauth-{idx}", now=self.t0
                    )

        # Token admin /work valid berhasil
        res = wcp.admin_adjust_work_coin_pool(
            admin_token, 250, "Modal resmi dari WADM", "auth-ok-token", now=self.t0
        )
        self.assertEqual(res["actor"], "admin_real")
        self.assertEqual(res["balance_after_coin"], 250)
        self.assertEqual(res["pool_invariant_delta"], 0)

    def test_freeze_gates_fail_closed_before_lock(self) -> None:
        def _forbid_lock(*args, **kwargs):
            raise AssertionError("Lock tidak boleh diambil saat Freeze aktif atau IPC putus!")

        blocked_clients = [
            ("work_or_global_freeze", _FakeFreezeClient(work_allowed=False)),
            ("ipc_down", _FakeFreezeClient(exc=RuntimeError("IPC disconnected"))),
        ]
        for label, client in blocked_clients:
            with self.subTest(gate=label):
                bank_service.set_control_plane_client(client)
                with patch.object(wcp, "get_process_file_lock", side_effect=_forbid_lock):
                    with self.assertRaises(wcp.WorkCoinPoolFreezeError):
                        wcp.admin_adjust_work_coin_pool(
                            self.admin_actor, 50, "Harus diblokir", f"frz-{label}", now=self.t0
                        )
        self.assertFalse(self.pool_path.exists())

    # ═══════════════════════════════════════════════════════════════
    # 4. PEMISAHAN 3 STORE IDEMPOTENSI (ROTASI SLOT TIDAK SENTUH CB/MANUAL)
    # ═══════════════════════════════════════════════════════════════

    def test_slot_idempotency_rotation_preserves_cb_and_manual_stores(self) -> None:
        # Seed manual adjust & CB key permanen pada T0
        wcp.admin_adjust_work_coin_pool(
            self.admin_actor, 10_000, "Seed manual permanent", "manual-perm-001", now=self.t0
        )
        wcp.apply_cb_coin_loan(
            tx_id="CB-PERM-1",
            idempotency_key="cb-perm-001",
            amount_coin=5_000,
            fx_rate_used=1_000,
            reason="Seed CB permanent",
            actor="central_bank",
            executed_at_wib=self.t0,
        )

        # Rotasi kapasitas: > 2.000 entri slot
        with wcp.work_coin_pool_lock():
            state = wcp.ensure_pool_initialized_locked(now=self.t0)
            for i in range(2_050):
                wcp.apply_slot_round_to_pool_state(
                    state,
                    wager_coin=1,
                    payout_coin=0,
                    idempotency_key=f"slot-cap-{i}",
                    now=self.t0 + timedelta(seconds=i),
                )
            wcp.save_pool_state_locked(state)

        raw = self._read_raw_pool()
        self.assertEqual(len(raw["slot_processed_idempotency_keys"]), 2_000)
        self.assertNotIn("slot-cap-0", raw["slot_processed_idempotency_keys"])
        self.assertNotIn("slot-cap-49", raw["slot_processed_idempotency_keys"])
        self.assertIn("slot-cap-50", raw["slot_processed_idempotency_keys"])
        self.assertIn("slot-cap-2049", raw["slot_processed_idempotency_keys"])
        self.assertIn("manual-perm-001", raw["manual_adjust_processed_keys"])
        self.assertIn("cb-perm-001", raw["cb_processed_tx_keys"])

        # Rotasi TTL: > 7 hari setelah entri terakhir
        after_ttl = self.t0 + timedelta(days=7, seconds=2_050)
        with wcp.work_coin_pool_lock():
            state = wcp.ensure_pool_initialized_locked(now=after_ttl)
            # Receipt lama dianggap kedaluwarsa oleh helper
            self.assertIsNone(
                wcp.get_slot_idempotency_receipt(state, "slot-cap-2049", now=after_ttl)
            )
            wcp.apply_slot_round_to_pool_state(
                state,
                wager_coin=2,
                payout_coin=0,
                idempotency_key="slot-after-ttl",
                now=after_ttl,
            )
            wcp.save_pool_state_locked(state)

        raw_after = self._read_raw_pool()
        self.assertEqual(list(raw_after["slot_processed_idempotency_keys"].keys()), ["slot-after-ttl"])
        self.assertIn("manual-perm-001", raw_after["manual_adjust_processed_keys"])
        self.assertIn("cb-perm-001", raw_after["cb_processed_tx_keys"])
        self.assertTrue(wcp.has_cb_processed_tx_key("cb-perm-001"))

    # ═══════════════════════════════════════════════════════════════
    # 5. HELPER MATEMATIKA & REKONSILIASI
    # ═══════════════════════════════════════════════════════════════

    def test_max_slot_payout_and_max_allowed_bet_integer_math(self) -> None:
        self.assertEqual(wcp.compute_max_slot_payout(0, 27), 0)
        self.assertEqual(wcp.compute_max_slot_payout(10, 27), 270)
        self.assertEqual(wcp.compute_max_allowed_bet(0, 27), 0)
        self.assertEqual(wcp.compute_max_allowed_bet(26, 27), 0)
        self.assertEqual(wcp.compute_max_allowed_bet(27, 27), 1)
        self.assertEqual(wcp.compute_max_allowed_bet(100, 27), 3)

        # Dualitas batas floor division
        for bal in (0, 1, 26, 27, 28, 53, 54, 1_000):
            max_bet = wcp.compute_max_allowed_bet(bal, 27)
            self.assertLessEqual(wcp.compute_max_slot_payout(max_bet, 27), bal)
            self.assertGreater(wcp.compute_max_slot_payout(max_bet + 1, 27), bal)

        # Tolak bool, float, negatif, dan max_mult <= 0
        for bad in (True, False, 1.0, 2.5, -1, "10"):
            with self.subTest(bad_val=bad):
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.compute_max_slot_payout(bad, 27)
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.compute_max_slot_payout(10, bad)
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.compute_max_allowed_bet(bad, 27)
                with self.assertRaises(wcp.WorkCoinPoolValidationError):
                    wcp.compute_max_allowed_bet(100, bad)
        with self.assertRaises(wcp.WorkCoinPoolValidationError):
            wcp.compute_max_allowed_bet(100, 0)

    def test_external_coin_delta_inferred_reconciliation(self) -> None:
        # S_0 = 300
        wcp.admin_adjust_work_coin_pool(
            self.admin_actor,
            500,
            "Modal pool slot",
            "rec-init",
            profiles_snapshot={"profiles": {"a": {"celeste_coin": 100}, "b": {"celeste_coin": 200}}},
            now=self.t0,
        )
        # Putaran slot: wager 40, payout 15 -> user turun 25 menjadi 275, pool naik 25 menjadi 525
        with wcp.work_coin_pool_lock():
            st = wcp.ensure_pool_initialized_locked(now=self.t0)
            wcp.apply_slot_round_to_pool_state(st, 40, 15, "rec-spin-1", now=self.t0)
            wcp.save_pool_state_locked(st)

        # Tanpa arus eksternal -> external_coin_delta_inferred == 0
        rec_zero = wcp.compute_coin_reconciliation(
            {"profiles": {"a": {"celeste_coin": 75}, "b": {"celeste_coin": 200}}}
        )
        self.assertEqual(rec_zero["pool_invariant_delta"], 0)
        self.assertEqual(rec_zero["external_coin_delta_inferred"], 0)
        self.assertEqual(rec_zero["opening_migration_net_coin"], 300)
        self.assertEqual(rec_zero["net_slot_flow_to_pool_coin"], 25)
        self.assertTrue(rec_zero["invariant_ok"])

        # Dengan arus eksternal +60 (mis. hadiah misi / topup Shop) -> inferred == +60
        rec_in = wcp.compute_coin_reconciliation(
            {"profiles": {"a": {"celeste_coin": 135}, "b": {"celeste_coin": 200}}}
        )
        self.assertEqual(rec_in["pool_invariant_delta"], 0)
        self.assertEqual(rec_in["external_coin_delta_inferred"], 60)

        # Dengan arus eksternal -100 (mis. cashout Shop) -> inferred == -100
        rec_out = wcp.compute_coin_reconciliation(
            {"profiles": {"a": {"celeste_coin": 75}, "b": {"celeste_coin": 100}}}
        )
        self.assertEqual(rec_out["pool_invariant_delta"], 0)
        self.assertEqual(rec_out["external_coin_delta_inferred"], -100)


class Stage5B2SpinMiniSlotIntegrationTests(unittest.TestCase):
    """Tes integrasi end-to-end `work_service.spin_mini_slot()` <-> `work_coin_pool.py`."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="celeste-stage5b2-slot-")
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.pool_path = self.data_dir / "work_coin_pool.json"
        self.lock_path = self.data_dir / "work_coin_pool.json.lock"
        self.profiles_path = self.data_dir / "work_profiles.json"
        self.settings_path = self.data_dir / "work_settings.json"
        self.users_path = self.data_dir / "work_users.json"
        self.sessions_path = self.data_dir / "work_sessions.json"

        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch_app_paths(self.data_dir))
        stack.enter_context(patch_bank_paths(bank_service, self.data_dir))
        pool_patch = patch.multiple(
            wcp,
            DATA_FOLDER=str(self.data_dir),
            WORK_COIN_POOL_PATH=str(self.pool_path),
            WORK_COIN_POOL_LOCK_PATH=str(self.lock_path),
        )
        pool_patch.start()
        self.addCleanup(pool_patch.stop)

        work_patch = patch.multiple(
            work_service,
            DATA_FOLDER=str(self.data_dir),
            _sync_to_dev_vault=lambda *_args: None,
            WORK_USERS_PATH=str(self.users_path),
            WORK_SESSIONS_PATH=str(self.sessions_path),
            WORK_PROFILES_PATH=str(self.profiles_path),
            WORK_SETTINGS_PATH=str(self.settings_path),
            WORK_SECRET_PATH=str(self.data_dir / ".work_browser_secret"),
        )
        work_patch.start()
        self.addCleanup(work_patch.stop)

        self.cards = {
            "alice": {
                "bank_username": "alice",
                "account_number": "1001",
                "holder_name": "ALICE",
                "card_last4": "1001",
                "card_expiry": "12/35",
                "card_fingerprint": "fp-alice",
                "balance_rp": 100_000,
            },
            "bob": {
                "bank_username": "bob",
                "account_number": "1002",
                "holder_name": "BOB",
                "card_last4": "1002",
                "card_expiry": "12/35",
                "card_fingerprint": "fp-bob",
                "balance_rp": 100_000,
            },
        }
        verify_patch = patch.object(
            work_service,
            "gateway_verify_debit_card",
            side_effect=lambda num, exp, cvv: (
                True,
                "",
                self.cards["bob"] if str(num).endswith("1002") else self.cards["alice"],
            ),
        )
        verify_patch.start()
        self.addCleanup(verify_patch.stop)

        bind_patch = patch.object(
            work_service,
            "gateway_check_card_binding",
            side_effect=lambda username, fp: (True, "", self.cards[username]),
        )
        bind_patch.start()
        self.addCleanup(bind_patch.stop)

        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        ok, msg, self.admin_token = work_service.setup_first_work_admin(
            "slot_admin", "StrongPass123!", "StrongPass123!", display_name="Slot Admin"
        )
        self.assertTrue(ok, msg)

        ok, msg, self.alice_token = work_service.login_worker_with_card(
            "9999000000001001", "12/35", "111"
        )
        self.assertTrue(ok, msg)

        self.t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=wcp.WIB_TZ)

    def _seed_pool(self, amount: int, key: str = "seed-pool-001") -> dict:
        return wcp.admin_adjust_work_coin_pool(
            self.admin_token,
            amount,
            "Modal kas bandar Slot Mini untuk pengujian integrasi",
            key,
            data_folder=self.data_dir,
            now=self.t0,
        )

    def _read_profiles(self) -> dict:
        return json.loads(self.profiles_path.read_text(encoding="utf-8"))

    def _write_profiles(self, store: dict) -> None:
        self.profiles_path.write_text(json.dumps(store), encoding="utf-8")

    def _login_bob(self) -> str:
        ok, msg, token = work_service.login_worker_with_card(
            "9999000000001002", "12/35", "222"
        )
        self.assertTrue(ok, msg)
        return token

    def test_end_to_end_loss_win_and_multi_spin_delta_zero(self) -> None:
        # Starter coin alice = 25; seed pool = 1.000
        self._seed_pool(1_000)
        initial_user = self._read_profiles()["profiles"]["alice"]["celeste_coin"]
        initial_pool = wcp.get_pool_status(data_folder=self.data_dir)["balance_coin"]
        initial_total = initial_user + initial_pool
        self.assertEqual(initial_user, 25)
        self.assertEqual(initial_pool, 1_000)

        # 1. Kalah (payout == 0): bet 5
        with patch.object(work_service, "_draw_slot_round", return_value=("miss", [0, 3, 8])):
            ok, msg, res_loss = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=5, idempotency_key="e2e-loss"
            )
        self.assertTrue(ok, msg)
        self.assertEqual(res_loss["bet_coin"], 5)
        self.assertEqual(res_loss["payout_coin"], 0)
        self.assertEqual(res_loss["celeste_coin"], 20)
        self.assertEqual(res_loss["pool_balance_after_coin"], 1_005)
        self.assertEqual(res_loss["pool_invariant_delta"], 0)
        self.assertFalse(res_loss["idempotent_replay"])

        st1 = wcp.get_pool_status(data_folder=self.data_dir)
        self.assertEqual(st1["balance_coin"], 1_005)
        self.assertEqual(st1["total_wagers_in_coin"], 5)
        self.assertEqual(st1["total_payouts_out_coin"], 0)
        self.assertEqual(st1["pool_invariant_delta"], 0)
        self.assertEqual(res_loss["celeste_coin"] + st1["balance_coin"], initial_total)

        # 2. Menang (payout > 0): bet 2, jackpot x20 -> payout 40
        with patch.object(work_service, "_draw_slot_round", return_value=("jackpot", [3, 3, 3])):
            ok, msg, res_win = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=2, idempotency_key="e2e-win"
            )
        self.assertTrue(ok, msg)
        self.assertEqual(res_win["bet_coin"], 2)
        self.assertEqual(res_win["payout_coin"], 40)
        self.assertEqual(res_win["celeste_coin"], 58)
        self.assertEqual(res_win["pool_balance_after_coin"], 967)
        self.assertEqual(res_win["pool_invariant_delta"], 0)

        st2 = wcp.get_pool_status(data_folder=self.data_dir)
        self.assertEqual(st2["balance_coin"], 967)
        self.assertEqual(st2["total_wagers_in_coin"], 7)
        self.assertEqual(st2["total_payouts_out_coin"], 40)
        self.assertEqual(st2["pool_invariant_delta"], 0)
        self.assertEqual(res_win["celeste_coin"] + st2["balance_coin"], initial_total)

        # 3. Multi-spin paket (pkg_1: 5 putaran, total 5 Coin) dengan hasil campuran
        outcomes = [
            ("miss", [0, 3, 8]),
            ("double", [4, 4, 1]),       # payout 2
            ("straight", [1, 2, 3]),     # payout 8
            ("miss", [9, 4, 0]),
            ("double", [7, 7, 2]),       # payout 2
        ]
        with patch.object(work_service, "_draw_slot_round", side_effect=outcomes):
            ok, msg, res_pkg = work_service.spin_mini_slot(
                self.alice_token, mode="coin", package_id="pkg_1", idempotency_key="e2e-pkg"
            )
        self.assertTrue(ok, msg)
        self.assertEqual(res_pkg["spin_count"], 5)
        self.assertEqual(res_pkg["bet_coin"], 5)
        self.assertEqual(res_pkg["payout_coin"], 12)
        self.assertEqual(res_pkg["celeste_coin"], 65)
        self.assertEqual(res_pkg["pool_balance_after_coin"], 960)
        self.assertEqual(res_pkg["pool_invariant_delta"], 0)

        final_prof = self._read_profiles()
        final_user = final_prof["profiles"]["alice"]["celeste_coin"]
        st3 = wcp.get_pool_status(data_folder=self.data_dir)
        self.assertEqual(final_user, 65)
        self.assertEqual(st3["balance_coin"], 960)
        self.assertEqual(st3["total_wagers_in_coin"], 12)
        self.assertEqual(st3["total_payouts_out_coin"], 52)
        self.assertEqual(st3["pool_invariant_delta"], 0)
        self.assertEqual(final_user + st3["balance_coin"], initial_total)

        rec = wcp.compute_coin_reconciliation(final_prof, data_folder=self.data_dir)
        self.assertEqual(rec["pool_invariant_delta"], 0)
        self.assertEqual(rec["external_coin_delta_inferred"], 0)
        self.assertTrue(rec["invariant_ok"])

    def test_liquidity_guardrail_fail_closed_before_rng_and_exact_boundary(self) -> None:
        def _forbid_rng(*args, **kwargs):
            raise AssertionError("RNG tidak boleh dipanggil saat kas bandar slot tidak cukup!")

        # 1. Pool belum ada (balance_coin == 0)
        before_profiles = self.profiles_path.read_bytes()
        with (
            patch.object(work_service.secrets, "randbelow", side_effect=_forbid_rng),
            patch.object(work_service, "_draw_slot_round", side_effect=_forbid_rng),
        ):
            ok, msg, res = work_service.spin_mini_slot(self.alice_token, mode="coin", bet_amount_coin=1)
        self.assertFalse(ok)
        self.assertIsNone(res)
        self.assertEqual(msg, work_service.SLOT_POOL_INSUFFICIENT_MSG)
        self.assertFalse(self.pool_path.exists())
        self.assertEqual(self.profiles_path.read_bytes(), before_profiles)

        # 2. Pool persis max_payout - 1 untuk single bet (5 * 27 = 135; pool = 134) & paket pkg_1 (price 5)
        self._seed_pool(134, key="seed-guardrail")
        before_profiles = self.profiles_path.read_bytes()
        before_pool = self.pool_path.read_bytes()
        with (
            patch.object(work_service.secrets, "randbelow", side_effect=_forbid_rng),
            patch.object(work_service, "_draw_slot_round", side_effect=_forbid_rng),
        ):
            ok_single, msg_single, res_single = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=5
            )
            ok_pkg, msg_pkg, res_pkg = work_service.spin_mini_slot(
                self.alice_token, mode="coin", package_id="pkg_1"
            )
        self.assertFalse(ok_single)
        self.assertIsNone(res_single)
        self.assertEqual(msg_single, work_service.SLOT_POOL_INSUFFICIENT_MSG)
        self.assertFalse(ok_pkg)
        self.assertIsNone(res_pkg)
        self.assertEqual(msg_pkg, work_service.SLOT_POOL_INSUFFICIENT_MSG)
        self.assertEqual(self.profiles_path.read_bytes(), before_profiles)
        self.assertEqual(self.pool_path.read_bytes(), before_pool)

        # 3. Batas persis balance_coin == max_payout (135 == 5 * 27) lolos dan menjaga Δ == 0
        self._seed_pool(1, key="seed-guardrail-plus-1")
        with patch.object(work_service, "_draw_slot_round", return_value=("mega_jackpot", [7, 7, 7])):
            ok_exact, msg_exact, res_exact = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=5, idempotency_key="exact-max-payout"
            )
        self.assertTrue(ok_exact, msg_exact)
        self.assertEqual(res_exact["payout_coin"], 135)
        self.assertEqual(res_exact["celeste_coin"], 155)  # 25 - 5 + 135
        self.assertEqual(res_exact["pool_balance_after_coin"], 5)  # 135 + 5 - 135
        self.assertEqual(res_exact["pool_invariant_delta"], 0)

    def test_idempotency_replay_conflicts_and_strict_int_validation(self) -> None:
        self._seed_pool(1_000, key="seed-idem")
        bob_token = self._login_bob()

        # Aktifkan cooldown agar replay juga teruji melewati cooldown
        ok, msg, _ = work_service.update_work_settings(self.admin_token, {"slot_cooldown_seconds": 60})
        self.assertTrue(ok, msg)

        # Validasi integer murni (0, negatif, bool, float, out-of-range)
        before_profiles = self.profiles_path.read_bytes()
        before_pool = self.pool_path.read_bytes()
        for bad_bet in (0, -1, True, False, 1.0, 1.5, 10_000_001, "1"):
            with self.subTest(bad_bet=bad_bet):
                ok_bad, _, res_bad = work_service.spin_mini_slot(
                    self.alice_token, mode="coin", bet_amount_coin=bad_bet
                )
                self.assertFalse(ok_bad)
                self.assertIsNone(res_bad)
        self.assertEqual(self.profiles_path.read_bytes(), before_profiles)
        self.assertEqual(self.pool_path.read_bytes(), before_pool)

        # Spin pertama berhasil
        with patch.object(work_service, "_draw_slot_round", return_value=("double", [5, 5, 1])):
            ok1, msg1, res1 = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=5, idempotency_key="idem-spin-001"
            )
        self.assertTrue(ok1, msg1)
        self.assertEqual(res1["celeste_coin"], 30)  # 25 - 5 + 10
        self.assertEqual(res1["pool_balance_after_coin"], 995)
        self.assertFalse(res1["idempotent_replay"])

        # Turunkan saldo alice ke 0; replay dengan key sama tetap mengembalikan hasil tersimpan tanpa RNG
        store = self._read_profiles()
        store["profiles"]["alice"]["celeste_coin"] = 0
        self._write_profiles(store)
        with patch.object(
            work_service,
            "_draw_slot_round",
            side_effect=AssertionError("RNG tidak boleh dipanggil saat replay idempoten!"),
        ):
            ok2, msg2, res2 = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=5, idempotency_key="idem-spin-001"
            )
        self.assertTrue(ok2, msg2)
        self.assertEqual(msg2, msg1)
        self.assertTrue(res2["idempotent_replay"])
        self.assertEqual(res2["spin_nonce"], res1["spin_nonce"])
        self.assertEqual(res2["payout_coin"], res1["payout_coin"])
        self.assertEqual(res2["pool_invariant_delta"], 0)

        # Pastikan tidak ada debit/payout/spin ganda
        after_prof = self._read_profiles()["profiles"]["alice"]
        after_pool = wcp.get_pool_status(data_folder=self.data_dir)
        self.assertEqual(after_prof["celeste_coin"], 0)
        self.assertEqual(after_prof["slot_spins"], 1)
        self.assertEqual(after_pool["balance_coin"], 995)
        self.assertEqual(after_pool["total_wagers_in_coin"], 5)
        self.assertEqual(after_pool["total_payouts_out_coin"], 10)

        # Konflik: bet berbeda atau worker berbeda memakai idempotency_key yang sama
        ok_diff_bet, _, res_diff_bet = work_service.spin_mini_slot(
            self.alice_token, mode="coin", bet_amount_coin=2, idempotency_key="idem-spin-001"
        )
        ok_diff_user, _, res_diff_user = work_service.spin_mini_slot(
            bob_token, mode="coin", bet_amount_coin=5, idempotency_key="idem-spin-001"
        )
        self.assertFalse(ok_diff_bet)
        self.assertIsNone(res_diff_bet)
        self.assertFalse(ok_diff_user)
        self.assertIsNone(res_diff_user)
        self.assertEqual(wcp.get_pool_status(data_folder=self.data_dir)["balance_coin"], 995)

    def test_lock_acquisition_order_is_bank_then_pool_then_work(self) -> None:
        self._seed_pool(1_000, key="seed-lock-order")
        acquired: list[str] = []
        released: list[str] = []
        orig_acquire = file_lock._SharedProcessFileLock.acquire
        orig_release = file_lock._SharedProcessFileLock.release

        def _rec_acquire(lock_self):
            name = Path(lock_self._lock_path).name
            if name in {".bank.lock", "work_coin_pool.json.lock", ".work.lock"}:
                acquired.append(name)
            return orig_acquire(lock_self)

        def _rec_release(lock_self):
            name = Path(lock_self._lock_path).name
            if name in {".bank.lock", "work_coin_pool.json.lock", ".work.lock"}:
                released.append(name)
            return orig_release(lock_self)

        with (
            patch.object(file_lock._SharedProcessFileLock, "acquire", _rec_acquire),
            patch.object(file_lock._SharedProcessFileLock, "release", _rec_release),
            patch.object(work_service, "_draw_slot_round", return_value=("miss", [0, 3, 8])),
        ):
            ok, msg, res = work_service.spin_mini_slot(
                self.alice_token, mode="coin", bet_amount_coin=1, idempotency_key="lock-order-spin"
            )
        self.assertTrue(ok, msg)
        self.assertEqual(res["pool_invariant_delta"], 0)
        self.assertEqual(acquired[:3], [".bank.lock", "work_coin_pool.json.lock", ".work.lock"])
        self.assertEqual(released[-3:], [".work.lock", "work_coin_pool.json.lock", ".bank.lock"])

    def test_freeze_gates_block_spin_mini_slot_before_lock(self) -> None:
        self._seed_pool(1_000, key="seed-freeze")
        before_profiles = self.profiles_path.read_bytes()
        before_pool = self.pool_path.read_bytes()

        def _forbid_lock(*args, **kwargs):
            raise AssertionError("Lock tidak boleh diambil saat Freeze aktif atau IPC putus!")

        cases = (
            ("work_freeze", _FakeFreezeClient(work_allowed=False, bank_gateway_allowed=True)),
            ("global_freeze", _FakeFreezeClient(work_allowed=False, bank_gateway_allowed=False)),
            ("bank_full_freeze", _FakeFreezeClient(work_allowed=True, bank_gateway_allowed=False)),
            ("ipc_error", _FakeFreezeClient(exc=RuntimeError("IPC down"))),
        )
        for label, client in cases:
            with self.subTest(freeze=label):
                bank_service.set_control_plane_client(client)
                with patch.object(file_lock._SharedProcessFileLock, "acquire", _forbid_lock):
                    ok, msg, res = work_service.spin_mini_slot(
                        self.alice_token, mode="coin", bet_amount_coin=1, idempotency_key=f"frz-{label}"
                    )
                self.assertFalse(ok)
                self.assertIsNone(res)
                self.assertTrue(msg)

        self.assertEqual(self.profiles_path.read_bytes(), before_profiles)
        self.assertEqual(self.pool_path.read_bytes(), before_pool)

    def test_get_slot_pool_status_read_only_and_follows_settings(self) -> None:
        self.assertFalse(self.pool_path.exists())
        self.assertFalse(self.lock_path.exists())

        status_empty = work_service.get_slot_pool_status()
        self.assertFalse(status_empty["pool_exists"])
        self.assertEqual(status_empty["balance_coin"], 0)
        self.assertEqual(status_empty["max_mult"], 27)
        self.assertEqual(status_empty["max_allowed_bet"], 0)
        self.assertEqual(status_empty["pool_invariant_delta"], 0)
        self.assertFalse(self.pool_path.exists())
        self.assertFalse(self.lock_path.exists())

        self._seed_pool(100, key="seed-status")
        status_funded = work_service.get_slot_pool_status()
        self.assertTrue(status_funded["pool_exists"])
        self.assertEqual(status_funded["balance_coin"], 100)
        self.assertEqual(status_funded["max_mult"], 27)
        self.assertEqual(status_funded["max_allowed_bet"], 3)
        self.assertEqual(status_funded["pool_invariant_delta"], 0)

        # Ubah multiplier mega -> 20 (fair RTP = 86.80%, tetap valid 85%-90%)
        ok, msg, _ = work_service.update_work_settings(self.admin_token, {"slot_bet_mega_mult": 20})
        self.assertTrue(ok, msg)
        status_updated = work_service.get_slot_pool_status()
        self.assertEqual(status_updated["max_mult"], 20)
        self.assertEqual(status_updated["max_allowed_bet"], 5)
        self.assertEqual(status_updated["pool_invariant_delta"], 0)

    def test_spin_without_idempotency_key_stays_compact_and_legacy_compatible(self) -> None:
        self._seed_pool(500, key="seed-compact")
        # Legacy formatted pretty JSON with heavy fields in recent_spins must still load & play.
        legacy_state = json.loads(self.pool_path.read_text(encoding="utf-8"))
        legacy_state["recent_spins"].append({
            "idempotency_key": "legacy-spin-1",
            "wager_coin": 1,
            "payout_coin": 0,
            "balance_after_coin": 500,
            "recorded_at_wib": "2026-12-28T10:00:00.000000+07:00",
            "meta": {
                "worker": "alice",
                "response_message": "legacy",
                "response_result": {"rounds": [{"index": 1, "digits": [1, 2, 3]}]},
            },
        })
        self.pool_path.write_text(json.dumps(legacy_state, indent=2), encoding="utf-8")

        ok, msg, res = work_service.spin_mini_slot(
            self.alice_token, mode="coin", bet_amount_coin=1
        )
        self.assertTrue(ok, msg)
        self.assertIsNotNone(res)

        raw_text = self.pool_path.read_text(encoding="utf-8")
        self.assertNotIn("\n  ", raw_text)
        raw = json.loads(raw_text)
        self.assertEqual(raw["slot_processed_idempotency_keys"], {})
        latest = raw["recent_spins"][-1]
        self.assertIsNone(latest["idempotency_key"])
        self.assertNotIn("response_result", latest["meta"])
        self.assertNotIn("response_message", latest["meta"])
        self.assertNotIn("rounds", latest["meta"])
        self.assertEqual(latest["meta"]["worker"], "alice")

    def test_readonly_pool_cache_hits_and_invalidates_on_change(self) -> None:
        self._seed_pool(100, key="seed-cache")
        with patch.object(wcp, "_load_state_unlocked", wraps=wcp._load_state_unlocked) as loader:
            s1 = wcp.get_pool_status()
            m1 = wcp.get_manual_coin_issuance(today=self.t0.date(), data_folder=self.data_dir)
            a1 = wcp.get_recent_pool_audit_log(limit=10)
            self.assertEqual(loader.call_count, 1)
            self.assertEqual(s1["balance_coin"], 100)
            self.assertEqual(m1[1], 100)
            self.assertGreaterEqual(len(a1), 1)

            # Mutasi file harus langsung meng-invalidasi cache.
            self._seed_pool(50, key="seed-cache-2")
            count_before_reread = loader.call_count
            s2 = wcp.get_pool_status()
            self.assertEqual(s2["balance_coin"], 150)
            self.assertEqual(loader.call_count, count_before_reread + 1)
            # Pembacaan berulang setelahnya kembali mengenai cache.
            s3 = wcp.get_pool_status()
            self.assertEqual(s3["balance_coin"], 150)
            self.assertEqual(loader.call_count, count_before_reread + 1)

    def test_load_state_retries_transient_permission_error(self) -> None:
        self._seed_pool(100, key="seed-retry")
        real_open = open
        attempts = {"n": 0}

        def flaky_open(path, mode="r", *args, **kwargs):
            if str(path).endswith("work_coin_pool.json") and "r" in mode and attempts["n"] < 2:
                attempts["n"] += 1
                raise PermissionError("transient lock")
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=flaky_open), patch.object(wcp.time, "sleep"):
            loaded = wcp._load_state_unlocked(str(self.pool_path))
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(loaded["balance_coin"], 100)


if __name__ == "__main__":
    unittest.main()
