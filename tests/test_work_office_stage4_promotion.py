"""Unit test Tahap 4A untuk backend promosi, 3 mode ujian acak, & slot HRD `/work/office`.

Seluruh pengujian berjalan terisolasi pada direktori sementara (`TemporaryDirectory`)
tanpa menyentuh `D:\\CelesteImperia\\data\\`, `bank_ledger.json`, maupun `work_profiles.json`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import work_office_promotion as wopromo
import work_office_service as wos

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


def _assert_no_secrets(case: unittest.TestCase, obj) -> None:
    """Pastikan tidak ada kunci jawaban / state rahasia server yang bocor di payload."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            case.assertNotIn(k, _FORBIDDEN_SECRET_KEYS, f"Field rahasia '{k}' bocor di payload!")
            _assert_no_secrets(case, v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_no_secrets(case, item)


class WorkOfficeStage4PromotionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="celeste-office-stage4-")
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

        self.base_now = datetime(2026, 12, 1, 9, 0, tzinfo=wos.WIB_TZ)

    def _read_raw(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _write_raw(self, data: dict) -> None:
        self.office_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _hire_permanent(
        self,
        worker_id: str,
        *,
        tier_id: str = "junior_1",
        total_shifts: int = 0,
        accuracy_score: float = 100.0,
    ) -> dict:
        wos.apply_for_office(worker_id, "junior_1", now=self.base_now, rng=random.Random(1))
        raw = self._read_raw()
        ans = {q["id"]: q["correct_answer"] for q in raw["employees"][worker_id]["entrance_test"]["questions"]}
        wos.submit_entrance_test(worker_id, ans, now=self.base_now)
        wos.approve_application(worker_id, actor="admin", now=self.base_now)

        raw = self._read_raw()
        emp = raw["employees"][worker_id]
        tier_cfg = raw["config"]["tiers"][tier_id]
        emp["status"] = wos.STATUS_PERMANENT
        emp["tier_id"] = tier_id
        emp["role_group"] = tier_cfg["role_group"]
        emp["daily_salary_rp"] = tier_cfg["daily_salary_rp"]
        emp["probation_shifts_done"] = raw["config"]["probation_shifts_required"]
        emp["total_shifts_completed"] = total_shifts
        emp["promoted_to_permanent_at_wib"] = wos._format_wib_iso(self.base_now)
        for i in range(total_shifts):
            dt = self.base_now - timedelta(days=total_shifts - i + 1)
            sid = f"SHF-SEED-{worker_id}-{i + 1:03d}"
            raw["shifts"][sid] = {
                "shift_id": sid,
                "worker_id": worker_id,
                "shift_date_wib": dt.strftime("%Y-%m-%d"),
                "status": wos.SHIFT_STATUS_COMPLETED,
                "started_at_wib": wos._format_wib_iso(dt),
                "completed_at_wib": wos._format_wib_iso(dt + timedelta(minutes=10)),
                "tasks": [],
                "correct_count": 3,
                "accuracy_score": accuracy_score,
                "payroll_estimate": {"payout_status": wos.PAYOUT_STATUS_PAID},
            }
        self._write_raw(raw)
        return wos.get_employee_profile(worker_id)

    def _force_start_mode(
        self,
        worker_id: str,
        mode: str,
        *,
        now: datetime | None = None,
        subvariant: str | None = None,
        seed: int = 123,
    ) -> dict:
        ts = now or self.base_now
        base_rng = random.Random(seed)

        class _ForcedFirstModeRng:
            def __getattr__(self, name: str):
                return getattr(base_rng, name)

            def sample(self, population, k):
                if list(population) == list(wopromo.ALL_EXAM_MODES) and k >= 1:
                    rest = [m for m in population if m != mode]
                    if k == 1:
                        return [mode]
                    return [mode] + base_rng.sample(rest, k - 1)
                return base_rng.sample(population, k)

        rng = _ForcedFirstModeRng()
        if subvariant is not None:
            with patch.object(wopromo, "RAPID_SUBVARIANTS", (subvariant,)):
                res = wopromo.start_promotion_exam(worker_id, now=ts, rng=rng)
        else:
            res = wopromo.start_promotion_exam(worker_id, now=ts, rng=rng)
        _assert_no_secrets(self, res)
        return res

    def _solve_advanced_quiz(self, worker_id: str, *, num_correct: int, now: datetime) -> dict:
        raw = self._read_raw()
        cur = raw["employees"][worker_id]["promotion_exam"]["current_exam"]
        questions = cur["questions"]
        answers = {}
        for idx, q in enumerate(questions):
            correct = q["correct_answer"]
            if idx < num_correct:
                answers[q["id"]] = correct
            else:
                answers[q["id"]] = next(k for k in wos.VALID_OPTION_KEYS if k != correct)
        return wopromo.submit_advanced_quiz(
            worker_id,
            answers,
            nonce=cur["nonce"],
            now=now,
        )

    def _play_vault_defense_to_win(
        self, worker_id: str, start_dt: datetime, *, use_tactics: bool = False
    ) -> dict:
        cur_dt = start_dt
        for _ in range(150):
            status = wopromo.get_promotion_status(worker_id, now=cur_dt)
            cur = status["promotion_exam"]["current_exam"]
            if cur is None:
                self.fail("Ujian vault_defense berakhir sebelum menang.")
            enemies = sorted(cur["active_enemies"], key=lambda e: (e["row"], -e["hp"], e["lane"]))
            defs = cur["defenders"]
            actions = []
            ap = cur["ap_per_turn"]
            if use_tactics:
                occ = {(d["lane"], d["row"]) for d in defs} | {(e["lane"], e["row"]) for e in enemies}
                if cur["vault_hp"] <= 7 and not cur["repair_used_in_stage"] and ap >= 2:
                    actions.append({"type": "repair"})
                    ap -= 2
                elif cur["stage"] >= 4 and cur["turn"] == 1 and enemies:
                    lane0 = enemies[0]["lane"]
                    if (lane0, 0) not in occ:
                        actions.append({"type": "deploy", "unit": "railgun", "lane": lane0, "row": 0})
                        ap -= 2
                elif ap >= 2 and cur["stage"] >= 3:
                    for lane in (0, 1, 2):
                        if any(e["lane"] == lane for e in enemies) and not any(d["lane"] == lane for d in defs):
                            if (lane, 0) not in occ:
                                actions.append({"type": "deploy", "unit": "sentinel", "lane": lane, "row": 0})
                                ap -= 1
                                break
                while ap > 0 and enemies:
                    actions.append({"type": "strike", "lane": enemies[0]["lane"]})
                    ap -= 1
            else:
                for e in enemies:
                    if ap <= 0:
                        break
                    actions.append({"type": "strike", "lane": e["lane"]})
                    ap -= 1
                if ap > 0 and enemies:
                    actions.append({"type": "strike", "lane": enemies[0]["lane"]})
                    ap -= 1
            if not actions:
                actions.append({"type": "pass"})
            cur_dt = cur_dt + timedelta(seconds=1)
            res = wopromo.submit_vault_defense_turn(
                worker_id,
                actions,
                step_index=cur["step_index"],
                nonce=cur["nonce"],
                now=cur_dt,
            )
            _assert_no_secrets(self, res)
            if res["exam_finished"]:
                return res
        self.fail("vault_defense tidak selesai dalam 150 giliran.")

    # ═══════════════════════════════════════════════════════════
    # 1. BACKWARD-COMPATIBILITY CONFIG & VALIDASI FAIL-CLOSED
    # ═══════════════════════════════════════════════════════════

    def test_backward_compatible_legacy_config_and_validation(self) -> None:
        legacy_store = {
            "version": 1,
            "config": {
                "max_regular_quota": 5,
                "max_hrd_quota": 1,
                "pay_period_mode": "daily",
                "payroll_tax_pct": 10,
                "probation_shifts_required": 3,
                "open_application_tiers": ["junior_1"],
                "max_accuracy_bonus_pct": 20,
                "tiers": {
                    k: dict(v) for k, v in wos.DEFAULT_OFFICE_CONFIG["tiers"].items()
                },
            },
            "employees": {},
            "shifts": {},
            "audit_log": [],
        }
        self._write_raw(legacy_store)

        cfg = wos.get_office_config()
        self.assertTrue(cfg["hrd_slot_locked"])
        self.assertEqual(cfg["promotion_cooldown_days"], 2)
        self.assertEqual(cfg["promotion_rules"]["junior_1"]["min_shifts_completed"], 10)
        self.assertEqual(cfg["promotion_rules"]["junior_1"]["min_avg_accuracy_pct"], 70)
        self.assertEqual(cfg["promotion_rules"]["junior_1"]["required_exams"], 1)
        self.assertEqual(cfg["promotion_rules"]["junior_2"]["min_shifts_completed"], 20)
        self.assertEqual(cfg["promotion_rules"]["junior_2"]["min_avg_accuracy_pct"], 75)
        self.assertEqual(cfg["promotion_rules"]["junior_3"]["min_shifts_completed"], 35)
        self.assertEqual(cfg["promotion_rules"]["junior_3"]["min_avg_accuracy_pct"], 80)
        self.assertEqual(cfg["promotion_rules"]["junior_3"]["required_exams"], 2)
        self.assertEqual(cfg["promotion_rules"]["senior_1"]["min_shifts_completed"], 50)
        self.assertEqual(cfg["promotion_rules"]["senior_1"]["min_avg_accuracy_pct"], 82)
        self.assertEqual(cfg["promotion_rules"]["senior_1"]["required_exams"], 2)
        self.assertEqual(cfg["promotion_rules"]["senior_2"]["min_shifts_completed"], 70)
        self.assertEqual(cfg["promotion_rules"]["senior_2"]["min_avg_accuracy_pct"], 85)
        self.assertEqual(cfg["promotion_rules"]["senior_2"]["required_exams"], 2)
        self.assertTrue(cfg["promotion_rules"]["senior_3"]["manual_admin_only"])
        self.assertEqual(cfg["promotion_rules"]["senior_3"]["target_tier"], "hrd")

        invalid_updates = [
            {"promotion_cooldown_days": 0},
            {"promotion_cooldown_days": 31},
            {"promotion_cooldown_days": True},
            {"promotion_cooldown_days": 2.5},
            {"hrd_slot_locked": "false"},
            {"hrd_slot_locked": 1},
            {"promotion_rules": {"senior_3": {"manual_admin_only": False, "required_exams": 1}}},
            {"promotion_rules": {"junior_1": {"required_exams": 0}}},
            {"promotion_rules": {"junior_1": {"unknown": 1}}},
        ]
        for bad in invalid_updates:
            with self.subTest(bad=bad):
                with self.assertRaises(wos.WorkOfficeValidationError):
                    wos.update_office_config("admin", bad)

        updated = wos.update_office_config("admin", {"promotion_cooldown_days": 5})
        self.assertEqual(updated["promotion_cooldown_days"], 5)

    # ═══════════════════════════════════════════════════════════
    # 2. KELAYAKAN ELIGIBLE & SHIFT HARIAN TIDAK TERGANGGU
    # ═══════════════════════════════════════════════════════════

    def test_eligibility_thresholds_and_shifts_uninterrupted(self) -> None:
        # Karyawan dengan 9 shift (kurang 1) -> NONE
        self._hire_permanent("andi", tier_id="junior_1", total_shifts=9, accuracy_score=100.0)
        rep_before = wopromo.evaluate_promotion_eligibility("andi", now=self.base_now)
        self.assertFalse(rep_before["eligible"])
        self.assertEqual(rep_before["promotion_status"], wos.PROMOTION_STATUS_NONE)

        # Selesaikan shift ke-10 lewat alur normal -> otomatis menjadi ELIGIBLE
        sh10 = wos.start_daily_shift("andi", now=self.base_now, rng=random.Random(10))
        raw = self._read_raw()
        ans10 = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh10["shift_id"]]["tasks"]}
        sub10 = wos.submit_daily_shift("andi", sh10["shift_id"], ans10, now=self.base_now)
        self.assertEqual(sub10["employee"]["status"], wos.STATUS_PERMANENT)
        self.assertEqual(sub10["employee"]["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)
        self.assertEqual(sub10["employee"]["promotion_target_tier"], "junior_2")
        _assert_no_secrets(self, sub10)

        # Karyawan dengan 10 shift tetapi akurasi 66.67% (< 70%) -> tetap NONE
        self._hire_permanent("budi", tier_id="junior_1", total_shifts=10, accuracy_score=66.67)
        rep_low_acc = wopromo.evaluate_promotion_eligibility("budi", now=self.base_now)
        self.assertFalse(rep_low_acc["eligible"])
        self.assertEqual(rep_low_acc["promotion_status"], wos.PROMOTION_STATUS_NONE)

        # senior_3 -> hrd wajib manual_admin_only=True dan tidak bisa mulai ujian
        self._hire_permanent("citra", tier_id="senior_3", total_shifts=100, accuracy_score=100.0)
        rep_s3 = wopromo.evaluate_promotion_eligibility("citra", now=self.base_now)
        self.assertFalse(rep_s3["eligible"])
        self.assertTrue(rep_s3["manual_admin_only"])
        with self.assertRaises(wos.WorkOfficeStateError):
            wopromo.start_promotion_exam("citra", now=self.base_now)

        # Shift harian tetap bisa dikerjakan saat ELIGIBLE, EXAM_IN_PROGRESS, PENDING_HRD_APPROVAL
        day_elig = self.base_now + timedelta(days=1)
        sh_e = wos.start_daily_shift("andi", now=day_elig)
        raw = self._read_raw()
        ans_e = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh_e["shift_id"]]["tasks"]}
        sub_e = wos.submit_daily_shift("andi", sh_e["shift_id"], ans_e, now=day_elig)
        self.assertEqual(sub_e["employee"]["status"], wos.STATUS_PERMANENT)
        self.assertEqual(sub_e["employee"]["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)

        # Mulai ujian -> EXAM_IN_PROGRESS, shift harian besok tetap berjalan!
        self._force_start_mode("andi", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=day_elig + timedelta(hours=1))
        day_exam = self.base_now + timedelta(days=2)
        raw = self._read_raw()
        # Perpanjang deadline ujian agar tetap aktif saat tes shift harian
        raw["employees"]["andi"]["promotion_exam"]["current_exam"]["deadline_at_wib"] = (
            wopromo._format_wib_precise_iso(day_exam + timedelta(hours=1))
        )
        self._write_raw(raw)
        sh_ex = wos.start_daily_shift("andi", now=day_exam)
        raw = self._read_raw()
        ans_ex = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh_ex["shift_id"]]["tasks"]}
        sub_ex = wos.submit_daily_shift("andi", sh_ex["shift_id"], ans_ex, now=day_exam)
        self.assertEqual(sub_ex["employee"]["status"], wos.STATUS_PERMANENT)
        self.assertEqual(sub_ex["employee"]["promotion_status"], wos.PROMOTION_STATUS_EXAM_IN_PROGRESS)

        # Lulus ujian -> PENDING_HRD_APPROVAL, shift harian besok tetap berjalan!
        res_pass = self._solve_advanced_quiz("andi", num_correct=2, now=day_exam + timedelta(seconds=10))
        self.assertTrue(res_pass["passed"])
        self.assertEqual(res_pass["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

        day_pend = self.base_now + timedelta(days=3)
        sh_p = wos.start_daily_shift("andi", now=day_pend)
        raw = self._read_raw()
        ans_p = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh_p["shift_id"]]["tasks"]}
        sub_p = wos.submit_daily_shift("andi", sh_p["shift_id"], ans_p, now=day_pend)
        self.assertEqual(sub_p["employee"]["status"], wos.STATUS_PERMANENT)
        self.assertEqual(sub_p["employee"]["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

    # ═══════════════════════════════════════════════════════════
    # 3. MODE 1: ADVANCED QUIZ (JUNIOR & SENIOR + TIMEOUT + NONCE)
    # ═══════════════════════════════════════════════════════════

    def test_advanced_quiz_pass_fail_timeout_and_nonce(self) -> None:
        # Junior pass 2/3 dalam 90s
        self._hire_permanent("j_pass", tier_id="junior_1", total_shifts=10, accuracy_score=80.0)
        start = self._force_start_mode("j_pass", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=self.base_now)
        cur = start["promotion_exam"]["current_exam"]
        self.assertEqual(cur["total_questions"], 3)
        self.assertEqual(cur["time_limit_seconds"], 90)
        self.assertEqual(cur["pass_min"], 2)

        # Nonce salah -> anti-cheat error
        with self.assertRaises(wopromo.WorkOfficeAntiCheatError):
            wopromo.submit_advanced_quiz(
                "j_pass",
                {q["id"]: "A" for q in cur["questions"]},
                nonce="deadbeef",
                now=self.base_now + timedelta(seconds=10),
            )

        res_ok = self._solve_advanced_quiz(
            "j_pass", num_correct=2, now=self.base_now + timedelta(seconds=89)
        )
        self.assertTrue(res_ok["passed"])
        self.assertEqual(res_ok["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)
        _assert_no_secrets(self, res_ok)

        # Junior fail 1/3 -> COOLDOWN 2 hari WIB
        self._hire_permanent("j_fail", tier_id="junior_1", total_shifts=10, accuracy_score=80.0)
        self._force_start_mode("j_fail", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=self.base_now)
        res_fail = self._solve_advanced_quiz(
            "j_fail", num_correct=1, now=self.base_now + timedelta(seconds=20)
        )
        self.assertFalse(res_fail["passed"])
        self.assertEqual(res_fail["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)
        self.assertEqual(res_fail["promotion_cooldown_until"], "2026-12-03")

        # Junior timeout (> 90s) -> COOLDOWN
        self._hire_permanent("j_timeout", tier_id="junior_1", total_shifts=10, accuracy_score=80.0)
        self._force_start_mode("j_timeout", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=self.base_now)
        res_to = self._solve_advanced_quiz(
            "j_timeout", num_correct=3, now=self.base_now + timedelta(seconds=91)
        )
        self.assertFalse(res_to["passed"])
        self.assertTrue(res_to["timed_out"])
        self.assertEqual(res_to["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)

        # Senior track (4 soal, 120s, lulus >= 3/4)
        self._hire_permanent("s_pass", tier_id="junior_3", total_shifts=35, accuracy_score=85.0)
        res_s = self._force_start_mode("s_pass", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=self.base_now)
        cur_s = res_s["promotion_exam"]["current_exam"]
        self.assertEqual(cur_s["total_questions"], 4)
        self.assertEqual(cur_s["time_limit_seconds"], 120)
        self.assertEqual(cur_s["pass_min"], 3)
        sub_s = self._solve_advanced_quiz("s_pass", num_correct=3, now=self.base_now + timedelta(seconds=119))
        self.assertTrue(sub_s["passed"])
        self.assertTrue(sub_s["awaiting_next_exam"])
        self.assertEqual(sub_s["promotion_status"], wos.PROMOTION_STATUS_EXAM_IN_PROGRESS)

    # ═══════════════════════════════════════════════════════════
    # 4. MODE 2: VAULT DEFENSE (JUNIOR 2 STAGE / SENIOR 3 STAGE)
    # ═══════════════════════════════════════════════════════════

    def test_vault_defense_win_defeat_nonce_and_timeout(self) -> None:
        # Junior: 2 stage menang dengan HP > 0
        self._hire_permanent("vd_jr", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        start = self._force_start_mode("vd_jr", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        cur = start["promotion_exam"]["current_exam"]
        self.assertEqual(cur["grid_lanes"], 3)
        self.assertEqual(cur["grid_rows"], 4)
        self.assertEqual(cur["total_stages"], 2)

        # Nonce / step_index salah -> anti-cheat error
        with self.assertRaises(wopromo.WorkOfficeAntiCheatError):
            wopromo.submit_vault_defense_turn(
                "vd_jr",
                [{"type": "pass"}],
                step_index=99,
                nonce=cur["nonce"],
                now=self.base_now + timedelta(seconds=1),
            )

        win_res = self._play_vault_defense_to_win("vd_jr", self.base_now)
        self.assertTrue(win_res["exam_passed"])
        self.assertGreater(win_res["promotion_exam"]["completed_modes"][0]["passed"], 0)
        self.assertEqual(win_res["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

        # Senior: 3 stage
        self._hire_permanent("vd_sr", tier_id="senior_1", total_shifts=50, accuracy_score=85.0)
        sr_start = self._force_start_mode("vd_sr", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(sr_start["promotion_exam"]["current_exam"]["total_stages"], 3)
        sr_win = self._play_vault_defense_to_win("vd_sr", self.base_now)
        self.assertTrue(sr_win["exam_passed"])
        self.assertTrue(sr_win["awaiting_next_exam"])

        # Defeat saat terus pass sampai HP brankas = 0 -> COOLDOWN
        self._hire_permanent("vd_lose", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        self._force_start_mode("vd_lose", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        cur_dt = self.base_now
        lost = False
        for _ in range(30):
            st = wopromo.get_promotion_status("vd_lose", now=cur_dt)
            cur_l = st["promotion_exam"]["current_exam"]
            cur_dt = cur_dt + timedelta(seconds=1)
            r = wopromo.submit_vault_defense_turn(
                "vd_lose",
                [{"type": "pass"}],
                step_index=cur_l["step_index"],
                nonce=cur_l["nonce"],
                now=cur_dt,
            )
            if r["exam_finished"]:
                self.assertFalse(r["exam_passed"])
                self.assertEqual(r["failure_reason"], "vault_destroyed")
                self.assertEqual(r["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)
                lost = True
                break
        self.assertTrue(lost)

    # ═══════════════════════════════════════════════════════════
    # 5. MODE 3: RAPID VALIDATION (MOVING TARGET & NUMBER SEQ)
    # ═══════════════════════════════════════════════════════════

    def test_rapid_validation_moving_target_anticheat_and_pass(self) -> None:
        self._hire_permanent("rv_mt", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        start = self._force_start_mode(
            "rv_mt",
            wopromo.EXAM_MODE_RAPID_VALIDATION,
            now=self.base_now,
            subvariant=wopromo.RAPID_SUBVARIANT_MOVING_TARGET,
        )
        cur = start["promotion_exam"]["current_exam"]
        self.assertEqual(cur["grid_size"], 4)
        self.assertEqual(cur["time_limit_seconds"], 45)
        self.assertTrue(any(c["label"] == "Anomali" for c in cur["cells"]))

        # Klik normal dengan interval 250 ms & verifikasi target berpindah tiap langkah
        prev_target = None
        cur_dt = self.base_now
        for step in range(cur["total_steps"]):
            raw = self._read_raw()
            raw_cur = raw["employees"]["rv_mt"]["promotion_exam"]["current_exam"]
            target = tuple(raw_cur["server_target"])
            if prev_target is not None:
                self.assertNotEqual(target, prev_target)
            prev_target = target
            cur_dt = cur_dt + timedelta(milliseconds=250)
            res = wopromo.submit_rapid_validation_action(
                "rv_mt",
                step_index=raw_cur["step_index"],
                nonce=raw_cur["nonce"],
                row=target[0],
                col=target[1],
                now=cur_dt,
            )
            _assert_no_secrets(self, res)
            if step == cur["total_steps"] - 1:
                self.assertTrue(res["exam_finished"])
                self.assertTrue(res["exam_passed"])
                self.assertEqual(res["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

        # Klik terlalu cepat (< 80 ms x 2) -> anti-cheat + COOLDOWN
        self._hire_permanent("rv_fast", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        self._force_start_mode(
            "rv_fast",
            wopromo.EXAM_MODE_RAPID_VALIDATION,
            now=self.base_now,
            subvariant=wopromo.RAPID_SUBVARIANT_MOVING_TARGET,
        )
        raw = self._read_raw()
        raw_cur = raw["employees"]["rv_fast"]["promotion_exam"]["current_exam"]
        t1 = tuple(raw_cur["server_target"])
        # Klik 1: 50 ms (fast_click_count = 1)
        wopromo.submit_rapid_validation_action(
            "rv_fast",
            step_index=raw_cur["step_index"],
            nonce=raw_cur["nonce"],
            row=t1[0],
            col=t1[1],
            now=self.base_now + timedelta(milliseconds=50),
        )
        raw = self._read_raw()
        raw_cur = raw["employees"]["rv_fast"]["promotion_exam"]["current_exam"]
        t2 = tuple(raw_cur["server_target"])
        # Klik 2: +50 ms lagi (fast_click_count = 2) -> raise & COOLDOWN
        with self.assertRaises(wopromo.WorkOfficeAntiCheatError):
            wopromo.submit_rapid_validation_action(
                "rv_fast",
                step_index=raw_cur["step_index"],
                nonce=raw_cur["nonce"],
                row=t2[0],
                col=t2[1],
                now=self.base_now + timedelta(milliseconds=100),
            )
        st_fast = wopromo.get_promotion_status("rv_fast", now=self.base_now + timedelta(seconds=1))
        self.assertEqual(st_fast["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)

        # Klik tombol jebakan "Anomali" -> langsung COOLDOWN
        self._hire_permanent("rv_trap", tier_id="senior_1", total_shifts=50, accuracy_score=85.0)
        s_trap = self._force_start_mode(
            "rv_trap",
            wopromo.EXAM_MODE_RAPID_VALIDATION,
            now=self.base_now,
            subvariant=wopromo.RAPID_SUBVARIANT_MOVING_TARGET,
        )
        self.assertEqual(s_trap["promotion_exam"]["current_exam"]["grid_size"], 5)
        raw = self._read_raw()
        raw_cur = raw["employees"]["rv_trap"]["promotion_exam"]["current_exam"]
        anom = tuple(raw_cur["server_anomalies"][0])
        trap_res = wopromo.submit_rapid_validation_action(
            "rv_trap",
            step_index=raw_cur["step_index"],
            nonce=raw_cur["nonce"],
            row=anom[0],
            col=anom[1],
            now=self.base_now + timedelta(milliseconds=300),
        )
        self.assertTrue(trap_res["exam_finished"])
        self.assertFalse(trap_res["exam_passed"])
        self.assertEqual(trap_res["failure_reason"], "anomaly_clicked")
        self.assertEqual(trap_res["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)

    def test_rapid_validation_number_sequence_pass_wrong_and_timeout(self) -> None:
        # Senior 1..16 (55s) lulus berurutan
        self._hire_permanent("ns_sr", tier_id="senior_1", total_shifts=50, accuracy_score=90.0)
        start = self._force_start_mode(
            "ns_sr",
            wopromo.EXAM_MODE_RAPID_VALIDATION,
            now=self.base_now,
            subvariant=wopromo.RAPID_SUBVARIANT_NUMBER_SEQUENCE,
        )
        cur = start["promotion_exam"]["current_exam"]
        self.assertEqual(cur["total_steps"], 16)
        self.assertEqual(cur["time_limit_seconds"], 55)
        numbers = cur["numbers"]
        self.assertEqual(sorted(numbers), list(range(1, 17)))

        cur_dt = self.base_now
        nonce = cur["nonce"]
        for idx, expected_num in enumerate(range(1, 17)):
            cell_idx = numbers.index(expected_num)
            cur_dt = cur_dt + timedelta(milliseconds=200)
            res = wopromo.submit_rapid_validation_action(
                "ns_sr",
                step_index=idx,
                nonce=nonce,
                cell_index=cell_idx,
                now=cur_dt,
            )
            _assert_no_secrets(self, res)
            if expected_num < 16:
                self.assertTrue(res["hit"])
                nonce = res["promotion_exam"]["current_exam"]["nonce"]
            else:
                self.assertTrue(res["exam_passed"])
                self.assertTrue(res["awaiting_next_exam"])

        # Junior 1..12 (45s) salah urutan -> COOLDOWN
        self._hire_permanent("ns_jr", tier_id="junior_1", total_shifts=10, accuracy_score=80.0)
        j_start = self._force_start_mode(
            "ns_jr",
            wopromo.EXAM_MODE_RAPID_VALIDATION,
            now=self.base_now,
            subvariant=wopromo.RAPID_SUBVARIANT_NUMBER_SEQUENCE,
        )
        j_cur = j_start["promotion_exam"]["current_exam"]
        self.assertEqual(j_cur["total_steps"], 12)
        self.assertEqual(j_cur["time_limit_seconds"], 45)
        wrong_idx = j_cur["numbers"].index(2)
        wrong_res = wopromo.submit_rapid_validation_action(
            "ns_jr",
            step_index=0,
            nonce=j_cur["nonce"],
            cell_index=wrong_idx,
            now=self.base_now + timedelta(milliseconds=250),
        )
        self.assertFalse(wrong_res["exam_passed"])
        self.assertEqual(wrong_res["failure_reason"], "wrong_sequence")
        self.assertEqual(wrong_res["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)

    # ═══════════════════════════════════════════════════════════
    # 6. COOLDOWN WIB, SENIOR 2 UJIAN BERBEDA, APPROVE / REJECT
    # ═══════════════════════════════════════════════════════════

    def test_wib_cooldown_boundary_and_senior_two_distinct_exams(self) -> None:
        # Gagal tanggal 2026-12-01 23:00 WIB -> cooldown sampai 2026-12-03 WIB
        fail_time = datetime(2026, 12, 1, 23, 0, tzinfo=wos.WIB_TZ)
        self._hire_permanent("cd_worker", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        self._force_start_mode("cd_worker", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=fail_time)
        res_fail = self._solve_advanced_quiz("cd_worker", num_correct=0, now=fail_time + timedelta(seconds=10))
        self.assertEqual(res_fail["promotion_cooldown_until"], "2026-12-03")

        # 2026-12-02 16:59 UTC == 2026-12-02 23:59 WIB -> masih COOLDOWN!
        still_cd_utc = datetime(2026, 12, 2, 16, 59, tzinfo=timezone.utc)
        st_cd = wopromo.get_promotion_status("cd_worker", now=still_cd_utc)
        self.assertEqual(st_cd["promotion_status"], wos.PROMOTION_STATUS_COOLDOWN)
        with self.assertRaises(wos.WorkOfficeStateError):
            wopromo.start_promotion_exam("cd_worker", now=still_cd_utc)

        # 2026-12-02 17:00 UTC == 2026-12-03 00:00 WIB -> boleh ujian ulang!
        unlocked_utc = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)
        st_open = wopromo.get_promotion_status("cd_worker", now=unlocked_utc)
        self.assertEqual(st_open["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)
        retry = wopromo.start_promotion_exam("cd_worker", now=unlocked_utc, rng=random.Random(99))
        self.assertEqual(retry["promotion_status"], wos.PROMOTION_STATUS_EXAM_IN_PROGRESS)

        # Senior promotion (junior_3 -> senior_1): wajib 2 ujian acak BERBEDA
        self._hire_permanent("sr_two", tier_id="junior_3", total_shifts=35, accuracy_score=85.0)
        start_sr = wopromo.start_promotion_exam("sr_two", now=self.base_now, rng=random.Random(42))
        planned = start_sr["promotion_exam"]["planned_modes"]
        self.assertEqual(len(planned), 2)
        self.assertEqual(len(set(planned)), 2, "2 ujian Senior wajib berbeda mode!")

        # Selesaikan kedua mode ujian sesuai planned_modes
        cur_dt = self.base_now
        for idx, mode in enumerate(planned):
            if idx == 1:
                nxt = wopromo.start_promotion_exam("sr_two", now=cur_dt, rng=random.Random(43))
                self.assertFalse(nxt["resumed"])
                self.assertEqual(nxt["promotion_exam"]["current_exam"]["mode"], mode)
            if mode == wopromo.EXAM_MODE_ADVANCED_QUIZ:
                out = self._solve_advanced_quiz("sr_two", num_correct=4, now=cur_dt + timedelta(seconds=15))
                cur_dt = cur_dt + timedelta(seconds=20)
            elif mode == wopromo.EXAM_MODE_VAULT_DEFENSE:
                out = self._play_vault_defense_to_win("sr_two", cur_dt)
                cur_dt = cur_dt + timedelta(seconds=60)
            else:
                raw = self._read_raw()
                rc = raw["employees"]["sr_two"]["promotion_exam"]["current_exam"]
                if rc["subvariant"] == wopromo.RAPID_SUBVARIANT_MOVING_TARGET:
                    for _ in range(rc["total_steps"]):
                        raw = self._read_raw()
                        rc = raw["employees"]["sr_two"]["promotion_exam"]["current_exam"]
                        t = tuple(rc["server_target"])
                        cur_dt = cur_dt + timedelta(milliseconds=200)
                        out = wopromo.submit_rapid_validation_action(
                            "sr_two",
                            step_index=rc["step_index"],
                            nonce=rc["nonce"],
                            row=t[0],
                            col=t[1],
                            now=cur_dt,
                        )
                else:
                    nums = rc["numbers"]
                    for s_idx, n in enumerate(range(1, rc["total_steps"] + 1)):
                        raw = self._read_raw()
                        rc = raw["employees"]["sr_two"]["promotion_exam"]["current_exam"]
                        cur_dt = cur_dt + timedelta(milliseconds=200)
                        out = wopromo.submit_rapid_validation_action(
                            "sr_two",
                            step_index=s_idx,
                            nonce=rc["nonce"],
                            cell_index=nums.index(n),
                            now=cur_dt,
                        )
            if idx == 0:
                self.assertEqual(out["promotion_status"], wos.PROMOTION_STATUS_EXAM_IN_PROGRESS)
                self.assertTrue(out["awaiting_next_exam"])
            else:
                self.assertEqual(out["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

        # Reject -> tier & gaji tidak berubah + audit PROMOTION_REJECTED
        rej = wos.reject_promotion("sr_two", actor="admin", reason="Evaluasi tambahan", now=cur_dt)
        self.assertEqual(rej["tier_id"], "junior_3")
        self.assertEqual(rej["daily_salary_rp"], 365_000)
        self.assertEqual(rej["status"], wos.STATUS_PERMANENT)
        self.assertEqual(rej["promotion_status"], wos.PROMOTION_STATUS_NONE)
        self.assertIn("PROMOTION_REJECTED", [e["event"] for e in wos.get_audit_log(limit=50)])

    def test_approve_promotion_updates_tier_salary_and_next_shift(self) -> None:
        self._hire_permanent("ap_jr", tier_id="junior_1", total_shifts=10, accuracy_score=90.0)
        self._force_start_mode("ap_jr", wopromo.EXAM_MODE_ADVANCED_QUIZ, now=self.base_now)
        self._solve_advanced_quiz("ap_jr", num_correct=3, now=self.base_now + timedelta(seconds=10))

        approved = wos.approve_promotion("ap_jr", actor="admin_hrd", now=self.base_now + timedelta(minutes=5))
        self.assertEqual(approved["status"], wos.STATUS_PERMANENT)
        self.assertEqual(approved["tier_id"], "junior_2")
        self.assertEqual(approved["daily_salary_rp"], 200_000)
        self.assertEqual(approved["promotion_status"], wos.PROMOTION_STATUS_NONE)
        self.assertIsNone(approved["promotion_target_tier"])
        self.assertIsNone(approved["promotion_exam"])
        self.assertIn("PROMOTION_APPROVED", [e["event"] for e in wos.get_audit_log(limit=50)])

        # Shift berikutnya otomatis memakai gaji harian tier baru (Rp 200.000)
        sh = wos.start_daily_shift("ap_jr", now=self.base_now + timedelta(days=1))
        raw = self._read_raw()
        ans = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh["shift_id"]]["tasks"]}
        done = wos.submit_daily_shift("ap_jr", sh["shift_id"], ans, now=self.base_now + timedelta(days=1))
        self.assertEqual(done["payroll_estimate"]["base_salary_rp"], 200_000)

    # ═══════════════════════════════════════════════════════════
    # 7. KONTROL KUNCI, PENGANGKATAN MANUAL, & PENURUNAN SLOT HRD
    # ═══════════════════════════════════════════════════════════

    def test_hrd_slot_lock_appoint_and_demote_quota_enforcement(self) -> None:
        self._hire_permanent("s3_emp", tier_id="senior_3", total_shifts=80, accuracy_score=95.0)
        self._hire_permanent("j1_emp", tier_id="junior_1", total_shifts=5, accuracy_score=90.0)

        # Default hrd_slot_locked=True -> fail-closed
        self.assertTrue(wos.get_office_config()["hrd_slot_locked"])
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.appoint_hrd_manual("s3_emp", actor="admin", now=self.base_now)

        # Buka kunci slot HRD
        toggle = wos.set_hrd_slot_locked("admin", False, now=self.base_now)
        self.assertFalse(toggle["hrd_slot_locked"])

        # Bukan senior_3 wajib ditolak
        with self.assertRaises(wos.WorkOfficeStateError):
            wos.appoint_hrd_manual("j1_emp", actor="admin", now=self.base_now)

        quota_before = wos.get_quota_status()
        self.assertEqual(quota_before["regular"]["used"], 2)
        self.assertEqual(quota_before["hrd"]["used"], 0)

        # Angkat senior_3 -> hrd
        appointed = wos.appoint_hrd_manual("s3_emp", actor="admin", now=self.base_now)
        self.assertEqual(appointed["tier_id"], "hrd")
        self.assertEqual(appointed["role_group"], wos.ROLE_GROUP_HRD)
        self.assertEqual(appointed["daily_salary_rp"], 1_165_000)
        self.assertEqual(appointed["status"], wos.STATUS_PERMANENT)

        quota_after = wos.get_quota_status()
        self.assertEqual(quota_after["regular"]["used"], 1)
        self.assertEqual(quota_after["hrd"]["used"], 1)

        # Slot HRD penuh (max_hrd_quota=1) -> penolakan fail-closed
        self._hire_permanent("s3_emp2", tier_id="senior_3", total_shifts=80, accuracy_score=95.0)
        with self.assertRaises(wos.WorkOfficeQuotaError):
            wos.appoint_hrd_manual("s3_emp2", actor="admin", now=self.base_now)

        # Turunkan HRD -> senior_3 saat kuota reguler penuh -> fail-closed
        wos.update_office_config("admin", {"max_regular_quota": 2}, now=self.base_now)
        with self.assertRaises(wos.WorkOfficeQuotaError):
            wos.demote_hrd_to_senior3("s3_emp", actor="admin", now=self.base_now)

        # Perbesar kuota reguler -> penurunan berhasil
        wos.update_office_config("admin", {"max_regular_quota": 5}, now=self.base_now)
        demoted = wos.demote_hrd_to_senior3(
            "s3_emp", actor="admin", reason="Rotasi jabatan", now=self.base_now
        )
        self.assertEqual(demoted["tier_id"], "senior_3")
        self.assertEqual(demoted["role_group"], wos.ROLE_GROUP_REGULAR)
        self.assertEqual(demoted["daily_salary_rp"], 865_000)

        quota_final = wos.get_quota_status()
        self.assertEqual(quota_final["regular"]["used"], 3)
        self.assertEqual(quota_final["hrd"]["used"], 0)

        events = [e["event"] for e in wos.get_audit_log(limit=50)]
        for ev in ("HRD_SLOT_LOCK_UPDATED", "HRD_APPOINTED_MANUAL", "HRD_DEMOTED_TO_SENIOR3"):
            self.assertIn(ev, events)

    # ═══════════════════════════════════════════════════════════
    # 8. UNIT BARU (RAILGUN, AEGIS), JUGGERNAUT, & STAGE DINAMIS
    # ═══════════════════════════════════════════════════════════

    def test_vault_defense_railgun_piercing_and_ap_cost(self) -> None:
        self._hire_permanent("vd_rg", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        start = self._force_start_mode("vd_rg", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        cur = start["promotion_exam"]["current_exam"]

        # Railgun butuh 2 AP — tidak boleh digabung dengan aksi 1 AP lain
        with self.assertRaises(wos.WorkOfficeValidationError):
            wopromo.submit_vault_defense_turn(
                "vd_rg",
                [
                    {"type": "deploy", "unit": "railgun", "lane": 0, "row": 1},
                    {"type": "strike", "lane": 0},
                ],
                step_index=cur["step_index"],
                nonce=cur["nonce"],
                now=self.base_now + timedelta(seconds=1),
            )

        # Atur posisi musuh deterministik: 3 musuh di jalur 0 (row 0, 2, 3) + 1 musuh di jalur 1 (row 2)
        raw = self._read_raw()
        rc = raw["employees"]["vd_rg"]["promotion_exam"]["current_exam"]
        rc["wave_schedule"] = {"1": [], "2": []}
        rc["active_enemies"] = [
            {"id": "E-BELOW", "kind": "intruder", "lane": 0, "row": 0, "hp": 3, "dmg": 1},
            {"id": "E-MID", "kind": "intruder", "lane": 0, "row": 2, "hp": 2, "dmg": 1},
            {"id": "E-TOP", "kind": "breaker", "lane": 0, "row": 3, "hp": 5, "dmg": 2},
            {"id": "E-OTHER", "kind": "intruder", "lane": 1, "row": 2, "hp": 3, "dmg": 1},
        ]
        rc["defenders"] = []
        self._write_raw(raw)

        res = wopromo.submit_vault_defense_turn(
            "vd_rg",
            [{"type": "deploy", "unit": "railgun", "lane": 0, "row": 1}],
            step_index=rc["step_index"],
            nonce=rc["nonce"],
            now=self.base_now + timedelta(seconds=2),
        )
        _assert_no_secrets(self, res)
        cur_after = res["promotion_exam"]["current_exam"]
        by_id = {e["id"]: e for e in cur_after["active_enemies"]}

        # E-MID (row 2, 2 HP) tumbang; E-TOP (row 3, 5 HP) jadi 3 HP & maju ke row 2;
        # E-BELOW (row 0 < unit.row 1) menghantam brankas tanpa kena tembakan railgun;
        # E-OTHER (jalur 1) tetap 3 HP & maju ke row 1.
        self.assertNotIn("E-MID", by_id)
        self.assertEqual(by_id["E-TOP"]["hp"], 3)
        self.assertEqual(by_id["E-TOP"]["row"], 2)
        self.assertNotIn("E-BELOW", by_id)
        self.assertEqual(cur_after["vault_hp"], 9)
        self.assertEqual(by_id["E-OTHER"]["hp"], 3)
        self.assertEqual(by_id["E-OTHER"]["row"], 1)

        rg_def = next(d for d in cur_after["defenders"] if d["kind"] == "railgun")
        self.assertEqual(rg_def["hp"], wopromo.RAILGUN_MAX_HP)
        self.assertTrue(any("Railgun jalur 0 menembus 2 musuh" in line for line in res["turn_log"]))

        # Giliran berikutnya: E-TOP (row 2, 3 HP) kena Railgun -> 1 HP, lalu menabrak Railgun (row 1)
        # dan menghancurkan Railgun (2 HP - 2 DMG = 0)
        res2 = wopromo.submit_vault_defense_turn(
            "vd_rg",
            [{"type": "pass"}],
            step_index=cur_after["step_index"],
            nonce=cur_after["nonce"],
            now=self.base_now + timedelta(seconds=4),
        )
        cur_after2 = res2["promotion_exam"]["current_exam"]
        by_id2 = {e["id"]: e for e in cur_after2["active_enemies"]}
        self.assertEqual(by_id2["E-TOP"]["hp"], 1)
        self.assertEqual(by_id2["E-TOP"]["row"], 2)
        self.assertFalse(any(d["kind"] == "railgun" for d in cur_after2["defenders"]))

    def test_vault_defense_aegis_blocks_and_shoots(self) -> None:
        self._hire_permanent("vd_ag", tier_id="junior_1", total_shifts=10, accuracy_score=85.0)
        self._force_start_mode("vd_ag", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)

        raw = self._read_raw()
        rc = raw["employees"]["vd_ag"]["promotion_exam"]["current_exam"]
        rc["wave_schedule"] = {"1": [], "2": []}
        rc["active_enemies"] = [
            {"id": "E-FRONT", "kind": "breaker", "lane": 1, "row": 2, "hp": 5, "dmg": 2},
            {"id": "E-BACK", "kind": "intruder", "lane": 1, "row": 3, "hp": 3, "dmg": 1},
            {"id": "E-STRIKE", "kind": "intruder", "lane": 2, "row": 3, "hp": 2, "dmg": 1},
        ]
        rc["defenders"] = []
        self._write_raw(raw)

        # Aegis 1 AP bisa dikombinasikan dengan Strike 1 AP
        res = wopromo.submit_vault_defense_turn(
            "vd_ag",
            [
                {"type": "deploy", "unit": "aegis", "lane": 1, "row": 1},
                {"type": "strike", "lane": 2},
            ],
            step_index=rc["step_index"],
            nonce=rc["nonce"],
            now=self.base_now + timedelta(seconds=2),
        )
        cur_after = res["promotion_exam"]["current_exam"]
        by_id = {e["id"]: e for e in cur_after["active_enemies"]}

        # E-STRIKE mati oleh Strike; E-FRONT kena 1 DMG dari Aegis (5 -> 4),
        # lalu tertahan di row 2 sambil memukul Aegis (4 HP - 2 DMG = 2 HP);
        # E-BACK tidak kena (non-piercing) dan maju ke row 2.
        self.assertNotIn("E-STRIKE", by_id)
        self.assertEqual(by_id["E-FRONT"]["hp"], 4)
        self.assertEqual(by_id["E-FRONT"]["row"], 2)
        self.assertEqual(by_id["E-BACK"]["hp"], 3)
        ag_def = next(d for d in cur_after["defenders"] if d["kind"] == "aegis")
        self.assertEqual(ag_def["hp"], 2)
        self.assertTrue(any("Aegis jalur 1 menembak E-FRONT (HP 4)." in line for line in res["turn_log"]))

    def test_juggernaut_spawn_scaling_and_legacy_stage_distribution(self) -> None:
        sched = wopromo._build_vault_wave_schedule(6, random.Random(77))

        # Stage 1 & 2 wajib identik dengan perilaku lama (tanpa juggernaut)
        s1_kinds = [e["kind"] for w in sched["1"] for e in w]
        s2_kinds = [e["kind"] for w in sched["2"] for e in w]
        self.assertNotIn("juggernaut", s1_kinds)
        self.assertNotIn("juggernaut", s2_kinds)
        self.assertEqual([len(w) for w in sched["1"]], [1, 2, 1])
        self.assertEqual([len(w) for w in sched["2"]], [2, 1, 2])
        self.assertEqual(sched["1"][0][0]["hp"], 2)
        self.assertEqual(sched["2"][2][0]["kind"], "breaker")
        self.assertEqual(sched["2"][2][0]["hp"], 5)
        self.assertEqual(sched["2"][2][0]["dmg"], 2)

        # Stage 3..6 wajib memunculkan juggernaut dengan HP 6 + (stage - 3), DMG 2
        for st in range(3, 7):
            jugs = [e for w in sched[str(st)] for e in w if e["kind"] == "juggernaut"]
            self.assertGreaterEqual(len(jugs), 1, f"Stage {st} harus memuat juggernaut")
            for j in jugs:
                self.assertEqual(j["hp"], 6 + (st - 3))
                self.assertEqual(j["dmg"], 2)

        # Rumus batas waktu dinamis
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(2, is_senior=False), 300)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(1, is_senior=False), 210)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(5, is_senior=False), 570)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(6, is_senior=False), 660)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(3, is_senior=True), 420)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(1, is_senior=True), 240)
        self.assertEqual(wopromo.compute_vault_defense_time_limit_seconds(6, is_senior=True), 690)

        # Uji menang dinamis: Junior 1 stage, Junior 4 stage, Senior 6 stage
        wos.update_office_config("admin", {"vault_defense_junior_stages": 1}, now=self.base_now)
        self._hire_permanent("vd_j1", tier_id="junior_1", total_shifts=10, accuracy_score=90.0)
        s_j1 = self._force_start_mode("vd_j1", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(s_j1["promotion_exam"]["current_exam"]["total_stages"], 1)
        self.assertEqual(s_j1["promotion_exam"]["current_exam"]["time_limit_seconds"], 210)
        self.assertTrue(self._play_vault_defense_to_win("vd_j1", self.base_now)["exam_passed"])

        wos.update_office_config("admin", {"vault_defense_junior_stages": 4}, now=self.base_now)
        self._hire_permanent("vd_j4", tier_id="junior_1", total_shifts=10, accuracy_score=90.0)
        s_j4 = self._force_start_mode("vd_j4", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(s_j4["promotion_exam"]["current_exam"]["total_stages"], 4)
        self.assertEqual(s_j4["promotion_exam"]["current_exam"]["time_limit_seconds"], 480)
        self.assertTrue(self._play_vault_defense_to_win("vd_j4", self.base_now)["exam_passed"])

        wos.update_office_config("admin", {"vault_defense_senior_stages": 6}, now=self.base_now)
        self._hire_permanent("vd_s6", tier_id="senior_1", total_shifts=50, accuracy_score=90.0)
        s_s6 = self._force_start_mode("vd_s6", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(s_s6["promotion_exam"]["current_exam"]["total_stages"], 6)
        self.assertEqual(s_s6["promotion_exam"]["current_exam"]["time_limit_seconds"], 690)
        self.assertTrue(
            self._play_vault_defense_to_win("vd_s6", self.base_now, use_tactics=True)["exam_passed"]
        )

    def test_stage_config_legacy_default_validation_and_active_exam_snapshot(self) -> None:
        # Config lama tanpa field stage harus default 2/3 lewat get_office_config & readonly
        legacy = {
            "version": 1,
            "config": {
                k: v for k, v in wos.DEFAULT_OFFICE_CONFIG.items()
                if k not in (
                    "hrd_slot_locked",
                    "promotion_cooldown_days",
                    "promotion_rules",
                    "debug_mode_enabled",
                    "vault_defense_junior_stages",
                    "vault_defense_senior_stages",
                )
            },
            "employees": {},
            "shifts": {},
            "audit_log": [],
        }
        self._write_raw(legacy)
        cfg_rw = wos.get_office_config()
        cfg_ro = wos.get_office_config_readonly()
        self.assertEqual(cfg_rw["vault_defense_junior_stages"], 2)
        self.assertEqual(cfg_rw["vault_defense_senior_stages"], 3)
        self.assertEqual(cfg_ro["vault_defense_junior_stages"], 2)
        self.assertEqual(cfg_ro["vault_defense_senior_stages"], 3)

        # Validasi ketat fail-closed
        for bad in (
            {"vault_defense_junior_stages": 0},
            {"vault_defense_junior_stages": 7},
            {"vault_defense_junior_stages": -1},
            {"vault_defense_junior_stages": True},
            {"vault_defense_junior_stages": 2.5},
            {"vault_defense_junior_stages": "3.5"},
            {"vault_defense_junior_stages": None},
            {"vault_defense_senior_stages": 0},
            {"vault_defense_senior_stages": 7},
            {"vault_defense_senior_stages": False},
            {"vault_defense_senior_stages": 3.5},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(wos.WorkOfficeValidationError):
                    wos.update_office_config("admin", bad)

        # Snapshot: mulai ujian saat junior_stages=2, lalu admin ubah ke 5
        self._hire_permanent("snap_old", tier_id="junior_1", total_shifts=10, accuracy_score=90.0)
        s_old = self._force_start_mode("snap_old", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(s_old["promotion_exam"]["current_exam"]["total_stages"], 2)
        self.assertEqual(s_old["promotion_exam"]["current_exam"]["time_limit_seconds"], 300)

        wos.update_office_config("admin", {"vault_defense_junior_stages": 5}, now=self.base_now)
        audit_cfgs = [e for e in wos.get_audit_log(limit=20) if e["event"] == "CONFIG_UPDATED"]
        self.assertTrue(audit_cfgs)
        self.assertEqual(audit_cfgs[-1]["details"]["vault_defense_junior_stages"], 5)

        # Ujian aktif tetap snapshot 2 stage / 300s dan lulus setelah Stage 2
        st_mid = wopromo.get_promotion_status("snap_old", now=self.base_now)
        self.assertEqual(st_mid["promotion_exam"]["current_exam"]["total_stages"], 2)
        self.assertEqual(st_mid["promotion_exam"]["current_exam"]["time_limit_seconds"], 300)
        self.assertTrue(self._play_vault_defense_to_win("snap_old", self.base_now)["exam_passed"])

        # Ujian baru memakai config 5 stage / 570s
        self._hire_permanent("snap_new", tier_id="junior_1", total_shifts=10, accuracy_score=90.0)
        s_new = self._force_start_mode("snap_new", wopromo.EXAM_MODE_VAULT_DEFENSE, now=self.base_now)
        self.assertEqual(s_new["promotion_exam"]["current_exam"]["total_stages"], 5)
        self.assertEqual(s_new["promotion_exam"]["current_exam"]["time_limit_seconds"], 570)


class _FakeStage4ControlPlaneClient:
    def __init__(self, *, work_allowed: bool = True, bank_gateway_allowed: bool = True) -> None:
        self.work_allowed = work_allowed
        self.bank_gateway_allowed = bank_gateway_allowed

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if scope == "/work":
            return self.work_allowed
        return True

    def bank_requests_allowed(self, *, surface: str = "web") -> bool:
        if surface == "gateway":
            return self.bank_gateway_allowed
        return True


class WorkOfficeStage4BPortalIntegrationTests(unittest.TestCase):
    """Tes integrasi UI/API, anti-leak, otorisasi HRD vs Admin, & Freeze Tahap 4B."""

    def setUp(self) -> None:
        from contextlib import ExitStack
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        import bank_service
        import main as main_mod
        import work_office_portal as wop_ui
        import work_service

        self._wop_ui = wop_ui
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data_dir = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-office-stage4b-")))

        self.office_path = self.data_dir / "work_office.json"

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

    def _headers(self, token: str, *, with_csrf: bool = False) -> dict:
        h = {self._wop_ui.OFFICE_SESSION_HEADER: token}
        if with_csrf:
            h[self._wop_ui.OFFICE_CSRF_HEADER] = self._wop_ui.compute_office_csrf_token(token)
        return h

    def _read_raw(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _write_raw(self, data: dict) -> None:
        self.office_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _seed_permanent(self, worker_id: str, *, tier_id: str, total_shifts: int, accuracy: float = 95.0) -> None:
        now = datetime.now(wos.WIB_TZ)
        wos.ensure_work_office_store()
        raw = self._read_raw()
        tcfg = raw["config"]["tiers"][tier_id]
        raw["employees"][worker_id] = {
            "worker_id": worker_id,
            "status": wos.STATUS_PERMANENT,
            "applied_tier_id": "junior_1",
            "tier_id": tier_id,
            "role_group": tcfg["role_group"],
            "daily_salary_rp": tcfg["daily_salary_rp"],
            "probation_shifts_done": 3,
            "total_shifts_completed": total_shifts,
            "applied_at_wib": wos._format_wib_iso(now),
            "cooldown_until_wib": None,
            "approved_by": "hrd_admin",
            "approved_at_wib": wos._format_wib_iso(now),
            "rejected_by": None,
            "rejected_at_wib": None,
            "rejection_reason": None,
            "promoted_to_permanent_at_wib": wos._format_wib_iso(now),
            "last_completed_shift_date_wib": None,
            "entrance_test": None,
            "promotion_status": wos.PROMOTION_STATUS_NONE,
            "promotion_target_tier": None,
            "promotion_cooldown_until": None,
            "promotion_exam": None,
        }
        for i in range(total_shifts):
            dt = now - timedelta(days=total_shifts - i + 1)
            sid = f"SHF-INT-{worker_id}-{i + 1:03d}"
            raw["shifts"][sid] = {
                "shift_id": sid,
                "worker_id": worker_id,
                "shift_date_wib": dt.strftime("%Y-%m-%d"),
                "status": wos.SHIFT_STATUS_COMPLETED,
                "started_at_wib": wos._format_wib_iso(dt),
                "completed_at_wib": wos._format_wib_iso(dt + timedelta(minutes=5)),
                "tasks": [],
                "correct_count": 3,
                "accuracy_score": accuracy,
                "payroll_estimate": {"payout_status": wos.PAYOUT_STATUS_PAID},
            }
        self._write_raw(raw)

    def _assert_response_clean(self, text: str) -> None:
        for key in _FORBIDDEN_SECRET_KEYS:
            self.assertNotIn(f'"{key}"', text, f"Field rahasia '{key}' bocor di respons HTTP!")

    def test_promotion_ui_and_three_minigames_no_secret_leak_and_csrf(self) -> None:
        self._seed_permanent("andi", tier_id="junior_1", total_shifts=10, accuracy=90.0)
        self._seed_permanent("budi", tier_id="junior_1", total_shifts=10, accuracy=90.0)

        # POST tanpa CSRF wajib ditolak 403
        for path, payload in (
            ("/work/office/api/promotion/exam/start", {}),
            ("/work/office/api/promotion/exam/quiz/submit", {"answers": {}}),
            ("/work/office/api/promotion/exam/vault/turn", {"step_index": 0, "nonce": "x", "actions": []}),
            ("/work/office/api/promotion/exam/rapid/action", {"step_index": 0, "nonce": "x", "row": 0, "col": 0}),
        ):
            r = self.client.post(path, headers=self._headers(self.andi_token, with_csrf=False), json=payload)
            self.assertEqual(r.status_code, 403, path)

        # Status & HTML bersih dari kunci rahasia
        st_resp = self.client.get("/work/office/api/promotion/status", headers=self._headers(self.andi_token))
        self.assertEqual(st_resp.status_code, 200, st_resp.text)
        self._assert_response_clean(st_resp.text)
        self.assertEqual(st_resp.json()["promotion"]["promotion_status"], wos.PROMOTION_STATUS_ELIGIBLE)

        page_resp = self.client.get("/work/office/", headers=self._headers(self.andi_token))
        self.assertEqual(page_resp.status_code, 200)
        self._assert_response_clean(page_resp.text)
        self.assertNotIn("data:image/svg+xml", page_resp.text)
        for marker in (
            "vd-board-wrap",
            "vd-row-spawn",
            "vd-row-vault",
            "vd-controls",
            "vd-ctrl-group",
            "vd-ap-bar",
            "vd-guide",
            "Cara Main Vault Defense (Aturan Asli)",
            "vd-log-list",
            "vd-q-chip",
            "AP tersisa:",
            "Eksekusi Giliran",
        ):
            self.assertIn(marker, page_resp.text, f"Marker UI vault_defense '{marker}' tidak ditemukan.")

        # Mode 1: advanced_quiz melalui HTTP API
        with patch.object(wopromo, "ALL_EXAM_MODES", (wopromo.EXAM_MODE_ADVANCED_QUIZ,)):
            s_resp = self.client.post(
                "/work/office/api/promotion/exam/start",
                headers=self._headers(self.andi_token, with_csrf=True),
                json={},
            )
        self.assertEqual(s_resp.status_code, 200, s_resp.text)
        self._assert_response_clean(s_resp.text)
        raw = self._read_raw()
        cur = raw["employees"]["andi"]["promotion_exam"]["current_exam"]
        answers = {q["id"]: q["correct_answer"] for q in cur["questions"]}
        sub_resp = self.client.post(
            "/work/office/api/promotion/exam/quiz/submit",
            headers=self._headers(self.andi_token, with_csrf=True),
            json={"answers": answers, "nonce": cur["nonce"]},
        )
        self.assertEqual(sub_resp.status_code, 200, sub_resp.text)
        self._assert_response_clean(sub_resp.text)
        self.assertEqual(sub_resp.json()["result"]["promotion_status"], wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL)

        # Admin approve promosi andi -> junior_2 gaji 200_000
        ap_resp = self.client.post(
            "/work/office/api/admin/promotions/approve",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi"},
        )
        self.assertEqual(ap_resp.status_code, 200, ap_resp.text)
        self.assertEqual(ap_resp.json()["employee"]["tier_id"], "junior_2")
        self.assertEqual(ap_resp.json()["employee"]["daily_salary_rp"], 200_000)

        # Mode 2: vault_defense turn via HTTP API + cek anti-leak
        with patch.object(wopromo, "ALL_EXAM_MODES", (wopromo.EXAM_MODE_VAULT_DEFENSE,)):
            vd_s = self.client.post(
                "/work/office/api/promotion/exam/start",
                headers=self._headers(self.budi_token, with_csrf=True),
                json={},
            )
        self.assertEqual(vd_s.status_code, 200, vd_s.text)
        self._assert_response_clean(vd_s.text)
        vd_cur = vd_s.json()["state"]["promotion"]["promotion_exam"]["current_exam"]
        vd_turn = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._headers(self.budi_token, with_csrf=True),
            json={"actions": [{"type": "strike", "lane": vd_cur["active_enemies"][0]["lane"]}], "step_index": 0, "nonce": vd_cur["nonce"]},
        )
        self.assertEqual(vd_turn.status_code, 200, vd_turn.text)
        self._assert_response_clean(vd_turn.text)

        # Reset budi -> coba Mode 3 rapid_validation moving_target & reject promosi
        self._seed_permanent("budi", tier_id="junior_1", total_shifts=10, accuracy=90.0)
        with patch.object(wopromo, "ALL_EXAM_MODES", (wopromo.EXAM_MODE_RAPID_VALIDATION,)):
            with patch.object(wopromo, "RAPID_SUBVARIANTS", (wopromo.RAPID_SUBVARIANT_MOVING_TARGET,)):
                rv_s = self.client.post(
                    "/work/office/api/promotion/exam/start",
                    headers=self._headers(self.budi_token, with_csrf=True),
                    json={},
                )
        self.assertEqual(rv_s.status_code, 200, rv_s.text)
        self._assert_response_clean(rv_s.text)
        rv_cur = rv_s.json()["state"]["promotion"]["promotion_exam"]["current_exam"]
        # Bad nonce ditolak HTTP 403
        bad_rv = self.client.post(
            "/work/office/api/promotion/exam/rapid/action",
            headers=self._headers(self.budi_token, with_csrf=True),
            json={"step_index": 0, "nonce": "wrong-nonce", "row": 0, "col": 0},
        )
        self.assertEqual(bad_rv.status_code, 403)
        self._assert_response_clean(bad_rv.text)

        # Seed status PENDING_HRD_APPROVAL pada budi -> Admin reject
        raw = self._read_raw()
        raw["employees"]["budi"]["promotion_status"] = wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL
        raw["employees"]["budi"]["promotion_target_tier"] = "junior_2"
        raw["employees"]["budi"]["promotion_exam"] = {"overall_passed": True, "completed_modes": []}
        self._write_raw(raw)
        rj_resp = self.client.post(
            "/work/office/api/admin/promotions/reject",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "budi", "reason": "Tunggu periode berikutnya"},
        )
        self.assertEqual(rj_resp.status_code, 200, rj_resp.text)
        self.assertEqual(rj_resp.json()["employee"]["tier_id"], "junior_1")

    def test_hrd_tier_worker_remains_denied_from_all_admin_endpoints_and_slot_controls(self) -> None:
        import bank_portal

        self._seed_permanent("andi", tier_id="senior_3", total_shifts=80, accuracy=95.0)
        self._seed_permanent("budi", tier_id="junior_1", total_shifts=5, accuracy=90.0)

        # Default terkunci -> appoint ditolak 400
        locked_resp = self.client.post(
            "/work/office/api/admin/hrd/appoint",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi"},
        )
        self.assertEqual(locked_resp.status_code, 400)

        # Admin buka kunci slot HRD & angkat andi ke tier hrd
        un_resp = self.client.post(
            "/work/office/api/admin/hrd-slot/lock",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"locked": False},
        )
        self.assertEqual(un_resp.status_code, 200, un_resp.text)
        self.assertFalse(un_resp.json()["result"]["hrd_slot_locked"])

        ap_resp = self.client.post(
            "/work/office/api/admin/hrd/appoint",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi"},
        )
        self.assertEqual(ap_resp.status_code, 200, ap_resp.text)
        self.assertEqual(ap_resp.json()["employee"]["tier_id"], "hrd")

        # Karyawan tier hrd TETAP BUKAN admin sistem -> seluruh endpoint admin wajib 403!
        for method, path, body in (
            ("GET", "/work/office/api/admin/overview", None),
            ("POST", "/work/office/api/admin/promotions/approve", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/promotions/reject", {"worker_id": "budi", "reason": "x"}),
            ("POST", "/work/office/api/admin/hrd-slot/lock", {"locked": True}),
            ("POST", "/work/office/api/admin/hrd/appoint", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/hrd/demote", {"worker_id": "andi"}),
        ):
            fn = self.client.get if method == "GET" else self.client.post
            kwargs = {"headers": self._headers(self.andi_token, with_csrf=True)}
            if body is not None:
                kwargs["json"] = body
            r = fn(path, **kwargs)
            self.assertEqual(r.status_code, 403, f"Tier hrd harus ditolak pada {method} {path}")

        # Kuota reguler penuh -> demote wajib 409 fail-closed
        wos.update_office_config("hrd_admin", {"max_regular_quota": 1})
        dm_full = self.client.post(
            "/work/office/api/admin/hrd/demote",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi"},
        )
        self.assertEqual(dm_full.status_code, 409)

        # Buka kuota reguler -> demote berhasil
        wos.update_office_config("hrd_admin", {"max_regular_quota": 5})
        dm_ok = self.client.post(
            "/work/office/api/admin/hrd/demote",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "reason": "Rotasi"},
        )
        self.assertEqual(dm_ok.status_code, 200, dm_ok.text)
        self.assertEqual(dm_ok.json()["employee"]["tier_id"], "senior_3")
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)

    def test_work_freeze_and_global_freeze_block_stage4_routes(self) -> None:
        import bank_service

        cp_client = _FakeStage4ControlPlaneClient(work_allowed=False, bank_gateway_allowed=True)
        self.app.state.control_plane_client = cp_client
        bank_service.set_control_plane_client(cp_client)

        checks = (
            ("GET", "/work/office/api/promotion/status", self.andi_token, None),
            ("POST", "/work/office/api/promotion/exam/start", self.andi_token, {}),
            ("POST", "/work/office/api/admin/hrd-slot/lock", self.admin_token, {"locked": False}),
            ("POST", "/work/office/api/admin/promotions/approve", self.admin_token, {"worker_id": "andi"}),
        )
        for method, path, tok, body in checks:
            fn = self.client.get if method == "GET" else self.client.post
            kwargs = {"headers": {**self._headers(tok, with_csrf=True), "Accept": "application/json"}}
            if body is not None:
                kwargs["json"] = body
            r = fn(path, **kwargs)
            self.assertEqual(r.status_code, 503, path)
            self.assertEqual(r.json(), {"error": "service_frozen"})
            self.assertEqual(r.headers.get("cache-control"), "no-store")

    def test_admin_stage_config_rbac_validation_and_portal_svg_hygiene(self) -> None:
        import re

        self._seed_permanent("andi", tier_id="senior_3", total_shifts=80, accuracy=95.0)
        self._seed_permanent("budi", tier_id="junior_1", total_shifts=10, accuracy=90.0)

        # Worker biasa & tier simulasi hrd ditolak HTTP 403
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
        for tok in (self.budi_token, self.andi_token):
            r_deny = self.client.post(
                "/work/office/api/admin/config",
                headers=self._headers(tok, with_csrf=True),
                json={"vault_defense_junior_stages": 4, "vault_defense_senior_stages": 5},
            )
            self.assertEqual(r_deny.status_code, 403)

        # Admin: nilai invalid ditolak HTTP 400
        for bad_val in (0, 7, -2, True, 2.5, "3.5", None):
            r_bad = self.client.post(
                "/work/office/api/admin/config",
                headers=self._headers(self.admin_token, with_csrf=True),
                json={"vault_defense_junior_stages": bad_val},
            )
            self.assertEqual(r_bad.status_code, 400, f"Nilai invalid {bad_val!r} harus ditolak")

        # Admin: nilai valid 1..6 disimpan & muncul di state
        r_ok = self.client.post(
            "/work/office/api/admin/config",
            headers=self._headers(self.admin_token, with_csrf=True),
            json={"vault_defense_junior_stages": 4, "vault_defense_senior_stages": 5},
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        self.assertEqual(r_ok.json()["config"]["vault_defense_junior_stages"], 4)
        self.assertEqual(r_ok.json()["config"]["vault_defense_senior_stages"], 5)

        # Admin HTML memuat kontrol input stage Vault Defense
        admin_html = self.client.get("/work/office/", headers=self._headers(self.admin_token))
        self.assertEqual(admin_html.status_code, 200)
        self.assertIn("cfg-vd-junior-stages", admin_html.text)
        self.assertIn("cfg-vd-senior-stages", admin_html.text)

        # Worker HTML memuat marker unit baru & bebas secret leak
        worker_html = self.client.get("/work/office/", headers=self._headers(self.budi_token))
        self.assertEqual(worker_html.status_code, 200)
        self._assert_response_clean(worker_html.text)
        for marker in (
            "Railgun",
            "Aegis",
            "Juggernaut",
            'data-vd-tool="railgun"',
            'data-vd-tool="aegis"',
            "vd-sight-pierce",
            "vd-arena-shell",
            "vd-corner-orn",
            "vd-cinema-banner",
            "vd-vault-crown",
            "vd-pbr-bg-canvas",
            "vd-pbr-fx-canvas",
            "vdPlayTurnSequence",
        ):
            self.assertIn(marker, worker_html.text, f"Marker UI baru '{marker}' tidak ditemukan.")

        # Higienitas SVG pada source work_office_portal.py: 0 data:image/svg+xml & 0 id= di dalam <svg>
        portal_src = Path(self._wop_ui.__file__).read_text(encoding="utf-8")
        self.assertNotIn("data:image/svg+xml", portal_src)
        svg_blocks = re.findall(r"<svg\b[^>]*>.*?</svg>", portal_src, flags=re.IGNORECASE | re.DOTALL)
        self.assertGreaterEqual(len(svg_blocks), 7)
        for blk in svg_blocks:
            self.assertIsNone(re.search(r"\bid\s*=", blk, flags=re.IGNORECASE), f"Atribut id= ditemukan di SVG: {blk[:80]}")


if __name__ == "__main__":
    unittest.main()
