"""Unit test Tahap 1 untuk backend `/work/office` (`work_office_service.py`).

Seluruh pengujian berjalan terisolasi pada direktori sementara tanpa menyentuh
`D:\\CelesteImperia\\data\\`, `bank_ledger.json`, `bank_users.json`, maupun
`work_profiles.json`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import work_office_service as wos


def _assert_no_secret_key(case: unittest.TestCase, obj, forbidden=("correct_answer",)) -> None:
    """Pastikan tidak ada kunci jawaban yang bocor di kedalaman payload mana pun."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            case.assertNotIn(k, forbidden, f"Kunci sensitif '{k}' bocor di payload!")
            _assert_no_secret_key(case, v, forbidden)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_no_secret_key(case, item, forbidden)


class WorkOfficeStage1Tests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="celeste-work-office-")
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.office_path = self.data_dir / "work_office.json"

        patcher = patch.multiple(
            wos,
            DATA_FOLDER=str(self.data_dir),
            WORK_OFFICE_PATH=str(self.office_path),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _read_raw_store(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _entrance_answers(self, worker_id: str, *, num_correct: int) -> dict:
        raw = self._read_raw_store()
        questions = raw["employees"][worker_id]["entrance_test"]["questions"]
        answers = {}
        for idx, q in enumerate(questions):
            correct = q["correct_answer"]
            if idx < num_correct:
                answers[q["id"]] = correct
            else:
                wrong = next(k for k in wos.VALID_OPTION_KEYS if k != correct)
                answers[q["id"]] = wrong
        return answers

    def _shift_answers(self, shift_id: str, *, num_correct: int) -> dict:
        raw = self._read_raw_store()
        tasks = raw["shifts"][shift_id]["tasks"]
        answers = {}
        for idx, t in enumerate(tasks):
            correct = t["correct_answer"]
            if idx < num_correct:
                answers[t["id"]] = correct
            else:
                wrong = next(k for k in wos.VALID_OPTION_KEYS if k != correct)
                answers[t["id"]] = wrong
        return answers

    def _approve_worker(self, worker_id: str, *, now: datetime, tier_id=None, daily_salary_rp=None) -> dict:
        wos.apply_for_office(worker_id, "junior_1", now=now, rng=random.Random(10))
        ans = self._entrance_answers(worker_id, num_correct=3)
        res = wos.submit_entrance_test(worker_id, ans, now=now)
        self.assertEqual(res["status"], wos.STATUS_PENDING_HRD)
        return wos.approve_application(
            worker_id,
            actor="admin_hrd",
            tier_id=tier_id,
            daily_salary_rp=daily_salary_rp,
            now=now,
        )

    def test_default_config_and_auto_init(self) -> None:
        self.assertFalse(self.office_path.exists())
        summary = wos.ensure_work_office_store()
        self.assertTrue(self.office_path.exists())
        self.assertEqual(summary["version"], 1)

        cfg = wos.get_office_config()
        self.assertEqual(cfg["max_regular_quota"], 5)
        self.assertEqual(cfg["max_hrd_quota"], 1)
        self.assertEqual(cfg["pay_period_mode"], "daily")
        self.assertEqual(cfg["payroll_tax_pct"], 10)
        self.assertEqual(cfg["probation_shifts_required"], 3)
        self.assertEqual(cfg["open_application_tiers"], ["junior_1"])
        self.assertEqual(cfg["max_accuracy_bonus_pct"], 20)

        expected_tiers = {
            "junior_1": (35_000, 165_000, 35_000, "regular"),
            "junior_2": (200_000, 330_000, 200_000, "regular"),
            "junior_3": (365_000, 465_000, 365_000, "regular"),
            "senior_1": (565_000, 730_000, 565_000, "regular"),
            "senior_2": (765_000, 835_000, 765_000, "regular"),
            "senior_3": (865_000, 965_000, 865_000, "regular"),
            "hrd": (1_165_000, 1_335_000, 1_165_000, "hrd"),
        }
        self.assertEqual(set(cfg["tiers"].keys()), set(expected_tiers.keys()))
        for tid, (mn, mx, df, grp) in expected_tiers.items():
            t = cfg["tiers"][tid]
            self.assertEqual((t["min_salary_rp"], t["max_salary_rp"], t["daily_salary_rp"], t["role_group"]), (mn, mx, df, grp))

        # Pastikan tidak ada file temporary tertinggal
        tmp_files = list(self.data_dir.glob("*.tmp"))
        self.assertEqual(tmp_files, [])

    def test_full_lifecycle_fail_cooldown_pass_approve_and_promote(self) -> None:
        day1 = datetime(2026, 12, 27, 10, 0, tzinfo=wos.WIB_TZ)
        day2 = datetime(2026, 12, 28, 8, 0, tzinfo=wos.WIB_TZ)
        day3 = datetime(2026, 12, 29, 8, 0, tzinfo=wos.WIB_TZ)
        day4 = datetime(2026, 12, 30, 8, 0, tzinfo=wos.WIB_TZ)

        # Tier selain open_application_tiers wajib ditolak
        with self.assertRaises(wos.WorkOfficeValidationError):
            wos.apply_for_office("andi", "senior_1", now=day1)

        # Lamar junior_1 & periksa kunci jawaban tidak bocor
        app = wos.apply_for_office("andi", "junior_1", now=day1, rng=random.Random(1))
        self.assertEqual(app["status"], wos.STATUS_APPLIED)
        self.assertEqual(len(app["entrance_test"]["questions"]), 3)
        _assert_no_secret_key(self, app)
        _assert_no_secret_key(self, wos.get_employee_profile("andi"))

        # Gagal tes masuk (1/3 benar) -> TEST_FAILED + cooldown sampai besok WIB
        fail_res = wos.submit_entrance_test("andi", self._entrance_answers("andi", num_correct=1), now=day1)
        self.assertFalse(fail_res["passed"])
        self.assertEqual(fail_res["correct_count"], 1)
        self.assertEqual(fail_res["status"], wos.STATUS_TEST_FAILED)
        self.assertEqual(fail_res["cooldown_until_wib"], "2026-12-28")
        _assert_no_secret_key(self, fail_res)

        # Percobaan ulang di hari WIB yang sama (23:59 WIB) wajib ditolak
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.apply_for_office("andi", "junior_1", now=datetime(2026, 12, 27, 23, 59, tzinfo=wos.WIB_TZ))

        # Besok (00:00 WIB) boleh melamar ulang
        day2_start = datetime(2026, 12, 28, 0, 0, tzinfo=wos.WIB_TZ)
        reapply = wos.apply_for_office("andi", "junior_1", now=day2_start, rng=random.Random(2))
        self.assertEqual(reapply["status"], wos.STATUS_APPLIED)
        _assert_no_secret_key(self, reapply)

        # Lulus tes masuk (2/3 benar) -> PENDING_HRD
        pass_res = wos.submit_entrance_test("andi", self._entrance_answers("andi", num_correct=2), now=day2)
        self.assertTrue(pass_res["passed"])
        self.assertEqual(pass_res["correct_count"], 2)
        self.assertEqual(pass_res["status"], wos.STATUS_PENDING_HRD)
        _assert_no_secret_key(self, pass_res)

        # HRD approve -> PROBATION dengan probation_shifts_done = 0
        approved = wos.approve_application("andi", actor="hrd_boss", daily_salary_rp=50_000, now=day2)
        self.assertEqual(approved["status"], wos.STATUS_PROBATION)
        self.assertEqual(approved["probation_shifts_done"], 0)
        self.assertEqual(approved["daily_salary_rp"], 50_000)

        # 3 shift di 3 hari WIB berbeda -> otomatis naik PERMANENT
        for idx, shift_dt in enumerate((day2, day3, day4), start=1):
            sh = wos.start_daily_shift("andi", now=shift_dt, rng=random.Random(100 + idx))
            _assert_no_secret_key(self, sh)
            sub = wos.submit_daily_shift(
                "andi",
                sh["shift_id"],
                self._shift_answers(sh["shift_id"], num_correct=3),
                now=shift_dt + timedelta(minutes=15),
            )
            _assert_no_secret_key(self, sub)
            self.assertEqual(sub["employee"]["probation_shifts_done"], idx)
            if idx < 3:
                self.assertEqual(sub["employee"]["status"], wos.STATUS_PROBATION)
                self.assertFalse(sub["promoted_to_permanent"])
            else:
                self.assertEqual(sub["employee"]["status"], wos.STATUS_PERMANENT)
                self.assertTrue(sub["promoted_to_permanent"])
                self.assertIsNotNone(sub["employee"]["promoted_to_permanent_at_wib"])

        # Periksa audit log mencatat seluruh kejadian penting dengan offset +07:00
        events = [e["event"] for e in wos.get_audit_log(limit=50)]
        for expected in (
            "APPLICATION_SUBMITTED",
            "ENTRANCE_TEST_FAILED",
            "ENTRANCE_TEST_PASSED",
            "APPLICATION_APPROVED",
            "SHIFT_STARTED",
            "SHIFT_COMPLETED",
            "PROBATION_PROMOTED",
        ):
            self.assertIn(expected, events)
        for entry in wos.get_audit_log(limit=50):
            self.assertTrue(entry["timestamp_wib"].endswith("+07:00"))

    def test_quota_regular_and_hrd_separate_and_remove_hook(self) -> None:
        now = datetime(2026, 12, 27, 9, 0, tzinfo=wos.WIB_TZ)
        for i in range(1, 6):
            self._approve_worker(f"reg_{i}", now=now)

        quota = wos.get_quota_status()
        self.assertEqual(quota["regular"], {"used": 5, "max": 5, "remaining": 0})
        self.assertEqual(quota["hrd"], {"used": 0, "max": 1, "remaining": 1})

        # Pelamar umum ke-6 wajib ditolak
        with self.assertRaises(wos.WorkOfficeQuotaError):
            wos.apply_for_office("reg_6", "junior_1", now=now)

        # Buka sementara tier hrd untuk menguji slot HRD terpisah (maks 1)
        wos.update_office_config("admin", {"open_application_tiers": ["junior_1", "hrd"]}, now=now)
        hrd_app = wos.apply_for_office("hrd_1", "hrd", now=now, rng=random.Random(5))
        self.assertEqual(hrd_app["status"], wos.STATUS_APPLIED)
        wos.submit_entrance_test("hrd_1", self._entrance_answers("hrd_1", num_correct=3), now=now)
        wos.approve_application("hrd_1", actor="owner", now=now)

        quota_full = wos.get_quota_status()
        self.assertEqual(quota_full["hrd"], {"used": 1, "max": 1, "remaining": 0})

        # HRD ke-2 wajib ditolak
        with self.assertRaises(wos.WorkOfficeQuotaError):
            wos.apply_for_office("hrd_2", "hrd", now=now)

        # Hook remove_employee_data membebaskan slot reguler & menghapus shift terkait
        sh = wos.start_daily_shift("reg_1", now=now)
        rm = wos.remove_employee_data("reg_1", actor="vault_delete", now=now)
        self.assertTrue(rm["removed"])
        self.assertEqual(rm["removed_shifts"], 1)
        self.assertIsNone(wos.get_employee_profile("reg_1"))

        quota_after = wos.get_quota_status()
        self.assertEqual(quota_after["regular"]["used"], 4)
        self.assertEqual(quota_after["regular"]["remaining"], 1)

        # Slot baru dapat dipakai pelamar ke-6
        app6 = wos.apply_for_office("reg_6", "junior_1", now=now)
        self.assertEqual(app6["status"], wos.STATUS_APPLIED)

        # Shift yang sudah dihapus tidak lagi eksis
        raw = self._read_raw_store()
        self.assertNotIn(sh["shift_id"], raw["shifts"])

    def test_anti_cheat_idempotency_and_wib_day_boundary(self) -> None:
        # 2026-12-27 16:59 UTC == 2026-12-27 23:59 WIB
        late_wib_utc = datetime(2026, 12, 27, 16, 59, tzinfo=timezone.utc)
        # 2026-12-27 17:01 UTC == 2026-12-28 00:01 WIB
        next_day_wib_utc = datetime(2026, 12, 27, 17, 1, tzinfo=timezone.utc)

        self._approve_worker("budi", now=late_wib_utc)

        # Idempoten: panggil start_daily_shift 2x pada hari WIB sama -> shift_id sama
        sh1 = wos.start_daily_shift("budi", now=late_wib_utc, rng=random.Random(7))
        sh2 = wos.start_daily_shift("budi", now=late_wib_utc, rng=random.Random(99))
        self.assertEqual(sh1["shift_id"], sh2["shift_id"])
        self.assertEqual(sh1["shift_date_wib"], "2026-12-27")
        _assert_no_secret_key(self, sh1)
        _assert_no_secret_key(self, sh2)

        ans = self._shift_answers(sh1["shift_id"], num_correct=2)
        sub1 = wos.submit_daily_shift("budi", sh1["shift_id"], ans, now=late_wib_utc)
        self.assertEqual(sub1["employee"]["probation_shifts_done"], 1)

        # Double submit wajib ditolak & tidak menambah progres
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.submit_daily_shift("budi", sh1["shift_id"], ans, now=late_wib_utc)
        self.assertEqual(wos.get_employee_profile("budi")["probation_shifts_done"], 1)

        # Shift ke-2 pada hari WIB yang sama wajib ditolak
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.start_daily_shift("budi", now=late_wib_utc)

        # Lewat tengah malam WIB (meski masih tanggal UTC 2026-12-27) diizinkan!
        sh_next = wos.start_daily_shift("budi", now=next_day_wib_utc, rng=random.Random(8))
        self.assertNotEqual(sh_next["shift_id"], sh1["shift_id"])
        self.assertEqual(sh_next["shift_date_wib"], "2026-12-28")

    def test_payroll_estimate_math_all_accuracy_levels(self) -> None:
        base_now = datetime(2026, 12, 1, 9, 0, tzinfo=wos.WIB_TZ)
        base_salary = 100_000
        self._approve_worker("citra", now=base_now, daily_salary_rp=base_salary)

        for offset_days, correct_count in enumerate((0, 1, 2, 3)):
            dt = base_now + timedelta(days=offset_days)
            sh = wos.start_daily_shift("citra", now=dt, rng=random.Random(20 + offset_days))
            res = wos.submit_daily_shift(
                "citra",
                sh["shift_id"],
                self._shift_answers(sh["shift_id"], num_correct=correct_count),
                now=dt,
            )
            slip = res["payroll_estimate"]
            expected_bonus = (base_salary * 20 * correct_count) // (100 * 3)
            expected_gross = base_salary + expected_bonus
            expected_tax = (expected_gross * 10) // 100
            expected_net = expected_gross - expected_tax

            self.assertEqual(slip["payout_status"], "PENDING_PHASE2")
            self.assertEqual(slip["base_salary_rp"], base_salary)
            self.assertEqual(slip["bonus_rp"], expected_bonus)
            self.assertEqual(slip["gross_rp"], expected_gross)
            self.assertEqual(slip["tax_rp"], expected_tax)
            self.assertEqual(slip["net_rp"], expected_net)
            self.assertEqual(slip["tax_rp"] + slip["net_rp"], slip["gross_rp"])

    def test_update_office_config_validation_fail_closed(self) -> None:
        wos.ensure_work_office_store()
        original = wos.get_office_config()

        invalid_payloads = [
            {"payroll_tax_pct": 51},
            {"payroll_tax_pct": -1},
            {"payroll_tax_pct": True},
            {"payroll_tax_pct": 10.5},
            {"pay_period_mode": "yearly"},
            {"max_regular_quota": -5},
            {"max_regular_quota": float("nan")},
            {"max_hrd_quota": 1.0},
            {"open_application_tiers": []},
            {"open_application_tiers": ["tidak_ada"]},
            {"tiers": {"junior_1": -1000}},
            {"tiers": {"junior_1": 10_000}},  # di bawah min_salary_rp 35_000
            {"tiers": {"junior_1": 200_000}},  # di atas max_salary_rp 165_000
            {"tiers": {"junior_1": {"daily_salary_rp": 50_000, "extra": 1}}},
            {"unknown_field": 123},
        ]
        for bad in invalid_payloads:
            with self.subTest(bad=bad):
                with self.assertRaises(wos.WorkOfficeValidationError):
                    wos.update_office_config("admin", bad)
                self.assertEqual(wos.get_office_config(), original)

        # Update valid diterima
        updated = wos.update_office_config(
            "admin",
            {
                "pay_period_mode": "weekly",
                "payroll_tax_pct": 15,
                "max_regular_quota": 7,
                "tiers": {"junior_1": 75_000},
            },
        )
        self.assertEqual(updated["pay_period_mode"], "weekly")
        self.assertEqual(updated["payroll_tax_pct"], 15)
        self.assertEqual(updated["max_regular_quota"], 7)
        self.assertEqual(updated["tiers"]["junior_1"]["daily_salary_rp"], 75_000)

    def test_reject_application_and_corrupt_store_fail_closed(self) -> None:
        now = datetime(2026, 12, 27, 11, 0, tzinfo=wos.WIB_TZ)
        wos.apply_for_office("dina", "junior_1", now=now, rng=random.Random(3))
        rej = wos.reject_application("dina", actor="hrd_boss", reason="Berkas tidak lengkap", now=now)
        self.assertEqual(rej["status"], wos.STATUS_TERMINATED)
        self.assertEqual(rej["rejection_reason"], "Berkas tidak lengkap")

        # File corrupt tidak boleh ditimpa dan wajib raise WorkOfficeStorageError
        corrupt_text = "{invalid-json"
        self.office_path.write_text(corrupt_text, encoding="utf-8")
        with self.assertRaises(wos.WorkOfficeStorageError):
            wos.get_office_config()
        self.assertEqual(self.office_path.read_text(encoding="utf-8"), corrupt_text)


if __name__ == "__main__":
    unittest.main()
