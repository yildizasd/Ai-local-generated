"""Unit & integration tests untuk Mode Testing / Debug Khusus Admin `/work/office` (Opsi B).

Seluruh pengujian berjalan terisolasi pada direktori sementara (`TemporaryDirectory`)
tanpa menyentuh `D:\\CelesteImperia\\data\\`.
"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import bank_service
import main as main_mod
import work_office_payroll as wop
import work_office_portal as wop_ui
import work_office_promotion as wopromo
import work_office_service as wos
import work_service

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


_FORBIDDEN_SECRET_KEYS = (
    "correct_answer",
    "wave_schedule",
    "server_target",
    "server_anomalies",
    "server_expected_number",
    "server_expected_cell_index",
    "fast_click_count",
    "click_intervals_ms",
)


class _FakeDebugControlPlaneClient:
    def __init__(self, *, work_allowed: bool = True, global_allowed: bool = True) -> None:
        self.work_allowed = work_allowed
        self.global_allowed = global_allowed

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if not self.global_allowed:
            return False
        if scope == "/work":
            return self.work_allowed
        return True

    def bank_requests_allowed(self, *, surface: str = "web") -> bool:
        return self.global_allowed


class WorkOfficeDebugToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data_dir = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-office-debug-")))
        self.office_path = self.data_dir / "work_office.json"
        self.bank_ledger_path = self.data_dir / "bank_ledger.json"

        stack.enter_context(patch_app_paths(self.data_dir))
        stack.enter_context(patch_bank_paths(bank_service, self.data_dir))
        stack.enter_context(patch.multiple(
            work_service,
            DATA_FOLDER=str(self.data_dir),
            WORK_SETTINGS_PATH=str(self.data_dir / "work_settings.json"),
            _sync_to_dev_vault=lambda *_args: None,
            WORK_USERS_PATH=str(self.data_dir / "work_users.json"),
            WORK_SESSIONS_PATH=str(self.data_dir / "work_sessions.json"),
            WORK_PROFILES_PATH=str(self.data_dir / "work_profiles.json"),
            WORK_SECRET_PATH=str(self.data_dir / ".work_browser_secret"),
        ))
        stack.enter_context(patch.multiple(
            wos,
            DATA_FOLDER=str(self.data_dir),
            WORK_OFFICE_PATH=str(self.office_path),
        ))

        # Portal imports can create browser-state secrets.
        global bank_portal
        import bank_portal

        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        ok, msg, _ = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank"
        )
        self.assertTrue(ok, msg)
        for uname in ("andi", "budi"):
            ok, msg, _ = bank_service.register_bank_customer(
                uname, "UserPass123!", "UserPass123!", display_name=uname.title()
            )
            self.assertTrue(ok, msg)

        self.cards = {
            "andi": {"bank_username": "andi", "account_number": "1000000001", "card_last4": "1111", "card_fingerprint": "fp-andi-1111"},
            "budi": {"bank_username": "budi", "account_number": "1000000002", "card_last4": "2222", "card_fingerprint": "fp-budi-2222"},
        }
        stack.enter_context(patch.object(
            work_service,
            "gateway_check_card_binding",
            side_effect=lambda uname, fp: (
                (True, "", self.cards[uname])
                if uname in self.cards and self.cards[uname]["card_fingerprint"] == fp
                else (False, "Kartu tidak cocok.", None)
            ),
        ))
        with patch.object(work_service, "gateway_verify_debit_card", return_value=(True, "", self.cards["andi"])):
            ok, msg, self.andi_token = work_service.login_worker_with_card("9999000000001111", "12/35", "111")
            self.assertTrue(ok, msg)
        with patch.object(work_service, "gateway_verify_debit_card", return_value=(True, "", self.cards["budi"])):
            ok, msg, self.budi_token = work_service.login_worker_with_card("9999000000002222", "12/35", "222")
            self.assertTrue(ok, msg)

        ok, msg, self.admin_token = work_service.setup_first_work_admin(
            "hrd_admin", "WorkAdmin123!", "WorkAdmin123!", display_name="HRD Admin"
        )
        self.assertTrue(ok, msg)

        self.app = FastAPI()
        self.app.add_middleware(main_mod._GlobalFreezeMiddleware)
        wop_ui.install_work_office_routes(self.app)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def _headers(self, token: str, *, with_csrf: bool = False, origin: str | None = None) -> dict:
        h = {wop_ui.OFFICE_SESSION_HEADER: token}
        if with_csrf:
            h[wop_ui.OFFICE_CSRF_HEADER] = wop_ui.compute_office_csrf_token(token)
        if origin is not None:
            h["Origin"] = origin
        return h

    def _read_raw(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _assert_no_secrets_in_text(self, text: str) -> None:
        for key in _FORBIDDEN_SECRET_KEYS:
            self.assertNotIn(f'"{key}"', text, f"Field rahasia '{key}' bocor di respons!")

    def test_default_off_legacy_compat_and_hidden_in_ui(self) -> None:
        # Legacy store tanpa field debug_mode_enabled harus fallback False
        legacy = {
            "version": 1,
            "config": {
                k: v for k, v in wos.DEFAULT_OFFICE_CONFIG.items()
                if k not in ("hrd_slot_locked", "promotion_cooldown_days", "promotion_rules", "debug_mode_enabled")
            },
            "employees": {},
            "shifts": {},
            "audit_log": [],
        }
        self.office_path.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertFalse(wos.is_debug_mode_enabled())

        # Saat OFF, endpoint employee-state & force-exam ditolak HTTP 403
        r_state = self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "preset": "promo_junior"},
        )
        self.assertEqual(r_state.status_code, 403)

        r_force = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "forced_mode": "advanced_quiz"},
        )
        self.assertEqual(r_force.status_code, 403)

        r_reset = self.client.post(
            "/work/office/api/admin/debug/shift/reset",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "mode": "today"},
        )
        self.assertEqual(r_reset.status_code, 403)

        # Panel debug tidak muncul di HTML Admin saat OFF, tombol toggle tetap tampil
        admin_html = self.client.get("/work/office/", headers=self._headers(self.admin_token))
        self.assertEqual(admin_html.status_code, 200)
        self.assertIn("btn-toggle-debug-mode", admin_html.text)
        self.assertNotIn("Panel Testing (DEBUG MODE AKTIF)", admin_html.text)
        self.assertNotIn("/work/office/api/admin/debug/employee-state", admin_html.text)
        self.assertNotIn("/work/office/api/admin/debug/promotion/force-exam", admin_html.text)
        self.assertNotIn("/work/office/api/admin/debug/shift/reset", admin_html.text)

        # HTML worker tidak memuat kontrol debug sama sekali
        worker_html = self.client.get("/work/office/", headers=self._headers(self.andi_token))
        self.assertEqual(worker_html.status_code, 200)
        self.assertNotIn("btn-toggle-debug-mode", worker_html.text)
        self.assertNotIn("Panel Testing (DEBUG MODE AKTIF)", worker_html.text)
        self.assertNotIn("/work/office/api/admin/debug/shift/reset", worker_html.text)

    def test_auth_csrf_origin_and_hrd_tier_denied(self) -> None:
        # Aktifkan debug mode oleh work_admin
        bad_csrf = self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=False),
            json={"enabled": True},
        )
        self.assertEqual(bad_csrf.status_code, 403)

        bad_origin = self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True, origin="https://evil.example"),
            json={"enabled": True},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Toggle ON berhasil untuk work_admin
        t_on = self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"enabled": True},
        )
        self.assertEqual(t_on.status_code, 200, t_on.text)
        self.assertTrue(t_on.json()["result"]["debug_mode_enabled"])

        # Panel testing tampil di HTML Admin saat ON
        admin_html_on = self.client.get("/work/office/", headers=self._headers(self.admin_token))
        self.assertEqual(admin_html_on.status_code, 200)
        self.assertIn("Panel Testing (DEBUG MODE AKTIF)", admin_html_on.text)
        self.assertIn("/work/office/api/admin/debug/employee-state", admin_html_on.text)
        self.assertIn("/work/office/api/admin/debug/promotion/force-exam", admin_html_on.text)
        self.assertIn("/work/office/api/admin/debug/shift/reset", admin_html_on.text)

        # CSRF & Origin wajib pada endpoint reset shift
        bad_reset_csrf = self.client.post(
            "/work/office/api/admin/debug/shift/reset",
            headers=self._headers(self.admin_token, with_csrf=False),
            json={"worker_id": "andi", "mode": "today"},
        )
        self.assertEqual(bad_reset_csrf.status_code, 403)
        bad_reset_origin = self.client.post(
            "/work/office/api/admin/debug/shift/reset",
            headers=self._headers(self.admin_token, with_csrf=True, origin="https://evil.example"),
            json={"worker_id": "andi", "mode": "today"},
        )
        self.assertEqual(bad_reset_origin.status_code, 403)

        # Angkat andi ke tier simulasi hrd
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"worker_id": "andi", "preset": "senior_3_hrd"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/hrd-slot/lock",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"locked": False},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/hrd/appoint",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"worker_id": "andi"},
            ).status_code,
            200,
        )

        # Baik worker biasa (budi) maupun karyawan tier simulasi hrd (andi) wajib HTTP 403 di SEMUA endpoint debug
        for tok_label, tok in (("worker", self.budi_token), ("hrd_tier", self.andi_token)):
            for path, payload in (
                ("/work/office/api/admin/debug/toggle", {"enabled": False}),
                ("/work/office/api/admin/debug/employee-state", {"worker_id": "budi", "preset": "promo_junior"}),
                ("/work/office/api/admin/debug/promotion/force-exam", {"worker_id": "budi", "forced_mode": "advanced_quiz"}),
                ("/work/office/api/admin/debug/shift/reset", {"worker_id": "budi", "mode": "today"}),
            ):
                r = self.client.post(path, headers=self._headers(tok, with_csrf=True), json=payload)
                self.assertEqual(r.status_code, 403, f"{tok_label} harus ditolak pada {path}")

        # Toggle OFF mengembalikan visibilitas tersembunyi
        t_off = self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"enabled": False},
        )
        self.assertEqual(t_off.status_code, 200)
        self.assertFalse(wos.is_debug_mode_enabled())
        admin_html_off = self.client.get("/work/office/", headers=self._headers(self.admin_token))
        self.assertNotIn("Panel Testing (DEBUG MODE AKTIF)", admin_html_off.text)

    def test_presets_custom_state_do_not_touch_bank_ledger(self) -> None:
        ledger_bytes_before = self.bank_ledger_path.read_bytes()
        self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"enabled": True},
        )

        # Preset promo_junior
        rj = self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "preset": "promo_junior"},
        )
        self.assertEqual(rj.status_code, 200, rj.text)
        emp_j = rj.json()["result"]["employee"]
        self.assertEqual(emp_j["status"], wos.STATUS_PERMANENT)
        self.assertEqual(emp_j["tier_id"], "junior_1")
        self.assertEqual(emp_j["total_shifts_completed"], 10)
        self.assertEqual(emp_j["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)

        # Verifikasi shift simulasi murni DEBUG_SKIPPED & tanggal WIB unik
        raw = self._read_raw()
        andi_shifts = [sh for sh in raw["shifts"].values() if sh["worker_id"] == "andi"]
        self.assertEqual(len(andi_shifts), 10)
        dates = [sh["shift_date_wib"] for sh in andi_shifts]
        self.assertEqual(len(dates), len(set(dates)))
        for sh in andi_shifts:
            self.assertEqual(sh["payroll_estimate"]["payout_status"], "DEBUG_SKIPPED")
            self.assertEqual(sh["accuracy_score"], 85.0)

        # Preset promo_senior
        rs = self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "budi", "preset": "promo_senior"},
        )
        self.assertEqual(rs.status_code, 200, rs.text)
        emp_s = rs.json()["result"]["employee"]
        self.assertEqual(emp_s["tier_id"], "senior_1")
        self.assertEqual(emp_s["total_shifts_completed"], 50)
        self.assertEqual(emp_s["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)

        # Custom state: PROBATION lalu senior_3_hrd
        rc = self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={
                "worker_id": "andi",
                "status": "PROBATION",
                "tier": "junior_2",
                "completed_shifts": 2,
                "accuracy_pct": 92.5,
                "clear_cooldown": True,
                "reset_promotion": True,
            },
        )
        self.assertEqual(rc.status_code, 200, rc.text)
        self.assertEqual(rc.json()["result"]["employee"]["status"], wos.STATUS_PROBATION)
        self.assertEqual(rc.json()["result"]["employee"]["tier_id"], "junior_2")

        rh = self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "preset": "senior_3_hrd"},
        )
        self.assertEqual(rh.status_code, 200, rh.text)
        self.assertEqual(rh.json()["result"]["employee"]["tier_id"], "senior_3")
        self.assertEqual(rh.json()["result"]["employee"]["status"], wos.STATUS_PERMANENT)

        # Pastikan bank_ledger.json benar-benar TIDAK tersentuh byte-for-byte
        self.assertEqual(self.bank_ledger_path.read_bytes(), ledger_bytes_before)

    def test_force_exam_all_modes_no_secret_leak_and_audit_log(self) -> None:
        self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"enabled": True},
        )

        cases = (
            ("advanced_quiz", None),
            ("vault_defense", None),
            ("rapid_validation", "moving_target"),
            ("rapid_validation", "number_sequence"),
        )
        for forced_mode, forced_variant in cases:
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"worker_id": "andi", "preset": "promo_junior"},
            )
            payload = {"worker_id": "andi", "forced_mode": forced_mode}
            if forced_variant is not None:
                payload["forced_rapid_variant"] = forced_variant
            r = self.client.post(
                "/work/office/api/admin/debug/promotion/force-exam",
                headers=self._headers(self.admin_token, with_csrf=True),
                json=payload,
            )
            self.assertEqual(r.status_code, 200, f"{forced_mode}/{forced_variant}: {r.text}")
            self._assert_no_secrets_in_text(r.text)
            cur = r.json()["result"]["promotion_exam"]["current_exam"]
            self.assertEqual(cur["mode"], forced_mode)
            if forced_variant is not None:
                self.assertEqual(cur["subvariant"], forced_variant)

            # Worker HTML juga wajib bersih dari field rahasia
            w_html = self.client.get("/work/office/", headers=self._headers(self.andi_token))
            self.assertEqual(w_html.status_code, 200)
            self._assert_no_secrets_in_text(w_html.text)

        # Audit log wajib memuat seluruh tag DEBUG_*
        events = [e["event"] for e in self._read_raw()["audit_log"]]
        self.assertIn("DEBUG_MODE_TOGGLED", events)
        self.assertIn("DEBUG_EMPLOYEE_STATE_UPDATED", events)
        self.assertIn("DEBUG_PROMOTION_EXAM_FORCED", events)

        # AUTH_OUTPUT_COUNT tidak berubah
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)

    def test_freeze_blocks_all_debug_endpoints(self) -> None:
        self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"enabled": True},
        )
        for label, client in (
            ("work_freeze", _FakeDebugControlPlaneClient(work_allowed=False, global_allowed=True)),
            ("global_freeze", _FakeDebugControlPlaneClient(work_allowed=True, global_allowed=False)),
        ):
            self.app.state.control_plane_client = client
            bank_service.set_control_plane_client(client)
            for path, payload in (
                ("/work/office/api/admin/debug/toggle", {"enabled": False}),
                ("/work/office/api/admin/debug/employee-state", {"worker_id": "andi", "preset": "promo_junior"}),
                ("/work/office/api/admin/debug/promotion/force-exam", {"worker_id": "andi", "forced_mode": "advanced_quiz"}),
                ("/work/office/api/admin/debug/shift/reset", {"worker_id": "andi", "mode": "today"}),
            ):
                r = self.client.post(
                    path,
                    headers={**self._headers(self.admin_token, with_csrf=True), "Accept": "application/json"},
                    json=payload,
                )
                self.assertEqual(r.status_code, 503, f"{label} gagal blokir {path}")
                self.assertEqual(r.json(), {"error": "service_frozen"})
                self.assertEqual(r.headers.get("cache-control"), "no-store")

    def test_debug_reset_daily_shift_paid_nondestructive_and_debug_only(self) -> None:
        # Aktifkan debug mode & siapkan andi sebagai karyawan PERMANENT
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/toggle",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"enabled": True},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"worker_id": "andi", "status": "PERMANENT", "tier": "junior_1"},
            ).status_code,
            200,
        )

        # Top-up kas perusahaan, jalankan 1 shift nyata hari ini, dan bayar -> PAID
        wop.topup_company_cash_to_cap(actor="hrd_admin")
        shift = wos.start_daily_shift("andi")
        shift_id = shift["shift_id"]
        raw_before = self._read_raw()
        answers = {t["id"]: t["correct_answer"] for t in raw_before["shifts"][shift_id]["tasks"]}
        wos.submit_daily_shift("andi", shift_id, answers)
        pay_res = wop.pay_completed_shift(shift_id, actor="hrd_admin", bank_username="andi")
        self.assertEqual(pay_res["payout_status"], wos.PAYOUT_STATUS_PAID)

        # Sebelum reset, start_daily_shift wajib ditolak
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.start_daily_shift("andi")

        # Snapshot ledger sebelum reset shift
        ledger_bytes_before = self.bank_ledger_path.read_bytes()

        # Reset mode="today": release shift PAID tanpa menyentuh ledger/saldo
        r_today = self.client.post(
            "/work/office/api/admin/debug/shift/reset",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "mode": "today"},
        )
        self.assertEqual(r_today.status_code, 200, r_today.text)
        body_today = r_today.json()
        self.assertEqual(body_today["result"]["released_shift_ids"], [shift_id])
        self.assertEqual(body_today["result"]["removed_shift_ids"], [])

        # Ledger byte-for-byte identik (nol mutasi treasury/company_cash/issuance_account/saldo)
        self.assertEqual(self.bank_ledger_path.read_bytes(), ledger_bytes_before)

        # Shift PAID asli tetap utuh & ditandai debug_reset_released = True
        raw_after_today = self._read_raw()
        paid_shift = raw_after_today["shifts"][shift_id]
        self.assertEqual(paid_shift["payroll_estimate"]["payout_status"], wos.PAYOUT_STATUS_PAID)
        self.assertIs(paid_shift.get("debug_reset_released"), True)

        # Summary admin langsung menunjukkan hari ini kosong
        summary = body_today["state"]["worker_summaries"]["andi"]
        self.assertFalse(summary["has_shift_today_wib"])
        self.assertEqual(summary["today_shift_status"], "NONE")

        # Audit log memuat DEBUG_RESET_DAILY_SHIFT
        events = [e["event"] for e in raw_after_today["audit_log"]]
        self.assertIn("DEBUG_RESET_DAILY_SHIFT", events)

        # Worker langsung bisa memulai shift harian baru (IN_PROGRESS)
        new_shift = wos.start_daily_shift("andi")
        new_shift_id = new_shift["shift_id"]
        self.assertNotEqual(new_shift_id, shift_id)
        self.assertEqual(new_shift["status"], wos.SHIFT_STATUS_IN_PROGRESS)

        # Tambahkan shift simulasi DEBUG_SKIPPED lalu uji mode="debug_only"
        wos.debug_set_employee_state("andi", "hrd_admin", completed_shifts=5, accuracy_pct=85)
        raw_with_dummy = self._read_raw()
        dummy_ids = [
            sid for sid, sh in raw_with_dummy["shifts"].items()
            if sh.get("worker_id") == "andi"
            and (sh.get("payroll_estimate") or {}).get("payout_status") == wos.PAYOUT_STATUS_DEBUG_SKIPPED
        ]
        self.assertGreater(len(dummy_ids), 0)

        ledger_bytes_before_clean = self.bank_ledger_path.read_bytes()
        r_clean = self.client.post(
            "/work/office/api/admin/debug/shift/reset",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "mode": "debug_only"},
        )
        self.assertEqual(r_clean.status_code, 200, r_clean.text)
        removed_ids = set(r_clean.json()["result"]["removed_shift_ids"])
        self.assertTrue(set(dummy_ids).issubset(removed_ids))
        self.assertIn(new_shift_id, removed_ids)

        # Riwayat PAID tetap ada, dummy & IN_PROGRESS terhapus, ledger tidak berubah
        raw_after_clean = self._read_raw()
        self.assertIn(shift_id, raw_after_clean["shifts"])
        self.assertEqual(
            raw_after_clean["shifts"][shift_id]["payroll_estimate"]["payout_status"],
            wos.PAYOUT_STATUS_PAID,
        )
        self.assertNotIn(new_shift_id, raw_after_clean["shifts"])
        for did in dummy_ids:
            self.assertNotIn(did, raw_after_clean["shifts"])
        self.assertEqual(self.bank_ledger_path.read_bytes(), ledger_bytes_before_clean)


if __name__ == "__main__":
    unittest.main()
